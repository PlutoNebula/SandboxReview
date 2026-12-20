import unittest
from unittest.mock import AsyncMock

from agent_platform.execution.services import StageError
from agent_platform.execution.visual.assertions import collect_proof, verify
from agent_platform.execution.visual.model_bridge import (
    SAMPLE,
    check_response,
    prepare_request,
)
from agent_platform.execution.visual.planning import make_plan


class OutcomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.before = {"text": "Start", "texts": ["Start"], "frame": "a",
                       "controls": [{"id": 1, "label": "Menu", "expanded": "false"}]}
        self.after = {"text": "Start", "texts": ["Start"], "frame": "b",
                      "controls": [{"id": 1, "label": "Menu", "expanded": "true"}]}
        self.steps = [{"page": self.before, "frame": "a", "action": "click"},
                      {"page": self.after, "frame": "b", "action": "verify"}]
        self.goal = {"id": "menu", "title": "Menu", "goal": "Open the menu", "primary": True,
                     "outcome": "Menu visibly opens", "proof": ["control"], "interaction": True,
                     "expected": [], "responses": []}
        self.model = AsyncMock()
        self.model.ask.return_value = {"verdict": "met", "visual": "Drawer open",
                                       "observation": "Expanded changed", "refs": ["control"]}

    async def check_goal(self):
        return await verify(self.model, self.goal, self.steps, [], [], None, b"first", b"last")

    async def test_button_change_needs_two_images_and_real_attribute_delta(self):
        judge = self.model.ask.return_value
        self.model.ask.side_effect = [judge, {"verdict": "met", "surface": "Toolbar", "quote": "Menu",
                                               "observation": "Button expanded"}, judge, judge]
        result = await self.check_goal()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(self.model.ask.await_args.kwargs["before"], b"first")
        self.assertEqual(self.model.ask.await_args.args[-1], b"last")
        self.after["controls"] = self.before["controls"]
        self.assertEqual((await self.check_goal())["status"], "incomplete")

    async def test_missing_quote_or_surface_disagreement_cannot_pass(self):
        for verdict, quote in (("met", "Invented row"), ("uncertain", "Menu"), ("not_met", "Menu")):
            with self.subTest(verdict=verdict):
                self.model.ask.side_effect = [self.model.ask.return_value, {
                    "verdict": verdict, "surface": "Other panel", "quote": quote, "observation": "Inspect again"}]
                self.assertEqual((await self.check_goal())["status"], "incomplete")

    async def test_no_override_of_hard_requirement_or_invented_citation(self):
        self.goal["expected"] = ["$100"]
        self.assertEqual((await self.check_goal())["status"], "assertion_failed")
        self.goal["expected"] = []
        self.model.ask.return_value["refs"] = ["invented"]
        self.assertEqual((await self.check_goal())["status"], "incomplete")

    async def test_evidence_alone_does_not_override_contradictory_visuals(self):
        self.model.ask.return_value["verdict"] = "not_met"
        self.assertEqual((await self.check_goal())["status"], "assertion_failed")

    def test_transport_and_input_echo_do_not_prove_a_return_value(self):
        self.steps[0].update(action="fill", value="echo")
        self.after.update(texts=["Start", "echo"], sockets=[{"direction": "in", "path": "/a"}])
        failed = {"method": "GET", "path": "/api", "resource": "fetch", "status": 200, "ok": False}
        proof = collect_proof(self.goal, self.steps, [failed], [], None)
        for key in ("socket", "http", "dom", "model", "sample"):
            self.assertNotIn(key, proof)

    def test_random_marker_requires_tool_and_reply_and_rendered_result(self):
        calls = [{"delivered": True, "http_status": 200, "tools": ["open_url"]},
                 {"delivered": True, "http_status": 200, "sample_in_request": True, "sample_in_response": True}]
        self.assertNotIn("sample", collect_proof(self.goal, self.steps, [], calls, "R12"))
        self.after["text"] = "Result R12"
        self.assertIn("sample", collect_proof(self.goal, self.steps, [], calls, "R12"))

    async def test_incomplete_primary_plan_rejected(self):
        self.model.ask.return_value = {"cases": [{**self.goal, "primary": False}]}
        with self.assertRaises(StageError):
            await make_plan(self.model, {"findings": [], "max_cases": 1}, self.before, b"frame")

    def test_app_model_limited_to_local_read_only_tools(self):
        payload = prepare_request({"model": "other", "messages": [], "tools": [
            {"name": "execute"}, {"name": "open_url"}], "max_tokens": 999999, "url": "untrusted"})
        self.assertEqual(payload["tools"], [{"name": "open_url"}])
        self.assertNotIn("url", payload)
        data = {"content": [{"type": "tool_use", "name": "open_url", "input": {"url": SAMPLE}}]}
        self.assertEqual(check_response(data, "/v1/messages", {"open_url"}), ["open_url"])
        data["content"][0]["input"]["url"] = "https://example.org"
        with self.assertRaises(ValueError):
            check_response(data, "/v1/messages", {"open_url"})
