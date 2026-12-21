"""Keep incremental review coverage separate from per-case regression findings."""

from agent_platform.projects.config import GatePolicy
from agent_platform.reporting.gate import apply_gate


def merge_push(report, scan, policy=None):
    diff = scan.get("diff", {})
    static = scan["status"]
    dynamic = report["status"]
    report["stages"] = {"static": static, "dynamic": dynamic}
    impact = diff.get("impact", {})
    audit = scan.get("reconciliation", {})
    report["incremental"] = {
        "base_sha": report["requested"]["base"], "head_sha": report["requested"]["head"],
        "event": scan.get("event"), "coverage_gaps": diff.get("coverage_gaps", []),
        "sha256": diff.get("sha256"), "changed_files": diff.get("changed_files", []),
        "referenced_files": diff.get("referenced_files", []), "queues": len(scan.get("groups", [])),
        "excluded": scan.get("excluded_count", 0), "raw_findings": len(scan.get("comments", [])),
        "findings": audit.get("pending", len(scan.get("comments", []))), "reconciliation": audit,
        "impact": {k: impact[k] for k in ("changes", "stops", "callers", "cache", "excluded") if k in impact},
        "renames": diff.get("renames", {}), "base_source": diff.get("base_source"),
        "summary": scan.get("summary", {}), "error": scan.get("error"), "report": "static.json",
    }
    # Execution completeness is separate from the policy decision.
    apply_gate(report, policy or GatePolicy())
