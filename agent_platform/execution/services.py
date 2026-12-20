import asyncio

from opensandbox.models.execd import RunCommandOpts

from agent_platform.sandbox.execution import LOG_LIMIT, capture_command, sandbox_error

READY_COMMAND = """import sys, time, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
deadline = time.monotonic() + int(sys.argv[2])
while time.monotonic() < deadline:
    try:
        with opener.open(sys.argv[1], timeout=2) as response:
            if 200 <= response.status < 300:
                sys.exit(0)
    except OSError as error:
        last_error = error
    time.sleep(.25)
sys.exit(str(last_error))
"""


class StageError(RuntimeError):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


async def command(sandbox, records, label, argv, cwd, seconds, env=None, failure="setup_error"):
    print(f"[sandbox] {label}", flush=True)
    process = records[label] = await capture_command(sandbox, argv, cwd, seconds, env)
    if process["status"] != "completed" or process["exit_code"] != 0:
        state = process["status"]
        raise StageError(failure if state == "completed" else state, f"{label}: {state}, exit {process['exit_code']}")
    return process


async def observe(sandbox, evidence, label, argv, cwd, seconds, env=None):
    try:
        await command(sandbox, evidence["processes"], label, argv, cwd, seconds, env)
    except StageError as error:
        evidence["diagnostics"].append({"phase": label, "error": sandbox_error(error)})


async def launch(sandbox, services, root, env, evidence):
    for service in services:
        cwd = f"{root}/{service.cwd}"
        process = await sandbox.commands.run(service.argv, opts=RunCommandOpts(
            background=True, working_directory=cwd, envs=env))
        if not process.id:
            raise StageError("startup_error", f"Missing execution ID for {service.id}")
        evidence["services"][service.id] = {"execution_id": process.id, "argv": service.argv, "cwd": cwd}
    for service in services:
        await command(sandbox, evidence["processes"], f"ready-{service.id}",
                      ["python3", "-c", READY_COMMAND, service.ready, str(service.seconds)], root,
                      service.seconds + 3, failure="startup_error")


async def service_logs(sandbox, services):
    for record in services.values():
        execution_id = record["execution_id"]
        try:
            state = await asyncio.wait_for(sandbox.commands.get_command_status(execution_id), 5)
            log = await asyncio.wait_for(sandbox.commands.get_background_command_logs(execution_id), 5)
            content = log.content.encode()
            record.update(exit_code=state.exit_code, running=state.running, error=state.error,
                          log=content[-LOG_LIMIT:].decode(errors="replace"), logs_truncated=len(content) > LOG_LIMIT,
                          log_stream="combined", logs_complete=not state.running)
        except Exception as error:
            record["diagnostics_error"] = sandbox_error(error)
