"""Compare observed outcomes for the same case and assertion contract."""

import hashlib
import json
from collections import Counter

COMPARABLE = {"passed", "assertion_failed"}


def assertions(case):
    if "comparison_step" in case:
        return {"outcome": step for step in case["steps"]
                if step["id"] == case["comparison_step"] and "expected" in step}
    return {step["id"]: step for step in case["steps"] if "expected" in step}


# The legacy case status represents the highest-priority observation. All
# matched assertions stay in execution order, including simultaneous failures.
PRIORITY = ("regression_candidate", "failure_changed", "existing_failure",
            "input_changed", "inconclusive", "recovered", "passed")


def _typed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _business(value):
    if isinstance(value, list):
        return [_business(x) for x in value]
    if isinstance(value, dict):
        return {k: _business(v) for k, v in value.items()
                if k not in {"judge", "confirmation", "frame", "before_frame", "middle_frame", "result_frame"}}
    return value


def _identity(step):
    identity = step.get("actual_identity")
    if identity is not None:
        if (not isinstance(identity, dict) or not identity.get("type")
                or not isinstance(identity.get("sha256"), str) or len(identity["sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in identity["sha256"])):
            return None
        return identity["type"], identity["sha256"]
    value = step.get("actual")
    if "actual" not in step or step.get("actual_truncated"):
        return None
    if isinstance(value, str) and len(value) >= 1000:
        return None
    if isinstance(value, dict):
        if set(value) == {"type"}:
            return None
        if step.get("action") == "verify" or "judge" in value:
            if value.get("page_incomplete") or (len(value.get("page", "")) >= 800 and not value.get("page_sha256")):
                return None
            value = _business(value)
            if value.get("page_sha256"):
                value.pop("page", None)
            if not value:
                return None
    return type(value).__name__, hashlib.sha256(_typed(value).encode()).hexdigest()


def _assertion_status(left, right, *, require_evidence):
    if not left or not right or left.get("status") not in COMPARABLE or right.get("status") not in COMPARABLE:
        return "inconclusive"
    if _typed(left["expected"]) != _typed(right["expected"]):
        return "input_changed"
    before, after = _identity(left), _identity(right)
    if before is None or after is None:
        if require_evidence or "passed" not in (left["status"], right["status"]):
            return "inconclusive"
    if left["status"] == "passed":
        return "passed" if right["status"] == "passed" else "regression_candidate"
    if right["status"] == "passed":
        return "recovered"
    return "existing_failure" if before == after else "failure_changed"


def _observation(step):
    if step is None:
        return None
    return {field: step[field] for field in ("id", "evidence_id", "status", "expected", "actual",
                                              "actual_identity", "actual_truncated") if field in step}


def _compare(base, head, *, require_evidence=True):
    if not base or not head:
        return "inconclusive", None, []
    if not base.get("input_sha256") or not head.get("input_sha256"):
        return "inconclusive", None, []
    if base["input_sha256"] != head["input_sha256"]:
        return "input_changed", None, []
    left, right = assertions(base), assertions(head)
    details = []
    planned = [*base.get("planned_assertions", []), *head.get("planned_assertions", [])]
    for key in dict.fromkeys([*planned, *left, *right]):
        before, after = left.get(key), right.get(key)
        details.append({"id": key, "status": _assertion_status(before, after, require_evidence=require_evidence),
                        "base": _observation(before), "head": _observation(after)})
    if not details:
        return "inconclusive", None, []
    primary = min(details, key=lambda item: PRIORITY.index(item["status"]))
    status = primary["status"]
    if base["status"] not in COMPARABLE or head["status"] not in COMPARABLE:
        return "inconclusive", None, details
    return status, primary["id"] if status not in {"passed", "inconclusive"} else None, details


def compare_case(base, head):
    """Legacy status-only callers may omit observations. The gate uses comparisons()."""
    status, assertion, _ = _compare(base, head, require_evidence=False)
    return status, assertion


def has_comparison_gap(result):
    gaps = {"input_changed", "inconclusive"}
    return result["status"] in gaps or any(item["status"] in gaps for item in result.get("assertions", ()))


def assertion_counts(results):
    return dict(Counter(item["status"] for row in results for item in row.get("assertions", ())))


def comparisons(sides):
    cases = {label: {case["id"]: case for case in side["cases"]} for label, side in sides.items()}
    if "single" in cases:
        return [{"id": case["id"], "title": case["title"], "status": case["status"], "single": case}
                for case in cases["single"].values()]
    base, head = cases.get("base", {}), cases.get("head", {})
    results = []
    for case_id in dict.fromkeys([*base, *head]):
        left, right = base.get(case_id), head.get(case_id)
        status, assertion, details = _compare(left, right)
        results.append({"id": case_id, "title": (left or right)["title"], "status": status, "assertion": assertion,
                        "assertions": details, "base": left, "head": right})
    return results


def final_status(sides, results):
    counts = Counter(item["status"] for item in results)
    if "single" not in sides and any(map(has_comparison_gap, results)):
        return "inconclusive", dict(counts)
    if counts.keys() & {"regression_candidate", "assertion_failed", "failure_changed", "existing_failure"}:
        return "failed", dict(counts)
    complete = all(side["status"] in COMPARABLE and side["sandbox_destroyed"] for side in sides.values())
    if not complete or not counts or counts.keys() - {"passed", "recovered"}:
        return "inconclusive", dict(counts)
    return "passed", dict(counts)
