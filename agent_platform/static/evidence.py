"""Diff evidence shared by queue planning, per-file review and citation checks."""

MAX_HUNKS = 40
MAX_EVIDENCE = 24000


def model_hunks(hunks, budget=MAX_EVIDENCE):
    """Prioritize actual changes, then context. Never split a cited line."""
    selected = [dict(h, lines=[]) for h in hunks[:MAX_HUNKS]]
    omitted = 0
    for context in (False, True):
        for i, hunk in enumerate(hunks):
            for row in hunk["lines"]:
                if (row["op"] == " ") != context:
                    continue
                size = len(row["text"]) + 90
                if i >= len(selected) or size > budget:
                    omitted += 1
                    continue
                selected[i]["lines"].append(row)
                budget -= size
    for hunk in selected:
        hunk["lines"].sort(key=lambda r: r["index"])
    return selected, omitted


def citation_data(scope, source, start, end):
    """Build per-request references. Never let a model supply unseen source text."""
    import hashlib

    catalog = {}

    def add(side, n, text):
        path = scope[side + "_path"]
        if not path or not n or not text.strip() or len(text) > 600:
            return None
        key = f"{side}:{path}:{n}:{text}"
        ref = f"{side[0]}{n}-" + hashlib.sha256(key.encode()).hexdigest()[:8]
        catalog[ref] = dict(side=side, path=path, start_line=n, end_line=n, evidence=text)
        return ref

    lines = [[n, text, add(scope["source_side"], n, text)] for n, text in source.numbered(start, end)]
    hunks = []
    for hunk in scope["hunks"]:
        rows = []
        for row in hunk["lines"]:
            refs = {side + "_ref": add(side, row[side], row["text"]) for side in ("base", "head") if row[side]}
            rows.append({**row, **refs})
        hunks.append({**hunk, "lines": rows})
    return catalog, lines, {**scope, "hunks": hunks}


def resolve_citation(item, catalog):
    if not isinstance(item, dict):
        return None, "invalid_comment"
    if "citation_id" not in item:
        return item, None  # Legacy clients quote literal lines.
    ref = item["citation_id"]
    if not isinstance(ref, str) or ref not in catalog:
        return None, "unknown_citation"
    record = catalog[ref]
    for k, v in record.items():
        if k in item and (type(item[k]) is not type(v) or item[k] != v):
            return None, "conflicting_" + k
    return {**item, **record}, None


def quote_error(item, scope, source, start, end):
    side = item.get("side")
    if side not in ("base", "head") or not scope.get(side + "_path"):
        return "missing_or_invalid_side"
    if item.get("path") != scope[side + "_path"]:
        return "missing_or_wrong_path"
    first, last = item.get("start_line"), item.get("end_line")
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= first + 30:
        return "invalid_range"
    text = item.get("evidence")
    if not isinstance(text, str) or not text.strip() or len(text) > 600:
        return "invalid_quote"
    if side == scope["source_side"] and start <= first <= last <= end:
        lines = source.lines[first-1:last]
    else:
        visible = {r[side]: r["text"] for h in scope["hunks"] for r in h["lines"] if r[side] is not None}
        if not all(n in visible for n in range(first, last + 1)):
            return "outside_shown_lines"
        lines = [visible[n] for n in range(first, last + 1)]
    if "\n".join(lines).strip() != text.replace("\r\n", "\n").strip():
        return "text_mismatch"
    return None


def validate_quote(item, scope, source, start, end):
    return quote_error(item, scope, source, start, end) is None
