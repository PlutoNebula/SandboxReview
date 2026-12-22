#!/usr/bin/env python3
"""Publish a commit status with a short summary and a details link."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from comment import (
    ApiError,
    api_request,
    find_latest_run,
    info,
    read_json,
    report_failed,
    resolve_commits,
    warning,
)


def normalize_mode(value: str) -> str | None:
    raw = (value or "off").strip().lower()
    if raw in {"", "off", "false", "0", "no", "disabled"}:
        return "off"
    if raw in {"failure", "fail", "on-failure", "failed"}:
        return "failure"
    if raw in {"always", "all", "on", "true", "1", "yes"}:
        return "always"
    return None


def build_status(report: dict) -> tuple[str, str]:
    gate = report.get("gate") or {}
    failed = report_failed(report)
    if failed:
        regressions: list[str] = []
        gaps: list[str] = []
        other: list[str] = []
        for item in gate.get("reasons") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("reason") or "")
            case = str(item.get("case") or "")
            assertion = str(item.get("assertion") or "")
            label = f"{case}/{assertion}" if assertion else case
            if name == "regression_candidate":
                regressions.append(label)
            elif name == "required_gap":
                gaps.append(case)
            elif item.get("action") == "block":
                other.append(label or name)
        bits: list[str] = []
        if regressions:
            bits.append("regression " + ", ".join(regressions[:2]))
        if gaps:
            suffix = "s" if len(gaps) != 1 else ""
            bits.append(f"{len(gaps)} required gap{suffix} ({', '.join(gaps[:2])})")
        if other:
            bits.append(", ".join(other[:2]))
        if not bits:
            bits.append(str(gate.get("verdict") or report.get("status") or "failed"))
        description = "SandboxReview failed: " + "; ".join(bits)
        state = "failure"
    else:
        counts = report.get("counts") or {}
        assertions = report.get("assertion_counts") or {}
        cases_passed = counts.get("passed", 0) if isinstance(counts, dict) else 0
        assertions_passed = assertions.get("passed", 0) if isinstance(assertions, dict) else 0
        suffix = " with warnings" if str(gate.get("decision") or "") == "warn" else ""
        description = (
            f"SandboxReview passed{suffix}: "
            f"{cases_passed} cases, {assertions_passed} assertions"
        )
        state = "success"
    description = " ".join(description.split())
    if len(description) > 140:
        description = description[:137].rstrip() + "..."
    return state, description


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-dir", help="Use a specific report attempt directory (for local testing)")
    parser.add_argument("--dry-run", action="store_true", help="Print the status payload without calling GitHub")
    args = parser.parse_args()

    mode = normalize_mode(os.environ.get("SBR_COMMIT_STATUS", "off"))
    if mode is None:
        print("::error title=SandboxReview commit status::commit-status must be off, failure, or always.")
        return 2
    if mode == "off":
        return 0
    project_id = os.environ.get("SBR_PROJECT_ID", "").strip()
    if not project_id:
        warning("SBR_PROJECT_ID is empty; skipping commit status.")
        return 0
    work = Path(os.environ.get("SBR_WORK", "."))
    run_dir = Path(args.report_dir).resolve() if args.report_dir else find_latest_run(work, project_id)
    if run_dir is None or not (run_dir / "report.json").is_file():
        info("No SandboxReview report was generated; skipping commit status.")
        return 0
    report = read_json(run_dir / "report.json")
    if not report:
        warning(f"Could not read report at {run_dir}; skipping commit status.")
        return 0
    failed = report_failed(report)
    should_post = mode == "always" or (mode == "failure" and failed)
    if not should_post:
        info("SandboxReview passed; commit-status=failure and no status posted.")
        return 0
    state, description = build_status(report)
    base, head = resolve_commits()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""
    detail_url = os.environ.get("SBR_DETAIL_URL", "").strip()
    if not detail_url.startswith(("https://", "http://")):
        detail_url = run_url
    context = f"sandboxreview/{project_id}"
    payload: dict = {
        "state": state,
        "context": context,
        "description": description,
    }
    if detail_url:
        payload["target_url"] = detail_url
    if args.dry_run:
        import json
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    token = os.environ.get("SBR_GITHUB_TOKEN", "").strip()
    if not token:
        warning("commit-status is enabled but github-token is empty; pass github.token and grant statuses: write.")
        return 0
    if not repo:
        warning("GITHUB_REPOSITORY is empty; skipping commit status.")
        return 0
    if not (len(head) == 40 and all(ch in "0123456789abcdef" for ch in head)):
        warning(f"Cannot resolve a head commit SHA (got {head!r}); skipping commit status.")
        return 0
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    try:
        result = api_request(
            f"{api}/repos/{repo}/statuses/{head}",
            token,
            method="POST",
            payload=payload,
        )
    except ApiError as exc:
        warning(f"Could not publish commit status: {exc}")
        return 0
    url = ""
    if isinstance(result, dict):
        url = str(result.get("target_url") or result.get("url") or "")
    print(f"Published commit status {state} ({context}) for {head}: {description}" + (f" -> {url}" if url else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
