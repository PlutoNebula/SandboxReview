"""Run one Python file in OpenSandbox and save its execution evidence locally."""

import hashlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from opensandbox.exceptions import SandboxException
from opensandbox.sandbox import Sandbox

from agent_platform.regression.comparison import decision, outcome, parse_artifacts
from agent_platform.reporting.storage import write_json
from agent_platform.sandbox.execution import capture_command, sandbox_error
from agent_platform.sandbox.lifecycle import start_sandbox
from agent_platform.sandbox.runtimes import RUNTIMES

IMAGE = RUNTIMES["python"].pinned_image
IMAGE_DIGEST = RUNTIMES["python"].digest
PACKAGES = ("pytest==8.4.2", "pluggy==1.6.0", "packaging==25.0", "iniconfig==2.1.0", "pygments==2.19.2")
ARTIFACT_NAMES = ("junit.xml", "actual.json", "environment.json")
ARTIFACT_LIMIT = 16 * 1024 * 1024


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def download_artifacts(sandbox, remote: str, local: Path, evidence: dict) -> dict[str, bytes]:
    local.mkdir()
    downloaded = {}
    for name in ARTIFACT_NAMES:
        location = f"{remote}/{name}"
        record = evidence["artifacts"][name] = {"remote_path": location}
        try:
            info = (await sandbox.files.get_file_info([location])).get(location)
            if info is None:
                record["status"] = "missing"
                continue
            if info.size is None or info.size > ARTIFACT_LIMIT:
                record.update(status="size_unavailable" if info.size is None else "too_large", size=info.size)
                continue
            byte_range = f"bytes=0-{ARTIFACT_LIMIT}" if info.size else None
            raw = await sandbox.files.read_bytes(location, range_header=byte_range)
            if len(raw) != info.size:
                record.update(status="incomplete", size=len(raw), expected_size=info.size)
                continue
            destination = local / name
            staged = destination.with_suffix(".part")
            staged.write_bytes(raw)
            staged.replace(destination)
            record.update(status="saved", path=str(destination), size=len(raw), sha256=sha256(raw))
            downloaded[name] = raw
        except (SandboxException, OSError) as error:
            code = str(getattr(getattr(error, "error", None), "code", "")).upper()
            record.update(status="missing" if "NOT_FOUND" in code else "download_error", error=sandbox_error(error))
    return downloaded


async def start_regression_sandbox(args) -> Sandbox:
    return await start_sandbox(IMAGE, timeout=timedelta(seconds=args.ttl),
                               request_timeout=timedelta(seconds=args.request_timeout))


async def finish_run(sandbox, evidence: dict, path: Path, label: str) -> None:
    try:
        write_json(path, evidence)
    finally:
        if sandbox is not None:
            try:
                await sandbox.destroy()
                evidence["sandbox_destroyed"] = True
                print(f"[{label}] Destroyed {sandbox.id}", flush=True)
            except SandboxException as error:
                evidence["destroy_error"] = sandbox_error(error)
            write_json(path, evidence)


