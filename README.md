# SandboxReview

**从 Git Diff 追踪受影响的代码，用两个独立的 OpenSandbox 验证 Web 应用是否出现回归。**

SandboxReview 在本地运行。给它两个 Git 提交，它会分别启动改动前的 Base 和改动后的 Head，用 Playwright 执行同一组业务检查。你可以使用固定用例，也可以让 AI 根据代码变化和实时页面规划操作，最后在离线 HTML 中并排回放。

[快速开始](#快速开始) · [双版本验收](#双版本验收) · [报告与门禁](#报告与门禁) · [工作流图](docs/workflow.md) · [GitHub 接入](docs/git.md#通过-github-自动触发) · [其他仓库使用 Action](docs/github-action.md)

## 两个版本都失败，如何发现新增回归？

假设订单应付 ¥90。两版的结算用例都失败了，但逐条对比断言后，可以看到新版多了一个问题。

| 断言 | Base | Head | 默认判定 |
| --- | ---: | ---: | --- |
| 页面显示金额 | ¥95 | ¥95 | 历史错误，警告 |
| 接口返回金额 | ¥90 | ¥100 | 新增回归，阻断 |

平台保留两条结果，标出发生变化的断言。即使部分静态审查超时，这条回归仍会阻断合并。

## 快速开始

准备 Git、Python 3.10+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在 PowerShell 中运行以下命令，预览本仓库的静态审查范围。

~~~powershell
git clone https://github.com/PlutoNebula/SandboxReview.git
Set-Location SandboxReview
uv sync --locked
uv run --locked file_agent.py check agent_platform/static --mode static --preview
~~~

预览无需 Docker 或模型密钥。终端会打印分组和 JSON 路径，打开 `reports/static/` 下的预览文件即可查看入选文件和排除原因。

## 双版本验收

1. [连接 OpenSandbox](docs/operations.md#连接-opensandbox)。浏览器验收需要单独运行的 Server 和 Playwright 镜像。默认地址为 `localhost:8080`，开启鉴权时设置 `OPEN_SANDBOX_API_KEY`。
2. [注册 Web 项目](docs/projects.md#接入自己的-web-项目)。下文假设项目 ID 为 `portal`，配置在 `projects/portal/project.json`，Git 仓库在 `projects/portal/repository/`。
3. 如需 AI 审查，用 `uv run --locked file_agent.py set-deepseek-key` 保存密钥，或设置 `DEEPSEEK_API_KEY`。也可[单独配置视觉模型](docs/projects.md#配置模型)。

先预览最近一次提交影响的文件和调用方。检查直接读取 Git 提交，不切换工作分支。

~~~powershell
$base = git -C projects/portal/repository rev-parse "HEAD~1"
$head = git -C projects/portal/repository rev-parse HEAD
uv run --locked compare_projects.py push-check portal $base $head --preview
~~~

按需选择一条命令运行。

~~~powershell
# 两个版本运行同一套固定用例，需要配置 suite，无需模型
uv run --locked compare_projects.py compare portal $base $head --no-ai

# 增量静态审查与双版本验收，追加一个 AI 必测目标
uv run --locked compare_projects.py push-check portal $base $head --goal "site_title=核对首页标题与项目说明是否一致"

# 只检查当前版本，先静态审查，再由 AI 操作浏览器
uv run --locked file_agent.py check portal --mode combined
~~~

> 启用 AI 后，选中的源码、页面截图和输入内容可能发送给模型服务。请使用合成数据，分享回放前检查截图和日志。

## 工作原理

~~~mermaid
flowchart TD
    A["两个 Git 提交"] --> B["分析 Diff · 追踪调用方 · 分组审查"]
    A --> C["读取固定用例"]
    B -->|启用视觉验收时| D["规划 AI 用例"]
    C --> E["依次运行 Base 和 Head 沙箱"]
    D --> E
    E --> F["逐条对照断言"]
    B --> G["合并门禁"]
    F --> G
    G --> H["本地报告 · 可选 GitHub Check"]
~~~

- **增量审查**保留被删除的旧代码，沿调用关系追踪影响范围。支持 Python、JavaScript、TypeScript、JSX、TSX，以及[安装组件解析器](docs/regression-gate.md#本地依赖和缓存)后的 Vue 和 Svelte。
- **浏览器验收**结合截图、DOM、控件状态和接口响应核对业务结果。AI 可以调整操作，也可在 `read_pages` 允许的范围内构造只读查询。实时计算结果未变化时，平台会等待 2.5 秒再取证。
- **双版本比较**按用例和断言 ID 对齐固定用例。视觉用例由 AI 同时核对两侧输入、预期、结果和截图。程序校验证据并计算门禁。

## 报告与门禁

在 `reports/<项目ID>/<运行ID>/<尝试编号>/` 打开 `review.html` 并排回放操作，或查看 `summary.md` 和 `report.json`。两侧的 `evidence.json` 和 `artifacts/` 保存执行记录、截图和已采集的失败 Trace。

| 默认判定 | CLI 退出码 | GitHub Check |
| --- | :---: | --- |
| 全部通过或原有失败已恢复 | `0` | `success` |
| 仅有未恶化的历史错误、选测缺口或待核实意见 | `0` | `neutral` |
| 新增回归或原有失败的业务结果发生变化 | `1` | `failure` |
| 仅因必测缺失、输入不可比或必要证据不足而阻断 | `2` | `failure` |

遇到 HTTP 错误时，平台仍会尝试保存错误页截图。若同一请求仅在 Base 出错，截图完整、Head 必测断言全部通过且无其他阻断项，门禁可给出 `baseline_http_gap` 警告。缺失的业务对照仍标为 `inconclusive`。

## 计划与试点

- [v2.1 通用 GitHub Action 与审查机器人实施计划](docs/plans/01-github-action-plan.md)（规划，尚未实现）
- [v2.1 开发拆解与联合验收清单](docs/plans/02-implementation-and-acceptance.md)
- [Attention-helper 试点测试记录](docs/pilots/attention-helper/README.md)（当前本地 CLI 的固定用例验收；含已知漏报）

上述计划描述后续 GitHub Action 与审查机器人能力，不代表当前版本已具备；当前可执行能力以本文及现有 docs 为准。

## 自动化与文档

运行 `uv run --locked api_server.py` 启动本地 FastAPI 和 SQLite 任务队列，打开[双版本对照页](http://127.0.0.1:8000/regressions)或 [API 文档](http://127.0.0.1:8000/docs)。

GitHub Push 事件触发增量审查与双版本验收，PR 事件运行固定用例对比。配置 GitHub App 后，结果可写回对应 Head 提交的 Check。复用 Action 支持把报告直接发到 PR 评论区、失败详情作为 commit comment 发布到 Head commit（重跑原地更新），并发布带详情链接的 commit status；无 `.sandboxreview` 时，自动生成的配置会先在 Base=Head 沙箱预检并尝试自动修复，通过后才进入正式 review。

[项目配置与用例](docs/projects.md) · [Diff 与 PR 复核](docs/git.md) · [门禁策略](docs/regression-gate.md) · [任务与归档](docs/operations.md) · [其他仓库使用 GitHub Action](docs/github-action.md) · [完整流程图 PDF](docs/workflow.pdf)
