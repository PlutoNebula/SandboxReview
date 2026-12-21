"""Build a self-contained, read-only replay from one archived visual run."""

import base64
import hashlib
import json
import re
from uuid import uuid4
from pathlib import Path

from agent_platform.llm.vision import sanitize
from agent_platform.persistence.archive import validate
from agent_platform.persistence.versions import history, version_path

TEMPLATE = Path(__file__).with_name("templates") / "replay.html"


def _pick(row: dict, keys: str) -> dict:
    return {key: row[key] for key in keys.split() if key in row}


def _artifact(directory: Path, manifest: dict, name: str) -> bytes:
    if name != "browser.json" and not re.fullmatch(r"(?:frame-[0-9]+\.jpg|[a-z0-9_-]+\.png)", name):
        raise ValueError("Unexpected replay artifact")
    path = (directory / "artifacts" / name).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("Artifact outside run directory")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest[name]["sha256"]:
        raise ValueError(f"Evidence digest mismatch for {name}")
    return data


def replay_payload(directory: Path, combined: dict, review: dict, notes: dict) -> dict:
    run = json.loads((directory / "report.json").read_bytes())
    single = directory / "single"
    evidence = json.loads((single / "evidence.json").read_bytes())
    plan = json.loads((single / "plan.json").read_bytes())
    manifest = evidence["artifacts"]
    browser = json.loads(_artifact(single, manifest, "browser.json"))
    if (any(combined[key] != run.get(key) for key in ("run_id", "attempt") if key in combined)
            or combined["project"] != run["project"] or combined["sandbox"]["sandbox_id"] != evidence["sandbox_id"]
            or run["sandbox_id"] != evidence["sandbox_id"] or plan["initial_frame"] != browser["initial"]["frame"]):
        raise ValueError("Mixed run evidence")

    cases, steps = [], []
    pages = {}

    def add_step(step: dict, case_id: str | None) -> None:
        name = step["frame"]
        page = step["page"]
        if name != page["frame"] or name in pages:
            raise ValueError("Ambiguous page frame")
        pages[name] = _pick(page, "path text requests sockets console_errors error language theme viewport regions")
        pages[name]["outputs"] = [_pick(c, "label output region") for c in page.get("controls", [])
                                  if c.get("output") is not None]
        pages[name]["buttons"] = [
            _pick(control, "id label disabled selected pressed expanded checked state") for control in page.get("controls", [])
            if control.get("tag") == "BUTTON" and control.get("label")
        ]
        row = _pick(step, "id action frame result_frame status note target control expected actual error evidence_id recovery")
        row["case"] = case_id
        for control in page.get("controls", []):
            if control["id"] == step.get("target"):
                row["point"] = _pick(control, "x y")
        steps.append(row)

    add_step({"frame": plan["initial_frame"], "page": browser["initial"], "action": "plan"}, None)
    results = {case["id"]: case for case in evidence["cases"]}
    goals = list(plan["cases"])
    planned = {goal["id"] for goal in goals}
    goals.extend({**_pick(c, "id title goal"), "primary": c.get("required", True)} for c in results.values()
                 if c["id"] not in planned)
    for goal in goals:
        case = results.get(goal["id"], {"status": "not_run"})
        cases.append({**goal, **_pick(case, "status evidence_id model_calls required origin")})
        if isinstance(plan.get("sources"), dict) and goal["id"] in plan["sources"]:
            cases[-1]["source"] = plan["sources"][goal["id"]]
        for step in case.get("steps", []):
            add_step(step, goal["id"])

    calls = [_pick(call, "frame stage model attempt http_status response_id returned_model usage validation_error")
             for call in evidence["vision_calls"]]
    confirmation = directory / "confirmation.json"
    if confirmation.is_file():
        audit = json.loads(confirmation.read_bytes())
        if audit["source_run"] != run["run_id"]:
            raise ValueError("Mismatched confirmation run")
        for row in audit["rows"]:
            case = next((c for c in cases if c["id"] == row["id"]), None)
            step = next((s for s in steps if s["frame"] == row["frame"] and s["case"] == row["id"]), None)
            if not case or not step or step.get("action") != "verify" or row["receipt"]["frame"] != step["frame"]:
                raise ValueError("Mismatched confirmation frame")
            step["actual"]["confirmation"] = row["review"]
            calls.append({**_pick(row["receipt"], "frame model http_status response_id returned_model usage"),
                          "stage": "confirmation"})
            if case["status"] == "passed" and row["review"]["verdict"] != "met":
                case.update(raw_status="passed", status="incomplete")
                step.update(raw_status="passed", status="incomplete")
    sequence = directory / "sequence-review.json"
    if sequence.is_file():
        audit = json.loads(sequence.read_bytes())
        if audit["source_run"] != run["run_id"]:
            raise ValueError("Mismatched sequence run")
        for row in audit["rows"]:
            selected = [s for s in steps if s["case"] == row["id"] and s["frame"] in row["frames"]]
            if len(selected) != 3 or [s["frame"] for s in selected] != row["frames"]:
                raise ValueError("Mismatched sequence frames")
            selected[-1]["sequence"] = row
            actual = row["check"]["actual"]
            if (row.get("located") and row.get("citation_review", {}).get("verdict") == "met"
                    and actual.get("judge", {}).get("verdict") == "met" and not actual.get("missing_proof")
                    and not actual.get("missing") and not row["check"]["expected"].get("responses")):
                case = next(c for c in cases if c["id"] == row["id"])
                case["sequence_status"] = "passed"
        calls.extend({**_pick(c, "frame model http_status response_id returned_model usage"), "stage": "sequence"}
                     for c in audit["receipts"])
    data = sanitize({
        "run": _pick(run, "name project run_id attempt status started_at finished_at"),
        "execution": _pick(evidence, "browser_model runtime source_sha256 test_sha256 sandbox_id sandbox_destroyed commit previous_run"),
        "status": "inconclusive" if any(c.get("raw_status") for c in cases) else combined["status"],
        "coverage": combined.get("coverage"), "confirmed_failures": combined.get("confirmed_failures", []),
        "summary": combined["ai_summary"], "calls": calls,
        "application": evidence.get("application_model"),
        "static": {**_pick(combined["static"], "status files_reviewed severity_counts findings"),
                   **_pick(review.get("summary", {}), "files_selected chunks_reviewed chunks_total rejected_comments")},
        "comments": [_pick(item, "path start_line end_line severity category title content suggestion")
                     for item in review.get("comments", [])],
        "findings": plan["findings"], "steps": steps, "cases": cases, "pages": pages, "notes": notes,
    })
    for name, page in data["pages"].items():
        jpeg = _artifact(single, manifest, name)
        page["src"] = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        page["sha256"] = manifest[name]["sha256"]
    return data


