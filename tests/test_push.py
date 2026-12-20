"""Signed branch deliveries and immutable Git-range review."""
import asyncio
import hmac
import json
import os
import shutil
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from agent_platform.api.server import create_app
from agent_platform.projects.demo import seed_shop
from agent_platform.projects.source import git
from agent_platform.reports.comparison import compare_case
from agent_platform.reports.push import merge_push
from agent_platform.reports.storage import write_json
from agent_platform.workflows.contracts import OperationResult, Task
from agent_platform.workflows.dispatch import dispatch

ROOT = Path(__file__).resolve().parents[1]
SECRET = "local-webhook-fixture"
MODEL_REPLY = {"checkpoints": [], "references": [], "summary": "fixture", "comments": []}
HOOK = "/api/v1/github/webhook"


def send(client, before, after, *, delivery=None, secret=SECRET, **extra):
    data = {"ref": "refs/heads/main", "repository": {"full_name": "example/demo"},
            "before": before, "after": after, **extra}
    body = json.dumps(data).encode()
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": delivery or str(uuid4()),
               "X-Hub-Signature-256": "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()}
    return client.post(HOOK, content=body, headers=headers)


def commit(repo, title):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", title)
    return git(repo, "rev-parse", "HEAD").decode().strip()


def setup_project(root, project):
    target = root / "projects" / project
    shutil.copytree(ROOT / "projects" / project, target, ignore=shutil.ignore_patterns("repository"))
    manifest = target / "project.json"
    data = json.loads(manifest.read_bytes())
    data.update(github_repository="example/demo", github_push_branches=["main"])
    write_json(manifest, data)
    return manifest


class PushTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.manifest = setup_project(self.root, "node-demo")
        self.repo = self.manifest.parent / "app"

    def test_exact_range_including_multiple_commits_and_dirty_checkout(self):
        git(self.repo, "init", "-b", "main")
        shared = self.repo / "shared.py"
        shared.write_text("value=23\n")
        base = commit(self.repo, "base")
        source = self.repo / "client.py"
        source.write_text("import shared\nprint(shared.value)\n")
        commit(self.repo, "first")
        other = self.repo / "other.py"
        other.write_text("print(9)\n")
        head = commit(self.repo, "second")
        source.write_text("local edits\n")
        shared.unlink()
        patch_file = self.root / "changes.diff"
        patch_file.write_bytes(git(self.repo, "diff", "--no-renames", base, head))
        task = Task(mode="push", project="node-demo", base_sha=base, head_sha=head, preview=True)
        with patch("agent_platform.static.review.api_key", side_effect=AssertionError("Unexpected model call")):
            preview = asyncio.run(dispatch(self.root, task))
            self.assertEqual(preview.outcome, "preview")
            self.assertEqual(preview.data["diff"]["changed_files"], ["client.py", "other.py"])
            self.assertEqual(preview.data["diff"]["referenced_files"], ["shared.py"])
            self.assertEqual(preview.data["groups"][0]["files"], ["client.py", "shared.py"])
            supplied = task.model_copy(update={"diff_file": "changes.diff"})
            self.assertEqual(asyncio.run(dispatch(self.root, supplied)).data["files"], preview.data["files"])
            patch_file.write_bytes(b"")
            with self.assertRaises(ValueError):
                asyncio.run(dispatch(self.root, supplied))
        self.assertEqual(source.read_text(), "local edits\n")
        self.assertFalse(shared.exists())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").decode().strip(), head)

    def test_signed_push_routing_and_delivery_deduplication(self):
        before, after = "a"*40, "b"*40
        fake = AsyncMock(return_value=OperationResult("passed", {}))
        with patch.dict(os.environ, {"GITHUB_WEBHOOK_SECRET": SECRET}), patch(
                "agent_platform.workflows.local.LocalQueue.execute", fake), patch(
                "agent_platform.workflows.local.LocalQueue.notifications", AsyncMock()), TestClient(create_app(self.root)) as c:
            self.assertEqual(send(c, before, after, secret="bad").status_code, 401)
            for args in ({"ref": "refs/tags/v1"}, {"ref": "refs/heads/skip"}, {"deleted": True},
                         {"created": True}, {"repository": {"full_name": "another/owner"}}):
                self.assertEqual(send(c, before, after, **args).json()["status"], "ignored")
            self.assertEqual(send(c, "0"*40, after).json()["reason"], "no_base_commit")
            self.assertEqual(send(c, before, "0"*40).json()["reason"], "branch_deleted")
            self.assertEqual(send(c, before, before).json()["reason"], "unchanged")
            self.assertEqual(send(c, "bad", after).status_code, 422)
            delivery = str(uuid4())
            first = send(c, before, after, delivery=delivery, forced=True, installation={"id": 7})
            self.assertEqual(first.status_code, 202)
            item = first.json()
            self.assertEqual(send(c, before, after, delivery=delivery).json()["id"], item["id"])
            self.assertEqual(c.get(item["url"]).json()["mode"], "push")
            self.assertEqual(c.get("/api/v1/regressions/" + item["id"]).json()["base_sha"], before)
            job = c.app.state.worker.store.get(item["id"])
            self.assertEqual(job["github"]["ref"], "refs/heads/main")
            self.assertTrue(job["github"]["forced"])
            self.assertEqual(job["request"]["head_sha"], after)
            self.assertEqual(fake.await_count, 1)

    def test_comparison_respects_effective_assertion_and_preserves_failure_when_partial(self):
        def case(step_id, status, inputs="a"):
            return {"comparison_step": step_id, "status": status, "input_sha256": inputs,
                    "steps": [{"id": step_id, "expected": "ready", "status": status}]}
        left, right = case("step-2", "passed"), case("step-5", "assertion_failed")
        self.assertEqual(compare_case(left, right), ("regression_candidate", "outcome"))
        self.assertEqual(compare_case(left, case("step-4", "passed", "b"))[0], "input_changed")
        report = {"status": "failed", "requested": {"base": "a", "head": "b"},
                  "sides": {"base": {"status": "passed", "sandbox_destroyed": True},
                            "head": {"status": "assertion_failed", "sandbox_destroyed": True}},
                  "results": [{"id": "check", "status": "regression_candidate", "base": left, "head": right}]}
        merge_push(report, {"status": "completed_with_errors"})
        self.assertEqual(report["status"], "inconclusive")
        self.assertEqual(report["confirmed_failures"], ["check"])


