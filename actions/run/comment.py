#!/usr/bin/env python3
"""Publish a detailed SandboxReview result as a commit comment.

Commit comments are opt-in through the commit-comment action input. The
comment is updated in place on reruns using a hidden marker, so it never
duplicates a report for the same project and commit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

if __package__:
    from . import publication
else:
    import publication


# Original entry point used by local report consumers.
report_failed = publication.report_failed
MAX_COMMENT = 60000
MAX_ERROR_CHARS = 1600
MAX_DETAIL_ITEMS = 8
REASON_LABELS = {
    "regression_candidate": "回归候选",
    "required_gap": "必需覆盖缺口",
    "existing_failure": "既有失败",
    "new_failure": "新增失败",
}


def warning(message: str) -> None:
    print(f"::warning title=SandboxReview publication::{message}")


def info(message: str) -> None:
    print(message)


def write_output(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{key}={value}\n")
    except OSError:
        pass


def text_value(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def inline(value: object, limit: int = 360) -> str:
    text = text_value(value).replace("\r", " ").replace("\n", " ").replace("`", "\\`")
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return f"`{text}`"


def code_block(value: str, language: str = "text") -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    runs = re.findall(r"`+", text)
    fence = "`" * max(3, max((len(run) for run in runs), default=0) + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def format_counts(counts: object) -> str:
    if not isinstance(counts, dict) or not counts:
        return "—"
    labels = {
        "passed": "通过",
        "failed": "失败",
        "regression_candidate": "回归候选",
        "existing_failure": "既有失败",
        "inconclusive": "不确定",
        "execution_error": "执行错误",
        "blocked": "被阻断",
    }
    return " · ".join(
        f"{labels.get(str(key), str(key))} {value}" for key, value in counts.items()
    )


def decision_label(decision: str) -> str:
    return {
        "block": "阻断合并",
        "warn": "通过但有警告",
        "allow": "允许",
    }.get(decision, decision or "未知")


def find_step(result: dict, side: str, assertion_id: str) -> dict:
    side_data = result.get(side) or {}
    for step in side_data.get("steps") or []:
        if isinstance(step, dict) and step.get("id") == assertion_id:
            return step
    return {}


def failure_details(report: dict) -> list[tuple[dict, dict, str, dict, dict]]:
    failures: list[tuple[dict, dict, str, dict, dict]] = []
    for result in report.get("results") or []:
        if not isinstance(result, dict):
            continue
        for assertion in result.get("assertions") or []:
            if not isinstance(assertion, dict) or assertion.get("status") == "passed":
                continue
            assertion_id = str(assertion.get("id") or "?")
            failures.append(
                (
                    result,
                    assertion,
                    assertion_id,
                    find_step(result, "base", assertion_id),
                    find_step(result, "head", assertion_id),
                )
            )
    return failures


def static_warning_text(item: object) -> str:
    if not isinstance(item, dict):
        return text_value(item)
    bits = [str(item.get("stage") or "warning")]
    if item.get("reason"):
        bits.append(str(item["reason"]))
    if item.get("path"):
        bits.append(str(item["path"]))
    if item.get("rejected_comments") is not None:
        bits.append(f"rejected_comments={item['rejected_comments']}")
    return " / ".join(bits)


def build_comment(
    *,
    project_id: str,
    report: dict,
    static: dict,
    run_url: str,
    run_id: str,
    attempt: str,
    artifact_url: str,
    artifact_name: str,
    review_mode: str,
    base: str,
    head: str,
    config_source: str,
    problem: str = "",
) -> str:
    marker = f"<!-- sandboxreview:commit-comment:{project_id} -->"
    marker += f"\n<!-- sandboxreview:result:{head}:{run_id}:{attempt} -->"
    problem = problem or publication.report_problem(report) or publication.identity_problem(report, project_id, base, head)
    if problem:
        return (
            f"{marker}\n## SandboxReview 验收未完成\n\n"
            f"- Head {inline(head)}\n- {problem}\n"
            + (f"- [查看运行日志]({run_url})\n" if run_url else "")
        )
    gate = report["gate"]
    decision = gate["decision"]
    failed = decision == "block"
    title = "## SandboxReview 验收失败" if failed else "## SandboxReview 验收通过"
    if not failed and decision == "warn":
        title += "（有警告）"

    lines: list[str] = [marker, title, ""]
    source_label = {
        "generated": "AI 自动生成（Base 无 .sandboxreview，未经人工审核）",
        "repository": "仓库 .sandboxreview",
    }.get(config_source, "—")
    artifact_link = f" · [{artifact_name}]({artifact_url})" if artifact_url else ""
    lines += [
        f"- 项目：{inline(project_id)} · 模式：{inline(review_mode or '—')}",
        f"- Base：{inline(base or '—')} → Head：{inline(head or '—')}",
        f"- 配置来源：{source_label}",
        f"- 运行：[run {run_id}]({run_url}){artifact_link}",
        "",
        f"### 门禁 · {decision_label(decision)}",
        "",
        f"- 结论：{inline(gate.get('verdict') or '—')} · GitHub conclusion：{inline(gate.get('conclusion') or '—')} · 退出码：{inline(gate.get('exit_code', '—'))}",
    ]
    reasons = gate.get("reasons") or []
    if reasons:
        lines.append("")
        for reason in reasons[:20]:
            if not isinstance(reason, dict):
                continue
            action = str(reason.get("action") or "")
            name = str(reason.get("reason") or "")
            label = REASON_LABELS.get(name)
            parts = [f"`{action}`", f"`{name}`" + (f"（{label}）" if label else "")]
            if reason.get("case"):
                parts.append(f"用例 `{reason['case']}`")
            if reason.get("assertion"):
                parts.append(f"断言 `{reason['assertion']}`")
            lines.append("- " + " · ".join(parts))
    else:
        lines.append("- 无门禁阻断项")

    sides = report.get("sides") or {}
    if isinstance(sides, dict) and sides:
        lines += ["", "### 环境与执行", ""]
        for label, key in (("Base", "base"), ("Head", "head")):
            side = sides.get(key) or {}
            if not isinstance(side, dict):
                continue
            side_status = str(side.get("status") or "—")
            error = side.get("error")
            message = ""
            if isinstance(error, dict):
                etype = str(error.get("type") or "Error")
                emsg = str(error.get("message") or "").strip()
                message = f"{etype}: {emsg}" if emsg else etype
            elif error:
                message = text_value(error)
            if message:
                if len(message) > MAX_ERROR_CHARS:
                    message = message[:MAX_ERROR_CHARS].rstrip() + "\n…（错误已截断）"
                lines += [f"- {label}：`{side_status}` · 错误：", "", code_block(message), ""]
            else:
                lines.append(f"- {label}：`{side_status}`")

    failures = failure_details(report)
    if failures:
        lines += ["", f"### 未通过断言（{len(failures)}）", ""]
        for result, assertion, assertion_id, base_step, head_step in failures[:MAX_DETAIL_ITEMS]:
            case_id = str(result.get("id") or "?")
            case_title = str(result.get("title") or "")
            status = str(assertion.get("status") or "failed")
            base_data = assertion.get("base") or {}
            head_data = assertion.get("head") or {}
            lines += [f"#### `{case_id}` / `{assertion_id}` · `{status}`", "", f"- 用例：{case_title or '—'}"]
            if base_data or head_data:
                expected = base_data.get("expected")
                if expected is None:
                    expected = head_data.get("expected")
                lines.append(f"- 预期：{inline(expected) if expected is not None else '—'}")
                for side, data, step in (("Base", base_data, base_step), ("Head", head_data, head_step)):
                    side_status = data.get("status") or "—"
                    actual = data.get("actual")
                    actual_text = inline(actual) if actual is not None else "—"
                    if data.get("actual_truncated"):
                        actual_text += "（已截断）"
                    lines.append(f"- {side}：`{side_status}` · 实际 {actual_text}")
                    error = step.get("error")
                    if isinstance(error, str) and error.strip():
                        clipped = error.strip()
                        if len(clipped) > MAX_ERROR_CHARS:
                            clipped = clipped[:MAX_ERROR_CHARS].rstrip() + "\n…（错误已截断）"
                        lines += [f"- {side} 错误：", "", code_block(clipped), ""]
            else:
                base_result = result.get("base") or {}
                head_result = result.get("head") or {}
                lines.append(
                    f"- 执行状态：Base `{base_result.get('status') or '—'}` · "
                    f"Head `{head_result.get('status') or '—'}`（未产生断言值）"
                )
            lines.append("")
            if len(lines) > MAX_COMMENT - 3000:
                lines.append("…（其余失败详情已省略）")
                break
        if len(failures) > MAX_DETAIL_ITEMS:
            lines.append(f"…另有 {len(failures) - MAX_DETAIL_ITEMS} 条失败断言。")
    else:
        non_passed_cases = [
            (str(item.get("id")), str(item.get("status")))
            for item in report.get("results") or []
            if isinstance(item, dict) and item.get("status") != "passed"
        ]
        if non_passed_cases:
            lines += ["", "### 未通过用例", ""]
            for case_id, status in non_passed_cases[:20]:
                lines.append(f"- `{case_id}` · `{status}`")

    coverage = report.get("coverage") or {}
    missing = coverage.get("missing") or []
    lines += ["", "### 覆盖与统计", ""]
    lines.append(f"- 用例：{format_counts(report.get('counts'))}")
    lines.append(f"- 断言：{format_counts(report.get('assertion_counts'))}")
    if isinstance(coverage, dict) and coverage:
        missing_text = "、".join(f"`{item}`" for item in missing) if missing else "无"
        lines.append(f"- 必需覆盖缺失：{missing_text}")

    if static:
        static_summary = static.get("summary") or {}
        lines += ["", "### 静态审查", "", f"- 状态：{inline(static.get('status') or '—')}"]
        summary_bits = []
        for key in (
            "files_selected", "files_reviewed", "comments", "rejected_comments",
            "chunks_attempted", "chunks_reviewed", "elapsed_seconds",
        ):
            if key in static_summary:
                summary_bits.append(f"{key}={static_summary[key]}")
        if summary_bits:
            lines.append("- 摘要：" + " · ".join(summary_bits))
        warnings = static.get("warnings") or []
        if warnings:
            lines.append("- 警告：")
            for item in warnings[:5]:
                lines.append(f"  - `{static_warning_text(item)}`")
            if len(warnings) > 5:
                lines.append(f"  - …另有 {len(warnings) - 5} 条")
        comments = [item for item in static.get("comments") or [] if isinstance(item, dict)]
        if comments:
            lines += ["", f"#### 静态发现（{len(comments)}）", ""]
            for item in comments[:MAX_DETAIL_ITEMS]:
                location = str(item.get("path") or "?")
                if item.get("start_line"):
                    location += f":{item['start_line']}"
                lines.append(
                    f"- **{item.get('severity') or 'info'}** `{location}` · {item.get('title') or '未命名发现'}"
                )
                if item.get("content"):
                    lines.append(f"  - {str(item['content']).strip()[:800]}")
                if item.get("suggestion"):
                    lines.append(f"  - 建议：{str(item['suggestion']).strip()[:800]}")
            if len(comments) > MAX_DETAIL_ITEMS:
                lines.append(f"…另有 {len(comments) - MAX_DETAIL_ITEMS} 条静态发现。")
        else:
            lines.append("- 未产生通过引用校验的静态发现。")

    lines += [
        "",
        "---",
        "由 [SandboxReview](https://github.com/PlutoNebula/SandboxReview) 自动发布或更新。",
    ]
    body = "\n".join(lines).strip() + "\n"
    if len(body) > MAX_COMMENT:
        body = body[: MAX_COMMENT - 120].rstrip() + "\n…（评论过长已截断）\n"
    return body


class ApiError(RuntimeError):
    pass


def api_request(url: str, token: str, method: str = "GET", payload: dict | None = None) -> object:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "SandboxReview-Action",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(800).decode("utf-8", "replace").strip()
        except OSError:
            pass
        raise ApiError(f"GitHub API HTTP {exc.code}: {detail[:300]}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ApiError(f"GitHub API request failed: {exc}") from None
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        raise ApiError("GitHub API returned a non-JSON response") from None


def current_order() -> tuple[int, int]:
    return int(os.environ.get("GITHUB_RUN_ID") or 0), int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1)


def comment_identity(item: dict, marker: str) -> tuple[str, tuple[int, int]] | None:
    """Only manage our own bot's exact marker. Quoted reports and human comments are out of scope."""
    if not isinstance(item, dict) or not isinstance(item.get("id"), int):
        return None
    author = item.get("user") or {}
    if (not isinstance(author, dict) or author.get("login") != "github-actions[bot]"
            or author.get("type", "Bot") != "Bot"):
        return None
    body = str(item.get("body") or "").replace("\r\n", "\n")
    first, _, rest = body.partition("\n")
    if first != marker:
        return None
    match = re.match(r"<!-- sandboxreview:result:([0-9a-f]{40}):(\d+):(\d+) -->\n", rest)
    if match:
        return match[1], (int(match[2]), int(match[3]))
    # Pre-migration comments used a fixed, human-readable header.
    if rest.startswith("## SandboxReview 验收"):
        header = rest.split("###", 1)[0]
        head = re.search(r"→ Head：`([0-9a-f]{40})`", header)
        run = re.search(r"运行：\[run (\d+)\]", header)
        if head and run:
            return head[1], (int(run[1]), 0)
    return None


