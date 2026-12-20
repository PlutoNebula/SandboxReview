"""Evidence-gated outcome verification. The judge cannot change the planned checks."""

from typing import Literal

from pydantic import Field

from agent_platform.execution.visual.planning import RULES, Text
from agent_platform.llm.vision import clean
from agent_platform.projects.config import StrictModel

JUDGE = RULES + """
你是独立的结果核验员。两张 JPEG 按本用例开始、当前的顺序给出。对照 outcome、截图和编号证据，
检查用户要求的业务结果是否已在本次交互后出现。区分正文、控件属性及图标，允许语义等价的文案或翻译。
只点按钮、输入回显、用户指令中的答案、加载提示、打开无关面板、成功状态码都不能单独证明完成。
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
把 outcome 要求的结果位置与真正显示结果的位置分开比较。在另一个面板、通知、输入回显、聊天消息中
看到相同内容不能代替指定视图中的记录。HTTP 200 只能说明请求成功，不能推断响应字段值。
刷新、重开、切换等动作须在 actions 中实际发生，不能由当前页面倒推操作。仅针对 outcome 的要求判断，
若用户目标已满足但出现其他告警，单列出来。没有进入目标区域、尚未完成或证据矛盾时判 uncertain。
返回 JSON {"verdict":"met","surface":"实际看到结果的界面区域","region_id":"r1","quote":"目标区域文字中的连续短原文",
"observation":"已证实和未证实的具体结果"}。verdict 仅 met、uncertain、not_met，不能核实的 quote 可为空。
若要求在独立列表/面板查看记录，必须找到该列表中的本次标识，优先引用包含条目的列表区域，切勿引用主内容中相同的通知。
只引用一处实际结果，不要拼接。若 state.regions 存在，met 必须另给 region_id 如 "r2"，quote 应取能区分该条目的短标识，必须在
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
若目标要求最终仍保持改变，恢复原状不能算完成。引用当前帧中恢复后的短原文。每个字段不得超过 140 字。"""


def intermediate_step(goal, steps):
    """Detect an observed A→B→A transaction. It may be intentional or a rollback."""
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


async def confirm_result(model, goal, steps, proof, before, jpeg, middle=None):
    """A second reader must locate the result on the requested surface, without seeing the first verdict."""
    page = steps[-1]["page"]
    initial = steps[0]["page"]
    payload = {"case": goal, "state": page, "before_frame": steps[0]["frame"],
               "new_regions": [r["id"] for r in page.get("regions", []) if not any(
                   old["id"] == r["id"] and old.get("role") == r.get("role") for old in initial.get("regions", []))],
               "actions": [{k: step[k] for k in ("action", "control", "frame", "status") if k in step}
                           for step in steps[:-1]], "evidence": proof}
    if middle:
        payload["middle"] = middle[0]
    for attempt in range(2):
        try:
            raw = await model.ask(CONFIRM + (ROUND_TRIP if middle else ""), payload, jpeg, before=before,
                                  **({"intermediate": middle[1]} if middle else {}))
            result = Confirmation.model_validate(raw).model_dump(exclude_none=True)
            if page.get("regions") and result["verdict"] == "met" and not result.get("region_id"):
                raise ValueError("missing region")
            if middle and attempt == 0 and result["verdict"] == "met" and not located(result, page):
                payload["correction"] = ("上一条引文无法在最后一帧指定区域定位。只允许引用第三张图中当前可见的"
                                         "短原文，不能引用中间状态。无法定位时返回 uncertain。")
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
    quote = " ".join(result["quote"].split())
    candidates = [page["text"], *page["texts"], *(c.get("label") or "" for c in page["controls"])]
    if page.get("regions"):
        area = result.get("region_id")
        candidates = [r["text"] for r in page["regions"] if r["id"] == area]
        candidates.extend(c.get("label") or "" for c in page["controls"] if area and c.get("region") == area)
    return bool(quote) and any(quote in " ".join(t.split()) for t in candidates)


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
    fields = ("tag", "role", "label", "disabled", "checked", "pressed", "selected", "expanded", "state")
    return [{k: row[k] for k in fields if row.get(k) is not None} for row in page.get("controls", [])]


def collect_proof(goal, steps, requests, calls, marker):
    initial, current = steps[0]["page"], steps[-1]["page"]
    baseline = initial if goal["interaction"] else {}
    evidence = {}
    entered = {s.get("value") for s in steps if s["action"] == "fill"}
    new = [t for t in current["texts"] if t not in baseline.get("texts", []) and t not in entered]
    removed = [t for t in baseline.get("texts", []) if t not in current["texts"]]
    if new or removed:
        evidence["dom"] = {"added": new[-20:], "removed": removed[:10]}
    if current.get("theme") and current.get("theme") != baseline.get("theme"):
        evidence.setdefault("dom", {})["theme"] = [baseline.get("theme"), current["theme"]]
    old, now = attributes(baseline), attributes(current)
    changed = [c for c in now if c not in old]
    gone = [c for c in old if c not in now]
    if changed or gone:
        evidence["control"] = {"appeared": changed[:20], "disappeared": gone[:20]}
    latest = {(r["method"], r["path"]): r for r in requests if r.get("resource") in ("xhr", "fetch")}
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
    if delivered and len(delivered) == len(calls):
        evidence["model"] = delivered
        if (marker and marker in current["text"] and marker not in initial["text"]
                and any(c.get("tools") for c in delivered)
                and any(c.get("sample_in_request") and c.get("sample_in_response") for c in delivered)):
            evidence["sample"] = {"marker": marker, "verified": True}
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
               "actions": [{k: s[k] for k in ("action", "control", "status", "frame") if k in s}
                           for s in steps[:-1]], "evidence": proof, "missing": missing,
               "requests": requests[-15:], "hard_checks": result["actual"]}
    result["expected"].update(outcome=goal["outcome"], proof=goal["proof"])
    actual = result["actual"]
    if middle:
        payload["middle"] = middle[0]
        actual["middle_frame"] = mid["frame"]
    actual.update(proof=proof, missing_proof=missing, before_frame=steps[0]["frame"])
    for _ in range(2):
        try:
            raw = await model.ask(JUDGE + (ROUND_TRIP if middle else ""), payload, jpeg, before=before,
                                  **({"intermediate": middle_jpeg} if middle else {}))
            judgment = Judgment.model_validate(raw)
            refs = set(judgment.refs)
            if refs - proof.keys() or (judgment.verdict == "met" and (missing or set(goal["proof"]) - refs)):
                raise ValueError("Invalid evidence reference")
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
