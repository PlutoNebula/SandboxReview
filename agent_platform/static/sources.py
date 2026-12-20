import os
from dataclasses import dataclass
from pathlib import Path

from pathspec import GitIgnoreSpec

from agent_platform.projects.config import catalog

SOURCE_SUFFIXES = frozenset("""
    .py .pyi .java .kt .go .rs .c .cc .cpp .h .hpp .cs .swift .rb .php .lua
    .js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .html .css .scss .sql .sh .ps1
    .json .yaml .yml .toml .ini .xml .proto
""".split())
SOURCE_NAMES = {"dockerfile", "makefile", "gemfile", "rakefile"}
SKIP_DIRS = {
    ".git", ".sandboxreview", ".venv", "node_modules", "vendor", "__pycache__", "build", "dist",
    "reports", "review_reports", "browser_reports", "full_reports", "regression_reports", "sandbox_sessions",
}
SKIP_NAMES = {
    "settings.local.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock",
    "poetry.lock", "cargo.lock", "composer.lock", "credentials.json", "secrets.json",
}
MAX_FILE_BYTES = 128 * 1024
MAX_LINE_CHARS = 4000


@dataclass(frozen=True)
class Source:
    path: str
    lines: tuple[str, ...]

    def numbered(self, start: int, end: int) -> list[list]:
        return [[line, self.lines[line - 1]] for line in range(start, end + 1)]


def source_root(workspace: Path, directory: Path) -> Path:
    """Keep paths repository-relative without reading Git configuration or metadata."""
    for parent in (directory, *directory.parents):
        if not parent.is_relative_to(workspace):
            break
        if (parent / ".git").exists():
            # An explicitly selected local project can be ignored by the platform
            # repository. Start there so its own ignore rules still apply.
            if parent == workspace and directory != workspace and ignored(
                directory, ignore_rules(workspace, ()), directory=True
            ):
                roots = (p.root for p in catalog(workspace) if directory.is_relative_to(p.root))
                return max(roots, key=lambda path: len(path.parts), default=parent)
            return parent
    return directory


def ignored(path: Path, rules: tuple[tuple[Path, GitIgnoreSpec], ...], *, directory: bool = False) -> bool:
    for parent, spec in reversed(rules):
        name = path.relative_to(parent).as_posix()
        decision = spec.check_file(f"{name}/" if directory else name).include
        if decision is not None:
            return decision
    return False


def ignore_rules(parent: Path, rules: tuple[tuple[Path, GitIgnoreSpec], ...]) -> tuple[tuple[Path, GitIgnoreSpec], ...]:
    ignore_file = parent / ".gitignore"
    if ignore_file.resolve() == ignore_file and ignore_file.is_file():
        text = ignore_file.read_text(encoding="utf-8-sig", errors="replace")
        return (*rules, (parent, GitIgnoreSpec.from_lines(text.splitlines())))
    return rules


def walk_files(root: Path, target: Path, skipped=None) -> list[Path]:
    initial = ()
    for parent in reversed(target.parents):
        if parent.is_relative_to(root):
            initial = ignore_rules(parent, initial)
    inherited = {target: initial}
    files = []
    for directory, dirs, names in os.walk(target):
        parent = Path(directory)
        rules = ignore_rules(parent, inherited.pop(parent))
        original = set(dirs)
        dirs[:] = [name for name in dirs
                   if name.lower() not in SKIP_DIRS and (child := parent / name).resolve() == child
                   and not ignored(child, rules, directory=True)]
        if skipped is not None:
            for name in sorted(original - set(dirs)):
                skipped.append({"path": (parent / name).relative_to(root).as_posix(), "reason": "excluded_directory"})
            for name in sorted(names):
                if ignored(parent / name, rules):
                    skipped.append({"path": (parent / name).relative_to(root).as_posix(), "reason": "ignored"})
        for name in dirs:
            inherited[parent / name] = rules
        files.extend(parent / name for name in names if not ignored(parent / name, rules))
    return files


def exclusion(relative: Path, exclude: GitIgnoreSpec):
    name = relative.name.lower()
    if exclude.match_file(relative.as_posix()):
        return "user_exclude"
    if (any(part.lower() in SKIP_DIRS for part in relative.parts[:-1])
            or name in SKIP_NAMES or name == ".env" or name.startswith(".env.")
            or name.endswith(".min.js") or name.endswith(".min.css")):
        return "generated_or_config"
    if name in {"credentials.json", "secrets.json", "secrets.yaml", "secrets.yml", "sandbox.toml"} or name.startswith(("secrets.", "credentials.", ".env.")):
        return "sensitive"
    if relative.suffix.lower() not in SOURCE_SUFFIXES and name not in SOURCE_NAMES:
        return "unsupported_extension"
    return None


def read_source(path: Path, relative: Path, exclude: GitIgnoreSpec) -> tuple[Source | None, str | None]:
    if reason := exclusion(relative, exclude):
        return None, reason
    try:
        if path.resolve() != path or not path.is_file():
            return None, "not_regular_file"
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
    except (OSError, RuntimeError):
        return None, "unreadable"
    if len(data) > MAX_FILE_BYTES:
        return None, "file_too_large"
    if b"\0" in data:
        return None, "binary"
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        lines = tuple(text.removesuffix("\n").split("\n"))
    except UnicodeDecodeError:
        return None, "not_utf8"
    if any(len(line) > MAX_LINE_CHARS for line in lines):
        return None, "line_too_long"
    if not any(line.strip() for line in lines):
        return None, "empty"
    return Source(relative.as_posix(), lines), None


def discover_candidates(workspace: Path, target: Path, skipped=None) -> tuple[Path, list[Path]]:
    workspace = workspace.resolve()
    target = target.resolve()
    if not target.is_relative_to(workspace):
        raise ValueError("静态审查范围必须在工作区内。")
    if target.is_file():
        return source_root(workspace, target.parent), [target]
    if target.is_dir():
        root = source_root(workspace, target)
        return root, walk_files(root, target, skipped)
    raise FileNotFoundError(target)


def inventory(workspace: Path, target: Path, excludes: tuple[str, ...]) -> tuple[Path, dict, dict[str, Source]]:
    root, paths = discover_candidates(workspace, target)
    exclude = GitIgnoreSpec.from_lines(excludes)
    entries = []
    sources = {}
    for path in sorted(set(paths)):
        if not path.is_relative_to(root):
            continue
        relative = path.relative_to(root)
        source, reason = read_source(path, relative, exclude)
        entry = {"path": relative.as_posix(), "status": "scan", "insertions": len(source.lines) if source else 0,
                 "deletions": 0, "will_review": source is not None}
        if source:
            sources[source.path] = source
        else:
            entry["exclude_reason"] = reason
        entries.append(entry)
    preview = {"files": entries, "total_files": len(entries), "reviewable_count": len(sources),
               "excluded_count": len(entries) - len(sources), "total_deletions": 0,
               "total_insertions": sum(len(source.lines) for source in sources.values())}
    return root, preview, sources
