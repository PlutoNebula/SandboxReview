import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from agent_platform.dynamic.service import project_spec
from agent_platform.execution.services import StageError
from agent_platform.execution.visual.controller import evaluate, run_case
from agent_platform.execution.visual.planning import Decision, Goal, make_plan, study
from agent_platform.llm.vision import Vision
from agent_platform.projects.config import load_project, local_url
from agent_platform.projects.source import tree_archive
from agent_platform.workflows.acceptance import acceptance

ROOT = Path(__file__).resolve().parents[1]
GOAL = {"id": "result", "goal": "check status", "title": "ready", "interaction": True,
        "expected": ["ready"], "responses": [], "finding_ids": []}
STATE = {"frame": "frame-0001.jpg", "text": "not ready", "texts": ["not ready"], "requests": [],
         "controls": [{"id": 1, "disabled": False, "otp": True}]}


class ValidationTests(unittest.TestCase):
    def test_service_urls_are_explicit_loopback_origins(self):
        for url in ("http://localhost:4321/api", "http://127.0.0.1:8080/"):
            self.assertEqual(local_url(url), url)
        for url in ("http://localhost", "http://localhost.example:4321/",
                    "http://user@localhost:4321", "http://0.0.0.0:4321/", "https://localhost:4321/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                local_url(url)

    def test_exact_visible_text_and_response_required(self):
        self.assertEqual(evaluate(GOAL, STATE, [])["status"], "assertion_failed")
        response = {"method": "GET", "path": "/status", "status": 200}
        goal = {**GOAL, "responses": [response]}
        ready = {**STATE, "texts": ["ready"]}
        self.assertEqual(evaluate(goal, ready, [])["status"], "assertion_failed")
        self.assertEqual(evaluate(goal, ready, [response])["status"], "passed")
        self.assertEqual(evaluate(goal, ready, [response, {**response, "status": 503}])["status"], "assertion_failed")

    def test_no_unrestricted_actions_or_empty_assertions(self):
        with self.assertRaises(ValidationError):
            Goal.model_validate({**GOAL, "expected": []})
        for action in ("eval", "goto", "passed", "shell", "get_key"):
            with self.assertRaises(ValidationError):
                Decision(action=action, note="test")
        with self.assertRaises(ValueError):
            Decision(action="fill", value="123456", target=1, note="test").validate_target(STATE["controls"])
        with self.assertRaises(ValueError):
            Decision(action="otp", target=2, note="test").validate_target(STATE["controls"])

    def test_description_and_review_loaded_without_script_or_source_snippets(self):
        profile = load_project(ROOT, "shop-demo")
        self.assertEqual(project_spec(profile.root / "shop_spec.json", ROOT), profile.manifest)
        data = study(profile, tree_archive(profile.root), {"status": "success", "comments": [
            {"title": "item state", "path": "foo.py", "start_line": 4, "evidence": "DO_NOT_SEND",
             "content": "password=private-value"}]})
        self.assertIn("购物", data["description"])
        self.assertEqual(data["findings"][0]["line"], 4)
        self.assertNotIn("DO_NOT_SEND", str(data))
        self.assertNotIn("private-value", str(data))

    def test_default_vision_uses_only_official_deepseek_endpoint(self):
        with patch.dict(os.environ, {"VISION_API_URL": "", "VISION_MODEL": "", "VISION_API_KEY": "",
                                     "DEEPSEEK_API_KEY": "test-secret"}):
            model = Vision.configured()
            self.assertEqual(model.url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(model.model, "deepseek-flash")
            self.assertEqual(model.key, "test-secret")
            self.assertNotIn("test-secret", repr(model))

    def test_no_credential_reuse_or_insecure_remote_endpoint(self):
        for url in ("https://model.invalid/v1/chat/completions", "http://model.invalid", "https://name:key@host"):
            with patch.dict(os.environ, {"VISION_MODEL": "demo", "VISION_API_URL": url, "VISION_API_KEY": "",
                                         "DEEPSEEK_API_KEY": "unrelated"}), self.assertRaises(StageError):
                Vision.configured()


class VisualLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_plan_repair_names_invalid_field_and_accepts_catalog(self):
        model = AsyncMock()
        catalog = {**GOAL, "expected": [f"item-{i}" for i in range(9)]}
        model.ask.side_effect = [{"cases": [{**GOAL, "expected": ["unwanted"] * 13}]}, {"cases": [catalog]}]
        plan = await make_plan(model, {"max_cases": 1, "findings": []}, STATE, b"jpeg")
        self.assertEqual(plan["cases"], [catalog])
        feedback = model.ask.await_args.args[1]["correction"]
        self.assertIn("cases.0.expected", feedback)
        self.assertNotIn("unwanted", feedback)

    async def test_vision_posts_frame_directly_and_records_provider_error(self):
        requests = []

        def handler(request):
            requests.append((request.method, request.url.path))
            self.assertEqual(json.loads(request.content)["model"], "deepseek-flash")
            return httpx.Response(402)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        vision = Vision("https://api.deepseek.com/chat/completions", "deepseek-flash", "test-secret")
        with patch("agent_platform.llm.vision.httpx.AsyncClient", return_value=client), self.assertRaisesRegex(StageError, "402"):
            await vision.ask("plan", {"initial": STATE}, b"frame")
        self.assertEqual(requests, [("POST", "/chat/completions")])
        self.assertEqual(vision.calls[0]["frame"], STATE["frame"])
        self.assertEqual(vision.calls[0]["http_status"], 402)
        self.assertNotIn("test-secret", str(vision.calls))

    async def test_missing_configuration_does_not_run_scripted_fallback(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"VISION_MODEL": "", "VISION_API_URL": "http://127.0.0.1:1234"}), patch(
                "agent_platform.execution.project_run.start_sandbox") as create, patch(
                "agent_platform.reports.project_markdown.api_key", side_effect=RuntimeError("offline")):
            path, result = await acceptance(ROOT, load_project(ROOT, "node-demo"), archive_root=Path(folder))
            self.assertEqual(result["sides"]["single"]["status"], "needs_input")
            self.assertEqual(result["status"], "inconclusive")
            self.assertIn("VISION_MODEL", path.with_name("summary.md").read_text(encoding="utf-8"))
            create.assert_not_called()

    async def test_invalid_plan_repaired_and_references_checked(self):
        model = AsyncMock()
        model.ask.side_effect = [{"cases": [{**GOAL, "finding_ids": ["invented"]}]}, {"cases": [GOAL]}]
        result = await make_plan(model, {"max_cases": 1, "findings": []}, STATE, b"jpeg")
        self.assertEqual(model.ask.await_count, 2)
        self.assertEqual(result["cases"], [GOAL])
        model.ask.side_effect = [{"cases": [GOAL, GOAL]}, {"cases": []}]
        with self.assertRaises(StageError):
            await make_plan(model, {"max_cases": 2, "findings": []}, STATE, b"jpeg")

    async def test_api_key_renewal_does_not_enter_payload(self):
        messages = []

        def handler(request):
            messages.append(json.loads(request.content))
            if len(messages) == 1:
                return httpx.Response(401)
            self.assertEqual(request.headers["Authorization"], "Bearer new-key")
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"verify"}'}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        model = Vision("https://example.invalid", "fixture", "old-key", True)
        with patch("agent_platform.llm.vision.httpx.AsyncClient", return_value=client), patch(
                "agent_platform.llm.vision.hidden_input", return_value="new-key"):
            await model.ask("instructions", STATE, b"abc")
        self.assertEqual(messages[0], messages[1])
        self.assertNotIn("-key", str(messages))
        image = messages[0]["messages"][1]["content"][1]["image_url"]["url"]
        self.assertEqual(base64.b64decode(image.split(",")[1]), b"abc")

    async def test_noninteractive_code_is_unresolved(self):
        class Channel:
            directory = ROOT

            def __init__(self):
                self.report = {"cases": []}

            def persist(self):
                pass

        model = AsyncMock()
        model.interactive = False
        model.ask.return_value = {"action": "otp", "target": 1, "note": "test"}
        result = await run_case(Channel(), model, GOAL, (STATE, b"jpeg"), 3)
        self.assertEqual(result["status"], "needs_input")
        self.assertNotIn("value", result["steps"][0])
