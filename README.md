# SandboxReview

**把一次 Git 变更放进两个独立的 OpenSandbox，用浏览器验证用户能看到什么变化。**

SandboxReview 是一个在本机运行的代码审查与 Web 回归测试工具。它从 Git Diff 找到改动和直接依赖，用 Playwright 运行固定用例或让 AI 逐帧操作浏览器。报告把断言、截图和请求记录放在一起，方便复核失败原因。

[快速开始](#快速开始) · [复现折扣回归](#复现折扣回归) · [接入自己的项目](docs/projects.md) · [GitHub 自动检查](docs/git.md) · [API 与报告](docs/operations.md)

## 一个会漏掉的结算错误

两只单价 ¥50 的陶瓷杯，结算时应减 ¥10。两个版本都显示“模拟订单已提交”，但新版本收了 ¥100。只检查成功提示就会漏掉这次回归。

| 固定用例 | Base | Head | 结论 |
| --- | --- | --- | --- |
| 商品清单 | 3 种商品齐全 | 3 种商品齐全 | 通过 |
| 添加并移除帆布袋 | 1 → 0 件 | 1 → 0 件 | 通过 |
| 两件结算折扣 | ¥90 | ¥100 | **回归候选** |

下面是同一故障在 AI 联合审查中的实际回放。选择时间线上的一步，就能对照页面截图、操作目标和核验结果。

![购物车折扣验收回放，页面显示 ¥100，结算接口返回 10000 分，预期为 ¥90](docs/images/checkout-replay.png)

## 快速开始

需要 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 Python 3.10 或更高版本。示例使用 PowerShell，命令从仓库根目录运行。

~~~powershell
git clone https://github.com/PlutoNebula/SandboxReview.git
cd SandboxReview
uv sync --locked
uv run --locked file_agent.py check shop-demo --mode static --preview
~~~

第一次预览只读取本地文件，无需 Docker、OpenSandbox 或模型密钥。终端会显示分组和 JSON 路径。打开 `reports/static/` 下的预览文件，可查看哪些文件会被审查、哪些被排除。

| 想做什么 | 需要 OpenSandbox | 需要模型 |
| --- | :---: | :---: |
| 预览文件和 Diff 引用分组 | 否 | 否 |
| AI 静态审查 | 否 | 是 |
| 固定用例双版本对比，带 `--no-ai` | 是 | 否 |
| AI 浏览器验收、联合审查、完整 Push 检查 | 是 | 是 |

## 复现折扣回归

先生成一个仅用于演示的本地 Git 仓库。它包含正常、折扣回归和启动失败三个提交。预览命令展示真实的 Git 变更范围，无需连接模型。

~~~powershell
$demo = uv run --locked compare_projects.py seed-shop | ConvertFrom-Json
uv run --locked compare_projects.py push-check shop-regression $demo.base $demo.head --preview
~~~

预览应选中 `backend/server.py`。接下来[连接 OpenSandbox 服务](docs/operations.md#连接-opensandbox)，运行同一套[购物车用例](projects/shop-regression/tests/browser.json)。

~~~powershell
uv run --locked compare_projects.py compare shop-regression $demo.base $demo.head --no-ai
~~~

**这个演示预期退出码为 1。** 在终端打印的 `report.json` 中查找 `checkout-discount`，对应断言为 `checkout-display`。可打开同目录的 `summary.md` 查看逐项对照，或检查 `head/artifacts/checkout-discount.zip` 中的 Playwright Trace。

| Base 与 Head | 预期结果 | 退出码 |
| --- | --- | --- |
| `$demo.base` 和 `$demo.base` | 三项通过 | `0` |
| `$demo.base` 和 `$demo.head` | 折扣断言新增失败 | `1` |
| `$demo.base` 和 `$demo.boot_failure` | Head 启动失败，保留 Base 证据 | `2` |

## 让 AI 检查一个项目

在交互终端保存 DeepSeek 密钥，或通过环境变量 `DEEPSEEK_API_KEY` 提供。联合审查先读取项目说明和本轮静态发现，再规划浏览器操作。用 `--goal` 指定必须验证的业务结果，可重复传入。

~~~powershell
uv run --locked file_agent.py set-deepseek-key
uv run --locked file_agent.py check shop-demo --mode combined --headless --goal "checkout=核对结算金额和结算后购物车清空"
~~~

运行结束后，用浏览器打开 `reports/shop-demo/<运行ID>/<尝试编号>/review.html`。左右方向键切换步骤，空格播放或暂停。`combined.md` 列出必测范围、失败和待补验项。模型摘要不可用时仍保留程序判定和原始证据。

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

## 开发与测试

~~~powershell
# 默认运行本地测试
uv run --locked python -m unittest discover -s tests

# OpenSandbox 就绪后，加跑真实浏览器和双版本集成测试
$env:TEST_VISUAL_SANDBOX = "1"
uv run --locked python -m unittest discover -s tests
Remove-Item Env:TEST_VISUAL_SANDBOX
~~~

集成测试使用真实 OpenSandbox 和 Chromium，模型与 GitHub 请求使用测试替身。确认入口行为可从 [Push 测试](tests/test_push.py)、[浏览器测试](tests/test_visual_sandbox.py) 和 [比较规则](agent_platform/reports/comparison.py) 开始。

| 指南 | 主要内容 |
| --- | --- |
| [项目接入](docs/projects.md) | Python / Node.js 项目配置、NeoFish 示例、模型设置、浏览器核验 |
| [Git 与 GitHub](docs/git.md) | Diff 分组、双提交审查、分支过滤、Webhook 和 Checks |
| [运行与维护](docs/operations.md) | 服务连接、端口、任务 API、证据归档、摘要版本和代码目录 |

静态审查的分组与调度设计参考了 [Alibaba open-code-review](https://github.com/alibaba/open-code-review)。
