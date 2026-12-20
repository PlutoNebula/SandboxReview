"""Compare observed outcomes for the same case and assertion contract."""

from collections import Counter

COMPARABLE = {"passed", "assertion_failed"}


def assertions(case):
    if "comparison_step" in case:
        return {"outcome": step for step in case["steps"]
                if step["id"] == case["comparison_step"] and "expected" in step}
    return {step["id"]: step for step in case["steps"] if "expected" in step}


def compare_case(base, head):
    if not base or not head or base["status"] not in COMPARABLE or head["status"] not in COMPARABLE:
        return "inconclusive", None
    if base["input_sha256"] != head["input_sha256"]:
        return "input_changed", None
    left, right = assertions(base), assertions(head)
    if not left or not right:
        return "inconclusive", None
    for key in left.keys() & right.keys():
        if left[key]["expected"] != right[key]["expected"]:
            return "input_changed", key
    failed_base = next((key for key, step in left.items() if step["status"] == "assertion_failed"), None)
    failed_head = next((key for key, step in right.items() if step["status"] == "assertion_failed"), None)
    if failed_head and not failed_base:
        return ("regression_candidate" if failed_head in left else "inconclusive"), failed_head
    if failed_base and not failed_head:
        return ("recovered" if failed_base in right else "inconclusive"), failed_base
    if failed_base and failed_head:
        same = failed_base == failed_head and left[failed_base].get("actual") == right[failed_head].get("actual")
        return ("existing_failure" if same else "failure_changed"), failed_head
    return ("passed" if left.keys() == right.keys() else "inconclusive"), None


def comparisons(sides):
    cases = {label: {case["id"]: case for case in side["cases"]} for label, side in sides.items()}
    if "single" in cases:
        return [{"id": case["id"], "title": case["title"], "status": case["status"], "single": case}
                for case in cases["single"].values()]
    base, head = cases.get("base", {}), cases.get("head", {})
    results = []
    for case_id in dict.fromkeys([*base, *head]):
        left, right = base.get(case_id), head.get(case_id)
        status, assertion = compare_case(left, right)
        results.append({"id": case_id, "title": (left or right)["title"], "status": status, "assertion": assertion,
                        "base": left, "head": right})
    return results


def final_status(sides, results):
    counts = Counter(item["status"] for item in results)
    if counts.keys() & {"regression_candidate", "assertion_failed", "failure_changed", "existing_failure"}:
        return "failed", dict(counts)
    complete = all(side["status"] in COMPARABLE and side["sandbox_destroyed"] for side in sides.values())
    if not complete or not counts or counts.keys() - {"passed", "recovered"}:
        return "inconclusive", dict(counts)
    return "passed", dict(counts)
