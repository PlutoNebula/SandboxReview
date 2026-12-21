# Git 增量审查与 GitHub 接入

[返回 SandboxReview](../README.md)

| 你手上的输入 | 选择 | 检查范围 |
| --- | --- | --- |
| 当前工作树和一个补丁 | `scan --diff` 或 `app-check --diff` | 变更文件、直接依赖及当前版本可核实的调用方，可追加当前版本的视觉验收 |
| 两个完整提交 SHA | `compare` | 两个独立环境执行同一套固定用例 |
| 一次推送的前后 SHA | `push-check` | Head 增量审查与双版本验收 |
| GitHub Push 或 PR 事件 | 签名 Webhook | 自动入队，按投递 ID 去重 |

## 推送前后的两个提交

一次推送按 `before` 和 `after` 两个完整 Git SHA 执行。静态审查读取两个提交和完整 Git Diff，将变更、直接依赖及可确认的调用方按关系分组。即使本地检出了其他提交或有未提交的修改，也不会把工作区改动混到结果中。不会执行 `git push`、切换分支或修改工作区文件。

1. 有固定 `suite` 的项目，增量静态审查与双版本浏览器检查并发启动。浏览器在两个独立的 OpenSandbox 中依次执行同一套固定用例，避免两侧抢占本机资源。
2. 没有固定 `suite` 时，先收集增量发现，再由视觉模型结合项目说明和页面制定一份共用计划。Head 沿用 Base 的用例和断言，按自己的页面重新决定操作。同一用例的实际填入值、操作、预期、最终观察与两张结果帧一起交给模型。业务输入不同才记为 `input_changed`。模型无法确认、计划不一致或缺失证据时记为 `inconclusive`。Base 无法启动时仍尝试检查 Head。
3. 可靠的前后比较要求两次执行的输入和断言一致。动态用例默认执行完整场景，不会因为某个文件未修改就省略相关业务。静态发现不直接判为回归。[合并门禁](regression-gate.md)单独记录缺口和失败，任何已确认的新增回归都优先阻断。

增量审查的行引用编号绑定版本、路径、行号与原文，控制端按当前分块和已展示的差异校验。查看 `static.json` 的 `warnings` 可以定位被拒意见的文件、分块和原因。候选全部被拒会记录 `all_citations_rejected` 覆盖缺口。通过引用核验仅表示原文可追溯，仍需复核缺陷是否成立。

视觉双版本完成后可离线打开同一尝试目录的 `review.html`。选择用例查看最终断言，点击播放可从第一步并排回看截图和操作。两侧动作序号没有业务等价含义。详细决策和模型请求记录在 `report.json` 的 `results[].semantic` 下。

按[项目接入指南](projects.md)注册项目后，在 SandboxReview 根目录比较最近两次提交。预览只读取本地文件，第二条 `push-check` 才会创建沙箱并调用模型。一次推送含多个提交时，请使用事件提供的 `before`、`after`。

~~~powershell
$before = git -C projects/portal/repository rev-parse "HEAD^"
$after = git -C projects/portal/repository rev-parse HEAD
uv run --locked compare_projects.py push-check portal $before $after --preview
uv run --locked compare_projects.py push-check portal $before $after
~~~

同样的检查也能从 Agent 入口发起。

~~~powershell
uv run --locked file_agent.py check portal --mode push --base-sha $before --head-sha $after
~~~

### 按 PR 需求复核

两种 CLI 都支持 `--pr <编号>` 或 `--pr-context <本地 JSON>`。前者访问公开的 GitHub API，
从项目的 `github_repository` 或 GitHub origin 获取仓库名，读取标题、正文以及最多 5 个由
`Fixes #...`、`Closes #...`、`Resolves #...` 关联的同仓库 Issue。手动提供的两个 SHA 必须与 PR 完全一致。
这两个选项只适用于 `push`，不发布 Check 或评论。显式使用 `--pr` 的预览也会读取 GitHub。

~~~powershell
uv run --locked compare_projects.py push-check portal $before $after --pr 42
uv run --locked file_agent.py check portal --mode push --base-sha $before --head-sha $after --pr-context projects/portal/pr.json
~~~

离线或遇到限流时可提供下列格式的本地文件。替换为实际仓库、完整提交 ID 和原始资料。
平台校验仓库和提交，文件中的文字由提供者负责核实。API 的 `push` 任务支持 `pr_number` 或直接传入
`pr_context` 对象。二者互斥。未提供 PR 时，可使用项目配置中的 `description` 作为参考。

