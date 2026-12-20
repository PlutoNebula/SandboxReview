import argparse
import asyncio
import json
import os
import re
import sys
from configparser import ConfigParser
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import keyring
from keyring.errors import KeyringError
from opensandbox.config import ConnectionConfig
from opensandbox.exceptions import SandboxException
from opensandbox.sandbox import Sandbox

from agent_platform.paths import DEFAULT_SANDBOX_DIR
from agent_platform.reporting.storage import staged_json
from agent_platform.sandbox.runtimes import RUNTIMES, runtime_for_image

SANDBOX_MEMORY_MIB = 2048
NUMBERED_RECORD = re.compile(r"sandbox_([0-9]+)\.json")
LOCAL_SANDBOX_KEYRING = "OpenSandbox Local Server"
LOCAL_SANDBOX_ACCOUNT = "localhost:8080"


class SandboxRecords:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.next_number = 1
        self.by_id: dict[str, Path] = {}

        for path in sorted(self.directory.glob("*.json")):
            numbered = NUMBERED_RECORD.fullmatch(path.name)
            if numbered:
                self.next_number = max(self.next_number, int(numbered[1]) + 1)
            if not path.is_file():
                continue
            try:
                snapshot = json.loads(path.read_text(encoding="utf-8-sig"))
            except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            sandbox_id = snapshot.get("id") if isinstance(snapshot, dict) else None
            if isinstance(sandbox_id, str) and (numbered or path.name == f"{quote(sandbox_id, safe='')}.json"):
                self.by_id[sandbox_id] = path

    def reserve_next(self) -> Path:
        while True:
            path = self.directory / f"sandbox_{self.next_number:04d}.json"
            self.next_number += 1
            try:
                with path.open("xb"):
                    pass
            except FileExistsError:
                continue
            return path

    def save(self, snapshot: dict) -> Path:
        sandbox_id = snapshot["id"]
        existing = self.by_id.get(sandbox_id)
        with staged_json(self.directory, snapshot) as temporary_path:
            destination = existing if existing is not None else self.reserve_next()
            try:
                temporary_path.replace(destination)
            except OSError:
                if existing is None:
                    destination.unlink(missing_ok=True)
                raise

        self.by_id[sandbox_id] = destination
        return destination


def sandbox_connection() -> ConnectionConfig:
    config = ConnectionConfig()
    configured_key = config.get_api_key()
    key = configured_key.strip()
    if key:
        return config if key == configured_key else config.model_copy(update={"api_key": key})

    # Match the address the SDK will actually call, including its /v1 normalization.
    try:
        endpoint = urlsplit(config.get_base_url())
        is_local_service = (
            endpoint.scheme == "http" and endpoint.hostname in {"localhost", "127.0.0.1"}
            and endpoint.port == 8080 and endpoint.path == "/v1"
            and endpoint.username is None and not endpoint.query and not endpoint.fragment
        )
    except ValueError:
        return config
    if not is_local_service:
        return config

    local_app_data = os.environ.get("LOCALAPPDATA")
    locations = [Path(local_app_data)] if local_app_data else []
    if os.name == "nt":
        locations.append(Path.home() / "AppData" / "Local")

    for location in dict.fromkeys(locations):
        settings = ConfigParser(interpolation=None)
        settings.read(location / "OpenSandbox" / "FileAgent" / "sandbox.toml", encoding="utf-8-sig")
        key = settings.get("server", "api_key", fallback="").strip('"\'')
        if key:
            return config.model_copy(update={"api_key": key})
    if os.name == "nt":
        with suppress(KeyringError):
            key = keyring.get_password(LOCAL_SANDBOX_KEYRING, LOCAL_SANDBOX_ACCOUNT)
            if key:
                return config.model_copy(update={"api_key": key})
    return config


async def start_sandbox(
    image: str = RUNTIMES["python"].pinned_image, *, timeout: timedelta = timedelta(minutes=10),
    request_timeout: timedelta | None = None,
) -> Sandbox:
    connection = sandbox_connection()
    if request_timeout is not None:
        connection = connection.model_copy(update={"request_timeout": request_timeout})
    return await Sandbox.create(
        image,
        timeout=timeout,
        resource={"cpu": "1", "memory": f"{SANDBOX_MEMORY_MIB}Mi"},
        connection_config=connection,
    )


async def save_sandbox_snapshot(sandbox: Sandbox, directory: Path | SandboxRecords) -> dict:
    records = directory if isinstance(directory, SandboxRecords) else SandboxRecords(directory)
    info = await sandbox.get_info()
    config = sandbox.connection_config
    image = info.image.image if info.image else None
    snapshot = {
        "id": sandbox.id,
        "server": config.get_base_url().removesuffix("/v1"),
        "image": image,
        "runtime": runtime_for_image(image) if image else None,
        "state": info.status.state,
        "created_at": info.created_at.isoformat(),
        "expires_at": info.expires_at.isoformat() if info.expires_at else None,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }

    destination = records.save(snapshot)
    return {**snapshot, "json_path": str(destination)}


async def create_sandbox(directory: Path = DEFAULT_SANDBOX_DIR) -> str:
    records = SandboxRecords(directory)
    async with await start_sandbox() as sandbox:
        try:
            await save_sandbox_snapshot(sandbox, records)
        except (OSError, SandboxException):
            with suppress(SandboxException):
                await sandbox.kill()
            raise
        return sandbox.id


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a Python sandbox and save its metadata as JSON.")
    parser.add_argument("--sandbox-dir", type=Path, default=DEFAULT_SANDBOX_DIR, help="Directory for sandbox JSON.")
    args = parser.parse_args()
    try:
        print(asyncio.run(create_sandbox(args.sandbox_dir)))
    except (OSError, SandboxException) as exc:
        print(f"创建沙箱失败：{exc}", file=sys.stderr)
        return 1
    return 0
