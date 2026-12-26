"""Plan from the initial frame, then decide, execute, observe and verify in a bounded loop."""

import asyncio

from opensandbox.exceptions import SandboxException
from pydantic import ValidationError

from agent_platform.execution.artifacts import canonical, digest
from agent_platform.execution.services import StageError
from agent_platform.execution.visual.assertions import evaluate, intermediate_step, verify
from agent_platform.execution.visual.channel import Channel
from agent_platform.execution.visual.interaction import consult
from agent_platform.execution.visual.planning import DECIDE, RECOVER, Decision, make_plan
from agent_platform.execution.visual.recovery import Exploration, needs_resample
from agent_platform.llm.vision import clean
from agent_platform.reporting.storage import write_json

__all__ = ["evaluate", "run_case", "run_visual"]

RESAMPLE_SECONDS = 2.5
INTERACTIONS = {"click", "press", "fill", "select", "otp", "hover"}
PAGE_ACTIONS = INTERACTIONS | {"wide", "escape", "scroll_down", "scroll_up", "back", "reload"}


async def decide(model, facts, jpeg):
    try:
        prompt = RECOVER if facts.get("recovery") else DECIDE
        action = Decision.model_validate(await model.ask(prompt, facts, jpeg))
        return action.validate_target(facts["state"]["controls"]), None
    except ValidationError as exc:
        fields = [str(err["loc"][0]) for err in exc.errors(include_input=False) if err["loc"]]
        return None, clean("请按动作格式修正字段 " + ", ".join(fields)[:100])
    except ValueError as error:
        return None, str(error)[:150]


def document_error(step, goal):
    """Record the same main-document failure even on the last observation."""
    if goal.get("responses"):
        return False
    for request in reversed(step["page"]["requests"]):
        if (request.get("resource") == "document" and request.get("main_frame")
                and request.get("status", 0) >= 400):
            step.update(status="incomplete", error=f"HTTP {request['status']} · 无法核验页面", navigation=request)
            return True
    return False


def verification_gap(step):
    actual = step.get("actual", {})
    missing = actual.get("missing_proof", [])
    reason = (actual.get("confirmation") or actual.get("judge") or {}).get("observation", "")
    return ("缺少 " + "、".join(missing) + " 证据。" if missing else "") + (
        reason[:220] or "当前结果未满足原定条件。")