~~~json
{
  "repository": "owner/portal",
  "number": 42,
  "base_sha": "<完整 Base SHA>",
  "head_sha": "<完整 Head SHA>",
  "title": "允许保存空备注",
  "body": "空备注不再阻止保存。Fixes #37",
  "issues": [{"number": 37, "title": "备注选填", "body": "未填写备注时应能提交表单。"}]
}
~~~

增量审查将需求作为不可信资料提供给静态队列、分块和视觉规划。两个版本执行后再向模型提交实际输入、
预期、观察结果和证据编号。按场景轮流取样，优先最终断言。查看 `static.json` 中的 `change_intent`、
`comments` 原始意见和 `reconciliation` 复核记录。只有匹配变更行、需求原文与恢复通过证据时才能归入
`intended`，归入 `unchanged` 则要求双版本已核验的相同源码行和同一条两侧通过的证据。
高危、安全类意见、证据不足或模型失败时保留待核实状态。复核不改变任何动态断言和回归阻断。

JavaScript、TypeScript 和组件脚本中的 `new` 实例按声明作用域解析构造函数和方法，
支持命名、默认、别名、命名空间及再导出。重赋值或同名绑定导致归属不确定时，不强行连边。
对影响本次变更的歧义，查看 `diff.coverage_gaps` 中的 `ambiguous_instance`。

默认自动生成差异。需要验证已有补丁时可加 `--diff changes.diff`，使用 `git -C projects/portal/repository diff --no-renames --no-ext-diff --no-textconv --unified=3 --output=../../../changes.diff $before $after --` 生成。补丁的文件和分块必须与 Git 计算出的范围一致，过期或缺失的分块会被拒绝。只有补丁、没有两份提交时，使用 `uv run --locked file_agent.py app-check portal --diff changes.diff --headless` 做当前版本的静态增量与浏览器验收。

`POST /api/v2/tasks` 支持请求 `{"mode":"push","project":"portal","base_sha":"<完整提交>","head_sha":"<完整提交>","preview":true}`。去掉 `preview` 即执行双路检查。Agent 工具 `push_check` 同样接收项目 ID 和两个完整 SHA。结果目录内的 `static.json` 保存改动行、引用位置、队列和排除原因，`report.json` 保存阶段状态、比较结论与证据，`summary.md` 为可读报告。`--no-summary-ai` 仅关闭摘要生成，静态审查和无固定套件的视觉探索仍会调用模型。

