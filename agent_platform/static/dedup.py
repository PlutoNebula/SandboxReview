"""Merge only findings supported by a complete, valid partition."""
import re

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def deduplicate(comments: list[dict]) -> list[dict]:
    ordered = sorted(comments, key=lambda item: (SEVERITY_ORDER[item["severity"]],
                                                  item["end_line"] - item["start_line"], item["path"],
                                                  item["start_line"]))
    accepted = []
    by_issue: dict[tuple[str, str, str, str], list[dict]] = {}
    for item in ordered:
        title = re.sub(r"[\W_]+", "", item["title"].casefold())
        key = (item.get("side", "head"), item["path"], item["category"], title)
        group = by_issue.setdefault(key, [])
        if any(saved["start_line"] <= item["end_line"] and item["start_line"] <= saved["end_line"] for saved in group):
            continue
        group.append(item)
        accepted.append(item)
    return accepted


def apply_dedup_groups(comments: list[dict], groups: object) -> list[dict]:
    indexed = {f"c-{index}": item for index, item in enumerate(comments)}
    if not isinstance(groups, list):
        raise RuntimeError("去重结果缺少分组。")
    picked = set()
    merged = []
    for group in groups:
        members = group.get("members") if isinstance(group, dict) else None
        if not isinstance(members, list) or not members:
            raise RuntimeError("去重分组缺少成员。")
        records = []
        for member in members:
            if not isinstance(member, str) or member not in indexed or member in picked:
                raise RuntimeError("去重分组包含未知或重复的评论 ID。")
            records.append(indexed[member])
            picked.add(member)
        first, *others = records
        if others and all(item.get("side") == first.get("side") and (item["severity"], item["category"]) == (first["severity"], first["category"])
                          for item in others):
            merged.append({**first, "related_findings": others})
        else:
            merged.extend(records)
    if picked != indexed.keys():
        raise RuntimeError("去重分组缺少原始评论。")
    return merged
