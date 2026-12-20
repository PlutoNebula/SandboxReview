from pathlib import Path

STATE_FILE = ".file-agent.sqlite3"
EVENT_FILE = "sandbox_observations.jsonl"
DEFAULT_SANDBOX_DIR = Path("sandbox_sessions")
REPORTS_DIR = Path("reports")
BROWSER_REPORT_DIR = REPORTS_DIR / "browser"
REVIEW_REPORT_DIR = REPORTS_DIR / "static"
FULL_REPORT_DIR = REPORTS_DIR / "full"
RUN_REPORT_DIR = REPORTS_DIR / "runs"
REGRESSION_REPORT_DIR = REPORTS_DIR / "regression"
API_JOB_DB = Path(".agent-api.sqlite3")


def resolve_workspace_path(workspace: Path, value: str) -> Path:
    if not value.strip():
        raise ValueError("Provide a workspace path.")
    path = (workspace / value).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError("The path is outside the selected workspace.")
    if path in {workspace / STATE_FILE, workspace / API_JOB_DB} or path.is_relative_to(workspace / ".sandboxreview"):
        raise ValueError("Internal databases cannot be used as input files.")
    return path
