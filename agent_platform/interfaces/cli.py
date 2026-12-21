"""Argument parsing and conversion to the common task contract."""
import argparse
import sys
from pathlib import Path

from agent_platform.dynamic.browser import DEFAULT_MAX_PAGES, DEFAULT_QUESTION
from agent_platform.interfaces.pull_options import add_pull_options, pull_inputs
from agent_platform.paths import BROWSER_REPORT_DIR as DEFAULT_REPORT_DIR
from agent_platform.paths import DEFAULT_SANDBOX_DIR, REVIEW_REPORT_DIR
from agent_platform.projects.config import default_project
from agent_platform.static.grouping import BATCH_STRATEGIES, ScanOptions
from agent_platform.workflows.contracts import Task


def task_from_args(action, args, workspace):
    mode = getattr(args, "mode", None) or {"scan": "static", "compare-project": "compare"}.get(
        action, "dynamic" if getattr(args, "dynamic_only", False) else "combined")
    target = getattr(args, "path", None) or getattr(args, "project", None)
    if not target:
        target = "." if mode == "static" else default_project(workspace)
    fields = {k: v for k, v in vars(args).items() if k in Task.model_fields and v is not None}
    fields.update(pull_inputs(args, workspace))
    fields.update(project=target, mode=mode, headless=action == "check" or getattr(args, "headless", False)
                  or not sys.stdin.isatty())
    return Task.model_validate(fields)


def required_goal(value):
    key, sep, goal = value.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError("请提供 ID=验收目标")
    return {"id": key, "goal": goal}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--workspace", type=Path, default=Path.cwd(), help="Workspace directory for files and memory.")
    options.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR, help="Directory for sandbox JSON.")
    parser = argparse.ArgumentParser(
        parents=[options],
        allow_abbrev=False,
        description="Inspect files and run them in OpenSandbox.",
        epilog='Run a source file directly, for example: uv run file_agent.py "demo.py"',
    )
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in {
        "inspect": "Identify a file and select it for later commands.",
        "read": "Read a local UTF-8 file.",
        "start": "Start or reuse the sandbox for a source file.",
        "run": "Execute one source file, save sandbox evidence and summarize the result with DeepSeek.",
        "send": "Upload a local file to the active sandbox.",
    }.items():
        commands.add_parser(name, help=help_text).add_argument("path", nargs="?")
    writer = commands.add_parser("write", help="Write a local UTF-8 file from --text or stdin.")
    writer.add_argument("path")
    writer.add_argument("--text")
    commands.add_parser("attach", help="Connect to an existing sandbox by ID.").add_argument("sandbox_id")
    receiver = commands.add_parser("receive", help="Download a file from the active sandbox.")
    receiver.add_argument("remote")
    receiver.add_argument("destination")
    commands.add_parser("stop", help="Stop the active sandbox.")
    commands.add_parser("context", help="Show files, sandboxes and the last program result remembered locally.")
    commands.add_parser("ask", help="Use DeepSeek to select one local operation.").add_argument("request")
    browser = commands.add_parser("browse", help="Read a site in a temporary Chromium sandbox and save a report.")
    browser.add_argument("url")
    browser.add_argument("--question")
    browser.add_argument("--max-pages", type=int, choices=range(1, 6), default=DEFAULT_MAX_PAGES)
    browser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    compare = commands.add_parser("compare-project", help="Compare two commits in independent OpenSandbox sessions.")
    compare.add_argument("project")
    compare.add_argument("base_sha")
    compare.add_argument("head_sha")
    commands.add_parser("report-text", help="Save a natural-language Markdown copy of a JSON report.").add_argument("path")
    replay = commands.add_parser("export-replay", help="Export a versioned replay from an archived attempt.")
    replay.add_argument("path", help="Directory containing combined.json")
    replay.add_argument("--version", type=int)
    defaults = ScanOptions()
    batch_options = argparse.ArgumentParser(add_help=False)
    batch_options.add_argument("--batch", choices=BATCH_STRATEGIES, default=defaults.batch,
                               help="File grouping strategy (default: %(default)s).")
    batch_options.add_argument("--batch-size", type=int, default=defaults.batch_size,
                               help="Files per group. Set 0 for no group size limit (default: %(default)s).")
    commands.add_parser("classify", parents=[batch_options], help="Identify and group local text files.").add_argument("path")
    review_options = argparse.ArgumentParser(add_help=False, parents=[batch_options])
    review_options.add_argument("--diff", "--diff-file", dest="diff_file", metavar="PATCH",
                                help="Review changed files and their direct local references in a workspace diff. "
                                     "Reference queues override --batch and --batch-size.")
    review_options.add_argument("--concurrency", type=int, default=defaults.concurrency,
                                help="Max concurrent diff queues or full-scan files per group (default: %(default)s).")
    review_options.add_argument("--model", default=defaults.model,
                                help="DeepSeek model used for static review (default: %(default)s).")
    scan = commands.add_parser("scan", parents=[review_options], help="Review local source files with the built-in Python engine.")
    scan.add_argument("path", nargs="?", help="File or directory to scan. Defaults to the workspace.")
    scan.add_argument("--preview", action="store_true", help="List reviewable files without calling the model.")
    scan.add_argument("--exclude", action="append", default=[], help="Gitignore-style pattern to exclude. Repeatable.")
    scan.add_argument("--report-dir", type=Path, default=REVIEW_REPORT_DIR)
    for name in ("app-check", "full-check", "check"):
        combined = commands.add_parser(name, parents=[review_options],
                                       help="Plan live browser checks from AI static review and project documentation.")
        path_options = {"nargs": "?"} if name == "app-check" else {}
        combined.add_argument("path", **path_options, help="Project ID or path. app-check uses the configured default.")
        combined.add_argument("--scan-path", default=".", help="Limit static review to a path inside the project.")
        combined.add_argument("--exclude", action="append", default=[], help="Static review exclusion pattern. Repeatable.")
        combined.add_argument("--report-dir", type=Path, help="Directory for the top-level report.")
        combined.add_argument("--headless", action="store_true")
        combined.add_argument("--goal", dest="required_goals", action="append", type=required_goal, metavar="ID=GOAL")
        if name == "check":
            combined.add_argument("--mode", required=True, choices=["static", "dynamic", "combined", "compare", "push"])
            combined.add_argument("--base-sha")
            combined.add_argument("--head-sha")
            add_pull_options(combined)
            combined.add_argument("--preview", action="store_true")
            combined.add_argument("--scripted", action="store_true")
            combined.add_argument("--no-summary-ai", action="store_false", dest="summary_ai")
        if name == "app-check":
            combined.add_argument("--dynamic-only", action="store_true", help="Run only the sandbox browser checks.")
    commands.add_parser("set-deepseek-key", help="Store a DeepSeek API key in the system credential store.")
    settings, arguments = options.parse_known_args(argv)
    if arguments and not arguments[0].startswith("-") and arguments[0] not in commands.choices:
        arguments.insert(0, "run")
    return parser.parse_args(arguments, namespace=settings)
