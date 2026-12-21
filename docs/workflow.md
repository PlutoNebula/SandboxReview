# SandboxReview 工作流

[返回项目首页](../README.md) · [下载九页流程图 PDF](workflow.pdf) · [项目配置](projects.md) · [Git 事件](git.md) · [门禁策略](regression-gate.md)

从 `push-check` 开始看双版本流程。单版本 `app-check` 共用项目解析、沙箱执行和浏览器核验模块，使用自己的联合报告。

## 01　一次提交如何得到验收结论

Push 任务比较两个提交。使用固定用例时可并发启动静态审查与验收，视觉用例需要先取得静态结果。

~~~mermaid
flowchart TD
    L1["CLI<br/>push-check"]:::result
    M1["FastAPI<br/>mode = push"]:::result
    R1["GitHub Push<br/>before 与 after"]:::result
    M2["解析项目与提交<br/>检查两侧 SHA"]:::main
    M3{"有固定用例吗<br/>project.suite"}:::decision
    L3["静态与测试并发<br/>读取固定用例"]:::result
    R3["先做增量审查<br/>读取静态结果"]:::action
    L4["选择固定脚本<br/>共用一套断言"]:::action
    R4["选择视觉验收<br/>Base 首帧后规划"]:::action
    M4["依次执行两侧<br/>Base → Head"]:::main
    M5{"逐用例比较<br/>对齐 ID 与断言"}:::decision
    L5["两种路径的静态结果<br/>发现与覆盖缺口"]:::result
    M6["程序计算门禁<br/>合并两类证据"]:::main
    R6["报告与通知<br/>本地归档 · 可选 Check"]:::result
    L1 --> M2
    M1 --> M2
    R1 --> M2
    M2 --> M3
    M3 -->|有| L3
    M3 -->|无| R3
    L3 --> L4
    R3 --> R4
    L4 --> M4
    R4 --> M4
    M4 --> M5
    M5 --> M6
    L5 --> M6
    M6 --> R6
    L3 -.-> L5
    R3 -.-> L5
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **执行先后**　两个版本各自创建 OpenSandbox。Base 先执行并归档，随后启动 Head。图中间的两条路径代表不同的用例来源。
- **静态结果的去向**　两种模式都向门禁提交静态结果。视觉模式还将结果用于规划。若另行指定补丁文件，则先完成补丁校验与审查。
- **如何读结论**　优先看新增回归，再看必测覆盖缺口。选测缺口和未证实的静态意见可触发警告。

[`workflows/push.py`](../agent_platform/workflows/push.py) · [`workflows/acceptance.py`](../agent_platform/workflows/acceptance.py) · [`reporting/gate.py`](../agent_platform/reporting/gate.py)

## 02　入口与任务分发

CLI 直接调度，FastAPI 通过本地 SQLite 队列执行。不同命令与事件没有完全相同的检查范围。

~~~mermaid
flowchart TD
    L1["命令行<br/>CLI / Agent"]:::result
    M1["任务 API<br/>FastAPI"]:::result
    R1["GitHub Webhook<br/>Push 或 PR"]:::result
    R2{"签名与事件<br/>仓库、动作、分支"}:::decision
    M2["SQLite 入队<br/>按投递 ID 去重"]:::main
    R3["拒绝或忽略<br/>无效或不适用"]:::risk
    M3["领取本地任务<br/>单消费者"]:::main
    M4{"统一调度<br/>校验配置与模式"}:::decision
    L4["单项检查<br/>static 或 dynamic"]:::result
    R4["联合检查<br/>combined"]:::action
    L5["单版本结果<br/>静态或浏览器"]:::action
    R5["静态后跑单版本<br/>合并检查证据"]:::action
    M5{"双版本任务<br/>按模式选择"}:::decision
    L6["compare<br/>双版本固定用例"]:::result
    R6["push<br/>增量审查与双版本"]:::main
    L1 --> M4
    M1 --> M2
    R1 --> R2
    R2 -->|未通过| R3
    R2 -->|通过| M2
    M2 --> M3
    M3 --> M4
    M4 --> L4
    M4 --> R4
    L4 --> L5
    R4 --> R5
    M4 --> M5
    M5 --> L6
    M5 --> R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **选择入口**　scan 只审查源码。app-check 默认联合审查单个版本。compare 使用固定用例。需要增量静态与双版本验收时选 push-check。
- **GitHub 事件**　当前 Push 事件走 push 模式。支持的 pull_request 事件走 compare 模式。删除分支、无基线和无变更推送会被忽略。
- **中断与重试**　API 保存任务状态与两侧进度。取消会中断当前任务，资源回收后可重试。新尝试写入独立目录。

