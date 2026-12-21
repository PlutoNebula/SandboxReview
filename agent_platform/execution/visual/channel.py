"""One live Playwright process per sandbox, one idempotent exchange per frame."""

import asyncio
import base64
import json
from pathlib import Path
from time import monotonic

from opensandbox.exceptions import SandboxException
from opensandbox.models.execd import RunCommandOpts

from agent_platform.execution.artifacts import canonical, digest
from agent_platform.execution.services import StageError
from agent_platform.llm.vision import clean, sanitize
from agent_platform.reporting.storage import write_json

ROOT = "/tmp/acceptance"
DRIVER = Path(__file__).with_name("driver.py")
MAX_REPLY = 2 * 1024 * 1024


class Channel:
    def __init__(self, sandbox, directory, evidence):
        self.sandbox = sandbox
        self.directory = directory / "artifacts"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.evidence = evidence
        self.seq = 0
        self.process = {}
        self.report = {"cases": [], "environment": {}}

    async def start(self, config, probe, output):
        files = self.sandbox.files
        settings = {"browser_url": config.browser_url, "services": [s.ready for s in config.services]}
        await files.write_file(f"{ROOT}/driver.py", probe)
        await files.write_file(f"{ROOT}/settings.json", canonical(settings))
        await files.write_file(f"{ROOT}/response.json", b'{"seq":0}')
        argv = ["python3", f"{ROOT}/driver.py", ROOT, output]
        self.started = monotonic()
        execution = await self.sandbox.commands.run(argv, opts=RunCommandOpts(background=True, working_directory=ROOT))
        if not execution.id:
            raise StageError("execution_error", "Playwright 未返回执行 ID。")
        self.process = self.evidence["processes"]["playwright"] = {
            "execution_id": execution.id, "argv": argv, "status": "running", "exit_code": None,
            "timeout_seconds": config.test_seconds,
        }

    def record(self, name, data):
        self.evidence["artifacts"][name] = {
            "status": "saved", "path": f"artifacts/{name}", "size": len(data), "sha256": digest(data),
        }

    def persist(self):
        path = self.directory / "browser.json"
        write_json(path, self.report)
        self.record(path.name, path.read_bytes())

    async def send(self, request):
        self.seq += 1
        await self.sandbox.files.write_file(f"{ROOT}/request.json", canonical({"seq": self.seq, **request}))

    async def read_reply(self):
        # A transport failure may happen after a click has already reached the app.
        # Retry only the read of the same response, never resubmit the action.
        for attempt in range(1, 4):
            try:
                data = await self.sandbox.files.read_bytes(f"{ROOT}/response.json", range_header=f"bytes=0-{MAX_REPLY}")
                if len(data) > MAX_REPLY:
                    raise StageError("execution_error", "浏览器帧超出容量限制。")
                return json.loads(data)
            except (SandboxException, OSError, json.JSONDecodeError) as error:
                self.evidence.setdefault("diagnostics", []).append({
                    "phase": "frame_read", "seq": self.seq, "attempt": attempt, "error": type(error).__name__})
                if attempt == 3:
                    raise
                await asyncio.sleep(.15 * attempt)

    async def exchange(self, request):
        await self.send(request)
        for i in range(100):
            await asyncio.sleep(.16)
            reply = await self.read_reply()
            if reply["seq"] == self.seq:
                if reply.get("fatal") or reply.get("capture_error"):
                    self.evidence.setdefault("diagnostics", []).append({
                        "phase": "frame", "seq": self.seq, "error": reply.get("capture_error") or reply["fatal"],
                        "requests": sanitize(reply.get("requests", []))})
                    raise StageError("execution_error", "浏览器无法取得有效页面或截图。")
                return reply
            if i % 10 == 9:
                state = await self.sandbox.commands.get_command_status(self.process["execution_id"])
                if not state.running:
                    raise StageError("execution_error", "Playwright 进程提前退出。")
        raise StageError("timeout", "浏览器帧等待超时，未重放可能已执行的操作。")

    async def observe(self, request):
        reply = await self.exchange(request)
        jpeg = base64.b64decode(reply["jpeg"], validate=True)
        if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
            raise StageError("execution_error", "浏览器没有返回完整的 JPEG 帧。")
        self.report["environment"] = reply["environment"]
        name = f"frame-{self.seq:04d}.jpg"
        (self.directory / name).write_bytes(jpeg)
        self.record(name, jpeg)
        state = sanitize(reply["state"])
        for event in state.get("requests", []):
            event["observed_frame"] = name
        return {**state, "frame": name}, jpeg

    async def close(self):
        if not self.process:
            return
        self.process.update(status="incomplete")
        try:
            await self.send({"action": "stop"})
            execution_id = self.process["execution_id"]
            for _ in range(15):
                await asyncio.sleep(.2)
                state = await self.sandbox.commands.get_command_status(execution_id)
                if not state.running:
                    self.process.update(exit_code=state.exit_code, status="completed")
                    break
            if not self.evidence.get("verification_used"):
                logs = await self.sandbox.commands.get_background_command_logs(execution_id)
                self.process.update(log=clean(logs.content[-4000:]), log_stream="combined",
                                    logs_truncated=len(logs.content) > 4000)
        except (SandboxException, OSError):
            self.evidence["diagnostics"].append({"phase": "browser_shutdown", "error": "无法确认浏览器进程已结束"})
        finally:
            self.process["duration_ms"] = round((monotonic() - self.started) * 1000)
