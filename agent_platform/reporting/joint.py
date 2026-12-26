"""Render joint results from saved facts, keeping model recommendations separate."""
from collections import Counter
from html import escape

from agent_platform.persistence.versions import publish


def cell(value):
    return escape(" ".join(str(value).split())).replace("|", "&#124;")


def publish_summary(directory, combined, app, *, refresh=None):
    for key in ("project", "run_id", "attempt"):
        if app.get(key) != combined.get(key):
            raise ValueError("联合报告与动态证据不属于同一次运行。")
    checks = app.get("checks", [])
    counts = Counter(item["status"] for item in checks)
    coverage = combined["coverage"]
    failed = len(combined["confirmed_failures"])
    static = combined["static"]
    lines = [
        f"# {cell(combined['project'])} 联合审查 · {combined['status']}", "",
        f"运行 {app['run_id']} · 第 {app['attempt']} 次 · 沙箱{'已回收' if combined['cleanup'] else '未确认回收'}",
        "", f"浏览器共 {len(checks)} 项，通过 {counts['passed']} 项，断言失败 {failed} 项，"
        f"未完成 {len(checks) - counts['passed'] - failed} 项。",
        f"必测 {coverage['required']} 项。静态审查覆盖 {static['files_reviewed']} 个文件，"
        f"记录 {static['findings']} 条待核实发现。", "",
        "| 证据 | 用例 | 范围 | 状态 |", "|---|---|---|---|",
    ]
    for item in checks:
        scope = {True: "必测", False: "补充"}.get(item.get("required"), "未知")
        key = item.get("evidence_id") or item.get("id")
        lines.append(f"| {cell(key)} | {cell(item.get('feature') or key)} | {scope} | {cell(item['status'])} |")
    for label, group in (("必测或执行缺口", "missing"), ("补充缺口", "optional_missing")):
        if coverage[group]:
            lines.extend(["", f"{label} · " + "、".join(map(cell, coverage[group]))])
    model = refresh if refresh is not None else combined["ai_summary"]
    generated = refresh is not None or model.get("status") == "generated"
    if model.get("summary"):
        title = "AI 概述" if generated else "程序摘要"
        lines.extend(["", f"## {title}", "", cell(model["summary"])])
    for label, key in (("AI 观察结果", "observations"), ("AI 修复与补验建议", "priorities"),
                       ("AI 提示的限制", "limitations")):
        if model.get(key):
            lines.extend(["", f"## {label}", ""] + [f"- {cell(s)}" for s in model[key]])
    links = (("交互回放", "review.html"), ("原始证据", "single/evidence.json"), ("静态审查", "static.json"),
             ("动态报告", "report.json"), ("动态摘要", "summary.md"), ("联合判定", "combined.json"))
    lines.extend(["", " · ".join(f"[{title}](./{path})" for title, path in links if (directory / path).is_file()), ""])
    mode = model.get("model", "fallback") if generated else "fallback"
    return publish(directory / "combined.md", "\n".join(lines), mode, protect_latest=refresh is not None)
