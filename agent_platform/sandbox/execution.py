import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from time import monotonic

from opensandbox.exceptions import SandboxException
from opensandbox.models.execd import ExecutionHandlers, OutputMessage, RunCommandOpts
from opensandbox.sandbox import Sandbox

LOG_LIMIT = 128 * 1024
RUN_TIMEOUT_SECONDS = 120
OutputHandler = Callable[[OutputMessage], Awaitable[None]]


def sandbox_error(error: Exception) -> dict:
    detail = getattr(error, "error", None)
    return {"type": type(error).__name__, "code": getattr(detail, "code", None),
            "message": str(error) or type(error).__name__}


async def _recover_terminal(sandbox: Sandbox, execution_id: str, deadline: float) -> dict:
    while True:
        try:
            status = await asyncio.wait_for(sandbox.commands.get_command_status(execution_id), timeout=5)
        except (SandboxException, asyncio.TimeoutError) as error:
            return {"status_error": sandbox_error(error)}
        if status.running is False:
            return {"exit_code": status.exit_code, "recovered_terminal": True, "status_detail": status.error}
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"status": "timeout"}
        await asyncio.sleep(min(0.5, remaining))


def _final_status(state: dict) -> str:
    error_type = state.get("process_error", {}).get("type", "").casefold()
    detail = (state.get("status_detail") or "").casefold()
    if "timeout" in error_type or "timed out" in detail or "deadline exceeded" in detail:
        return "timeout"
    return "completed" if state["exit_code"] is not None else state["status"]


async def capture_command(
    sandbox: Sandbox, argv: list[str], cwd: str, seconds: int, env: dict | None = None,
    *, on_stdout: OutputHandler | None = None, on_stderr: OutputHandler | None = None,
) -> dict:

    started = monotonic()
    stdout, stderr = bytearray(), bytearray()
    truncated = {"stdout": False, "stderr": False}
    state = {"argv": argv, "working_directory": cwd,
             "sandbox_id": sandbox.id, "execution_id": None, "timeout_seconds": seconds,
             "exit_code": None, "status": "incomplete", "logs_complete": False}

    def append(buffer, stream, message):
        chunk = message.text.encode("utf-8")
        truncated[stream] |= len(buffer) + len(chunk) > LOG_LIMIT
        buffer.extend(chunk[-LOG_LIMIT:])
        del buffer[:max(0, len(buffer) - LOG_LIMIT)]

    async def receive_stdout(message: OutputMessage) -> None:
        append(stdout, "stdout", message)
        if on_stdout is not None:
            await on_stdout(message)

    async def receive_stderr(message: OutputMessage) -> None:
        append(stderr, "stderr", message)
        if on_stderr is not None:
            await on_stderr(message)

    async def on_init(message):
        state["execution_id"] = message.id

    async def on_error(message):
        state["process_error"] = {"type": message.name, "message": message.value}

    deadline = started + seconds + 5
    try:
        execution = await asyncio.wait_for(sandbox.commands.run(
            argv, opts=RunCommandOpts(timeout=timedelta(seconds=seconds), working_directory=cwd, envs=env),
            handlers=ExecutionHandlers(on_init=on_init, on_stdout=receive_stdout, on_stderr=receive_stderr,
                                       on_error=on_error, skip_accumulation=True),
        ), timeout=seconds + 5)
        state.update(execution_id=execution.id or state["execution_id"], exit_code=execution.exit_code,
                     logs_complete=True)
        if execution.error is not None:
            await on_error(execution.error)
    except (SandboxException, asyncio.TimeoutError) as error:
        state["request_error"] = sandbox_error(error)
        execution_id = state["execution_id"]
        if execution_id:
            state.update(await _recover_terminal(sandbox, execution_id, deadline))
        if isinstance(error, asyncio.TimeoutError) and state["exit_code"] is None:
            state["status"] = "timeout"

    state.update(status=_final_status(state), duration_ms=round((monotonic() - started) * 1000),
                 stdout=stdout.decode("utf-8", errors="replace"), stderr=stderr.decode("utf-8", errors="replace"),
                 logs_truncated=truncated, log_retention="tail")
    return state
