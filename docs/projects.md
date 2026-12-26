# 项目接入与浏览器验收

[返回 SandboxReview](../README.md) · [合并门禁与影响分析](regression-gate.md)

## 接入自己的 Web 项目

将被测项目的 Git 仓库放在 `projects/portal/repository/`，在相邻的 `projects/portal/project.json` 中写入配置。`portal` 可以换成其他项目 ID，需与目录名一致。以下配置适用于由 Python 提供静态页面的项目，假设仓库根目录包含 `index.html` 和项目说明 `README.md`。请按应用实际情况修改启动命令、地址和可用镜像。

~~~json
{
  "id": "portal",
  "name": "项目门户",
  "repository": "projects/portal/repository",
  "image": "sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/playwright@sha256:eaa19eb83afdb52b5216b699acdc23946cddffc29f2baefc5c52d7ebd952ed2d",
  "runtime": "python",
  "browser_url": "http://127.0.0.1:3000",
  "services": [
    {
      "id": "web",
      "argv": ["python3", "-m", "http.server", "3000", "--bind", "127.0.0.1"],
      "ready": "http://127.0.0.1:3000/"
    }
  ]
}
~~~

在 SandboxReview 根目录运行以下命令。第一条列出已注册项目，第二条预览静态审查范围。

~~~powershell
uv run --locked compare_projects.py projects
uv run --locked file_agent.py check portal --mode static --preview
~~~

根目录下的 `projects/` 已加入 Git 忽略规则。请在本机维护项目配置和用例，运行前检查安装与启动命令。

1. 在 `projects/<id>/project.json` 声明工作区相对源码路径和镜像摘要。镜像提供 Python 3、Playwright、Chromium 及对应项目运行时。`setup` 可以填写 `uv sync --locked` 或 `npm ci` 等命令的参数数组。使用自定义虚拟环境时，可以在 `observe` 声明用于读取实际版本和安装清单的命令。
2. 在 `services` 填写服务的命令、源码相对工作目录、等待秒数和带端口的本地 HTTP 健康检查 URL。主机可用 `127.0.0.1` 或 `localhost`，需与前端实际请求使用的主机名一致。浏览器按配置中的协议、主机名和端口匹配请求。单版本可读取工作目录或 Git HEAD，双版本输入本地仓库的完整 SHA。后端、前端和浏览器位于各自版本的同一个沙箱。
3. 视觉验收只需提供 `description` 或源码目录下的 `description_file`（默认 `README.md`），无需 `suite`。`compare` 命令和 `run --no-ai` 使用 `suite` 指向 `tests/` 下的固定场景，确保输入和预期可比。每个用例和步骤有固定 ID。`goto`、`click`、`fill`、`wait` 支持操作页面，`text` 比较页面显示，`response` 只读取最近一次 `goto`、`click` 或 `fill` 之后开始的请求。`wait` 与 `text` 不切换来源，连续核对同一请求的多个字段时会锁定响应。用 `$status` 检查状态码，用 `data.amount` 等从 JSON 根开始的字段路径读值。服务须给出不超过 64 KiB 的 `Content-Length`。若一次操作访问同一路径的多个来源或查询，请指定 `origin`（如 `http://127.0.0.1:8000`）或在 `target` 中给出完整查询，末尾 `?` 表示仅空查询。
4. 如需自有测试数据，放在 `fixtures/`。启动命令可通过 `PROJECT_FIXTURES` 读取。

`source` 默认值为 `working_tree`，单版本验收读取工作区。`git` 读取仓库 HEAD。`compare` 和 `push` 需要两个完整的提交 SHA，分别通过 Git 导出源码。每个版本内，浏览器、前端和后端共用回环网络。两个版本可以使用相同端口。

## 添加固定用例

使用 `compare` 或 `run --no-ai` 前，在项目配置顶层增加 `"suite": "tests/browser.json"`，将用例写入 `projects/portal/tests/browser.json`。以下格式检查页面的主标题。请把选择器和预期文字换成应用真实的断言。

~~~json
{
  "cases": [{
    "id": "home",
    "title": "首页标题",
    "steps": [
      {"id": "open", "action": "goto", "target": "/"},
      {"id": "heading", "action": "text", "target": "h1", "value": "项目门户"}
    ]
  }]
}
~~~

