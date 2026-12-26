import asyncio
import json
import subprocess
from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

from opensandbox.exceptions import SandboxConnectionException, SandboxException

from agent_platform.execution.artifacts import canonical, digest, download
from agent_platform.execution.services import (
    StageError,
    command,
    launch,
    observe,
    service_logs,
)
from agent_platform.execution.visual.channel import DRIVER
from agent_platform.execution.visual.controller import run_visual
from agent_platform.execution.visual.model_bridge import bridge
from agent_platform.execution.visual.planning import study
from agent_platform.llm.vision import Vision
from agent_platform.projects.config import Profile, inside, read_suite
from agent_platform.execution.context import SideContext, recover
from agent_platform.projects.source import (
    dependency_identity,
    source_archive,
    tree_archive,
)
from agent_platform.reporting.storage import write_json
from agent_platform.sandbox.execution import sandbox_error
from agent_platform.sandbox.lifecycle import start_sandbox

PROBE = Path(__file__).with_name("browser_probe.py")


async def upload_source(sandbox, processes, archive, app):
    await command(sandbox, processes, "source-directory", ["mkdir", "-p", app], "/tmp", 15)
    await sandbox.files.write_file("/tmp/acceptance/source.tar.gz", archive)
    await command(sandbox, processes, "upload-source", ["tar", "-xzf", "/tmp/acceptance/source.tar.gz", "-C", app], "/tmp", 30)


async def prepare(sandbox, configuration, fixtures, evidence):
    root = "/tmp/acceptance"
    app = f"{root}/source"
    env = {"PYTHONHASHSEED": str(configuration.seed), "REGRESSION_SEED": str(configuration.seed),
           "PROJECT_FIXTURES": f"{root}/fixtures"}
    processes = evidence["processes"]
    if fixtures is not None:
        await command(sandbox, processes, "fixture-directory", ["mkdir", "-p", env["PROJECT_FIXTURES"]], root, 15)
        await sandbox.files.write_file(f"{root}/fixtures.tar.gz", fixtures)
        await command(sandbox, processes, "upload-fixtures", ["tar", "-xzf", f"{root}/fixtures.tar.gz", "-C",
                      env["PROJECT_FIXTURES"]], root, 20)
    for index, task in enumerate(configuration.setup, 1):
        await command(sandbox, processes, f"setup-{index}", task.argv, f"{app}/{task.cwd}", task.seconds, env)
    if configuration.observe:
        for index, task in enumerate(configuration.observe, 1):
            await observe(sandbox, evidence, f"runtime-{index}", task.argv, f"{app}/{task.cwd}", task.seconds, env)
    elif configuration.runtime == "node":
        await observe(sandbox, evidence, "runtime-node", ["node", "--version"], app, 10)
        await observe(sandbox, evidence, "dependencies", ["npm", "ls", "--all", "--json"], app, 12, env)
    else:
        await observe(sandbox, evidence, "dependencies", ["python3", "-m", "pip", "list", "--format=json"], app, 15, env)
    return env


async def run_scripted(sandbox, configuration, suite, probe, output, processes, env):
    root = "/tmp/acceptance"
    await sandbox.files.write_file(f"{root}/probe.py", probe)
    await sandbox.files.write_file(f"{root}/suite.json", canonical({**suite, "browser_url": configuration.browser_url,
                                  "services": [service.ready for service in configuration.services]}))
    await command(sandbox, processes, "routes" if suite.get("filename") else "playwright", ["python3", f"{root}/probe.py", f"{root}/suite.json", output],
                  root, configuration.test_seconds, env, failure="execution_error")


