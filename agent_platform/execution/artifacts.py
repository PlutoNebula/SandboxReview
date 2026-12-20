import json
from hashlib import sha256
from pathlib import Path

from opensandbox.exceptions import SandboxException

from agent_platform.sandbox.execution import sandbox_error

ARTIFACT_LIMIT = 24 * 1024 * 1024


def digest(value: bytes) -> str:
    return sha256(value).hexdigest()


def canonical(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


async def download(sandbox, remote: str, local: Path, names: list[str], records: dict) -> None:
    local.mkdir(parents=True, exist_ok=True)
    for name in dict.fromkeys(names):
        path = f"{remote}/{name}"
        record = records[name] = {"status": "missing"}
        try:
            metadata = (await sandbox.files.get_file_info([path])).get(path)
            if metadata is None:
                continue
            size = metadata.size
            if size is None or size > ARTIFACT_LIMIT:
                record.update(status="size_unavailable" if size is None else "too_large", size=size)
                continue
            data = await sandbox.files.read_bytes(path, range_header=f"bytes=0-{size - 1}") if size else b""
            if len(data) != size:
                record.update(status="incomplete", size=len(data), expected_size=size)
                continue
            destination = local / name
            staged = destination.with_name(f"{name}.part")
            staged.write_bytes(data)
            staged.replace(destination)
            record.update(status="saved", path=f"artifacts/{name}", size=size, sha256=digest(data))
        except (SandboxException, OSError) as error:
            code = str(getattr(getattr(error, "error", None), "code", "")).upper()
            record.update(status="missing" if "NOT_FOUND" in code else "download_error", error=sandbox_error(error))
