"""Immutable Markdown siblings keep relative evidence links valid across versions."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from agent_platform.reports.storage import write_json


def _atomic(path, content):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def history(latest: Path):
    index = latest.with_suffix(".versions.json")
    return json.loads(index.read_bytes()) if index.is_file() else []


def publish(latest: Path, text: str, mode: str, *, protect_latest=False):
    """Serialize short file commits only. No locks are held during model calls."""
    db = latest.parent / ".publish.sqlite3"
    with closing(sqlite3.connect(db, timeout=15)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        entries = history(latest)
        if protect_latest and latest.exists() and mode == "fallback":
            raise RuntimeError("未生成有效的 AI 摘要，已保留上一版。")

        def append(data, model):
            number = len(entries) + 1
            version = latest.with_name(f"{latest.stem}.v{number:04d}.md")
            while version.exists():
                number += 1
                version = latest.with_name(f"{latest.stem}.v{number:04d}.md")
            _atomic(version, data)
            entries.append({"version": number, "file": version.name, "mode": model, "fallback": model == "fallback",
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "sha256": sha256(data).hexdigest()})
            return version

        if latest.exists() and not entries:
            append(latest.read_bytes(), "legacy")
        payload = text.encode("utf-8")
        version = append(payload, mode)
        index = latest.with_suffix(".versions.json")
        previous = index.read_bytes() if index.exists() else None
        try:
            write_json(index, entries)
            _atomic(latest, payload)
        except OSError:
            if previous is None:
                index.unlink(missing_ok=True)
            else:
                _atomic(index, previous)
            version.unlink(missing_ok=True)
            raise
        return version


def version_path(latest: Path, number: int):
    for entry in history(latest):
        if entry["version"] == number:
            path = latest.with_name(f"{latest.stem}.v{number:04d}.md")
            if path.is_symlink() or sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError("摘要校验失败。")
            return path
    raise FileNotFoundError(number)