def assemble_cases(evidence, directory, suite, *, fixed=False):
    names = {case["id"] for case in suite["cases"]}
    filename = suite.get("filename", "browser.json")
    mode = "scripted" if fixed else evidence.get("mode", "scripted")
    path = directory / "artifacts" / filename
    raw = {"cases": [], "environment": {}}
    if evidence["artifacts"].get(filename, {}).get("status") == "saved":
        try:
            raw = json.loads(path.read_bytes())
            ids = [case["id"] for case in raw["cases"]]
            if len(set(ids)) != len(ids) or not set(ids) <= names:
                raise ValueError("Unexpected or duplicate browser case IDs.")
        except (OSError, ValueError, KeyError, TypeError) as error:
            evidence["diagnostics"].append({"artifact": filename, "error": sandbox_error(error)})
            raw = {"cases": [], "environment": {}}

    evidence["route_runtime" if fixed else "runtime"] = raw.get("environment", {})
    initial = raw.get("initial") or {}
    if initial.get("frame"):
        for request in initial.get("requests", []):
            if request.get("main_frame") and request.get("resource") == "document" and request.get("status", 0) >= 400:
                evidence["entry_error"] = {"frame": initial["frame"], "request": request}
    observed = {case["id"]: case for case in raw["cases"]}
    for specification in suite["cases"]:
        case_id = specification["id"]
        evidence_id = f"{evidence['side']}.{case_id}"
        case = observed.get(case_id, {"id": case_id, "title": specification["title"], "steps": [], "attachments": [],
                                      "diagnostics": [], "status": "incomplete"})
        case["kind"] = mode
        requested = not fixed and case_id in {goal["id"] for goal in evidence.get("required_goals", [])}
        primary = specification.get("primary")
        case["required"] = requested or primary is not False
        case["origin"] = "user" if requested else "core" if primary else "optional" if primary is False else "unspecified"
        case["evidence_id"] = evidence_id
        case["input_sha256"] = digest(canonical({"case": specification, "seed": evidence["seed"],
                                                 "fixtures": evidence["fixtures_sha256"],
                                                 "probe": evidence["route_probe_sha256" if fixed else "probe_sha256"],
                                                 "inputs": evidence["inputs_sha256"]}))
        if mode == "scripted":
            case["origin"] = "navigation" if specification.get("read_only") else "suite"
            case["required"] = True
            case["planned_assertions"] = [s["id"] for s in specification["steps"]
                                          if s["action"] in {"text", "response"}]
        if mode == "visual" and evidence["side"] in {"base", "head"}:
            # Compare only the decisive assertion, not rejected or superseded verification attempts.
            case["comparison_step"] = None
            if case["status"] in {"passed", "assertion_failed"}:
                case["comparison_step"] = next((
                    step["id"] for step in reversed(case["steps"])
                    if step.get("action") == "verify" and step.get("status") == case["status"]
                    and "expected" in step and not step.get("superseded_by")
                ), None)
            # Keep the contract and the raw interaction fingerprint for provenance only.
            case["contract_sha256"] = case["input_sha256"]
            interactions = [(step["action"], step.get("control"), step.get("value")) for step in case["steps"]
                            if step["action"] in {"fill", "click", "press", "select", "otp"}]
            case["input_sha256"] = digest(canonical([case["input_sha256"], interactions]))
        for step in case["steps"]:
            step["evidence_id"] = f"{evidence_id}.{step['id']}"
        evidence["cases"].append(case)

    if not fixed:
        include_missing_goals(evidence)
        normalize_status(evidence)


def include_missing_goals(evidence):
    planned = {case["id"] for case in evidence["cases"]}
    for goal in evidence.get("required_goals", []):
        if goal["id"] not in planned:
            evidence["cases"].append({**goal, "title": goal["goal"], "status": "incomplete", "steps": [],
                                      "required": True, "origin": "user", "kind": "visual", "attachments": [],
                                      "error": "目标未规划、超出预算或执行中断",
                                      "evidence_id": f"{evidence['side']}.{goal['id']}"})


def normalize_status(evidence):
    if evidence["status"] == "completed":
        statuses = {case["status"] for case in evidence["cases"]}
        evidence["status"] = next((status for status in ("needs_input", "execution_error", "incomplete", "assertion_failed")
                                   if status in statuses), "passed" if statuses == {"passed"} else "incomplete")


