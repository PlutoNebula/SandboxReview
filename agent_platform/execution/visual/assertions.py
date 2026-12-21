"""Evidence-gated outcome verification. The judge cannot change the planned checks."""

import re
from typing import Literal

from pydantic import Field

from agent_platform.execution.visual.planning import RULES, Text
from agent_platform.llm.vision import clean
from agent_platform.projects.config import StrictModel

JUDGE = RULES + """
你是独立的结果核验员。两张 JPEG 按本用例开始、当前的顺序给出。对照 outcome、截图和编号证据，
检查用户要求的业务结果是否已在本次交互后出现。区分正文、控件属性及图标，允许语义等价的文案或翻译。
sample.marker 是控制端在隔离测试页面真实生成的 H1 原文，sample.source 为 document_receipt 表示导航后收到了页面请求回执。
sample.regions 为当前 DOM 中包含该随机值的区域，结合工具记录、回复和截图核实该值是否出现在目标结果位置。
若画面裁切须核对区域原文。工具回执不能替代回复，回复也不能替代回执。
只点按钮、输入回显、用户指令中的答案、加载提示、打开无关面板、成功状态码都不能单独证明完成。
实时结果须对照 actions 中的本次输入、截图和目标只读控件 output 或校验提示，精确值按原文逐位核实。
读到明确的错误结果时判 not_met。输入即更新的任务无需额外点击或按键提交。
http 中 submitted 来自本次实际提交，结合动作、响应、结果区域与截图核对；无关请求不算作证明。
对照新增内容与交互前状态，历史旧结果不能作为本次证据。任务未完成、异常或相互矛盾时不得判通过。
不要引用不存在的证据，不得改变预期。只给可公开的简短观察，禁止输出推理过程。
返回 {"verdict":"met","visual":"两帧可见的具体变化","observation":"结果及缺口","refs":["dom","control"]}。
verdict 只可选 met、not_met（有反证）、uncertain（证据不足）。refs 仅从 evidence 的键选择且须相关，
若 met 须逐项引用 proof 全部必要证据，并确保视觉结果与证据一致。"""


class Judgment(StrictModel):
    verdict: Literal["met", "not_met", "uncertain"]
    visual: Text
    observation: Text
    refs: list[str] = Field(max_length=8)


CONFIRM = RULES + """
独立检查这条用例的每个成功条件。第一张为操作前，第二张为当前截图。只承认可由所给证据看到的结果。
只读控件的 output 可用作引文，按对应控件的 region 定位，结合输入与截图核验，不能引用可编辑输入回显。
若 evidence.sample 存在，marker 是隔离测试页面 H1 原文，regions 列出了该值在当前 DOM 的候选位置。
独立确认结果区域与回复语义。确认满足时 quote 只摘录原始随机值，不含符号前缀或空格，region_id 取真实的回复区域。
把 outcome 要求的结果位置与真正显示结果的位置分开比较。在另一个面板、通知、输入回显、聊天消息中
看到相同内容不能代替指定视图中的记录。HTTP 200 只能说明请求成功，不能推断响应字段值。
刷新、重开、切换等动作须在 actions 中实际发生，不能由当前页面倒推操作。仅针对 outcome 的要求判断，
若用户目标已满足但出现其他告警，单列出来。没有进入目标区域、尚未完成或证据矛盾时判 uncertain。
返回 JSON {"verdict":"met","surface":"实际看到结果的界面区域","region_id":"r1","quote":"目标区域文字中的连续短原文",
"observation":"已证实和未证实的具体结果"}。verdict 仅 met、uncertain、not_met，不能核实的 quote 可为空。
若要求在独立列表/面板查看记录，必须找到该列表中的本次标识，优先引用包含条目的列表区域，切勿引用主内容中相同的通知。
只引用一处实际结果，优先摘录最短的独立结果值或标记，省略装饰、图标及前缀，不要拼接。若 state.regions 存在，met 必须另给 region_id 如 "r2"，quote 应取能区分该条目的短标识，必须在
该目标区域的可见文本或其控件标签内。列表类结果须在同一区域核对本次条目和对应行的图标或状态，
区分处理中、待处理和成功。不能引用其他面板的文字来证明本区域结果。不要输出推理过程。"""


class Confirmation(StrictModel):
    verdict: Literal["met", "uncertain", "not_met"]
    surface: Text
    quote: str = Field(max_length=200)
    observation: Text
    region_id: str | None = Field(default=None, max_length=12)


ROUND_TRIP = """
本次有三张图，顺序为操作前、中间帧、当前帧。middle 是中间帧观察。对照动作顺序逐段核验。
若任务要求切换再恢复，须在中间帧确认功能发生改变，当前帧确认已恢复，逐段说明证据。
若为连续提交，请从中间图及 middle.requests、middle.text 确认第一阶段结果，再检查当前图和新提交的回执。
若目标要求最终仍保持改变，恢复原状不能算完成。引用最终帧能定位的短原文。每个字段不得超过 140 字。"""


