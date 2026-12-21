"""Locate changed definitions and walk only resolved incoming call sites."""
from collections import deque
import sqlite3

from agent_platform.static.impact.cache import database, index_files, save_snapshot
from agent_platform.static.impact.graph import Graph
from agent_platform.projects.config import ImpactPolicy


def owner(graph, path, line):
    defs = graph.parsed.get(path, {}).get("definitions", ())
    candidates = [d for d in defs if d["line"] <= line <= d["end"]]
    if not candidates:
        return "<component>" if path.endswith((".vue", ".svelte")) else "<module>"
    return min(candidates, key=lambda d: (d["end"] - d["line"], -len(d["symbol"])))["symbol"]


def seeds(entries, graphs, renames, policy):
    for key, entry in entries.items():
        if not entry["will_review"]:
            continue
        old = entry.get("base_path")
        new = entry.get("head_path")
        symbols = set()
        for h in entry["hunks"]:
            for row in h["lines"]:
                for side, path in (("base", old), ("head", new)):
                    if not row[side] or not path or path not in graphs[side].parsed:
                        continue
                    name = owner(graphs[side], path, row[side])
                    row[side + "_symbol"] = name
                    if row["op"] != " ":
                        symbols.add(name)
        if not old and entry["status"] == "added" and key in renames.values():
            continue
        if old in renames:
            new = renames[old]
        for symbol in sorted(symbols):
            before = graphs["base"].defs.get((old, symbol), ())
            after = graphs["head"].defs.get((new, symbol), ())
            risks = []
            if old in renames:
                risks.append("rename")
            if old and (not new or (before and not after)):
                risks.append("deletion")
            if len(before) == len(after) == 1:
                for field in ("signature", "returns", "exported"):
                    if before[0][field] != after[0][field]:
                        risks.append(field)
            if any(sum(r["op"] == "-" and r.get("base_symbol") == symbol for r in h["lines"]) >
                   sum(r["op"] == "+" and r.get("head_symbol") == symbol for r in h["lines"])
                   for h in entry["hunks"]):
                risks.append("removed_lines")
            risk_depth = 2 if risks else 1
            yield {"path": key, "base": old, "head": new, "symbol": symbol, "risks": risks,
                   "depth": min(policy.max_depth, risk_depth), "requested_depth": risk_depth}


def migration(edge, head, renames, deleted):
    source = renames.get(edge["source"], edge["source"])
    if source not in head.sources:
        return "caller_deleted" if source in deleted else "unknown"
    parsed = head.parsed.get(source)
    if not parsed or any(g.get("reason") == "syntax_error" for g in parsed["gaps"]):
        return "unknown"
    expected = renames.get(edge["target"], edge["target"])
    candidates = [e for e in head.by_caller[source] if e["owner"] == edge["owner"]
                  and e["kind"] == edge["kind"]]
    if any(e["target"] == expected and e["symbol"] == edge["symbol"] for e in candidates):
        return "migrated" if expected != edge["target"] else "unchanged"
    if any(c["name"] == edge["binding"] and c["owner"] == edge["owner"] for c in parsed["calls"]):
        if any(e["binding"] == edge["binding"] for e in candidates):
            return "migrated"
        return "still_referencing"
    if any(e["target"] == expected for e in candidates):
        return "migrated"
    return "reference_removed"


def trace(entries, graphs, renames, policy):
    changes = list(seeds(entries, graphs, renames, policy))
    affected, stops, seen = [], [], set()
    head = graphs["head"]
    deleted = {p for p, entry in entries.items() if entry["status"] == "deleted"}
    for change in changes:
        cap = change["depth"]
        for side in ("head", "base"):
            graph = graphs[side]
            start = change[side], change["symbol"]
            if not start[0] or start[1] == "<module>":
                continue
            queue = deque([(start, [], {start})])
            expanded = set()
            while queue:
                (path, name), trail, ancestors = queue.popleft()
                if (path, name) in expanded:
                    continue
                expanded.add((path, name))
                for edge in graph.reverse.get((path, name), ()):
                    caller = edge["source"], edge["owner"]
                    stop = {"path": caller[0], "line": edge["line"], "side": side,
                            "origin": change["path"], "depth": len(trail)}
                    if caller in ancestors:
                        stops.append(dict(stop, reason="cycle"))
                        continue
                    if len(trail) >= cap:
                        reason = "max_depth" if cap < change["requested_depth"] else "risk_depth"
                        stops.append(dict(stop, reason=reason))
                        continue
                    state = migration(edge, head, renames, deleted) if side == "base" else "current"
                    chain = [*trail, f"{caller[0]}:{edge['line']}"]
                    ident = (change["path"], change["symbol"], caller, edge["line"], path, name, edge["kind"])
                    if ident not in seen or state not in {"current", "unchanged"}:
                        if len(affected) >= policy.max_callers:
                            stops.append(dict(stop, reason="caller_budget"))
                            return changes, affected, stops
                        seen.add(ident)
                        lines = graph.sources[caller[0]].lines
                        n = edge["line"]
                        affected.append({**edge, "origin": change["path"], "root_symbol": change["symbol"],
                                         "reason": change["risks"] or ["direct_call"], "depth": len(chain),
                                         "chain": chain, "migration": state,
                                         "snippet": "\n".join(lines[max(0,n-2):n+1])[:800]})
                    if caller[1] and edge["kind"] == "call":
                        queue.append((caller, chain, ancestors | {caller}))
    return changes, affected, stops


def analyze(workspace, root, entries, trees, comparison, skipped):
    policy = comparison.get("policy") or ImpactPolicy()
    graphs, stats, diagnostics = {}, {}, []
    cache = comparison.get("cache", workspace)
    repository = comparison.get("repository", root)
    renames = comparison.get("renames", {})

    def build(db):
        for side in ("base", "head"):
            parsed, keys, stats[side] = index_files(db, trees[side])
            graph = graphs[side] = Graph(parsed, trees[side], side)
            if trees[side]:
                save_snapshot(db, repository, comparison.get(side, "working_tree"), keys, graph.edges)

    try:
        with database(cache) as db:
            build(db)
    except (OSError, sqlite3.DatabaseError) as err:
        from contextlib import closing
        from agent_platform.static.impact.cache import connect
        diagnostics.append({"stage": "cache", "reason": type(err).__name__})
        with closing(connect(None)) as db:
            build(db)

    changes, affected, stops = trace(entries, graphs, renames, policy)
    for side, graph in graphs.items():
        changed = {(change[side], change["symbol"]) for change in changes}
        for target, symbol, path, line in graph.uncertain:
            if (target, symbol) in changed:
                graph.gaps.append({"reason": "ambiguous_instance", "path": path, "line": line,
                                   "side": side, "target": target, "symbol": symbol})
    shadowed = {path: data["shadowed"] for path, data in graphs["head"].parsed.items()
                if path in entries and data.get("shadowed")}
    return {"template_locals": shadowed, "policy": policy.model_dump(), "cache": stats, "changes": changes, "callers": affected,
            "stops": stops, "excluded": skipped, "diagnostics": diagnostics,
            "clues": [e for g in graphs.values() for e in g.clues],
            "coverage_gaps": [e for g in graphs.values() for e in g.gaps],
            "edges": [e for g in graphs.values() for e in g.edges]}
