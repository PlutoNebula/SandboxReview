"""Compare observed outcomes for the same case and assertion contract."""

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


def _same_value(left, right):
    # JSON booleans and numbers have different meanings even when True == 1.
    return type(left) is type(right) and left == right


def _assertion_status(left, right):
    if not left or not right or left.get("status") not in COMPARABLE or right.get("status") not in COMPARABLE:
        return "inconclusive"
    if not _same_value(left["expected"], right["expected"]):
        return "input_changed"
    if left["status"] == "passed":
        return "passed" if right["status"] == "passed" else "regression_candidate"
    if right["status"] == "passed":
        return "recovered"
    if "actual" not in left or "actual" not in right:
        return "inconclusive"
    return "existing_failure" if _same_value(left["actual"], right["actual"]) else "failure_changed"


def _observation(step):
    if step is None:
        return None
    return {field: step[field] for field in ("id", "evidence_id", "status", "expected", "actual") if field in step}


def _compare(base, head):
    if not base or not head or base["status"] not in COMPARABLE or head["status"] not in COMPARABLE:
        return "inconclusive", None, []
    if not base.get("input_sha256") or not head.get("input_sha256"):
        return "inconclusive", None, []
    if base["input_sha256"] != head["input_sha256"]:
        return "input_changed", None, []
    left, right = assertions(base), assertions(head)
    details = []
    for key in dict.fromkeys([*left, *right]):
        before, after = left.get(key), right.get(key)
        details.append({"id": key, "status": _assertion_status(before, after),
                        "base": _observation(before), "head": _observation(after)})
    if not details:
        return "inconclusive", None, []
    primary = min(details, key=lambda item: PRIORITY.index(item["status"]))
    status = primary["status"]
    return status, primary["id"] if status not in {"passed", "inconclusive"} else None, details


def compare_case(base, head):
    """Keep the two-value API for existing callers."""
    status, assertion, _ = _compare(base, head)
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
