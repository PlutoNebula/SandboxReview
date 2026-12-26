"""File inventory for an immutable attempt, independent of its versioned summaries."""
import json
from hashlib import sha256
from pathlib import Path

from agent_platform.reporting.storage import write_json


def acceptance_reports(path: Path, report: dict) -> dict[str, Path]:
    """Expose the same archive roles to the CLI and task API for single and dual runs."""
    files = {"json": path, "markdown": path.with_name("summary.md"),
             "manifest": path.with_name("manifest.json")}
    if "incremental" in report:
        files["static"] = path.with_name("static.json")
    if report.get("replay"):
        files["replay"] = path.with_name(report["replay"])
    return {role: file for role, file in files.items() if file.is_file()}


def fingerprint(path):
    digest = sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return {"size": path.stat().st_size, "sha256": digest.hexdigest()}


def verify(path, record):
    if path.is_symlink() or not path.is_file() or any(record.get(k) != v for k, v in fingerprint(path).items()):
        raise ValueError(f"文件缺失或校验不一致 {path.name}")


def inventory(root: Path, report):
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if len(rel.parts) == 1 and path.name not in ("report.json", "combined.json", "static.json", "review.html"):
            continue
        if len(rel.parts) > 1 and rel.parts[0] not in report["sides"]:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("归档路径越界。")
        files.append({"path": rel.as_posix(), "kind": path.suffix[1:], **fingerprint(path)})
    meta = {key: report[key] for key in ("project", "run_id", "attempt")}
    write_json(root / "manifest.json", {**meta, "files": files})


def validate(root, report):
    index = root / "manifest.json"
    if not index.exists():  # pre-migration reports
        return
    manifest = json.loads(index.read_bytes())
    if any(manifest[k] != report.get(k) for k in ("project", "run_id", "attempt")):
        raise ValueError("报告与归档清单不匹配。")
    for record in manifest["files"]:
        path = root / record["path"]
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("非法归档文件。")
        verify(path, record)
