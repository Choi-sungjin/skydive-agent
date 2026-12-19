"""One approval covers an immutable goal, source list, model and new output files."""
from contextlib import ExitStack
import re
from time import monotonic
from urllib.parse import urlsplit

from .artifacts import Workspace
from .browser import Browser
from .commands import Plan, valid_text
from .decisions import Planner
from .direct import DirectVideo
from .drivers import DIRECT
from .goals import LIMIT
from . import frame_media
from .perception import Vision

APP = {"read":"browser", "workbench":"browser", "enter":"browser", "verify":"browser",
       "reset":"browser", "note":"editor", "pdf":"preview", "reveal":"finder"}
FIELDS = {"scroll":{"direction"}, "read":{"source"}, "enter":{"value"}, "note":{"text"}, "pdf":{"text"},
          "focus":{"kind"}, "reveal":{"kind"}, "finish":{"summary"}}


class JobError(Exception):
    pass


def check(reply):
    if not reply.get("ok"):
        raise JobError(reply.get("error", "unverified"))
    return reply


def same_page(actual, approved):
    def canonical(url):
        parts = urlsplit(url)
        return (parts.scheme, parts.hostname, parts.port or 443, parts.path or "/", parts.query)
    return canonical(actual) == canonical(approved)


class Run:
    """Keep observations private to the executing planner. Receipts contain a bounded step trace."""

    def __init__(self, scope, engine, progress):
        self.scope = scope
        self.engine = engine
        self.progress = progress
        self.agent = scope.planner
        self.stopped = engine.stopped
        self.direct = scope.frames or self.agent in DIRECT
        self.transport = frame_media.TRANSPORT if scope.frames else "video/mp4" if self.direct else "local_analysis"
        self.vision = (DirectVideo(self.stopped, sequence=True) if scope.frames else
                       DirectVideo(self.stopped) if self.direct else Vision(self.stopped))
        self.memory = []
        self.clip = None
        self.browser = Browser()
        self.workspace = None
        self.planner = Planner(scope.planner, self.stopped)
        self.planner.frames = scope.frames
        self.steps = []
        self.sources = {}
        self.records = {}
        self.verified = set()
        self.revealed = None
        self.pages = None
        self.screen = {}
        self.active = None
        self.exercise = "not_started" if scope.motion_test else "off"
        self.explanation = ""
        self.last_error = None
        self.deadline = monotonic() + 480
        self.attempts = 0
        self.video_events = []
        self.routes = []
        self.viewport = None
        self.motion_evidence = []
        self.step = 0

    def guard(self):
        if self.stopped.is_set():
            raise JobError("cancelled")
        if monotonic() > self.deadline:
            raise JobError("mission_timeout")

    def report(self, phase, action="", app=""):
        self.progress(dict(planner=self.scope.planner, step=self.step, limit=LIMIT, phase=phase,
                           action=action, app=app or self.active or "workspace", clips=self.vision.clips,
                           frames=self.vision.clips * (6 if self.scope.frames else 18 if self.direct else 12),
                           transport=self.transport, model=self.planner.model, verified=sorted(self.verified)))

    def allowed(self):
        allowed = ["blocked"]
        if self.active and self.active != "finder":
            allowed.append("observe")
        if self.exercise == "confirming":
            return allowed
        if self.exercise in ("ready", "typed", "wrong"):
            if self.exercise == "ready":
                allowed += ["enter"]
            elif self.exercise == "typed":
                allowed += ["verify", "reset"]
            else:
                allowed += ["reset"]
            return allowed
        if self.scope.sources:
            allowed.append("read")
        if self.direct and self.active == "browser" and self.viewport and any(self.viewport.values()):
            allowed.append("scroll")
        if self.exercise == "not_started":
            allowed.append("workbench")
        if len(self.sources) == len(self.scope.sources) and self.exercise in ("off", "passed"):
            for kind in ("note", "pdf"):
                if kind in self.scope.outputs and kind not in self.records:
                    allowed.append(kind)
        if any(k not in self.verified or self.active != APP[k] for k in self.records):
            allowed.append("focus")
        if set(self.scope.outputs) - {"finder"} <= self.verified:
            if "finder" in self.scope.outputs:
                allowed.append("reveal")
            if set(self.scope.outputs) <= self.verified:
                allowed.append("finish")
        return allowed

    def state(self):
        state = dict(goal=self.scope.goal, context=self.scope.context, viewport=self.viewport if self.active == "browser" else None, pdf_pages=self.pages, one_page=self.scope.one_page, sources={i:u for i,u in enumerate(self.scope.sources, 1)},
                    required_phrases=self.scope.required, outputs=self.scope.outputs, motion=self.exercise,
                    read_sources=self.sources, created=list(self.records), verified=sorted(self.verified),
                    last_action=self.steps[-1] if self.steps else None, latest_video=self.screen,
                    error=self.last_error, allowed=self.allowed(), remaining=LIMIT-self.step+1)

        if self.scope.frames:
            state.update(history=self.steps[-10:], observations=self.memory[-6:],
                         drafts={k:v[:1200] for k,v in self.records.items()})
        return state

    def verified_artifact(self, kind, receipt, *, reveal=False):
        actual = self.workspace.files.get(kind)
        if (not receipt.get("ok") or not actual or receipt.get("file") != actual.name or receipt.get("verified") is not True
                or receipt.get("app") != ("finder" if reveal else APP[kind])
                or (reveal and receipt.get("selected") is not True)):
            if not reveal:
                self.verified.discard(kind)
            if reveal or self.revealed == kind:
                self.revealed = None
                self.verified.discard("finder")
            check(receipt)
            raise JobError("artifact_unverified")
        if kind == "pdf" and not reveal:
            self.pages = receipt.get("pages")
            if self.scope.one_page and self.pages != 1:
                self.verified.discard(kind)
                raise JobError("pdf_page_limit")
        return receipt

    def watch(self):
        app = self.active
        if app == "browser":
            selector = dict(pid=self.browser.process_id())
        else:
            kind = "note" if app == "editor" else "pdf"
            selector = dict(document=self.workspace.files[kind].name)
        self.guard()
        self.report("watching", "observe", app)
        self.screen = {}
        exercise = self.exercise in ("ready", "typed", "wrong")
        for attempt in range(2):
            try:
                if self.direct:
                    self.clip = self.vision.read(app, fresh=True, **selector)
                    if self.clip is None:
                        raise JobError("incomplete_video")
                    self.screen = dict(self.vision.metadata)
                else:
                    self.screen = self.vision.observe(app, exercise=exercise, **selector)
                break
            except RuntimeError as exc:
                self.vision.close()
                self.guard()
                if attempt or str(exc) not in ("stream_stopped", "window_stream_ended", "no_video",
                                               "window_unavailable", "document_not_matched", "video_timeout"):
                    raise JobError(str(exc) if re.fullmatch("[a-z_]{1,60}", str(exc)) else "vision_error") from None
                self.report("retry", "observe", app)
        self.guard()
        if not self.direct:
            self.video_events.append({key:self.screen[key] for key in ("app","first_frame","last_frame","frames","fps")})
        if app == "browser" and self.exercise == "confirming":
            self.exercise = "passed"
            self.verified.add("motion")
        if app in ("editor", "preview"):
            self.verified_artifact(kind, self.workspace.verify(kind))
            self.verified.add(kind)

    def open_source(self, number):
        if type(number) is not int or not 1 <= number <= len(self.scope.sources):
            raise JobError("source_not_approved")
        url = self.scope.sources[number-1]
        self.vision.close()
        self.active = None
        link = self.browser.link_to(url)
        if type(link) is dict:
            check(self.browser.perform("press", agent=self.agent, **link))
        else:
            check(self.browser.perform("open", text=url, agent=self.agent))
        self.guard()
        page = check(self.browser.read_page())
        if not same_page(page["url"], url):
            raise JobError("source_changed")
        if not page["title"] and not page["paragraphs"]:
            raise JobError("source_empty")
        self.active = "browser"
        if self.direct:
            self.viewport = self.browser.frame_article()
        self.watch()
        if check(self.browser.read_page())["url"] != page["url"]:
            raise JobError("source_changed")
        self.routes.append(dict(source=number, via="link" if type(link) is dict else "address"))
        self.sources[number] = ({"viewed":True} if self.direct else
                                dict(title=page["title"], heading=page["heading"],
                                     text="\n".join(page["paragraphs"])[:1900]))

    def workbench(self):
        self.vision.close()
        self.active = None
        check(self.browser.open_workbench(self.agent, temporal=True))
        self.exercise = "ready"
        self.viewport = None
        self.active = "browser"
        self.watch()

    def interact(self, name, value=""):
        if name == "enter":
            if type(value) is not str or not re.fullmatch("[0-9]{4}", value):
                raise JobError("expected_four_digits")
            sequence = self.screen.get("sequence", [])
            if not self.direct and not all(any(x["label"] == k and x["digits"] == digits for x in sequence)
                       for k, digits in (("A", value[:2]), ("B", value[2:]))):
                raise JobError("observe_again_missing_temporal_evidence")
            if self.attempts >= 3:
                raise JobError("exercise_attempt_limit")
            self.motion_evidence = ([{"via":self.transport,"answer":value}] if self.direct else list(sequence))
            self.attempts += 1
        page = check(self.browser.perform("inspect", agent=self.agent))
        label = {"enter":"Entry", "verify":"Verify", "reset":"Reset"}[name]
        rows = [x for x in page["elements"] if x["label"] == label]
        if len(rows) != 1:
            raise JobError("control_changed")
        self.guard()
        reply = check(self.browser.perform("type" if name == "enter" else "press", text=value,
                                            index=rows[0]["index"], snapshot=page["snapshot"], agent=self.agent))
        if name == "verify":
            self.exercise = "confirming" if reply["title"] == "Skydive · Verified" else "wrong"
        else:
            self.exercise = "typed" if name == "enter" else "ready"
        self.watch()

    def document(self, kind, data):
        if "copy_note" in data:
            if data["copy_note"] is not True or "note" not in self.verified:
                raise JobError("verified_note_required")
            body = self.records["note"]
        else:
            text = data["text"]
            if (type(text) is not str or not 12 <= len(text.strip()) <= 5800
                    or not all(c.isprintable() or c == "\n" for c in text)):
                raise JobError("invalid_document_body")
            if any(w.casefold() not in text.casefold() for w in self.scope.required):
                raise JobError("missing_required_phrase")
            body = text.strip()
            if self.scope.sources:
                body += "\n\n출처\n" + "\n".join(self.scope.sources)
        if self.scope.one_page and self.workspace.page_count(body) != 1:
            raise JobError("rewrite_shorter_to_fit_one_page")
        self.vision.close()
        self.active = None
        self.records[kind] = body
        action = self.workspace.write_note if kind == "note" else self.workspace.make_pdf
        receipt = action(body)
        if not receipt.get("ok") and kind not in self.workspace.files:
            del self.records[kind]
        self.verified_artifact(kind, receipt)
        self.show_document(kind)

    def show_document(self, kind):
        self.active = APP[kind]
        self.guard()
        # Display a named pointer without reading arbitrary window text.
        self.engine._native(Plan(self.active, "focus"))
        self.guard()
        self.verified_artifact(kind, self.workspace.verify(kind))
        self.watch()

    def finish(self, summary):
        if not valid_text(summary):
            raise JobError("invalid_summary")
        if not set(self.scope.outputs) <= self.verified or (self.scope.motion_test and "motion" not in self.verified):
            raise JobError("verification_incomplete")
        for kind in self.records:
            self.guard()
            self.verified_artifact(kind, self.workspace.verify(kind))
        if self.revealed:
            self.guard()
            self.verified_artifact(self.revealed, self.workspace.reveal(self.revealed), reveal=True)
        self.guard()
        self.explanation = summary

    def act(self, data):
        if type(data) is not dict or data.get("action") not in self.allowed():
            raise JobError("action_not_permitted")
        name = data["action"]
        keys = set(data) - {"action"}
        if keys != FIELDS.get(name, set()) and not (name == "pdf" and keys == {"copy_note"}):
            raise JobError("invalid_action_parameters")
        self.guard()
        if name == "blocked":
            raise JobError("planner_blocked")
        if name == "read":
            self.open_source(data["source"])
        elif name == "scroll":
            direction = data["direction"]
            if direction not in ("up", "down"):
                raise JobError("invalid_direction")
            self.viewport = self.browser.frame_article(direction)
            self.watch()
        elif name == "workbench":
            self.workbench()
        elif name in ("enter", "verify", "reset"):
            self.interact(name, data.get("value", ""))
        elif name == "observe":
            self.watch()
        elif name in ("note","pdf"):
            self.document(name, data)
        elif name in ("focus", "reveal"):
            kind = data["kind"]
            if type(kind) is not str or kind not in self.records:
                raise JobError("artifact_missing")
            self.vision.close()
            if name == "focus":
                self.verified_artifact(kind, self.workspace.focus(kind))
                self.show_document(kind)
            else:
                self.verified_artifact(kind, self.workspace.reveal(kind), reveal=True)
                self.revealed = kind
                self.active = "finder"
                self.screen = {}
                self.engine._native(Plan("finder", "focus"))
                self.verified.add("finder")
        elif name == "finish":
            self.finish(data["summary"])

    def receipt(self, error=None):
        paths = self.workspace.files if self.workspace else {}
        result = dict(ok=error is None, app="workspace", action="mission", planner=self.scope.planner,
                      pdf_pages=self.pages, model=self.planner.model, settings=self.planner.settings, turns=self.planner.turns,
                      routes=self.routes, transport=self.transport,
                      motion_evidence=self.motion_evidence, steps=self.steps, verified=sorted(self.verified), video_clips=self.vision.clips,
                      video=self.video_events, summary=self.explanation,
                      artifacts={kind:f"{p.parent.name}/{p.name}" for kind,p in paths.items() if kind in self.verified})
        if error:
            result["error"] = error
        return result

    def run(self):
        self.engine.agent = self.agent
        try:
            with ExitStack() as cleanup:
                cleanup.callback(self.browser.close)
                cleanup.callback(self.vision.close)
                self.guard()
                self.workspace = Workspace()
                cleanup.enter_context(self.planner)
                if self.agent in DIRECT and not self.planner.session.embedded:
                    return self.receipt("video_transport_unavailable")
                for n in range(1, LIMIT+1):
                    self.step = n
                    self.guard()
                    self.report("thinking")
                    action = "invalid"
                    app = self.active or "workspace"
                    try:
                        if self.direct and self.clip is not None:
                            try:
                                decision = self.planner.decide(self.state(), video=self.clip)
                                self.video_events.append(dict(self.screen,turn=n))
                            finally:
                                self.clip = None
                        else:
                            decision = self.planner.decide(self.state())
                        if self.scope.frames and type(decision) is dict and "remember" in decision:
                            memory = decision.pop("remember")
                            if type(memory) is not str or len(memory) > 800:
                                raise JobError("invalid_observation")
                            if self.active and memory.strip():
                                self.memory.append(memory)
                        if type(decision) is dict and decision.get("action") in self.allowed():
                            action = decision["action"]
                            app = APP.get(action, app)
                        self.report("acting", action, app)
                        self.act(decision)
                        self.last_error = None
                    except (JobError, ValueError) as exc:
                        self.last_error = str(exc) if re.fullmatch("[a-z_]{1,60}", str(exc)) else "invalid_response"
                    if self.scope.frames and self.last_error and self.active and self.clip is None:
                        # A rejected visual decision must not retry in text-only mode.
                        if self.active != "finder" and self.last_error not in frame_media.TERMINAL:
                            self.watch()
                    self.steps.append(dict(action=action, app=self.active or app, ok=not self.last_error,
                                           **({"error":self.last_error} if self.last_error else {})))
                    self.report("retry" if self.last_error else "verified", action)
                    if (self.scope.frames and self.last_error in frame_media.TERMINAL) or self.last_error in ("cancelled", "planner_blocked", "exercise_attempt_limit", "model_not_confirmed",
                                           "provider_timeout", "quota", "auth", "unexpected_provider_tool",
                                           "screen_recording_permission_required", "mission_timeout"):
                        return self.receipt(self.last_error)
                    if self.explanation:
                        return self.receipt()
                    if len(self.steps) >= 3 and all(not s["ok"] for s in self.steps[-3:]):
                        return self.receipt(self.last_error or "no_progress")
                return self.receipt("step_limit")
        except (OSError, ValueError, RuntimeError, JobError) as exc:
            return self.receipt(str(exc) if re.fullmatch("[a-z_]{1,60}", str(exc)) else "mission_unavailable")
