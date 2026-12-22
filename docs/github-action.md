# 在其他仓库使用 SandboxReview GitHub Action

[返回 SandboxReview](../README.md)

SandboxReview 现在提供一个复合 GitHub Action（仓库根目录的 [`action.yml`](../action.yml)）。消费者仓库只需要：

1. 准备 `.sandboxreview/project.json` 和固定浏览器用例；
2. 添加一个 starter workflow；
3. 为默认的 AI 模式配置 `DEEPSEEK_API_KEY` secret。

Action 从调用仓库的 Base 提交读取受信配置，**Base 和 Head 各启动一个独立 OpenSandbox 沙箱**，运行同一套固定用例；默认模式还会执行 DeepSeek 静态审查。

## 默认行为

| `review-mode` | 执行内容 | 需要 `DEEPSEEK_API_KEY` |
| --- | --- | --- |
| `push`（默认） | `push-check`：静态代码审查 + Base/Head 固定套件动态验收 | 需要 |
| `fixed` | `compare --no-ai`：只运行 Base/Head 固定套件动态验收 | 不需要 |

当前 v0.1 要求 `project.json` 声明固定 `suite`（例如 `tests/browser.json`）。`required_goals` / `read_pages` 驱动的 AI 浏览器探索仍属于后续 v2.1 演进范围，不在本版本的验收结论中。

## 快速接入

1. 在目标仓库准备配置和用例，例如：

   ```text
   .sandboxreview/
     project.json
     tests/browser.json
   ```

   配置字段与本地项目相同，见 [项目接入](projects.md)。`repository` 字段可以保持仓库内使用的任意相对值：Action 会在隔离工作区中把它指向实际 checkout。`id` 必须与 workflow 里的 `project-id` 相同。

2. 复制 [starter workflow](../templates/github-action/sandboxreview.yml) 到目标仓库的 `.github/workflows/sandboxreview.yml`，把 `project-id: my-app` 改为配置中的 `id`。模板已把 Action 固定到本轮验证的完整 SHA `1e0fe1b730ec619d95217c2164b71906e0cceccf`；升级时请替换为新的完整 SHA。

3. 首次部署时配置密钥（默认 `push` 模式必需）：

   ```powershell
   gh secret set DEEPSEEK_API_KEY --repo owner/repo
   ```

   也可以在仓库的 **Settings → Secrets and variables → Actions** 中新建同名 repository secret。不要在 `workflow_dispatch` 输入或 workflow 文件中写密钥。

4. 提交 workflow → 触发一次 `push`、非草稿同仓 PR 或手动 `workflow_dispatch`。运行结果在 PR 的 Checks、Actions 运行摘要和 Artifacts 中：

   - Artifact：`sandboxreview-<run_id>-<run_attempt>`，包含 `review.html`、两侧证据和截图；
   - 运行摘要包含模式、Base/Head、结论和 Artifact 提示；
   - 固定套件出现新增回归或步骤失败时 job 失败。

5. 手动指定两个完整 SHA：

   ```powershell
   gh workflow run sandboxreview.yml -R owner/repo `
     -f base_sha=<40位BASE_SHA> -f head_sha=<40位HEAD_SHA>
   ```

## 首次运行与密钥引导

GitHub Actions 没有安全的运行时弹窗输入；`workflow_dispatch` 的 input 会进入运行元数据和日志。因此 Action 的“首次运行要求”是：

- 默认 `push` 模式先执行 preflight；发现 `DEEPSEEK_API_KEY` 为空时，**在启动沙箱和调用模型之前立即失败**；
- 在错误注释和运行摘要中输出设置页面链接、`gh secret set` 命令，以及改用 `fixed` 模式的无密钥选项；
- 管理员存入 secret 后重跑即可，无需修改 Action 或 workflow。

说明：

- 一次完整接入建议流程：先加配置和 workflow，设置 `DEEPSEEK_API_KEY`，再运行。这样不会产生无密钥的失败记录。
- 首次添加 `.sandboxreview` 的 push/手动运行，如果 Base 提交还没有配置，Action 会**仅在非 PR 事件**临时使用 Head 的配置作为 bootstrap，并打印说明；PR 事件仍要求 Base 已包含配置，避免 PR 自行放宽验收条件。
- `fixed` 模式不需要密钥，适合本地/低成本验证；需要 AI 时显式使用默认的 `push` 模式。

## 原仓库还没有 `.sandboxreview` 怎么办

`.sandboxreview/` 是被测仓库自己的接入配置，不是 SandboxReview 自带的，也不会被 Action 自动猜测或生成。目标仓库需要先补上它，再接入 workflow。

最小目录：

```text
目标仓库/
  .github/workflows/sandboxreview.yml   # 从 templates/github-action/ 复制
  .sandboxreview/
    project.json                        # 受测项目配置
    tests/browser.json                  # 至少一个固定用例