async def collect(label: str, run: dict, source: bytes, test: bytes, runner: bytes, directory: Path, args):
    directory.mkdir()
    root = f"/tmp/regression-{run['run_id']}-{label}"
    output = f"{root}/artifacts"
    argv = ["python", "runner.py", "-c", "pytest.ini", "--rootdir", root,
            "-o", "junit_family=xunit2", "--junitxml", f"{output}/junit.xml", "-q",
            *(f"test_subject.py::{case}" for case in args.case)]
    env = {"EVIDENCE_DIR": output, "REGRESSION_SEED": str(args.seed), "PYTHONHASHSEED": str(args.seed),
           "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    evidence = {"run_id": run["run_id"], "side": label, "source_sha256": sha256(source),
                "test_sha256": sha256(test), "probe_sha256": sha256(runner), "image": IMAGE,
                "image_digest": IMAGE_DIGEST, "seed": args.seed, "command": argv,
                "limits": run["limits"], "sandbox_id": None, "sandbox_destroyed": False,
                "status": "setup_error", "processes": {}, "artifacts": {}}
    path = directory / "evidence.json"
    write_json(path, evidence)
    sandbox, artifacts = None, {}
    try:
        sandbox = await start_regression_sandbox(args)
        evidence["sandbox_id"] = sandbox.id
        print(f"[{label}] Sandbox {sandbox.id}", flush=True)
        initialize = await capture_command(sandbox, ["mkdir", "-p", output], "/tmp", args.setup_timeout)
        evidence["processes"]["initialize"] = initialize
        if initialize["exit_code"] != 0 or initialize["status"] != "completed":
            if initialize["status"] == "timeout":
                evidence["status"] = "timeout"
            raise RuntimeError("Could not prepare the run directory")
        for name, raw in (("subject.py", source), ("test_subject.py", test), ("runner.py", runner),
                          ("pytest.ini", b"[pytest]\n")):
            await sandbox.files.write_file(f"{root}/{name}", raw, mode=644)
        print(f"[{label}] Installing pinned pytest dependencies", flush=True)
        install = await capture_command(sandbox, ["python", "-m", "pip", "install", "--disable-pip-version-check",
                                                   "--no-compile", *PACKAGES], root, args.setup_timeout)
        evidence["processes"]["install"] = install
        if install["exit_code"] != 0 or install["status"] != "completed":
            evidence["status"] = "timeout" if install["status"] == "timeout" else "setup_error"
            raise RuntimeError("Could not install the test dependencies")
        print(f"[{label}] Running {len(args.case)} target case(s)", flush=True)
        process = await capture_command(sandbox, argv, root, args.timeout, env)
        evidence["processes"]["test"] = process
        evidence["status"] = process["status"]
        print(f"[{label}] Exit {process['exit_code']} | {process['status']}", flush=True)
    except (OSError, RuntimeError, SandboxException) as error:
        evidence["error"] = sandbox_error(error)
        print(f"[{label}] {error}", flush=True)
    finally:
        try:
            if sandbox:
                artifacts = await download_artifacts(sandbox, output, directory / "artifacts", evidence)
        finally:
            await finish_run(sandbox, evidence, path, label)
    return evidence, artifacts


async def run_single(args) -> int:
    source = args.file.resolve()
    payload = source.read_bytes()
    run_id = uuid4().hex
    directory = args.report_dir.resolve() / run_id
    directory.mkdir(parents=True)
    path = directory / "report.json"
    remote = f"/tmp/{run_id}-{source.name}"
    argv = ["python", "-u", remote]
    evidence = {
        "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(), "mode": "single_file",
        "source": {"path": str(source), "remote_path": remote, "size": len(payload), "sha256": sha256(payload)},
        "image": IMAGE, "image_digest": IMAGE_DIGEST, "python_hash_seed": args.seed, "command": argv,
        "limits": {"test_seconds": args.timeout, "request_seconds": args.request_timeout, "ttl_seconds": args.ttl},
        "sandbox_id": None, "sandbox_destroyed": False, "status": "setup_error", "process": None,
    }
    write_json(path, evidence)
    sandbox = None
    try:
        sandbox = await start_regression_sandbox(args)
        evidence["sandbox_id"] = sandbox.id
        print(f"[run] Sandbox {sandbox.id} | {source.name}", flush=True)
        await sandbox.files.write_file(remote, payload, mode=644)
        process = await capture_command(sandbox, argv, "/tmp", args.timeout, {"PYTHONHASHSEED": str(args.seed)})
        evidence["process"] = process
        if process["status"] == "completed":
            evidence["status"] = "passed" if process["exit_code"] == 0 else "failed"
        else:
            evidence["status"] = process["status"]
        print(f"[run] Exit {process['exit_code']} | {evidence['status']}", flush=True)
    except (OSError, RuntimeError, SandboxException) as error:
        evidence["error"] = sandbox_error(error)
        print(f"[run] {error}", file=sys.stderr, flush=True)
    finally:
        await finish_run(sandbox, evidence, path, "run")

    print(f"[run] Report: {path}", flush=True)
    if evidence["status"] == "passed" and evidence["sandbox_destroyed"]:
        return 0
    return 1 if evidence["status"] == "failed" else 2