@unittest.skipUnless(os.getenv("TEST_VISUAL_SANDBOX") == "1", "requires local OpenSandbox and Chromium image")
class PushIntegration(unittest.TestCase):
    def test_webhook_to_two_sandboxes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            setup_project(root, "shop-regression")
            shutil.copytree(ROOT / "shop_demo", root / "shop_demo")
            demo = seed_shop(root)
            with patch.dict(os.environ, {"GITHUB_WEBHOOK_SECRET": SECRET}), patch(
                    "agent_platform.static.review.api_key", return_value="fixture"), patch(
                    "agent_platform.static.review.ask_json", AsyncMock(return_value=MODEL_REPLY)), patch(
                    "agent_platform.reports.project_markdown.api_key", return_value="fixture"), patch(
                    "agent_platform.reports.project_markdown.ask_json", AsyncMock(return_value={
                        "observations": [{"evidence_id": "push.static", "text": "核对改动范围"}], "follow_up": []})), \
                    TestClient(create_app(root)) as client:
                url = send(client, demo["base"], demo["head"]).json()["url"]
                for _ in range(600):
                    job = client.get(url).json()
                    if job["state"] not in {"running", "queued"}:
                        break
                    time.sleep(.25)
                self.assertEqual(job["state"], "finished", job.get("error"))
                self.assertEqual(job["verdict"], "failed")
                self.assertEqual(job["confirmed_failures"], ["checkout-discount"])
                self.assertEqual(job["incremental"]["changed_files"], ["backend/server.py"])
                self.assertEqual(job["incremental"]["event"]["ref"], "refs/heads/main")
                self.assertEqual(client.app.state.worker.store.pending_notifications(), [])
                self.assertIn("push.static", client.get(job["artifacts"]["markdown"]).text)
                self.assertEqual(client.get(job["artifacts"]["static"]).json()["head_sha"], demo["head"])
                self.assertEqual(len({v["sandbox_id"] for v in job["sides"].values()}), 2)
                self.assertTrue(all(v["sandbox_destroyed"] for v in job["sides"].values()))
                self.assertEqual(client.get(url + "/artifacts/head/checkout-discount.zip").status_code, 200)

    def test_shared_ai_plan_without_fixed_suite(self):
        from test_visual_sandbox import ModelFixture
        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), ModelFixture) as server:
            root = Path(tmp).resolve()
            manifest = setup_project(root, "node-demo")
            config = json.loads(manifest.read_bytes())
            del config["suite"]
            write_json(manifest, config)
            repo = manifest.parent / "app"
            git(repo, "init", "-b", "main")
            before = commit(repo, "before")
            with (repo / "server.cjs").open("ab") as stream:
                stream.write(b"\n// same API\n")
            after = commit(repo, "after")
            server.frames = []
            def choose(facts):
                if "initial" in facts:
                    return {"cases": [{"id": "check", "title": "Check", "interaction": True, "goal": "ready",
                                       "expected": ["ready"]}]}
                if not facts["history"]:
                    return {"action": "click", "target": facts["state"]["controls"][0]["id"], "note": "check"}
                return {"action": "verify", "note": "ready"}
            server.choose = choose
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            env = {"VISION_API_URL": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                   "VISION_MODEL": "fixture", "VISION_API_KEY": ""}
            try:
                with patch.dict(os.environ, env), patch("agent_platform.static.review.api_key", return_value="fixture"), \
                        patch("agent_platform.static.review.ask_json", AsyncMock(return_value=MODEL_REPLY)):
                    task = Task(mode="push", project="node-demo", base_sha=before, head_sha=after, summary_ai=False)
                    result = asyncio.run(dispatch(root, task))
            finally:
                server.shutdown()
                thread.join()
            self.assertEqual(result.outcome, "passed", result.data.get("stages"))
            self.assertEqual(sum("initial" in facts for facts, _ in server.frames), 1)
            self.assertEqual(result.data["results"][0]["status"], "passed")
            self.assertTrue(all(v["sandbox_destroyed"] for v in result.data["sides"].values()))
