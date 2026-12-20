import asyncio
import json
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from time import monotonic
from typing import TextIO
from uuid import uuid4

from opensandbox.exceptions import SandboxException
from opensandbox.models.execd import OutputMessage
from opensandbox.sandbox import Sandbox

from agent_platform.sandbox.execution import RUN_TIMEOUT_SECONDS, capture_command


class SandboxObserver:
    def __init__(self, runtime: str, events: TextIO, memory_limit_mib: int) -> None:
        self.runtime = runtime
        self.memory_limit_mib = memory_limit_mib
        self.sandbox_id: str | None = None
        self.run_id = str(uuid4())
        self.started_at = monotonic()
        self.events = events

    def record(self, event: str, **details: object) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "elapsed_ms": round((monotonic() - self.started_at) * 1000),
            "run_id": self.run_id,
            "runtime": self.runtime,
            "sandbox_id": self.sandbox_id,
            "event": event,
            **details,
        }
        self.events.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.events.flush()

    async def on_stdout(self, message: OutputMessage) -> None:
        self.record("stdout", text=message.text)
        print(f"[{self.runtime} stdout] {message.text.rstrip()}", flush=True)

    async def on_stderr(self, message: OutputMessage) -> None:
        self.record("stderr", text=message.text)
        print(f"[{self.runtime} stderr] {message.text.rstrip()}", file=sys.stderr, flush=True)

    async def sample_resources(self, sandbox: Sandbox) -> None:
        try:
            metrics = await asyncio.wait_for(sandbox.get_metrics(), timeout=2)
        except (SandboxException, asyncio.TimeoutError) as error:
            reason = str(error) or type(error).__name__
            self.record("resource_sample_failed", error=reason)
            print(f"[{self.runtime} metrics] Sample unavailable: {reason}", file=sys.stderr, flush=True)
            return

        if metrics.memory_total_in_mib != self.memory_limit_mib:
            self.record(
                "resource_sample_failed",
                error="reported memory does not match the sandbox limit",
                reported_memory_total_mib=metrics.memory_total_in_mib,
                expected_memory_limit_mib=self.memory_limit_mib,
            )
            print(
                f"[{self.runtime} metrics] Sample unavailable: reported memory "
                f"{metrics.memory_total_in_mib:.1f} MiB differs from the sandbox limit "
                f"of {self.memory_limit_mib} MiB",
                file=sys.stderr,
                flush=True,
            )
            return

        self.record("resource_sample", metrics=metrics.model_dump(mode="json"))
        print(
            f"[{self.runtime} metrics] CPU {metrics.cpu_used_percentage:.1f}% | "
            f"memory {metrics.memory_used_in_mib:.1f}/{metrics.memory_total_in_mib:.0f} MiB",
            flush=True,
        )

    async def monitor_resources(self, sandbox: Sandbox) -> None:
        while True:
            await asyncio.sleep(1)
            await self.sample_resources(sandbox)

    @asynccontextmanager
    async def monitoring(self, sandbox: Sandbox):
        await self.sample_resources(sandbox)
        monitor = asyncio.create_task(self.monitor_resources(sandbox))
        try:
            yield
        finally:
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor

    async def run_command(
        self, sandbox: Sandbox, argv: list[str], *, working_directory: str = "/tmp"
    ) -> dict:
        self.record("command_started", argv=argv, timeout_seconds=RUN_TIMEOUT_SECONDS)
        async with self.monitoring(sandbox):
            result = await capture_command(
                sandbox, argv, working_directory, RUN_TIMEOUT_SECONDS,
                on_stdout=self.on_stdout, on_stderr=self.on_stderr,
            )
        if error := result.get("request_error"):
            self.record("command_error", error=error["message"], duration_ms=result["duration_ms"])
        self.record("command_finished", execution_id=result["execution_id"], exit_code=result["exit_code"],
                    duration_ms=result["duration_ms"], status=result["status"])
        return result
