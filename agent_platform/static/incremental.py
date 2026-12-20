"""Build a review scope from the current workspace and a unified patch."""

from pathlib import Path

from pathspec import GitIgnoreSpec

from agent_platform.static.diff import load_diff
from agent_platform.static.grouping import reference_groups
from agent_platform.static.references import references
from agent_platform.static.sources import Source, discover_candidates, read_source


def diff_inventory(workspace: Path, target: Path, excludes: tuple[str, ...], diff_file: str | Path):
    info, changes = load_diff(workspace.resolve(), diff_file)
    root, files = discover_candidates(workspace, target)
    # Index names only. No source is opened until a change or reference selects it.
    candidates = {p.relative_to(root).as_posix(): p for p in files}
    exclude = GitIgnoreSpec.from_lines(excludes)
    entries, sources, edges, diagnostics = {}, {}, [], []

    def select(name: str) -> None:
        if name in entries:
            return
        change = changes.get(name)
        entry = entries[name] = {
            "path": name, "status": change.status if change else "referenced",
            "insertions": len(change.changed) if change else 0, "deletions": change.deletions if change else 0,
            "will_review": False,
        }
        if change:
            entry.update(old_path=change.old_path, changed_ranges=change.ranges(), hunks=change.hunks)
        if change and change.status == "deleted":
            entry["exclude_reason"] = "deleted"
        elif name not in candidates:
            entry["exclude_reason"] = "ignored_missing_or_out_of_scope"
        else:
            path = candidates[name]
            source, reason = read_source(path, path.relative_to(root), exclude)
            if source:
                if change:
                    change.validate(source)
                sources[name] = source
                entry["will_review"] = True
            else:
                entry["exclude_reason"] = reason

    for name in sorted(changes):
        select(name)
    changed = set(sources)
    available = set(candidates)
    for name in sorted(changed):
        try:
            links = references(sources[name], changes[name].changed, available)
        except (SyntaxError, ValueError, RecursionError) as exc:
            diagnostics.append({"stage": "references", "path": name, "error": type(exc).__name__})
            continue
        for edge in links:
            select(edge["target"])
            if edge["target"] in sources:
                edges.append(edge)
    groups = reference_groups(sources, edges, changed)
    for group in groups:
        for name in group["files"]:
            entries[name]["queue"] = group["index"]
    info.update(changed_files=sorted(changed), referenced_files=sorted(set(sources) - changed),
                references=edges, diagnostics=diagnostics)
    preview = {"diff": info, "files": list(entries.values()), "total_files": len(entries),
               "reviewable_count": len(sources), "excluded_count": len(entries) - len(sources),
               "total_deletions": sum(c.deletions for c in changes.values()),
               "total_insertions": sum(len(c.changed) for c in changes.values())}
    return root, preview, sources, groups


def review_scopes(report: dict, sources: dict[str, Source]) -> dict[str, dict]:
    """Send each reviewer the post-change anchors and only its direct neighbours."""
    if "diff" not in report:
        return {}
    scopes = {}
    for file in report["files"]:
        if file["will_review"]:
            scopes[file["path"]] = {"role": file["status"], "changed_ranges": file.get("changed_ranges", []),
                                    "hunks": file.get("hunks", []), "links": []}
    for edge in report["diff"]["references"]:
        start, end = edge["source"], edge["target"]
        line = edge["lines"][0]
        code = sources[start].lines
        # A changed argument may sit several lines below the call itself.
        first = next((n for n in range(line, max(0, line - 16), -1) if edge["symbol"] in code[n - 1]), line)
        last = min(edge["lines"][-1] + 1, line + 6)
        caller = "\n".join(text[:200] for text in code[first - 1:last])
        scopes[start]["links"].append(edge)
        scopes[end]["links"].append({**edge, "caller_start": first, "caller": caller[:1200]})
    return scopes


def group_preview(paths, scopes, sources, budget=14000):
    """One bounded overview for the whole queue. Full chunks are reviewed separately."""
    files = []
    for path in paths:
        scope = scopes[path]
        source = sources[path]
        anchors = [start for start, _ in scope["changed_ranges"]]
        if not anchors:
            anchors = [max(1, h["new_start"]) for h in scope["hunks"]]
        if not anchors:
            symbols = {edge["symbol"] for edge in scope["links"]}
            anchors = [n for n, text in enumerate(source.lines, 1)
                       if any(symbol in text for symbol in symbols)]
        limit = budget // len(paths)
        excerpt = []
        for n in (anchors or [1])[:20]:
            line = source.lines[n - 1][:min(400, limit)]
            excerpt.append([n, line])
            limit -= len(line) + 12
            if limit <= 0:
                break
        files.append({"path": path, "role": scope["role"], "preview": excerpt,
                      "changed_ranges": scope["changed_ranges"][:30],
                      "links": [{**e, "lines": e["lines"][:8]} for e in scope["links"][:10] if e["source"] == path]})
    return files
