import gzip
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path

IGNORED = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "reports", "dist", "build"}
LOCKS = {"uv.lock", "pyproject.toml", "requirements.txt", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock"}
MAX_SOURCE = 128 * 1024 * 1024


def git(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60, env=os.environ.copy())
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout


def commit_at(root: Path, revision: str) -> str:
    if revision != "HEAD" and not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", revision):
        raise ValueError("Use a complete Git commit SHA.")
    if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve() != root:
        raise ValueError("The configured source path must be the Git repository root.")
    return git(root, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()


def tree_archive(root: Path) -> bytes:
    if not root.is_dir():
        raise FileNotFoundError(root)
    result = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=result, mode="w") as archive:
        for directory, folders, files in os.walk(root):
            parent = Path(directory)
            folders[:] = sorted(name for name in folders if name not in IGNORED and not name.startswith(".")
                                and not (parent / name).is_symlink())
            for name in sorted(files):
                path = parent / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                total += path.stat().st_size
                if total > MAX_SOURCE:
                    raise ValueError("Source archive exceeds 128 MiB.")
                archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
    return gzip.compress(result.getvalue(), mtime=0)


def source_archive(root: Path, revision: str | None) -> bytes:
    return git(root, "archive", "--format=tar.gz", revision) if revision else tree_archive(root)


def dependency_identity(payload: bytes, hash_bytes) -> dict:
    locks = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as source:
        for item in source:
            if not (item.isfile() or item.isdir()):
                raise ValueError(f"Source archive contains an unsupported member: {item.name}")
            total += item.size
            if total > MAX_SOURCE:
                raise ValueError("Source archive exceeds 128 MiB.")
            if item.isfile() and Path(item.name).name in LOCKS:
                with source.extractfile(item) as lock:
                    locks[item.name] = hash_bytes(lock.read())
    return locks