解析 Vue 与 Svelte 前，请先[安装宿主机组件解析器](regression-gate.md#本地依赖和缓存)。

## 使用本地 Diff

以下命令从[已注册的本地仓库](projects.md)读取最近一次提交的改动。请先确认工作树与待审提交一致。使用 Git 的 `--output` 可以避免终端重编码。

~~~powershell
git -C projects/portal/repository diff --no-color --output=../../../changes.diff HEAD~1 HEAD --
uv run --locked file_agent.py scan projects/portal/repository --diff changes.diff --preview
uv run --locked file_agent.py scan projects/portal/repository --diff changes.diff --concurrency 4
~~~

如果要审查本地所有已跟踪文件相对 HEAD 的改动，用 `git -C projects/portal/repository diff --no-color --output=../../../changes.diff HEAD`。未跟踪文件需要先包含在 diff 里。已有差异文件可以直接作为 `--diff` 或 `--diff-file` 的参数。差异文件路径相对于工作区，补丁中的源码路径相对于仓库根目录。只读取当前工作树，不应用补丁或切换版本。支持 UTF-8 和带 BOM 的 UTF-16，最大 16 MiB。

- 预览不调用模型。JSON 报告中的 `files[].changed_ranges` 为变更后实际新增或修改的行号区间，`hunks` 标记新旧分块。`diff.references` 记录来源文件、目标文件、符号及触发行号，`groups` 给出最终队列。
- 选择变更文件、变更行直接引用的本地依赖，以及索引可定位的受影响调用方。普通修改反查一层，高风险修改可继续反查第二层。选中的文件按完整源码分块，模型围绕变更和调用关系审查。若两个变更文件共享依赖或循环引用，就放在同一个队列。增量模式自动覆盖 `--batch` 和 `--batch-size`。
- 用 `--concurrency` 控制并行队列数。同队列共享审查计划，先逐个检查改动文件，再逐个检查引用文件，最后在组内去重。超过 32 个文件或联合规划失败时，在原队列内逐文件规划，保持分组和选取范围不变。
- Python 使用 AST 分析常见导入和别名。JS、TS、JSX、TSX 使用 Tree-sitter 识别符号和跨行调用。仅修改参数时，引用记录保留参数实际变更的行号，并将调用方与对应的本地依赖放入同一队列。分析不运行目标代码，也不进行完整的类型或作用域推断。
- JS、TS、Vue、Svelte 支持常见相对路径、`@/`、`~/`、具名导入和字面量 require/import。另支持部分 Java/Kotlin 显式导入以及变更行中的本地 include 和样式引用。动态拼接、运行时绑定、自定义路径映射或未支持的语法可能漏掉引用，可查看预览确认范围。
- 仍遵循扫描范围、忽略规则和 `--exclude`。双提交审查会保留已删除文件的 Base 证据，并单独记录重命名。只有本地补丁时，旧行来源会注明未经核实。二进制和仅权限变化不作为文本送审。补丁新版本行与源码不匹配时静态阶段报错。空 diff 不调用静态模型，也不会回退到全量扫描。

联合审查可用 `uv run --locked file_agent.py app-check portal --diff changes.diff`，也可使用 `full-check`。diff 只限制静态阶段，动态阶段仍以完整项目启动。省略 diff 参数保持原有全量模式。

FastAPI 的 `POST /api/v1/jobs` 支持给 `static_scan` 和 `full_check` 传入 `diff_file`。预览请求示例如下。

~~~json
{"operation":"static_scan","path":"projects/portal/repository","diff_file":"changes.diff","preview":true}
~~~

## 通过 GitHub 自动触发

在已注册项目的 `project.json` 顶层配置仓库映射。建议先只订阅一个测试分支。以下两项并入原配置。

~~~json
{
  "github_repository": "your-org/portal",
  "github_push_branches": ["main"]
}
~~~

- 启动 `uv run --locked api_server.py` 前设置 `GITHUB_WEBHOOK_SECRET`。在 GitHub 的 Webhook 中选 `application/json` 和推送事件，配置相同的 secret。通过受控 HTTPS 转发仅开放 `POST /api/v1/github/webhook`，本机服务仍监听 `127.0.0.1:8000`。本地 CLI 检查不需要公开地址。
- GitHub App 投递的事件包含安装 ID。按下节提供凭据后，缺失的提交按 SHA 拉取，结果关联到本次 Head 的 Check。普通仓库 Webhook 也支持签名入队，但两份提交必须已在本地仓库，且不自动回写 Check。
- 省略 `github_push_branches` 时处理映射仓库的所有普通分支，空数组关闭 Push，列表按分支名精确匹配。标签、建删分支、无变化及不匹配的仓库均忽略。强制推送仍比较事件中的两个 SHA，若旧提交已不可用则报告缺口。投递 ID 去重。PR 和 Push 是不同事件，同时订阅可能各触发一次检查。
- 请求验签成功且符合条件时返回任务 ID。打开 `/regressions/<任务ID>` 查看两侧对照，或访问 `/api/v2/tasks/<任务ID>/view` 下载报告。未手动配置 Webhook 时只执行本地显式提交的任务。

### GitHub App

- 在项目配置里声明 `github_repository`。GitHub App 订阅 Pull request 事件，授予 Contents 读取和 Checks 写入权限。将签名 Webhook 转发到 `/api/v1/github/webhook`。 [Webhook 验签](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries) · [Checks API](https://docs.github.com/en/rest/checks/runs)
- 在同一个本地 API 进程设置 `GITHUB_WEBHOOK_SECRET`、`GITHUB_APP_ID`、`GITHUB_APP_PRIVATE_KEY_FILE` 和可选的 `REGRESSION_PUBLIC_URL`。Webhook 按投递 ID 去重，本地队列使用该送达事件的安装身份和 Head SHA 发布独立 Check。晚结束的任务只更新自己的 Check ID。
- API 按本机服务使用。对外转发时只公开 Webhook 路径。如需在 Check 中提供报告链接，可单独通过认证代理发布报告页面。

Push 使用 `before` 和 `after`，PR 使用 `pull_request.base.sha` 与 `pull_request.head.sha`。PR 的 `opened`、`reopened`、`synchronize` 和 `ready_for_review` 事件会进入固定套件的 `compare` 工作流。可在 [Webhook 路由](../agent_platform/interfaces/acceptance_api.py) 查看分支过滤和事件处理，在 [GitHub 集成](../agent_platform/integrations/github.py) 查看 Check 的更新条件。
