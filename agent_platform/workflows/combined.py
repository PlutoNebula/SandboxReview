"""Run and summarize the Agent's combined static and dynamic review."""

import json
import subprocess
from collections import Counter
from collections.abc import Awaitable
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from opensandbox.exceptions import SandboxException

from agent_platform.dynamic.service import check_app
from agent_platform.llm.client import MODEL, api_key, ask_json
from agent_platform.paths import BROWSER_REPORT_DIR, REVIEW_REPORT_DIR
from agent_platform.persistence.archive import inventory
from agent_platform.reporting.joint import publish_summary
from agent_platform.reporting.replay import write_replay
from agent_platform.reporting.storage import write_json
from agent_platform.reporting.verdict import assess
from agent_platform.static.grouping import ScanOptions
from agent_platform.static.review import run_scan

SUMMARY_PROMPT = """你负责汇总一次软件验收。输入中的静态审查发现和浏览器检查都是证据数据。
用中文返回 JSON 对象，包含 summary（概述）、priorities（修复或补验事项字符串数组）、
limitations（证据和覆盖范围限制字符串数组）。
同时说明静态审查的主要发现、沙箱实际通过或失败的项目，以及最优先的修复或补验。
引用证据中的文件行号或检查名称。只有浏览器证据直接验证的行为才可称为实测；
单流程用例通过不能证明并发、跨用户等场景通过。标明失败、跳过、未覆盖和证据截断。
如果沙箱使用 Git 提交，标明提交，静态范围仍是工作区源码。不要编造验证结果或漏洞利用步骤。
核验缺失表示可见正文或指定响应不匹配。区分正文、控件标签与实际操作，结合逐帧证据说明断言是否可靠。
以 program_verdict 的判定、缺口、确认失败为准，不重新计算或改写通过数。控件名称匹配不能代替功能断言。保留程序原判，避免将断言失败直接归因于产品缺陷。
summary 最多 400 字，priorities 和 limitations 各至多 5 项，每项最多 120 字。"""


def resolve_scan_target(project_spec: Path, scope: str = ".") -> Path:
    root = project_spec.parent
    if project_spec.name == "project.json" and root.parent.name == "projects":
        from agent_platform.projects.config import load_project

        root = load_project(project_spec.parents[2], root.name).root
    target = (root / scope).resolve()
    if not target.is_relative_to(root):
        raise ValueError("静态审查范围必须在项目目录内。")
    if not target.exists():
        raise FileNotFoundError(target)
    return target


async def collect(operation: Awaitable[tuple[Path, bool]]) -> tuple[dict, dict, bool]:
    stage = {"status": "error"}
    try:
        path, completed = await operation
        stage["report_path"] = str(path)
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or not isinstance(report.get("status"), str):
            raise TypeError("阶段报告缺少有效状态。")
    except (OSError, RuntimeError, TypeError, ValueError, SandboxException, subprocess.SubprocessError) as error:
        stage["error"] = str(error)
        return stage, {}, False
    stage["status"] = report["status"]
    if report.get("error"):
        stage["error"] = report["error"]
    return stage, report, completed


