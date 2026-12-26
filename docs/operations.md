# 本地服务、队列与报告

[返回 SandboxReview](../README.md) · [合并门禁与影响分析](regression-gate.md)

## 连接 OpenSandbox

浏览器验收需要已运行的 [OpenSandbox Server](https://github.com/opensandbox-group/OpenSandbox/tree/main/server)。本地验证环境使用 Docker、Server 1.3.0 和 Python SDK 1.3.0。Python 项目依赖包含 SDK，服务端需单独部署。检查对应项目 `project.json` 中的 `image` 能否在服务端拉取。

| 设置 | 用途 |
| --- | --- |
| `OPEN_SANDBOX_DOMAIN` | SDK 连接地址，例如 `localhost:8080` |
| `OPEN_SANDBOX_API_KEY` | OpenSandbox 服务端配置的凭据 |
| `DEEPSEEK_API_KEY` | 模型服务凭据，也可用 `set-deepseek-key` 存入系统凭据库 |
| `VISION_API_URL`、`VISION_MODEL`、`VISION_API_KEY` | 可选的独立视觉服务 |
| `ACCEPTANCE_APP_MODEL` | 可选的被测应用模型通道，详见[项目接入](projects.md) |

端口 `8080` 用于 OpenSandbox，`8000` 用于可选的本地 API。CLI 不需要本地 API。已有 OpenSandbox 服务返回 `MISSING_API_KEY` 时，先检查服务端和 SDK 的密钥是否匹配。`/health` 成功只说明服务可达。凭据请通过进程环境或系统凭据库提供，项目不会自动读取 `.env` 文件。

如果验收输出「无法连接 OpenSandbox」，先检查 Docker Desktop 和 OpenSandbox 服务容器。以下命令适用于已创建 `opensandbox-file-agent` 容器的 Windows 本地环境。

~~~powershell
docker desktop start
docker start opensandbox-file-agent
curl.exe --noproxy '*' --fail http://127.0.0.1:8080/health
~~~

健康检查返回 `{"status":"healthy"}` 后即可重试原验收命令。若 Docker Desktop 启动后退出，可在 `%LOCALAPPDATA%\Docker\log\host\com.docker.backend.exe.log` 查看引擎启动错误。

## 本地 FastAPI

使用 `uv run --locked api_server.py` 启动单个进程。`.agent-api.sqlite3` 自动兼容旧的本地任务表。升级前可在服务停止时备份该文件。旧外部数据库保持原样，不自动迁移。旧 `compare_projects.py worker` 只显示迁移提示。

~~~powershell
$server = "http://127.0.0.1:8000"
$body = @{ mode="static"; project="agent_platform/static"; preview=$true } | ConvertTo-Json
$job = Invoke-RestMethod -Method Post -Uri "$server/api/v2/tasks" -ContentType "application/json" -Body $body
Invoke-RestMethod "$server/api/v2/tasks/$($job.id)"
Start-Process "$server$($job.view)"
~~~

| `/api/v2/tasks` 下的路径 | 用途 |
| --- | --- |
| `POST` 根路径 | 传 `project` 与 `mode`。`compare` 和 `push` 另传完整的 `base_sha` 和 `head_sha`，`dynamic` 和 `combined` 可传 `required_goals` |
| `GET /{id}`、`GET /{id}/view` | 任务状态和归档页。`state` 记录执行进度，`verdict` 记录业务判定，预览没有业务判定 |
| `POST /{id}/cancel`、`POST /{id}/retry` | 取消或手动重试已中断、取消或执行异常的任务 |
| `GET /{id}/reports/{role}`、`GET /{id}/artifacts/{side}/{name}` | 下载登记的报告或附件。已损坏的附件返回 409 |
| `GET /{id}/summaries`、`GET /{id}/summaries/{number}` | 查看默认摘要的版本索引，下载校验通过的指定版本 |

重启后排队项继续，执行中任务标为 `interrupted`，需要手动重试以避免重复业务操作。每次领取增加 `attempt`。取消时尽力保存已有证据，回收失败会保留登记，后续运行补偿清理，沙箱 TTL 兜底。未交付证据可在同一归档根目录的 `recovered/` 中查找。

## 版本对照与报告

任务详情中的 `artifacts.replay` 指向 `GET /api/v2/tasks/{id}/reports/replay`。只在实际生成 HTML 后提供此链接。生成失败时仍可读取 JSON 和 Markdown。

联合报告 `combined.md` 分开列出程序判定、AI 概述与补验建议。对 `combined.json` 重新生成摘要会保留实际观察及各版历史，生成失败不会覆盖已有版本。

任务将两侧分别保存到 `reports/<项目ID>/<运行ID>/<尝试编号>/<single|base|head>/`。`evidence.json` 包含源码与用例哈希、依赖清单、过程日志和附件索引。`artifacts/` 保存原始浏览器 JSON、截图和失败 Trace。尝试目录中的 `report.json` 保存程序判定，`summary.md` 可引用证据 ID 复核。DeepSeek 返回有效引用时补充自然语言说明，超时、不可用或引用无效时保留结构化中文报告。历史报告路径继续可读。

双版本报告区分用例和断言。`counts` 按用例计数，`assertion_counts` 按断言计数。`results[].assertions[]` 按 ID 对齐 Base 和 Head，每条保留判定、预期、实际值和证据 ID。原有的 `status` 和 `assertion` 仍表示用例的主要结论和对应断言，新增回归优先展示。

例如，同一用例的页面金额在两版都错，接口金额只有新版出错。该用例计一次回归候选，明细同时列出页面的 `existing_failure` 和接口的 `regression_candidate`。缺少匹配断言或预期不一致时保留补验项。视觉探索只比较每侧最终生效的核验，避免把重试过程重复计入结果。

运行目录中的 `manifest.json` 记录原始文件的相对路径、大小和 SHA-256。`combined.md` 展示联合判定、必测与补充范围，`combined.json` 记录模型原文，`static.json` 保存静态结果。`summary.md` 是动态或双版本摘要。查看异常时先查各侧 `evidence.json` 的阶段与进程，再核对 `artifacts/` 中对应帧和失败 Trace。报告以程序判定为准。

使用 `uv run --locked file_agent.py report-text "reports/<项目>/<运行>/<尝试>/report.json"` 重新生成动态摘要，传 `combined.json` 更新联合摘要。命令只读取归档，保留原 JSON、截图及当时的离线回放。`*.v0001.md` 等为历史版本，`*.versions.json` 记录模型、时间和校验值，默认文件指向最新发布内容。模型不可用时首次运行生成结构化简版，重新生成失败保留已有版本。

打开 [对照页面](http://127.0.0.1:8000/regressions) 提交两个 SHA。注册项目由 `/api/v1/regressions/projects` 列出。`POST /api/v1/regressions` 返回运行 ID，通过 `GET /api/v1/regressions/{id}` 查询状态。`/report`、`/summary`、`/artifacts/{side}/{name}` 提供数据和附件，`POST /cancel` 请求取消。

按需要用 `uv run --locked file_agent.py export-replay "reports/<项目>/<运行>/<尝试>" --version 1` 另存带指定联合摘要的 HTML。省略版本号会选用最新版本。原来的 `review.html` 保留现场模型原文。

## 兼容的 v1 接口

打开 [Swagger UI](http://127.0.0.1:8000/docs) 查看请求模型，或通过 [OpenAPI JSON](http://127.0.0.1:8000/openapi.json) 生成客户端。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/v1/health` | 检查 FastAPI 服务是否就绪 |
| POST | `/api/v1/files/classify` | 识别文字文件并按扩展名或目录分组 |
| POST | `/api/v1/jobs` | 提交任务，返回 HTTP 202、任务 ID 和状态查询地址 |
| GET | `/api/v1/jobs/{job_id}` | 查询状态、验收结论和报告链接 |
| GET | `/api/v1/jobs/{job_id}/reports/{role}` | 下载该任务登记的 JSON 或 Markdown |

以下请求使用[本地注册的项目](projects.md) `portal`。任务支持 `run_file`、`static_scan`、`app_check`、`full_check` 和 `render_report`。如任务已执行完且验收有失败，响应会同时显示 `status=finished` 和 `outcome=failed`。正常重启后，排队任务继续执行，先前尚在运行的任务标记为 `interrupted`。

~~~powershell
$server = "http://127.0.0.1:8000"
$request = @{ operation = "app_check"; path = "portal" } | ConvertTo-Json
$job = Invoke-RestMethod -Method Post -Uri "$server/api/v1/jobs" -ContentType "application/json" -Body $request
Invoke-RestMethod "$server/api/v1/jobs/$($job.id)"
~~~

任务完成后，`reports.json.url` 和 `reports.markdown.url` 提供原始证据和自然语言报告的下载地址。请在启动服务前配置下文列出的模型环境变量。

## 代码目录

| 位置 | 负责的工作 |
| --- | --- |
| `file_agent.py`、`compare_projects.py`、`api_server.py` | Agent、回归 CLI、HTTP 服务的启动入口 |
| `agent_platform/workspace.py`、`memory.py` | 工作区路径校验、单文件 Agent 操作和 SQLite 会话 |
| `agent_platform/api/` | 旧版请求、响应模型和兼容导出 |
| `agent_platform/sandbox/` | 沙箱生命周期、运行时映射、命令采集与资源观察 |
| `agent_platform/dynamic/` | 通用网页读取、项目验收入口和旧说明文件识别 |
| `agent_platform/interfaces/` | 命令行参数、FastAPI 路由和对照页 |
| `agent_platform/projects/` | 项目配置、说明文件定位和源码归档 |
| `agent_platform/execution/` | 服务启动、固定回归用例与产物下载 |
| `agent_platform/execution/visual/` | 视觉用例规划、逐帧决策、用户确认和沙箱内 Playwright 驱动 |
| `agent_platform/static/` | 源码筛选、共享分组策略和静态审查 |
| `agent_platform/regression/` | 单文件回归执行、独立 pytest 探针和结果比较 |
| `agent_platform/reporting/` | 报告识别、JSON 原子写入、断言比较、门禁判定、Markdown 生成与 HTML 回放模板 |
| `reports/` | 仅保存报告、摘要版本和运行证据。摘要发布锁存放在工作区的 `.sandboxreview/publish/` 中 |
| `agent_platform/llm/` | 静态审查、视觉模型客户端和自然语言工具路由 |
| `agent_platform/workflows/` | 单版本验收、双 SHA 比较、请求分派、联合审查、本地单进程任务队列 |
| `agent_platform/persistence/`、`integrations/` | SQLite 任务存储、归档校验、摘要版本和 GitHub App |
| `projects/` | 本地创建的项目配置、源码、独立用例和可选测试数据，默认不提交 |

兼容入口的生成文件归入 `reports/browser/`、`reports/static/`、`reports/full/`、`reports/runs/` 和 `reports/regression/`。沙箱会话记录保存在 `sandbox_sessions/`，资源和命令事件写入 `sandbox_observations.jsonl`。路径默认值集中在 `agent_platform/paths.py`。
