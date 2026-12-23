#!/usr/bin/env python3
"""Publish the SandboxReview report to the pull request conversation."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from comment import (
    ApiError,
    api_request,
    build_comment,
    find_latest_run,
    info,
    load_event,
    read_json,
    report_failed,
    resolve_commits,
    warning,
    write_output,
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


def pull_request_number() -> int | None:
    event = load_event()
    pull = event.get("pull_request") or {}
    number = pull.get("number") or event.get("number")
    try:
        if number:
            return int(number)
    except (TypeError, ValueError):
        pass
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/pull/"):
        try:
            return int(ref.split("/")[2])
        except (IndexError, ValueError):
            pass
    return None


def find_existing(api: str, repo: str, number: int, token: str, marker: str) -> dict | None:
    for page in range(1, 11):
        items = api_request(
            f"{api}/repos/{repo}/issues/{number}/comments?per_page=100&page={page}", token
        )
        if not isinstance(items, list):
            raise ApiError("GitHub API returned an unexpected issue comment list")
        for item in items:
            if isinstance(item, dict) and marker in str(item.get("body") or ""):
                return item
        if len(items) < 100:
            break
    return None


def publish(
    *, api: str, repo: str, number: int, token: str, body: str, existing: dict | None
) -> str:
    if existing and existing.get("id") is not None:
        result = api_request(
            f"{api}/repos/{repo}/issues/comments/{existing['id']}",
            token,
            method="PATCH",
            payload={"body": body},
        )
    else:
        result = api_request(
            f"{api}/repos/{repo}/issues/{number}/comments",
            token,
            method="POST",
            payload={"body": body},
        )
    return str(result.get("html_url") or "") if isinstance(result, dict) else ""


def main() -> int:
    mode = normalize_mode(os.environ.get("SBR_PR_COMMENT", "off"))
    if mode is None:
        print("::error title=SandboxReview PR comment::pr-comment must be off, failure, or always.")
        return 2
    if mode == "off":
        return 0
    number = pull_request_number()
    if number is None:
        info("SandboxReview PR comment: not a pull request event; skipping.")
        return 0
    project_id = os.environ.get("SBR_PROJECT_ID", "").strip()
    if not project_id:
        warning("SBR_PROJECT_ID is empty; skipping PR comment.")
        return 0
    work = Path(os.environ.get("SBR_WORK", "."))
    run_dir = find_latest_run(work, project_id)
    if run_dir is None or not (run_dir / "report.json").is_file():
        info("No SandboxReview report was generated; skipping PR comment.")
        return 0
    report = read_json(run_dir / "report.json")
    if not report:
        warning(f"Could not read report at {run_dir}; skipping PR comment.")
        return 0
    static_path = run_dir / "static.json"
    static = read_json(static_path) if static_path.is_file() else {}
    failed = report_failed(report)
    should_post = mode == "always" or (mode == "failure" and failed)
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("SBR_GITHUB_TOKEN", "").strip()
    if not repo or not token:
        warning("PR comment requires GITHUB_REPOSITORY and github-token; skipping.")
        return 0
    base, head = resolve_commits()
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if run_id else ""
    artifact_url = os.environ.get("SBR_ARTIFACT_URL", "").strip()
    artifact_name = os.environ.get("SBR_ARTIFACT_NAME", "").strip() or f"sandboxreview-{run_id}-{attempt}"
    if not artifact_url and run_url:
        artifact_url = f"{run_url}/artifacts"
    body = build_comment(
        project_id=project_id,
        report=report,
        static=static,
        run_url=run_url,
        run_id=run_id or "?",
        attempt=attempt,
        artifact_url=artifact_url,
        artifact_name=artifact_name,
        review_mode=os.environ.get("SBR_REVIEW_MODE", ""),
        base=base,
        head=head,
        config_source=os.environ.get("SBR_CONFIG_SOURCE", ""),
    )
    marker = f"<!-- sandboxreview:pr-comment:{project_id} -->"
    body = body.replace(f"<!-- sandboxreview:commit-comment:{project_id} -->", marker, 1)
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    try:
        existing = find_existing(api, repo, number, token, marker)
        if not should_post and existing is None:
            info("SandboxReview passed; pr-comment=failure and no existing PR comment to update.")
            return 0
        url = publish(api=api, repo=repo, number=number, token=token, body=body, existing=existing)
        if url:
            write_output("comment-url", url)
        print(f"{'Updated' if existing else 'Created'} SandboxReview PR comment: {url}")
    except ApiError as exc:
        warning(f"Could not publish PR comment: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
