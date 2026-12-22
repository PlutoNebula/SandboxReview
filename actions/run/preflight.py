#!/usr/bin/env python3
"""Fail fast on missing model credentials before any sandbox or model work."""

from __future__ import annotations

import os
import sys


def append_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n")
    except OSError:
        pass


def main() -> int:
    mode = (os.environ.get("REVIEW_MODE") or "push").strip()
    key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if mode not in {"push", "fixed"}:
        print(f"::error title=Invalid review-mode::review-mode must be 'push' or 'fixed', got {mode!r}.")
        return 2
    if mode == "fixed":
        print("SandboxReview preflight: review-mode=fixed; no model key required.")
        return 0
    if key:
        print("SandboxReview preflight: review-mode=push; model key present.")
        return 0

    repository = os.environ.get("GITHUB_REPOSITORY", "<owner>/<repo>")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    settings = f"{server}/{repository}/settings/secrets/actions"
    summary = f"""
## SandboxReview：首次使用需要配置 DEEPSEEK_API_KEY

当前 `review-mode=push`（默认）会在固定双路动态验收之外运行 DeepSeek 静态审查。
本次尚未启动沙箱，也没有调用模型。

1. 打开 {settings} 的 **Secrets and variables → Actions**，新建 Repository secret：
   名称 `DEEPSEEK_API_KEY`，值为你的 DeepSeek API Key。
2. 保存后重新运行本工作流。
   也可以在已授权终端执行：`gh secret set DEEPSEEK_API_KEY --repo {repository}`
3. 如果暂时不需要 AI 审查，把调用步骤的 `review-mode` 改为 `fixed`，它只运行固定套件且不需要密钥。

不要把密钥放进 `workflow_dispatch` 输入：输入会进入运行元数据和日志，不是安全存储。
"""
    append_summary(summary)
    print(
        "::error title=DEEPSEEK_API_KEY required::"
        "review-mode=push requires the DEEPSEEK_API_KEY repository secret. "
        "Add it in Settings -> Secrets and variables -> Actions, then rerun. "
        "Use review-mode=fixed to run without a model key."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