def find_existing_comment(api: str, repo: str, head: str, token: str, marker: str) -> dict | None:
    for page in range(1, 11):
        url = f"{api}/repos/{repo}/commits/{head}/comments?per_page=100&page={page}"
        items = api_request(url, token)
        if not isinstance(items, list):
            raise ApiError("GitHub API returned an unexpected commit comment list")
        for item in items:
            identity = comment_identity(item, marker)
            if identity and identity[0] == head:
                if identity[1] > current_order():
                    raise ApiError("A newer commit comment is already published")
                return item
        if len(items) < 100:
            break
    return None


def publish_comment(
    *,
    api: str,
    repo: str,
    head: str,
    token: str,
    marker: str,
    body: str,
    existing: dict | None,
) -> str:
    if existing and existing.get("id") is not None:
        result = api_request(
            f"{api}/repos/{repo}/comments/{existing['id']}",
            token,
            method="PATCH",
            payload={"body": body},
        )
    else:
        result = api_request(
            f"{api}/repos/{repo}/commits/{head}/comments",
            token,
            method="POST",
            payload={"body": body},
        )
    if isinstance(result, dict) and result.get("html_url"):
        return str(result["html_url"])
    return ""


def comment_body(result: publication.Publication) -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""
    artifact_url = os.environ.get("SBR_ARTIFACT_URL", "").strip()
    artifact_name = os.environ.get("SBR_ARTIFACT_NAME", "").strip() or f"sandboxreview-{run_id}-{attempt}"
    static = publication.read_json(result.directory / "static.json") if result.directory and not result.problem else {}
    return build_comment(
        project_id=result.project_id, report=result.report, static=static,
        run_url=run_url, run_id=run_id or "0", attempt=attempt,
        artifact_url=artifact_url, artifact_name=artifact_name,
        review_mode=os.environ.get("SBR_REVIEW_MODE", ""),
        base=result.base, head=result.head,
        config_source=os.environ.get("SBR_CONFIG_SOURCE", ""), problem=result.problem,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Print the comment body without calling GitHub")
    parser.add_argument("--report-dir", help="Use a specific report attempt directory (for local testing)")
    args = parser.parse_args()

    mode = publication.normalize_mode(os.environ.get("SBR_COMMIT_COMMENT", "off"))
    if mode is None:
        print("::error title=SandboxReview commit comment::commit-comment must be off, failure, or always.")
        return 2
    if mode == "off":
        return 0
    project_id = os.environ.get("SBR_PROJECT_ID", "").strip()
    if not project_id:
        warning("SBR_PROJECT_ID is empty; skipping commit comment.")
        return 0
    result = publication.load_publication(project_id, args.report_dir)
    head = result.head
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    body = comment_body(result)
    if args.dry_run:
        print(body)
        return 0
    token = os.environ.get("SBR_GITHUB_TOKEN", "").strip()
    if not token:
        warning("commit-comment is enabled but github-token is empty; pass github.token and grant contents: write.")
        return 0
    if not repo:
        warning("GITHUB_REPOSITORY is empty; skipping commit comment.")
        return 0
    if not publication.SHA.fullmatch(head):
        warning(f"Cannot resolve a head commit SHA (got {head!r}); skipping commit comment.")
        return 0
    marker = f"<!-- sandboxreview:commit-comment:{project_id} -->"
    should_post = mode == "always" or result.failed
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    try:
        existing = find_existing_comment(api, repo, head, token, marker)
        if not should_post and existing is None:
            info("SandboxReview passed; commit-comment=failure and no existing comment to update.")
            return 0
        url = publish_comment(
            api=api, repo=repo, head=head, token=token, marker=marker,
            body=body, existing=existing,
        )
        action = "Updated" if existing else "Created"
        if url:
            write_output("comment-url", url)
        print(f"{action} SandboxReview commit comment: {url}")
    except ApiError as exc:
        warning(f"Could not publish commit comment: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
