# Attention-helper 试点测试

2026-12-22，以当前仓库的本地 CLI（`compare --no-ai`）在 [Attention-helper](https://github.com/PlutoNebula/Attention-helper) 上执行了一轮双版本固定用例验收。本文记录测试范围、结果、可复现材料和已知覆盖缺口。

本轮验证的是**当前已实现能力**，不是 [v2.1 实施计划](../../plans/01-github-action-plan.md)中的 GitHub Action、审批、评论/Check 机器人或新增的采样/账号能力；该计划尚未实现。本轮也没有调用模型，未覆盖 AI 静态审查、AI 视觉探索、MySQL、并发取消或 GitHub 回写。

> 后续更新（2026-12-22）：已在 Attention-helper 接入 GitHub Actions 固定套件试点，云端基线与受控回归验证通过，见文末[GitHub Actions 云端试点](#github-actions-云端试点2026-12-22)。

> 再后续（2026-12-22 晚）：已交付可复用的 composite Action、默认 AI 模式与首次密钥预检；默认执行 **DeepSeek 静态审查 + Base/Head 双路动态验收**，并在第二个仓库完成跨仓验证。最新状态见文末[可复用 Action 与默认 AI 模式](#可复用-action-与默认-ai-模式2026-12-22-晚)。

## 结论

- **基线通过**：5 个固定用例、46 条断言；两个独立沙箱均启动成功并销毁；门禁 `allow`、Check `success`、退出码 0。
- **检出停止计时器回归**：Head 删除 `pomodoro.stop()` 中的时长重置后，`timer_reset` 从 Base 的 `25:00` 变为 Head 的 `24:58`；门禁 `block`、`failure`、退出码 1。
- **漏报暂停倒计时回归**：Head 让暂停后仍继续递减（按钮仍正确切换为“开始”），固定套件仍以 46/46 通过。原因不是比较器，而是当前固定探针没有“暂停后在一段时间内重复采样”的动作，固定用例也没有该断言。**因此当前 `passed` 不能视为番茄钟行为已验证。**

该结果与 [v2.1 联合验收清单](../../plans/02-implementation-and-acceptance.md)中要求的限时采样、证据新鲜度和每用例独立账号缺口一致。

## 本次测试材料

- [project.json](project.json)：本轮运行的受信项目配置（镜像、安装、服务、端口、预算）。
- [tests/browser.json](tests/browser.json)：5 个固定用例，共 106 步。
- [patches/](patches)：两个可控回归的最小补丁，基于 Attention-helper `395280f`。
- [images/](images)：三个回放页截图；完整交互式 `review.html` 保存在本机 `reports/attention-helper/`，未随仓库提交。

用例覆盖：

| 用例 | 主要断言 |
| --- | --- |
| `login_flow` | 从注册页开始执行注册与登录；核对注册/登录接口返回、当前用户、受保护任务页与空任务列表 |
| `task_flow` | 新建任务返回标题和 `pending`；刷新后仍为待处理；点击完成后显示已完成；再次刷新仍为已完成 |
| `stats_empty` | 新账号进入统计页；`/api/statistics`、`/api/statistics/detailed` 与两处“已完成”卡片均为 0 |
| `stats_after` | 同一空账号完成任务后进入统计页；两个接口与两处卡片均从 0 变为 1 |
| `timer_flow` | 初始 25:00；开始后读到 24 分钟段；暂停后按钮变为“开始”；恢复后按钮变为“暂停”；停止后回到 25:00 |

## 运行结果

| 运行 | Base → Head | 结果 | 门禁 | 耗时 |
| --- | --- | --- | --- | --- |
| 基线（同一提交两端） | `395280f` → `395280f` | 5 用例 / 46 断言通过 | allow · success · exit 0 | 3m14s |
| 停止计时器不再重置 | `395280f` → `cd39fe5` | 45 通过 + 1 个 `regression_candidate` | block · failure · exit 1 | 3m25s |
| 暂停后仍继续倒计时 | `395280f` → `f335158` | 5 用例 / 46 断言通过（**漏报**） | allow · success · exit 0 | 3m16s |

### 基线

运行目录：`reports/attention-helper/793fa19445cb470f8aa8272b7ed47beb/1/`。

- `status=passed`；`assertion_counts={passed:46}`；`coverage.required=5`、`missing=[]`。
- 两个沙箱：`e2fe6ca9-ddc7-44ab-b047-76c2b66fda0f`、`6ee9952c-d653-4d6c-baf5-9e4fe3320466`，均 `sandbox_destroyed=true`。
- [回放页截图](images/baseline-replay.png)。回放可在本地 `review.html` 中离线浏览；页首在没有运行标签时显示 `/ undefined`（非阻断 UI 小问题）。

### 停止计时器回归

[stop-regression.patch](patches/stop-regression.patch) 删除 `frontend/src/store/pomodoro.js` 中 `stop()` 的 `this.remainingTime = ...`。它模拟“停止只改状态、不恢复时长”。

- 运行目录：`reports/attention-helper/4ca0ca6af04f4a79a30cb8f3455d43b3/1/`。
- 唯一失败断言：`timer_flow.timer_reset`；Base `25:00` → Head `24:58`。
- `gate.decision=block`、`conclusion=failure`、退出码 1；其他 45 条断言通过，`coverage.missing=[]`。
- 沙箱 `c6cf1d8d-e19c-4288-b42c-225a81cef604`、`df2c98a3-d619-4a56-a709-d2b152f9bd1e` 均已销毁。
- [回放页截图](images/stop-regression-replay.png)。

### 暂停后仍继续倒计时（漏报）

[pause-regression.patch](patches/pause-regression.patch) 同时：

1. 在 `frontend/src/components/PomodoroTimer.vue` 的 `pauseTimer` 中不再 `clearInterval`；
2. 在 `frontend/src/store/pomodoro.js` 的 `decreaseTime` 中移除 `status === 'running'` 检查。

这样按钮按正常逻辑从“暂停”切换为“开始”，但计时值继续下降。

- 运行目录：`reports/attention-helper/e734d75b8e464232a44677bdbe2a9dcb/1/`。
- 结果：5 用例 / 46 断言全部通过，`gate.decision=allow`、`conclusion=success`、退出码 0；沙箱 `20353943-fa5d-4fcf-9101-c98edce84274`、`29d466ce-c9d9-47be-8d4d-41628a81f59c` 均已销毁。
- 当前 `timer_flow` 只断言按钮文字与开始/停止时刻的文本；没有在暂停确认后等待并重复读取 `.timer-display .time`。当前 `browser_probe` 的 `text` 断言命中即返回，也缺少限时多点采样。
- 这正是需要优先补齐的能力：固定探针增加多点计时采样，固定用例断言“暂停确认后至少两秒保持”，并保存时间戳与原始读数。

## 其他观察

- **账号/数据隔离**：`stats_after` 依赖 `stats_empty` 先创建的同账号，复用同一侧数据库。当前探针没有账号准备/注入能力，只能这样运行；重跑前需使用全新数据库，否则注册冲突或统计出现重复任务。它不能替代每用例独立合成账号。
- **静态影响范围**：对两个回归执行 `push-check --preview`，都只选中了变更文件本身；停止回归的 `impact.callers` 为空，未扩展到调用 `pomodoroStore.stop()` 的 `PomodoroTimer.vue`。暂停回归识别了组件内 `@click="pauseTimer"` 的同文件事件绑定，但 `decreaseTime` 的跨文件调用方未扩展。Pinia store action 的静态调用连边值得单独复核。
- **运行环境**：沙箱实际为 Python 3.11.2、Node 18.20.4、Playwright 1.57.0、Chromium 143.0.7499.4；README 标称 Python 3.14，本次核心链路在 3.11.2 下跑通，但未覆盖全部页面与 MySQL。每侧安装约 pip 28 秒、`npm ci` 9 秒、固定套件约 46 秒。
- **清理**：三轮共 6 个沙箱均已销毁，控制端确认无残留沙箱容器。测试副本的 `main` 保持在未改动的 `395280f`，回归提交只存在于本地，未推送 Attention-helper。

## 复现

在 SandboxReview 根目录准备测试副本并复制配置：

```powershell
git clone https://github.com/PlutoNebula/Attention-helper.git projects/attention-helper/repository
git -C projects/attention-helper/repository checkout 395280f4fcf7ff0a000dade0d13901b9aa97f1a3
Copy-Item docs/pilots/attention-helper/project.json projects/attention-helper/project.json
Copy-Item docs/pilots/attention-helper/tests projects/attention-helper/tests -Recurse
```

基线：

```powershell
uv run --locked compare_projects.py compare attention-helper `
  395280f4fcf7ff0a000dade0d13901b9aa97f1a3 395280f4fcf7ff0a000dade0d13901b9aa97f1a3 --no-ai
```

复现可控回归时，在测试副本上应用补丁、提交为 Head，再用 `compare attention-helper <base> <head> --no-ai`：

```powershell
git -C projects/attention-helper/repository apply (Resolve-Path docs/pilots/attention-helper/patches/stop-regression.patch)
git -C projects/attention-helper/repository add frontend/src/store/pomodoro.js
git -C projects/attention-helper/repository commit -m "test: stop no longer restores pomodoro duration"
```

暂停回归使用 `patches/pause-regression.patch` 和相同流程。配置假定测试副本位于 `projects/attention-helper/repository`，且 `projects/attention-helper/tests/browser.json` 存在；项目配置、报告目录和工作区数据库都在 `.gitignore` 中，不应提交到 SandboxReview。

## GitHub Actions 云端试点（2026-12-22）

Attention-helper 已接入 GitHub Actions 固定套件试点，代码位于 Attention-helper `main` 的 `ba873bf`：工作流是 [.github/workflows/sandboxreview.yml](https://github.com/PlutoNebula/Attention-helper/blob/main/.github/workflows/sandboxreview.yml)，受测配置和用例在 [.sandboxreview/](https://github.com/PlutoNebula/Attention-helper/tree/main/.sandboxreview)。

- 在 `ubuntu-24.04` GitHub 托管运行器上启动 OpenSandbox Server 1.3.0，执行 `compare --no-ai`；Base 与 Head 各使用一个独立沙箱。固定用例与配置固定取自 Base 提交，Head 只作为被测应用。
- 非草稿、同仓库分支的 `pull_request` 自动触发，`push` 到 `main` 与 `workflow_dispatch` 也会触发；fork PR 和草稿跳过。配置了 job 超时、并发组、运行摘要和 14 天报告产物。
- 云端基线（`workflow_dispatch`，`978ed97` → `978ed97`）：**成功**，5 用例 / 46 断言，退出码 0，约 3m17s。[运行 51023932469](https://github.com/PlutoNebula/Attention-helper/actions/runs/51023932469)。
- 云端停止回归（Base `978ed97` → 临时提交 `3bebe2e`，分支已删除）：按预期**失败**，`timer_flow.timer_reset` 从 `25:00` 变为 `24:58`，门禁 `block`、退出码 1，其余 45 条断言通过；产物仍成功上传。[运行 51024954055](https://github.com/PlutoNebula/Attention-helper/actions/runs/51024954055)。
- 自动 `main` push 触发（`978ed97` → `ba873bf`）：**成功**，5 用例 / 46 断言，约 2m29s。[运行 51025952699](https://github.com/PlutoNebula/Attention-helper/actions/runs/51025952699)。
- 已实测的云端环境问题：浏览器镜像首次拉取超过 SDK 30 秒创建请求超时，随后在工作流中于 `compare` 前预拉取 `project.json.image` 与 `opensandbox/execd:release-1.3.0`，问题消除；Action 依赖与 SandboxReview 引擎均按完整 SHA 固定。

这是**固定套件试点的 GitHub Actions 工作流**，直接调用现有 SandboxReview CLI，不是 v2.1 设想的 `action.yml` 通用 Action，也没有 PR 评论、独立 Check/App 发布、审批、`sandboxreview:skip` 或 AI 探索。`pull_request` 触发已接线，但本轮通过 `workflow_dispatch` 与 `main` push 验证，未创建真实 PR。本地试点中“暂停后继续倒计时”的漏报仍是当前云端套件未覆盖的缺口。

## 可复用 Action 与默认 AI 模式（2026-12-22 晚）

上面记录的是第一轮固定套件试点；其后已落地可复用入口，供其他仓库只通过配置和 workflow 接入。

- **Action 入口**：SandboxReview 根目录的 [`action.yml`](../../../action.yml) 与 `actions/run/`（preflight、staging、summary）。使用说明见 [其他仓库使用 SandboxReview GitHub Action](../../github-action.md)，starter workflow 见 [templates/github-action/sandboxreview.yml](../../../templates/github-action/sandboxreview.yml)。
- **默认模式**：`review-mode: push` 执行 `push-check`：DeepSeek 静态审查 + Base/Head 固定双路动态验收。`review-mode: fixed` 只跑固定套件、无需密钥。当前 v0.1 要求配置里声明固定 `suite`。
- **首次密钥**：`review-mode: push` 在启动沙箱/模型之前检查 `DEEPSEEK_API_KEY`；缺失时立即失败，并在运行摘要与错误注释中给出 Settings 链接、`gh secret set` 命令和 `fixed` 无密钥选项。密钥仍通过 repository secret 传入；不使用不安全的 `workflow_dispatch` 输入。
- **受信配置与隔离**：Action 把 `.sandboxreview` 从 Base 提交解出，将仓库 checkout 复制到临时 `projects/<id>/repository`，改写 `repository` 指向该副本，再在临时 Ubuntu 运行器上启动 OpenSandbox。首次在 push/手动运行中新增配置而 Base 缺失时，仅非 PR 事件可临时使用 Head 配置 bootstrap。

### 云端验证

- **缺密钥预检**：Attention-helper run [51041314958](https://github.com/PlutoNebula/Attention-helper/actions/runs/51041314958) 在 12 秒内失败；未启动沙箱、未调用模型，并给出设置路径。配置 `DEEPSEEK_API_KEY` 后重跑。
- **静态 + 双路动态**：Attention-helper run [51042774503](https://github.com/PlutoNebula/Attention-helper/actions/runs/51042774503) 成功；静态 `success`、动态 `passed`、5 用例 / 46 断言、约 2m27s，两侧沙箱回收，Artifact 含 `review.html`、`static.json` 与证据。
- **跨仓 bootstrap**：新建独立仓库 [sandboxreview-demo](https://github.com/PlutoNebula/sandboxreview-demo)，只添加 `.sandboxreview/`、starter workflow 和 `DEEPSEEK_API_KEY`。[首次 push](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51043571916) 成功；Base=Head，无 diff 所以静态跳过，双路动态通过。
- **跨仓真实 diff**：同一 demo 的 [第二次 push](https://github.com/PlutoNebula/sandboxreview-demo/actions/runs/51044049369)（`c9e61af` → `3ca9cc4`）成功；静态 `success`、无覆盖缺口，双路动态通过（1 用例 / 3 断言），约 1m8s。
- **PR 触发**：[PR #2](https://github.com/PlutoNebula/Attention-helper/pull/2) 的 [run 51070193055](https://github.com/PlutoNebula/Attention-helper/actions/runs/51070193055) 通过（约 3m14s）；prepare 在 Base 已有配置时跳过生成，PR 仅改文档，静态审查跳过，双路动态 5 用例 / 46 断言通过。旧 PR #1 基于迁移前内联工作流，已关闭并由 #2 取代。
- **引擎修复**：GitHub runner 的 Node 22 Linux 上，Vue 组件解析器 `fs.readFileSync(0)` 触发 `EAGAIN`，导致 18 个 Vue 文件全部 `component_helper_failed`、静态阶段 `required_gap` 阻断；改用 `/dev/stdin` 后修复并验证。修复前的失败 run 为 [51041314958 attempt 2](https://github.com/PlutoNebula/Attention-helper/actions/runs/51041314958)，修复后为 [51042774503](https://github.com/PlutoNebula/Attention-helper/actions/runs/51042774503)。

当前仍未实现：PR 评论、独立 Check/App 发布、审批、`sandboxreview:skip`、维护者命令和 AI 浏览器自主探索。Attention-helper 的“暂停后继续倒计时”漏报仍在；本地基线/回归的原始证据与复现补丁保留在上文。

### 自动生成 `.sandboxreview`（prepare job）

在上述 Action 之上又增加了 prepare → review 两 job 模板：

- Base 已有 `.sandboxreview`（Attention-helper 当前情况）：prepare 校验配置并跳过生成；[run 51068519449](https://github.com/PlutoNebula/Attention-helper/actions/runs/51068519449) 中输出 `auto-generation skipped`，review 通过。
- Base 没有 `.sandboxreview`：prepare 读取 Base 的 README/文档，由 DeepSeek 生成 `project.json`、固定用例与 `GENERATED.md`，上传为 Artifact，review 通过 `generated-config` 使用它。独立 [sandboxreview-autogen-demo](https://github.com/PlutoNebula/sandboxreview-autogen-demo) 没有提交 `.sandboxreview`；[run 51069269204](https://github.com/PlutoNebula/sandboxreview-autogen-demo/actions/runs/51069269204) 的 prepare 9 秒生成配置，review 静态 `success` + 双路动态 `passed`（2 用例 / 4 断言）。
- 生成提示词以 Base 文档为业务预期来源，源码仅用于启动与 selector 线索；要求需要账号的流程在用例内生成合成账号并注册（尚未在真实注册应用上完成端到端云端验证）。生成配置未经人工审核、不写入仓库；是否采用需查看 `GENERATED.md` 与 Artifact。
