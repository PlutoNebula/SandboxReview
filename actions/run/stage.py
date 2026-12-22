#!/usr/bin/env python3
"""Resolve commits and stage a consumer repository for the reusable Action."""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath


SHA = re.compile(r"^[0-9a-f]{40}$")
PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def error(message: str, code: int = 2) -> int:
    print(f"::error title=SandboxReview staging::{message}")
    return code


def git(root: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=check,
        capture_output=True,
        timeout=120,
    )


def has_commit(root: Path, revision: str) -> bool:
    return git(root, "cat-file", "-e", f"{revision}^{{commit}}", check=False).returncode == 0


def load_event() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not Path(path).is_file():
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def first(*values: object) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def resolve_revisions(event: dict) -> tuple[str, str, str]:
    name = os.environ.get("GITHUB_EVENT_NAME", "")
    base = os.environ.get("BASE_SHA_INPUT", "").strip()
    head = os.environ.get("HEAD_SHA_INPUT", "").strip()
    if name == "pull_request":
        pull = event.get("pull_request") or {}
        base = first(base, (pull.get("base") or {}).get("sha"))
        head = first(head, (pull.get("head") or {}).get("sha"))
    elif name == "push":
        base = first(base, event.get("before"))
        head = first(head, event.get("after"), os.environ.get("GITHUB_SHA"))
    head = first(head, os.environ.get("GITHUB_SHA"))
    base = first(base, head)
    if base and set(base) == {"0"}:
        base = head
    base, head = base.lower(), head.lower()
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("base-sha and head-sha must be full 40-character hexadecimal commit SHAs")
    config_ref = first(os.environ.get("CONFIG_REF_INPUT"), base).lower()
    if not SHA.fullmatch(config_ref):
        raise ValueError("config-ref must be a full 40-character hexadecimal commit SHA")
    return base, head, config_ref


def validate_config_dir(value: str) -> str:
    cleaned = value.strip().strip("/")
    if not cleaned:
        raise ValueError("config-dir must identify a directory in the repository")
    path = PurePosixPath(cleaned)
    if path.is_absolute() or ".." in path.parts or any(part in {".", ""} for part in path.parts):
        raise ValueError("config-dir must be a simple repository-relative path")
    return path.as_posix()


def extract_config(payload: bytes, config_dir: str, project_dir: Path) -> None:
    prefix = config_dir.rstrip("/") + "/"
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        members: list[tarfile.TarInfo] = []
        for member in archive.getmembers():
            name = member.name
            if name == config_dir.rstrip("/"):
                continue
            if not name.startswith(prefix):
                raise ValueError(f"Unexpected archive member outside {config_dir}: {name}")
            relative = name[len(prefix):]
            path = PurePosixPath(relative)
            if not relative or path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Unsafe config archive member: {name}")
            member.name = relative
            members.append(member)
        try:
            archive.extractall(project_dir, members=members, filter="data")
        except TypeError:  # Python < 3.12
            archive.extractall(project_dir, members=members)


def append_lines(name: str, values: dict[str, str]) -> None:
    path = os.environ.get(name)
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"Refusing to write a multi-line value for {key}")
            handle.write(f"{key}={value}\n")