async def run(args) -> int:
    source = {"base": args.base.read_bytes()}
    if args.head:
        source["head"] = args.head.read_bytes()
    test, runner = args.test.read_bytes(), Path(__file__).with_name("probe.py").read_bytes()
    run_id = uuid4().hex
    directory = args.report_dir.resolve() / run_id
    directory.mkdir(parents=True)
    manifest = {
        "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(),
        "base_sha256": sha256(source["base"]), "head_sha256": sha256(source["head"]) if args.head else None,
        "test_sha256": sha256(test), "probe_sha256": sha256(runner), "cases": args.case,
        "sources": {"base": str(args.base.resolve()), "head": str(args.head.resolve()) if args.head else None,
                    "test": str(args.test.resolve())},
        "image": IMAGE, "image_digest": IMAGE_DIGEST, "seed": args.seed, "packages_requested": PACKAGES,
        "limits": {"test_seconds": args.timeout, "setup_seconds": args.setup_timeout,
                   "request_seconds": args.request_timeout, "ttl_seconds": args.ttl},
        "sides": {},
    }
    path = directory / "report.json"
    write_json(path, manifest)
    sides = {}
    for label, payload in source.items():
        evidence, artifacts = await collect(label, manifest, payload, test, runner, directory / label, args)
        actual, junit, environment = parse_artifacts(evidence, artifacts)
        evidence["collection_errors"] = actual.get("collection_errors", [])
        process_exit = evidence["processes"].get("test", {}).get("exit_code")
        if evidence["status"] == "completed" and actual.get("pytest_exit_code") != process_exit:
            evidence.update(status="incomplete", reason="missing_or_inconsistent_pytest_exit")
        evidence["environment"] = environment
        evidence_path = directory / label / "evidence.json"
        write_json(evidence_path, evidence)
        manifest["sides"][label] = {"evidence": str(evidence_path), "status": evidence["status"]}
        sides[label] = (evidence, actual, junit)
        write_json(path, manifest)

    collected = {node for _, observed, _ in sides.values() for node in observed.get("collected", [])}
    nodes = []
    for case in args.case:
        node = f"test_subject.py::{case}"
        matches = sorted(value for value in collected if value == node or ("[" not in node and value.startswith(node + "[")))
        nodes.extend(matches or [node])
    comparable = (len(sides) == 2 and sides["base"][0]["environment"] is not None
                  and sides["base"][0]["environment"] == sides["head"][0]["environment"])
    manifest["same_environment"] = comparable if args.head else None
    manifest["results"] = results = {}
    print("[regression] Test outcomes", flush=True)
    for nodeid in dict.fromkeys(nodes):
        values = {label: outcome(nodeid, evidence["status"], actual, junit)
                  for label, (evidence, actual, junit) in sides.items()}
        verdict = decision(values["base"], values["head"], comparable) if args.head else values["base"]["status"]
        results[nodeid] = {**values, "decision": verdict}
        print(f"  {nodeid} | " + " -> ".join(value["status"] for value in values.values()) + f" | {verdict}", flush=True)
    write_json(path, manifest)
    print(f"[regression] Report: {path}", flush=True)
    verdicts = {item["decision"] for item in results.values()}
    if verdicts & {"assertion_failed", "execution_error", "regression_candidate", "failure_changed"}:
        return 1
    if verdicts & {"inconclusive", "incomplete", "setup_error", "teardown_error", "timeout", "skipped"}:
        return 2
    return 0