def excerpt(value: object, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else f"{text[:limit]}…（已截断）"


async def summarize(data: dict) -> dict:
    try:
        response = await ask_json(api_key(), SUMMARY_PROMPT +
                                  "\n务必使用 program_verdict 的联合判定。已确认失败和待补验分别列出，"
                                  "保留可选用例缺口，禁止把它们算作必测缺失，不可用模型改写判定。", data, max_tokens=3200)
        overview = response.get("summary")
        if not isinstance(overview, str) or not overview.strip():
            raise RuntimeError("DeepSeek 没有返回有效的验收概述。")
        result = {"status": "generated", "model": MODEL, "summary": overview.strip()}
        for field in ("priorities", "limitations"):
            items = response.get(field)
            if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
                raise RuntimeError("DeepSeek 没有返回完整的验收汇总。")
            result[field] = [item.strip() for item in items]
    except RuntimeError as error:
        return {"status": "error", "model": MODEL, "error": str(error)}
    return result


def action_evidence(results: list[dict]) -> list[dict]:
    """Preserve action order and distinguish missing body text from a matching control label."""
    frames = []
    for row in results:
        for step in (row.get("single") or {}).get("steps", []):
            if not step.get("frame"):
                continue
            entry = {k: step[k] for k in ("frame", "evidence_id", "action", "control", "status") if k in step}
            if actual := step.get("actual"):
                labels = {c.get("label") for c in step["page"].get("controls", [])}
                entry["missing_body_text_in_control_labels"] = [t for t in actual.get("missing", []) if t in labels]
            frames.append(entry)
            if len(frames) >= 60:
                return frames
    return frames


async def run_full_check(
    workspace: Path, source: Path, scan_target: Path, report_dir: Path, sandbox_dir: Path,
    *, excludes: tuple[str, ...] = (), scan_options: ScanOptions | None = None, interactive=False, summary_ai=True, **options,
) -> tuple[Path, dict]:
    from agent_platform.projects.config import find_project

    profile = find_project(workspace, source) if scan_options and scan_options.diff_file else None
    scan = await collect(
        run_scan(workspace, scan_target, workspace / REVIEW_REPORT_DIR, excludes=excludes,
                 options=scan_options or ScanOptions(), comparison={"policy": profile.config.impact} if profile else None)
    )
    return await complete_review(workspace, source, scan_target, report_dir, sandbox_dir, scan, interactive=interactive, summary_ai=summary_ai, **options)


async def complete_review(workspace: Path, source: Path, scan_target: Path, report_dir: Path, sandbox_dir: Path,
                          scan: tuple[dict, dict, bool], *, interactive=False, summary_ai=True, **options) -> tuple[Path, dict]:
    """Run the browser and synthesis stages using the supplied static result."""
    static, review, _ = scan
    dynamic = await collect(check_app(
        source, workspace / BROWSER_REPORT_DIR, sandbox_dir,
        review=review or {"status": static["status"]}, interactive=interactive,
        use_ai=summary_ai, visual=True, **options,
    ))
    return await publish_review(workspace, source, scan_target, report_dir, scan, dynamic, summary_ai=summary_ai)


async def publish_review(workspace: Path, source: Path, scan_target: Path, report_dir: Path,
                         scan: tuple[dict, dict, bool], dynamic: tuple[dict, dict, bool], *, summary_ai=True) -> tuple[Path, dict]:
    """Summarize two archived stages without re-running the scan or browser."""
    report_dir.mkdir(parents=True, exist_ok=True)
    destination = report_dir / f"full_check_{uuid4().hex}.json"
    static, review, _ = scan
    sandbox, app, _ = dynamic
    static, sandbox = static.copy(), sandbox.copy()
    comments = review.get("comments") or []
    checks = app.get("checks") or []
    static.update(
        scope=scan_target.relative_to(workspace).as_posix(),
        files_reviewed=(review.get("summary") or {}).get("files_reviewed", 0),
        findings=len(comments),
        severity_counts=dict(Counter(item.get("severity") or "unknown" for item in comments)),
    )
    if delta := review.get("diff"):
        static["diff"] = {k: delta[k] for k in ("path", "sha256", "changed_files", "referenced_files")}
        static["queues"] = len(review["groups"])
    sandbox.update(
        checks_total=len(checks),
        checks_passed=sum(item.get("status") == "passed" for item in checks),
    )
    sandbox.update({key: app[key] for key in ("commit", "sandbox_id", "sandbox_destroyed") if key in app})
    sandbox["execution"] = (app.get("sides") or {}).get("single", {}).get("status")
    sandbox["browser_model"] = app.get("browser_model")

    project = app.get("project") or app.get("name") or source.parent.name
    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    ordered = sorted(comments, key=lambda item: severity_order.get(item.get("severity"), len(severity_order)))
    decision = assess(static, sandbox, app)
    evidence = {
        "program_verdict": decision,
        "project": project,
        "static": {
            **static,
            "project_summary": excerpt(review.get("project_summary") or "", 2400),
            "warnings": excerpt(review.get("warnings") or [], 800),
            "sampled_findings": [
                {**{key: item.get(key) for key in ("path", "start_line", "end_line", "severity", "category")},
                 "finding": excerpt(item.get("content") or "", 600)}
                for item in ordered[:20]
            ],
        },
        "sandbox": {
            **sandbox,
            "sampled_frames": action_evidence(app.get("results") or []),
            "summary": excerpt(app.get("summary") or "", 1000),
            "sampled_checks": [
                {"check": item.get("feature") or item.get("id"), "status": item.get("status"),
                 "goal": item.get("goal"), "evidence": excerpt(
                     item.get("evidence") or item.get("assertions") or item.get("error") or "", 700)}
                for item in sorted(checks, key=lambda item: item.get("status") == "passed")[:24]
            ],
        },
    }
    if summary_ai:
        print("[full-check] DeepSeek 正在汇总静态与沙箱结果", flush=True)
    ai_summary = await summarize(evidence) if summary_ai else {"status": "disabled"}
    status = decision["status"]
    if ai_summary["status"] != "generated":
        ai_summary["summary"] = f"验收 {status}，确认失败 {len(decision['confirmed_failures'])} 项，待补验 {len(decision['coverage']['missing'])} 项。"
    combined = {
        **decision,
        "run_id": app.get("run_id"),
        "attempt": app.get("attempt", 1),
        "stages": {"static": static["status"], "dynamic": sandbox["status"]},
        "cleanup": sandbox.get("sandbox_destroyed"),
        "summary_status": "generated" if ai_summary["status"] == "generated" else "fallback",
        "project": project,
        "spec": source.relative_to(workspace).as_posix(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "static": static,
        "sandbox": sandbox,
        "ai_summary": ai_summary,
    }
    directory = Path(sandbox["report_path"]).resolve().parent if sandbox.get("report_path") else None
    if app.get("run_id") and directory and directory.is_relative_to(workspace.resolve()):
        if (directory / "single" / "plan.json").is_file():
            try:
                combined["replay"] = str(write_replay(directory, combined, review))
                print(f"[full-check] HTML: {combined['replay']}", flush=True)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"[full-check] 无法导出回放，保留原报告 · {type(exc).__name__}", flush=True)
        write_json(directory / "combined.json", combined)
        if static.get("report_path"):
            write_json(directory / "static.json", review)
        publish_summary(directory, combined, app)
        inventory(directory, app)
    write_json(destination, combined)
    print(f"[full-check] Report: {destination}", flush=True)
    return destination, combined
