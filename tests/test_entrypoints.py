import asyncio
import json
import os
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_platform.api.operations import review_task
from agent_platform.api.schemas import AppCheck, FullCheck
from agent_platform.api.server import create_app
from agent_platform.cli import parse_args, task_from_args
from agent_platform.execution.visual.planning import study
from agent_platform.persistence.sqlite import JobStore
from agent_platform.persistence.versions import history, publish, version_path
from agent_platform.projects.config import load_project
from agent_platform.projects.source import tree_archive
from agent_platform.reports.verdict import assess
from agent_platform.workflows.contracts import Task, OperationResult
from agent_platform.workflows.dispatch import dispatch
from agent_platform.workflows.local import LocalQueue

ROOT = Path(__file__).resolve().parents[1]


class Contracts(unittest.TestCase):
    def test_entrypoints(self):
        from file_agent import FileAgent, Memory, execute, main
        from create_sandbox import create_sandbox
        from agent_platform.workflows import resolve_scan_target, run_full_check
        for symbol in (FileAgent, Memory, execute, main, create_sandbox, resolve_scan_target, run_full_check):
            self.assertTrue(callable(symbol))
        self.assertEqual(parse_args(["hello.py"]).action, "run")
        for cmd in ("app-check", "full-check"):
            args = parse_args([cmd, "shop-demo"])
            self.assertEqual(task_from_args(cmd, args, ROOT).mode, "combined")
        self.assertEqual(review_task(AppCheck(operation="app_check", path="shop-demo")).mode, "dynamic")
        self.assertEqual(review_task(FullCheck(operation="full_check", path="shop-demo")).mode, "combined")
        with self.assertRaises(ValidationError):
            Task(project="shop-demo", mode="dynamic", diff_file="demo.diff")
        with self.assertRaises(ValidationError):
            Task(project="test", mode="compare", base_sha="a"*40)
        with self.assertRaises(ValidationError):
            Task(project="test", mode="combined", required_goals=[{"id": "a", "goal": "one"}]*2)

    def test_no_history(self):
        profile = load_project(ROOT, "node-demo")
        with patch.dict(os.environ, {"ACCEPTANCE_PREVIOUS_RUN": "old"}):
            context = study(profile, tree_archive(profile.root), None)
        self.assertNotIn("previous_run", context)
        self.assertNotIn("retained_cases", context)

    def test_complete_first(self):
        static = {"status": "success"}
        checks = [{"status": "assertion_failed", "id": "discount"},
                  {"status": "needs_input", "id": "login"}]
        def verdict():
            return assess(static, {"status": "failed"}, {"checks": checks})
        self.assertEqual(verdict()["status"], "incomplete")
        self.assertEqual(verdict()["confirmed_failures"], ["discount"])
        checks[1]["required"] = False
        self.assertEqual(verdict()["status"], "failed")
        checks[0]["status"] = "passed"
        result = assess(static, {"status": "inconclusive", "execution": "needs_input"}, {"checks": checks})
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["coverage"]["optional_missing"], ["login"])
        self.assertEqual(assess({"status": "skipped"}, {"status": "passed"}, {"checks": checks})["status"], "passed")
        self.assertEqual(assess({"status": "completed_with_errors"}, {"status": "passed"},
                                {"checks": checks})["status"], "incomplete")

    def test_versions_preserve_old_and_verify(self):
        with TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            summary.write_text("first", encoding="utf8")
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda n: publish(summary, f"version {n}", "test"), range(5)))
            self.assertEqual(len(history(summary)), 6)
            self.assertEqual(version_path(summary, 1).read_text(), "first")
            self.assertEqual(version_path(summary, 6).read_bytes(), summary.read_bytes())
            with self.assertRaises(RuntimeError):
                publish(summary, "offline", "fallback", protect_latest=True)
            version_path(summary, 2).write_bytes(b"changed")
            with self.assertRaises(ValueError):
                version_path(summary, 2)

    def test_api_legacy_upgrade_preview_and_download(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("print(1)\n")
            store = JobStore(root)
            with store.database() as db:
                db.execute("""CREATE TABLE jobs (id TEXT PRIMARY KEY,operation TEXT,request TEXT,status TEXT,
                              created_at TEXT,started_at TEXT,finished_at TEXT,outcome TEXT,
                              reports TEXT DEFAULT '{}',warnings TEXT DEFAULT '[]',error TEXT)""")
            with TestClient(create_app(root)) as client:
                for url, body in [("/api/v1/jobs", {"operation": "static_scan", "path": "app.py"}),
                                  ("/api/v2/tasks", {"mode": "static", "project": "app.py"})]:
                    response = client.post(url, json=dict(body, preview=True))
                    self.assertEqual(response.status_code, 202, response.text)
                    for _ in range(100):
                        job = client.get(response.headers["location"]).json()
                        if job.get("status", job.get("state")) == "finished":
                            break
                        time.sleep(.02)
                    else:
                        self.fail(job)
                    path = job["reports"]["json"]["url"] if "reports" in job else job["artifacts"]["json"]
                    self.assertEqual(client.get(path).json()["reviewable_count"], 1)
                    self.assertEqual(client.get(path.replace("/json", "/secrets")).status_code, 404)
                self.assertEqual(client.post("/api/v2/tasks", json={"mode": "static",
                                 "project": "../x"}).status_code, 422)
            self.assertFalse((root / ".file-agent.sqlite3").exists())


class LocalExecution(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_does_not_stop_queue(self):
        with TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp))
            store.initialize()
            queue = LocalQueue(store)
            first = queue.submit(Task(project="a", mode="static"))
            second = queue.submit(Task(project="b", mode="static"))
            started = asyncio.Event()
            async def run(job):
                if job["id"] == first["id"]:
                    started.set()
                    await asyncio.sleep(60)
                return OperationResult("success", {})
            with patch.object(queue, "execute", run):
                loop = asyncio.create_task(queue.serve())
                try:
                    await asyncio.wait_for(started.wait(), 3)
                    queue.cancel(first["id"])
                    for _ in range(100):
                        if store.get(second["id"])["status"] == "finished":
                            break
                        await asyncio.sleep(.01)
                    self.assertEqual(store.get(first["id"])["status"], "cancelled")
                    self.assertEqual(store.get(second["id"])["status"], "finished")
                finally:
                    loop.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await loop

    async def test_matching_preview_and_paths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.py").write_text("value=2\n")
            (root / "edit.diff").write_text("--- a/main.py\n+++ b/main.py\n@@ -1 +1 @@\n-value=1\n+value=2\n")
            args = parse_args(["scan", ".", "--diff-file", "edit.diff", "--preview"])
            req = task_from_args("scan", args, root)
            result = await dispatch(root, req)
            self.assertEqual(result.data["diff"]["changed_files"], ["main.py"])
            self.assertEqual(result.outcome, "preview")
            with patch("agent_platform.workflows.dispatch.acceptance", AsyncMock(return_value=(
                    Path(tmp) / "report.json", {"status": "passed"}))) as call:
                for path in ["shop-demo", "projects/shop-demo/project.json", "shop_demo", "shop_demo/shop_spec.json"]:
                    await dispatch(ROOT, Task(mode="dynamic", project=path))
                    self.assertEqual(call.await_args.args[1].config.id, "shop-demo")
                self.assertEqual(call.await_count, 4)
