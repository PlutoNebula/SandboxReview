"""Build a review scope from the current workspace and a unified patch."""

from pathlib import Path

from pathspec import GitIgnoreSpec

from agent_platform.static.diff import load_diff
from agent_platform.static.grouping import reference_groups
from agent_platform.static.references import references
from agent_platform.static.evidence import model_hunks
from agent_platform.static.impact.trace import analyze
from agent_platform.static.sources import (
    Source, discover_candidates, exclusion, ignore_rules, ignored, read_source, walk_files,
)


def _snapshot(root, paths, exclude, side, skipped):
    tree, excluded = {}, {}
    for path in paths:
        relative = path.relative_to(root)
        source, reason = read_source(path, relative, exclude)
        name = relative.as_posix()
        if source:
            tree[name] = source
        else:
            excluded[name] = reason
            if reason != "unsupported_extension":
                skipped.append({"side": side, "path": name, "reason": reason})
    return tree, excluded


def _allowed_old_path(root, target, old):
    path = root / old
    if not path.is_relative_to(target) or path.resolve() != path:
        return False
    rules = ()
    for parent in reversed(path.parents):
        if not parent.is_relative_to(root):
            continue
        if parent != root and ignored(parent, rules, directory=True):
            return False
        rules = ignore_rules(parent, rules)
    return not ignored(path, rules)


