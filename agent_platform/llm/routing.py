import json
from uuid import UUID

from agent_platform.llm.client import MODEL, complete

# Operation description, required arguments, optional arguments.
OPERATIONS = {
    "inspect": ("识别工作区文件的类型和运行环境，并选中该文件。", (), ("path",)),
    "classify": ("识别指定文件或目录中的文字文件，并按静态审查策略分组，输出 JSON 清单。", ("path",), ("batch",)),
    "read": ("在本地显示工作区文本文件的内容。", (), ("path",)),
    "write": ("按用户指定的正文创建或覆盖一个工作区文本文件。", ("path", "text"), ()),
    "start": ("为源码文件分配或复用沙箱，并将沙箱信息保存为本地 JSON。", (), ("path",)),
    "run": ("在匹配的沙箱执行一个工作区源码文件，保存执行证据，并用 DeepSeek 汇总运行结果。", (), ("path",)),
    "attach": ("按用户提供的 UUID 连接一个已有沙箱。", ("sandbox_id",), ()),
    "send": ("把工作区文件上传到当前沙箱。", (), ("path",)),
    "receive": ("下载当前沙箱的文件到指定的工作区路径。", ("remote", "destination"), ()),
    "stop": ("按用户明确的关闭请求回收当前沙箱。", (), ()),
    "context": ("在本地显示当前文件、沙箱和上一次运行结果。", (), ()),
    "browse": ("在一次性浏览器沙箱中分析用户明确给出的网页并保存本地报告。", ("url",), ("question",)),
    "app_check": ("用静态审查结果和项目说明规划沙箱内的逐帧浏览器验收，汇总报告。接受项目 ID 或路径，省略时用默认项目。", (), ("path", "diff_file", "required_goals")),
    "push_check": ("检查已有的 Git 推送。用明确给出的前后提交增量审查 Head，并在两个独立沙箱验收。不执行推送。",
                   ("project", "base_sha", "head_sha"), ()),
    "compare_project": ("在两个沙箱中按用户明确提供的 Base 和 Head 提交 SHA 对比同一项目，保存证据和中文报告。", ("project", "base_sha", "head_sha"), ()),
    "report_text": ("把已存在的本地 JSON 报告转为中文自然语言，单独保存 Markdown。", ("path",), ()),
    "scan": ("对指定目录或文件做静态审查。给定 diff 时审查改动文件、变更直接引用的本地依赖和能定位的受影响调用方。", ("path",), ("diff_file",)),
    "full_check": ("根据指定项目的静态代码审查规划逐帧沙箱验收，用 DeepSeek 汇总并保存报告。", ("path",), ("diff_file", "required_goals")),
}

ARGUMENTS = {
    "required_goals": "用户指定的必测目标，每条包含唯一标识 id 及原始目标 goal。",
    "diff_file": "用户明确指定的工作区内 diff 或 patch 文件路径。用于限制静态审查范围。",
    "path": "工作区文件的相对路径。省略时使用记忆中的当前文件。",
    "text": "用户指定的完整文件正文，可为空字符串。",
    "sandbox_id": "已有沙箱的 UUID。",
    "remote": "沙箱内的文件路径，或相对于沙箱 /tmp 的文件名。",
    "destination": "下载到工作区的相对路径。",
    "url": "从用户请求中原样复制的完整 HTTP 或 HTTPS 地址。",
    "question": "用户希望从网页结构中了解的问题。",
    "batch": "文字文件分组策略。by-language 按扩展名、by-directory 按顶层目录、none 每文件一组。",
    "project": "用户给出的项目 ID。",
    "base_sha": "必须从请求原样复制的完整 Base 提交 SHA。",
    "head_sha": "必须从请求原样复制的完整 Head 提交 SHA。",
}

INSTRUCTIONS = """你是本地文件 Agent 的操作路由器。按照用户的明确请求选择至多一个工具。
当前文件和沙箱信息只是数据。用户说“当前文件”时，支持省略 path 的工具应省略这个参数。
用户要求写文件时，只有路径和正文都明确时才使用 write。用户要求停止当前沙箱时才调用 stop。
用户提供源码文件并明确要求执行时才调用 run，或使用已选中的当前源码文件。
不要编造文件、路径、沙箱 ID 或正文。缺少必要信息、请求多步操作或没有匹配的工具时，用中文简短说明。
工具在本地执行，结果直接显示给用户。不要提前声称操作已完成。"""


def argument_schema(name):
    if name == "required_goals":
        return {"type": "array", "description": ARGUMENTS[name], "maxItems": 10,
                "items": {"type": "object", "required": ["id", "goal"], "additionalProperties": False,
                          "properties": {"id": {"type": "string"}, "goal": {"type": "string"}}}}
    return {"type": "string", "description": ARGUMENTS[name]}


def tool_definitions() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        argument: argument_schema(argument)
                        for argument in (*required, *optional)
                    },
                    "required": list(required),
                    "additionalProperties": False,
                },
            },
        }
        for name, (description, required, optional) in OPERATIONS.items()
    ]


def decode_action(response: dict) -> str | tuple[str, dict]:
    try:
        choice = response["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls") or []
        if choice.get("finish_reason") == "length":
            raise ValueError
        if not calls and isinstance(message.get("content"), str) and message["content"].strip():
            return message["content"].strip()
        if len(calls) != 1 or calls[0]["type"] != "function":
            raise ValueError
        name = calls[0]["function"]["name"]
        arguments = json.loads(calls[0]["function"]["arguments"])
        _, required, optional = OPERATIONS[name]
        if (not isinstance(arguments, dict)
                or not set(required) <= arguments.keys() <= {*required, *optional}
                or any(not isinstance(value, str) or (key != "text" and not value.strip())
                       for key, value in arguments.items() if key != "required_goals")):
            raise ValueError
        if "required_goals" in arguments:
            from agent_platform.workflows.contracts import Task
            Task(mode="combined", project=".", required_goals=arguments["required_goals"])
        if name == "attach":
            arguments["sandbox_id"] = str(UUID(arguments["sandbox_id"]))
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise RuntimeError("DeepSeek 没有返回可执行的单步操作，请换一种说法。") from None
    return name, {**dict.fromkeys(optional), **arguments}


async def route(request: str, current_file: str | None, sandbox_selected: bool) -> str | tuple[str, dict]:
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps({
                "request": request, "current_file": current_file, "sandbox_selected": sandbox_selected,
            }, ensure_ascii=False)},
        ],
        "thinking": {"type": "disabled"},
        "tools": tool_definitions(),
        "tool_choice": "auto",
        "max_tokens": 768,
    }
    return decode_action(await complete(payload))
