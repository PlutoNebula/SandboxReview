import argparse
import asyncio
import sqlite3
import sys
from contextlib import closing

from opensandbox.exceptions import SandboxException

from agent_platform.dynamic.browser import DEFAULT_MAX_PAGES, DEFAULT_QUESTION, browse
from agent_platform.file_classification import classify_files
from agent_platform.llm.client import save_key
from agent_platform.llm.routing import route
from agent_platform.memory import Memory
from agent_platform.paths import BROWSER_REPORT_DIR as DEFAULT_REPORT_DIR
from agent_platform.paths import STATE_FILE
from agent_platform.reporting.markdown import render_report
from agent_platform.static.grouping import ScanOptions
from agent_platform.interfaces.agent import execute_session, resolve_agent_action, show_json
from agent_platform.interfaces.cli import parse_args, task_from_args
from agent_platform.workflows.dispatch import dispatch
from agent_platform.workflows.combined import run_full_check
from agent_platform.workspace import FileAgent

REPORT_ACTIONS = {"check", "export-replay", "classify", "browse", "app-check", "compare-project", "report-text", "scan", "full-check"}


async def execute(agent: FileAgent, args: argparse.Namespace) -> int:
    if args.action == "ask":
        args = await resolve_agent_action(agent, args.request, route)
        if args is None:
            return 0
    action = args.action.replace("_", "-")
    if action in REPORT_ACTIONS:
        return await execute_report(agent, action, args)
    return await execute_session(agent, action, args)


async def execute_report(agent: FileAgent, action: str, args: argparse.Namespace) -> int:
    match action:
        case "classify":
            scan_options = ScanOptions(batch=args.batch, batch_size=getattr(args, "batch_size", 50))
            target = agent.local_path(args.path)
            show_json(await asyncio.to_thread(classify_files, agent.workspace, target, scan_options))
        case "browse":
            report_dir = (agent.workspace / getattr(args, "report_dir", DEFAULT_REPORT_DIR)).resolve()
            report = await browse(
                args.url, args.question or DEFAULT_QUESTION,
                getattr(args, "max_pages", DEFAULT_MAX_PAGES), report_dir, agent.sandbox_dir,
            )
            agent.memory.remember(last_browser_report=str(report))
        case "export-replay":
            from agent_platform.reporting.replay import export_replay
            print(export_replay(agent.local_path(args.path), args.version))
        case "report-text":
            natural = await render_report(agent.local_path(args.path))
            agent.memory.remember(last_text_report=str(natural))
            print(f"[report-text] Markdown: {natural}", flush=True)
        case _:
            task = task_from_args(action, args, agent.workspace)
            output = getattr(args, "report_dir", None)
            result = await dispatch(agent.workspace, task, report_dir=agent.local_path(str(output)) if output else None,
                                    combined_runner=run_full_check)
            paths = result.reports
            if task.mode == "combined":
                print(f"[check] {result.outcome} · {result.data.get('coverage', {})}")
                print(result.data["ai_summary"].get("summary") or result.data["ai_summary"].get("error", ""))
            keys = {"sandbox": "last_app_report", "static": "last_review_report", "markdown": "last_text_report",
                    "json": {"combined": "last_full_report", "static": "last_review_report"}.get(task.mode, "last_app_report")}
            agent.memory.remember(**{keys[k]: str(v) for k, v in paths.items() if k in keys})
            for role, path in paths.items():
                print(f"[{action}] {role} · {path}", flush=True)
            return result.code if action == "check" or task.mode == "compare" else int(bool(result.code))
    return 0


def main() -> int:
    args = parse_args()
    try:
        if args.action == "set-deepseek-key":
            save_key()
            print("DeepSeek API Key 已保存到系统凭据库。")
            return 0
        workspace = args.workspace.resolve(strict=True)
        database = ":memory:" if args.action in REPORT_ACTIONS else workspace / STATE_FILE
        with closing(sqlite3.connect(database)) as connection:
            return asyncio.run(execute(FileAgent(workspace, Memory(connection), args.sandbox_dir), args))
    except (OSError, RuntimeError, SandboxException, ValueError, sqlite3.Error) as error:
        print(f"File agent: {error}", file=sys.stderr)
        return 1
