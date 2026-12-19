"""The socket accepts proposals and receipt lookups. Only the review window can approve."""
from dataclasses import dataclass, field
import re
import secrets
from threading import Lock
from time import monotonic

from .commands import Plan, plan

MAX_PENDING = 32
PENDING_SECONDS = 300
RESULT_SECONDS = 900
LABEL = r"[a-zA-Z0-9가-힣][a-zA-Z0-9가-힣_.-]{0,39}"
TOKEN = r"[0-9a-f]{32}"


def validate(message):
    op = message.get("op")
    if op in ("status", "results") and len(message) == 1:
        return
    if op in ("cancel", "result") and set(message) == {"op", "request_id"}:
        key = message["request_id"]
        if type(key) is str and re.fullmatch(TOKEN, key):
            return
    if op in ("submit", "atlas") and set(message) == {"op", "agent", "command"}:
        cmd = plan(message["command"])
        agent = message["agent"]
        if type(agent) is str and re.fullmatch(LABEL, agent):
            if (op == "submit" or agent == f"atlas.{cmd.app}_{cmd.action}"
                    or re.fullmatch(r"atlas\.skydive_task_[123](?:\.[a-zA-Z0-9가-힣_.-]{1,16})?", agent)):
                return cmd
    raise ValueError("invalid request")


@dataclass
class Ticket:
    number: int
    agent: str
    app: str
    action: str
    command: Plan = field(repr=False)
    epoch: int
    deadline: float
    atlas: bool
    progress: dict = None
    state: str = "pending"
    data: dict = field(default=None, repr=False)
    error: str = None

    def public(self):
        row = dict(number=self.number, agent=self.agent, app=self.app, action=self.action, state=self.state)
        if self.progress is not None:
            row["progress"] = self.progress
        if self.data is not None:
            row["result"] = self.data
        if self.error:
            row["error"] = self.error
        return row


class Inbox:
    def __init__(self, gate, apps, clock=monotonic):
        self.gate = gate
        self.apps = tuple(apps)
        self.clock = clock
        self.lock = Lock()
        self.tickets = {}
        self.sequence = 0

    def _end(self, item, state, data=None, error=None):
        item.command = None
        item.state = state
        item.deadline = self.clock() + RESULT_SECONDS
        item.error = error
        item.data = data

    def _prune(self):
        now = self.clock()
        for key, item in list(self.tickets.items()):
            if item.state in ("pending", "running"):
                if not self.gate.allows(item.epoch):
                    self._end(item, "cancelled")
                elif item.state == "pending" and now >= item.deadline:
                    self._end(item, "expired")
            elif now >= item.deadline:
                del self.tickets[key]

    def receive(self, message):
        # An IPC caller cannot nominate an existing private window, even with its exact ID.
        command = message.get("command")
        if isinstance(command, dict) and command.get("windows"):
            return dict(ok=False, error="local_window_picker_required")
        return self.handle(message)

    def handle(self, message):
        cmd = validate(message)
        with self.lock:
            self._prune()
            op = message["op"]
            live = [t for t in self.tickets.values() if t.state in ("pending", "running")]
            if op == "status":
                from .live_scope import LIVE_PLANNERS, PROFILES
                from .frame_media import PROFILES as VISUAL, LOCALS
                return dict(ok=True, armed=self.gate.snapshot() is not None, apps=list(self.apps),
                            live_transport="video/mp4" if "workspace" in self.apps else None,
                            frame_planners=list(VISUAL),
                            live_transports={p:("video/mp4" if p in PROFILES else "ordered-rgb" if p in LOCALS else "controls")
                                             for p in LIVE_PLANNERS} if "workspace" in self.apps else {},
                            pending=sum(t.state == "pending" for t in live),
                            running=any(t.state == "running" for t in live))
            if op == "results":
                rows = [t.public() for t in self.tickets.values() if t.atlas]
                return dict(ok=True, requests=rows[-8:])
            if op in ("result", "cancel"):
                item = self.tickets.get(message["request_id"])
                if item is None or item.atlas:
                    return dict(ok=False, error="unknown_request")
                if op == "cancel":
                    if item.state != "pending":
                        return dict(ok=False, error="not_pending", request=item.public())
                    self._end(item, "cancelled")
                return dict(ok=True, request=item.public())
            if cmd.app not in self.apps:
                return dict(ok=False, error="unsupported_app")
            epoch = self.gate.snapshot()
            if epoch is None:
                return dict(ok=False, error="disarmed")
            shared = op == "atlas"
            if shared:
                for item in live:
                    if (item.atlas and item.agent.split(".")[:2] == message["agent"].split(".")[:2]):
                        if item.command != cmd or item.agent != message["agent"]:
                            return dict(ok=False, error="atlas_node_busy")
                        return dict(ok=True, request=item.public(), duplicate=True)
            if len(live) >= MAX_PENDING:
                return dict(ok=False, error="queue_full")
            if len(self.tickets) >= 128:
                oldest = next(k for k, t in self.tickets.items() if t.state not in ("pending", "running"))
                del self.tickets[oldest]
            self.sequence += 1
            ticket = Ticket(self.sequence, message["agent"], cmd.app, cmd.action, cmd,
                            epoch, self.clock() + PENDING_SECONDS, shared)
            key = secrets.token_hex(16)
            self.tickets[key] = ticket
            reply = dict(ok=True, request=ticket.public(), approval_required=True,
                         expires_in_seconds=PENDING_SECONDS)
            if not shared:
                reply["request_id"] = key
            return reply

    def pending(self):
        with self.lock:
            self._prune()
            return [t for t in self.tickets.values() if t.state == "pending"]

    def claim(self, item):
        with self.lock:
            self._prune()
            if (item.state != "pending" or not self.gate.allows(item.epoch)
                    or not any(t is item for t in self.tickets.values())
                    or any(t.state == "running" for t in self.tickets.values())):
                return False
            item.state = "running"
            return True

    def update(self, item, progress):
        with self.lock:
            if item.state == "running" and self.gate.allows(item.epoch):
                item.progress = dict(progress)

    def reject(self, item):
        with self.lock:
            self._prune()
            if item.state == "pending":
                self._end(item, "rejected")

    def complete(self, item, result):
        with self.lock:
            if item.state == "running":
                if not self.gate.allows(item.epoch):
                    self._end(item, "cancelled")
                elif not result or result.get("ok") is not True:
                    self._end(item, "failed", data=result if item.app == "workspace" else None,
                              error=(result or {}).get("error", "no_receipt"))
                else:
                    self._end(item, "success", data=result)

    def invalidate(self):
        with self.lock:
            for item in self.tickets.values():
                if item.state in ("pending", "running"):
                    self._end(item, "cancelled")
