import argparse
import asyncio
import json
import sys
from importlib.util import find_spec
from pathlib import Path

from agent_platform.projects.config import catalog
from agent_platform.interfaces.cli import required_goal
from agent_platform.interfaces.pull_options import add_pull_options, pull_inputs
from agent_platform.workflows.contracts import Task
from agent_platform.workflows.dispatch import dispatch


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenSandbox Web acceptance and two-commit regression comparison")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "compare", "push-check"):
        action = commands.add_parser(name)
        action.add_argument("project")
        if name == "push-check":
            action.add_argument("--preview", action="store_true")
            action.add_argument("--diff", dest="diff_file")
            add_pull_options(action)
            action.add_argument("--goal", dest="required_goals", action="append", type=required_goal, metavar="ID=GOAL")
            action.add_argument("--no-summary-ai", action="store_true")
        else:
            action.add_argument("--no-ai", action="store_true")
        if name in ("compare", "push-check"):
            action.add_argument("base")
            action.add_argument("head")
    commands.add_parser("projects")
    if find_spec("agent_platform.projects.demo") is not None:
        from agent_platform.projects.demo import seed_shop

        commands.add_parser("seed-shop").set_defaults(seed=seed_shop)
    worker = commands.add_parser("worker")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--no-ai", action="store_true")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    try:
        if args.command == "projects":
            for profile in catalog(workspace):
                print(f"{profile.config.id}\t{profile.config.name}")
            return 0
        if hasattr(args, "seed"):
            print(json.dumps(args.seed(workspace), indent=2))
            return 0
        if args.command == "worker":
            parser.error("无需启动独立 Worker。请直接运行 compare 或使用 api_server.py。")
        mode = {"run": "dynamic", "compare": "compare", "push-check": "push"}[args.command]
        no_ai = getattr(args, "no_ai", False)
        req = Task(project=args.project, mode=mode,
                   **pull_inputs(args, workspace),
                   required_goals=getattr(args, "required_goals", None) or [],
                   preview=getattr(args, "preview", False), diff_file=getattr(args, "diff_file", None),
                   base_sha=getattr(args, "base", None), head_sha=getattr(args, "head", None),
                   scripted=mode == "dynamic" and no_ai,
                   summary_ai=not (no_ai or getattr(args, "no_summary_ai", False)),
                   headless=mode == "push" or not sys.stdin.isatty())
        result = asyncio.run(dispatch(workspace, req))
        if mode == "push":
            for role, path in result.reports.items():
                print(f"[push] {role} · {path}")
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(2, f"{error}\n")
    return result.code
