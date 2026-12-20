"""Natural-language tool adapter and explicitly stateful compatibility commands."""
import argparse
import json
import sys

from agent_platform.workspace import FileAgent


def show_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


async def resolve_agent_action(agent, request, route):
    session = agent.memory.get("active_sandbox")
    selected = bool(session and session["server"] == agent.server)
    decision = await route(request, agent.memory.get("active_file"), selected)
    if isinstance(decision, str):
        print(decision)
        return None
    name, arguments = decision
    if name == "browse" and arguments["url"] not in request:
        raise ValueError("请在请求中写出要访问的完整网址。")
    if name in {"compare_project", "push_check"} and any(value not in request for value in arguments.values()):
        raise ValueError("请在请求中写出项目 ID 与两个完整 SHA。")
    print(f"[DeepSeek] {name}", file=sys.stderr)
    if name == "push_check":
        return argparse.Namespace(action="check", mode="push", headless=True, **arguments)
    return argparse.Namespace(action=name, headless=True, **arguments)


async def execute_session(agent: FileAgent, action: str, args: argparse.Namespace) -> int:
    match action:
        case "inspect":
            show_json(agent.inspect(agent.local_path(args.path)))
        case "read":
            sys.stdout.write(agent.read(agent.local_path(args.path)))
        case "write":
            path = agent.local_path(args.path)
            agent.write(path, args.text if args.text is not None else sys.stdin.read())
            print(path)
        case "start":
            async with agent.source_sandbox(agent.local_path(args.path)) as (_, _, session):
                show_json(session)
        case "run":
            return await agent.run(agent.local_path(args.path))
        case "attach":
            show_json(await agent.attach(args.sandbox_id))
        case "send":
            print(await agent.send(agent.local_path(args.path)))
        case "receive":
            path = agent.local_path(args.destination)
            await agent.receive(args.remote, path)
            print(path)
        case "stop":
            print(await agent.stop())
        case "context":
            show_json(agent.memory.snapshot())
    return 0