[`interfaces/acceptance_api.py`](../agent_platform/interfaces/acceptance_api.py) · [`workflows/local.py`](../agent_platform/workflows/local.py) · [`workflows/dispatch.py`](../agent_platform/workflows/dispatch.py)

## 03　从差异定位受影响的文件

同时读取 Base 和 Head 的源码。旧版保留被删除的逻辑，新版保留新定义和新的引用关系。

~~~mermaid
flowchart TD
    L1["Base 源码<br/>旧符号与删除行"]:::result
    M1["Git Diff<br/>精确提交范围"]:::main
    R1["Head 源码<br/>新符号与新增行"]:::result
    M2["关联双侧行号<br/>符号、重命名与来源"]:::main
    M3{"语法缓存命中<br/>按内容与解析器版本"}:::decision
    L3["复用语法记录<br/>SQLite"]:::result
    R3["解析脚本和模板<br/>AST 与组件解析器"]:::action
    L4["解析定义和调用<br/>重建两侧引用图"]:::main
    R4["记录解析缺口<br/>语法或依赖异常"]:::risk
    M4{"计算影响范围<br/>标记高风险变更"}:::decision
    L5["正向依赖<br/>变更调用了谁"]:::action
    R5["反向调用<br/>哪些调用方受影响"]:::action
    M6["按关联关系分组<br/>变更文件与关联文件"]:::main
    L1 --> M2
    M1 --> M2
    R1 --> M2
    M2 --> M3
    M3 -->|是| L3
    M3 -->|否| R3
    L3 --> L4
    R3 --> R4
    R3 -->|解析成功| L4
    L4 --> M4
    M4 --> L5
    M4 --> R5
    L5 --> M6
    R5 --> M6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **覆盖的语言**　Python 使用 AST。JS、TS、JSX、TSX 使用 Tree-sitter。Vue 与 Svelte 先提取脚本和模板。解析失败会留下覆盖缺口。
- **追踪深度**　普通变更默认追踪一层调用方，高风险变更尝试两层，受项目 max_depth 限制。循环依赖去重并记录停止原因。
- **审核边界**　索引可读取更多候选源码。模型审查聚焦变更文件和选中的关联文件。预览在范围与队列确定后结束。

[`static/git_range.py`](../agent_platform/static/git_range.py) · [`static/impact/cache.py`](../agent_platform/static/impact/cache.py) · [`static/impact/trace.py`](../agent_platform/static/impact/trace.py)

## 04　并发审查与源码引用核验

增量审查把相关文件放在同一队列。队列之间可以并发，队列内依次审查文件与分块。

~~~mermaid
flowchart TD
    M1["引用队列<br/>并发数受配置限制"]:::main
    L2["队列 A<br/>同一调用链"]:::result
    M2["队列 B<br/>另一组关联文件"]:::result
    R2["其他独立队列<br/>按并发额度调度"]:::result
    M3{"可用组内计划吗<br/>至多 32 个文件"}:::decision
    L3["队列共享计划<br/>跨文件检查点"]:::action
    R3["逐文件规划<br/>超限或规划失败"]:::action
    M4["分块交给 AI<br/>源码、差异和引用 ID"]:::main
    M5{"核验候选意见<br/>侧别、路径、行号、原文"}:::decision
    L5["拒绝无效候选<br/>保存分块与原因"]:::risk
    R5["保留有效意见<br/>组内去重与排序"]:::result
    L6["汇总拒绝原因<br/>全被拒时标记覆盖缺口"]:::risk
    M6["汇总静态结果<br/>static.json"]:::main
    R6["提供审查上下文<br/>视觉计划与门禁"]:::result
    M1 --> L2
    M1 --> M2
    M1 --> R2
    L2 --> M3
    M2 --> M3
    R2 --> M3
    M3 -->|是| L3
    M3 -->|否| R3
    L3 --> M4
    R3 --> M4
    M4 --> M5
    M5 -->|无效| L5
    M5 -->|有效| R5
    L5 --> L6
    L6 --> M6
    R5 --> M6
    M6 --> R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **引用由控制端生成**　给模型的行带引用编号。控制端用编号还原版本、路径、行号和原文，并检查是否属于本次展示范围。旧格式仍核验原文。
- **拒绝原因可追溯**　冲突字段、未知编号和无效意见写入 warnings。如果候选全部被拒，记录 all_citations_rejected，不能视为无问题。
- **引用可信度**　引用正确只说明代码位置可追溯。重复意见、语义误报和触发前提仍需人工或动态验证。

