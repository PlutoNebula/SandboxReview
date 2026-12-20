import hmac
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from opensandbox.exceptions import SandboxConnectionException

from agent_platform.api.server import create_app
from agent_platform.integrations.github import GitHub
from agent_platform.persistence.sqlite import JobStore
from agent_platform.workflows.contracts import Task
from agent_platform.workflows.local import LocalQueue
from agent_platform.workflows.contracts import OperationResult
from agent_platform.projects.config import load_project
from agent_platform.reports.comparison import compare_case
from agent_platform.reports.project_markdown import render
from agent_platform.workflows.acceptance import acceptance

WORKSPACE = Path(__file__).resolve().parents[1]


class ComparisonTests(unittest.TestCase):
    def test_checks_same_assertion_and_same_input(self):
        step = {"id": "amount", "status": "passed", "actual": "¥90", "expected": "¥90"}
        base = {"status": "passed", "input_sha256": "same", "steps": [step]}
        head = {"status": "assertion_failed", "input_sha256": "same",
                "steps": [{**step, "actual": "¥100", "status": "assertion_failed"}]}
        self.assertEqual(compare_case(base, head), ("regression_candidate", "amount"))
        self.assertEqual(compare_case(base, {**head, "input_sha256": "changed"})[0], "input_changed")
        self.assertEqual(compare_case(base, {**head, "status": "incomplete"})[0], "inconclusive")
        self.assertEqual(compare_case(base, {**head, "steps": [{**head["steps"][0], "id": "other"}]})[0], "inconclusive")


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_sandbox_connection_failure_is_distinct_from_application_failure(self):
        with TemporaryDirectory() as temporary:
            with patch("agent_platform.execution.project_run.start_sandbox",
                       side_effect=SandboxConnectionException("All connection attempts failed")):
                path, report = await acceptance(WORKSPACE, load_project(WORKSPACE, "node-demo"),
                                                archive_root=Path(temporary), use_ai=False)
            evidence = json.loads((path.parent / "single" / "evidence.json").read_bytes())
            self.assertEqual(report["status"], "inconclusive")
            self.assertEqual(report["sides"]["single"]["status"], "sandbox_unavailable")
            self.assertIsNone(evidence["sandbox_id"])
            self.assertEqual(evidence["error"]["code"], "CONNECTION")
            summary = path.with_name("summary.md").read_text(encoding="utf-8")
            self.assertIn("无法连接 OpenSandbox", summary)
            self.assertIn("opensandbox-file-agent", summary)

    async def test_summary_rejects_unknown_evidence_and_accepts_saved_id(self):
        report = {"name": "Example", "status": "inconclusive", "counts": {}, "results": [], "sides": {
            "head": {"commit": "a" * 40, "status": "startup_error", "failed_processes": ["ready"],
                     "sandbox_destroyed": True, "evidence": "head/evidence.json", "artifacts": {}}}}
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            model = AsyncMock()
            with patch("agent_platform.reports.project_markdown.api_key", return_value="mock"), patch(
                    "agent_platform.reports.project_markdown.ask_json", model):
                model.return_value = {"observations": [{"evidence_id": "invented", "text": "待检查"}], "follow_up": []}
                self.assertEqual(await render(report, folder), "fallback")
                self.assertNotIn("invented", (folder / "summary.md").read_text(encoding="utf-8"))
                model.return_value["observations"][0]["evidence_id"] = "head.execution"
                self.assertNotEqual(await render(report, folder), "fallback")
                self.assertIn("[head.execution](head/evidence.json)", (folder / "summary.md").read_text(encoding="utf-8"))


class GitHubTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_run_can_finish_after_current_run_without_rewriting_its_check(self):
        checks = {}

        def handler(request):
            endpoint = request.url.path
            payload = json.loads(request.content) if request.content else {}
            if request.method == "GET":
                sha = endpoint.split("/")[-2]
                return httpx.Response(200, json={"check_runs": [check for check in checks.values() if check["head_sha"] == sha]})
            if request.method == "POST":
                check_id = len(checks) + 1
                checks[check_id] = {**payload, "id": check_id, "app": {"id": 42}}
                return httpx.Response(201, json={"id": check_id})
            check_id = int(endpoint.split("/")[-1])
            self.assertNotIn("head_sha", payload)
            checks[check_id].update(payload)
            return httpx.Response(200, json={"id": check_id})

        base = {"github": {"repository": "example/shop", "installation": 1}, "state": "running",
                "check_id": None, "verdict": None}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            github = GitHub(client, "42", Path("unused"))
            with patch.object(github, "token", AsyncMock(return_value="temporary")):
                old = {**base, "id": uuid4(), "head_sha": "a" * 40}
                current = {**base, "id": uuid4(), "head_sha": "b" * 40}
                old_id = await github.publish(old)
                current_id = await github.publish({**current, "state": "finished", "verdict": "passed"})
                self.assertEqual(await github.publish({**old, "state": "finished", "verdict": "failed"}), old_id)
        self.assertEqual(len(checks), 2)
        self.assertEqual(checks[old_id]["conclusion"], "failure")
        self.assertEqual(checks[current_id]["conclusion"], "success")
        self.assertEqual(checks[current_id]["head_sha"], "b" * 40)


class LocalQueueTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name))
        self.store.initialize()
        self.request = Task(mode="compare", project="shop-regression", base_sha="a"*40, head_sha="b"*40)

    def test_restart_retains_pending_and_fences_old_attempt(self):
        self.store.add(self.request)
        job = self.store.claim()
        other = self.store.add(self.request)
        self.store.initialize()
        self.assertEqual(self.store.get(job["id"])["status"], "interrupted")
        self.assertEqual(self.store.claim()["id"], other["id"])
        self.store.retry(job["id"])
        retry = self.store.claim()
        self.assertEqual(retry["attempt"], 2)
        self.assertFalse(self.store.finish(job, "finished"))
        self.store.cancel(job["id"])
        self.assertFalse(self.store.finish(retry, "finished"))
        self.assertEqual(self.store.get(job["id"])["status"], "cancelled")

    def test_signed_webhook_delivery_is_idempotent(self):
        secret = "integration-test-secret"
        body = json.dumps({"action": "synchronize", "repository": {"full_name": "example/shop"},
                           "installation": {"id": 42}, "pull_request": {"number": 8, "base": {"sha": "a" * 40},
                                                                         "head": {"sha": "b" * 40}}}).encode()
        headers = {"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": str(uuid4()),
                   "X-Hub-Signature-256": "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()}
        with patch.dict(os.environ, {"GITHUB_WEBHOOK_SECRET": secret}):
            project = load_project(WORKSPACE, "shop-regression")
            project.config.github_repository = "example/shop"
            with TemporaryDirectory() as temp, patch("agent_platform.interfaces.acceptance_api.catalog", return_value=[project]), \
                    TestClient(create_app(Path(temp))) as client:
                path = "/api/v1/github/webhook"
                self.assertEqual(client.post(path, content=body).status_code, 401)
                first = client.post(path, headers=headers, content=body)
                duplicate = client.post(path, headers=headers, content=body)
                self.assertEqual(first.status_code, 202)
                self.assertEqual(first.json()["id"], duplicate.json()["id"])
                self.assertEqual(first.json()["head_sha"], "b" * 40)
                status = client.get(f"/api/v1/regressions/{first.json()['id']}")
                self.assertEqual(status.json()["head_sha"], "b" * 40)

    def test_completion_keeps_pending_check_when_an_earlier_update_is_in_flight(self):
        self.store.add(self.request, delivery=str(uuid4()), github={"repository": "example/repo", "installation": 1})
        job = self.store.claim()
        self.assertEqual(self.store.pending_notifications(), [job["id"]])
        self.assertTrue(self.store.finish(job, "finished", OperationResult("passed", {})))
        self.store.notification_result(job, check_id=42)
        self.assertEqual(self.store.pending_notifications(), [job["id"]])
        completion = self.store.get(job["id"])
        self.assertEqual((completion["status"], completion["check_id"]), ("finished", 42))
        self.store.notification_result(completion, check_id=42)
        self.assertFalse(self.store.pending_notifications())


if __name__ == "__main__":
    unittest.main()