async def run_side(profile: Profile, side: str, revision: str | None, directory: Path, *,
                   visual=False, review=None, interactive=False, vision_client=None, required_goals=None, shared_plan=None, routes=None):
    await recover(directory.parents[3])
    with SideContext(directory).active() as session:
        return await _execute(profile, side, revision, session, visual, review, interactive, vision_client,
                              required_goals, shared_plan, routes)


async def _execute(profile, side, revision, session, visual, review, interactive, vision_client, required_goals,
                   shared_plan, routes):
    fixed = {"cases": deepcopy(routes), "filename": "routes.json"} if routes else None
    config = profile.config
    directory = session.files
    directory.mkdir(parents=True)
    path = directory / "evidence.json"
    evidence = {"side": side, "commit": revision, "status": "setup_error", "image": config.image,
                "image_digest": config.image.split("@")[1], "seed": config.seed, "sandbox_id": None,
                "sandbox_destroyed": False, "processes": {}, "services": {}, "artifacts": {}, "cases": [],
                "diagnostics": [], "test_seconds": config.test_seconds, "ttl_seconds": config.ttl_seconds}
    evidence["required_goals"] = required_goals or []
    evidence["mode"] = "visual" if visual else "scripted"
    suite, sandbox = {"cases": []}, None
    output = "/tmp/acceptance-output"

    async def execute_side():
        nonlocal sandbox
        sandbox = await start_sandbox(config.image, timeout=timedelta(seconds=config.ttl_seconds))
        evidence["sandbox_id"] = sandbox.id
        session.record(sandbox.id)
        write_json(path, evidence)
        print(f"[{side}] Sandbox {sandbox.id}", flush=True)
        await command(sandbox, evidence["processes"], "initialize", ["mkdir", "-p", output, "/tmp/acceptance"], "/tmp", 15)
        await upload_source(sandbox, evidence["processes"], archive, "/tmp/acceptance/source")
        env = await prepare(sandbox, config, fixtures, evidence)
        async with bridge(sandbox, config, evidence) if visual else nullcontext({}) as extra:
            await launch(sandbox, config.services, "/tmp/acceptance/source", {**env, **extra}, evidence)
            if fixed:
                try:
                    await run_scripted(sandbox, config, fixed, PROBE.read_bytes(), output, evidence["processes"], env)
                except (StageError, SandboxException, OSError, asyncio.TimeoutError) as exc:
                    evidence["diagnostics"].append({"phase": "routes", "error": sandbox_error(exc)})
            if visual:
                await run_visual(sandbox, config, suite, probe, output, evidence, directory, model, context)
            else:
                await run_scripted(sandbox, config, suite, probe, output, evidence["processes"], env)

    write_json(path, evidence)
    try:
        probe = (DRIVER if visual else PROBE).read_bytes()
        if fixed:
            evidence.update(routes_sha256=digest(canonical(fixed)), route_probe_sha256=digest(PROBE.read_bytes()))
        if visual:
            evidence["static_status"] = (review or {}).get("status", "not_requested")
            model = vision_client if vision_client is not None else Vision.configured(interactive)
            evidence["browser_model"] = model.model
            if isinstance(model, Vision):
                evidence["vision_calls"] = model.calls
        else:
            if not profile.suite:
                raise StageError("setup_error", "双 SHA 对照和 --no-ai 模式需要配置 suite。")
            raw = profile.suite.read_bytes()
            suite = read_suite(raw)
            evidence["test_sha256"] = digest(raw)
        fixtures_dir = inside(profile.manifest.parent, "fixtures")
        fixtures = await asyncio.to_thread(tree_archive, fixtures_dir) if fixtures_dir.is_dir() else None
        archive = await asyncio.to_thread(source_archive, profile.root, revision)
        evidence.update(source_sha256=digest(archive), probe_sha256=digest(probe),
                        fixtures_sha256=digest(fixtures) if fixtures is not None else None,
                        inputs_sha256=digest(canonical({"url": config.browser_url,
                                                       "services": [s.ready for s in config.services]})),
                        dependency_manifests=await asyncio.to_thread(dependency_identity, archive, digest))
        if visual:
            context = study(profile, archive, review)
            context["required_goals"] = required_goals or []
            if fixed:
                context["reserved_ids"] = [c["id"] for c in fixed["cases"]]
            if shared_plan is not None:
                context["push_changes"] = {key: review.get("diff", {}).get(key, [])[:40]
                                           for key in ("changed_files", "referenced_files")}
                impact = review.get("diff", {}).get("impact", {})
                context["push_changes"]["symbols"] = [
                    {"path": change["path"], "symbol": change["symbol"]}
                    for change in impact.get("changes", []) if not change["symbol"].startswith("<")
                ][:30]
                if shared_plan:
                    context["shared_plan"] = shared_plan
            evidence["planning_input_sha256"] = digest(canonical(context))
        await asyncio.wait_for(execute_side(), timeout=config.ttl_seconds - 90)
        evidence["status"] = "completed"
    except asyncio.CancelledError:
        evidence["status"] = "cancelled"
        raise
    except asyncio.TimeoutError as error:
        evidence.update(status="timeout", error=sandbox_error(error))
    except (StageError, OSError, ValueError, RuntimeError, SandboxException, subprocess.SubprocessError) as error:
        evidence.update(status=getattr(error, "status", "setup_error"), error=sandbox_error(error))
        print(f"[{side}] {error}", flush=True)
        if sandbox is None and isinstance(error, SandboxConnectionException):
            evidence["status"] = "sandbox_unavailable"
            evidence["error"]["hint"] = (
                "确认 OpenSandbox 服务已启动且端口可达。本机部署请检查 Docker Desktop 和 opensandbox-file-agent 容器。"
            )
            print(f"[{side}] 无法连接 OpenSandbox。{evidence['error']['hint']}", flush=True)
    finally:
        try:
            if sandbox is not None:
                if visual:
                    names = evidence.pop("traces", [])
                    if fixed:
                        names.append("routes.json")
                        names.extend(c["id"] + ext for c in fixed["cases"] for ext in (".png", ".zip"))
                else:
                    ids = [case["id"] for case in suite["cases"]]
                    names = ["browser.json", *(f"{key}.png" for key in ids), *(f"{key}.zip" for key in ids)]
                try:
                    await asyncio.wait_for(download(sandbox, output, directory / "artifacts", names, evidence["artifacts"]), 45)
                    if not evidence.get("verification_used"):
                        await asyncio.wait_for(service_logs(sandbox, evidence["services"]), 25)
                except (OSError, asyncio.TimeoutError, SandboxException) as error:
                    evidence["diagnostics"].append({"phase": "collect", "error": sandbox_error(error)})
            if shared_plan is not None and not shared_plan and suite.get("cases"):
                shared_plan.update(suite)
            if "probe_sha256" in evidence:
                if fixed:
                    assemble_cases(evidence, directory, fixed, fixed=True)
                assemble_cases(evidence, directory, suite)
            else:
                include_missing_goals(evidence)
            write_json(path, evidence)
        finally:
            try:
                session.deliver()
            finally:
                await release(sandbox, session, evidence)
    return evidence


async def release(sandbox, session, evidence):
    if sandbox is None:
        return
    try:
        await asyncio.wait_for(sandbox.destroy(), 20)
        evidence["sandbox_destroyed"] = True
        session.pending.unlink(missing_ok=True)
    except (SandboxException, asyncio.TimeoutError, OSError) as error:
        evidence["diagnostics"].append({"phase": "destroy", "error": sandbox_error(error)})
    finally:
        if session.delivered:
            write_json(session.destination / "evidence.json", evidence)
        await sandbox.close()
