import asyncio
import codecs
import sqlite3
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import AsyncIterator

from opensandbox.config import ConnectionConfig
from opensandbox.exceptions import SandboxException
from opensandbox.manager import SandboxManager
from opensandbox.models.filesystem import WriteEntry
from opensandbox.sandbox import Sandbox

from agent_platform.memory import Memory
from agent_platform.paths import EVENT_FILE, RUN_REPORT_DIR, resolve_workspace_path
from agent_platform.reporting.execution import summarize_run
from agent_platform.reporting.storage import write_json
from agent_platform.sandbox.execution import RUN_TIMEOUT_SECONDS, sandbox_error
from agent_platform.sandbox.lifecycle import (
    DEFAULT_SANDBOX_DIR,
    SANDBOX_MEMORY_MIB,
    SandboxRecords,
    sandbox_connection,
    save_sandbox_snapshot,
    start_sandbox,
)
from agent_platform.sandbox.observer import SandboxObserver
from agent_platform.sandbox.runtimes import RUNTIMES, runtime_for_path

REMOTE_DIR = PurePosixPath("/tmp")
OUTPUT_TAIL = 8192


class FileAgent:
    def __init__(self, workspace: Path, memory: Memory, sandbox_dir: Path = DEFAULT_SANDBOX_DIR) -> None:
        self.workspace = workspace
        self.memory = memory
        self.sandbox_dir = workspace / sandbox_dir
        self.server = ConnectionConfig().get_base_url().removesuffix("/v1")

    def local_path(self, value: str | None) -> Path:
        value = value or self.memory.get("active_file")
        if not value:
            raise ValueError("Provide a file path or select a file with inspect first.")
        return resolve_workspace_path(self.workspace, value)

    def remember_file(self, path: Path) -> str:
        relative_path = path.relative_to(self.workspace).as_posix()
        self.memory.remember(active_file=relative_path)
        return relative_path

    def inspect(self, path: Path) -> dict:
        with path.open("rb") as source:
            sample = source.read(4096)
        try:
            codecs.getincrementaldecoder("utf-8-sig")().decode(sample, final=False)
            kind = "binary" if b"\0" in sample else "text"
        except UnicodeDecodeError:
            kind = "binary"
        name = runtime_for_path(path)
        return {
            "file": self.remember_file(path),
            "kind": kind,
            "size_bytes": path.stat().st_size,
            "runtime": name,
            "image": RUNTIMES[name].image if name else None,
        }

    def read(self, path: Path) -> str:
        contents = path.read_text(encoding="utf-8-sig")
        self.remember_file(path)
        return contents

    def write(self, path: Path, contents: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8", newline="")
        self.remember_file(path)

    async def remember_sandbox(self, sandbox: Sandbox, records: SandboxRecords) -> dict:
        session = await save_sandbox_snapshot(sandbox, records)
        runtime = session["runtime"]
        facts = {"active_sandbox": session}
        if runtime:
            facts[f"sandbox:{runtime}"] = session
        self.memory.remember(**facts)
        return session

    def active_sandbox(self) -> dict:
        session = self.memory.get("active_sandbox")
        if not session or session["server"] != self.server:
            raise ValueError("Use start, run or attach to select a sandbox on this server.")
        return session

    @asynccontextmanager
    async def source_sandbox(self, path: Path) -> AsyncIterator[tuple[Sandbox, str, dict]]:
        if not path.is_file():
            raise FileNotFoundError(path)
        runtime = runtime_for_path(path)
        if not runtime:
            raise ValueError("Supported source files: .py, .java, .js, .mjs, .cjs and .go.")
        self.remember_file(path)
        records = SandboxRecords(self.sandbox_dir)
        previous = self.memory.get(f"sandbox:{runtime}")
        sandbox = None
        if previous and previous["server"] == self.server:
            try:
                sandbox = await Sandbox.connect(previous["id"], connection_config=sandbox_connection())
            except SandboxException as error:
                if not error.error.code.endswith("SANDBOX_NOT_FOUND"):
                    raise
        created = sandbox is None
        if sandbox is None:
            sandbox = await start_sandbox(RUNTIMES[runtime].pinned_image)
        async with sandbox:
            try:
                session = await self.remember_sandbox(sandbox, records)
            except (OSError, SandboxException, sqlite3.Error):
                if created:
                    with suppress(SandboxException):
                        await sandbox.kill()
                raise
            yield sandbox, runtime, session

    async def attach(self, sandbox_id: str) -> dict:
        records = SandboxRecords(self.sandbox_dir)
        async with await Sandbox.connect(sandbox_id, connection_config=sandbox_connection()) as sandbox:
            return await self.remember_sandbox(sandbox, records)

    async def stop(self) -> str:
        session = self.active_sandbox()
        sandbox_id = session["id"]
        async with await SandboxManager.create(connection_config=sandbox_connection()) as manager:
            try:
                await manager.kill_sandbox(sandbox_id)
            except SandboxException as error:
                if not error.error.code.endswith("SANDBOX_NOT_FOUND"):
                    raise
        facts = {"active_sandbox": None}
        key = f"sandbox:{session['runtime']}"
        if self.memory.get(key) == session:
            facts[key] = None
        self.memory.remember(**facts)
        return sandbox_id

    @staticmethod
    async def upload(sandbox: Sandbox, path: Path) -> str:
        remote = str(REMOTE_DIR / path.name)
        with path.open("rb") as source:
            await sandbox.files.write_file(remote, source, mode=644)
        return remote

    async def send(self, path: Path) -> str:
        session = self.active_sandbox()
        async with await Sandbox.connect(session["id"], connection_config=sandbox_connection()) as sandbox:
            remote = await self.upload(sandbox, path)
        self.remember_file(path)
        return remote

    async def receive(self, remote: str, local: Path) -> None:
        session = self.active_sandbox()
        if local.exists():
            raise FileExistsError(f"Destination already exists: {local}")
        async with await Sandbox.connect(session["id"], connection_config=sandbox_connection()) as sandbox:
            content = await sandbox.files.read_bytes(str(REMOTE_DIR / remote))
        local.parent.mkdir(parents=True, exist_ok=True)
        with local.open("xb") as destination:
            destination.write(content)
        self.remember_file(local)

    async def run(self, path: Path) -> int:
        _, exit_code = await self.run_with_report(path)
        return exit_code

    async def _execute_source(self, path: Path, source: bytes, observer: SandboxObserver, report: dict) -> None:
        runtime = observer.runtime
        phase = "sandbox"
        try:
            async with self.source_sandbox(path) as (sandbox, _, session):
                observer.sandbox_id = sandbox.id
                image = session["image"] or ""
                remote_dir = REMOTE_DIR / f"file-agent-{observer.run_id}"
                remote = str(remote_dir / path.name)
                argv = [*RUNTIMES[runtime].launcher, remote]
                report.update(sandbox_id=sandbox.id, sandbox_record=session["json_path"], image=image,
                              image_digest=image.partition("@")[2] or None, argv=argv)
                observer.record("sandbox_selected", image=image, file=report["file"])
                print(f"[{runtime}] Sandbox: {sandbox.id}", flush=True)
                print(f"[{runtime}] Sandbox JSON: {session['json_path']}", flush=True)
                phase = "upload"
                await sandbox.files.create_directories([WriteEntry(path=str(remote_dir))])
                await sandbox.files.write_file(remote, source, mode=644)
                phase = "execution"
                process = await observer.run_command(sandbox, argv, working_directory=str(REMOTE_DIR))
                report["process"] = process
                exit_code = process["exit_code"]
                if process["status"] == "completed":
                    report["status"] = "passed" if exit_code == 0 else "failed"
                else:
                    report["status"] = process["status"]
                print(f"[{runtime}] Program exit: {exit_code} | {report['status']}", flush=True)
        except (OSError, SandboxException, sqlite3.Error) as error:
            report.update(status="sandbox_error", error={"stage": phase, **sandbox_error(error)})
            print(f"[{runtime}] {error}", file=sys.stderr, flush=True)
        except asyncio.CancelledError:
            report.update(status="incomplete", error={"stage": phase, "type": "CancelledError"})
            raise

    async def run_with_report(self, path: Path) -> tuple[Path, int]:
        path = self.local_path(str(path))
        runtime = runtime_for_path(path)
        if not runtime:
            raise ValueError("Supported source files: .py, .java, .js, .mjs, .cjs and .go.")
        source = path.read_bytes()
        file = path.relative_to(self.workspace).as_posix()
        events_path = self.workspace / EVENT_FILE
        with events_path.open("a", encoding="utf-8") as events:
            observer = SandboxObserver(runtime, events, SANDBOX_MEMORY_MIB)
            report_path = self.workspace / RUN_REPORT_DIR / f"{observer.run_id}.json"
            report = {
                "run_id": observer.run_id, "created_at": datetime.now(timezone.utc).isoformat(),
                "file": file, "source": {"size": len(source), "sha256": sha256(source).hexdigest()},
                "runtime": runtime, "sandbox_id": None, "sandbox_lifecycle": "reusable",
                "timeout_seconds": RUN_TIMEOUT_SECONDS,
                "events_path": str(events_path), "status": "pending", "process": None,
                "ai_summary": {"status": "pending"},
            }
            write_json(report_path, report)
            observer.record("run_started", file=file, source_sha256=report["source"]["sha256"])
            try:
                await self._execute_source(path, source, observer, report)
            finally:
                observer.record("run_finished", outcome=report["status"], error=report.get("error"))
                write_json(report_path, report)

        process = report["process"] or {}
        exit_code = process.get("exit_code")
        last = {key: report[key] for key in ("run_id", "file", "runtime", "sandbox_id", "status")}
        last.update(exit_code=exit_code, stdout=process.get("stdout", "")[-OUTPUT_TAIL:],
                    stderr=process.get("stderr", "")[-OUTPUT_TAIL:])
        if error := report.get("error"):
            last["error"] = error.get("message", error["type"])
        self.memory.remember(last_run=last, last_run_report=str(report_path))
        print(f"[{runtime}] Evidence: {report_path}", flush=True)
        ai_summary = await summarize_run(report)
        report["ai_summary"] = ai_summary
        write_json(report_path, report)
        print(f"[DeepSeek] {ai_summary.get('summary') or ai_summary['error']}", flush=True)
        if report["status"] in {"passed", "failed"} and isinstance(exit_code, int) and 0 <= exit_code <= 255:
            return report_path, exit_code
        return report_path, 1
