"""Joint-review policy is separate from the single-version and PR verdicts."""


def assess(static, browser, app):
    checks = app.get("checks", [])
    gaps, extras, failed = [], [], []
    required = 0
    for row in checks:
        key = row.get("evidence_id") or row.get("id") or row.get("feature")
        must = row.get("required", True)
        required += bool(must)
        if row["status"] in ("assertion_failed", "failed"):
            failed.append(key)
        elif row["status"] != "passed":
            (gaps if must else extras).append(key)
    if not required:
        gaps.append("single.plan")
    if static["status"] not in ("success", "completed_with_warnings", "skipped"):
        gaps.append("static")
    if browser.get("execution") not in (None, "completed", "passed", "assertion_failed",
                                         "needs_input", "incomplete", "execution_error"):
        gaps.append("single.execution")
    if browser.get("sandbox_id") and not browser.get("sandbox_destroyed"):
        gaps.append("single.cleanup")
    if browser["status"] not in ("passed", "failed") and not extras and not gaps:
        gaps.append("single.execution")
    status = "failed" if failed or browser["status"] == "failed" else "passed"
    return {"status": "incomplete" if gaps else status,
            "coverage": {"required": required, "missing": gaps, "optional_missing": extras},
            "confirmed_failures": failed}
