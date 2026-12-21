# SandboxReview

**从 Git Diff 找出受影响的调用方，再用两个独立的 OpenSandbox 验证用户能看到的变化。**

SandboxReview 是一个在本机运行的代码审查与 Web 回归测试工具。它按调用关系组织增量审查，用 Playwright 在 Base 和 Head 上执行固定用例与 AI 规划的浏览器操作。两类用例可以在一次推送检查中运行，共用一份必测清单。CLI、FastAPI、报告和 GitHub Check 使用同一份合并判定。

[快速开始](#快速开始) · [双版本验收](#双版本验收) · [PR 需求复核](#pr-需求复核) · [联合验收和只读导航](#联合验收和只读导航) · [实时页面取证](#实时页面取证) · [合并门禁](#合并门禁) · [工作流图](docs/workflow.md) · [GitHub 自动检查](docs/git.md) · [API 与报告](docs/operations.md)

## 一行删除会影响哪些页面

假设定价函数删掉了 `discount` 字段。结算服务和订单页面没有改动，但结算服务会把缺失的优惠当作零元。

1. **核对两个版本。** 从 Base 找回被删除的字段，记录两侧文件、行号、原文和所属函数。增量审查会校验 AI 引用的版本和代码位置。
2. **反查调用方。** 返回结构发生变化，索引从定价函数追到结算服务，再追到订单页面。普通修改默认追一层，高风险修改可追到第二层，受项目上限约束。
3. **用浏览器验证。** 同一条金额断言在 Base 显示 ¥90，在 Head 显示 ¥100。即使静态审查部分超时，门禁仍会阻断这条回归，并单独列出未完成的检查。

## 快速开始

需要 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 Python 3.10 或更高版本。示例使用 PowerShell，命令从仓库根目录运行。

~~~powershell
git clone https://github.com/PlutoNebula/SandboxReview.git
cd SandboxReview
uv sync --locked
uv run --locked file_agent.py check agent_platform/static --mode static --preview
~~~

这条命令预览 SandboxReview 自身的静态审查模块，只读取本地文件，无需 Docker、OpenSandbox 或模型密钥。终端会显示分组和 JSON 路径。打开 `reports/static/` 下的预览文件，可查看哪些文件会被审查、哪些被排除。

增量索引使用 Python AST 和 Tree-sitter 分析 Python、JavaScript、TypeScript、JSX 和 TSX。要同时分析 **Vue 和 Svelte 的脚本与模板**，请在运行 CLI 或 API 的主机上安装 Node.js，并在仓库根目录安装锁定的编译器依赖。

~~~powershell
npm ci --prefix agent_platform/static/impact/components --ignore-scripts --no-audit --no-fund
~~~

索引能从 `const cart = new Cart()` 追踪到 `cart.total()` 调用的实例方法。变量被重新赋值或存在同名绑定时，影响本次变更的歧义会记为 `ambiguous_instance`。Vue 模板支持 `<input>`、`<br>` 等 HTML 空元素和 `:class` 中的对象表达式。缺少解析器或遇到不支持的语法时，报告会列出覆盖缺口。

| 想做什么 | 需要 OpenSandbox | 需要模型 |
| --- | :---: | :---: |
| 预览文件和 Diff 引用分组 | 否 | 否 |
| AI 静态审查 | 否 | 是 |
| 固定用例双版本对比，带 `--no-ai` | 是 | 否 |
| AI 浏览器验收、联合审查、完整 Push 检查 | 是 | 是 |

## 双版本验收

先按[项目接入指南](docs/projects.md#接入自己的-web-项目)注册自己的 Web 项目，再[连接 OpenSandbox](docs/operations.md#连接-opensandbox)。下文用 `portal` 作为项目 ID，源码放在 `projects/portal/repository/`。项目配置、被测源码和用例均保存在本机。

从有至少两个提交的项目中选择最近一次改动，预览哪些文件会进入增量审查。

~~~powershell
$before = git -C projects/portal/repository rev-parse "HEAD^"
$after = git -C projects/portal/repository rev-parse HEAD
uv run --locked compare_projects.py push-check portal $before $after --preview
~~~

预览 JSON 中的 `files[].hunks` 保存增删原文，`diff.impact.callers` 给出调用路径，`diff.impact.stops` 解释追踪在哪里停止。只提供本地补丁时，旧版内容会标为未独立核验。

已配置固定用例时，可跳过模型，直接在独立沙箱中依次执行同一套用例。

~~~powershell
uv run --locked compare_projects.py compare portal $before $after --no-ai
~~~

配置好[模型与沙箱](docs/operations.md)后，去掉 `--preview` 即可执行完整的增量审查与双版本验收。

~~~powershell
uv run --locked compare_projects.py push-check portal $before $after
~~~

### PR 需求复核

审查 PR 时，可以把标题、正文和关联 Issue 与实际变更一起交给模型。先确保本地项目仓库已有两个提交，再按[上下文格式](docs/git.md#按-pr-需求复核)准备一份本地 JSON。下面的命令从同一份文件读取提交范围和需求。

~~~powershell
$context = "projects/portal/pr.json"
$pr = Get-Content -Raw -Encoding utf8 $context | ConvertFrom-Json
uv run --locked compare_projects.py push-check portal $pr.base_sha $pr.head_sha --pr-context $context
~~~

公开仓库也可将 `--pr-context $context` 换成 `--pr 42`，用实际 PR 编号在线读取资料。此时两个 SHA 必须分别匹配 GitHub 返回的 Base 和 Head。两个选项互斥。CLI 会核对仓库和提交，仅在本地生成报告，不向 PR 发布评论或 Check。

打开 `review.html` 的「增量静态审查」查看受影响的调用点和复核理由。`static.json` 保留全部原始意见，`reconciliation` 记录哪些变化符合需求、哪些行为保持原状、哪些仍待核实。自动归类需要可追溯的源码和双版本证据。高风险意见、安全类意见和证据不足的意见留给人工复核。已确认的动态回归仍会阻断合并。

### 联合验收和只读导航

例如，商品列表的下拉框只提供有效排序选项，而 PR 要求验证无效排序参数。可以让 AI 提出查询参数，由平台校验后访问对应页面，同时让视觉模型在浏览器中搜索商品并核对价格。

将以下字段合并到平台侧的 `projects/<id>/project.json`。示例假设已有本地固定套件 `tests/routes.json`。没有固定套件时可省略 `suite`。

~~~json
{
  "suite": "tests/routes.json",
  "required_goals": [
    {"id": "lookup", "goal": "搜索商品，确认返回的商品名称和价格"}
  ],
  "read_pages": [
    {"path": "/products/", "parameters": ["q", "order"], "selector": "h1", "contains": "商品"}
  ]
}
~~~

沿用上文的两个 SHA，也可以用 `--goal` 临时追加必测目标。该参数可重复传入，每个目标应使用独立 ID。

~~~powershell
uv run --locked compare_projects.py push-check portal $before $after --goal "retry=搜索不存在的商品，确认空结果后可以重新搜索"
~~~

| 配置 | `push-check` 的行为 |
| --- | --- |
| 只有 `suite` | 在两侧运行同一套固定用例 |
| `required_goals` 或 `--goal` | 将指定目标纳入 AI 视觉验收，同时保留已配置的固定用例。漏测或超出预算的必测项会形成覆盖缺口 |
| `read_pages` | 根据 PR 与代码差异提出只读导航，校验后与已有用例合并。报告的 `targets.visits` 记录提议及处理结果 |

只读导航仅允许访问与 `browser_url` 同源、已声明路径和查询字段的页面。此模式禁用页面脚本，拒绝重定向和写请求。请只声明确定无副作用、有服务端渲染标记的查询页面。需要运行 JavaScript 或提交表单的流程可由视觉用例完成。

在双版本 `review.html` 的「HTTP 响应与截图」中选择场景，可查看两侧请求、截图、断言和未执行原因。收到 HTTP 错误时，平台仍会尝试截图并记录响应。截图采集失败会单独记录。

### 实时页面取证

**提交表单。** 平台把提交动作和结果帧关联起来，核对主文档请求（`document`）、异步请求（`fetch`、`xhr`）及页面变化。连续提交时，核验器还可读取下一次编辑前的中间帧。例如先查到零条结果再重新搜索，报告可同时展示空结果提示和第二次查询的商品。HTTP 200 本身不能证明业务完成。

**输入即更新。** 对计算、转换和即时校验页面，视觉模型可将用例标记为 `live_update`。

1. 在当前用例中实际填入数据，读取截图、可见文字和只读控件的 `output`，核对独立结果区或校验提示。输入框回显本身不能证明功能通过。
2. 如果可见文字和只读结果都没有变化，等待 **2.5 秒**后再采集一次。期间不重复输入或提交，也不消耗额外的模型决策次数。
3. 在 `review.html` 中选择用例，逐帧查看首次观察与复查结果，或跳到两侧各自的最终断言。两侧的 `evidence.json` 保存控件读数、观察步骤和截图引用。

> [!IMPORTANT]
> 普通输入和只读结果会出现在回放以及发送给视觉模型的截图中。浏览器只对识别到的密码、验证码、密钥等敏感字段做定向遮挡，无法保证识别所有敏感信息。请仅使用合成数据。

### 如何核对审查结论

| 想确认什么 | 平台怎样核验 | 在哪里查看 |
| --- | --- | --- |
| AI 引用的是哪一版代码 | 每个引用编号绑定版本、文件、行号和原文。控制端检查引用是否来自本次展示的源码或差异。所有候选都被拒绝时，记录静态覆盖缺口 | `static.json` 的 `comments`、`warnings` 和 `diff.coverage_gaps` |
| 浏览器是否真正完成任务 | 视觉核验结合截图、DOM 和用例要求的接口或模型证据。读取隔离测试页时，还要把工具调用、读取证据、已交付回复和页面中的新结果对应起来 | 两侧的 `evidence.json` 和并排回放 `review.html` |
| 两侧的操作是否代表同一件事 | AI 一次接收双方的实际输入、预期、结果和最终截图。程序核对证据 ID 与单侧断言。缺少必要证据时保留缺口 | `report.json` 的 `results[].semantic` 与 `gate.reasons` |

例如，两次都查询同一订单，一次点击提交，另一次按回车，模型可以判定输入等价。如果查询的是不同订单，即使页面显示的金额相同，也不能据此确认通过。固定套件仍按用例和断言逐项比较。

## 合并门禁

程序按用例 ID 和断言 ID 对齐输入、预期与实际值。一个用例同时出现历史错误和新增回归时，两条结果都会保留。以下为默认策略。

| 观察结果 | 合并判定 | CLI 退出码 | GitHub Check |
| --- | --- | --- | --- |
| 全部通过或原有失败已恢复 | 允许 | `0` | `success` |
| 同一输入下，已确认的 Base 页面 HTTP 错误阻止后续页面断言，Head 全部必测通过且无其他阻断 | 警告 | `0` | `neutral` |
| 仅有未恶化的历史错误、选测缺口或待核实的 AI 意见 | 警告 | `0` | `neutral` |
| 同一断言从通过变为失败，或两侧均失败但业务实值变化 | 阻断 | `1` | `failure` |
| 仅因必测项未完成、输入不可比或必要证据不足而阻断 | 阻断 | `2` | `failure` |

**如何读懂基线警告。** 例如 Base 返回 500 并保存错误页截图，Head 返回 200 且页面断言通过。此时缺失的业务对照仍为 `inconclusive`，门禁用 `baseline_http_gap` 说明放行原因。超时、断连、缺少错误截图、输入不一致和 Head 漏测不适用这条例外。

新增回归始终优先阻断。可在 `projects/<项目ID>/project.json` 中分别调整必测缺口、历史失败和追踪上限。以下字段可合并到现有配置。

~~~json
{
  "gate": { "required_gap": "block", "existing_failure": "warn" },
  "impact": { "max_depth": 2, "max_callers": 80 }
}
~~~

`report.json` 中的 `execution_status` 记录执行是否完整，`gate` 保存判定、原因和生效策略。要让 GitHub 强制执行门禁，请将 `OpenSandbox Web Regression` 配置为目标分支的必需检查。详见[门禁规则和证据字段](docs/regression-gate.md)。

终端会打印 `report.json` 路径。同目录下的 `summary.md` 给出逐项比较，`base/artifacts/` 和 `head/artifacts/` 保存两侧的截图和已采集的 Playwright Trace。打开 `review.html` 可并排查看固定导航与视觉操作，点击截图放大，或跳到两侧各自的最终断言。两侧动作序号只用于浏览。

## 让 AI 检查一个项目

在交互终端保存 DeepSeek 密钥，或通过环境变量 `DEEPSEEK_API_KEY` 提供。联合审查先读取项目说明和本轮静态发现，再规划浏览器操作。用 `--goal` 指定必须验证的业务结果，可重复传入。

~~~powershell
uv run --locked file_agent.py set-deepseek-key
uv run --locked file_agent.py check portal --mode combined --headless --goal "home=确认首页标题与项目说明一致"
~~~

运行结束后，用浏览器打开 `reports/portal/<运行ID>/<尝试编号>/review.html`。左右方向键切换步骤，空格播放或暂停。`combined.md` 列出必测范围、失败和待补验项。模型摘要不可用时仍保留程序判定和原始证据。

> [!IMPORTANT]
> 启用模型会向配置的服务发送选中的源码、PR 与 Issue 内容、截图或文字证据，并可能产生费用。请使用可信的测试项目和合成数据。`--headless` 控制交互方式，`--no-summary-ai` 只关闭文字摘要。

## 从一次 Push 到一份报告

[在线阅读九张 Mermaid 流程图](docs/workflow.md) · [打开带书签和页内导航的 PDF](docs/workflow.pdf)

~~~mermaid
flowchart LR
    A["CLI / FastAPI / GitHub"] --> B["推送前后两个 SHA"]
    B --> C["增量审查"]
    C --> D["双版本证据与受影响的调用方"]
    B --> E["Base 与 Head 独立沙箱"]
    D -.->|规划必测目标与只读导航| E
    D --> F["统一门禁判定"]
    E --> G["按用例、输入和断言对照"]
    G --> F
    F --> H["CLI / API / 报告 / GitHub Check"]
~~~

- **静态范围**按修改行、依赖和反向调用关系分组。共享依赖的文件进入同一队列，独立队列可并发执行。
- **动态验收**依次启动 Base 和 Head 两个独立沙箱。仅运行固定用例时，静态审查和浏览器任务可以并发启动。联合验收先读取静态结果，每侧在同一沙箱中运行固定导航和视觉场景。两侧共用目标和断言，各自根据实时页面操作。
- **结果判定**时，固定用例逐断言比较，视觉用例由 AI 同时核对两侧输入、结果和截图。有需求资料时，平台还会用双版本证据复核静态意见。程序校验引用与证据，再按项目策略计算门禁。

使用 `push-check` 可在本地重放一段提交范围。启用 [GitHub Webhook](docs/git.md#通过-github-自动触发) 后，平台读取推送前后的 SHA，按投递 ID 去重。CLI 可以独立运行。需要排队、取消、重试和网页对照时，启动本地 FastAPI。

~~~powershell
uv run --locked api_server.py
~~~

打开 [双版本对照页](http://127.0.0.1:8000/regressions) 或 [API 文档](http://127.0.0.1:8000/docs)。任务由单进程消费，状态存入本地 SQLite。

## 源码与本地结果

| 位置 | 内容 |
| --- | --- |
| [`agent_platform/static/impact/`](agent_platform/static/impact/) | 多语言解析、符号索引、调用图与增量追踪 |
| [`agent_platform/reporting/`](agent_platform/reporting/) | 断言比较、门禁、Markdown 和 HTML 回放模板。原 Python 包 `agent_platform.reports` 已迁到这里 |
| `reports/<项目ID>/<运行ID>/<尝试编号>/` | 本地报告与证据。可从 `summary.md` 查看对照结果，从 `static.json` 复核增量审查。视觉双版本的 `review.html` 可离线并排回放两侧操作、截图和 AI 对实际输入与结果的联合判定 |
| `.sandboxreview/` | SQLite 符号缓存和摘要发布锁 |

报告的读取路径和 API 地址保持不变。测试文件、被测项目、运行结果和本地缓存均不随仓库发布。

## 使用指南

| 指南 | 主要内容 |
| --- | --- |
| [工作流分图](docs/workflow.md) · [PDF](docs/workflow.pdf) | 从任务分发到门禁与归档，每张图附对应源码模块 |
| [项目接入](docs/projects.md) | Python / Node.js 项目配置、固定用例、模型设置、浏览器核验 |
| [Git 与 GitHub](docs/git.md) | Diff 分组、双提交审查、PR 需求复核、分支过滤、Webhook 和 Checks |
| [合并门禁与调用链](docs/regression-gate.md) | 逐断言判定、追踪深度、组件解析器、索引缓存和覆盖缺口 |
| [运行与维护](docs/operations.md) | 服务连接、端口、任务 API、证据归档、摘要版本和代码目录 |
