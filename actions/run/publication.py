"""Bind a completed dual-run report to the current Action before publishing it."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NamedTuple


SHA = re.compile(r"[0-9a-f]{40}")


def normalize_mode(value: str) -> str | None:
    raw = (value or "off").strip().lower()
    if raw in {"", "off", "false", "0", "no", "disabled"}:
        return "off"
    if raw in {"failure", "fail", "on-failure", "failed"}:
        return "failure"
    if raw in {"always", "all", "on", "true", "1", "yes"}:
        return "always"
    return None


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def load_event() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    return read_json(Path(path)) if path else {}


def resolve_commits() -> tuple[str, str]:
    """Prefer the trigger and explicit inputs over a potentially stale stage.env."""
    base = os.environ.get("BASE_SHA_INPUT", "").strip()
    head = os.environ.get("HEAD_SHA_INPUT", "").strip()
    event = load_event()
    if os.environ.get("GITHUB_EVENT_NAME") in ("pull_request", "pull_request_target"):
        pull = event.get("pull_request") or {}
        base = base or (pull.get("base") or {}).get("sha")
        head = head or (pull.get("head") or {}).get("sha")
    elif os.environ.get("GITHUB_EVENT_NAME") == "push":
        base = base or event.get("before")
        head = head or event.get("after")
    head = head or os.environ.get("SBR_HEAD_SHA") or os.environ.get("GITHUB_SHA", "")
    base = base or os.environ.get("SBR_BASE_SHA") or head
    return (head if base == "0" * 40 else base).lower(), head.lower()


def find_latest_run(work: Path, project_id: str) -> Path | None:
    files = (work / "reports" / project_id).glob("*/*/report.json")
    latest = max((p for p in files if p.is_file()), key=lambda p: p.stat().st_mtime_ns, default=None)
    return latest.parent if latest else None


def report_problem(report: dict) -> str:
    """Validate the producer's terminal state, without recomputing its business policy."""
    if not isinstance(report, dict) or not report:
        return "missing or unreadable report"
    status = report.get("status")
    if status not in ("passed", "failed", "inconclusive"):
        return status if status in ("running", "cancelled") else "no final verdict"
    gate = report.get("gate")
    if not isinstance(gate, dict) or type(gate.get("exit_code")) is not int:
        return "missing or malformed gate"
    if gate.get("verdict") != status or (
        status, gate.get("decision"), gate["exit_code"], gate.get("conclusion")
    ) not in (
        ("passed", "allow", 0, "success"),
        ("passed", "warn", 0, "neutral"),
        ("failed", "block", 1, "failure"),
        ("inconclusive", "block", 2, "failure"),
    ):
        return "inconsistent gate"
    reasons = gate.get("reasons", [])
    if not isinstance(reasons, list) or not all(isinstance(item, dict) for item in reasons):
        return "malformed gate reasons"
    if status == "passed" and any(item.get("action") != "warn" for item in reasons):
        return "inconsistent blocking reasons"
    if gate["decision"] == "allow" and reasons:
        return "allow gate with unresolved reasons"
    return ""


def report_failed(report: dict) -> bool:
    return bool(report_problem(report)) or report["gate"]["decision"] == "block"


def identity_problem(report: dict, project_id: str, base: str, head: str) -> str:
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        return "unresolved commit range"
    if report.get("project") != project_id or report.get("requested") != {"base": base, "head": head}:
        return "report belongs to a different project or commit range"
    sides = report.get("sides")
    for label, sha in (("base", base), ("head", head)):
        side = sides.get(label) if isinstance(sides, dict) else None
        if (not isinstance(side, dict) or side.get("commit") != sha
                or side.get("status") in (None, "running", "cancelled")):
            return f"missing or mismatched {label} evidence"
    results = report.get("results")
    if not isinstance(results, list) or not all(isinstance(row, dict) for row in results):
        return "malformed case results"
    if not results and report["gate"]["decision"] == "allow":
        return "empty acceptance results"
    return ""


class Publication(NamedTuple):
    project_id: str
    base: str
    head: str
    directory: Path | None
    report: dict
    problem: str

    @property
    def failed(self) -> bool:
        return bool(self.problem) or self.report["gate"]["decision"] == "block"


def load_publication(project_id: str, report_dir: str | None = None) -> Publication:
    work = Path(os.environ.get("SBR_WORK", "."))
    directory = Path(report_dir).resolve() if report_dir else find_latest_run(work, project_id)
    report = read_json(directory / "report.json") if directory else {}
    base, head = resolve_commits()
    problem = report_problem(report) or identity_problem(report, project_id, base, head)
    mode = os.environ.get("SBR_REVIEW_MODE")
    if not problem and mode in ("push", "fixed"):
        if ("incremental" in report) != (mode == "push"):
            problem = "report belongs to a different review mode"
    outcome = os.environ.get("SBR_REVIEW_OUTCOME")
    if not problem and outcome is not None:
        expected = "failure" if report["gate"]["decision"] == "block" else "success"
        if outcome != expected:
            problem = "review step did not finish with the reported outcome"
    return Publication(project_id, base, head, directory, report, problem)
