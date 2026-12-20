import json
from collections import defaultdict


def parse_junit(data: bytes) -> dict:
    from defusedxml import ElementTree

    root = ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("Invalid JUnit XML root")
    cases = defaultdict(list)
    for element in root.iter("testcase"):
        events = [{"status": item.tag, "message": item.get("message", ""), "type": item.get("type")}
                  for item in element if item.tag in {"failure", "error", "skipped"}]
        identity = element.get("classname", ""), element.get("name", "")
        cases[identity].append({"events": events, "duration_seconds": element.get("time")})
    return dict(cases)


def parse_artifacts(evidence: dict, artifacts: dict) -> tuple[dict, dict, dict | None]:
    from xml.etree.ElementTree import ParseError

    from defusedxml.common import DefusedXmlException

    from agent_platform.sandbox.execution import sandbox_error

    sources = {}
    for name, parser in (("junit.xml", parse_junit), ("actual.json", json.loads), ("environment.json", json.loads)):
        if name not in artifacts:
            continue
        try:
            result = parser(artifacts[name])
            if not isinstance(result, dict):
                raise ValueError("Expected an object")
            sources[name] = result
        except (ValueError, ParseError, DefusedXmlException) as error:
            evidence.setdefault("parse_errors", {})[name] = sandbox_error(error)
    return sources.get("actual.json", {}), sources.get("junit.xml", {}), sources.get("environment.json")


def outcome(nodeid: str, execution: str, actual: dict, junit: dict) -> dict:
    stem, bracket, param = nodeid.partition("[")
    file, *names = stem.split("::")
    identity = ".".join([file.removesuffix(".py"), *names[:-1]]), names[-1] + bracket + param
    row = actual.get("cases", {}).get(nodeid, {})
    phases = row.get("phases", {})
    reports = junit.get(identity, [])
    events = {event["status"] for item in reports for event in item["events"]}
    collected = nodeid in actual.get("collected", [])
    result = {"status": "incomplete", "collected": collected, "junit": reports,
              "phases": phases, "assertions": row.get("assertions", {})}
    if execution != "completed":
        result.update(status=execution, reason="side_execution")
    elif not collected:
        result.update(status="setup_error" if actual.get("collection_errors") else "incomplete",
                      reason="target_not_collected")
    elif not reports:
        result["reason"] = "missing_junit_case"
    elif "error" in events and phases.get("setup", {}).get("outcome") == "failed":
        result.update(status="setup_error", failure_phase="setup")
    elif "error" in events and phases.get("teardown", {}).get("outcome") == "failed":
        result.update(status="teardown_error", failure_phase="teardown")
    elif "skipped" in events and any(item["outcome"] == "skipped" for item in phases.values()):
        result["status"] = "skipped"
    elif not {"setup", "call", "teardown"} <= phases.keys():
        result["reason"] = "missing_pytest_phase"
    elif "failure" in events and phases["call"]["outcome"] == "failed":
        result.update(status="assertion_failed" if phases["call"].get("assertion") else "execution_error",
                      failure_phase="call")
    elif not events and all(item["outcome"] == "passed" for item in phases.values()):
        result["status"] = "skipped" if phases["call"].get("expected_failure") else "passed"
    else:
        result["reason"] = "junit_phase_mismatch"
    if phase := result.get("failure_phase"):
        result["failure"] = phases[phase]
    return result


def decision(base: dict, head: dict, comparable: bool) -> str:
    statuses = (base["status"], head["status"])
    if not comparable or any(status not in {"passed", "assertion_failed", "execution_error"} for status in statuses):
        return "inconclusive"
    for name in base["assertions"].keys() & head["assertions"].keys():
        if base["assertions"][name]["expected"] != head["assertions"][name]["expected"]:
            return "inconclusive"
    for failed, other in ((base, head), (head, base)):
        name = failed.get("failure", {}).get("assertion_id")
        if other["status"] == "passed" and name in failed["assertions"] and name not in other["assertions"]:
            return "inconclusive"
    if statuses == ("passed", "assertion_failed"):
        return "regression_candidate"
    if statuses == ("assertion_failed", "passed"):
        return "fix_candidate"
    if statuses == ("passed", "passed"):
        return "both_passed"
    if "passed" in statuses:
        return "inconclusive"

    def signature(item):
        failure = item["failure"]
        return (item["failure_phase"], failure.get("assertion_id"), failure.get("error_type"),
                failure.get("message"), item["assertions"].get(failure.get("assertion_id")))

    return "existing_failure" if signature(base) == signature(head) else "failure_changed"
