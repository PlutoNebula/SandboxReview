"""One project resolver and one execution path for CLI, agents and HTTP."""
import json
from pathlib import Path

from agent_platform.paths import DEFAULT_SANDBOX_DIR, FULL_REPORT_DIR, REVIEW_REPORT_DIR, resolve_workspace_path
from agent_platform.projects.config import find_project
from agent_platform.static.review import run_scan
from agent_platform.workflows.acceptance import acceptance
from agent_platform.workflows.combined import resolve_scan_target, run_full_check
from agent_platform.workflows.contracts import OperationResult, Task
from agent_platform.workflows.push import check_push
from agent_platform.workflows.targets import goals_for


def resolve_task(workspace: Path, task: Task):
    target = resolve_workspace_path(workspace, task.project)
    profile = find_project(workspace, target)
    if task.mode != "static" and not profile:
        raise ValueError("找不到已注册项目。")
    if task.diff_file and not resolve_workspace_path(workspace, task.diff_file).is_file():
        raise ValueError("找不到 diff 文件。")
    if profile:
        target = resolve_scan_target(profile.manifest, task.scan_path) if task.mode in ("static", "combined") else profile.root
    elif task.scan_path != ".":
        raise ValueError("未注册的静态目录请直接指定目标路径。")
    if not target.exists() and task.mode != "compare":
        raise FileNotFoundError(target)
    return profile, target


async def dispatch(workspace: Path, task: Task, *, run_id=None, attempt=1, report_dir=None,
                   on_side=None, git_provider=None, combined_runner=None, push_event=None):
    profile, target = resolve_task(workspace, task)
    if task.mode == "push":
        return await check_push(workspace, profile, task, run_id=run_id, attempt=attempt, report_dir=report_dir,
                                on_side=on_side, git_provider=git_provider, event=push_event)
    if task.mode == "static":
        path, ok = await run_scan(workspace, target, report_dir or workspace / REVIEW_REPORT_DIR,
                                  preview=task.preview, excludes=tuple(task.exclude), options=task.options(),
                                  comparison={"policy": profile.config.impact} if profile else None)
        data = json.loads(path.read_bytes())
        return OperationResult(data.get("status", "preview"), {"json": path}, data=data, code=int(not ok))

    options = dict(run_id=run_id, attempt=attempt, interactive=not task.headless,
                   required_goals=goals_for(profile.config, task.required_goals)
                   if task.mode in {"combined", "dynamic"} and not task.scripted else [])
    if task.mode == "combined":
        if on_side:
            options["on_side"] = on_side
        runner = combined_runner or run_full_check
        path, data = await runner(workspace, profile.manifest, target, report_dir or workspace / FULL_REPORT_DIR,
                                  workspace / DEFAULT_SANDBOX_DIR, excludes=tuple(task.exclude),
                                  scan_options=task.options(), summary_ai=task.summary_ai, **options)
        reports = {"json": path}
        for name in ("static", "sandbox"):
            if child := data[name].get("report_path"):
                reports[name] = Path(child)
        if "sandbox" in reports:
            root = reports["sandbox"].parent
            for role, filename in (("manifest", "manifest.json"), ("combined", "combined.json")):
                if (root / filename).exists():
                    reports[role] = root / filename
            reports["dynamic_summary"] = reports["sandbox"].with_name("summary.md")
            reports["markdown"] = reports["sandbox"].with_name("combined.md")
        if data.get("replay"):
            reports["replay"] = Path(data["replay"])
        return OperationResult(data["status"], reports, data=data, code=int(data["status"] != "passed"))

    path, data = await acceptance(workspace, profile, base=task.base_sha, head=task.head_sha,
                                  use_ai=task.summary_ai, visual=task.mode == "dynamic" and not task.scripted,
                                  archive_root=report_dir, on_side=on_side, git_provider=git_provider, **options)
    status = data["status"]
    return OperationResult(status, {"json": path, "markdown": path.with_name("summary.md"),
                                    "manifest": path.with_name("manifest.json")},
                           data=data, code=data["gate"]["exit_code"] if "gate" in data else {"passed": 0, "failed": 1, "inconclusive": 2}[status])
