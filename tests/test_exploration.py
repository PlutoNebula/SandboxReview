import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from agent_platform.execution.visual.assertions import intermediate_step, verify
from agent_platform.execution.visual.controller import run_case
from agent_platform.execution.visual.planning import Decision, make_plan, previous_cases
from agent_platform.execution.visual.recovery import Exploration


def page(index, text, width=1100):
    return {"frame": f"{index}.jpg", "text": text, "texts": [text], "requests": [],
            "viewport": {"width": width}, "regions": [{"id": "r1", "text": text}, {"id": "r2", "text": ""}],
            "controls": [{"id": 1, "label": "Menu" if width == 1100 else "Orders", "disabled": False}]}


GOAL = {"id": "order", "title": "Order", "goal": "Find the new order", "interaction": True,
        "primary": True, "outcome": "Order in list", "proof": ["dom"],
        "expected": [], "responses": [], "finding_ids": []}


class ExplorationTests(unittest.IsolatedAsyncioTestCase):
    async def test_return_to_initial_view_uses_all_three_frames(self):
        pages = [page(1, "Open"), page(2, "Closed"), page(3, "Open")]
        pages[1]["controls"][0]["label"] = "Reopen"
        steps = [{"frame": p["frame"], "page": p, "status": "passed", "action": a}
                 for p, a in zip(pages, ["click", "click", "verify"])]
        goal = {**GOAL, "goal": "Close and reopen", "outcome": "Open again", "proof": ["dom", "control"]}
        self.assertIs(intermediate_step(goal, steps), steps[1])
        model = AsyncMock()
        model.ask.side_effect = [
            {"verdict": "met", "observation": "Restored", "visual": "Closed then open", "refs": goal["proof"]},
            {"verdict": "met", "surface": "Panel", "region_id": "r1", "quote": "Open", "observation": "Open again"}]
        result = await verify(model, goal, steps, [], [], None, b"A", b"C", middle_jpeg=b"B")
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["actual"]["middle_frame"], "2.jpg")
        for call in model.ask.await_args_list:
            self.assertEqual(call.kwargs, {"before": b"A", "intermediate": b"B"})
        self.assertIsNone(intermediate_step({**goal, "proof": ["dom", "http"]}, steps))

    async def test_wrong_area_rejected_then_rediscovered_in_live_context(self):
        channel = Mock(report={"cases": []}, evidence={})
        channel.observe = AsyncMock(side_effect=[(state, b"jpg") for state in [
            page(2, "Notice 42"), page(3, "Notice 42"), page(4, "Notice 42", 1440), page(5, "Order 42", 1440)]])
        model = AsyncMock()
        judge = {"verdict": "met", "visual": "42", "observation": "Present", "refs": ["dom"]}
        confirm = {"verdict": "met", "surface": "List", "region_id": "r2", "quote": "42", "observation": "42"}
        model.ask.side_effect = [
            {"action": "click", "target": 1}, {"action": "verify"}, judge, confirm,
            {"action": "wide"}, {"action": "hover", "target": 1}, {"action": "verify"}, judge,
            {**confirm, "region_id": "r1"}]
        case = await run_case(channel, model, GOAL, (page(1, "Home"), b"jpg"), 8)
        self.assertEqual(case["status"], "passed")
        self.assertEqual(case["steps"][1]["status"], "incomplete")
        self.assertEqual(case["steps"][2]["recovery"]["frame"], "2.jpg")
        self.assertEqual(case["steps"][3]["recovery"]["new_controls"], ["Orders"])
        self.assertEqual([call.args[0]["action"] for call in channel.observe.await_args_list],
                         ["click", "wait", "wide", "hover"])

    async def test_blocked_is_reconsidered_but_bounded(self):
        channel = Mock(report={"cases": []}, evidence={})
        channel.observe = AsyncMock(return_value=(page(2, "Nothing"), b"jpg"))
        model = AsyncMock()
        model.ask.return_value = {"action": "blocked", "note": "Missing entry"}
        result = await run_case(channel, model, GOAL, (page(1, "Nothing"), b"jpg"), 10)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(model.ask.await_count, 2)
        self.assertIn("recovery", model.ask.await_args.args[1])

    async def test_old_record_cannot_replace_a_required_new_input(self):
        channel = Mock(report={"cases": []}, evidence={})
        channel.observe = AsyncMock(return_value=(page(2, "Order 42"), b"jpg"))
        model = AsyncMock()
        model.ask.side_effect = [{"action": "click", "target": 1}, {"action": "verify"}]
        case = await run_case(channel, model, GOAL, (page(1, "Orders"), b"jpg"), 2, fresh_input=True)
        self.assertEqual(case["status"], "incomplete")
        self.assertEqual(case["steps"][1]["status"], "rejected")
        self.assertNotIn("actual", case["steps"][1])

    async def test_preserve_old_contracts_and_extend_coverage(self):
        model = AsyncMock()
        model.ask.return_value = {"cases": [{**GOAL, "id": "payment"}], "sources": [1]}
        context = {"description": "payment", "findings": [], "retained_cases": [GOAL], "max_cases": 2}
        result = await make_plan(model, context, page(1, "Home"), b"jpg")
        self.assertEqual(result["cases"][0], GOAL)
        self.assertEqual(model.ask.await_args.args[1]["max_cases"], 1)
        self.assertEqual(result["cases"][1]["id"], "payment")
        self.assertEqual(result["sources"], {"payment": "payment"})

    async def test_legacy_input_prerequisite_survives_failed_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            uid = "f" * 32
            root = Path(tmp).resolve()
            profile = SimpleNamespace(config=SimpleNamespace(id="demo", max_cases=2),
                                      manifest=root / "projects/demo/project.json")
            path = root / "reports/demo" / uid / "1"
            (path / "single").mkdir(parents=True)
            (path / "report.json").write_text(json.dumps({"run_id": uid, "project": "demo", "results": []}))
            (path / "single/plan.json").write_text(json.dumps({"cases": [GOAL]}))
            steps = [{"action": a, "status": "passed"} for a in ["fill", "press"]]
            (path / "single/evidence.json").write_text(json.dumps({"cases": [{"id": "order", "steps": steps}]}))
            with self.assertRaises(ValueError):
                previous_cases(profile, "../demo")
            context = previous_cases(profile, uid)
            model = AsyncMock()
            model.ask.return_value = {"cases": [{**GOAL, "id": "unsupported"}], "sources": [99]}
            plan = await make_plan(model, {**context, "findings": [], "max_cases": 2}, page(1, "Home"), b"jpg")
            self.assertEqual(plan["cases"], [{**GOAL, "fresh_input": True}])

    def test_repeated_poll_does_not_prove_progress(self):
        exploration = Exploration()
        state = dict(page(1, "Record"), requests=[{"path": "/status", "status": 200}])
        exploration.observe({"action": "verify", "frame": "1", "status": "incomplete"}, state, state)
        self.assertIsNotNone(exploration.reject(Decision(action="verify"), state))
        self.assertIsNone(exploration.reject(Decision(action="verify"), page(2, "Received")))

    def test_no_repeated_ineffective_click_or_duplicate_submission(self):
        exploration = Exploration()
        state = page(1, "Form")
        for action in [Decision(action="press", target=1, value="Enter"), Decision(action="click", target=1)]:
            self.assertIsNone(exploration.reject(action, state))
            exploration.observe(dict(action.model_dump(), status="passed", frame="a"), state, state)
            self.assertIsNotNone(exploration.reject(action, state))
        self.assertIsNone(exploration.reject(Decision(action="hover", target=1), state))