def render_replay(payload: dict) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    return TEMPLATE.read_text(encoding="utf-8").replace("@@DATA@@", serialized)


def write_replay(directory: Path, combined: dict, review: dict, *, notes: dict | None = None) -> Path:
    """Embed verified frames and selected public fields. Omit user inputs and process logs."""
    html = render_replay(replay_payload(directory, combined, review, notes or {}))
    destination = directory / "review.html"
    destination.write_text(html, encoding="utf-8")
    return destination


def export_replay(directory: Path, number=None) -> Path:
    """Export an additional offline copy without replacing the live recording."""
    if not (directory / "combined.json").is_file() and (directory / "report.json").is_file():
        from agent_platform.reporting.pair_replay import write_pair_replay
        report = json.loads((directory / "report.json").read_bytes())
        if set(report.get("sides", {})) != {"base", "head"} or not any(
                s.get("mode") == "visual" for s in report["sides"].values()):
            raise ValueError("需要视觉双版本或联合审查归档。")
        if number is not None:
            raise ValueError("双版本回放读取原始断言，不支持指定联合摘要版本。")
        validate(directory, report)
        return write_pair_replay(directory, report, name=f"review.{uuid4().hex[:8]}.html")
    combined = json.loads((directory / "combined.json").read_bytes())
    validate(directory, combined)
    latest = directory / "combined.md"
    entries = history(latest)
    if not entries:
        raise ValueError("本次归档没有可选的联合摘要版本。")
    if number is None:
        number = entries[-1]["version"]
    summary = version_path(latest, number)
    review = directory / "static.json"
    data = replay_payload(directory, combined, json.loads(review.read_bytes()) if review.is_file() else {}, {})
    data["archived_summary"] = {"version": number, "text": summary.read_text(encoding="utf8")}
    target = directory / f"review.v{number:04d}.{uuid4().hex[:8]}.html"
    with target.open("x", encoding="utf8") as stream:
        stream.write(render_replay(data))
    return target
