#!/usr/bin/env python3
"""Preflight a generated SandboxReview config and optionally ask the model to repair it."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath


SOURCE_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".py", ".html", ".htm"}
IGNORED_PARTS = {".github", ".sandboxreview", "docs", "node_modules", "dist", "build", "coverage"}
GENERIC_STEMS = {
    "index", "main", "app", "store", "router", "api", "server", "client", "utils", "util",
    "config", "types", "constants", "helpers", "helper", "components", "views", "hooks",
    "models", "schemas", "services", "package", "vite", "requirements", "readme", "style",
    "styles", "theme", "test", "tests", "spec", "lock",
}
FOCUS_ALIASES = {
    "pomodoro": ["timer", "番茄", "计时", "计时器"],
    "timer": ["番茄", "计时", "计时器"],
    "task": ["任务"],
    "auth": ["登录", "注册"],
    "login": ["登录"],
    "register": ["注册"],
    "statistics": ["统计"],
    "stats": ["统计"],
    "attention": ["专注", "注意力"],
    "reminder": ["提醒"],
    "history": ["历史", "记录"],
}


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


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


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


def latest_report(pf_work: Path, project_id: str) -> dict:
    candidates = [p for p in (pf_work / "reports" / project_id).glob("*/*/report.json") if p.is_file()]
    if not candidates:
        return {}
    return read_json(max(candidates, key=lambda p: p.stat().st_mtime))


def preflight_ok(report: dict) -> bool:
    if not report:
        return False
    if (report.get("gate") or {}).get("decision") == "block":
        return False
    if (report.get("coverage") or {}).get("missing"):
        return False
    results = report.get("results") or []
    if not results:
        return False
    for result in results:
        if result.get("status") != "passed":
            return False
        for assertion in result.get("assertions") or []:
            if assertion.get("status") != "passed":
                return False
    return True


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


def focus_files(changed: list[str]) -> list[str]:
    files: list[str] = []
    for raw in changed:
        path = PurePosixPath(str(raw))
        parts = {part.lower() for part in path.parts}
        if not raw or path.is_absolute() or ".." in path.parts or parts & IGNORED_PARTS:
            continue
        lower = str(path).lower()
        if path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        if any(token in lower for token in ("test", "spec", "config", "vite", "setup")):
            continue
        files.append(str(path))
    return files


def focus_terms(path: str) -> list[str]:
    name = PurePosixPath(path).stem.lower()
    if not name or name in GENERIC_STEMS:
        return []
    terms = {name}
    for key, aliases in FOCUS_ALIASES.items():
        if key in name:
            terms.update(aliases)
    return sorted(terms)


def coverage_feedback(suite: dict, changed: list[str]) -> str:
    text = json.dumps(suite, ensure_ascii=False).lower()
    missing: list[tuple[str, list[str]]] = []
    for path in focus_files(changed):
        terms = focus_terms(path)
        if terms and not any(term.lower() in text for term in terms):
            missing.append((path, terms))
    if not missing:
        return ""
    lines = ["Generated tests do not clearly cover the changed user-facing flow(s):"]
    for path, terms in missing:
        lines.append(f"- {path}: expected one of {', '.join(terms)}")
    lines.append("Add covered, documented cases. changed_files/PR text are only test-focus hints; Base docs remain the source of expected behavior.")
    return "\n".join(lines)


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
                "Repair this generated SandboxReview config after a Base=Head execution preflight failed. "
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
                "Fix failing or incomplete cases/assertions instead of weakening or deleting required assertions.",
                "Include covered cases for the changed user-facing flow when it affects documented behavior.",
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
            pass

    changed = []
    try:
        changed = prepare_mod.collect_change_focus(repo, base, head).get("changed_files") or []
    except Exception:  # noqa: BLE001
        changed = []

    pf_work = work / "preflight"
    shutil.rmtree(pf_work, ignore_errors=True)
    (pf_work / "projects").mkdir(parents=True)
    pf_project = pf_work / "projects" / project_id
    try:
        shutil.copytree(main_project, pf_project)
    except OSError as exc:
        error(f"cannot copy staged project for preflight: {exc}")
        return 1

    attempts = 0
    feedback = coverage_feedback(suite, changed)
    report: dict = {}
    command_output = ""
    while True:
        if not feedback:
            shutil.rmtree(pf_work / "reports", ignore_errors=True)
            command = [
                "uv", "run", "--locked", "compare_projects.py",
                "--workspace", str(pf_work), "compare", project_id, head, head, "--no-ai",
            ]
            info(f"SandboxReview preflight: running generated config on Base=Head ({head[:12]}), repair round {attempts}/{max_repairs}")
            try:
                process = subprocess.run(
                    command, cwd=str(work), env=os.environ.copy(),
                    capture_output=True, text=True, timeout=int(os.environ.get("SBR_PREFLIGHT_TIMEOUT", "900")),
                )
                command_output = (process.stdout or "") + "\n" + (process.stderr or "")
            except (OSError, subprocess.TimeoutExpired) as exc:
                command_output = f"preflight command failed: {exc}"
            if command_output.strip():
                info(tail(command_output, 1600))
            report = latest_report(pf_work, project_id)
            if preflight_ok(report):
                break
            feedback = failure_feedback(report, command_output)
        info("SandboxReview preflight failure:\n" + tail(feedback, 1600))
        if attempts >= max_repairs:
            append_summary(
                "## SandboxReview 生成预检失败\n\n"
                f"- 修复尝试：{attempts}/{max_repairs} 次\n"
                f"- Head/Base：`{base}` → `{head}`（Base=Head 预检）\n"
                "- 生成配置未通过可运行预检，因此未进入 review，也不会产生 `required_gap` 报告。\n\n"
                "### 最后失败原因\n\n"
                + "\n".join("```text\n" + tail(feedback, 3500) + "\n```" for _ in [0])
                + "\n\n### 修复建议\n\n"
                "- 补齐真实依赖安装命令、可用数据库与环境变量；不要引用仓库不存在的 manifest。\n"
                "- 以 Base 文档为业务预期，补充/修正本次改动流程的可执行用例。\n"
                "- 生成器无法保证环境时，请手工补充 `.sandboxreview` 并重跑；不要用 `required_gap: warn` 绕过。\n"
            )
            error("generated config failed Base=Head preflight after repairs; see the run summary for details.")
            return 1
        if not key:
            append_summary(
                "## SandboxReview 生成预检失败\n\n"
                "生成配置未通过预检，且未提供 `DEEPSEEK_API_KEY`，无法自动修复。\n\n"
                "```text\n" + tail(feedback, 3500) + "\n```\n"
            )
            error("generated config failed preflight and no DEEPSEEK_API_KEY is available for repair.")
            return 1
        attempts += 1
        info(f"SandboxReview preflight: asking model to repair generated config (attempt {attempts}/{max_repairs})")
        new_project, new_suite, repair_error = repair(
            prepare_mod, key=key, project_id=project_id, repo=repo, base=base, head=head,
            project=project, suite=suite, feedback=feedback, round_number=attempts,
        )
        if repair_error or not new_project or not new_suite:
            feedback = (repair_error or "repair returned no config") + "\n\n" + feedback
            continue
        project, suite = new_project, new_suite
        repository = f"projects/{project_id}/repository"
        write_config(
            [(main_project, repository), (pf_project, repository)]
            + ([(original_generated, ".")] if original_generated is not None else []),
            project, suite,
        )
        if original_generated is not None:
            generated_md = original_generated / "GENERATED.md"
            try:
                with open(generated_md, "a", encoding="utf-8") as handle:
                    handle.write(
                        f"\n## Preflight repair attempt {attempts}\n\n"
                        "The generated config failed a Base=Head execution preflight and was repaired by the model.\n\n"
                        + "\n".join("```text\n" + tail(feedback, 1500) + "\n```" for _ in [0])
                        + "\n"
                    )
            except OSError:
                pass
        feedback = coverage_feedback(suite, changed)

    append_summary(
        "## SandboxReview 生成预检通过\n\n"
        f"- 生成配置已在 Base=Head（`{head}`）完成执行预检，修复轮次：{attempts}/{max_repairs}\n"
        f"- 用例：{json.dumps(report.get('counts') or {}, ensure_ascii=False)} · 断言：{json.dumps(report.get('assertion_counts') or {}, ensure_ascii=False)}\n"
        "- 接下来 review job 将使用同一份已上传的生成配置执行 Base/Head 双版本验收。\n"
    )
    info("SandboxReview preflight passed on Base=Head.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
