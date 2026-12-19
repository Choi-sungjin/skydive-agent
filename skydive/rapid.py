"""Small, interruptible commands for the local desktop. Never run model-provided code."""
import re


def direct_command(text, *, browser, apps, native=False):
    """Whole user utterances only. Do not extract commands from mixed prose or context."""
    key = re.sub(r"\s+", "", text.strip().casefold().rstrip("?!。."))
    if browser:
        if key in ("내리다","내려","내려줘","내려주세요","스크롤내려","스크롤내려줘"):
            return {"action":"scroll", "direction":"down"}
        if key in ("올리다","올려","올려줘","올려주세요","스크롤올려","스크롤올려줘"):
            return {"action":"scroll", "direction":"up"}
    if browser or native:
        for name, direction in (("아래", "down"), ("위", "up")):
            if re.fullmatch(name + r"로(?:스크롤(?:해(?:줘|주세요)?)?)?", key) or key == "scroll"+direction:
                return {"action":"scroll", "direction":direction}
    if browser:
        if key in ("새로고침", "새로고침해", "새로고침해줘", "새로고침해주세요", "리프레시", "리프레쉬", "refresh", "reload"):
            return {"action":"refresh"}
        if key in ("뒤로가기", "뒤로가", "뒤로가줘", "뒤로가주세요", "goback"):
            return {"action":"back"}
    for app, aliases in apps.items():
        if any(key == alias.replace(" ","") + ending for alias in aliases
               for ending in ("열어", "열어줘", "열어주세요", "켜", "켜줘", "켜주세요", "실행", "실행해줘")):
            return {"action":"launch", "app":app}
    return None


def once(goal, action):
    word = {"scroll":r"스크롤|내리|올리|scroll", "refresh":r"새로\s*고침|refresh|reload",
            "back":r"뒤로|go back"}[action]
    amount = r"(?:한\s*번만|1\s*번만|only once|just once|exactly once)"
    return bool(re.search(rf"{amount}\s*(?:{word})|(?:{word})\s*(?:을|를)?\s*{amount}",goal,re.I))


def wants_output(text):
    return bool(re.search(r"문서|메모|노트|저장|파인더|피디에프|텍스트\s*편집기|\b(?:note|pdf|textedit|finder|memo|document)\b",
                          text, re.I))


STEPS = ("note", "pdf", "browser", "show_note", "show_pdf")
HINT = """
For finished content prefer ONE deliver action over separate document calls. You choose the operations.
Return {"action":"deliver","text":"exact file content","steps":[...],"summary":"final answer"}.
Use only requested operations in user order: note creates TextEdit, pdf creates the same text in Preview,
browser refocuses the original page, show_note or show_pdf selects that file in Finder.
No repeats. The host checks each result before accepting summary. If new visual evidence is needed,
use one ordinary action instead. Do not perform conditional steps before the condition is met.
"""


LOCAL_HINT = """
Create files ONLY via {"action":"deliver","text":"file contents","steps":[...],"summary":"reply"}.
Choose ALL requested steps in user order. note=TextEdit, browser=return to page, pdf=Preview same text,
show_pdf/select PDF in Finder, show_note/select note in Finder. Use each at most once. Omit unrequested steps.
The host verifies each before replying. Use empty summary to continue if you need more evidence.
Copy user phrases verbatim. Reply in user language. A completed scroll in history must not be repeated.
"""


def finder_target(goal):
    """Only narrow a compact grammar for a single, explicit Finder object."""
    if len(re.findall(r"(?:finder|파인더)",goal,re.I))!=1 or re.search(r"둘 다|모두|각각|both|두 파일",goal,re.I):
        return None
    match=re.search(r"(pdf|피디에프|메모|노트|note)(?:를|을)?\s*(?:finder|파인더)(?:에서|로)",goal,re.I)
    if match:
        return "pdf" if match[1].casefold() in ("pdf","피디에프") else "note"
    return None


def paths(browser, remaining, prefix=(), *, reveal=None):
    """Enumerate valid prefixes for grammars that cannot express array-item dependencies."""
    if prefix:
        yield ",".join(prefix)
    if len(prefix)>=remaining-1:
        return
    for verb in STEPS:
        if verb in prefix or (verb=="browser" and (not browser or not prefix)):
            continue
        if verb.startswith("show_") and (verb[5:] not in prefix or (reveal and reveal!=verb[5:])):
            continue
        yield from paths(browser,remaining,(*prefix,verb),reveal=reveal)


def quoted_prefix(goal, latest):
    """Respect an explicit request to quote a short user utterance at the start."""
    if not latest or not re.fullmatch(r"[가-힣A-Za-z0-9 ]{1,48}[.!?]?",latest):
        return None
    if not re.search(r"(?:말한|말하는|발화|음성).{0,32}(?:그대로|원문).{0,12}(?:맨 앞|첫 ?줄|첫머리)(?:에|로)",goal):
        return None
    if re.search(r"하지 ?마|쓰지 ?마|제외|빼 ?줘",goal):
        return None
    return latest.rstrip(".!?").strip() or None


def schema(browser, *, compact=False, remaining=6, quote=None, repeat=False, reveal=None):
    props = dict(action={"type":"string","enum":["deliver"]}, text={"type":"string"},
                 steps={"type":"array","minItems":1,"maxItems":5 if browser else 4,
                        "items":{"type":"string","enum":[v for v in STEPS if browser or v!="browser"]}},
                 summary={"type":"string"})
    if quote:
        # Only user-entered literals. No page answer, extracted text or
        # model-generated content is ever supplied by this constraint.
        props["text"]["pattern"]="^"+quote+".*$"
        if repeat:
            props["summary"]["pattern"]=props["text"]["pattern"]
    if compact:
        props["steps"]={"type":"string","enum":list(paths(browser,remaining,reveal=reveal))}
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


def expand(cmd, remaining, source, *, compact=False):
    """Check the entire proposed run before writing anything. No clicks, typing, URLs or app IDs."""
    steps, text, answer = cmd["steps"], cmd["text"], cmd["summary"]
    if compact and type(steps) is str and len(steps)<=64:
        steps=steps.split(",")
    if (type(steps) is not list or not 1 <= len(steps) <= min(5, remaining-1)
            or any(type(s) is not str or s not in STEPS for s in steps)
            or len(set(steps)) != len(steps) or steps[0] not in ("note","pdf")
            or type(text) is not str or not 1 <= len(text.strip()) <= len(text) <= 5800
            or any(not c.isprintable() and c!="\n" for c in text)
            or type(answer) is not str or (answer and not answer.strip()) or len(answer)>3000
            or any(not c.isprintable() and c not in "\n\t" for c in answer)):
        raise ValueError("invalid_delivery")
    actions = []
    for step in steps:
        if step in ("pdf","note"):
            if step=="pdf" and "note" in steps[:len(actions)]:
                actions.append(dict(action="pdf",copy_note=True))
            else:
                actions.append(dict(action=step,text=text))
        elif step=="browser":
            if not source:
                raise ValueError("invalid_delivery")
            actions.append(dict(action="switch",target="browser"))
        elif step[5:] in steps[:len(actions)]:
            actions.append(dict(action="reveal",kind=step[5:]))
        else:
            raise ValueError("invalid_delivery")
    if answer:
        actions.append(dict(action="finish",summary=answer))
    return actions