[`static/review.py`](../agent_platform/static/review.py) · [`static/evidence.py`](../agent_platform/static/evidence.py) · [`static/grouping.py`](../agent_platform/static/grouping.py)

## 05　每个版本的沙箱生命周期

每一侧都从独立源码包启动，先把证据送出沙箱，再销毁远端资源。

~~~mermaid
flowchart TD
    L1["选择一侧<br/>先 Base，后 Head"]:::result
    M1["导出该提交源码<br/>准备探针与依赖标识"]:::main
    R1["创建 OpenSandbox<br/>镜像与 TTL"]:::action
    R2["解包并准备环境<br/>运行安装与观测命令"]:::action
    M2["启动配置的服务<br/>等待健康检查"]:::action
    L2{"是否就绪<br/>检查时限与状态"}:::decision
    L3["执行浏览器用例<br/>固定脚本或 AI"]:::action
    M3["保存失败阶段<br/>启动错误或超时"]:::risk
    M4["下载已有证据<br/>截图、日志、Trace"]:::main
    R4["取证失败<br/>单独记录诊断"]:::risk
    M5["本地交付证据<br/>evidence.json"]:::result
    L5["销毁并关闭连接<br/>记录回收状态"]:::main
    L6{"还要跑 Head 吗<br/>仅双版本任务"}:::decision
    M6["汇集执行结果<br/>双版本交给比较器"]:::result
    R6["汇总与归档<br/>报告和完整性清单"]:::main
    L1 --> M1
    M1 --> R1
    R1 --> R2
    R2 --> M2
    M2 --> L2
    L2 -->|是| L3
    L2 -->|否| M3
    M3 --> M4
    L3 --> M4
    M4 -->|异常| R4
    R4 --> M5
    M4 --> M5
    M5 --> L5
    L5 --> L6
    L6 -->|是| L1
    L6 -->|否| M6
    M6 --> R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **启动与就绪**　安装、服务探活、浏览器执行和沙箱 TTL 有独立时限。基线无法启动时仍尝试新版。没有可比断言会留下缺口。
- **失败也取证**　已有产物和服务日志尽量下载，记录大小与摘要。采集异常单列，保留原始执行错误。验证码流程限制敏感产物。
- **回收兜底**　finally 中显式销毁并关闭连接。回收未确认时保留待清理记录，恢复流程可继续处理。TTL 作为最后保障。

[`workflows/acceptance.py`](../agent_platform/workflows/acceptance.py) · [`execution/project_run.py`](../agent_platform/execution/project_run.py) · [`execution/context.py`](../agent_platform/execution/context.py)

## 06　AI 如何控制 Playwright

两侧共用用例目标，但浏览器按当前页面独立行动。每次执行后都重新观察。

~~~mermaid
flowchart TD
    M1{"有共享计划吗<br/>按用例 ID 对齐目标"}:::decision
    L1["从首页规划<br/>项目描述、差异与首帧"]:::action
    R1["复用用例与断言<br/>沿用目标，重选动作"]:::result
    M2["获取当前帧<br/>截图、DOM、控件与网络"]:::main
    M3{"AI 选择下一步<br/>历史、反馈、剩余预算"}:::decision
    L3["校验并执行动作<br/>点击、填写、等待等"]:::action
    R3["需人工信息<br/>交互确认或测试码"]:::risk
    M4["独立核验结果<br/>前后帧与必要证据"]:::main
    M5{"条件已满足吗<br/>核对结果所在区域"}:::decision
    L5["调整策略<br/>换入口或视口"]:::action
    R5["记录通过<br/>最终核验步骤"]:::result
    M6["未满足或不完整<br/>保留原因和已有帧"]:::risk
    R6["结束本用例<br/>保存后进入下一例"]:::main
    M1 -->|否| L1
    M1 -->|是| R1
    L1 --> M2
    R1 --> M2
    M2 --> M3
    M3 -->|操作| L3
    L3 --> M2
    M3 -->|询问| R3
    R3 --> M2
    M3 -->|核验| M4
    M4 --> M5
    M5 -->|可重试| L5
    L5 --> M2
    M5 -->|是| R5
    M5 -->|达上限| M6
    M6 --> R6
    R5 --> R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **规划与执行分开**　每个用例使用新的浏览器上下文，服务端状态可能延续。目标要求新输入时，必须观察到本次填写和提交。
