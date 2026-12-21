"""PR inputs shared by the agent and dual-version CLI."""
from pathlib import Path

from agent_platform.integrations.pull_context import PullContext


def add_pull_options(parser):
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--pr", type=int, help="Read public GitHub PR and linked issues")
    origin.add_argument("--pr-context", type=Path, dest="pr_file", help="Local PR and issue JSON snapshot")


def pull_inputs(args, workspace):
    if path := getattr(args, "pr_file", None):
        with (workspace / path).open("rb") as stream:
            raw = stream.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("PR 上下文文件过大。")
        return {"pr_context": PullContext.model_validate_json(raw)}
    number = getattr(args, "pr", None)
    return {"pr_number": number} if number is not None else {}
