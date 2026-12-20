"""Optional integration test. Uses real OpenSandbox/Chromium and a loopback vision fixture."""

import asyncio
import base64
import json
import os
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_platform.execution.artifacts import digest
from agent_platform.projects.config import load_project
from agent_platform.workflows.acceptance import acceptance

ROOT = Path(__file__).resolve().parents[1]


class ModelFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        content = request["messages"][1]["content"]
        facts = json.loads(content[0]["text"])
        jpeg = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1])
        self.server.frames.append((facts, jpeg))
        decision = self.server.choose(facts)
        result = {"choices": [{"message": {"content": json.dumps(decision)}}]}
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(os.getenv("TEST_VISUAL_SANDBOX") == "1", "requires local OpenSandbox and Chromium image")
class LiveBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def run_demo(self, project, choose, *, otp=None):
        with TemporaryDirectory(dir=ROOT) as temp, ThreadingHTTPServer(("127.0.0.1", 0), ModelFixture) as server:
            server.frames = []
            server.choose = choose
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            env = {"VISION_API_URL": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                   "VISION_MODEL": "fixture", "VISION_API_KEY": ""}
            profile = load_project(ROOT, project)
            if otp:
                # A third, entirely config-driven application, with no handwritten test suite.
                root = Path(temp)
                web = root / "app"
                web.mkdir()
                (web / "README.md").write_text("Verify an isolated test account.", encoding="utf-8")
                (web / "index.html").write_text(
                    '<input autocomplete="one-time-code" id="otp"><output>waiting</output>'
                    '<script>document.querySelector("input").oninput=e=>{'
                    'if(e.target.value.length===6) document.querySelector("output").textContent="accepted"}</script>',
                    encoding="utf-8")
                spec = root / "projects" / "verify" / "project.json"
                spec.parent.mkdir(parents=True)
                spec.write_text(json.dumps({"id": "verify", "name": "Verification", "repository": "app",
                    "runtime": "python", "image": profile.config.image, "browser_url": "http://127.0.0.1:3000",
                    "services": [{"id": "web", "ready": "http://127.0.0.1:3000/",
                                  "argv": ["python3", "-m", "http.server", "3000"]}]}), encoding="utf-8")
                profile = load_project(root, "verify")
            try:
                with patch.dict(os.environ, env), patch("agent_platform.reports.project_markdown.api_key",
                                                       side_effect=RuntimeError("offline summary")):
                    path, report = await acceptance(ROOT, profile, archive_root=Path(temp),
                        review={"status": "success", "comments": [{"title": "检查交互后的页面更新", "path": "app.js"}]})
            finally:
                await asyncio.to_thread(server.shutdown)
                worker.join()
            side = path.parent / "single"
            evidence = json.loads((side / "evidence.json").read_bytes())
            self.assertTrue(evidence["sandbox_destroyed"])
            self.assertEqual(evidence["processes"]["playwright"]["exit_code"], 0, evidence.get("error"))
            self.assertGreaterEqual(len(server.frames), 3)
            self.assertTrue(server.frames[0][0]["description"])
            self.assertEqual(server.frames[0][0]["findings"][0]["id"], "s1")
            for facts, jpeg in server.frames:
                self.assertTrue(jpeg.startswith(b"\xff\xd8"))
                frame = (facts.get("initial") or facts["state"])["frame"]
                self.assertEqual(jpeg, (side / "artifacts" / frame).read_bytes())
                self.assertEqual(digest(jpeg), evidence["artifacts"][frame]["sha256"])
            self.assertNotEqual(digest(server.frames[0][1]), digest(server.frames[-1][1]), evidence.get("error"))
            for item in evidence["cases"]:
                if item["status"] == "assertion_failed":
                    self.assertTrue(zipfile.is_zipfile(side / "artifacts" / (item["id"] + ".zip")))
            if otp:
                self.assertTrue(evidence["verification_used"])
                self.assertNotIn(otp, json.dumps(server.frames, default=lambda _: None))
                for item in path.parent.rglob("*"):
                    if item.is_file():
                        self.assertNotEqual(item.suffix, ".zip")
                        self.assertNotIn(otp.encode(), item.read_bytes())
            return report, evidence

    async def test_replan_bad_target_then_click_real_node_button(self):
        def choose(facts):
            if "initial" in facts:
                return {"cases": [{"id": "status", "title": "状态", "interaction": True, "goal": "显示 ready",
                    "finding_ids": ["s1"], "expected": ["ready"],
                    "responses": [{"method": "GET", "path": "/api/status", "status": 200}]}]}
            state = facts["state"]
            if not facts["history"]:
                return {"action": "click", "target": 79, "note": "模拟失效控件"}
            if "ready" not in state["texts"]:
                return {"action": "click", "target": state["controls"][0]["id"], "note": "检查状态"}
            return {"action": "verify", "note": "核验接口和页面"}

        report, evidence = await self.run_demo("node-demo", choose)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(evidence["cases"][0]["steps"][0]["status"], "rejected")

    async def test_shop_incorrect_expectation_produces_trace(self):
        def choose(facts):
            if "initial" in facts:
                return {"cases": [{"id": "add", "title": "购物车金额", "interaction": True,
                                   "goal": "加入陶瓷杯", "expected": ["¥999.00"]}]}
            if not facts["interaction_observed"]:
                button = next(x for x in facts["state"]["controls"] if "加入" in x["label"] and "陶瓷杯" in x["label"])
                return {"action": "click", "target": button["id"], "note": "加入陶瓷杯"}
            return {"action": "verify", "note": "检查总额"}

        report, evidence = await self.run_demo("shop-demo", choose)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(evidence["cases"][0]["status"], "assertion_failed")
        self.assertIn("¥29.00", evidence["cases"][0]["steps"][-1]["actual"]["page"])

    async def test_user_confirmation_and_test_code_are_separated_from_model(self):
        def choose(facts):
            if "initial" in facts:
                return {"cases": [{"id": "code", "title": "验证", "interaction": True,
                                   "goal": "测试账号", "expected": ["accepted"]}]}
            if not facts["history"]:
                return {"action": "confirm", "note": "继续验证模拟账户吗？"}
            if facts["history"][-1].get("answer") == "yes":
                return {"action": "otp", "target": 1, "note": "填写测试验证码"}
            return {"action": "verify", "note": "检查验证结果"}

        code = "651807"
        with patch("agent_platform.execution.visual.controller.consult", side_effect=["yes", code]) as prompt:
            report, evidence = await self.run_demo("node-demo", choose, otp=code)
        self.assertEqual(prompt.await_count, 2)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(evidence["cases"][0]["steps"][0]["answer"], "yes")
