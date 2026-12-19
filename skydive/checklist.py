"""A small model writes its own checklist. It cannot execute or expand a grant."""
from . import drivers
import json

VERBS = ("open","switch","click","type","scroll","refresh","back","observe","note","pdf","reveal","move_text")
INSTRUCTIONS = """Decompose this user request into requested desktop operations in their original order.
Return a JSON object with a short list named tasks. Each item is an operation name, without arguments.
Use only operations needed by the user. open opens a numbered website. switch returns to an already open app.
note creates a memo. pdf creates a PDF. reveal selects a file in Finder. Observe is for waiting on changes only.
Visible results of each operation are checked automatically. Do not add a click to check them.
This is a tentative checklist, not execution. Never invent goals, assume a fixed task, or use tools.
"""


def propose(profile, state, stopped):
    allowed = [verb for verb in VERBS if verb not in ("note", "pdf", "reveal") or state["documents"]]
    schema = dict(type="object", properties={"tasks":dict(type="array", minItems=1, maxItems=12,
                   items=dict(type="string", enum=allowed))}, required=["tasks"], additionalProperties=False)
    response = drivers.query(profile, INSTRUCTIONS + json.dumps(state, ensure_ascii=False),
                             stopped=stopped, schema=schema)
    tasks = response.get("tasks") if isinstance(response, dict) else None
    if type(tasks) is not list or not 1 <= len(tasks) <= 12 or not all(v in allowed for v in tasks):
        raise ValueError("invalid_checklist")
    return tasks, drivers.last_model()


def remaining(tasks, history):
    todo = list(tasks)
    for item in history:
        if item["ok"] and item["action"] in todo:
            todo.remove(item["action"])
    return todo

def prioritize(tasks, history, state, schema):
    """Reorder suggestions only. The live model still chooses the operation and all arguments."""
    todo = remaining(tasks, history)
    rows = schema["anyOf"]
    def name(row):
        return row["properties"]["action"]["enum"][0]
    suggested = next((v for v in todo if any(name(r) == v for r in rows)), None)
    if not todo and any(name(r) == "finish" for r in rows):
        suggested = "finish"
    rows.sort(key=lambda r: name(r) != suggested)
    state["allowed"] = list(dict.fromkeys(name(r) for r in rows))
    state["your_remaining_tasks"] = todo
    state["your_next_feasible_action"] = suggested
