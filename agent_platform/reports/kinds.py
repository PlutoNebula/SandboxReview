def report_type(data: object) -> str | None:
    if not isinstance(data, dict):
        return None
    if data.get("schema") == "project-acceptance/v1" and isinstance(data.get("results"), list):
        return "project_acceptance_report"
    if isinstance(data.get("checks"), list) and "sandbox_id" in data:
        return "app_report"
    if all(isinstance(data.get(name), dict) for name in ("static", "sandbox", "ai_summary")):
        return "full_report"
    if (isinstance(data.get("comments"), list) and isinstance(data.get("summary"), dict)
            and "files_reviewed" in data["summary"]):
        return "static_report"
    if "run_id" in data and "sandbox_id" in data and "process" in data:
        return "run_report"
    if "run_id" in data and isinstance(data.get("results"), dict):
        return "regression_report"
    if "sandbox_id" in data and isinstance(data.get("pages"), list):
        return "browser_report"
    return None
