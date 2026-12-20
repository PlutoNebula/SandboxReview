import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx

from agent_platform.cli import execute, parse_args
from agent_platform.llm.client import complete
from agent_platform.memory import Memory
from agent_platform.reports.storage import write_json
from agent_platform.static.grouping import ScanOptions
from agent_platform.static.review import run_scan
from agent_platform.static.sources import inventory
from agent_platform.workflows.combined import action_evidence, run_full_check
from agent_platform.workspace import FileAgent

WORKSPACE = Path(__file__).resolve().parents[1]


class AppCheckTests(unittest.IsolatedAsyncioTestCase):
    def test_summary_separates_control_names_from_visible_text_assertions(self):
        step = {"frame": "frame-0002.jpg", "action": "verify", "status": "assertion_failed",
                "page": {"controls": [{"label": "Toggle"}, {"label": "Unrelated", "value": "private"}]},
                "actual": {"missing": ["Toggle", "Ready"]}}
        entry, = action_evidence([{"single": {"steps": [step]}}])
        self.assertEqual(entry["missing_body_text_in_control_labels"], ["Toggle"])
        self.assertEqual(entry["status"], "assertion_failed")
        self.assertNotIn("private", str(entry))

    async def test_no_path_runs_full_check_for_default(self):
        report_path = WORKSPACE / "reports" / "full" / "combined.json"
        report = {"status": "passed", "static": {}, "sandbox": {}, "ai_summary": {"summary": "完成"}}
        with closing(sqlite3.connect(":memory:")) as connection, patch(
                "agent_platform.workspace.sandbox_connection", side_effect=AssertionError("Unexpected credential lookup")), patch(
                "agent_platform.cli.run_full_check", AsyncMock(return_value=(report_path, report))) as full_check:
            agent = FileAgent(WORKSPACE, Memory(connection))
            self.assertEqual(await execute(agent, parse_args(["app-check"])), 0)
            self.assertEqual(agent.memory.get("last_full_report"), str(report_path))

        workspace, spec, target, output, _ = full_check.await_args.args
        self.assertEqual(workspace, WORKSPACE)
        self.assertEqual(spec, WORKSPACE / "projects" / "shop-demo" / "project.json")
        self.assertEqual(target, WORKSPACE / "shop_demo")
        self.assertEqual(output, WORKSPACE / "reports" / "full")

    async def test_full_check_preserves_both_stages_and_attempts_summary_after_static_error(self):
        with TemporaryDirectory(dir=WORKSPACE) as folder:
            workspace = Path(folder)
            source = workspace / "project.json"
            static_path = workspace / "static.json"
            sandbox_path = workspace / "dynamic.json"
            write_json(static_path, {"status": "completed_with_errors", "summary": {"files_reviewed": 1},
                                     "error": "HTTP 402"})
            write_json(sandbox_path, {"status": "passed", "checks": [{"status": "passed"}]})
            with patch("agent_platform.workflows.combined.run_scan", AsyncMock(return_value=(static_path, False))), patch(
                    "agent_platform.workflows.combined.check_app", AsyncMock(return_value=(sandbox_path, True))) as dynamic, patch(
                    "agent_platform.workflows.combined.summarize", AsyncMock(return_value={"status": "generated"})) as summarize:
                _, report = await run_full_check(workspace, source, workspace, workspace / "combined", workspace / "sandboxes")
            self.assertEqual(dynamic.await_args.kwargs["review"]["error"], "HTTP 402")
            summarize.assert_awaited_once()
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["static"]["files_reviewed"], 1)
            self.assertEqual(report["sandbox"]["checks_passed"], 1)
            self.assertEqual(report["ai_summary"]["status"], "generated")


class ModelReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_static_review_continues_after_request_failure(self):
        with TemporaryDirectory(dir=WORKSPACE) as folder:
            workspace = Path(folder).resolve()
            for name in ("first.py", "second.py", "third.py"):
                (workspace / name).write_text("value = 1\n", encoding="utf-8")
            responses = [{"checkpoints": []}, {"comments": []}, RuntimeError("HTTP 402"),
                         RuntimeError("HTTP 402"), {"checkpoints": []}, {"comments": []}]
            with patch("agent_platform.static.review.api_key", return_value="test-key"), patch(
                    "agent_platform.static.review.ask_json", AsyncMock(side_effect=responses)) as model:
                path, passed = await run_scan(workspace, workspace, workspace / "reports", options=ScanOptions(concurrency=1))
            report = json.loads(path.read_bytes())
            self.assertFalse(passed)
            self.assertEqual(model.await_count, 6)
            self.assertEqual(report["status"], "completed_with_errors")
            self.assertEqual(report["summary"]["chunks_attempted"], 3)
            self.assertEqual(report["summary"]["chunks_reviewed"], 2)
            self.assertEqual(report["summary"]["chunks_total"], 3)

    async def test_transient_rate_limit_is_retried(self):
        responses = iter((httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200, json={"ok": True})))
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: next(responses)))
        with patch("agent_platform.llm.client.httpx.AsyncClient", return_value=client), patch(
                "agent_platform.llm.client.asyncio.sleep", AsyncMock()) as sleep:
            self.assertEqual(await complete({}, key="test-key"), {"ok": True})
        sleep.assert_awaited_once_with(0)


class StaticInventoryTests(unittest.TestCase):
    def test_project_inventory_uses_file_tree_and_local_ignore_rules(self):
        with TemporaryDirectory(dir=WORKSPACE) as folder:
            workspace = Path(folder).resolve()
            project = workspace / "example"
            app = project / "app"
            app.mkdir(parents=True)
            (project / ".git").write_text("gitdir: ../unused-git-directory\n", encoding="utf-8")
            (project / ".gitignore").write_text("app/ignored.py\n", encoding="utf-8")
            (app / "visible.py").write_text("value = 1\n", encoding="utf-8")
            (app / "ignored.py").write_text("value = 2\n", encoding="utf-8")
            (app / ".env").write_text("PLACEHOLDER=value\n", encoding="utf-8")
            with patch("subprocess.run", side_effect=AssertionError("Static inventory invoked a subprocess")):
                root, _, sources = inventory(workspace, app, ())
            self.assertEqual(root, project)
            self.assertEqual(list(sources), ["app/visible.py"])
