"""Offline Base/Head replay. Browser text and model answers never become markup."""
import base64
import json
import re
from pathlib import Path

from agent_platform.llm.vision import sanitize
from agent_platform.reporting.replay import _artifact, _pick

TEMPLATE = Path(__file__).with_name("templates") / "pair.html"


def side_view(directory, label, report):
    side = report["sides"][label]
    root = directory / label
    evidence = json.loads((root / "evidence.json").read_bytes())
    if (evidence.get("side") != label or evidence.get("commit") != side.get("commit")
            or evidence.get("sandbox_id") != side.get("sandbox_id")):
        raise ValueError("Mixed side evidence")
    records = evidence["artifacts"]
    frames = {}
    for name, record in records.items():
        if name.endswith((".jpg", ".png")) and record.get("status") == "saved":
            image = _artifact(root, records, name)
            mime = "png" if name.endswith(".png") else "jpeg"
            frames[name] = f"data:image/{mime};base64," + base64.b64encode(image).decode("ascii")
    steps = []
    for case in evidence["cases"]:
        for item in case["steps"]:
            if "frame" not in item:
                continue
            entry = _pick(item, "id action frame result_frame status note control error evidence_id")
            if item["action"] in {"fill", "select", "press"}:
                entry["value"] = item.get("value")
            entry.update(case=case["id"], title=case["title"], final=item["id"] == case.get("comparison_step"))
            page = item.get("page", {})
            entry["signals"] = _pick(page, "requests sockets console_errors")
            controls = [_pick(c, "label type populated disabled region readonly output") for c in page.get("controls", [])
                        if c.get("populated") is not None or c.get("readonly")]
            if controls:
                entry["signals"]["fields"] = controls
            if case.get("kind") == "scripted":
                entry["signals"] = {"steps": [_pick(s, "id action target expected actual status error navigation")
                                               for s in case["steps"]], "not_run": case.get("not_run", [])}
                entry["note"] = " · ".join(f"{s['action']} {s.get('actual', s.get('error', ''))}"
                                            for s in case["steps"])[:600]
            actual = item.get("actual")
            if isinstance(actual, dict):
                entry["result"] = _pick(actual, "initial_judge judge confirmation missing missing_proof responses proof milestone")
            steps.append(entry)
    referenced = {step["frame"] for step in steps}
    if evidence.get("entry_error") and evidence["entry_error"]["frame"] not in referenced:
        detail = evidence["entry_error"]
        steps.append({"case": "", "title": "入口响应", "id": "entry", "frame": detail["frame"],
                      "action": "open", "note": f"HTTP {detail['request']['status']}", "signals": detail})
        referenced.add(detail["frame"])
    for name in frames.keys() - referenced:
        steps.append({"case": "", "title": "页面观察", "id": name, "frame": name, "action": "observe"})
    steps.sort(key=lambda step: step["frame"])
    traces = [name for name, record in records.items()
              if re.fullmatch(r"[A-Za-z0-9_-]+\.zip", name) and record.get("status") == "saved"]
    return {**sanitize(_pick(evidence, "sandbox_id sandbox_destroyed status commit browser_model")),
            "steps": sanitize(steps), "frames": frames, "traces": traces,
            "vision": sum(c.get("http_status") == 200 for c in evidence.get("vision_calls", [])),
            "delivered": sum(bool(c.get("delivered")) for c in evidence.get("application_model", {}).get("calls", []))}


def write_pair_replay(directory, report, *, reference=None, name="review.html"):
    data = _pick(report, "project name run_id requested gate execution_status counts stages")
    data["visits"] = report.get("targets", {}).get("visits", [])
    data["cases"] = []
    for row in report["results"]:
        item = _pick(row, "id title status baseline_warning")
        item["semantic"] = _pick(row.get("semantic", {}), "inputs observation reason model")
        for side in ("base", "head"):
            case = row.get(side) or {}
            item[side] = _pick(case, "status required comparison_step kind error")
            nav = next((s["navigation"] for s in case.get("steps", []) if s.get("navigation")), None)
            if nav:
                item[side]["navigation"] = nav
            if case.get("comparison_step") and case["status"] == "passed":
                item[side]["retries"] = [s["id"] for s in case["steps"] if s["status"] not in ("running", "passed")]
        data["cases"].append(item)
    path = directory / "static.json"
    scan = json.loads(path.read_bytes()) if path.is_file() else {}
    if scan and (scan.get("base_sha"), scan.get("head_sha")) != (report["requested"]["base"], report["requested"]["head"]):
        if scan.get("status") != "failed":
            raise ValueError("Wrong static comparison")
    data["static"] = {**_pick(scan, "summary status project_summary reconciliation change_intent"),
                      "callers": [_pick(c, "source line symbol owner") for c in
                                  scan.get("diff", {}).get("impact", {}).get("callers", [])[:40]],
                      "findings": [_pick(c, "path start_line end_line side title severity content suggestion evidence verified")
                                   for c in scan.get("comments", [])],
                      "gaps": scan.get("diff", {}).get("coverage_gaps", []),
                      "rejections": [w for w in scan.get("warnings", []) if w.get("stage") == "citation"]}
    if reference:
        for link in reference.get("archives", []):
            if (not re.fullmatch(r"[a-f0-9]{32}", link["run"])
                    or not re.fullmatch(r"(?:[1-9][0-9]*/)?[A-Za-z0-9_-]+\.(?:json|html|md)", link["file"])):
                raise ValueError("Invalid comparison link")
    data["reference"] = reference
    data = sanitize(data)
    data["sides"] = {k: side_view(directory, k, report) for k in ("base", "head")}
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    html = TEMPLATE.read_text(encoding="utf8").replace("@@DATA@@", payload)
    if Path(name).name != name or not name.endswith(".html"):
        raise ValueError("Invalid replay filename")
    target = directory / name
    with target.open("x", encoding="utf8") as stream:
        stream.write(html)
    return target
