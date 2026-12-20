"""Keep incremental review coverage separate from per-case regression findings."""

from agent_platform.reports.comparison import has_comparison_gap


def merge_push(report, scan):
    diff = scan.get("diff", {})
    static = scan["status"]
    dynamic = report["status"]
    report["stages"] = {"static": static, "dynamic": dynamic}
    report["incremental"] = {
        "base_sha": report["requested"]["base"], "head_sha": report["requested"]["head"],
        "event": scan.get("event"),
        "sha256": diff.get("sha256"), "changed_files": diff.get("changed_files", []),
        "referenced_files": diff.get("referenced_files", []), "queues": len(scan.get("groups", [])),
        "excluded": scan.get("excluded_count", 0), "findings": len(scan.get("comments", [])),
        "summary": scan.get("summary", {}), "error": scan.get("error"), "report": "static.json",
    }
    report["confirmed_failures"] = [
        item["id"] for item in report["results"]
        if item["status"] in {"regression_candidate", "failure_changed", "existing_failure"}]
    gaps = []
    if static not in {"skipped", "success", "completed_with_warnings"}:
        gaps.append("static")
    for label, side in report["sides"].items():
        if not side.get("sandbox_destroyed") or side["status"] not in {
            "passed", "assertion_failed", "needs_input", "incomplete", "execution_error"
        }:
            gaps.append(label)
    optional = []
    required = 0
    for row in report["results"]:
        must = any((row.get(side) or {}).get("required", True) for side in ("base", "head"))
        required += int(must)
        if has_comparison_gap(row):
            (gaps if must else optional).append(row["id"])
    if not required:
        gaps.append("plan")
    report["coverage"] = {"required": required, "missing": gaps, "optional_missing": optional}
    report["status"] = "inconclusive" if gaps else "failed" if report["confirmed_failures"] else "passed"
