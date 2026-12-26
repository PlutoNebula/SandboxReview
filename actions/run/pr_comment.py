#!/usr/bin/env python3
"""Publish the SandboxReview report to the pull request conversation."""

from __future__ import annotations

import os
import sys

if __package__:
    from .comment import ApiError, api_request, comment_body, comment_identity, current_order, info, warning, write_output
    from .publication import SHA, load_event, load_publication, normalize_mode
else:
    from comment import ApiError, api_request, comment_body, comment_identity, current_order, info, warning, write_output
    from publication import SHA, load_event, load_publication, normalize_mode


def pull_request_number() -> int | None:
    if os.environ.get("GITHUB_EVENT_NAME") not in (None, "pull_request", "pull_request_target"):
        return None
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


def own_comments(api: str, repo: str, number: int, token: str, marker: str) -> list[tuple[str, tuple, int]]:
    matching = []
    for page in range(1, 11):
        items = api_request(
            f"{api}/repos/{repo}/issues/{number}/comments?per_page=100&page={page}", token
        )
        if not isinstance(items, list):
            raise ApiError("GitHub API returned an unexpected issue comment list")
        for item in items:
            identity = comment_identity(item, marker)
            if identity:
                matching.append((*identity, item["id"]))
        if len(items) < 100:
            return matching
    raise ApiError("PR comment history exceeds the safe lookup limit")


def publish(
    *, api: str, repo: str, number: int, token: str, body: str, existing: int | None
) -> str:
    if existing is not None:
        result = api_request(
            f"{api}/repos/{repo}/issues/comments/{existing}",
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
    if not isinstance(result, dict) or not result.get("id"):
        raise ApiError("GitHub did not confirm the report comment")
    return str(result.get("html_url") or "")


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
    result = load_publication(project_id)
    if not SHA.fullmatch(result.head):
        warning("Could not resolve a current head commit; skipping PR comment.")
        return 0
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("SBR_GITHUB_TOKEN", "").strip()
    if not repo or not token:
        warning("PR comment requires GITHUB_REPOSITORY and github-token; skipping.")
        return 0
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    marker = f"<!-- sandboxreview:pr-comment:{project_id} -->"

    def is_current() -> bool:
        pull = api_request(f"{api}/repos/{repo}/pulls/{number}", token)
        live_head = (pull.get("head") or {}).get("sha") if isinstance(pull, dict) else None
        if live_head != result.head:
            info("PR head changed or unavailable. Skipping stale report.")
            write_output("stale", "true")
            return False
        return True

    try:
        comments = own_comments(api, repo, number, token, marker)
        same = [(order, item_id) for sha, order, item_id in comments if sha == result.head]
        newest, existing = max(same, default=((0, 0), None))
        if any(order > current_order() for _, order, _ in comments):
            info("A newer run already published this PR. Skipping stale report.")
            write_output("stale", "true")
            return 0
        # A new Head gets its own comment so a late writer can never PATCH a
        # different commit's report. Only purge superseded comments after success.
        keep = None
        if mode == "always" or result.failed:
            body = comment_body(result).replace(
                f"<!-- sandboxreview:commit-comment:{project_id} -->", marker, 1
            )
            if existing is not None:
                current = api_request(f"{api}/repos/{repo}/issues/comments/{existing}", token)
                if comment_identity(current, marker) != (result.head, newest):
                    info("PR comment changed during publication. Skipping stale report.")
                    write_output("stale", "true")
                    return 0
            if not is_current():
                return 0
            url = publish(api=api, repo=repo, number=number, token=token, body=body, existing=existing)
            keep = existing
            if url:
                write_output("comment-url", url)
            info(f"{'Updated' if existing else 'Created'} SandboxReview PR comment: {url}")
        for sha, order, item_id in comments:
            if item_id == keep:
                continue
            url = f"{api}/repos/{repo}/issues/comments/{item_id}"
            if comment_identity(api_request(url, token), marker) != (sha, order):
                continue
            if not is_current():
                break
            api_request(url, token, method="DELETE")
            info(f"Removed obsolete SandboxReview PR comment {item_id}.")
    except ApiError as exc:
        warning(f"Could not update PR comments: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