- **动作有边界**　只允许指定的浏览器动作，检查控件是否存在且可用。无头运行不会等待人工输入，必要信息不足时保留未完成状态。
- **恢复有上限**　相同页面上重复无效操作会被拒绝。控制器追踪错误次数和未通过的核验次数，同时受每例步数和整轮时限约束。

[`execution/visual/planning.py`](../agent_platform/execution/visual/planning.py) · [`execution/visual/controller.py`](../agent_platform/execution/visual/controller.py) · [`execution/visual/assertions.py`](../agent_platform/execution/visual/assertions.py)

## 07　视觉证据如何支持一次通过

页面可见、动作已执行和业务结果成立是三个不同的问题。用例通过 proof 声明必须具备的证据。

~~~mermaid
flowchart TD
    M1["读取用例约定<br/>目标、硬断言与 proof"]:::main
    L2["页面变化<br/>新增文字与控件状态"]:::action
    M2["请求与响应<br/>HTTP、WebSocket"]:::action
    R2["可选模型回执<br/>已交付的模型回复"]:::action
    R3{"需要读取测试页吗<br/>用例要求 sample"}:::decision
    R4["绑定读取证据<br/>工具、读取、回复与显示"]:::result
    L4["核对硬性条件<br/>可见文本与响应状态"]:::main
    M4["汇集实际证据<br/>输入、前后帧与观察"]:::main
    M5{"独立结果评估<br/>反证、缺口或满足"}:::decision
    L5["有反证或证据不足<br/>保留原判与缺口"]:::risk
    R5{"定位结果区域<br/>独立确认可见引文"}:::decision
    L6["回到探索或收尾<br/>受剩余预算限制"]:::action
    M6["无法定位<br/>保持未完成"]:::risk
    R6["单侧通过<br/>记录最终 evidence_id"]:::result
    M1 --> L2
    M1 --> M2
    M1 --> R2
    L2 --> L4
    L4 --> M4
    M2 --> M4
    R2 --> R3
    R3 -->|是| R4
    R3 -->|否| M4
    R4 --> M4
    M4 --> M5
    M5 -->|未满足| L5
    L5 --> L6
    M5 -->|满足| R5
    R5 -->|失败| M6
    M6 --> L6
    R5 -->|成功| R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **必要证据**　用例可要求 DOM、控件、接口、双向消息或模型回复。HTTP 200、输入回显、旧记录和点击成功均不足以单独证明完成。
- **隔离测试页**　工具调用后需有页面访问回执或模型请求中出现真实标记，随后收到已交付的回复，并在新页面结果中定位标记。两侧随机值独立。
- **处理矛盾**　截图与已验证的读取证据有分歧时会有限复核。最后一次调用失败不能沿用更早的回复，成功恢复后仍保留失败记录。

[`execution/visual/assertions.py`](../agent_platform/execution/visual/assertions.py) · [`execution/visual/model_bridge.py`](../agent_platform/execution/visual/model_bridge.py) · [`execution/visual/model_endpoint.py`](../agent_platform/execution/visual/model_endpoint.py)

## 08　双版本怎样比较同一项行为

固定套件逐断言比较。视觉用例由 AI 同时读取两侧输入、结果与截图，程序校验其结论。

~~~mermaid
flowchart TD
    M1{"按用例 ID 配对<br/>确定执行模式"}:::decision
    L1["固定用例<br/>逐个断言 ID 对齐"]:::result
    R1["视觉用例<br/>提取两侧最终核验"]:::action
    L2{"输入与预期可比<br/>检查完整实值证据"}:::decision
    R2{"计划与证据有效<br/>检查约定和截图完整性"}:::decision
    M2["不能可靠比较<br/>输入变化或证据不足"]:::risk
    R3["AI 联合复核<br/>实际输入、结果、两张图"]:::action
    L3["程序逐断言比较<br/>含失败方式与实值"]:::result
    R4{"校验引用与结论<br/>无效则重试或留缺口"}:::decision
    M4["汇总逐项状态<br/>保留所有已完成断言"]:::main
    L5["双方均通过<br/>或新版恢复"]:::result
    M5["新版出现回归<br/>或两侧失败方式变化"]:::risk
    R5["既有失败或缺口<br/>分别保留状态"]:::risk
    M6["进入回归门禁<br/>同时保留失败与缺口"]:::main
    M1 -->|固定| L1
    M1 -->|视觉| R1
    L1 --> L2
    R1 --> R2
    L2 -->|否| M2
    R2 -->|否| M2
    L2 -->|是| L3
    R2 -->|是| R3
    R3 --> R4
    L3 --> M4
    R4 --> M4
    M2 --> M4
    M4 --> L5
    M4 --> M5
    M4 --> R5
    L5 --> M6
    M5 --> M6
    R5 --> M6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **业务输入由 AI 判断**　视觉请求同时携带两侧的填写值、动作、预期、实际观察和最终截图。原始交互指纹用于审计。按回车与点击可以等价。