def intermediate_step(goal, steps):
    """Keep a pre-edit milestone for successive submissions, or an A→B→A transition."""
    if "http" in (goal.get("proof") or []):
        # The frame attached to a fill shows the result *before* the next edit.
        for i in range(len(steps) - 2, 0, -1):
            change = steps[i]
            if change["action"] not in {"fill", "select"} or change.get("status") != "passed":
                continue
            if not any(s["action"] in {"click", "press"} and s.get("status") == "passed"
                       for s in steps[i+1:-1]):
                continue
            if any(r.get("main_frame") and r.get("trigger") in {"click", "press", "select"}
                   and 200 <= r["status"] < 300 for s in steps[1:i+1] for r in s["page"].get("requests", [])):
                return change
    if not goal.get("proof") or set(goal["proof"]) - {"dom", "control"}:
        return None
    start, end = steps[0]["page"], steps[-1]["page"]
    if (start.get("text"), start.get("theme"), attributes(start)) != (
            end.get("text"), end.get("theme"), attributes(end)):
        return None
    actions = [i for i, s in enumerate(steps[:-1]) if s["action"] in {"click", "press", "select"}
               and s.get("status") == "passed"]
    if len(actions) < 2:
        return None
    mid = steps[actions[-2] + 1]
    page = mid["page"]
    if page["text"] != end["text"] or page.get("theme") != end.get("theme") or attributes(page) != attributes(end):
        return mid
    return None


def action_history(steps):
    return [{k: s[k] for k in ("action", "control", "value", "status", "frame")
             if k in s and (k != "value" or s["action"] != "otp")} for s in steps[:-1]]


async def confirm_result(model, goal, steps, proof, before, jpeg, middle=None):
    """A second reader must locate the result on the requested surface, without seeing the first verdict."""
    page = steps[-1]["page"]
    initial = steps[0]["page"]
    payload = {"case": goal, "state": page, "before_frame": steps[0]["frame"],
               "new_regions": [r["id"] for r in page.get("regions", []) if not any(
                   old["id"] == r["id"] and old.get("role") == r.get("role") for old in initial.get("regions", []))],
               "actions": action_history(steps), "evidence": proof}
    if middle:
        payload["middle"] = middle[0]
    for attempt in range(2):
        try:
            raw = await model.ask(CONFIRM + (ROUND_TRIP if middle else ""), payload, jpeg, before=before,
                                  **({"intermediate": middle[1]} if middle else {}))
            result = Confirmation.model_validate(raw).model_dump(exclude_none=True)
            if page.get("regions") and result["verdict"] == "met" and not result.get("region_id"):
                raise ValueError("missing region")
            if (attempt == 0 and (middle or "sample" in proof)
                    and result["verdict"] == "met" and not located(result, page)):
                payload["correction"] = ("上一条引文无法在最后一帧指定区域定位。请从当前区域复制最短的独立结果原文，"
                                         "不包含图标与前缀，不引用中间状态。无法定位时返回 uncertain。")
                continue
            break
        except ValueError:
            payload["correction"] = "请只返回五个字段 verdict、surface、region_id、quote、observation，区域编号单独填，quote 只摘录该区域短原文。"
    else:
        return {"verdict": "uncertain", "surface": "", "quote": "", "observation": "未取得有效的结果位置复核"}
    if result["verdict"] == "met" and not located(result, page):
        result.update(verdict="uncertain", observation="引用的结果未在当前帧正文或控件中定位。")
    return {key: clean(value) for key, value in result.items()}


def located(result, page):
    def normalized(text):
        # A decorated inline label and its punctuation can be separate DOM nodes.
        return re.sub(r" +(?=[，。！？：；])", "", " ".join(text.split()))

    quote = normalized(result["quote"])
    candidates = [page["text"], *page["texts"], *(c.get("label") or "" for c in page["controls"])]
    if page.get("regions"):
        area = result.get("region_id")
        candidates = [r["text"] for r in page["regions"] if r["id"] == area]
        candidates.extend(c.get("label") or "" for c in page["controls"] if area and c.get("region") == area)
        candidates.extend(c["output"] for c in page["controls"]
                          if area and c.get("region") == area and c.get("output"))
    return bool(quote) and any(quote in normalized(t) for t in candidates)


