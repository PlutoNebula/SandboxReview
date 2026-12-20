"""Scoped scratch area. Only the controller owns the archived side and recovery record."""
import asyncio
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from opensandbox.manager import SandboxManager

from agent_platform.persistence.archive import verify
from agent_platform.reporting.storage import write_json
from agent_platform.sandbox.lifecycle import sandbox_connection


@contextmanager
def exclusive(path):
    """An OS lock is released automatically on process termination."""
    with path.open("a+b") as fp:
        fp.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class SideContext:
    def __init__(self, destination):
        self.destination = destination
        self.root = Path(tempfile.gettempdir()) / "local-agent-checks"
        self.token = uuid4().hex
        self.temp = self.root / self.token
        self.pending = self.temp / "recovery.json"
        self.files = self.temp / "evidence"
        self.delivered = False

    def record(self, sandbox_id):
        write_json(self.pending, {"sandbox_id": sandbox_id, "side": self.destination.name,
                                   "attempt": self.destination.parent.name,
                                   "run_id": self.destination.parent.parent.name})

    def deliver(self):
        if self.destination.exists():
            raise FileExistsError(self.destination)
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        staged = self.destination.with_name("." + self.token)
        try:
            shutil.copytree(self.files, staged, ignore=shutil.ignore_patterns("*.part"))
            evidence = json.loads((staged / "evidence.json").read_bytes())
            for name, record in evidence.get("artifacts", {}).items():
                if record.get("status") != "saved":
                    continue
                if Path(name).name != name or record["path"] != f"artifacts/{name}":
                    raise ValueError("非法附件名称。")
                verify(staged / record["path"], record)
            staged.rename(self.destination)
            self.delivered = True
        except (ValueError, OSError, KeyError) as exc:
            if staged.exists() and staged.resolve().parent == self.destination.parent.resolve():
                shutil.rmtree(staged, ignore_errors=True)
            raise OSError(f"交付未完成，暂存编号 {self.token}") from exc

    @contextmanager
    def active(self):
        self.temp.mkdir(parents=True)
        try:
            with exclusive(self.temp / "active"):
                write_json(self.temp / "owner.json", {"token": self.token, "run_id": self.destination.parent.parent.name,
                                                       "archive": str(self.destination.parents[3].resolve())})
                try:
                    yield self
                finally:
                    if self.delivered:
                        (self.temp / "owner.json").unlink(missing_ok=True)
        finally:
            if self.delivered and not self.pending.exists():
                clear_scratch(self.temp)


def clear_scratch(folder):
    root = (Path(tempfile.gettempdir()) / "local-agent-checks").resolve()
    if folder.resolve().parent == root and re.fullmatch(r"[a-f0-9]{32}", folder.name) and not folder.is_symlink():
        shutil.rmtree(folder, ignore_errors=True)


async def recover(archive=None):
    """Collect only abandoned executions. Never reuse their contents for a new check."""
    root = Path(tempfile.gettempdir()) / "local-agent-checks"
    if root.is_symlink() or not root.is_dir():
        return
    for folder in root.iterdir():
        marker = folder / "recovery.json"
        owner = folder / "owner.json"
        if not re.fullmatch(r"[a-f0-9]{32}", folder.name) or folder.resolve().parent != root.resolve():
            continue
        if not folder.is_dir() or any(p.is_symlink() for p in (folder, marker, owner, folder / "active")):
            continue
        if not marker.exists() and not owner.exists():
            continue
        try:
            with exclusive(folder / "active"):
                if owner.exists():
                    identity = json.loads(owner.read_bytes())
                    if identity.get("token") != folder.name or not archive or identity.get("archive") != str(archive.resolve()):
                        continue
                if marker.exists():
                    record = json.loads(marker.read_bytes())
                    async with await SandboxManager.create(sandbox_connection()) as manager:
                        try:
                            await asyncio.wait_for(manager.kill_sandbox(record["sandbox_id"]), 10)
                        except Exception as error:
                            if getattr(error, "status_code", None) != 404:
                                raise
                    marker.unlink(missing_ok=True)
                    print(f"[cleanup] 已确认中断任务 {record['run_id']} 的沙箱已回收")
                if owner.exists() and (folder / "evidence").is_dir():
                    if not archive:
                        continue
                    saved = archive / "recovered" / folder.name
                    shutil.copytree(folder / "evidence", saved, dirs_exist_ok=True, symlinks=True)
                    shutil.copyfile(owner, saved / "owner.json")
                    print(f"[cleanup] 已保留未交付证据 {saved}")
            clear_scratch(folder)
        except (OSError, ValueError, KeyError):
            continue
        except Exception as error:
            print(f"[cleanup] 待确认回收 · {type(error).__name__}")
