import codecs
import json
from pathlib import Path

from agent_platform.dynamic.manifests import validate_spec
from agent_platform.reporting.kinds import report_type
from agent_platform.static.grouping import ScanOptions, group_sources
from agent_platform.static.sources import discover_candidates

SAMPLE_SIZE = 8192
STRUCTURED_SUFFIXES = {".json", ".md", ".txt", ".csv", ".yaml", ".yml", ".toml", ".xml", ".log"}


def _sample_encoding(sample: bytes) -> str:
    if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    return "utf-8-sig" if sample.startswith(codecs.BOM_UTF8) else "utf-8"


def _json_kind(path: Path, encoding: str, sample: str, complete: bool) -> str:
    try:
        data = json.loads(sample if complete else path.read_text(encoding=encoding))
    except (OSError, ValueError):
        return "json"
    if detected := report_type(data):
        return detected
    if isinstance(data, dict) and "checkpoints" in data:
        try:
            validate_spec(data)
        except ValueError:
            return "json"
        return "shop_spec"
    return "json"


def text_info(path: Path) -> dict | None:
    try:
        if path.resolve() != path or not path.is_file():
            return None
        size = path.stat().st_size
        with path.open("rb") as stream:
            sample = stream.read(SAMPLE_SIZE)
    except (OSError, RuntimeError):
        return None
    encoding = _sample_encoding(sample)
    complete = len(sample) >= size
    try:
        decoder = codecs.getincrementaldecoder(encoding)
        text = decoder().decode(sample, final=complete)
    except UnicodeDecodeError:
        return None
    if any(ord(char) < 32 and char not in "\t\r\n\f" for char in text):
        return None
    suffix = path.suffix.lower()
    kind = suffix[1:] if suffix in STRUCTURED_SUFFIXES else "text"
    if suffix == ".json" and size <= 4 * 1024 * 1024:
        kind = _json_kind(path, encoding, text, complete)
    return {"kind": kind, "encoding": encoding, "size_bytes": size}


def classify_files(workspace: Path, path: Path, options: ScanOptions) -> dict:
    root, candidates = discover_candidates(workspace, path)
    text_files = []
    skipped = 0
    for candidate in sorted(set(candidates)):
        if not candidate.is_relative_to(root):
            continue
        relative = candidate.relative_to(root).as_posix()
        if info := text_info(candidate):
            text_files.append({"path": relative, **info})
        else:
            skipped += 1
    return {
        "root": str(root), "target": path.relative_to(workspace).as_posix(),
        "batch": {"strategy": options.batch, "size": options.batch_size},
        "groups": group_sources((entry["path"] for entry in text_files), options),
        "text_files": text_files, "skipped_files": skipped,
    }
