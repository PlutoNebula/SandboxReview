import asyncio
import json
import os
import shutil
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from agent_platform.api.server import create_app
from agent_platform.execution.context import SideContext, recover
from agent_platform.llm.routing import decode_action
from agent_platform.persistence.archive import validate
from agent_platform.persistence.versions import history, publish
from agent_platform.projects.demo import seed_shop
from agent_platform.reports.storage import write_json
from agent_platform.static.scheduler import run_groups
from agent_platform.workflows.combined import publish_review

ROOT = Path(__file__).resolve().parents[1]


class ArchiveTests(unittest.TestCase):
    def test_agent_tools_validate_goals(self):
        def call(goals):
            tool = {"name": "app_check", "arguments": json.dumps({"path": "shop-demo", "required_goals": goals})}
            return decode_action({"choices": [{"message": {"tool_calls": [{"type": "function", "function": tool}]}}]})
        goal = {"id": "check", "goal": "verify total"}
        self.assertEqual(call([goal])[1]["required_goals"], [goal])
        with self.assertRaises(RuntimeError):
            call([goal, goal])

    def test_ask_uses_same_headless_workflow(self):
        import sqlite3
        from contextlib import closing
        from agent_platform.cli import execute, parse_args
        from agent_platform.memory import Memory
        from agent_platform.workspace import FileAgent

        goals = [{"id": "cart", "goal": "verify quantity"}]
        route = AsyncMock(return_value=("app_check", {"path": "shop_demo", "required_goals": goals}))
        data = {"status": "passed", "ai_summary": {}, "sandbox": {}, "static": {}}
        combined = AsyncMock(return_value=(ROOT / "reports" / "mock.json", data))
        with closing(sqlite3.connect(":memory:")) as db, patch("agent_platform.cli.route", route), patch(
                "agent_platform.cli.run_full_check", combined):
            status = asyncio.run(execute(FileAgent(ROOT, Memory(db)), parse_args(["ask", "check shop_demo"])))
            self.assertEqual(status, 0)
            combined.assert_awaited_once()
            self.assertFalse(combined.await_args.kwargs["interactive"])
            self.assertEqual(combined.await_args.kwargs["required_goals"], goals)

    def test_interrupted_publish_keeps_version(self):
        from agent_platform.persistence import versions
        with TemporaryDirectory() as temp:
            target = Path(temp) / "summary.md"
            publish(target, "original", "test")
            save = versions._atomic

            def atomic(path, content):
                if path == target:
                    raise OSError("write failure")
                save(path, content)

            with patch.object(versions, "_atomic", atomic), self.assertRaises(OSError):
                publish(target, "new", "test")
            self.assertEqual(len(history(target)), 1)
            self.assertEqual(target.read_text(), "original")

    def test_summary_fallback_and_mixed_evidence(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "reports" / "project" / "one" / "1"
            dynamic = {"status": "passed", "project": "project", "attempt": 1, "run_id": "one",
                       "checks": [{"id": "x", "feature": "x", "status": "passed"}],
                       "sides": {"single": {"status": "passed"}}, "sandbox_destroyed": True}
            path = run / "report.json"
            write_json(path, dynamic)
            with patch("agent_platform.workflows.combined.summarize", AsyncMock(return_value={"status": "error"})):
                _, combined = asyncio.run(publish_review(root, root / "spec", root, root / "reports" / "full",
                    ({"status": "skipped"}, {}, True), ({"status": "passed", "report_path": str(path)}, dynamic, True)))
            self.assertEqual(combined["status"], "passed")
            self.assertEqual(combined["summary_status"], "fallback")
            self.assertTrue(history(run / "combined.md")[0]["fallback"])
            validate(run, dynamic)
            with self.assertRaises(ValueError):
                validate(run, dict(dynamic, run_id="two"))
            path.write_text("edited")
            with self.assertRaises(ValueError):
                validate(run, dynamic)

    def test_crash_recovery_keeps_orphan_evidence(self):
        with TemporaryDirectory() as temp, patch("agent_platform.execution.context.tempfile.gettempdir", return_value=temp):
            archive = Path(temp) / "reports"
            session = SideContext(archive / "project" / "one" / "1" / "single")
            with session.active():
                write_json(session.files / "evidence.json", {"status": "partial"})
                asyncio.run(recover(archive))
                self.assertTrue(session.files.exists())
            asyncio.run(recover(archive))
            self.assertFalse(session.temp.exists())
            self.assertTrue((archive / "recovered" / session.token / "evidence.json").exists())

    def test_frame_retry_does_not_repeat_click(self):
        from types import SimpleNamespace
        from agent_platform.execution.visual.channel import Channel
        files = SimpleNamespace(write_file=AsyncMock(), read_bytes=AsyncMock(
            side_effect=[OSError("dropped"), b'{"seq":1,"ok":true}']))
        with TemporaryDirectory() as temp:
            channel = Channel(SimpleNamespace(files=files), Path(temp), {})
            self.assertTrue(asyncio.run(channel.exchange({"action": "click"}))["ok"])
            files.write_file.assert_awaited_once()
            self.assertEqual(files.read_bytes.await_count, 2)
            self.assertEqual(channel.evidence["diagnostics"][0]["seq"], 1)

    def test_independent_queue_concurrency(self):
        concurrent = peak = 0
        done = []
        async def visit(group):
            nonlocal concurrent, peak
            concurrent += 1
            peak = max(peak, concurrent)
            await asyncio.sleep(.01)
            done.append(group)
            concurrent -= 1
        asyncio.run(run_groups(range(7), visit, 2))
        self.assertEqual(peak, 2)
        self.assertEqual(sorted(done), list(range(7)))

    @unittest.skipUnless(os.getenv("TEST_VISUAL_SANDBOX") == "1", "requires local OpenSandbox and Chromium image")
    def test_v2_compare_and_legacy_downloads(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = Path("projects/shop-regression")
            shutil.copytree(ROOT / project, root / project, ignore=shutil.ignore_patterns("repository"))
            shutil.copytree(ROOT / "shop_demo", root / "shop_demo")
            commits = seed_shop(root)
            with TestClient(create_app(root)) as client:
                self.assertEqual(client.get("/api/v1/health").status_code, 200)
                response = client.post("/api/v2/tasks", json={"mode": "compare", "project": "shop-regression",
                    "base_sha": commits["base"], "head_sha": commits["head"], "summary_ai": False})
                self.assertEqual(response.status_code, 202, response.text)
                url = response.headers["location"]
                for _ in range(600):
                    task = client.get(url).json()
                    if task["state"] not in ("queued", "running"):
                        break
                    time.sleep(.25)
                self.assertEqual(task["state"], "finished", task.get("error"))
                self.assertEqual(task["verdict"], "failed")
                self.assertEqual(client.get(task["view"]).status_code, 200)
                self.assertEqual(client.get(url + "/summaries").json()[0]["version"], 1)
                old = "/api/v1/regressions/" + task["id"]
                self.assertEqual(client.get(old).json()["verdict"], "failed")
                self.assertEqual(client.get("/regressions/" + task["id"]).status_code, 200)
                self.assertEqual(client.get(old + "/summary").content, client.get(url + "/summaries/1").content)
                self.assertEqual(client.get(old + "/report").json()["status"], "failed")
                for label in ("base", "head"):
                    self.assertTrue(client.get(url + f"/artifacts/{label}/evidence.json").json()["sandbox_destroyed"])
                trace = "/artifacts/head/checkout-discount.zip"
                blob = client.get(old + trace)
                self.assertTrue(blob.content.startswith(b"PK"), blob.content[:128])
                self.assertEqual(client.get(url + trace).content, blob.content)
                self.assertEqual(client.get(url + "/artifacts/head/unknown").status_code, 404)
                archive = root / "reports" / "shop-regression" / task["id"] / "1"
                (archive / "head/artifacts/checkout-discount.zip").write_bytes(b"corrupted")
                self.assertEqual(client.get(url + trace).status_code, 409)
                self.assertEqual(client.get(old + trace).status_code, 409)