[项目和用例字段定义](../agent_platform/projects/config.py) · [对比两个提交](../README.md#双版本验收)

## 配置模型

默认使用 `deepseek-flash`。静态审查会把选中源码的分块发送给模型，视觉验收会发送页面截图及文字证据。两者都可能产生费用。请只使用测试数据。[模型配置代码](../agent_platform/llm/vision.py)

~~~powershell
uv run --locked file_agent.py set-deepseek-key
uv run --locked file_agent.py check portal --mode combined --headless --goal "home=确认首页标题与项目说明一致"
~~~

- 切换其他视觉服务时，设置 `VISION_API_URL`（Chat Completions 完整地址）、`VISION_MODEL` 和 `VISION_API_KEY`。独立服务须支持 JPEG 数据 URL 和文本 JSON。仅在地址完全匹配 `https://api.deepseek.com/chat/completions` 时自动复用 DeepSeek 密钥。交互式终端可隐藏输入远端视觉密钥，仅本次使用。模型服务返回 401 或 403 时可以重新输入一次。本机回环服务可免密。远端地址须使用 HTTPS。
- 命令行逐步输出帧名、操作、目标控件和简短目的。打开 `summary.md` 可按步骤查看截图和程序核验结果，`single/artifacts/browser.json` 包含动作前后的帧名和请求状态。
- 静态审查使用 `DEEPSEEK_API_KEY` 或 `uv run --locked file_agent.py set-deepseek-key` 保存的凭据。沙箱使用 `OPEN_SANDBOX_API_KEY` 或本机 OpenSandbox 配置。两类模型服务可以独立运行。
- 命令行 `app-check` 与 `full-check` 先读取本次静态审查结果，再启动动态验收。仅注册一个项目时可以省略项目名。注册多个项目时，可为其中一个设置 `default: true`。可以传项目 ID、配置路径、已注册的仓库目录或说明文件路径。HTTP 的 `full_check` 运行两阶段，`app_check`、CLI 的 `--dynamic-only` 和 `compare_projects.py run` 只运行动态验收。后台任务不会读取终端。需要交互时保留 `needs_input` 证据。
- 静态审查按工作树选取代码分块提交给 DeepSeek。运行 `scan projects/portal/repository --preview` 可预览范围。静态阶段失败时，视觉模型可使用已完成的发现、项目说明和页面继续，汇总标明缺口。视觉模型不可用时不会把固定脚本结果充作视觉验收。
- 视觉模型会收到项目说明、最多 12 条功能相关静态发现、浏览器截图、当前页面文字、控件、部分请求路径与状态和错误摘要。汇总模型会收到选取的文字证据。普通输入和只读结果随截图发送并保存在回放中。仅对识别到的密码、验证码、密钥等敏感字段定向遮挡，无法保证识别全部敏感内容。只使用合成数据，不要使用真实账号、生产数据或生产凭据。
- 输入即更新的用例由规划器标记为 `live_update`。本轮必须实际填写，随后核对独立结果区或校验提示。若页面可见正文与只读结果都未改变，自动等待 2.5 秒再取证一次，保留前后两帧，不重放输入或占用额外模型决策次数。显式提交的用例继续使用 `fresh_input` 检查提交动作。

可重复指定 `--goal "ID=目标"`，ID 需唯一。`check` 与后台任务采用无头模式。旧命令 `app-check`、`full-check` 在交互式终端中可询问用户，加 `--headless` 可禁用询问。`--no-summary-ai` 只停用文字摘要。要完全避免模型调用，可用固定用例命令 `compare_projects.py run portal --no-ai`。

## 业务结果与交叉核验

视觉计划的 `primary` 标记核心交互，`outcome` 描述用户应得到的结果，`proof` 指定必须出现的证据。每次核验都用另一条独立请求对照用例首帧和当前帧。可核对 DOM 新增或消失的文字、控件状态、HTTP 的状态码和有限 JSON 字段、WebSocket 收发方向以及已启用的应用模型回执。只有证据齐全、模型引用有效且硬性断言成立才可通过。缺证据时保留未完成状态。旧用例仍按显式文本和响应要求执行。

对可信的、需要模型服务的测试应用，可在执行视觉单版本或推送检查命令前设置 `$env:ACCEPTANCE_APP_MODEL = 'deepseek'`。在同一终端结束测试后用 `Remove-Item Env:ACCEPTANCE_APP_MODEL` 关闭。默认关闭。仅对隔离的合成数据启用，输入与应用的模型请求内容会发给 DeepSeek 并产生单独用量。兼容使用标准 OpenAI 或 Anthropic 环境变量的非流式客户端，沙箱内服务只获得本地地址和占位凭据。控制端转交至多 12 个请求，每个最多 2048 输出 token，限制工具范围，导航仅允许随机测试页。测试页校验需要工具调用、读取证据、已交付的模型回复及页面新增的随机标记。读取证据可来自导航后的测试页访问回执，或后续模型请求中的真实标记。输入回显、旧页面结果和孤立回复均不足以通过。中途失败保留在调用记录中，后续成功交付后才能重新核验。

单版本联合审查完成后打开运行目录的 `review.html`。每轮操作可查看决策说明、前后帧、接口信息及独立评估。不同计划的通过数不能用来判定代码回归。

每次检查只使用本次输入与浏览器状态。会话命令 `context`、`attach`、`send`、`receive`、`stop` 使用独立的 `.file-agent.sqlite3`。无头检查不读取活动文件、旧计划或历史模型记忆。要重测目标，请显式传入 `--goal`。

回放中的 ↪ 表示该步带有纠偏提示。模型会收到上次未证实的条件、尝试过的入口和新出现的控件。可以切换到 1440×900 桌面布局、悬停或按 Escape。区域编号仅在当前帧有效，复核时要在对应区域找到结果引文。标记为 `fresh_input` 的用例必须观察到本次填入和提交动作。证据不足会在原浏览器中继续探索，受每例步数、最多三次核验及整个运行时限约束。纠偏操作或新证据会使旧判定失效，历史步骤用 `superseded_by` 指向后续帧。若没有预算再次核验，结果标为 `incomplete`，双版本比较不会采用旧失败帧。

当纯界面用例两次操作后回到原状时，执行器会同时提交开始、中间和当前三帧，分别核对去程与回程。需要保留最终变化的目标仍按最终状态验收。涉及 HTTP、模型调用等条件的用例继续要求对应证据。运行结束后另做的复核在回放中单独标识，原始结果仍保存在 `report.json`。

### 每一轮如何决定下一步

1. 服务就绪后，Playwright 在同一个沙箱中启动 Chromium。控制端拿到首页 JPEG 和可见页面信息。模型返回带目标、预期文字或 HTTP 状态及静态发现编号的用例。控制端检查唯一 ID、数量、引用和断言。
2. 每个用例使用新的浏览器上下文，服务端状态在用例之间可能延续。按照当前截图与控件编号选择一次操作。操作后重新采集 JPEG、可见文本、请求和控制台错误。每次决策都带上新帧与最近的操作结果。允许点击、填入合成文本、选择、按键、滚动、等待、返回和刷新。浏览器请求限于配置中的本机服务，模型没有任意脚本或命令接口。
3. 控件失效、无效参数或未满足预期时，反馈给模型重新选择操作。需要人工判断时可用 `confirm` 请求 y 或 n。标记为验证码的输入框可用 `otp` 请求 4 至 8 位数字测试码。查看本地帧再决定是否填写。回车跳过。验证码直接进入被测应用，输入后停止保存 Trace 和服务日志，不把验证码作为模型参数或操作记录。不要提供真实登录验证码。
4. 模型发出 `verify` 后，控制端核对可见元素的完整文字和指定请求的最后一次响应状态。需要交互的用例必须有成功操作。断言不符可调整一次再核验。缺少必要证据、模型异常、用户跳过或超时会记录原因。默认最多 4 个用例、每例 12 次决策、浏览器阶段 240 秒，可在项目配置调整 `max_cases`、`max_steps`、`test_seconds` 和 `ttl_seconds`。上限包含等待模型和用户的时间。
5. 逐帧保存 JPEG 和浏览器记录，失败时尝试下载 Trace，随后显式回收沙箱。项目报告在 `reports/<项目ID>/<运行ID>/<尝试编号>/`。查看 `summary.md` 中的截图链接、`single/plan.json` 中的用例及静态引用、`single/evidence.json` 中的执行身份与附件哈希。联合报告在 `reports/full/`。

## 单文件和网页工具

~~~powershell
uv run --locked file_agent.py classify agent_platform/static --batch by-directory
uv run --locked file_agent.py inspect file_agent.py
uv run --locked regression_file.py --help
uv run --locked file_agent.py browse --help
~~~

`file_agent.py run <文件>` 支持 Python、Java、Node.js 和 Go。显式文件会话保留在 `.file-agent.sqlite3`，用完后用 `file_agent.py stop` 回收活动沙箱。独立的 `regression_file.py` 接受单个 Python 文件，或用 `--base`、`--head`、`--test` 和 `--case` 指定共享 pytest 探针。
