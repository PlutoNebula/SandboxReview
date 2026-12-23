# SandboxReview 自检配置

本目录让 SandboxReview 自己使用 [根目录的复合 Action](../action.yml) 和 [starter workflow](../templates/github-action/sandboxreview.yml)。

- [`project.json`](project.json)：在沙箱中安装运行依赖，启动本地 `api_server.py`，以 `/api/v1/health` 作为就绪检查。
- [`tests/browser.json`](tests/browser.json)：两条固定用例。
  - `health`：健康检查返回 HTTP 200，且 JSON `status` 为 `ok`；
  - `regressions-ui`：`/regressions` 页面可打开，显示“Web 回归验收”标题、“提交对比”按钮和“项目”字段。

为什么只覆盖这些：SandboxReview 本身是 CLI / FastAPI 工具，没有独立业务 Web 应用。这里选择稳定、无外部数据库依赖的自有 HTTP 入口作为自检面，验证 Action 的安装依赖、启动服务、双版本 Playwright、断言比较和门禁链路。真正的引擎逻辑主要由仓库自身的 Python 测试与静态审查覆盖。

工作流默认 `review-mode: push`：静态审查本次仓库改动，同时按 Base/Head 双版本执行上面的固定用例；失败时会发布 PR/commit 报告和 `sandboxreview/sandboxreview` commit status。

本地复现时，把本目录放到 `projects/sandboxreview/`，并将仓库检出到 `projects/sandboxreview/repository/`，然后从 SandboxReview 根目录运行 `uv run --locked compare_projects.py compare sandboxreview <BASE_SHA> <HEAD_SHA> --no-ai`。