def diff_inventory(workspace: Path, target: Path, excludes: tuple[str, ...], diff_file: str | Path, comparison=None):
    info, changes = load_diff(workspace.resolve(), diff_file)
    comparison = comparison or {}
    skip, skipped = [], []
    root, files = discover_candidates(workspace, target, skip)
    skipped.extend(dict(item, side="head") for item in skip)
    exclude = GitIgnoreSpec.from_lines(excludes)
    head, denied = _snapshot(root, files if changes else [], exclude, "head", skipped)
    base_root = comparison.get("base_root")
    base, old_denied = {}, {}
    if base_root and changes:
        skip = []
        base, old_denied = _snapshot(base_root, walk_files(base_root, base_root, skip), exclude, "base", skipped)
        skipped.extend(dict(item, side="base") for item in skip)
    trees = {"base": base, "head": head}
    entries, sources, edges, diagnostics = {}, {}, [], []
    for name, change in sorted(changes.items()):
        old, new = change.old_path, name if change.status != "deleted" else None
        entry = entries[name] = {
            "path": name, "status": change.status, "old_path": old, "new_path": new,
            "base_path": old, "head_path": new, "source_side": "head" if new else "base",
            "changed_ranges": change.ranges(), "insertions": len(change.changed), "deletions": change.deletions,
            "verified": {"base": False, "head": False}, "will_review": False,
        }
        # Never retain raw lines for excluded inputs, even in the preview or a warning.
        reason = None
        old_empty = old_denied.get(old) == "empty" and not change.preimage
        new_empty = denied.get(new) == "empty" and not change.postimage
        if old:
            reason = exclusion(Path(old), exclude)
            if not base_root and not _allowed_old_path(root, target, old):
                reason = "ignored_missing_or_out_of_scope"
            if base_root and old not in base and not old_empty:
                reason = old_denied.get(old, "ignored_missing_or_out_of_scope")
        if new and new not in head and not (new_empty and old in base):
            reason = denied.get(new, "ignored_missing_or_out_of_scope")
        if not base_root and old and not new:
            reason = reason or "no_verified_source"
        if reason:
            entry["exclude_reason"] = reason
            if reason == "no_verified_source" and not exclusion(Path(old), exclude):
                entry.update(hunks=change.hunks, base_source="patch_unverified")
            continue
        if old and base_root:
            change.validate(base.get(old, Source(old, ())), "base")
            entry["verified"]["base"] = True
        if new:
            change.validate(head.get(new, Source(new, ())), "head")
            entry["verified"]["head"] = True
        entry.update(hunks=change.hunks, will_review=True)
        if new_empty:
            entry["source_side"] = "base"
        sources[name] = head[new] if new in head else base[old]

    changed = set(sources)
    impact = analyze(workspace, root, entries, trees, comparison, skipped)
    diagnostics.extend(impact["diagnostics"])
    info["unverified_base"] = [name for name, entry in entries.items()
                               if entry.get("base_path") and not entry["verified"]["base"]]
    diagnostics.extend({"stage": "index", **g} for g in impact["coverage_gaps"])

    def select(name, role="referenced"):
        if name not in entries and name in head:
            sources[name] = head[name]
            entries[name] = {"path": name, "status": role, "insertions": 0, "deletions": 0, "will_review": True,
                             "base_path": None, "head_path": name, "source_side": "head",
                             "verified": {"base": False, "head": True}}
        return name in sources

    available = set(head)
    for name in sorted(changed):
        if name not in head:
            continue
        try:
            links = references(head[name], changes[name].changed, available)
        except (SyntaxError, ValueError, RecursionError) as exc:
            diagnostics.append({"stage": "references", "path": name, "error": type(exc).__name__})
            continue
        shadowed = {tuple(pair) for pair in impact["template_locals"].get(name, [])}
        for edge in links:
            if shadowed:
                edge["lines"] = [n for n in edge["lines"] if (edge["symbol"], n) not in shadowed]
            if edge["lines"] and select(edge["target"]):
                edges.append(edge)
    renames = comparison.get("renames", {})
    for caller in impact["callers"]:
        name = caller["source"]
        if caller["side"] == "base" and name not in head:
            name = renames.get(name, name)
        target_name = caller["target"]
        if target_name not in sources:
            target_name = caller["origin"]
        if name != target_name and select(name, "caller") and target_name in sources:
            edges.append({"source": name, "target": target_name, "symbol": caller["symbol"],
                          "lines": [caller["line"]], "side": caller["side"], "kind": caller["kind"],
                          "depth": caller["depth"], "origin": caller["origin"], "chain": caller["chain"],
                          "caller": caller["snippet"], "migration": caller["migration"]})
    for old, new in renames.items():
        if old in sources and new in sources:
            edges.append({"source": new, "target": old, "symbol": "rename", "lines": [1], "kind": "rename"})
    groups = reference_groups(sources, edges, changed)
    for group in groups:
        for name in group["files"]:
            entries[name]["queue"] = group["index"]
    gaps = list(impact["coverage_gaps"])
    for entry in entries.values():
        if entry.get("exclude_reason") in {"file_too_large", "line_too_long", "not_utf8", "unreadable"}:
            gaps.append({"path": entry["path"], "reason": entry["exclude_reason"]})
        if entry.get("hunks"):
            _, omitted = model_hunks(entry["hunks"])
            if omitted:
                gaps.append({"path": entry["path"], "reason": "diff_budget", "omitted_lines": omitted})
    if any(stop["reason"] == "caller_budget" for stop in impact["stops"]):
        gaps.append({"reason": "caller_budget"})
    info.update(changed_files=sorted(changed), referenced_files=sorted(set(sources) - changed),
                references=edges, diagnostics=diagnostics, impact=impact, coverage_gaps=gaps, renames=renames,
                base_source="git" if base_root else "patch_unverified",
                base_sha=comparison.get("base"), head_sha=comparison.get("head"))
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
            blocks, omitted = model_hunks(file.get("hunks", []))
            scopes[file["path"]] = {k: file[k] for k in ("base_path", "head_path", "verified", "source_side")}
            scopes[file["path"]].update(role=file["status"], changed_ranges=file.get("changed_ranges", []),
                                        hunks=blocks, omitted_lines=omitted, links=[])
    for edge in report["diff"]["references"]:
        start, end = edge["source"], edge["target"]
        if "caller" in edge:
            scopes[start]["links"].append(edge)
            scopes[end]["links"].append(edge)
            continue
        line = edge["lines"][0]
        code = sources[start].lines
        # A changed argument may sit several lines below the call itself.
        first = next((n for n in range(line, max(0, line - 16), -1) if edge["symbol"] in code[n - 1]), line)
        last = min(edge["lines"][-1] + 1, line + 6)
        caller = "\n".join(text[:200] for text in code[first - 1:last])
        scopes[start]["links"].append(edge)
        scopes[end]["links"].append({**edge, "caller_start": first, "caller": caller[:1200]})
    # Propagate the actual edit to the callers, including a second hop whose
    # immediate callee was not edited. Keep the original file/side for quotes.
    for target, scope in scopes.items():
        origins = sorted({edge["origin"] for edge in scope["links"] if edge.get("origin") and edge["origin"] != target})
        scope["causes"] = [{"path": name, "hunks": model_hunks(scopes[name]["hunks"], 3000)[0]}
                           for name in origins[:3] if name in scopes]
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
        brief, omitted = model_hunks(scope["hunks"], max(200, limit // 2))
        limit //= 2
        excerpt = []
        for n in (anchors or [1])[:20]:
            n = min(n, len(source.lines))
            line = source.lines[n - 1][:min(400, max(0,limit))]
            excerpt.append([n, line])
            limit -= len(line) + 12
            if limit <= 0:
                break
        files.append({"path": path, "role": scope["role"], "preview": excerpt,
                      "source_side": scope["source_side"], "hunks": brief, "omitted_lines": omitted + scope["omitted_lines"],
                      "changed_ranges": scope["changed_ranges"][:30],
                      "links": [{**e, "lines": e["lines"][:8], "caller": e.get("caller", "")[:220]}
                                for e in scope["links"][:6] if e["source"] == path]})
    return files