async def run_case(channel, model, goal, frame, budget, previous_gap=None, fresh_input=False):
    case = {"id": goal["id"], "title": goal["title"], "goal": goal["goal"], "finding_ids": goal["finding_ids"],
            "status": "incomplete", "steps": [], "attachments": [], "diagnostics": []}
    channel.report["cases"].append(case)
    steps, history, requests = case["steps"], [], []
    state, jpeg = frame
    application = channel.evidence.get("application_model", {}) if hasattr(channel, "evidence") else {}
    app_calls = application.get("calls", [])
    offset = len(app_calls)
    interacted = False
    verification_attempts = 0
    errors = 0
    current_check = None
    consultations = 0
    live = goal.get("live_update", False)
    exploration = Exploration({"reason": previous_gap} if previous_gap else {})
    for turn in range(1, budget + 1):
        requests.extend(state["requests"])
        case["attachments"].append(state["frame"])
        step = {"id": f"step-{turn}", "status": "incomplete", "frame": state["frame"], "page": state,
                "action": "observe"}
        steps.append(step)
        channel.persist()
        if document_error(step, goal):
            current_check = None
            break
        facts = {"case": goal, "state": state, "history": history[-8:], "requests": requests[-30:],
                 "remaining": budget - turn + 1, "interaction_observed": interacted}
        if live:
            facts.update(filled_this_case=exploration.filled, fresh_input_required=False)
        elif fresh_input:
            facts.update(fresh_input_required=not exploration.submitted, filled_this_case=exploration.filled)
        if exploration.issue:
            step["recovery"] = facts["recovery"] = exploration.context(state)
        if application:
            facts["app_calls"] = app_calls[offset:]
            facts["sample_url"] = application["sample"]
        decision, feedback = await decide(model, facts, jpeg)
        if decision:
            feedback = exploration.reject(decision, state)
            if feedback:
                decision = None
        command = {"action": "snapshot"}
        if decision is None:
            step.update(action="rejected", status="rejected", error=feedback)
            errors += 1
        else:
            action = decision.action
            step.update(action=action, target=decision.target, note=clean(decision.note), status="passed")
            if decision.target:
                step["control"] = next(c.get("label", "") for c in state["controls"] if c["id"] == decision.target)
            command = decision.model_dump(exclude_none=True, exclude={"note"})
            if decision.value is not None:
                step["value"] = clean(decision.value)
            if action == "blocked":
                step.update(status="incomplete", error=step["note"])
                command = {"action": "snapshot"}
            elif action == "verify":
                if live and not exploration.filled:
                    step.update(status="rejected", error="需要在本用例填入新数据，不能核验初始结果。")
                    errors += 1
                elif not live and fresh_input and not exploration.submitted:
                    step.update(status="rejected", error="未观察到本用例新填入并提交的数据，已有记录不能证明目标。")
                    errors += 1
                elif goal["interaction"] and not interacted:
                    step.update(status="rejected", error="尚未观察到成功的页面交互，不能判定通过。")
                    errors += 1
                else:
                    mid = intermediate_step(goal, steps)
                    middle_jpeg = (channel.directory / mid["frame"]).read_bytes() if mid else None
                    step.update(await verify(model, goal, steps, requests, app_calls[offset:],
                                             application.get("marker"), frame[1], jpeg, middle_jpeg=middle_jpeg))
                    if step["status"] == "passed":
                        case["status"] = "passed"
                    else:
                        verification_attempts += 1
                        current_check = step
                        step["error"] = verification_gap(step)
                command = {"action": "wait"}
            elif action in {"otp", "confirm"}:
                consultations += 1
                reply = await consult(model, action, case["id"], channel.directory / state["frame"],
                                      step["note"]) if consultations <= 2 else None
                if not reply:
                    case["status"] = "needs_input"
                    step.update(status="needs_input", error="需要测试验证码或用户确认，未提供或已跳过。")
                elif action == "otp":
                    channel.evidence["verification_used"] = True
                    command["value"] = reply
                else:
                    step["answer"] = reply
                    command = {"action": "snapshot"}
        if step.get("answer") == "no":
            step.update(status="incomplete", error="用户选择不继续本用例。")
            channel.persist()
            return case
        if step["action"] in PAGE_ACTIONS | {"wait"} and step["status"] == "passed":
            step["status"] = "running"
        label = step.get("control") or step.get("target") or ""
        note = step.get("note") or step.get("error", "")
        message = f"{step['action']} {label} · {step['status']} · {note}"
        print(f"[vision] {case['id']} {turn}/{budget} {state['frame']} -> "
              + "".join(c for c in message if c.isprintable()), flush=True)
        channel.persist()
        if (case["status"] != "incomplete" or errors >= 3 or verification_attempts >= 3
                or (turn == budget and current_check is step)
                or (not goal.get("outcome") and step["status"] == "assertion_failed")
                or (step["action"] == "blocked" and exploration.blocked >= 1)):
            break
        previous_jpeg = jpeg
        state, jpeg = await channel.observe(command)
        step["result_frame"] = state["frame"]
        if step["status"] == "running":
            step["status"] = "passed"
        if state.get("error"):
            step.update(status="execution_error", error=state["error"])
            errors += 1
        elif step["action"] in INTERACTIONS:
            if not interacted:
                requests.clear()
            interacted = True
        if needs_resample(goal, step, state):
            # Keep the first observation and its events. Never repeat the original input.
            wait = {"id": f"resample-{turn}", "action": "observe", "frame": state["frame"], "page": state,
                    "status": "running", "delay_ms": int(RESAMPLE_SECONDS * 1000),
                    "note": f"输入后未观察到结果变化，等待 {RESAMPLE_SECONDS:g} 秒后重新取证。"}
            steps.append(wait)
            case["attachments"].append(state["frame"])
            requests.extend(state["requests"])
            channel.persist()
            print(f"[vision] {case['id']} {state['frame']} · {wait['note']}", flush=True)
            await asyncio.sleep(RESAMPLE_SECONDS)
            state, jpeg = await channel.observe({"action": "snapshot"})
            wait.update(result_frame=state["frame"], status="passed")
            if state.get("error"):
                wait.update(status="execution_error", error=state["error"])
                errors += 1
            step["resampled"] = wait["note"]
        changed = exploration.observe(step, step["page"], state, image_changed=jpeg != previous_jpeg)
        # A retry can start new work before the DOM changes. A passive wait can
        # also reveal a late result. Neither allows reusing the earlier verdict.
        if current_check and (step["action"] in PAGE_ACTIONS or changed or state.get("error")):
            current_check["superseded_by"] = state["frame"]
            current_check = None
        history.append({k: step[k] for k in ("action", "control", "target", "value", "status", "error",
                                            "answer", "note", "resampled") if k in step})
        if turn == budget:
            case["attachments"].append(state["frame"])
            steps.append({"id": "final", "frame": state["frame"], "page": state, "action": "observe",
                          "status": "incomplete", "error": "已达到决策步数上限。"})
            if document_error(steps[-1], goal):
                current_check = None
    if case["status"] == "incomplete" and current_check:
        case["status"] = current_check["status"]
    if case["status"] == "incomplete" and sum(s["status"] == "execution_error" for s in steps) >= 3:
        case["status"] = "execution_error"
    case["model_calls"] = [entry["seq"] for entry in app_calls[offset:]]
    channel.persist()
    return case


