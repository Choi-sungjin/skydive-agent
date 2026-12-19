"""The on-device model can change its plan. A checklist cannot execute any actions."""
import json
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from skydive import checklist, live


class LocalPlanTests(TestCase):
    def test_only_action_names_can_be_suggested(self):
        state = dict(goal="작업", documents=False)
        for bad in ([], ["note"], ["shell"], [{"action":"open"}], ["open"]*13):
            with patch("skydive.drivers.query", return_value={"tasks":bad}), self.assertRaises(ValueError):
                checklist.propose("ollama-vl", state, Event())

    def test_advice_cannot_approve_or_hide_available_choices(self):
        state = dict(allowed=["switch","observe","blocked","finish"], windows={"browser":"owned"})
        schema = live.control_schema(state)
        before = set(state["allowed"])
        history = [dict(action="open",ok=True),dict(action="switch",ok=False)]
        checklist.prioritize(["open","switch","note"], history, state, schema)
        self.assertEqual(state["your_remaining_tasks"],["switch","note"])
        self.assertEqual(state["your_next_feasible_action"],"switch")
        self.assertEqual(before,set(state["allowed"]))
        self.assertNotIn("note",state["allowed"])
        self.assertEqual(live.parse_action('{"action":"observe"}',state["allowed"]), {"action":"observe"})

    def test_switch_back_instead_of_reopening_existing_site(self):
        state = dict(allowed=["open","switch","observe","pdf","blocked"], verified=["note"],
                     active="note", sites={1:"url"}, sequences=True, windows={"browser":"owned","note":"editor"},
                     history=[dict(action="open",site=1,ok=True),dict(action="note",ok=True)])
        rows = live.control_schema(state)["anyOf"]
        names = [r["properties"]["action"]["enum"][0] for r in rows]
        self.assertNotIn("open",names)
        self.assertIn("copy_note",str(rows))
        self.assertIn("switch",names)
        self.assertIn("observe",names)

    def test_exact_export_never_rewrites_an_existing_note(self):
        for goal in ("메모를 PDF로 만들어 줘", "메모를 그대로 피디에프로", "Export the note as PDF"):
            state = dict(allowed=["pdf","blocked"], verified=["note"], sequences=True, goal=goal)
            rows = live.control_schema(state)["anyOf"]
            self.assertEqual(len(rows),2)
            self.assertIn("copy_note",rows[0]["properties"])
            self.assertNotIn("text",rows[0]["properties"])
        state["goal"] = "메모와 별도로 PDF 요약문을 작성해 줘"
        self.assertEqual(len(live.control_schema(state)["anyOf"]),3)

    def test_ephemeral_visual_memory_is_bounded_and_never_an_action_argument(self):
        memory = []
        for i in range(10):
            raw = json.dumps(dict(action="observe", remember=str(i)))
            self.assertEqual(live.parse_action(raw, ["observe"], memory=memory), dict(action="observe"))
        self.assertEqual(memory, list("456789"))
        with self.assertRaises(live.Fault):
            live.parse_action(raw, ["observe"])
        for bad in (None, {}, "x"*801):
            raw = json.dumps(dict(action="observe",remember=bad))
            with self.assertRaises(live.Fault):
                live.parse_action(raw, ["observe"], memory=memory)
        self.assertEqual(memory, list("456789"))
