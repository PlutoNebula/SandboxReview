"""Incremental Head review and independent two-version browser checks."""
import asyncio
import subprocess
import tarfile
from uuid import uuid4

import httpx

from agent_platform.integrations.pull_context import fetch_pull, repository_name

from agent_platform.paths import REVIEW_REPORT_DIR
from agent_platform.projects.config import inside
from agent_platform.reporting.storage import write_json
from agent_platform.static.git_range import scan_range
from agent_platform.workflows.acceptance import acceptance
from agent_platform.workflows.contracts import OperationResult
from agent_platform.workflows.targets import goals_for, prepare_targets


async def review_range(workspace, profile, task, event=None):
    try:
        scan = await scan_range(workspace, profile, task)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        if task.preview or task.diff_file:
            raise
        # The browser result remains useful if the diff cannot be read.
        scan = {"status": "failed", "error": str(exc), "base_sha": task.base_sha, "head_sha": task.head_sha}
    if event:
        scan["event"] = event
    return scan


async def check_push(workspace, profile, task, *, run_id, attempt, report_dir, on_side, git_provider, event=None):
    print(f"[push] {profile.config.id} · {task.base_sha} → {task.head_sha}", flush=True)
    if git_provider:
        for label, sha in (("base", task.base_sha), ("head", task.head_sha)):
            try:
                await git_provider(label, sha)
            except (OSError, RuntimeError, ValueError, httpx.HTTPError, subprocess.SubprocessError) as error:
                print(f"[push] {label} 拉取失败 · {type(error).__name__}", flush=True)

    if task.pr_context or task.pr_number:
        repository = await asyncio.to_thread(repository_name, profile)
        pull = task.pr_context or await fetch_pull(repository, task.pr_number, task.base_sha, task.head_sha)
        if pull.repository.casefold() != repository.casefold():
            raise ValueError("PR 仓库与当前项目不匹配。")
        task = task.model_copy(update={"pr_context": pull, "pr_number": None})
    if task.preview:
        data = await review_range(workspace, profile, task)
        path = (report_dir or workspace / REVIEW_REPORT_DIR) / f"push_preview_{uuid4().hex}.json"
        write_json(path, data)
        return OperationResult("preview", {"json": path}, data=data)

    uid = run_id or uuid4().hex
    root = report_dir or workspace / "reports"
    folder = inside(root.resolve(), f"{profile.config.id}/{uid}/{attempt}")
    goals = goals_for(profile.config, task.required_goals)
    visual = profile.suite is None or bool(goals or profile.config.read_pages)
    scan = asyncio.create_task(review_range(workspace, profile, task, event))
    try:
        # Fixed suites can start immediately. AI planning needs the incremental findings first.
        if visual or task.diff_file:
            await scan
        targets = await prepare_targets(profile, scan.result(), goals) if visual else None
        path, report = await acceptance(
            workspace, profile, base=task.base_sha, head=task.head_sha, run_id=uid, attempt=attempt,
            use_ai=task.summary_ai, visual=visual, archive_root=root, on_side=on_side, push_scan=scan,
            targets=targets, required_goals=targets["goals"] if targets else None,
        )
    finally:
        if not scan.done():
            scan.cancel()
        await asyncio.gather(scan, return_exceptions=True)
    reports = {"json": path, "static": folder / "static.json", "markdown": folder / "summary.md",
               "manifest": folder / "manifest.json"}
    if report.get("replay"):
        reports["replay"] = folder / report["replay"]
    verdict = report["status"]
    print(f"[push] 静态 {report['stages']['static']} · 双版本 {report['stages']['dynamic']} · {verdict}", flush=True)
    return OperationResult(verdict, reports, data=report, code=report["gate"]["exit_code"])