- **不可比时保留缺口**　业务输入改变记为 input_changed。计划不一致、缺帧、模型不可用或无法确认记为 inconclusive。不能凭相同输出推断输入一致。
- **逐项保留**　通过变失败为回归候选，失败变通过为恢复。双方都失败时区分既有失败和失败变化。模型结论不能绕过单侧硬断言。

[`reporting/semantic.py`](../agent_platform/reporting/semantic.py) · [`reporting/comparison.py`](../agent_platform/reporting/comparison.py) · [`workflows/acceptance.py`](../agent_platform/workflows/acceptance.py)

## 09　门禁、归档与 GitHub Check

先收集所有判定理由，再按优先级选择退出码。模型摘要和发布状态均不能覆盖程序判定。

~~~mermaid
flowchart TD
    L1["动态结果<br/>逐例与逐断言"]:::result
    M1["静态覆盖与发现<br/>解析、分块、引用"]:::result
    R1["执行完整性<br/>启动、超时、回收"]:::result
    M2{"业务失败需阻断<br/>优先级最高"}:::decision
    L2["失败 · 退出码 1<br/>block / failure"]:::risk
    M3{"必测缺口需阻断<br/>默认阻断，可配置"}:::decision
    L3["不完整 · 退出码 2<br/>block / failure"]:::risk
    M4{"还有警告吗<br/>选测缺口、静态意见等"}:::decision
    L4["警告 · 退出码 0<br/>warn / neutral"]:::result
    R4["允许 · 退出码 0<br/>allow / success"]:::result
    M5["写入判定与报告<br/>JSON、摘要与证据清单"]:::main
    L6["视觉双版本回放<br/>review.html"]:::action
    M6["本地结果<br/>CLI 或 API"]:::result
    R6["可选 GitHub Check<br/>绑定任务与 Head"]:::action
    L1 --> M2
    M1 --> M2
    R1 --> M2
    M2 -->|是| L2
    M2 -->|否| M3
    M3 -->|是| L3
    M3 -->|否| M4
    M4 -->|有| L4
    M4 -->|无| R4
    L2 --> M5
    L3 --> M5
    L4 --> M5
    R4 --> M5
    M5 --> L6
    M5 --> M6
    M5 --> R6
    classDef main fill:#16374d,stroke:#16374d,color:#ffffff
    classDef action fill:#edf3fc,stroke:#90afd8,color:#1d487f
    classDef decision fill:#f3f0ff,stroke:#a79cd6,color:#493887
    classDef result fill:#e8f7f1,stroke:#6faf9d,color:#095d51
    classDef risk fill:#fff3e4,stroke:#d8a370,color:#83410d
~~~

- **优先级**　新增回归和失败方式变化阻断。未恶化的历史失败默认警告，可配置阻断。静态覆盖不完整属于必测缺口。多个原因会一起记录。
- **退出码的含义**　退出码 0 可能附带警告。请同时查看 execution_status、coverage 和 gate.reasons。模型摘要失败时仍输出结构化报告。
- **证据与发布**　按项目、运行 ID、尝试编号和侧别归档。摘要保留历史版本。配置 GitHub App 后，通知任务更新关联提交的 Check。

[`reporting/gate.py`](../agent_platform/reporting/gate.py) · [`reporting/project_markdown.py`](../agent_platform/reporting/project_markdown.py) · [`integrations/github.py`](../agent_platform/integrations/github.py)

## 查找本次证据

双版本的每次尝试保存在 `reports/<项目 ID>/<运行 ID>/<尝试编号>/`。

| 要核对的内容 | 先打开 |
| --- | --- |
| 为什么阻断或放行 | `report.json` 中的 `gate.reasons`、`coverage` 和 `results` |
| 增量范围、调用方及被拒的意见 | `static.json` 中的 `diff`、`groups` 和 `warnings` |
| 两边实际提交了什么，最终结果是什么 | `base/evidence.json` 与 `head/evidence.json` 中各用例的 `steps` 和 `comparison_step` |
| 两次视觉输入是否等价，模型引用了哪一步 | `report.json` 中的 `results[].semantic` |
| 如何查看、复盘与校验证据 | 视觉模式下打开 `review.html`，参考 `summary.md`，用 `manifest.json` 核对归档 |