def main() -> int:
    project_id = os.environ.get("SBR_PROJECT_ID", "").strip()
    if not PROJECT_ID.fullmatch(project_id):
        return error("project-id must match [a-z0-9][a-z0-9_-]{0,63}")
    try:
        config_dir = validate_config_dir(os.environ.get("SBR_CONFIG_DIR", ".sandboxreview"))
    except ValueError as exc:
        return error(str(exc))

    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    work = Path(os.environ["SBR_WORK"]).resolve()
    if work == workspace or workspace in work.parents:
        return error("The staging workspace must be outside the consumer checkout")

    try:
        top = Path(git(workspace, "rev-parse", "--show-toplevel").stdout.decode().strip()).resolve()
    except (OSError, subprocess.SubprocessError) as exc:
        return error(f"Unable to read the consumer Git checkout: {exc}")
    if top != workspace:
        return error("The consumer repository must be checked out at GITHUB_WORKSPACE root")

    try:
        base, head, config_ref = resolve_revisions(load_event())
    except ValueError as exc:
        return error(str(exc))

    for label, revision in (("base-sha", base), ("head-sha", head), ("config-ref", config_ref)):
        if not has_commit(workspace, revision):
            return error(
                f"{label} {revision} is not available in the checkout. "
                "Use actions/checkout with fetch-depth: 0 and make sure the commit is reachable."
            )
    generated_value = os.environ.get("SBR_GENERATED_CONFIG", "").strip()
    generated_path: Path | None = None
    if generated_value:
        try:
            generated_relative = validate_config_dir(generated_value)
        except ValueError as exc:
            return error(f"generated-config: {exc}")
        generated_path = (workspace / generated_relative).resolve()
        if workspace not in generated_path.parents:
            return error("generated-config must stay inside the repository checkout")
        if not (generated_path / "project.json").is_file():
            return error("generated-config directory does not contain project.json")
    manifest = f"{config_ref}:{config_dir}/project.json"
    if not generated_value and git(workspace, "cat-file", "-e", manifest, check=False).returncode != 0:
        # Bootstrap convenience for a push/manual run that introduces .sandboxreview for
        # the first time. Pull requests must wait for the config to be merged first.
        name = os.environ.get("GITHUB_EVENT_NAME", "")
        head_manifest = f"{head}:{config_dir}/project.json"
        if (
            name != "pull_request"
            and config_ref == base
            and head != base
            and git(workspace, "cat-file", "-e", head_manifest, check=False).returncode == 0
        ):
            print(
                f"Config is absent at base {base}; bootstrapping with config from head {head}. "
                "Later runs will use the trusted base config."
            )
            config_ref = head
        else:
            return error(
                f"{config_ref}:{config_dir}/project.json does not exist in the trusted config ref. "
                "For pull requests, merge .sandboxreview and the starter workflow first. "
                "For a manual run, set config-ref or use a base commit that contains the config."
            )

    project_dir = work / "projects" / project_id
    repo_dir = project_dir / "repository"
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)

    try:
        if generated_path is not None:
            shutil.copytree(generated_path, project_dir, dirs_exist_ok=True)
            print(f"Using AI-generated config from {generated_path} (Base had no trusted config).")
        else:
            payload = git(workspace, "archive", config_ref, "--", config_dir).stdout
            extract_config(payload, config_dir, project_dir)
        repo_dir.mkdir()
        shutil.copytree(workspace, repo_dir, symlinks=True, dirs_exist_ok=True)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        return error(f"Unable to stage the consumer repository or trusted config: {exc}")

    config_path = project_dir / "project.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return error(f"Trusted project.json cannot be read: {exc}")
    if config.get("id") != project_id:
        return error(f"project-id '{project_id}' does not match project.json id '{config.get('id')}'")
    suite = config.get("suite")
    if not isinstance(suite, str) or not suite:
        return error(
            "v0.1 of the reusable Action requires a fixed suite in project.json. "
            "Add tests and a suite path (for example tests/browser.json)."
        )
    suite_path = PurePosixPath(suite)
    if suite_path.is_absolute() or ".." in suite_path.parts or not (project_dir / suite_path).is_file():
        return error(f"project.json suite '{suite}' was not found in the trusted config")

    # The consumer config should not need to know SandboxReview's local project layout.
    # Point the staged copy at the checkout we just made inside the isolated workspace.
    config["repository"] = f"projects/{project_id}/repository"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    values = {
        "SBR_PROJECT_ID": project_id,
        "SBR_BASE_SHA": base,
        "SBR_HEAD_SHA": head,
        "SBR_CONFIG_REF": config_ref,
        "SBR_PROJECT_DIR": str(project_dir),
        "SBR_CONFIG_SOURCE": "generated" if generated_path is not None else "repository",
    }
    (work / "stage.env").write_text(
        "".join(f"{key}={shlex.quote(value)}\n" for key, value in values.items()),
        encoding="utf-8",
    )
    append_lines("GITHUB_ENV", values)
    append_lines(
        "GITHUB_OUTPUT",
        {"base-sha": base, "head-sha": head, "config-ref": config_ref, "project-dir": str(project_dir)},
    )
    print(f"Staged project '{project_id}': base={base} head={head} config-ref={config_ref}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
