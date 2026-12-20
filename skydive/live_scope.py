"""An explicit grant to send video of particular windows to a selected planner, never an entire display."""
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import subprocess

from .acp import HELIUM
from . import frame_media
from .commands import valid_prose, valid_text
from .drivers import AGENTS, DIRECT
from .identity import badge, color

HOST = Path(__file__).resolve().parents[1] / ".build/live-window"
PROFILES = DIRECT
LIVE_PLANNERS = (*PROFILES, *(n for n in AGENTS if n != "local" and n not in PROFILES))


@dataclass(frozen=True)
class Window:
    pid: int
    window: int
    bundle: str
    name: str

    def binding(self):
        return dict(pid=self.pid, window=self.window, bundle=self.bundle)


def window_info(row):
    if (type(row) is not dict or row.keys() != {"pid","window","bundle","name"}
            or not all(type(row[k]) is int and 0 < row[k] < 2**32 for k in ("pid","window"))
            or type(row["bundle"]) is not str or not re.fullmatch(r"[a-zA-Z0-9._-]{1,200}", row["bundle"])
            or not valid_text(row["name"]) or len(row["name"]) > 80):
        raise ValueError("invalid_window")
    return Window(**row)


def native_action(action, window=None, *, agent="Skydive", **params):
    data = dict(action=action, **params)
    if window:
        data.update(window.binding())
    try:
        proc = subprocess.run([HOST], input=json.dumps(data).encode(), timeout=10, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,
                              env={"PATH": "/usr/bin:/bin", "HOME":str(Path.home()),
                                   "SKYDIVE_AGENT_NAME":badge(agent), "SKYDIVE_AGENT_COLOR":color(agent)})
        reply = json.loads(proc.stdout)
        if (not proc.returncode and isinstance(reply, dict) and type(reply.get("ok")) is bool
                and reply.get("action") == action):
            return reply
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass
    return dict(ok=False, error="window_adapter_unavailable")


def local_windows(*, strict=False):
    """Local UI only. Never expose the desktop inventory to a client or planner."""
    result = native_action("list")
    if strict and not result.get("ok"):
        raise ValueError(result.get("error") or "window_adapter_unavailable")
    rows = []
    for row in result.get("windows", []) if result.get("ok") else []:
        try:
            rows.append(asdict(window_info(row)))
        except ValueError:
            continue
    return rows


@dataclass(frozen=True)
class LiveGoal:
    goal: str
    planner: str
    sites: tuple
    windows: tuple
    browser: bool
    documents: bool
    limit: int
    context: str = ""
    frames: bool = False
    read_only: bool = False
    start_on_target: bool = False
    app: str = field(default="workspace", init=False)
    action: str = field(default="live", init=False)
    index = 0

    def wire(self):
        return dict(app=self.app, action=self.action, goal=self.goal, planner=self.planner,
                    sites=list(self.sites), windows=[asdict(w) for w in self.windows],
                    browser=self.browser, documents=self.documents, limit=self.limit, context=self.context, frames=self.frames, read_only=self.read_only,
                    start_on_target=self.start_on_target)

    def describe(self, label=""):
        rows = [f"{AGENTS[self.planner]} · 최대 {self.limit}회",
                ("승인한 창의 실제 MP4 영상이 Google Gemini로 전송됩니다. 민감한 정보는 가려 주세요."
                 if self.planner in DIRECT else "선택한 모델에 창 이름과 조작 가능한 항목의 이름·위치·상태를 전달합니다."),
                self.goal]
        if self.frames:
            rows[1] = frame_media.notice(self.planner)
        if self.start_on_target:
            rows.append("승인하면 먼저 지정한 창을 표시합니다." if self.windows else
                        "승인하면 먼저 지정한 주소를 전용 브라우저에서 엽니다.")
        if self.context:
            rows.append("참고할 맥락\n" + self.context)
        rows += [f"제어할 창  ·  {w.name}   #{w.window}" for w in self.windows]
        if self.browser:
            rows.append("전용 브라우저 · 로컬 연습 페이지" if not self.sites else
                        "전용 브라우저 · 지정한 주소만 열기" if self.read_only else
                        "전용 브라우저 · 아래 주소와 같은 호스트의 링크")
            rows.extend(self.sites)
        if self.documents:
            rows.append("새 텍스트·PDF 작성 및 결과 확인, Finder에서 선택 허용")
        if self.read_only:
            rows.append("읽기 전용 · 창 전환, 지정 주소 열기, 화면 관찰과 스크롤만 허용합니다.")
        else:
            rows.append("모델이 창 전환, 클릭, 스크롤, 빈 칸 입력을 직접 선택합니다. 사용량이 차감될 수 있습니다.")
        return "\n".join(rows)


def live_goal(data):
    from .live_browser import _safe_url
    if (type(data) is not dict or data.keys() - {"app","action","goal","planner","sites","windows",
                                                "browser","documents","limit","context","frames","read_only","start_on_target"}
            or data.get("app", "workspace") != "workspace" or data.get("action","live") != "live"
            or not valid_prose(data.get("goal")) or data.get("planner", HELIUM) not in LIVE_PLANNERS
            or (data.get("context", "") != "" and not valid_prose(data["context"], 2000))):
        raise ValueError("invalid_live_goal")
    planner = data.get("planner", HELIUM)
    frames = frame_media.validate(planner,data.get("frames",planner in frame_media.LOCALS))
    sites, windows = data.get("sites", []), data.get("windows", [])
    browser, documents, limit = data.get("browser", True), data.get("documents", False), data.get("limit",18)
    read_only = data.get("read_only",False)
    if (type(read_only) is not bool or (read_only and documents) or type(sites) is not list or len(sites) > 8 or not all(_safe_url(x) and len(x)<=512 for x in sites)
            or len(set(sites)) != len(sites) or type(windows) is not list or len(windows)>6
            or type(browser) is not bool or type(documents) is not bool
            or (sites and not browser) or not (browser or windows or documents)
            or type(limit) is not int or not 3 <= limit <= 32):
        raise ValueError("invalid_live_scope")
    start = data.get("start_on_target", False)
    if type(start) is not bool or (start and (len(sites)+len(windows)!=1 or (browser and not sites))):
        raise ValueError("invalid_start_target")
    chosen = tuple(window_info(w) for w in windows)
    if len({w.window for w in chosen}) != len(chosen):
        raise ValueError("duplicate_window")
    return LiveGoal(data["goal"],data.get("planner",HELIUM),tuple(sites),chosen,browser,documents,limit,data.get("context",""),frames,read_only,start)