async def conduct(channel, model, context, suite, directory):
    first = await channel.observe({"action": "open"})
    channel.report["initial"] = first[0]
    channel.persist()
    if context.get("shared_plan"):
        print("[vision] 复用同次推送的用例及断言，按当前页面重新决策", flush=True)
        plan = context["shared_plan"]
    else:
        print("[vision] 已取得首页截图，正在规划验收用例和证据", flush=True)
        plan = await make_plan(model, context, *first)
    suite.update(plan)
    write_json(directory / "plan.json", {"model": model.model, "initial_frame": first[0]["frame"],
               "static_status": context["static_status"], "findings": context["findings"], **plan})
    channel.evidence.update(plan="plan.json", test_sha256=digest(canonical(plan)))
    print(f"[vision] 生成 {len(plan['cases'])} 个用例 · {directory / 'plan.json'}", flush=True)
    for index, goal in enumerate(plan["cases"]):
        frame = await channel.observe({"action": "snapshot" if index == 0 else "open"})
        if index == 0:
            for field in ("requests", "console_errors"):
                frame[0][field] = first[0].get(field, []) + frame[0].get(field, [])
        try:
            await run_case(channel, model, goal, frame, context["max_steps"], context.get("gaps", {}).get(goal["id"]),
                           goal.get("fresh_input", False))
        finally:
            # Keep the original timeout/model error even if saving the trace also fails.
            latest = channel.report["cases"][-1]
            trace = None if latest["status"] == "passed" else goal["id"]
            try:
                reply = await asyncio.wait_for(channel.exchange({"action": "finish", "trace": trace}), 7)
                if reply.get("trace"):
                    latest["attachments"].append(f"{trace}.zip")
                    channel.evidence.setdefault("traces", []).append(f"{trace}.zip")
                if reply.get("trace_error"):
                    latest["diagnostics"].append({"artifact": "trace", "error": "无法保存 Trace"})
            except (StageError, asyncio.TimeoutError, SandboxException, OSError, ValueError, KeyError) as error:
                latest["diagnostics"].append({"artifact": "trace", "error": type(error).__name__})
            channel.persist()


async def run_visual(sandbox, config, suite, probe, output, evidence, directory, model, context):
    channel = Channel(sandbox, directory, evidence)
    try:
        await channel.start(config, probe, output)
        await asyncio.wait_for(conduct(channel, model, context, suite, directory), config.test_seconds)
    except (StageError, asyncio.TimeoutError):
        raise
    except (SandboxException, KeyError, AttributeError, TypeError, ValueError, OSError) as exc:
        raise StageError("execution_error", f"浏览器交互中断 · {type(exc).__name__}") from None
    finally:
        channel.persist()
        try:
            await asyncio.wait_for(channel.close(), 6)
        except asyncio.TimeoutError:
            evidence["diagnostics"].append({"phase": "browser_shutdown", "error": "关闭浏览器超时"})
    if channel.process.get("exit_code") != 0:
        raise StageError("execution_error", "未确认 Playwright 正常退出。")