```

- `project.json` 的 `id` 必须等于 workflow 的 `project-id`；`suite` 指向固定用例文件（当前 v0.1 必需）。
- `services` 说明目标应用如何启动以及哪个 URL 表示就绪；`setup` 说明依赖安装/构建命令；这些命令都在 Playwright 沙箱内执行。
- `repository` 字段不需要填写目标仓库的 GitHub 路径：Action 会把它改写为隔离工作区中的 checkout 路径。
- 最小可运行示例见 [sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo)（Node 状态页，只含一个固定用例）；更完整的 Vue + FastAPI 示例是 Attention-helper 的 [`.sandboxreview/project.json`](https://github.com/PlutoNebula/Attention-helper/blob/main/.sandboxreview/project.json) 和 [tests/browser.json](https://github.com/PlutoNebula/Attention-helper/blob/main/.sandboxreview/tests/browser.json)。

首次接入顺序（重要）：

1. 先在本地写好 `.sandboxreview`（从 demo 或 Attention-helper 复制后改服务命令、端口、标题与断言）。
2. 把配置、固定用例和 starter workflow 一起提交到默认分支；首次接入推荐直接 push 到 `main`，或先把 onboarding PR 合并。**不要期待“添加配置的 PR”本身能立即通过**：Action 安全策略要求 PR 从 Base 读取配置，Base 还没有配置时会拒绝运行。
3. 对首次接入的 `push` 或 `workflow_dispatch`，如果 Base 还没有配置，Action 会仅为这类非 PR 运行临时使用 Head 配置进行 bootstrap，并打印提示；之后 PR 必须等配置已在 Base 中。
4. 设置 `DEEPSEEK_API_KEY` secret 后运行。只想先验证固定套件可把调用步骤的 `review-mode` 改为 `fixed`，不需要密钥。
5. 第一次 PR 前先确认默认分支已有 `.sandboxreview`；之后 PR 修改配置不会在本轮生效，需要另行合并后重跑。

如果目标仓库没有可用的健康检查 URL，也可以给浏览器验收一个已经能打开的页面作为 `ready`；至少准备一个“打开页面并核对标题/关键文本”的固定用例。

## 安全边界

- 只对同仓库、非草稿 PR 自动执行；fork PR 与草稿跳过。需要外部 PR 时，按 v2.1 计划的批准与环境机制另行接入。
- `project.json` 与 `tests/` 从 `config-ref`（默认 Base）读取，PR 对配置的修改不会在本轮生效。
- `DEEPSEEK_API_KEY` 只注入静态审查那一步的环境变量，不传给 OpenSandbox 容器、应用服务或安装步骤；示例 workflow 使用 repository secret 传递。
- Action 的依赖、引擎版本和镜像摘要应固定；运行时会在临时 GitHub 托管 runner 上启动 OpenSandbox，任务结束后停止 Server 容器。
- 启用 AI 后，选中的 diff、源码片段与摘要会发送给 DeepSeek；请按仓库的数据边界使用。

## 当前限制

- 没有自动 PR 评论、独立 Check 发布、GitHub App、审批、`sandboxreview:skip` 或维护者命令；job 自身即检查，结果通过摘要与 Artifacts 交付。
- 需要自备 `.sandboxreview/project.json`、固定用例和镜像/服务启动配置；尚没有交互式配置向导。
- 视觉模型独立凭据（`VISION_API_KEY`）尚未暴露为 Action 输入；若配置需要浏览器 AI 探索，使用 `push` 模式的 DeepSeek 通道仍需后续验证。
- 当前是 v2.1 通用 Action 的最小落地；完整功能与验收项见 [v2.1 实施计划](plans/01-github-action-plan.md) 和 [联合验收清单](plans/02-implementation-and-acceptance.md)。

## 已验证

- **Attention-helper**：未配置密钥时 [run 51041314958](https://github.com/PlutoNebula/Attention-helper/actions/runs/51041314958) 在 12 秒内被 preflight 阻止，未启动沙箱/模型；配置 `DEEPSEEK_API_KEY` 后 [run 51042774503](https://github.com/PlutoNebula/Attention-helper/actions/runs/51042774503) 完成 DeepSeek 静态审查 + 双路动态验收（静态 `success`，动态 `passed`，5 用例 / 46 断言，2m27s，两个沙箱回收）。
- **`pull_request` 触发**：Attention-helper [PR #2](https://github.com/PlutoNebula/Attention-helper/pull/2) 的 [run 51045232497](https://github.com/PlutoNebula/Attention-helper/actions/runs/51045232497) 通过，约 2m58s；该 PR 仅改文档，静态审查跳过，双路动态 5 用例 / 46 断言通过。
- **独立示例仓库 [sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo)**：只添加 `.sandboxreview/`、`.github/workflows/sandboxreview.yml` 与 `DEEPSEEK_API_KEY`，未修改 SandboxReview 代码。[首次 push](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51043571916) 完成 bootstrap 与双路动态；[真实 diff](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51044049369) 完成静态审查（`success`，无覆盖缺口）+ 双路动态（1 用例 / 3 断言通过）。
- 本轮还修复了 Linux Node 22 runner 上 Vue 组件解析器读取 stdin 的 `EAGAIN` 问题（改用 `/dev/stdin`）；修复前 Attention-helper 的 18 个 Vue 文件全部 `component_helper_failed`，修复后无覆盖缺口。
- Attention-helper 的重部署与验收逐条步骤、失败处理和回滚见 [重部署运行手册](runbooks/attention-helper-redeploy.md)。

## 与 Attention-helper、示例仓库的关系

[Attention-helper](https://github.com/PlutoNebula/Attention-helper) 是本 Action 的首个消费者，[sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo) 是跨仓最小示例。两者的 `.github/workflows/sandboxreview.yml` 调用本仓库的固定版本 Action，`.sandboxreview/` 保存配置和固定用例。试点记录见 [Attention-helper 试点报告](pilots/attention-helper/README.md)。
