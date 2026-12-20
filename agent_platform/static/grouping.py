from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

from agent_platform.llm.client import MODEL

BATCH_STRATEGIES = ("by-language", "by-directory", "none")


@dataclass(frozen=True)
class ScanOptions:
    batch: str = "by-language"
    batch_size: int = 50
    concurrency: int = 8
    model: str = MODEL
    diff_file: str | Path | None = None

    def __post_init__(self) -> None:
        if self.batch not in BATCH_STRATEGIES:
            raise ValueError("未知的静态审查分组策略。")
        if self.batch_size < 0 or self.concurrency < 1:
            raise ValueError("--batch-size 需要非负整数，--concurrency 需要正整数。")
        if not self.model.strip():
            raise ValueError("--model 需要提供 DeepSeek 模型名称。")
        if self.diff_file is not None and not str(self.diff_file).strip():
            raise ValueError("需要指定 diff 文件路径。")


def group_sources(sources: Iterable[str], options: ScanOptions) -> list[dict]:
    buckets: dict[str, list[str]] = {}
    for name in sorted(sources):
        path = PurePosixPath(name)
        match options.batch:
            case "by-language":
                key = path.suffix.lower() or "<no-ext>"
            case "by-directory":
                key = path.parts[0] if len(path.parts) > 1 else "<root>"
            case _:
                key = name
        buckets.setdefault(key, []).append(name)

    groups = []
    for key, files in sorted(buckets.items()):
        size = options.batch_size or len(files)
        for offset in range(0, len(files), size):
            groups.append({"index": len(groups) + 1, "key": key, "files": files[offset:offset + size]})
    return groups


def reference_groups(sources: Iterable[str], edges: list[dict], changed: set[str]) -> list[dict]:
    """A connected component is one indivisible review queue, including shared imports."""
    adjacent = {path: set() for path in sources}
    for edge in edges:
        a, b = edge["source"], edge["target"]
        adjacent[a].add(b)
        adjacent[b].add(a)
    groups, seen = [], set()
    for seed in sorted(changed):
        if seed in seen:
            continue
        stack, members = [seed], set()
        while stack:
            path = stack.pop()
            if path not in members:
                members.add(path)
                stack.extend(adjacent[path] - members)
        seen.update(members)
        groups.append({"index": len(groups) + 1, "key": seed,
                       "files": sorted(members & changed) + sorted(members - changed)})
    return groups
