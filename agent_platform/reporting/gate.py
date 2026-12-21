"""One merge decision per dual run. Consumers never reinterpret the findings."""
from agent_platform.projects.config import GatePolicy

BAD = {"regression_candidate", "failure_changed"}
GAPS = {"input_changed", "inconclusive", "execution_error", "incomplete", "needs_input"}


def mandatory(row):
    present = [row[s] for s in ("base", "head") if row.get(s)]
    return not present or any(c.get("required", True) for c in present)


def head_complete(row):
    case = row.get("head") or {}
    if case.get("status") != "passed":
        return False
    steps = {s["id"]: s for s in case.get("steps", []) if s.get("id")}
    ids = [case["comparison_step"]] if "comparison_step" in case else case.get("planned_assertions", [])
    return bool(ids) and all(i in steps and steps[i]["status"] == "passed"
                             and steps[i].get("actual") is not None for i in ids)


def baseline_warning(row, sides):
    """Only waive missing page observations caused by a confirmed main-document error."""
    base, head = row.get("base"), row.get("head")
    if not base or not head or row["status"] != "inconclusive" or not head_complete(row):
        return False
    if not base.get("input_sha256") or base["input_sha256"] != head.get("input_sha256"):
        return False
    faults = [s for s in base.get("steps", []) if s.get("navigation", {}).get("status", 0) >= 400]
    if len(faults) != 1:
        return False
    step = faults[0]
    nav = step["navigation"]
    if not (400 <= nav["status"] < 600 and step.get("frame")
            and sides["base"].get("artifacts", {}).get(step["frame"], {}).get("status") == "saved"):
        return False
    if any(s["status"] != "passed" for s in base["steps"] if s is not step):
        return False
    if base.get("kind") == "visual":
        if not (nav.get("main_frame") and nav.get("resource") == "document" and nav.get("same_origin")):
            return False
        if not nav.get("request_key"):
            return False
        fields = ("method", "path", "request_key", "trigger")
        return any(r.get("main_frame") and r.get("same_origin") and r.get("resource") == "document"
                   and 200 <= r.get("status", 0) < 300 and all(nav.get(k) == r.get(k) for k in fields)
                   for s in head["steps"] for r in s.get("page", {}).get("requests", []))
    if step["action"] != "goto" or not nav.get("same_origin") or nav.get("method") != "GET":
        return False
    other = next((s.get("navigation", {}) for s in head["steps"] if s["id"] == step["id"]), {})
    if not (other.get("same_origin") and other.get("target") == nav.get("target")
            and other.get("method") == "GET" and 200 <= other.get("status", 0) < 300):
        return False
    blocked = {s["id"] for s in base.get("not_run", []) if s["blocked_by"] == step["id"]}
    missing = [p for p in row.get("assertions", []) if p["status"] != "passed"]
    texts = {s["id"] for s in head["steps"] if s["action"] == "text"}
    return bool(missing) and all(p["status"] == "inconclusive" and p.get("base") is None
                                     and p["id"] in blocked & texts for p in missing)


def apply_gate(report: dict, policy: GatePolicy) -> None:
    reasons, missing, optional, failures = [], [], [], []
    required = 0

    def reason(kind, action, case=None, assertion=None):
        reasons.append({"reason": kind, "action": action, "case": case, "assertion": assertion})

    gaps = list(report.get("targets", {}).get("gaps", []))
    expected = {c["id"] for group in ("cases", "goals") for c in report.get("targets", {}).get(group, [])}
    gaps.extend(sorted(expected - {r["id"] for r in report["results"]}))
    for key in gaps:
        missing.append(key)
        reason("required_gap", policy.required_gap, key)
    required += len(gaps)
    head_ready = not gaps and all(head_complete(r) for r in report["results"] if mandatory(r))
    for row in report["results"]:
        row.pop("baseline_warning", None)
        key = row["id"]
        observations = [row[s] for s in ("base", "head") if row.get(s)]
        must = mandatory(row)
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
        if gap and head_ready and baseline_warning(row, report["sides"]):
            row["baseline_warning"] = "基线 HTTP 异常，页面断言未执行。当前版本必测断言均通过。"
            reason("baseline_http_gap", "warn", key)
        elif gap:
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
