#!/usr/bin/env python3
"""Preflight a generated SandboxReview config and optionally ask the model to repair it."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .publication import identity_problem, read_json, report_problem
else:
    from publication import identity_problem, read_json, report_problem


def info(message: str) -> None:
    print(message)


def error(message: str) -> None:
    print(f"::error title=SandboxReview generation preflight::{message}")


def append_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        pass


def tail(text: str, limit: int = 4000) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "…\n" + text[-limit:]


def load_prepare_module():
    path = Path(__file__).resolve().parents[2] / "actions" / "prepare" / "prepare.py"
    spec = importlib.util.spec_from_file_location("sbr_prepare_for_preflight", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load generator module at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def preflight_ok(report: dict, project_id: str, base: str, suite: dict) -> bool:
    """Only execution and reproducibility are calibrated here. Business results belong to review."""
    if report_problem(report) or identity_problem(report, project_id, base, base):
        return False
    if report.get("coverage", {}).get("missing") or not all(
        side.get("sandbox_destroyed") and side.get("status") in {"passed", "assertion_failed"}
        for side in report["sides"].values()
    ):
        return False
    expected = {case["id"]: {step["id"] for step in case["steps"] if step["action"] in {"text", "response"}}
                for case in suite["cases"]}
    results = report.get("results") or []
    if not results or len(results) != len(expected):
        return False
    for result in results:
        if result.get("status") not in ("passed", "existing_failure"):
            return False
        checks = result.get("assertions") or []
        keys = expected.pop(result.get("id"), None)
        if not keys or len(checks) != len(keys) or {item.get("id") for item in checks} != keys:
            return False
        if any(item.get("status") not in ("passed", "existing_failure") for item in checks):
            return False
    return not expected


def find_step(result: dict, side: str, assertion_id: str) -> dict:
    for step in (result.get(side) or {}).get("steps") or []:
        if isinstance(step, dict) and step.get("id") == assertion_id:
            return step
    return {}


def failure_feedback(report: dict, output: str) -> str:
    lines: list[str] = []
    if report:
        lines.append(f"report status: {report.get('status')} · gate: {json.dumps(report.get('gate'), ensure_ascii=False)[:1200]}")
        for label, key in (("Base", "base"), ("Head", "head")):
            side = (report.get("sides") or {}).get(key) or {}
            side_error = side.get("error")
            if side.get("status") not in {"passed", None} or side_error:
                message = ""
                if isinstance(side_error, dict):
                    message = f"{side_error.get('type') or 'Error'}: {side_error.get('message') or ''}"
                elif side_error:
                    message = str(side_error)
                lines.append(f"{label} side: status={side.get('status')} error={message}")
        missing = (report.get("coverage") or {}).get("missing") or []
        if missing:
            lines.append("missing required coverage: " + ", ".join(str(item) for item in missing))
        for result in report.get("results") or []:
            if not isinstance(result, dict):
                continue
            if result.get("status") != "passed":
                lines.append(f"case {result.get('id')} status={result.get('status')}")
            for assertion in result.get("assertions") or []:
                if assertion.get("status") == "passed":
                    continue
                assertion_id = str(assertion.get("id") or "?")
                base = assertion.get("base") or {}
                head = assertion.get("head") or {}
                lines.append(
                    f"assertion {result.get('id')}/{assertion_id} status={assertion.get('status')} "
                    f"expected={base.get('expected', head.get('expected'))} "
                    f"base_actual={base.get('actual')} head_actual={head.get('actual')}"
                )
                for side, data, step in (("base", base, find_step(result, "base", assertion_id)),
                                         ("head", head, find_step(result, "head", assertion_id))):
                    if isinstance(data.get("error"), str):
                        lines.append(f"  {side} error: {tail(data['error'], 500)}")
                    if isinstance(step.get("error"), str):
                        lines.append(f"  {side} step error: {tail(step['error'], 700)}")
    if output.strip():
        lines.append("command output:\n" + tail(output, 2500))
    return "\n".join(lines)[:9000]


def business_contract(suite: dict) -> dict:
    """Allow selector and setup repairs, never removal or weakening of business checks."""
    def signature(step):
        fields = ("id", "action", "value", "match", "method", "field", "origin")
        if step["action"] in {"response", "goto"}:
            fields += ("target",)
        return json.dumps({k: step[k] for k in fields if k in step}, sort_keys=True)

    return {case["id"]: [signature(s) for s in case["steps"] if s["action"] != "wait"]
            for case in suite["cases"]}


def preview(work: Path, scratch: Path, project_id: str, base: str, suite: dict) -> tuple[dict, str]:
    # Both sides explicitly resolve Base, even when the checkout points to Head.
    command = ["uv", "run", "--locked", "compare_projects.py", "--workspace", str(scratch),
               "compare", project_id, base, base, "--no-ai"]
    reports = scratch / "reports" / project_id
    previous = set(reports.glob("*/*/report.json"))
    try:
        # Preserve empty Git configuration values across nested Windows subprocesses.
        result = subprocess.run(command, cwd=work, env=os.environ.copy(), capture_output=True, text=True,
                                timeout=int(os.environ.get("SBR_PREFLIGHT_TIMEOUT", "900")))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"Base preflight command failed: {exc}"
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    info(tail(output, 1600))
    created = set(reports.glob("*/*/report.json")) - previous
    report = read_json(created.pop()) if len(created) == 1 else {}
    if preflight_ok(report, project_id, base, suite) and result.returncode == report["gate"]["exit_code"]:
        return report, ""
    return report, failure_feedback(report, output) or "Base preflight did not produce a valid report"


def write_config(targets: list[tuple[Path, str]], project: dict, suite: dict) -> None:
    for target, repository in targets:
        target.mkdir(parents=True, exist_ok=True)
        (target / "tests").mkdir(parents=True, exist_ok=True)
        staged_project = dict(project)
        staged_project["repository"] = repository
        (target / "project.json").write_text(
            json.dumps(staged_project, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (target / "tests" / "browser.json").write_text(
            json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def repair(
    prepare_mod,
    *,
    key: str,
    project_id: str,
    repo: Path,
    base: str,
    head: str,
    project: dict,
    suite: dict,
    feedback: str,
    round_number: int,
) -> tuple[dict | None, dict | None, str]:
    try:
        context = prepare_mod.collect_context(repo, base)
        focus = prepare_mod.collect_change_focus(repo, base, head)
        payload = {
            "task": (
                "Repair this generated SandboxReview config after an execution preflight on Base failed. "
                "Return a complete corrected JSON object (project, tests, notes, unknowns)."
            ),
            "project_id": project_id,
            "base_sha": base,
            "head_sha": head,
            "round": round_number,
            "preflight_failure": feedback[:9000],
            "previous_project": project,
            "previous_tests": suite,
            "change_focus": focus,
            "context": context,
            "repair_rules": [
                "Make setup and services actually runnable in the sandbox: real dependency installs, sandbox-compatible database/env, real ready URLs.",
                "Do not reference files that are not in the file tree; if the repository lacks a dependency manifest, install the packages actually needed by the app.",
                "Keep expected behavior grounded in Base README/docs; PR text/changed_files only suggest which flows to test.",
                "Keep every case ID, action ID, action order, input, expected value, match type and API field. Only repair setup, selectors and waits.",
                "Do not change the tests to match observed business results.",
            ],
        }
        raw = prepare_mod.call_model(key, payload)
    except Exception as exc:  # noqa: BLE001 - repair is best-effort, failure is reported by the caller
        return None, None, f"repair round {round_number} failed: {exc}"
    if not isinstance(raw, dict):
        return None, None, f"repair round {round_number} returned a non-object response"
    errors: list[str] = []
    new_project = prepare_mod.normalize_project(raw.get("project"), project_id, errors)
    raw_tests = raw.get("tests") if "tests" in raw else raw.get("suite", raw)
    new_suite = prepare_mod.normalize_suite(raw_tests, errors)
    if errors or not new_project or not new_suite:
        return None, None, f"repair round {round_number} produced invalid config: " + "; ".join(errors[:12])
    if business_contract(suite) != business_contract(new_suite):
        return None, None, "Repair changed the original scenario, inputs or assertions. Preserve the contract."
    new_project["max_cases"] = min(10, max(4, len(new_suite["cases"])))
    new_project["max_steps"] = min(30, max(12, max(len(case["steps"]) for case in new_suite["cases"])))
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if repository:
        new_project["github_repository"] = repository
    else:
        new_project.pop("github_repository", None)
    return new_project, new_suite, ""


def main() -> int:
    if os.environ.get("SBR_CONFIG_SOURCE", "") != "generated":
        info("SandboxReview preflight: existing config, skipping generated-config execution preflight.")
        return 0
    work = Path(os.environ["SBR_WORK"]).resolve()
    project_id = os.environ.get("SBR_PROJECT_ID", "").strip()
    main_project = Path(os.environ.get("SBR_PROJECT_DIR", str(work / "projects" / project_id))).resolve()
    repo = main_project / "repository"
    base = os.environ.get("SBR_BASE_SHA", "").strip()
    head = os.environ.get("SBR_HEAD_SHA", "").strip()
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not project_id or not repo.is_dir() or not base or not head:
        error("preflight is missing project/workspace/base/head information")
        return 1
    try:
        max_repairs = max(0, min(2, int(os.environ.get("SBR_PREFLIGHT_REPAIRS", "2"))))
    except ValueError:
        max_repairs = 2
    try:
        prepare_mod = load_prepare_module()
    except Exception as exc:  # noqa: BLE001
        error(f"cannot load config generator: {exc}")
        return 1
    project = read_json(main_project / "project.json")
    suite = read_json(main_project / "tests" / "browser.json")
    if not project or not suite:
        error("generated project.json or tests/browser.json is missing before preflight")
        return 1

    original_generated: Path | None = None
    raw_generated = os.environ.get("SBR_GENERATED_CONFIG", "").strip()
    workspace = Path(os.environ.get("GITHUB_WORKSPACE", "")).resolve()
    if raw_generated and workspace.is_dir():
        try:
            generated_rel = prepare_mod.relative_path(raw_generated.strip("/"))
            candidate = (workspace / generated_rel).resolve()
            if workspace in candidate.parents and candidate.is_dir():
                original_generated = candidate
        except ValueError:
            original_generated = None
    if raw_generated and not original_generated:
        error("Cannot locate the generated configuration to publish after preflight.")
        return 1

    with TemporaryDirectory(prefix="preflight-", dir=work) as scratch:
        scratch = Path(scratch)
        target = scratch / "projects" / project_id
        try:
            shutil.copytree(main_project, target, symlinks=True)
        except OSError as exc:
            error(f"cannot copy staged project for preflight: {exc}")
            return 1

        feedback = ""
        for attempt in range(max_repairs + 1):
            if attempt:
                if not key:
                    feedback += "\nCannot repair configuration without DEEPSEEK_API_KEY."
                    break
                updated, tests, problem = repair(
                    prepare_mod, key=key, project_id=project_id, repo=repo, base=base, head=head,
                    project=project, suite=suite, feedback=feedback, round_number=attempt,
                )
                if problem or not updated or not tests:
                    feedback = problem or "Repair returned an empty configuration."
                    continue
                project, suite = updated, tests
                write_config([(target, f"projects/{project_id}/repository")], project, suite)
            info(f"Validating generated configuration on Base {base[:12]} (attempt {attempt + 1})")
            report, feedback = preview(work, scratch, project_id, base, suite)
            if not feedback:
                # Only a verified repair may replace the generated configuration.
                if attempt:
                    destinations = [(main_project, f"projects/{project_id}/repository")]
                    if original_generated:
                        destinations.append((original_generated, "."))
                    write_config(destinations, project, suite)
                    if original_generated:
                        with (original_generated / "GENERATED.md").open("a", encoding="utf-8") as handle:
                            handle.write(f"\nValidated on Base `{base}` after {attempt} repair round(s).\n")
                append_summary(
                    f"## SandboxReview 生成预检完成\n\n- 预检仅运行 Base `{base}`，修复 {attempt} 轮。\n"
                    f"- 用例 `{json.dumps(report.get('counts') or {})}`，包括已存在的失败。\n"
                    "- 正式审查再执行 Base 与 Head，并判定业务回归。\n"
                )
                return 0
            info("Base preflight failure:\n" + tail(feedback, 1600))

    append_summary(
        f"## SandboxReview 生成预检失败\n\nBase `{base}` 的配置未通过执行校验，未进入正式比较。"
        "\n请检查安装命令、服务、定位器和固定用例，必要时手动提供 `.sandboxreview`。\n\n"
        + "```text\n" + tail(feedback, 3500) + "\n```\n"
    )
    error("generated config failed Base preflight; see the run summary for details.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
