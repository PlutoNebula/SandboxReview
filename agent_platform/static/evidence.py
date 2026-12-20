"""Diff evidence shared by queue planning, per-file review and citation checks."""

MAX_HUNKS = 40
MAX_EVIDENCE = 12000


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


def validate_quote(item, scope, source, start, end):
    """Only accept locations actually shown in this version of this request."""
    side = item.get("side")
    if side not in ("base", "head") or not scope.get(side + "_path"):
        return False
    if item.get("path") != scope[side + "_path"]:
        return False
    first, last = item.get("start_line"), item.get("end_line")
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= first + 30:
        return False
    text = item.get("evidence")
    if not isinstance(text, str) or not text.strip() or len(text) > 600:
        return False
    if side == scope["source_side"] and start <= first <= last <= end:
        lines = source.lines[first-1:last]
    else:
        visible = {r[side]: r["text"] for h in scope["hunks"] for r in h["lines"] if r[side] is not None}
        if not all(n in visible for n in range(first, last + 1)):
            return False
        lines = [visible[n] for n in range(first, last + 1)]
    return "\n".join(lines).strip() == text.replace("\r\n", "\n").strip()
