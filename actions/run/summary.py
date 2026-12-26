#!/usr/bin/env python3
"""Append the newest SandboxReview summary to the GitHub Actions job summary."""

from __future__ import annotations

import os

if __package__:
    from .publication import load_publication
else:
    from publication import load_publication


def main() -> int:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return 0
    project_id = os.environ.get("SBR_PROJECT_ID", "")
    if not project_id:
        return 0
    result = load_publication(project_id)
    if result.problem:
        text = [f"验收未完成 · {result.problem}"]
    else:
        latest = result.directory / "summary.md"
        text = latest.read_text(encoding="utf-8", errors="replace").splitlines() if latest.is_file() else [
            f"门禁 {result.report['gate']['decision']} · 详细摘要不可用"
        ]
    mode = os.environ.get("SBR_REVIEW_MODE", "push")
    base, head = result.base, result.head
    lines = [
        "",
        "## SandboxReview 运行结果",
        "",
        f"- 模式：`{mode}`",
        f"- Base：`{base}`",
        f"- Head：`{head}`",
        f"- 配置来源：`{'AI 自动生成（Base 无 .sandboxreview）' if os.environ.get('SBR_CONFIG_SOURCE') == 'generated' else '仓库 .sandboxreview'}`",
        f"- 运行日志：{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
        f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}",
        "",
        *text[:24],
        "",
        "完整报告、截图与证据请从本次运行的 Artifacts 下载。"
        if not result.problem and os.environ.get("SBR_ARTIFACT_URL") else "",
        "",
    ]
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
