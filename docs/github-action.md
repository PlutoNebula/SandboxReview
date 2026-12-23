# 在其他仓库使用 SandboxReview GitHub Action

[返回 SandboxReview](../README.md)

SandboxReview 现在提供一个复合 GitHub Action（仓库根目录的 [`action.yml`](../action.yml)）。消费者仓库需要：

1. 添加一个 starter workflow；
2. 配置 `DEEPSEEK_API_KEY` secret；
3. 如果有自己的 `.sandboxreview/project.json` 与固定用例，直接提交它们；**如果没有，workflow 里的 `prepare` job 会读取 Base 提交的 README/文档，用 DeepSeek 自动生成一套候选配置和固定用例**，再交给 `review` job 使用。

Action 优先使用 Base 提交中已有的 `.sandboxreview`；已有配置不会被覆盖。没有配置时生成 job 会产出 `sandboxreview-generated-config-<run_id>-<attempt>`，由 review job 消费。**Base 和 Head 各启动一个独立 OpenSandbox 沙箱**，运行同一套固定用例；默认模式还会执行 DeepSeek 静态审查。

## 默认行为

| `review-mode` | 执行内容 | 需要 `DEEPSEEK_API_KEY` |
| --- | --- | --- |
| `push`（默认） | `push-check`：静态代码审查 + Base/Head 固定套件动态验收 | 需要 |
| `fixed` | `compare --no-ai`：只运行 Base/Head 固定套件动态验收 | 不需要 |

当前 v0.1 要求 `project.json` 声明固定 `suite`（例如 `tests/browser.json`）。`required_goals` / `read_pages` 驱动的 AI 浏览器探索仍属于后续 v2.1 演进范围，不在本版本的验收结论中。

如果 Base 没有 `.sandboxreview`，请同时看“自动生成配置（prepare job）”：生成需要模型密钥；即使 review 使用 `fixed`，缺少配置时也需要先生成。

## 快速接入

1. 可选：在目标仓库准备自己的配置和用例，例如：

   ```text
   .sandboxreview/
     project.json
     tests/browser.json
   ```

   配置字段与本地项目相同，见 [项目接入](projects.md)。`repository` 字段可以保持仓库内使用的任意相对值：Action 会在隔离工作区中把它指向实际 checkout。`id` 必须与 workflow 里的 `project-id` 相同。**如果这个目录不存在，workflow 的 prepare job 会自动生成它，不需要提前手写。**

2. 复制 [starter workflow](../templates/github-action/sandboxreview.yml) 到目标仓库的 `.github/workflows/sandboxreview.yml`，把两处 `project-id: my-app` 改为配置中的 `id`（没有配置时，这个 ID 会写入生成结果）。模板已把 Action 固定到完整 SHA `5db764ee8717481fe6f5de7d46facaf72188b0ce`；升级时请替换为新的完整 SHA。

   模板的 `review` job 默认给 `contents: write`、`statuses: write`、`pull-requests: write`、`issues: write` 并传 `github-token: ${{ github.token }}`：`pr-comment: always` 把报告发到 PR 评论区并在重跑时更新；`commit-comment: failure` 只在验收失败时发 commit 评论；`commit-status: always` 每次发布短 commit status。若不需要这些功能，删除对应输入与权限并降回 `contents: read`。

3. 首次部署时配置密钥（默认 `push` 模式必需）：

   ```powershell
   gh secret set DEEPSEEK_API_KEY --repo owner/repo
   ```

   也可以在仓库的 **Settings → Secrets and variables → Actions** 中新建同名 repository secret。不要在 `workflow_dispatch` 输入或 workflow 文件中写密钥。

4. 提交 workflow → 触发一次 `push`、非草稿同仓 PR 或手动 `workflow_dispatch`。运行结果在 PR 的 Checks、Actions 运行摘要和 Artifacts 中：

   - Artifact：`sandboxreview-<run_id>-<run_attempt>`，包含 `review.html`、两侧证据和截图；
   - 运行摘要包含模式、Base/Head、结论和 Artifact 提示；
