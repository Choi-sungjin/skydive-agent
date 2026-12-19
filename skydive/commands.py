"""Finite actions shared by CLI, MCP, GUI and the receiving process."""
from dataclasses import dataclass
import re


APPS = {
    "calculator": "계산기", "editor": "텍스트 편집기", "finder": "Finder",
    "safari": "Safari", "chrome": "Google Chrome", "vscode": "Visual Studio Code",
    "freecad": "FreeCAD", "bambu": "Bambu Studio", "preview": "미리보기", "notes": "메모",
    "pages": "Pages", "keynote": "Keynote", "numbers": "Numbers", "browser": "전용 브라우저",
}
NAMES = {"refresh": "새로고침", "move_text": "텍스트 이동", "video": "창 영상 분석", "open": "열기", "focus": "앞으로 가져오기", "hide": "숨기기", "inspect": "화면 읽기",
         "press": "누르기", "type": "입력", "status": "상태 확인", "back": "뒤로 가기",
         "close": "전용 창 닫기", "calculate": "계산", "new": "새 문서 만들기"}
ACTIONS = {app: ["open", "focus", "hide", "inspect", "press", "type", "status", "video"] for app in APPS}
ACTIONS["browser"] = ["open", "inspect", "press", "type", "back", "refresh", "move_text", "close"]
ACTIONS["editor"].append("new")
ACTIONS["calculator"].append("calculate")
ALIASES = {key: key for key in APPS}
ALIASES.update({v.lower(): k for k, v in APPS.items()})
ALIASES.update({"브라우저": "browser", "크롬": "chrome", "파인더": "finder", "사파리": "safari",
                "텍스트편집기": "editor", "textedit": "editor", "계산기 앱": "calculator"})
VERBS = {v: k for k, v in NAMES.items()}
VERBS.update({key: key for key in NAMES})
VERBS.update({"열어": "open", "열어 줘": "open", "실행": "open", "화면 확인": "inspect",
              "버튼 보기": "inspect", "상태": "status", "활성화": "focus", "닫기": "close"})


def valid_prose(value, limit=1000):
    """Reviewable, possibly multiline text. Do not relax the single-line control grammar."""
    return (type(value) is str and 0 < len(value) <= limit and bool(value.strip())
            and all((c.isprintable() or c in "\n\t") and c not in "\u2800\u3164\uffa0" for c in value))


def valid_text(value):
    return (type(value) is str and 0 < len(value) <= 1000 and bool(value.strip())
            and value.isprintable() and not any(c in value for c in "\u2800\u3164\uffa0"))


@dataclass(frozen=True)
class Plan:
    app: str
    action: str
    text: str = ""
    index: int = 0
    snapshot: str = ""

    def describe(self, label=""):
        title = f"{APPS[self.app]}   /   {NAMES[self.action]}"
        if self.index:
            title += f"  #{self.index}  {label}"
        if self.action == "video":
            title += "  ·  이 앱의 창 3초를 기기에서 분석합니다."
        if self.action == "new":
            title += "  ·  로컬 전용 텍스트 파일 생성"
        if self.action == "calculate":
            title += "  ·  계산기 현재 값 지우기"
        if self.app == "browser" and self.text and self.action == "open":
            title += "  ·  외부 웹 요청"
        return title + ("\n" + self.text if self.text else "")


def plan(data):
    if type(data) is dict and data.get("app") == "workspace":
        if data.get("action") == "live":
            from .live_scope import live_goal
            return live_goal(data)
        from .goals import mission
        if data.get("action") != "mission":
            raise ValueError("not a mission")
        return mission(data)
    if type(data) is not dict or set(data) - {"app", "action", "text", "index", "snapshot"}:
        raise ValueError("invalid fields")
    app, action = data.get("app"), data.get("action")
    if type(app) is not str or type(action) is not str or action not in ACTIONS.get(app, ()):
        raise ValueError("unsupported action")
    text = data.get("text", "")
    if action in ("press", "type"):
        key = data.get("snapshot")
        if (type(data.get("index")) is not int or not 1 <= data["index"] <= 256
                or type(key) is not str or not re.fullmatch("[a-f0-9]{64}", key)):
            raise ValueError("inspect first")
    elif "index" in data or "snapshot" in data:
        raise ValueError("unrelated selector")
    if action in ("type", "new", "calculate"):
        if not valid_text(text):
            raise ValueError("invalid text")
    elif action == "video" and "text" in data:
        if not valid_text(text):
            raise ValueError("invalid video question")
    elif action == "move_text":
        if text not in ("left", "right", "center", "up", "down"):
            raise ValueError("invalid direction")
    elif app == "browser" and action == "open" and "text" in data:
        if not valid_text(text):
            raise ValueError("invalid URL")
        from .browser import public_url
        if not public_url(text):
            raise ValueError("expected an HTTPS page")
    elif "text" in data:
        raise ValueError("unrelated text")
    if action == "calculate" and not re.fullmatch(r"[0-9]{1,8}[+*/-][0-9]{1,8}", text):
        raise ValueError("expected binary arithmetic")
    return Plan(**data)


def parse(instruction):
    if not valid_text(instruction):
        raise ValueError("expected one printable line")
    raw = instruction.strip()
    if raw in ("새로고침", "새로 고침", "브라우저 새로 고침"):
        return Plan("browser", "refresh")
    m = re.fullmatch(r"(?:브라우저 )?(?:텍스트|글자|문구) (왼쪽|가운데|오른쪽|위|아래)(?:으로|로)?(?: 이동| 옮겨| 옮겨 줘)?",raw)
    if m:
        return Plan("browser", "move_text", {"왼쪽":"left", "가운데":"center", "오른쪽":"right",
                                              "위":"up", "아래":"down"}[m[1]])
    match = re.fullmatch(r"(?:계산기(?:에서)?\s*|calculate\s+)?([0-9]+)\s*(더하기|빼기|곱하기|나누기|[+*/×÷-])\s*([0-9]+)(?:\s*계산(?:해\s*줘)?)?", raw)
    if match:
        left, op, right = match.groups()
        op = {"더하기": "+", "빼기": "-", "곱하기": "*", "나누기": "/", "×": "*", "÷": "/"}.get(op, op)
        return plan(dict(app="calculator", action="calculate", text=left + op + right))
    match = re.fullmatch(r"(?:텍스트\s*편집기\s*새 문서에 (.+) 입력|editor new (.+))", raw)
    if match:
        return plan(dict(app="editor", action="new", text=match[1] or match[2]))
    match = re.fullmatch(r"(?:(?:브라우저에서 )?(https://\S+) 열기|browser open (https://\S+))", raw)
    if match:
        return plan(dict(app="browser", action="open", text=match[1] or match[2]))
    for alias, app in ALIASES.items():
        for verb, action in VERBS.items():
            if raw.lower() in (alias + " " + verb, verb + " " + alias):
                return plan(dict(app=app, action=action))
    raise ValueError("unsupported instruction")
