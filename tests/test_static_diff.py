import asyncio
import difflib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_platform.api.operations import execute_job
from agent_platform.api.schemas import FullCheck, StaticScan
from agent_platform.cli import parse_args
from agent_platform.static.grouping import ScanOptions
from agent_platform.static.incremental import diff_inventory, review_scopes
from agent_platform.static.review import run_scan


class DiffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.repo = self.workspace / "repo"
        self.repo.mkdir()
        self.diff = self.workspace / "review.diff"
        self.diff.touch()

    def file(self, name, body):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def change(self, name, before, after, context=3):
        self.file(name, after)
        with self.diff.open("a", encoding="utf-8") as stream:
            stream.writelines(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                                   "a/" + name, "b/" + name, n=context))

    def scope(self, excludes=()):
        return diff_inventory(self.workspace, self.repo, excludes, self.diff)

    def test_shared_reference_joins_queues_without_following_unrelated_imports(self):
        self.file("lib/shared.py", "from .hidden import other\n")
        self.file("lib/hidden.py", "other = 1\n")
        self.file("unused.py", "value = 1\n")
        self.file("caller.py", "import first\n")
        prefix = "from lib.shared import value as x\nimport unused\nprint(unused.value)\n"
        self.change("first.py", prefix + "print(0)\n", prefix + "print(x)\n")
        self.change("lib/second.py", "from . import shared\n", "from . import shared\nprint(shared.value)\n")
        self.change("standalone.py", "old = 1\n", "new = 2\n")
        _, info, sources, groups = self.scope()
        self.assertEqual(set(sources), {"first.py", "lib/second.py", "lib/shared.py", "standalone.py"})
        self.assertEqual([g["files"] for g in groups],
                         [["first.py", "lib/second.py", "lib/shared.py"], ["standalone.py"]])
        self.assertEqual(info["diff"]["referenced_files"], ["lib/shared.py"])
        self.assertEqual(info["diff"]["references"][0]["lines"], [4])
        self.assertEqual(info["files"][0]["changed_ranges"], [[4, 4]])
        self.assertEqual(info["total_insertions"], 3)
        self.assertEqual(info["total_deletions"], 2)

    def test_vue_typescript_and_commonjs_local_imports(self):
        for name in ["src/math/index.ts", "src/CardView.vue", "src/helper.js", "src/unused.ts"]:
            self.file(name, "export default 1\n")
        start = ("<script setup>\nimport { total as calc } from '@/math'\n"
                 "import CardView from './CardView.vue'\nimport other from './unused'\n"
                 "const helper = require('./helper')\n")
        self.change("src/Page.vue", start + "</script>\n", start +
                    "const sum = calc(helper.x) // other()\n</script>\n<template><card-view /></template>\n")
        _, info, _, groups = self.scope()
        self.assertEqual(info["diff"]["referenced_files"], ["src/CardView.vue", "src/helper.js", "src/math/index.ts"])
        self.assertEqual(len(groups), 1)

    def test_dotted_imports_cycles_and_multiline_arguments(self):
        self.file("lib/unrelated.py", "x = 1\n")
        imports = "import lib.tool\nimport lib.unrelated\n"
        self.change("a.py", imports + "lib.tool.run(\n    1)\n", imports + "lib.tool.run(\n    2)\n")
        self.change("lib/tool.py", "import a\n", "import a\nrun = a.handle\n")
        _, info, sources, groups = self.scope()
        self.assertEqual(set(sources), {"a.py", "lib/tool.py"})
        caller = review_scopes(info, sources)["lib/tool.py"]["links"][0]
        self.assertIn("lib.tool.run(", caller["caller"])
        self.assertIn("2)", caller["caller"])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(info["diff"]["references"]), 2)

    def test_vue_handler_expression_and_java_class(self):
        self.file("src/list.ts", "export function refresh() {}\n")
        self.file("src/utils/Counter.java", "package utils;\nclass Counter {}\n")
        self.change("src/Page.vue", "import {refresh} from './list'\n",
                    "import {refresh} from './list'\n<button @click=\"refresh()\">Update</button>\n")
        self.change("src/Main.java", "import utils.Counter;\n", "import utils.Counter;\nclass Main { Counter c; }\n")
        _, info, _, groups = self.scope()
        self.assertEqual(info["diff"]["referenced_files"], ["src/list.ts", "src/utils/Counter.java"])
        self.assertEqual(len(groups), 2)

    def test_multiple_hunks_non_ascii_git_paths_and_deletions(self):
        self.file("新 文件.py", "a = 1\nb = 3\nc = 4\n")
        self.diff.write_text(
            '--- "a/\\346\\226\\260 \\346\\226\\207\\344\\273\\266.py"\n'
            '+++ "b/\\346\\226\\260 \\346\\226\\207\\344\\273\\266.py"\n'
            "@@ -1 +1 @@\n-a = 0\n+a = 1\n@@ -3 +3 @@\n-c = 3\n+c = 4\n\\ No newline at end of file\n"
            "--- a/removed.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-import ghost\n", encoding="utf-16")
        _, info, sources, groups = self.scope()
        self.assertEqual(list(sources), ["新 文件.py"])
        self.assertEqual(next(f for f in info["files"] if f["will_review"])["changed_ranges"], [[1, 1], [3, 3]])
        self.assertEqual(info["total_deletions"], 3)
        self.assertEqual(len(groups), 1)

    def test_deleted_line_no_neighbour_reference_and_rename_with_changes(self):
        self.file("util.py", "value = 1\n")
        self.change("trim.py", "import util\nold = 1\nprint(util.value)\n", "import util\nprint(util.value)\n")
        self.file("after.py", "new = 1\n")
        with self.diff.open("a", encoding="utf-8") as stream:
            stream.write("--- a/before.py\n+++ b/after.py\n@@ -1 +1 @@\n-old = 1\n+new = 1\n")
        _, _, sources, groups = self.scope()
        self.assertEqual(set(sources), {"trim.py", "after.py"})
        self.assertEqual(len(groups), 2)

    def test_only_added_files_allowed_by_existing_filters(self):
        self.file(".gitignore", "ignored.py\n")
        for name in ("ignored.py", "excluded.py", "big.py", "other.py"):
            self.file(name, "a" * 5000 if name == "big.py" else "data = 1\n")
        body = "import ignored, excluded, big, other\n"
        self.file("new.py", body)
        self.diff.write_text("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+" + body, encoding="utf-8")
        _, info, sources, _ = self.scope(("excluded.py",))
        self.assertEqual(set(sources), {"new.py", "other.py"})
        self.assertEqual(info["files"][0]["status"], "added")

    async def test_invalid_or_outdated_diff_never_falls_back_to_full_scan(self):
        self.file("app.py", "real = 0\n")
        with patch("agent_platform.static.review.api_key") as key:
            for body in ["invalid", "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+stale\n",
                         "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n",
                         "--- a/../app.py\n+++ b/../app.py\n@@ -1 +1 @@\n-a\n+b\n"]:
                self.diff.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError):
                    await run_scan(self.workspace, self.repo, self.workspace / "reports",
                                   options=ScanOptions(diff_file=self.diff))
            with self.assertRaises(ValueError):
                diff_inventory(self.workspace, self.repo, (), "../review.diff")
            key.assert_not_called()

    async def test_empty_or_binary_only_patch_skips_model(self):
        self.file("regular.py", "x = 1\n")
        with patch("agent_platform.static.review.api_key") as key:
            for data in ("", "diff --git a/x b/x\nBinary files a/x and b/x differ\n"):
                self.diff.write_text(data, encoding="utf-8")
                path, _ = await run_scan(self.workspace, self.repo, self.workspace / "reports",
                                         options=ScanOptions(diff_file=self.diff))
                self.assertEqual(json.loads(path.read_bytes())["status"], "skipped")
            key.assert_not_called()

    async def test_model_scope_restricted_even_when_planner_requests_an_unrelated_file(self):
        self.file("shared.py", "value = 2\n")
        self.file("unused.py", "unrelated = True\n")
        self.change("app.py", "import shared\n", "import shared\nx = shared.value\n")
        self.change("separate.js", "a()\n", "b()\n")
        requests = []

        async def answer(key, prompt, data, **kwargs):
            requests.append(data)
            if "preview" in data:
                return {"checkpoints": [], "references": [{"path": "separate.js"}, {"path": "unused.py"}]}
            return {"comments": []}

        with patch("agent_platform.static.review.api_key", return_value="test"), patch(
                "agent_platform.static.review.ask_json", side_effect=answer):
            output, ok = await run_scan(self.workspace, self.repo, self.workspace / "reports",
                                        options=ScanOptions(diff_file="review.diff", batch_size=1))
        report = json.loads(output.read_bytes())
        self.assertTrue(ok)
        self.assertEqual(len(report["groups"]), 2)
        self.assertEqual(report["summary"]["files_reviewed"], 3)
        self.assertEqual(report["batch"]["strategy"], "by-reference")
        self.assertNotIn("unused.py", str(requests))
        plans = [r for r in requests if "preview" in r]
        self.assertEqual([r["related_paths"] for r in plans], [["app.py", "shared.py"], ["separate.js"]])
        self.assertTrue(all(g["planning"] == "shared" for g in report["groups"]))
        self.assertEqual([ref["path"] for r in requests for ref in r.get("references", [])], ["shared.py"])
        self.assertIn("x = shared.value", next(r["diff"]["links"][0]["caller"] for r in requests
                                              if r.get("path") == "shared.py"))

    async def test_parallel_queues_review_members_in_order_with_plan_fallback(self):
        self.file("lib.py", "value = 1\n")
        self.change("app.py", "import lib\n", "import lib\nx = lib.value\n")
        self.change("other.py", "x = 0\n", "x = 1\n")
        events = []
        ready = asyncio.Event()

        async def answer(key, prompt, data, **kwargs):
            if "path" not in data:
                queue = data["related_paths"][0]
                events.append(("plan", queue))
                if queue == "app.py":
                    await asyncio.wait_for(ready.wait(), 2)
                else:
                    ready.set()
                    raise RuntimeError("Bad queue plan")
                return {"checkpoints": []}
            if "preview" in data:
                return {"checkpoints": []}
            events.append(("start", data["path"]))
            await asyncio.sleep(0)
            events.append(("finish", data["path"]))
            return {"comments": []}

        with patch("agent_platform.static.review.api_key", return_value="test"), patch(
                "agent_platform.static.review.ask_json", side_effect=answer):
            output, ok = await run_scan(self.workspace, self.repo, self.workspace / "reports",
                                        options=ScanOptions(diff_file=self.diff, concurrency=2))
        report = json.loads(output.read_bytes())
        self.assertTrue(ok)
        self.assertEqual(report["status"], "completed_with_warnings")
        self.assertEqual(report["summary"]["files_reviewed"], 3)
        self.assertEqual([q["planning"] for q in report["groups"]], ["shared", "per-file"])
        self.assertLess(events.index(("finish", "app.py")), events.index(("start", "lib.py")))

    async def test_cli_and_http_share_diff_option(self):
        self.change("app.py", "a=0\n", "a=1\n")
        self.file("other.py", "b=1\n")
        for command in ["scan", "app-check", "full-check"]:
            self.assertEqual(parse_args([command, "repo", "--diff", "review.diff"]).diff_file, "review.diff")
        job = StaticScan(operation="static_scan", path="repo", diff_file="review.diff", preview=True)
        result = await execute_job(self.workspace, job)
        self.assertEqual(json.loads(result.reports["json"].read_bytes())["reviewable_count"], 1)
        self.assertEqual(FullCheck(operation="full_check", path="repo", diff="review.diff").options(), job.options())
