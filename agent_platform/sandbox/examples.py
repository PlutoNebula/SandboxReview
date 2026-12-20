import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from opensandbox.exceptions import SandboxException
from opensandbox.models.filesystem import WriteEntry

from agent_platform.paths import EVENT_FILE
from agent_platform.sandbox.lifecycle import SANDBOX_MEMORY_MIB, start_sandbox
from agent_platform.sandbox.observer import SandboxObserver
from agent_platform.sandbox.runtimes import RUNTIMES, Runtime


@dataclass(frozen=True)
class Example:
    runtime: Runtime
    filename: str
    source: str
    expected_exit_code: int = 0
    expected_stdout_suffix: str = " sum=15"
    expected_stderr: str = ""


EXAMPLES = {
    "python": Example(
        runtime=RUNTIMES["python"],
        filename="main.py",
        source="""import platform

print(f"Python {platform.python_version()} sum={sum(range(1, 6))}")
""",
    ),
    "java": Example(
        runtime=RUNTIMES["java"],
        filename="Main.java",
        source="""import java.util.stream.IntStream;

class Main {
    public static void main(String[] args) {
        int sum = IntStream.rangeClosed(1, 5).sum();
        System.out.println("Java " + Runtime.version() + " sum=" + sum);
    }
}
""",
    ),
    "node": Example(
        runtime=RUNTIMES["node"],
        filename="main.js",
        source="""const sum = [1, 2, 3, 4, 5].reduce((total, n) => total + n, 0);
console.log(`Node.js ${process.version} sum=${sum}`);
""",
    ),
    "go": Example(
        runtime=RUNTIMES["go"],
        filename="main.go",
        source="""package main

import (
    "fmt"
    "runtime"
)

func main() {
    sum := 0
    for n := 1; n <= 5; n++ {
        sum += n
    }
    fmt.Printf("Go %s sum=%d\\n", runtime.Version(), sum)
}
""",
    ),
    "python-error": Example(
        runtime=RUNTIMES["python"],
        filename="fail.py",
        source="""from time import sleep

print("Starting the intentional failure example", flush=True)
sleep(2)
raise ValueError("intentional sandbox example failure")
""",
        expected_exit_code=1,
        expected_stdout_suffix="Starting the intentional failure example",
        expected_stderr="ValueError: intentional sandbox example failure",
    ),
}


async def run_example(example: Example, observer: SandboxObserver) -> int:
    image = example.runtime.pinned_image
    observer.record("sandbox_creating", image=image, memory_limit_mib=SANDBOX_MEMORY_MIB)
    sandbox = await start_sandbox(image)
    observer.sandbox_id = sandbox.id
    try:
        observer.record("sandbox_ready")
        print(f"[{observer.runtime}] Sandbox ready: {sandbox.id}", flush=True)
        path = f"/tmp/{example.filename}"
        await sandbox.files.write_files([WriteEntry(path=path, data=example.source, mode=644)])

        execution = await observer.run_command(sandbox, [*example.runtime.launcher, path])
        if execution["status"] != "completed":
            raise RuntimeError(f"execution {execution['status']}: {execution.get('request_error', '')}")
        stdout, stderr = execution["stdout"].strip(), execution["stderr"].strip()
        if execution["exit_code"] != example.expected_exit_code:
            raise RuntimeError(f"expected exit {example.expected_exit_code}, got {execution['exit_code']}")
        if not stdout.endswith(example.expected_stdout_suffix) or example.expected_stderr not in stderr:
            raise RuntimeError("program output did not match the example")
        return example.expected_exit_code
    finally:
        try:
            await sandbox.destroy()
        except SandboxException as error:
            observer.record("sandbox_cleanup_failed", error=str(error))
            raise
        else:
            observer.record("sandbox_destroyed")


async def main(runtimes: list[str], events: TextIO) -> int:
    exit_code = 0
    for name in runtimes:
        example = EXAMPLES[name]
        observer = SandboxObserver(name, events, SANDBOX_MEMORY_MIB)
        print(f"[{name}] {example.runtime.pinned_image}", flush=True)
        try:
            program_exit_code = await run_example(example, observer)
        except (SandboxException, RuntimeError) as error:
            observer.record(
                "run_finished", outcome="failed", error=str(error), error_type=type(error).__name__
            )
            print(f"[{name}] FAILED: {error}", file=sys.stderr)
            exit_code = 1
        else:
            outcome = "expected_failure" if program_exit_code else "passed"
            observer.record("run_finished", outcome=outcome, exit_code=program_exit_code)
            print(f"[{name}] {outcome.upper()} (program exit {program_exit_code})", flush=True)
    return exit_code


def cli() -> int:
    parser = argparse.ArgumentParser(description="Run sample programs in OpenSandbox.")
    parser.add_argument("--runtime", nargs="+", choices=EXAMPLES, default=list(EXAMPLES))
    parser.add_argument(
        "--events", type=Path, default=Path(EVENT_FILE), help="Path to the JSONL event log."
    )
    args = parser.parse_args()
    with args.events.open("a", encoding="utf-8") as events:
        print(f"Sandbox observations: {args.events.resolve()}", flush=True)
        return asyncio.run(main(args.runtime, events))