def evaluate(goal, state, requests):
    def normalize(value):
        return " ".join(value.split())

    visible = {normalize(text) for text in state["texts"]}
    missing = [text for text in goal["expected"] if normalize(text) not in visible]
    observed = {(item["method"], item["path"]): item["status"] for item in requests}
    responses = [{**check, "status": observed.get((check["method"], check["path"]))} for check in goal["responses"]]
    passed = not missing and responses == goal["responses"]
    actual = {"missing": missing, "responses": responses, "page": state["text"][:800]}
    if state.get("page_sha256"):
        actual.update(page_sha256=state["page_sha256"], page_incomplete=state.get("page_incomplete", False))
    return {"status": "passed" if passed else "assertion_failed",
            "expected": {"text": goal["expected"], "responses": goal["responses"]},
            "actual": actual}


def attributes(page):
    fields = ("tag", "role", "label", "disabled", "checked", "pressed", "selected", "expanded", "state",
              "readonly", "output")
    return [{k: row[k] for k in fields if row.get(k) is not None} for row in page.get("controls", [])]


def sample_proof(delivered, marker, initial, current, entered):
    """Bind a fresh UI result to a tool, document read and delivered response, in order."""
    if (not marker or marker not in current["text"] or marker in initial["text"]
            or any(marker in str(value) for value in entered)):
        return None
    tool = navigation = receipt = observed = proof = None
    for index, call in enumerate(delivered, 1):
        seq = call.get("seq", index)
        ack = call.get("sample_receipt") or {}
        if (navigation and ack.get("after_call") == seq - 1 and navigation <= seq - 1
                and ack.get("path") == "/sample" and ack.get("status") == 200):
            receipt = seq
        if tool and call.get("sample_in_request"):
            observed = seq
        if tool and (receipt or observed) and call.get("sample_in_response"):
            proof = {"marker": marker, "verified": True, "tool_call": navigation or tool,
                    "read_call": receipt or observed, "reply_call": seq,
                    "source": "document_receipt" if receipt else "model_context"}
        if call.get("tools"):
            tool = tool or seq
            if call.get("sample_navigation"):
                navigation = seq
    return proof


def relevant_http(steps, requests):
    """Use only the last submitted interaction and its own response frame or a later sample."""
    last = next((s for s in reversed(steps) if s["action"] in {"fill", "click", "select", "press"}
                 and s.get("status") == "passed"), None)
    bound = []
    for r in requests:
        kind = r.get("resource")
        if "seq" not in r and kind in {"xhr", "fetch"}:
            bound.append(r)  # legacy observations
            continue
        if "seq" not in r or not last or not r.get("main_frame") or not r.get("observed_frame"):
            continue
        if last.get("result_frame") != f"frame-{r['seq']:04d}.jpg":
            continue
        if r.get("trigger") != last["action"] or 300 <= r["status"] < 400:
            continue
        if kind == "document":
            if (last["action"] not in {"click", "press", "select"}
                    or r["path"] != steps[-1]["page"].get("path")):
                continue
            filled = next((s.get("value") for s in reversed(steps) if s["action"] == "fill"
                           and s.get("status") == "passed"), None)
            if filled and filled not in r.get("submitted", {}).values():
                continue
        elif kind not in {"xhr", "fetch"}:
            continue
        bound.append(r)
    return bound


def collect_proof(goal, steps, requests, calls, marker):
    initial, current = steps[0]["page"], steps[-1]["page"]
    baseline = initial if goal["interaction"] else {}
    evidence = {}
    entered = {s.get("value") for s in steps if s["action"] == "fill"}
    new = [t for t in current["texts"] if t not in baseline.get("texts", []) and t not in entered]
    removed = [t for t in baseline.get("texts", []) if t not in current["texts"]]
    if new or removed:
        evidence["dom"] = {"added": new[-20:], "removed": removed[:10]}
    # Keep the result's location, even when two fields display the same text.
    def outputs(page):
        return [{"label": c["label"], "region": c.get("region"), "value": c["output"]}
                for c in page.get("controls", []) if c.get("output") is not None]
    previous, results = outputs(baseline), outputs(current)
    if results != previous:
        evidence.setdefault("dom", {})["outputs"] = {"before": previous[:20], "after": results[:20]}
    if current.get("theme") and current.get("theme") != baseline.get("theme"):
        evidence.setdefault("dom", {})["theme"] = [baseline.get("theme"), current["theme"]]
    old, now = attributes(baseline), attributes(current)
    changed = [c for c in now if c not in old]
    gone = [c for c in old if c not in now]
    if changed or gone:
        evidence["control"] = {"appeared": changed[:20], "disappeared": gone[:20]}
    latest = {(r["method"], r["path"]): r for r in relevant_http(steps, requests)}
    if latest and all(200 <= r["status"] < 300 and r.get("success") is not False
                      and r.get("ok") is not False and not r.get("has_error") for r in latest.values()):
        evidence["http"] = list(latest.values())[-15:]
    sent = set()
    sockets = []
    for event in [e for s in steps[1:] for e in s["page"].get("sockets", [])]:
        if event["direction"] == "out":
            sent.add(event["path"])
        if event["path"] in sent:
            sockets.append(event)
    if any(e["direction"] == "in" for e in sockets):
        evidence["socket"] = (sockets[:2] + sockets[-8:]) if len(sockets) > 10 else sockets
    delivered = [c for c in calls if c.get("delivered") and c.get("http_status") == 200]
    # A failed attempt remains in the audit trail. Only a later successful
    # delivery can recover it. Never reuse a result preceding the last error.
    if delivered and delivered[-1] is calls[-1]:
        evidence["model"] = delivered
        last_failed = max((c.get("seq", 0) for c in calls if not c.get("delivered")
                           or c.get("http_status") != 200), default=0)
        if last_failed:
            evidence["model_retries"] = [c.get("seq") for c in calls if not c.get("delivered")
                                         or c.get("http_status") != 200]
        sample = sample_proof(delivered, marker, initial, current, entered)
        if sample and sample["reply_call"] > last_failed:
            sample["regions"] = [r["id"] for r in current.get("regions", []) if marker in r["text"]]
            evidence["sample"] = sample
    return evidence


