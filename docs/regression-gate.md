# 从删除代码到合并判定

[返回首页](../README.md) · [接入项目](projects.md) · [Git 和 GitHub](git.md) · [任务与归档](operations.md)

## 项目设置

把以下字段合并到平台侧的 `projects/<id>/project.json`。省略字段即使用这里列出的默认值。被审项目的 PR 无法通过修改自身源码改变平台策略。

~~~json
{
  "gate": {
    "required_gap": "block",
    "existing_failure": "warn"
  },
  "impact": {
    "max_depth": 2,
    "max_callers": 80
  }
}
~~~

两项门禁规则分别接受 `block` 或 `warn`。深度上限为 1 至 8 的整数，调用点预算为 1 至 500 的整数。当前风险规则只请求一层或两层，因此把上限设成 3 不会主动扩大范围。错误配置会在启动检查前被拒绝。

## 如何解读结果

| 证据 | 默认门禁 | CLI | GitHub Check |
| --- | --- | --- | --- |
| 同一断言由通过变成失败，或两侧均失败但业务实值不同 | 阻断 | 1 | failure |
| 仅有必测项未完成、输入不可比或必要静态阶段没有完成 | 阻断 | 2 | failure |
| 历史失败未恶化 | 警告 | 0 | neutral |
| 仅选测项缺证据，或仅有待核实的 AI 意见 | 警告 | 0 | neutral |
| 证据齐全且没有上述问题 | 允许 | 0 | success |

业务阻断优先于缺口阻断。后续步骤报错时，已完成的断言仍单独对照。固定套件的每个场景均为必测，视觉模式复用同一份计划，并按核心场景和显式要求决定必测范围。固定套件判定稳定的旧失败时要求两版的输入、预期和带类型的实值一致。新采集的长值先生成完整值摘要，再缩短展示内容。旧证据只剩截断片段时需要补验。视觉模式保留原始输入指纹用于审计。同一计划下，模型一次核对双方的输入、实际结果、预期与截图，允许同义改写和不同的提交方式。最终证据 ID 须对应各自的核验步骤，模型不能覆盖缺失回执或失败的硬性断言。复核无效时保留缺口，避免用文本相等或哈希相等推断通过。

`report.json` 的 `execution_status` 描述执行事实，`gate` 保存决策、逐项原因、退出码和 Check 结论，`policy` 记录当次配置。任务的 `verdict` 和报告的 `status` 为兼容值。警告可能允许合并，此时可通过 `assertion_counts` 和 `coverage` 查看历史失败或缺失的证据。v1 回归接口和 v2 任务接口返回相同的门禁。通知重试使用 SQLite 中已保存的结果。

要让 GitHub 执行阻断，需在对应分支的保护规则中把 `OpenSandbox Web Regression` 设置为必需检查。参阅 [GitHub 受保护分支说明](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)。平台不会自动修改仓库规则。

## 双版本证据

`push-check` 使用本地两个完整提交。Git 按 `--no-renames` 导出可复核的补丁，并单独提取重命名映射。附带的补丁要和该提交范围一致。程序分别从 Base 和 Head 导出文件，核对旧行、新行及上下文，两个版本使用相同的过滤规则。仅有补丁的 `scan --diff` 会校验当前工作树并标记 `patch_unverified`，无法独立确认历史内容或完整的旧调用关系。

在静态报告 `static.json` 或预览 JSON 中查看以下字段。

| 字段 | 核对内容 |
| --- | --- |
| `files[].hunks[].lines[]` | 操作符、原文、两侧行号和可定位的所属符号。行号从 1 开始 |
| `files[].verified` 和 `diff.unverified_base` | 两侧核验状态和不能核验的旧路径 |
| `comments[]` | 每条增量意见的 `side`、`path`、行号、`evidence` 和 `verified`。版本、路径、行号或原文不符的引用会被拒绝 |
| `diff.impact.changes` | 原始符号、风险触发条件、请求和实际追踪上限 |
| `diff.impact.callers` | 变更点到调用方的路径、行号、类型、片段、实际层数及迁移状态 |
| `diff.impact.edges`、`clues` | 两侧关系和不确定线索。导入、转导出、组件标签、事件与函数调用分开记录 |
| `diff.impact.stops`、`excluded`、`diff.coverage_gaps` | 循环、预算、深度限制、被过滤目录和解析失败。缺失索引不能用来证明没有调用者 |

普通内部修改默认反查一层。函数签名、导出、返回结构变化、删除或重命名可请求第二层。只有已解析到具体目标的调用才会继续扩展。单纯导入不触发反向扩展，组件标签和事件绑定单独标记。动态加载、运行时注入、复杂类型推断、路径别名和跨工程依赖可能无法解析。解析器不会运行目标仓库的脚本或预处理器。

## 本地依赖和缓存

Python 使用标准库 AST。JS、TS、JSX、TSX 使用项目锁定的 Tree-sitter 依赖。分析 Vue 和 Svelte 时，在运行 CLI 或 API 的主机安装 Node.js 后执行以下命令。验证环境为 Node.js 24。

~~~powershell
uv sync --locked
npm ci --prefix agent_platform/static/impact/components --ignore-scripts --no-audit --no-fund
~~~

组件解析调用 Vue 官方编译器和 Svelte 编译器，处理脚本、模板表达式与模板局部变量。辅助进程超时、依赖缺失或语法不支持时，受影响的文件会留下缺口，其他语言继续分析。预览不请求模型。

工作区的 `.sandboxreview/symbols.sqlite3` 按内容、语言及解析器版本缓存结果，分别记录仓库、提交和文件路径。未修改文件复用语法记录，关系根据当次文件树重新绑定。缓存不参与 Git 提交。停掉使用工作区的服务后，移走此数据库即可在下次检查时完整重建。索引含项目路径与符号名，应保留在本地。

## 验收场景

定价函数原先返回 `{base: 100, discount: 10}`，新版删除 `discount`。未修改的结算服务在字段缺失时按零优惠计算。报告应展示从定价函数到结算服务再到订单页面的两层调用路径。实际页面应从 ¥90 变为 ¥100。即使静态阶段部分超时，金额断言仍应记录为 `regression_candidate`，CLI 返回 1，Check 结论为 `failure`。
