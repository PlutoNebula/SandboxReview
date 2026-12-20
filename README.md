# SandboxReview

**把一次 Git 变更放进两个独立的 OpenSandbox，用浏览器验证用户能看到什么变化。**

SandboxReview 是一个在本机运行的代码审查与 Web 回归测试工具。它从 Git Diff 找到改动和直接依赖，用 Playwright 运行固定用例或让 AI 逐帧操作浏览器。报告把断言、截图和请求记录放在一起，方便复核失败原因。

[快速开始](#快速开始) · [接入自己的项目](docs/projects.md) · [双版本验收](#双版本验收) · [GitHub 自动检查](docs/git.md) · [API 与报告](docs/operations.md)

## 快速开始

需要 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 Python 3.10 或更高版本。示例使用 PowerShell，命令从仓库根目录运行。

~~~powershell
git clone https://github.com/PlutoNebula/SandboxReview.git
cd SandboxReview
uv sync --locked
uv run --locked file_agent.py check agent_platform/static --mode static --preview
~~~

这条命令预览 SandboxReview 自身的静态审查模块，只读取本地文件，无需 Docker、OpenSandbox 或模型密钥。终端会显示分组和 JSON 路径。打开 `reports/static/` 下的预览文件，可查看哪些文件会被审查、哪些被排除。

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

已配置固定用例时，运行以下命令即可对照两个版本。两侧使用相同的用例，在独立环境中依次执行。

~~~powershell
uv run --locked compare_projects.py compare portal $before $after --no-ai
~~~

| 观察结果 | 如何解读 | 退出码 |
| --- | --- | --- |
| 两侧所有断言都通过 | 在已覆盖的场景中未检出回归 | `0` |
| Base 通过，Head 的同一断言失败 | 回归候选，可在报告中核对实际值与失败步骤 | `1` |
| Head 启动失败 | 对比未完成，仍可查看 Base 的执行证据 | `2` |

终端会打印 `report.json` 路径。同目录下的 `summary.md` 给出逐项比较，`base/artifacts/` 和 `head/artifacts/` 保存两侧的截图和已采集的 Playwright Trace。

## 让 AI 检查一个项目

在交互终端保存 DeepSeek 密钥，或通过环境变量 `DEEPSEEK_API_KEY` 提供。联合审查先读取项目说明和本轮静态发现，再规划浏览器操作。用 `--goal` 指定必须验证的业务结果，可重复传入。

~~~powershell
uv run --locked file_agent.py set-deepseek-key
uv run --locked file_agent.py check portal --mode combined --headless --goal "home=确认首页标题与项目说明一致"
~~~

运行结束后，用浏览器打开 `reports/portal/<运行ID>/<尝试编号>/review.html`。左右方向键切换步骤，空格播放或暂停。`combined.md` 列出必测范围、失败和待补验项。模型摘要不可用时仍保留程序判定和原始证据。

> [!IMPORTANT]
> 启用模型会向配置的服务发送选中的源码、截图或文字证据，并可能产生费用。请使用可信的测试项目和合成数据。`--headless` 控制交互方式，`--no-summary-ai` 只关闭文字摘要。

## 从一次 Push 到一份报告

~~~mermaid
flowchart LR
    A["CLI / FastAPI / GitHub"] --> B["推送前后两个 SHA"]
    B --> C["Head 增量审查"]
    C --> D["改动文件与直接引用"]
    B --> E["Base 与 Head 独立沙箱"]
    D -.->|无固定用例时辅助规划| E
    D --> F["汇总报告"]
    E --> G["按用例、输入和断言对照"]
    G --> F
~~~

- **静态范围**按修改行的引用关系分组。共享依赖的文件进入同一队列，独立队列可并发执行。
- **动态验收**在两个独立环境中依次运行。已有固定用例时，静态审查和浏览器任务可以并发启动。没有固定用例时，两侧共用一份 AI 计划，分别根据实时页面操作。
- **结果判定**由程序完成。输入或预期变化会单列，启动失败、超时或必测证据缺失会标为无法判定。静态意见由开发者复核。

使用 `push-check` 可在本地重放一段提交范围。启用 [GitHub Webhook](docs/git.md#通过-github-自动触发) 后，平台读取推送前后的 SHA，按投递 ID 去重。CLI 可以独立运行。需要排队、取消、重试和网页对照时，启动本地 FastAPI。

~~~powershell
uv run --locked api_server.py
~~~

打开 [双版本对照页](http://127.0.0.1:8000/regressions) 或 [API 文档](http://127.0.0.1:8000/docs)。任务由单进程消费，状态存入本地 SQLite。

## 使用指南

| 指南 | 主要内容 |
| --- | --- |
| [项目接入](docs/projects.md) | Python / Node.js 项目配置、固定用例、模型设置、浏览器核验 |
| [Git 与 GitHub](docs/git.md) | Diff 分组、双提交审查、分支过滤、Webhook 和 Checks |
| [运行与维护](docs/operations.md) | 服务连接、端口、任务 API、证据归档、摘要版本和代码目录 |
