import argparse
import asyncio
import sys
from pathlib import Path

from agent_platform.paths import REGRESSION_REPORT_DIR
from agent_platform.regression.runner import run, run_single


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, help="Run this one Python file directly.")
    parser.add_argument("--base", type=Path, help="Python file uploaded as subject.py for pytest mode.")
    parser.add_argument("--head", type=Path, help="Optional alternate version of subject.py.")
    parser.add_argument("--test", type=Path, help="Shared pytest file, which can import subject.")
    parser.add_argument("--case", action="append", help="Pytest case name inside the test file. Repeatable.")
    parser.add_argument("--timeout", type=int, default=90, help="Command deadline in seconds.")
    parser.add_argument("--setup-timeout", type=int, default=150, help="Setup command deadline in seconds.")
    parser.add_argument("--request-timeout", type=int, default=30, help="SDK request timeout in seconds.")
    parser.add_argument("--ttl", type=int, default=600, help="Sandbox lifetime in seconds.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--report-dir", type=Path, default=REGRESSION_REPORT_DIR)
    args = parser.parse_args()
    if min(args.timeout, args.setup_timeout, args.request_timeout, args.ttl) < 1 or not 0 <= args.seed <= 2**32 - 1:
        parser.error("Timeouts must be positive and seed must be between 0 and 4294967295.")
    if args.file is not None and any(value is not None for value in (args.base, args.head, args.test, args.case)):
        parser.error("Pass one file for direct execution, or use --base, --test and --case for pytest mode.")
    if args.file is None and not (args.base and args.test and args.case):
        parser.error("Provide a Python file for direct execution.")
    for file in (args.file, args.base, args.head, args.test):
        if file is not None and (file.suffix.lower() != ".py" or not file.is_file()):
            parser.error(f"Expected a Python file: {file}")
    if any(not case.strip() for case in (args.case or [])):
        parser.error("--case must contain a test name.")
    try:
        return asyncio.run(run_single(args) if args.file is not None else run(args))
    except OSError as error:
        print(f"[regression] {error}", file=sys.stderr)
        return 2
