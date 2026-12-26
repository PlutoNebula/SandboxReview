# SandboxReview

**从 Git Diff 追踪受影响的代码，在两个独立的 OpenSandbox 中验证 Web 行为，逐条指出新增回归和已有问题。**

给定 Base / Head 两个 Git 提交，SandboxReview 会先做增量静态审查，再分别在隔离沙箱中启动两个版本，执行同一套固定用例（或在本地由 AI 规划并逐帧核验的浏览器用例），逐条对齐断言、计算合并门禁，最后生成可离线回放的证据报告。它既能在本地 CLI / FastAPI / Agent 中运行，也提供可直接接入其他仓库的 GitHub Action。

[快速开始](#快速开始) · [GitHub Action](#github-action) · [核心能力](#核心能力) · [工作原理](#工作原理) · [报告与门禁](#报告与门禁) · [仓库导览](#仓库导览) · [文档导航](#文档导航) · [已验证与当前边界](#已验证与当前边界)

<p align="center">
  <img src="docs/pilots/attention-helper/images/stop-regression-replay.png" alt="Attention-helper 双版本验收回放：停止计时器回归" width="820">
</p>

<p align="center"><sub>离线回放示例：Attention-helper 的停止计时器回归，Base 25:00 → Head 24:58。</sub></p>

## 为什么需要 SandboxReview

Web 回归经常藏在“两个版本都失败”的结果里。只看单个版本、截图或 AI 总结，很难判断这一次提交是否让行为变差。

假设订单应付 ¥90。两版的结算用例都失败了，但逐条对比断言后，可以看到新版多了一个问题：

| 断言 | Base | Head | 默认判定 |
| --- | ---: | ---: | --- |
| 页面显示金额 | ¥95 | ¥95 | 历史错误，警告 |
| 接口返回金额 | ¥90 | ¥100 | 新增回归，阻断 |

平台保留两条结果并标出发生变化的断言。**新增回归优先阻断；已有失败、缺少证据或静态意见另算。** 即使部分静态审查超时，动态回归仍可独立成立。

## 核心能力

| 能力 | 说明 |
| --- | --- |
| **双版本行为验收** | Base、Head 各启动一个独立 OpenSandbox，运行同一套固定用例；逐断言对齐，不因“两个环境都失败”而漏掉回归。 |
| **增量静态审查** | 保留被删除的旧代码证据，按 Diff 构建引用与调用关系，检查变更、直接依赖及受影响的调用方。支持 Python、JavaScript、TypeScript、JSX、TSX，以及安装组件解析器后的 Vue、Svelte。 |
| **固定用例与 AI 视觉验收** | 固定用例通过 `compare` / `push-check` 稳定复现，不调用模型也可以运行；本地 `check` / `app-check` / `full-check` 可按文档和 `required_goals` / `read_pages` 由 AI 逐帧操作并核验截图、DOM、请求和结果。 |
| **证据驱动的门禁** | 程序校验断言和证据；AI 意见只作为待核实项，不覆盖硬性断言。门禁输出 `allow` / `warn` / `block`、退出码和逐项原因。 |
| **可回放报告** | 双版本报告按尝试归档 JSON、Markdown 和两侧证据。HTML 回放可逐步查看截图和断言，静态结果与失败 Trace 按实际执行情况提供。 |
| **GitHub Action** | 其他仓库只需 starter workflow + `DEEPSEEK_API_KEY`：优先使用 Base 的 `.sandboxreview`；缺失时根据 Base 文档自动生成配置和固定用例，先用两份 Base 校验可执行性，再运行 Base 与 Head。 |
| **PR 协作与通知** | Action 可把报告发到 PR 评论区、把失败详情发到 commit comment，并发布 `sandboxreview/<project-id>` commit status；重跑会更新同一条报告评论。 |
| **本地 API 与 GitHub 集成** | FastAPI + SQLite 本地任务队列；Push / PR Webhook 自动入队；配置 GitHub App 后可把结果写回对应 Head 的 Check。 |

> 快速判断用哪条入口：只看源码 → `scan` / `check --mode static`；两个提交跑固定套件 → `compare`；增量静态 + 双版本验收 → `push-check`；其他仓库的 PR 门禁 → GitHub Action。

## 快速开始

### 环境

- Git、Python 3.10+、[uv](https://docs.astral.sh/uv/getting-started/installation/)
- 浏览器验收：Docker 与 OpenSandbox Server（默认 `localhost:8080`），以及项目 `project.json` 指定的镜像
- AI 审查：`DEEPSEEK_API_KEY`，或 `uv run --locked file_agent.py set-deepseek-key`
- Vue / Svelte 静态分析：Node.js + [组件解析器安装](docs/regression-gate.md#本地依赖和缓存)
- 可选视觉服务：`VISION_API_URL`、`VISION_MODEL`、`VISION_API_KEY`

### 1. 安装并预览静态审查范围

以下预览不需要 Docker 或模型密钥：

```powershell
git clone https://github.com/PlutoNebula/SandboxReview.git
Set-Location SandboxReview
uv sync --locked
uv run --locked file_agent.py check agent_platform/static --mode static --preview
```

终端会打印分组与 JSON 路径；打开 `reports/static/` 下的预览文件查看入选文件和排除原因。

### 2. 接入一个 Web 项目

在本地工作区放置项目仓库与配置（`projects/portal/` 仅为示例）：

```text
projects/portal/
  project.json          # 镜像、依赖安装、服务、就绪 URL、suite 等
  repository/           # 被测 Git 仓库
  tests/browser.json    # 固定用例（声明 suite 时）
```

- `project.json` 字段、服务启动方式、固定用例步骤、`required_goals` / 视觉模型配置见 [项目接入](docs/projects.md)。
- `projects/` 位于 `.gitignore`，项目配置和用例在本机维护，不随 SandboxReview 仓库提交。
- 没有固定用例时，可使用 AI 视觉验收；需要稳定、可复现的门禁时，建议声明 `suite` 并提交固定用例。

### 3. 运行双版本验收

先把 OpenSandbox Server 连好（见 [operations](docs/operations.md#连接-opensandbox)），再比较两个完整提交：

```powershell
$base = git -C projects/portal/repository rev-parse "HEAD~1"
$head = git -C projects/portal/repository rev-parse HEAD

# 固定套件，不调用模型
uv run --locked compare_projects.py compare portal $base $head --no-ai

# 增量静态审查 + 双版本验收；可追加 AI 必测目标
uv run --locked compare_projects.py push-check portal $base $head --preview
uv run --locked compare_projects.py push-check portal $base $head --goal "title=核对首页标题与项目说明一致"
```

其他常用入口：

```powershell
# 单版本：先静态审查，再由 AI 操作浏览器
uv run --locked file_agent.py check portal --mode combined

# 只看工作树 vs HEAD 的补丁
uv run --locked file_agent.py scan projects/portal/repository --diff changes.diff --preview
```

> AI 开启后，选中的源码、页面截图和输入内容可能发送给模型服务。请只使用合成数据，不要在测试中使用真实账号、生产数据或生产凭据。

### 4. 查看报告

本地报告在 `reports/<项目ID>/<运行ID>/<尝试编号>/`：

| 文件 | 用途 |
| --- | --- |
| `review.html` | 并排回放两侧截图、操作、断言和证据 |
| `summary.md` | 人类可读结论、门禁原因、断言摘要 |
| `report.json` | 完整结构化结果、`gate.reasons`、`coverage`、`results` |
| `static.json` | 增量静态审查：Diff、调用路径、意见与引用核验、覆盖缺口 |
| `base/evidence.json`、`head/evidence.json` | 两侧执行过程、哈希、日志和附件索引 |
| `base/artifacts/`、`head/artifacts/` | 截图、浏览器记录、失败 Trace |

本地联合审查的 `combined.md` 分别展示程序判定、AI 概述和补验建议。API 任务生成回放后，`artifacts.replay` 会提供下载地址 `GET /api/v2/tasks/{id}/reports/replay`。

启动本地 API 查看对照页

```powershell
uv run --locked api_server.py
# http://127.0.0.1:8000/regressions · http://127.0.0.1:8000/docs
```

更多服务、队列和接口说明见 [operations](docs/operations.md)。

## GitHub Action

根目录的 [`action.yml`](action.yml) 是 composite Action；[starter workflow](templates/github-action/sandboxreview.yml) 提供 `prepare → review` 两个 job，可直接复制到其他仓库。

SandboxReview 自身也使用同一模板自检：[`.github/workflows/sandboxreview.yml`](.github/workflows/sandboxreview.yml) 调用本 Action，[`.sandboxreview/`](.sandboxreview/README.md) 配置本地 `api_server.py` 的健康接口与 `/regressions` 页面固定用例。

### 接入步骤

1. 复制 [starter workflow](templates/github-action/sandboxreview.yml) 到目标仓库的 `.github/workflows/sandboxreview.yml`，将三处 `project-id: my-app` 改为项目 ID。升级时，配置生成、预检和正式审查三处 Action 引用应固定到同一个完整提交 SHA。
2. 在 **Settings → Secrets and variables → Actions** 新建 `DEEPSEEK_API_KEY`；或执行：

   ```powershell
   gh secret set DEEPSEEK_API_KEY --repo owner/repo
   ```

3. 提交 workflow，触发 `push`、非草稿同仓 PR 或手动 `workflow_dispatch`。手动比较时建议填写两个不同的完整 SHA。只填 Head 时，Base 取启动工作流所选分支或标签指向的提交。
4. 查看结果：PR 评论区、Artifacts、commit comment / commit status，以及 Actions 运行摘要。

模板默认：

- `review-mode: push`：DeepSeek 静态审查 + Base/Head 固定套件动态验收；Base 已有 `.sandboxreview` 时，`fixed` 模式只跑固定套件，不需要模型密钥
- `pr-comment: always`：把报告发到 PR 评论区
- `commit-comment: failure`：失败时把详细说明发到 Head commit
- `commit-status: always`：发布 `sandboxreview/<project-id>` commit status，详情链接优先指向 PR 评论

### 配置从哪来

| Base 提交的情况 | prepare 的行为 |
| --- | --- |
| 已有完整 `.sandboxreview/project.json` + `suite` | 校验后跳过生成；review 用 Base 配置。**不会覆盖已有配置**；不完整则直接失败。 |
| 没有配置 | 读取 Base 的 README/docs 与少量源码摘录，由 DeepSeek 生成候选 `project.json`、`tests/browser.json` 和 `GENERATED.md`；先在两个独立沙箱执行相同 Base，最多修复两轮。预检保留原断言，正式比较才运行 Head。 |
| 非 PR 的首次引入 / 恢复配置 | Base 无配置、Head 添加完整 `.sandboxreview` 时，跳过生成，沿用 review 的 Head 配置 bootstrap。PR 始终不从 Head 取配置。 |

生成配置是 **AI 候选，未经人工审核**，默认不写入仓库，随 Artifact 保留；建议查看 `GENERATED.md` 后把认可的版本提交为 `.sandboxreview/`，后续就使用固定受信配置。

没有 `.sandboxreview` 时，生成与预检都需要 `DEEPSEEK_API_KEY`，即使 `review-mode: fixed` 也一样。

预检最多尝试两轮修复，允许调整安装、启动、定位和等待方式，保留原始输入和预期。若两份 Base 稳定复现同一历史错误，仍会进入正式比较。若无法完成校验，prepare 会报 `generated config failed Base preflight`，并在运行摘要给出原因和建议。此时不会进入 review。

- 详细输入、权限、发布行为、`GENERATED.md`、安全边界与已验证记录：[docs/github-action.md](docs/github-action.md)
- Action 的固定套件配置与本地项目相同；区别是配置放在消费者仓库的 `.sandboxreview/`，`repository` 由 Action 自动改写。

### Action 产物与通知

- 默认上传 `sandboxreview-<run_id>-<run_attempt>`，包含回放、摘要、JSON 与两侧证据。设置 `upload-reports: 'false'` 可跳过报告附件，保留运行摘要和门禁状态。
- 生成配置 Artifact：`sandboxreview-generated-config-<run_id>-<run_attempt>`（`project.json`、`tests/browser.json`、`GENERATED.md`）
- PR 评论：模板默认 `always`；同一 Head 重跑更新原评论，切换 Head 后清理旧的机器人摘要，过期运行不能覆盖新结果
- commit comment：失败时发布；同一提交重跑会更新原评论。正式审查取消、报告缺失或提交不匹配时，发布步骤若能执行，会标为未完成
- commit status：context 为 `sandboxreview/<project-id>`；失败时链接详情，成功时链接 run 或 PR 评论
- 只读 fork PR 与草稿跳过；发布失败只产生 warning，不改变验收结论

## 工作原理

```mermaid
flowchart TD
    A["Base / Head 两个 Git 提交"] --> B["增量静态审查<br/>Diff · 影响追踪 · 引用核验"]
    A --> C["读取固定 suite<br/>或由 AI 规划视觉用例"]
    B --> D["Base 沙箱 → Head 沙箱<br/>Setup · Services · Playwright"]
    C --> D
    D --> E["逐用例、逐断言对齐<br/>预期 · 实际值 · 证据"]
    B --> F["合并门禁<br/>回归 / 历史失败 / 覆盖缺口"]
    E --> F
    F --> G["报告与回放<br/>review.html · JSON · PR/commit · Artifacts"]
```

- **固定用例**按 ID 对齐两侧断言。接口断言只采信当前操作后发起的请求，同一响应的多个字段一起核对。点击后没有发出目标请求时，旧响应即使延迟到达也不能证明成功。
- **AI 视觉验收（本地）**结合项目说明、静态发现、截图、DOM 和接口响应规划操作。纠偏后保留旧截图供回放，改用新截图复验。若步数耗尽、来不及复验，该项标记为未完成。
- **静态审查与动态验收互相独立**：静态意见需通过引用核验，候选被拒会形成覆盖缺口；动态回归由断言与证据直接成立，不被静态超时掩盖。
- **GitHub 事件**中，Push 比较 `before` 与 `after`，PR 比较 Base 与 Head。Action 模板默认对两类事件运行 `push-check`，本地 Webhook 的 PR 入口运行 `compare`。详见[工作流](docs/workflow.md)。

## 报告与门禁

| 默认判定 | CLI 退出码 | GitHub App Check | Action 提交状态 |
| --- | :---: | --- | --- |
| 全部通过或原有失败已恢复 | `0` | `success` | `success` |
| 仅有未恶化的历史错误、选测缺口或待核实意见 | `0` | `neutral` | `success`，附警告 |
| 新增回归或原有失败的业务结果发生变化 | `1` | `failure` | `failure` |
| 仅因必测缺失、输入不可比或必要证据不足而阻断 | `2` | `failure` | `failure` |

Action 发布前会核对实际提交、执行结果与报告门禁。正式审查中断、报告缺失或提交不匹配时，若发布步骤仍可执行，提交状态为 `error`。

- `gate.reasons` 记录每个阻断/警告原因；`coverage` 区分必测与选测缺口；`report.json` 同时保留用例计数和断言计数。
- 退出码 `0` 可能带警告；请结合 `gate.reasons`、`coverage` 和 `assertion_counts` 阅读，不要只看绿色。
- HTTP 错误页仍会尝试保存截图。若同一请求仅在 Base 出错、Head 必测断言通过且无其他阻断，可给出 `baseline_http_gap` 警告；缺失的业务对照仍标为 `inconclusive`。
- 静态审查的完整字段与局限见 [regression-gate](docs/regression-gate.md)；门禁策略、双版本证据和 GitHub Check 说明见 [git](docs/git.md)。

## 仓库导览

| 位置 | 职责 |
| --- | --- |
| [`compare_projects.py`](compare_projects.py)、[`file_agent.py`](file_agent.py)、[`api_server.py`](api_server.py) | 双版本 / Agent / FastAPI 入口 |
| [`action.yml`](action.yml)、[`actions/`](actions/)、[`templates/github-action/`](templates/github-action/) | 可复用 Action、配置生成与预检修复、报告发布（PR/commit/status）、starter workflow |
| [`.sandboxreview/`](.sandboxreview/README.md)、[`.github/workflows/sandboxreview.yml`](.github/workflows/sandboxreview.yml) | SandboxReview 自身的自检配置、固定用例与安装的 Action 工作流 |
| [`agent_platform/static/`](agent_platform/static/) | 文件分类、Diff、AST/Tree-sitter 关系分析、引用核验、增量审查 |
| [`agent_platform/sandbox/`](agent_platform/sandbox/)、[`execution/`](agent_platform/execution/)、[`dynamic/`](agent_platform/dynamic/) | OpenSandbox 生命周期、运行时、服务启动、Playwright 固定探针、AI 视觉执行 |
| [`agent_platform/reporting/`](agent_platform/reporting/) | 断言对齐、证据校验、门禁、Markdown/JSON、离线回放 HTML |
| [`agent_platform/workflows/`](agent_platform/workflows/)、[`regression/`](agent_platform/regression/) | 单版本、双版本、增量推送、联合验收与单文件回归 |
| [`agent_platform/api/`](agent_platform/api/)、[`interfaces/`](agent_platform/interfaces/)、[`persistence/`](agent_platform/persistence/)、[`integrations/`](agent_platform/integrations/) | FastAPI、SQLite 任务队列、归档版本、GitHub Webhook / App 集成 |
| [`docs/`](docs/) | 使用说明、流程、门禁、试点、运行手册与 v2.1 计划 |

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [项目接入](docs/projects.md) | `project.json`、固定用例步骤、AI 视觉配置、模型与安全提示 |
| [Git 增量审查与 GitHub](docs/git.md) | `push-check`、`--pr` 需求复核、本地 Diff、Webhook、GitHub App |
| [合并门禁](docs/regression-gate.md) | 判定规则、双版本证据、调用关系分析、本地依赖与缓存 |
| [本地服务与报告](docs/operations.md) | OpenSandbox、FastAPI、队列、v1 API、归档与复现 |
| [工作流](docs/workflow.md) | 9 页流程、模块职责、如何查找本次证据；[PDF](docs/workflow.pdf) |
| [GitHub Action](docs/github-action.md) | 输入、权限、自动生成/预检、PR/commit 发布、安全边界、已验证记录 |
| [Attention-helper 试点](docs/pilots/attention-helper/README.md) | 固定套件验收、停止计时器回归检出、暂停回归漏报与已知覆盖缺口 |
| [重部署手册](docs/runbooks/attention-helper-redeploy.md) | Attention-helper 的 Action 重部署、验收与回滚步骤 |
| [v2.1 实施计划](docs/plans/01-github-action-plan.md) · [联合验收清单](docs/plans/02-implementation-and-acceptance.md) | 通用 Action 与审查机器人的设计、拆解与验收范围；部分能力已落地，见“当前边界” |

## 已验证与当前边界

### 已验证

- **本地双版本固定套件**：Attention-helper 5 个用例、46 条断言。停止计时器回归被 `timer_reset` 检出（Base `25:00` → Head `24:58`）；暂停后继续倒计时的回归因缺少限时采样而**漏报**，已知缺口保留在 [试点记录](docs/pilots/attention-helper/README.md)。因此 `passed` 不能视为所有行为都已验证。
- **GitHub Action 的固定套件门禁**：在 Attention-helper 上，错误 PR #4 被 `timer_reset` 阻断，修复 PR #5 通过；PR 评论、commit comment、commit status 均正常工作（详见 [docs/github-action.md](docs/github-action.md#已验证)）。
- **配置自动生成与预检**　先用 Base 文档生成候选用例，只用 Base 校验运行环境和断言的可执行性。稳定复现的历史错误留给正式审查。预检无法完成时会给出失败原因。
- **Self-hosting**：本仓库的 [自检工作流](.github/workflows/sandboxreview.yml) 首次 [run 51288139148](https://github.com/PlutoNebula/SandboxReview/actions/runs/51288139148) 通过：首次提交配置使用 Head 配置 bootstrap；静态 `success`（3 条 `unverified_findings` warning），双版本动态 `passed`（2 用例 / 5 断言），commit status `sandboxreview/sandboxreview` 为 `success`。

### 当前边界

- **Action 当前以固定 `suite` 为核心验收**；`required_goals` / `read_pages` 驱动的 AI 浏览器自主探索属于本地 CLI/API 能力及后续 Action 演进，不在当前 Action 的验收结论内。
- **自动生成是候选配置**：需要可读的 README/docs 与 `DEEPSEEK_API_KEY`；生成器的环境推断、selector 和业务预期可能猜错；预检修复最多 2 轮，复杂依赖/数据库/外部服务仍可能失败。建议审阅后把配置提交为 `.sandboxreview/`，不要把它当人工审核过的契约。
- **未实现**：PR 审批/自动合并、`sandboxreview:skip`、维护者命令、独立 GitHub App 发布、自动修改仓库配置等。本地 API 支持 GitHub App 写 Check 与 Webhook；Action 自身只负责本次运行、报告与可选状态发布。完整设计与未完成项见 [v2.1 计划](docs/plans/01-github-action-plan.md)。
- **静态分析有边界**：动态拼接、运行时绑定、复杂类型推断、自定义路径映射可能漏掉引用；Vue/Svelte 需要组件解析器；缺失索引不会被当作“没有调用者”。
- **AI 与隐私**：启用模型后，选中的源码、截图、可见文本、部分请求和合成输入可能发送给模型服务；仅对识别到的敏感字段定向遮挡，不能保证识别全部内容。请只使用合成数据、测试账号和可丢弃环境。

---

[项目接入](docs/projects.md) · [Git 与 GitHub](docs/git.md) · [合并门禁](docs/regression-gate.md) · [服务与报告](docs/operations.md) · [GitHub Action](docs/github-action.md) · [完整工作流 PDF](docs/workflow.pdf)