async def verify(model, goal, steps, requests, calls, marker, before, jpeg, *, middle_jpeg=None):
    current = steps[-1]["page"]
    result = evaluate(goal, current, requests)
    if not goal.get("outcome"):
        return result
    proof = collect_proof(goal, steps, requests, calls, marker)
    middle = None
    mid = intermediate_step(goal, steps) if middle_jpeg else None
    if mid:
        middle = (mid["page"], middle_jpeg)
        forward = collect_proof(goal, [steps[0], mid], [], [], None)
        backward = collect_proof(goal, [mid, steps[-1]], [], [], None)
        for key in {"dom", "control"} & forward.keys() & backward.keys():
            proof[key] = {"frame": mid["frame"], "outbound": forward[key], "return": backward[key]}
    missing = sorted(set(goal["proof"]) - proof.keys())
    payload = {"case": goal, "state": current, "before_frame": steps[0]["frame"],
               "actions": action_history(steps), "evidence": proof, "missing": missing,
               "requests": requests[-15:], "hard_checks": result["actual"]}
    result["expected"].update(outcome=goal["outcome"], proof=goal["proof"])
    actual = result["actual"]
    if middle:
        payload["middle"] = middle[0]
        actual["middle_frame"] = mid["frame"]
        actual["milestone"] = {"frame": mid["frame"], "page": mid["page"].get("text", "")[:1400],
                               "requests": mid["page"].get("requests", [])[-5:]}
    actual.update(proof=proof, missing_proof=missing, before_frame=steps[0]["frame"])
    for attempt in range(2):
        try:
            raw = await model.ask(JUDGE + (ROUND_TRIP if middle else ""), payload, jpeg, before=before,
                                  **({"intermediate": middle_jpeg} if middle else {}))
            judgment = Judgment.model_validate(raw)
            refs = set(judgment.refs)
            if refs - proof.keys() or (judgment.verdict == "met" and (missing or set(goal["proof"]) - refs)):
                raise ValueError("Invalid evidence reference")
            if (not attempt and not missing and judgment.verdict != "met"
                    and proof.get("sample", {}).get("regions") and "sample" in goal["proof"]):
                actual["initial_judge"] = {k: clean(v) if isinstance(v, str) else v
                                           for k, v in judgment.model_dump().items()}
                payload["correction"] = ("结果存在跨来源分歧。核对 sample.regions 内的实际文字及上下文、图像、"
                                         "工具回执和用户输入。若矛盾仍存在或证据不充分，请保留未满足或不确定。")
                continue
            actual["judge"] = judgment.model_dump()
            break
        except ValueError:
            payload["correction"] = "按规定返回完整 JSON，refs 只引用有效键，缺证据须判 uncertain。"
    else:
        actual["judge"] = {"verdict": "uncertain", "refs": [], "visual": "", "observation": "未取得有效交叉核验结果"}
    judge = actual["judge"]
    if (not actual["missing"] and any(item["status"] is None for item in actual["responses"])
            and all(observed["status"] in (None, expected["status"])
                    for observed, expected in zip(actual["responses"], goal["responses"]))):
        result["status"] = "incomplete"
    judge["visual"] = clean(judge["visual"])
    judge["observation"] = clean(judge["observation"])
    if result["status"] == "passed":
        if judge["verdict"] == "not_met":
            result["status"] = "assertion_failed"
        elif missing or judge["verdict"] != "met":
            result["status"] = "incomplete"
        else:
            actual["confirmation"] = await confirm_result(model, goal, steps, proof, before, jpeg, middle)
            if actual["confirmation"]["verdict"] != "met":
                result["status"] = "incomplete"
    return result