- 失败时 Head commit 会收到详细 commit comment（见下方“Commit comment”章节），并有一条带详情链接的 commit status（见“Commit status”章节）；
   - 固定套件出现新增回归或步骤失败时 job 失败。

5. 手动指定两个完整 SHA：

   ```powershell
   gh workflow run sandboxreview.yml -R owner/repo `
     -f base_sha=<40位BASE_SHA> -f head_sha=<40位HEAD_SHA>
   ```

## 首次运行与密钥引导

GitHub Actions 没有安全的运行时弹窗输入；`workflow_dispatch` 的 input 会进入运行元数据和日志。因此 Action 的“首次运行要求”是：

- Base 没有 `.sandboxreview` 时，先由 prepare job 的 preflight 检查 `DEEPSEEK_API_KEY`；缺失时**在调用 DeepSeek 之前立即失败**，并在错误注释和运行摘要中给出设置页面链接、`gh secret set` 命令；
- Base 已有 `.sandboxreview` 且 review 使用默认 `push` 模式时，review Action 的 preflight 同样在启动沙箱和调用模型之前检查密钥；
- 在错误注释和运行摘要中输出设置页面链接、`gh secret set` 命令，以及改用 `fixed` 模式的无密钥选项；
- 管理员存入 secret 后重跑即可，无需修改 Action 或 workflow。

说明：

- 一次完整接入建议流程：添加 workflow → 设置 `DEEPSEEK_API_KEY` → 运行。这样不会产生无密钥的失败记录。
- `fixed` 模式在 Base 已有 `.sandboxreview` 时不需要密钥；如果 Base 没有配置而需要自动生成，生成 job 仍需要密钥。

## Commit comment：在 Head commit 发布失败说明

两 job 模板默认开启 `commit-comment: failure`。验收（静态 + 动态）完成后，Action 会向本次 **Head commit** 发布（或更新）一条 commit comment：

- 门禁结论、退出码与 `gate.reasons`（如 `regression_candidate`、`required_gap`）；
- 失败断言的用例/断言 ID、预期值、Base 与 Head 实际值，以及执行错误摘录；
- 静态审查状态、必需覆盖缺失、被拒绝评论的警告与已核实发现；
- 用例/断言统计、运行日志链接与 Artifacts 下载链接。

相关输入：

| 输入 | 说明 |
| --- | --- |
| `commit-comment` | `off`（Action 默认）、`failure`（仅失败时发布，模板默认）、`always`（通过也发布） |
| `github-token` | 发布评论使用的 token；模板传 `${{ github.token }}` |

权限与行为：

- **commit comment 需要 `contents: write`**。模板只给 `review` job 该权限，`prepare` job 保持 `contents: read`；`github-token` 只注入发布评论的步骤，不传给沙箱、应用或模型步骤。若不需要 commit comment，删除 `commit-comment`/`github-token` 输入并把 `review` job 权限降回 `contents: read`。
- 评论带隐藏标记 `<!-- sandboxreview:commit-comment:<project-id> -->`；同一项目、同一 Head commit 重跑时会查找并更新原评论，不重复刷屏。`failure` 模式下若同一提交之后通过，会更新已有的失败评论为通过状态；从未失败过时不创建通过评论。
- 仅当报告存在时发布；preflight、环境安装或沙箱创建在报告生成前失败时，不会创建 commit comment，请查看运行摘要和 job 日志。
- 若 token 缺失/权限不足/GitHub API 失败，Action 只输出 warning，不改变验收结论。
- `pull_request` 使用 Head commit，`push` 使用推送后的 commit；fork PR 仍按模板跳过（只读 token 不能发布）。commit comment 显示在 commit 页面，不一定出现在 PR Conversation；完整报告仍以 Artifact 为准。
- 评论正文最多约 60 KB；错误摘录和发现数量会截断，完整内容见 Artifacts。

## Commit status + 详情链接

两 job 模板默认开启 `commit-status: always`。验收完成后 Action 会在 **Head commit** 上发布一条 commit status：

- `context`：`sandboxreview/<project-id>`；
- `state`：验收通过（含仅有 warning 的通过）为 `success`，门禁阻断为 `failure`；
- `description`：140 字符以内，例如 `SandboxReview failed: regression timer_flow/timer_reset` 或 `SandboxReview passed: 5 cases, 46 assertions`；
- `target_url`：有 PR 评论时优先直链 PR 评论；否则有 commit comment 时链接该评论；再否则链接本次 Actions run。

相关输入：

| 输入 | 说明 |
| --- | --- |
| `commit-status` | `off`（Action 默认）、`failure`（仅失败时发布）、`always`（通过也发布，模板默认） |
| `github-token` | 发布评论/状态使用的 token；模板传 `${{ github.token }}` |

行为与权限：

- **commit status 需要 `statuses: write`**；模板的 `review` job 同时授予 `statuses: write` 和 `contents: write`（后者用于 commit comment）。
- 状态发布使用同一个 `github-token`，只注入发布评论/状态步骤，不传给沙箱或应用。仅想发 commit status 时可设 `commit-comment: off`、`commit-status: always`，并把权限降为 `statuses: write`（加读取仓库所需权限）。
- 同一 context/commit 重跑时 GitHub 会保留历史并展示最新状态；不像 commit comment 那样原地编辑，但 `target_url` 会指向最新的详情。
- 仅当报告存在时发布；报告生成前失败不发 commit status。token 缺失、权限不足或 API 失败只输出 warning，不改变验收结论。
- fork PR 只读 token 仍无法发布；`pull_request` 使用 Head commit，`push` 使用推送后的 commit。

## PR comment：把报告发到 PR 评论区

模板默认开启 `pr-comment: always`。对于 `pull_request` 事件，验收完成后 Action 会把与 commit comment 相同格式的报告发到 PR Conversation：

- 结论与门禁原因、Base/Head 执行状态与启动错误；
- 失败断言的预期值/两侧实际值/错误摘录；
- 静态发现、必需覆盖缺口、统计；
- 运行日志与 Artifacts 链接。

相关输入与权限：

| 输入 | 说明 |
| --- | --- |
| `pr-comment` | `off`（Action 默认）、`failure`（仅失败时发布）、`always`（通过也发布，模板默认） |
| `github-token` | 同一个 token；PR 评论需要 `pull-requests: write`（模板同时授予 `issues: write` 兼容 issue-comment API） |

- 评论带隐藏标记 `<!-- sandboxreview:pr-comment:<project-id> -->`；同一项目、同一 PR 重跑时更新同一条评论，不重复刷屏；`failure` 模式下若之后通过，会把原失败评论更新为通过。
- 只有 `pull_request` / `pull_request_target` 事件才有 PR 评论；`push`、`workflow_dispatch` 没有 PR 上下文，只发 commit comment/status（如有）。
- preflight 失败、报告不存在时不发 PR 评论；token 缺失/权限不足/API 失败只输出 warning，不改变验收结论。
- PR 评论与 commit comment 内容相同；如果只需要 PR 评论，可把 `commit-comment` 设为 `off`。commit status 的详情链接会优先指向 PR 评论。

## 生成预检（Generation preflight）

无 `.sandboxreview` 时，模板的 `prepare` job 在生成配置之后、上传 artifact 之前，会调用同一个 Action 的 `preflight-only: true` 模式：

1. 将生成的配置按 Base=Head 实际运行一遍（真实 setup、services、ready URL 和生成的用例）；
2. 若失败，把报告中的 Base/Head 启动错误、失败断言、覆盖缺口和命令日志交给 DeepSeek，要求修复整套生成的 `project.json` + `tests/browser.json`；
3. 最多自动修复 `preflight-repairs` 轮（模板为 2），每轮修复后重新执行 Base=Head 预检；
4. 只有预检通过才上传（可能已被修复的）生成配置，随后 review job 才执行真实 Base/Head 验收。

若预检在修复后仍然失败：

- `prepare` job 直接失败，report 为 `generation preflight failed`，**不会进入 review，也不会产生 `required_gap` 验收报告**；
- 运行摘要列出最后一次失败原因与修复建议（依赖安装、数据库/env、ready URL、用例覆盖等）；
- 生成配置预检与修复不替代人工责任：生成器的环境推断仍可能不完整，失败时请补 `.sandboxreview` 或修复生成器。

生成上下文还会读取 PR 标题/描述、提交信息和 changed files（`change_focus`），但只作为“本次应关注哪些流程”的提示。预检会用 changed files 做启发式覆盖检查（例如 `pomodoro.js` 应出现 timer/番茄等测试线索），缺覆盖会触发修复；**业务预期仍以 Base README/docs 为准**，不会按 PR 描述改写预期。

内部输入：`preflight-only`（模板 prepare job 使用）、`preflight-repairs`（0–2，默认 2）。这些输入不需要消费者手动设置。

## 原仓库还没有 `.sandboxreview` 怎么办

当前 starter workflow 已带 **prepare job**（位于 review 之前），所以原仓库不需要事先手写 `.sandboxreview`：

1. 添加 workflow、设置 `project-id` 与 `DEEPSEEK_API_KEY`，推荐先 push 到 `main`（首次没有配置时不存在 Base 配置；PR 添加 workflow 的触发取决于默认分支已有工作流）。
2. prepare job 检查 **Base** 提交：
   - 已有完整 `.sandboxreview/project.json` 与 `suite`：**跳过生成**，review 按原配置运行（Attention-helper 当前就是该路径）；
   - 不存在配置（且不是下面的 Head 首次引入例外）：读取 Base 的 README 与其他文档（以及有限的源码摘录用于启动命令与 selector），调用 DeepSeek 生成 `project.json`、`tests/browser.json`、`GENERATED.md`，上传为 `sandboxreview-generated-config-<run_id>-<attempt>`；
   - 已有 `.sandboxreview` 但不完整：直接失败，**不会覆盖**已有内容。
   - 非 PR 的首次引入例外：Base 无配置、Head 添加了完整 `.sandboxreview` 时，prepare 跳过生成，review 沿用原有的 Head 配置 bootstrap；这样手工恢复/首次提交配置的 push 不会被 AI 生成覆盖。PR 事件始终不从 Head 取配置，仍按 Base 或 Base 文档生成。
3. review job 下载生成的配置并作为 `generated-config` 交给 Action；Base 已有配置时不下载，仍用 Base 配置。`.sandboxreview` 的必要性检查保留：最终必须有一份通过校验的 `project.json` 和固定 `suite`，生成结果也走同一校验。
4. 生成规则以 **Base 文档中的业务预期**为准；源码只用于启动、路由和 selector 线索。文档没有定义的行为要写入 `unknowns`，不得编造断言。需要账号的流程要在用例内生成合成账号并完成注册（每个 case 使用独立账号，不依赖预置用户）。
5. 生成配置是 **AI 候选，未经人工审核**，不写入 Git 仓库；它会随手写日志和 Artifact 保留。建议查看 `GENERATED.md` 与生成测试后，把认可的版本提交为 `.sandboxreview/`，后续运行便不再生成。
6. 如果 prepare 失败（缺文档、模型不可用、生成结果未通过结构/步骤校验），workflow 会失败，不会悄悄退回手写配置。可从 [sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo) 或 Attention-helper 的 `.sandboxreview` 复制后手动修正。

生成能力的边界：它要求仓库有可读的 README/文档；固定用例的 selector 和启动配置仍可能猜错；复杂认证、业务状态和外部服务通常需要人工补充。当前云端验证覆盖的是无账号 Node demo 与 Attention-helper 的“已有配置跳过生成”路径；账号自动注册规则写入生成提示词，但尚未在真实注册应用上完成云端端到端验证。

## 安全边界

- 只对同仓库、非草稿 PR 自动执行；fork PR 与草稿跳过。需要外部 PR 时，按 v2.1 计划的批准与环境机制另行接入。
- Base 已有 `.sandboxreview` 时，`project.json` 与 `tests/` 从 Base 读取，PR 对配置的修改不会在本轮生效。Base 没有配置时，生成 job 只读取 Base 的文档与源码，生成结果作为 Base 派生的候选配置使用；不会读取 PR 的 `.sandboxreview`。仅非 PR 的首次引入场景允许 review 使用 Head 刚提交的完整 `.sandboxreview`（用于恢复/初次提交配置的 bootstrap）。
- `DEEPSEEK_API_KEY` 只注入自动生成步骤和静态审查步骤的环境变量，不传给 OpenSandbox 容器、应用服务或安装步骤；示例 workflow 使用 repository secret 传递。
- `github-token` 只注入发布 commit comment、PR comment、commit status 的步骤；模板的 `review` job 需要 `contents: write`（commit comment）、`pull-requests: write` / `issues: write`（PR 评论）和 `statuses: write`（状态），`prepare` job 保持 `contents: read`。发布失败只产生 warning，不会掩盖验收结论。
- AI 生成的配置和测试未经人工审核，可能遗漏文档行为或使用脆弱 selector；保留生成日志、`GENERATED.md` 与 Artifact，必要时先人工审阅再提交为 `.sandboxreview`。
- Action 的依赖、引擎版本和镜像摘要应固定；运行时会在临时 GitHub 托管 runner 上启动 OpenSandbox，任务结束后停止 Server 容器。
- 启用 AI 后，选中的 diff、源码片段与摘要会发送给 DeepSeek；请按仓库的数据边界使用。

## 当前限制

- 没有独立 Check 发布、GitHub App、审批、`sandboxreview:skip` 或维护者命令；job 自身即检查，结果通过摘要、Artifacts、可选的 PR comment / commit comment / commit status 交付。PR comment 在 `pull_request` 事件下可用；`push` 只能使用 commit comment/status。
- 自动生成是候选配置：要求仓库有可读文档，依赖 DeepSeek；启动命令、selector 或业务预期可能猜错，仍需看生成报告并人工确认。账号自动注册规则已写入提示词，但尚未在真实注册应用上完成云端端到端验证。
- 生成预检的自动修复最多 2 轮，仍是启发式/模型推断：缺少依赖清单或数据库/环境说明时，日志里的 `setup-N: completed, exit 1` 可能无法靠修复解决，此时请手工补充 `.sandboxreview`；changed-flow 覆盖检查是基于文件名/关键词的启发式，不是语义证明。
- 视觉模型独立凭据（`VISION_API_KEY`）尚未暴露为 Action 输入；若配置需要浏览器 AI 探索，使用 `push` 模式的 DeepSeek 通道仍需后续验证。
- 当前是 v2.1 通用 Action 的最小落地；完整功能与验收项见 [v2.1 实施计划](plans/01-github-action-plan.md) 和 [联合验收清单](plans/02-implementation-and-acceptance.md)。

## 已验证

- **Attention-helper**：未配置密钥时 [run 51041314958](https://github.com/PlutoNebula/Attention-helper/actions/runs/51041314958) 在 12 秒内被 preflight 阻止，未启动沙箱/模型；配置 `DEEPSEEK_API_KEY` 后 [run 51042774503](https://github.com/PlutoNebula/Attention-helper/actions/runs/51042774503) 完成 DeepSeek 静态审查 + 双路动态验收（静态 `success`，动态 `passed`，5 用例 / 46 断言，2m27s，两个沙箱回收）。
- **`pull_request` 触发**：Attention-helper [PR #2](https://github.com/PlutoNebula/Attention-helper/pull/2) 刷新到两 job 模板后的 [run 51070193055](https://github.com/PlutoNebula/Attention-helper/actions/runs/51070193055) 通过，约 3m14s；prepare 发现 Base 已有配置（6s 跳过生成），该 PR 仅改文档，静态审查跳过，双路动态 5 用例 / 46 断言通过。
- **独立示例仓库 [sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo)**：只添加 `.sandboxreview/`、`.github/workflows/sandboxreview.yml` 与 `DEEPSEEK_API_KEY`，未修改 SandboxReview 代码。[首次 push](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51043571916) 完成 bootstrap 与双路动态；[真实 diff](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51044049369) 完成静态审查（`success`，无覆盖缺口）+ 双路动态（1 用例 / 3 断言通过）。
- **无 `.sandboxreview` 自动生成**：独立仓库 [sandboxreview-autogen-demo](https://github.com/PlutoNebula/sandboxreview-autogen-demo) 未提交 `.sandboxreview`；[run 51072376057](https://github.com/PlutoNebula/sandboxreview-autogen-demo/actions/runs/51072376057) 的 prepare job 读取 Base 的 `README.md`，9 秒生成配置并上传 `sandboxreview-generated-config-...`；review job 使用生成配置完成静态 `success` + 双路动态 `passed`（2 用例 / 4 断言），两个沙箱回收，生成配置另存 Artifact。
- **已有配置不覆盖**：Attention-helper 的 [run 51072365131](https://github.com/PlutoNebula/Attention-helper/actions/runs/51072365131) 中，prepare job 输出 `already has .sandboxreview/project.json; auto-generation skipped.`，review 静态 `success`、动态 `passed`（约 3m10s）。
- **首次引入/恢复 `.sandboxreview` 的 Head bootstrap**：Attention-helper 恢复配置的 [run 51105093504](https://github.com/PlutoNebula/Attention-helper/actions/runs/51105093504) 中，Base `24a6a62` 无配置、Head `4b72507` 添加完整配置；prepare 输出 `Using the Head config bootstrap (no generation).`，review 使用 Head 配置（不改写仓库）并完成静态 `success` + 双路动态 `passed`。这修复了“push 恢复配置时被 AI 生成覆盖/阻断”的问题。
- **功能错误 PR 自动检出与修复复验**：Attention-helper [PR #5](https://github.com/PlutoNebula/Attention-helper/pull/5) 的 [run 51106179015](https://github.com/PlutoNebula/Attention-helper/actions/runs/51106179015) 中，prepare 跳过生成、review 静态 `success` + 动态 `failed`；`timer_reset` 检出 Base `25:00` → Head `24:58`，并发布 [commit comment](https://github.com/PlutoNebula/Attention-helper/commit/4b0740a26416f4e3dac123ac2d28a0931a754832#commitcomment-216612970)。随后按 TC-014 将 `stop()` 改为 `reset()` 的修复提交 `ccec810` 通过 [run 51108372779](https://github.com/PlutoNebula/Attention-helper/actions/runs/51108372779)：静态 `success`、双路动态 `passed`，两个 check 均通过（仅有 `unverified_findings` 的 warn）。
- **Commit status + 详情链接**：Attention-helper main 的 [run 51109841125](https://github.com/PlutoNebula/Attention-helper/actions/runs/51109841125) 在 `20eb0ce` 发布 `success` status（context `sandboxreview/attention-helper`，description `SandboxReview passed: 5 cases, 46 assertions`，目标为 run 链接）；失败复验 [run 51110784482](https://github.com/PlutoNebula/Attention-helper/actions/runs/51110784482) 在 `4b0740a` 发布 `failure` status（description `SandboxReview failed: regression timer_flow/timer_reset`），`target_url` 直链到详细 commit comment。commit status 的 `description` 用短摘要，详细错误仍在 commit comment/Artifacts 中。
- **生成预检（成功与失败路径）**：已有 `.sandboxreview` 的 Attention-helper main 在部署新模板后 [run 51125710940](https://github.com/PlutoNebula/Attention-helper/actions/runs/51125710940) 通过（prepare 8s，preflight 不触发）。无配置的 `workflow_dispatch`（base=head=`edc1dd5`，[run 51125760394](https://github.com/PlutoNebula/Attention-helper/actions/runs/51125760394)）中，prepare 生成后在沙箱按 Base=Head 预检：后端 `ready-backend: completed, exit 1`；随后自动修复 2 轮仍无法补齐后端依赖/数据库 setup，prepare job 以 `generated config failed Base=Head preflight after repairs` 失败，review 未运行（0s），没有产生 `required_gap` 验收报告。该结果说明预检拦截/修复链路生效，同时暴露 Attention-helper 这类缺依赖清单应用仍需补 `.sandboxreview` 或进一步增强环境推断。
- **PR 评论区报告**：Attention-helper 的两个测试 PR 在 `pr-comment: always` 下分别发布报告评论：[PR #4 失败报告](https://github.com/PlutoNebula/Attention-helper/pull/4#issuecomment-7981060913)（[run 51257835345](https://github.com/PlutoNebula/Attention-helper/actions/runs/51257835345)，含 `timer_reset` 断言与 Artifacts 链接）与 [PR #5 通过报告](https://github.com/PlutoNebula/Attention-helper/pull/5#issuecomment-7981044964)（[run 51257851055](https://github.com/PlutoNebula/Attention-helper/actions/runs/51257851055)，5 用例 / 46 断言）；commit status 的详情链接已优先指向对应的 PR 评论。
- **文档读取与合成账号生成（本地）**：对原始 Attention-helper `395280f` 树（无 `.sandboxreview`）运行生成器，读入 README 与 9 个中文 docs，产出 4 个候选用例（`register` / `login` / `statistics` / `tasks`），每例包含独立合成账号与注册步骤；`GENERATED.md` 明确列出 MySQL 与依赖清单未知项。该候选配置未做云端端到端运行（其 MySQL/宿主依赖超出本轮自动生成验证），仅证明文档读取、业务断言与账号注册提示规则生效。
- **Commit comment 失败详情与更新**：Attention-helper [run 51095894740](https://github.com/PlutoNebula/Attention-helper/actions/runs/51095894740) 在功能错误提交 `a891a79` 上发布[失败评论](https://github.com/PlutoNebula/Attention-helper/commit/a891a7998fdbfcebafa49f26dde0cd5a95e8d24d#commitcomment-216605682)，包含 `timer_reset` 的 Base `25:00` / Head `24:59`、预期值和错误摘录。自动生成失败的 [run 51094996822](https://github.com/PlutoNebula/Attention-helper/actions/runs/51094996822) 在 `24a6a62` 的评论还会列出 `StageError: ready-backend: completed, exit 1` 等环境错误；随后 [run 51096701586](https://github.com/PlutoNebula/Attention-helper/actions/runs/51096701586) 通过时原地把该失败评论更新为通过状态，没有重复创建评论。
- 本轮还修复了 Linux Node 22 runner 上 Vue 组件解析器读取 stdin 的 `EAGAIN` 问题（改用 `/dev/stdin`）；修复前 Attention-helper 的 18 个 Vue 文件全部 `component_helper_failed`，修复后无覆盖缺口。
- Attention-helper 的重部署与验收逐条步骤、失败处理和回滚见 [重部署运行手册](runbooks/attention-helper-redeploy.md)。

## 与 Attention-helper、示例仓库的关系

[Attention-helper](https://github.com/PlutoNebula/Attention-helper) 是本 Action 的首个消费者；[sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo) 是提交了 `.sandboxreview` 的最小示例；[sandboxreview-autogen-demo](https://github.com/PlutoNebula/sandboxreview-autogen-demo) 故意不提交 `.sandboxreview`，用于验证 prepare job 的 AI 自动生成路径。三者都使用两 job 模板：prepare → review。试点记录见 [Attention-helper 试点报告](pilots/attention-helper/README.md)。
