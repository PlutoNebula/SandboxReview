import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from agent_platform.execution.project_run import run_side
from agent_platform.execution.visual.planning import Plan
from agent_platform.persistence.archive import inventory
from agent_platform.projects.config import Profile, inside
from agent_platform.projects.source import commit_at
from agent_platform.reporting.comparison import assertion_counts, comparisons, final_status
from agent_platform.reporting.project_markdown import render
from agent_platform.reporting.storage import write_json
from agent_platform.reporting.gate import apply_gate
from agent_platform.reporting.semantic import visual_comparisons
from agent_platform.reporting.pair_replay import write_pair_replay
from agent_platform.reporting.push import merge_push
from agent_platform.reporting.reconciliation import reconcile


def side_brief(result, label):
    brief = {key: result[key] for key in ("status", "commit", "sandbox_id", "sandbox_destroyed", "artifacts")}
    for field in ("browser_model", "mode", "plan", "static_status", "entry_error", "diagnostics"):
        if field in result:
            brief[field] = result[field]
    brief.update(evidence=f"{label}/evidence.json", error=result.get("error"),
                 failed_processes=[name for name, data in result["processes"].items() if data.get("exit_code") != 0])
    return brief


async def acceptance(workspace: Path, profile: Profile, *, base=None, head=None, run_id=None, attempt=1,
                     use_ai=True, on_side=None, git_provider=None, archive_root=None, review=None, interactive=False,
                     vision_client=None, visual=None, required_goals=None, push_scan=None, visual_plan=None, targets=None):
    """An explicit single-version reviewer can drive the browser independently of DeepSeek summaries."""
    if vision_client is not None and (base is not None or head is not None):
        raise ValueError("A live reviewer is only supported for single-version acceptance.")
    if (base is None) != (head is None):
        raise ValueError("Provide both full commit SHAs for a comparison.")
    if visual_plan is not None:
        if not (visual and base and push_scan is not None):
            raise ValueError("A shared visual plan requires a dual visual push check.")
        visual_plan = Plan.model_validate(visual_plan).model_dump(exclude_none=True)
        if len(visual_plan["cases"]) > profile.config.max_cases or len({
                c["id"] for c in visual_plan["cases"]}) != len(visual_plan["cases"]):
            raise ValueError("Invalid case count or duplicate case ID")
    identifiers = {"base": base, "head": head} if base is not None else {
        "single": "HEAD" if profile.config.source == "git" else None}
    run_id = run_id or uuid4().hex
    archive_root = archive_root or (workspace / "reports")
    directory = inside(archive_root.resolve(), f"{profile.config.id}/{run_id}/{attempt}")
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "report.json"
    report = {"schema": "project-acceptance/v1", "project": profile.config.id, "name": profile.config.name,
              "run_id": run_id, "attempt": attempt, "status": "running", "requested": identifiers,
              "started_at": datetime.now(timezone.utc).isoformat(), "sides": {}}
    if base:
        report["policy"] = {"gate": profile.config.gate.model_dump(), "impact": profile.config.impact.model_dump()}
    if targets:
        report["targets"] = targets
        if {c["id"] for c in targets["cases"]} & {g["id"] for g in targets["goals"]}:
            raise ValueError("必测目标与固定用例不能使用相同 ID。")
    write_json(path, report)
    sides = {}
    shared_plan = None
    if push_scan is not None and visual:
        review = await push_scan
        write_json(directory / "static.json", review)
        shared_plan = visual_plan or {}
    for label, revision in identifiers.items():
        try:
            try:
                commit = await asyncio.to_thread(commit_at, profile.root, revision) if revision else None
            except ValueError:
                if not git_provider or not revision:
                    raise
                await git_provider(label, revision)
                commit = await asyncio.to_thread(commit_at, profile.root, revision)
        except (OSError, ValueError, RuntimeError) as error:
            result = {"status": "setup_error", "side": label, "commit": revision, "sandbox_id": None,
                      "artifacts": {}, "processes": {}, "cases": [], "sandbox_destroyed": False, "error": str(error)}
            write_json(directory / label / "evidence.json", result)
        else:
            try:
                result = await run_side(profile, label, commit, directory / label,
                                        visual=(visual if visual is not None else use_ai or vision_client is not None) and (label == "single" or shared_plan is not None),
                                        shared_plan=shared_plan, routes=targets["cases"] if targets else None,
                                        required_goals=required_goals,
                                        review=review, interactive=interactive, vision_client=vision_client)
            except asyncio.CancelledError:
                saved = directory / label / "evidence.json"
                if saved.is_file():
                    brief = report["sides"][label] = side_brief(json.loads(saved.read_bytes()), label)
                    if on_side:
                        await on_side(label, brief)
                report.update(status="cancelled", finished_at=datetime.now(timezone.utc).isoformat())
                write_json(path, report)
                inventory(directory, report)
                raise
        sides[label] = result
        report["sides"][label] = side_brief(result, label)
        write_json(path, report)
        if on_side:
            await on_side(label, report["sides"][label])
    if base and visual:
        def subset(scripted):
            return {label: {**side, "cases": [c for c in side["cases"] if
                                             (c.get("kind") == "scripted") == scripted]}
                    for label, side in sides.items()}

        results = await visual_comparisons(subset(False), directory)
        results.extend(comparisons(subset(True)))
    else:
        results = comparisons(sides)
    status, counts = final_status(sides, results)
    report.update(status=status, counts=counts, results=results, finished_at=datetime.now(timezone.utc).isoformat())
    if "single" not in sides:
        report["assertion_counts"] = assertion_counts(results)
    if push_scan is not None:
        scan = await push_scan
        await reconcile(scan, report)
        write_json(directory / "static.json", scan)
        merge_push(report, scan, profile.config.gate)
    elif "single" not in sides:
        apply_gate(report, profile.config.gate)
    if "single" not in sides:
        decision = report["gate"]
        status = report["status"] = decision["verdict"]
        print(f"[gate] {decision['decision']} · {decision['conclusion']} · exit={decision['exit_code']}")
        for item in decision["reasons"]:
            print("[gate]", *[item[k] for k in ("action", "reason", "case", "assertion") if item[k]])
    if "single" in sides:
        result = sides["single"]
        report.update({key: result[key] for key in ("commit", "sandbox_id", "sandbox_destroyed", "browser_model") if key in result})
        report["checks"] = [{"feature": case["title"], "status": case["status"], "id": case["id"],
                             "required": case.get("required", True), "origin": case.get("origin"), "evidence_id": case["evidence_id"],
                             "goal": case.get("goal"),
                             "evidence": {step["id"]: step["actual"] for step in case["steps"] if "actual" in step},
                             "error": next((step["error"] for step in case["steps"] if step.get("error")), None)}
                            for case in result["cases"]]
    write_json(path, report)
    report["summary_mode"] = await render(report, directory, use_ai=use_ai)
    report["markdown"] = "summary.md"
    if base and (visual or any(s.get("artifacts") for s in sides.values())):
        try:
            replay = await asyncio.to_thread(write_pair_replay, directory, report)
            report["replay"] = replay.name
        except (ValueError, KeyError, OSError, TypeError) as error:
            report["replay_error"] = type(error).__name__
            print(f"[replay] 未生成回放 · {type(error).__name__}")
    write_json(path, report)
    inventory(directory, report)
    print(f"[acceptance] {status} · {path}", flush=True)
    return path, report
