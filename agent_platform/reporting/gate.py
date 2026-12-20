"""One merge decision per dual run. Consumers never reinterpret the findings."""
from agent_platform.projects.config import GatePolicy

BAD = {"regression_candidate", "failure_changed"}
GAPS = {"input_changed", "inconclusive", "execution_error", "incomplete", "needs_input"}


def apply_gate(report: dict, policy: GatePolicy) -> None:
    reasons, missing, optional, failures = [], [], [], []
    required = 0

    def reason(kind, action, case=None, assertion=None):
        reasons.append({"reason": kind, "action": action, "case": case, "assertion": assertion})

    for row in report["results"]:
        key = row["id"]
        observations = [row[s] for s in ("base", "head") if row.get(s)]
        must = not observations or any(c.get("required", True) for c in observations)
        required += int(must)
        gap = row["status"] in GAPS or len(observations) != 2 or any(
            c["status"] not in {"passed", "assertion_failed"} for c in observations)
        for pair in row.get("assertions") or [row]:
            state = pair["status"]
            assertion = pair.get("id") if pair is not row else row.get("assertion")
            if state in BAD or state == "existing_failure":
                action = policy.existing_failure if state == "existing_failure" else "block"
                reason(state, action, key, assertion)
                if key not in failures:
                    failures.append(key)
            elif state in GAPS:
                gap = True
        if gap:
            (missing if must else optional).append(key)
            reason("required_gap" if must else "optional_gap", policy.required_gap if must else "warn", key)

    for label, side in report["sides"].items():
        if not side.get("sandbox_destroyed") or side["status"] not in {
            "passed", "assertion_failed", "execution_error", "needs_input", "incomplete"
        }:
            missing.append(label)
            reason("required_gap", policy.required_gap, label)
    if not report["results"]:
        missing.append("plan")
        reason("required_gap", policy.required_gap, "plan")

    static = report.get("stages", {}).get("static")
    diff = report.get("incremental", {})
    if static and (static not in {"skipped", "success", "completed_with_warnings"} or diff.get("coverage_gaps")):
        missing.append("static")
        reason("required_gap", policy.required_gap, "static")
    if diff.get("findings"):
        reason("unverified_findings", "warn", "static")

    blocks = [r["reason"] for r in reasons if r["action"] == "block"]
    business = any(r in BAD or r == "existing_failure" for r in blocks)
    code = 1 if business else 2 if blocks else 0
    report["execution_status"] = "inconclusive" if missing else report["status"]
    report["coverage"] = {"required": required, "missing": missing, "optional_missing": optional}
    report["confirmed_failures"] = failures
    report["gate"] = {
        "decision": "block" if blocks else "warn" if reasons else "allow",
        "exit_code": code, "conclusion": "failure" if blocks else "neutral" if reasons else "success",
        "reasons": reasons, "policy": policy.model_dump(),
    }
    report["gate"]["verdict"] = ("passed", "failed", "inconclusive")[code]
    report["status"] = report["execution_status"]
