"""Compare independent reviews without treating different suites as a regression."""

import json
from collections import Counter
from html import escape
from pathlib import Path

from agent_platform.reporting.replay import TEMPLATE, replay_payload, render_replay


def _stats(data):
    cases = data["cases"]
    app_calls = (data.get("application") or {}).get("calls", [])
    verified = [s["actual"] for s in data["steps"] if s.get("actual", {}).get("judge")]
    return {
        "run": data["run"]["run_id"], "cases": len(cases),
        "states": dict(Counter(c["status"] for c in cases)),
        "files": data["static"]["files_reviewed"], "comments": len(data["comments"]),
        "frames": len(data["pages"]), "decisions": sum(s["action"] not in {"plan", "observe"} for s in data["steps"]),
        "recovery_cases": len({s["case"] for s in data["steps"] if s.get("recovery")}),
        "checks": len(verified), "app_calls": sum(bool(c.get("delivered")) for c in app_calls),
        "tools": [tool for c in app_calls for tool in c.get("tools", [])],
        "titles": [{"title": c["title"], "status": c["status"], "sequence": c.get("sequence_status")} for c in cases],
    }


def write_comparison(previous: tuple, current: tuple, observations: list[str], *, retrospective=None,
                     recovery_example=None) -> Path:
    """Use the platform's own template for both sides. Never execute stored report HTML."""
    left, right = (replay_payload(*run) for run in (previous, current))
    if left["run"]["project"] != right["run"]["project"]:
        raise ValueError("Expected reviews of the same project")
    previous_cases = {row["id"]: row for row in left["cases"]}
    shared = []
    for case in right["cases"]:
        prior = previous_cases.get(case["id"])
        if prior and all(prior.get(key) == case.get(key) for key in
                         ("goal", "interaction", "outcome", "proof", "expected", "responses")):
            shared.append({"id": case["id"], "title": case["title"], "old": prior["status"], "new": case["status"]})
    summary = {"project": right["run"]["name"], "old": _stats(left), "new": _stats(right), "shared": shared,
               "same_source": bool(left["execution"].get("source_sha256")) and
               left["execution"]["source_sha256"] == right["execution"].get("source_sha256"),
               "same_plan": bool(left["execution"].get("test_sha256")) and
               left["execution"]["test_sha256"] == right["execution"].get("test_sha256"),
               "observations": observations}
    if retrospective:
        if retrospective["source_run"] != summary["old"]["run"]:
            raise ValueError("Retrospective does not belong to the old review")
        summary["retrospective"] = [
            {k: row[k] for k in ("title", "original", "goal", "before", "frame", "judge")}
            for row in retrospective["rows"]
        ]
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    html = TEMPLATE.with_name("review_diff.html").read_text(encoding="utf-8")
    clip = []
    if recovery_example:
        run, case_id = recovery_example
        data = replay_payload(*run)
        if (data["run"]["project"] != right["run"]["project"] or
                data["execution"]["source_sha256"] != right["execution"]["source_sha256"]):
            raise ValueError("Recovery clip must come from the same project and source")
        for step in data["steps"]:
            if step["case"] != case_id:
                continue
            page = data["pages"][step["frame"]]
            actual = step.get("actual", {})
            result = actual.get("confirmation") or actual.get("judge") or {}
            clip.append({"frame": step["frame"], "src": page["src"], "action": step["action"],
                         "note": step.get("note") or step.get("error", ""), "size": page.get("viewport"),
                         "observation": result.get("observation"), "run": data["run"]["run_id"]})
    html = html.replace("@@CLIP@@", json.dumps(clip, ensure_ascii=False).replace("<", r"\u003c"))
    html = html.replace("@@STATS@@", text.replace("<", r"\u003c"))
    html = html.replace("@@OLD@@", escape(render_replay(left))).replace("@@NEW@@", escape(render_replay(right)))
    path = current[0] / "comparison.html"
    path.with_suffix(".json").write_text(text, encoding="utf-8")
    path.write_text(html, encoding="utf-8")
    return path
