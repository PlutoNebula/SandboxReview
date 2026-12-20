"""Read a unified diff as data. Never apply it or execute Git in the workspace."""

import ast
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from agent_platform.static.sources import Source
from agent_platform.paths import resolve_workspace_path

MAX_DIFF_BYTES = 16 * 1024 * 1024
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def filename(value: str) -> str | None:
    value = value.split("\t", 1)[0]
    if value == "/dev/null":
        return None
    if value.startswith('"'):
        # Git core.quotePath represents UTF-8 bytes using octal escapes.
        if not re.fullmatch(r'"(?:\\.|[^"\\])*"', value):
            raise ValueError("diff 中的引号路径不完整。")
        try:
            # Keep literal UTF-8 alongside any escaped bytes in the same name.
            escaped = "".join(c if ord(c) < 128 else "".join(f"\\x{b:02x}" for b in c.encode()) for c in value)
            value = ast.literal_eval("b" + escaped).decode("utf-8")
        except (SyntaxError, ValueError) as error:
            raise ValueError("diff 文件名编码无效。") from error
    path = PureWindowsPath(value)
    if (not value or path.anchor or "\\" in value or ":" in value or any(ord(c) < 32 for c in value)
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("diff 文件包含不安全的路径。")
    return value


@dataclass
class Change:
    path: str
    status: str
    old_path: str | None
    changed: set[int] = field(default_factory=set)
    preimage: dict[int, str] = field(default_factory=dict)
    postimage: dict[int, str] = field(default_factory=dict)
    hunks: list[dict] = field(default_factory=list)
    deletions: int = 0

    def validate(self, source: Source, side="head") -> None:
        image, prefix = (self.preimage, "old") if side == "base" else (self.postimage, "new")
        if any(line > len(source.lines) or source.lines[line - 1] != text for line, text in image.items()) or any(
            h[prefix + "_start"] > len(source.lines) for h in self.hunks if not h[prefix + "_count"]
        ):
            raise ValueError(f"补丁与 {side} 源码不匹配，请重新生成差异文件 {source.path}")

    def ranges(self) -> list[list[int]]:
        result = []
        for line in sorted(self.changed):
            if result and result[-1][1] + 1 == line:
                result[-1][1] = line
            else:
                result.append([line, line])
        return result


def read_hunk(lines: list[str], index: int, change: Change) -> int:
    match = HUNK.match(lines[index])
    if not match:
        raise ValueError(f"无效的 diff 分块头，第 {index + 1} 行。")
    old, removed, new, added = (int(n) if n is not None else 1 for n in match.groups())
    if (not old and removed) or (not new and added):
        raise ValueError("diff 分块起始行无效。")
    rows = []
    change.hunks.append({"old_start": old, "old_count": removed, "new_start": new, "new_count": added,
                         "lines": rows})
    index += 1
    while removed or added:
        if index >= len(lines):
            raise ValueError("diff 分块被截断。")
        row = lines[index]
        index += 1
        if row.startswith("\\ "):
            continue
        if not row or row[0] not in " +-":
            raise ValueError(f"diff 内容不完整，第 {index} 行。")
        op = row[0]
        text = row[1:]
        rows.append({"index": len(rows), "op": op, "base": old if op != "+" else None, "head": new if op != "-" else None,
                     "text": text})
        if op != "+":
            if old in change.preimage:
                raise ValueError("diff 的旧版分块重叠。")
            change.preimage[old] = text.removeprefix("\ufeff") if old == 1 else text
            old += 1
            removed -= 1
        if op == "-":
            change.deletions += 1
        else:
            if new in change.postimage:
                raise ValueError("diff 的新版分块重叠。")
            change.postimage[new] = text.removeprefix("\ufeff") if new == 1 else text
            if op == "+":
                change.changed.add(new)
            new += 1
            added -= 1
        if min(removed, added) < 0:
            raise ValueError("diff 分块行数不匹配。")
    return index


def parse_diff(text: str) -> dict[str, Change]:
    lines = text.replace("\r\n", "\n").split("\n")
    changes = {}
    current = None
    index = 0
    metadata = False
    while index < len(lines):
        row = lines[index]
        if row.startswith("diff --git "):
            current = None
        elif row.startswith(("Binary files ", "GIT binary patch", "rename to ", "copy to ", "new mode ",
                             "new file mode ", "deleted file mode ")):
            metadata = True
        elif row.startswith("--- "):
            if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
                raise ValueError("diff 缺少 +++ 文件头。")
            old, new = filename(row[4:]), filename(lines[index + 1][4:])
            if (old is None or old.startswith("a/")) and (new is None or new.startswith("b/")):
                old, new = old and old[2:], new and new[2:]
            path = new or old
            if not path or path in changes:
                raise ValueError("diff 文件路径无效或重复。")
            status = "deleted" if not new else "added" if not old else "renamed" if old != new else "modified"
            changes[path] = current = Change(path, status, old)
            index += 1
        elif row.startswith("@@"):
            if current is None:
                raise ValueError("diff 分块缺少文件头。")
            index = read_hunk(lines, index, current)
            continue
        elif row.startswith(("+", "-")) and row != "-- ":
            raise ValueError(f"diff 第 {index + 1} 行不属于任何分块。")
        index += 1
    if any(not c.hunks for c in changes.values()) or (text.strip() and not changes and not metadata):
        raise ValueError("请提供含 ---、+++ 和 @@ 的统一格式 diff。")
    return changes


def load_diff(workspace: Path, name: str | Path) -> tuple[dict, dict[str, Change]]:
    path = resolve_workspace_path(workspace, str(name))
    if not path.is_file():
        raise ValueError("diff 必须是工作区内已有的文件。")
    with path.open("rb") as stream:
        data = stream.read(MAX_DIFF_BYTES + 1)
    if len(data) > MAX_DIFF_BYTES:
        raise ValueError("diff 文件超过 16 MiB。")
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = data.decode(encoding)
    return {"path": path.relative_to(workspace).as_posix(), "sha256": hashlib.sha256(data).hexdigest()}, parse_diff(text)
