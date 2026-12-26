"""Bounded exploration of alternate UI paths within one live browser context."""

from dataclasses import dataclass, field


def view(state):
    controls = tuple((c.get("label"), c.get("expanded"), c.get("selected"), c.get("populated"),
                      c.get("disabled"), c.get("checked"), c.get("pressed"), c.get("output"))
                     for c in state["controls"])
    areas = tuple((r.get("role"), r.get("text"), tuple(i["name"] for i in r.get("icons", [])))
                  for r in state.get("regions", []))
    return (state.get("path"), state.get("viewport", {}).get("width"), state.get("scrollY"),
            state.get("text"), state.get("page_sha256"), state.get("theme"), controls, areas)


def network_evidence(page):
    # Repeated polling gets new transport IDs even when its payload is unchanged.
    return {
        (event.get("method"), event.get("request_key") or event.get("path")):
            {k: v for k, v in event.items() if k not in {"seq", "observed_frame", "trigger"}}
        for event in page.get("requests", [])
    }


def needs_resample(goal, step, after):
    """Ignore focus, input echo and network activity when checking for a visible result."""
    if step["action"] != "fill" or after.get("error"):
        return False
    before = step["page"]
    if not goal.get("live_update"):
        if goal.get("fresh_input") or not any(
                page.get("live_region") or any(c.get("readonly") for c in page["controls"])
                for page in (before, after)):
            return False

    def result(page):
        outputs = [(c.get("label"), c["output"]) for c in page["controls"] if c.get("output") is not None]
        texts = [t for t in page.get("texts", []) if t != step.get("value")]
        return page.get("path"), outputs, texts

    return result(before) == result(after)


def gap(step):
    actual = step.get("actual", {})
    review = actual.get("confirmation") or actual.get("judge") or {}
    return {"reason": review.get("observation") or step.get("error") or step.get("note"),
            "surface": review.get("surface"), "missing": actual.get("missing_proof", []) + actual.get("missing", []),
            "frame": step["frame"]}


@dataclass
class Exploration:
    issue: dict = field(default_factory=dict)
    failed: set = field(default_factory=set)
    visited: list = field(default_factory=list)
    introduced: list = field(default_factory=list)
    submissions: set = field(default_factory=set)
    filled: bool = False
    submitted: bool = False
    stalled: int = 0
    blocked: int = 0
    requests: dict = field(default_factory=dict)

    def context(self, state):
        if not self.issue:
            return {}
        return {**self.issue, "tried": self.visited[-8:], "new_controls": self.introduced,
                "can_widen": state.get("viewport", {}).get("width", 0) < 1440,
                "unchanged_steps": self.stalled, "previous_submissions": len(self.submissions)}

    def reject(self, decision, state):
        if decision.action == "wide" and state.get("viewport", {}).get("width", 0) >= 1440:
            return "已经是宽屏，请检查当前入口。"
        if (view(state), decision.action, decision.target) in self.failed:
            return "相同界面上的此操作已无效，请换入口或等待真实的新结果。"
        if decision.action == "press" and decision.value == "Enter" and (
                view(state), decision.target) in self.submissions:
            return "该表单已提交，不能重复发送，请检查结果。"
        return None

    def observe(self, step, before, after, *, image_changed=False):
        """Update recovery hints and report whether there is new page or network evidence."""
        action = step["action"]
        key = (view(before), action, step.get("target"))
        if action == "press" and step.get("value") == "Enter":
            self.submissions.add((view(before), step.get("target")))
        if step["status"] == "passed":
            if action == "fill":
                self.filled = True
            elif self.filled and (action == "press" and step.get("value") == "Enter" or
                                  action == "click" and (after.get("requests") or after.get("sockets") or
                                                         before.get("text") != after.get("text"))):
                self.submitted = True
        self.requests.update(network_evidence(before))
        events = network_evidence(after)
        network_changed = any(self.requests.get(k) != v for k, v in events.items())
        changed = view(before) != view(after) or network_changed or bool(after.get("sockets"))
        self.requests.update(events)
        self.stalled = 0 if changed else self.stalled + 1
        old = {c.get("label") for c in before["controls"]}
        self.introduced = [c["label"] for c in after["controls"] if c.get("label") and c["label"] not in old][:12]
        self.visited.append({"action": action, "control": step.get("control"), "changed": changed})
        if action == "blocked":
            self.blocked += 1
        # A repaint can warrant a new visual check even with the same DOM. It
        # cannot by itself establish progress or authorize repeated UI actions.
        if image_changed or (changed and (events or after.get("sockets"))):
            self.failed.discard((view(after), "verify", None))
        if step["status"] in {"incomplete", "assertion_failed", "execution_error", "rejected"}:
            self.issue = gap(step)
            if action == "verify" and not (changed or image_changed):
                self.failed.add(key)
        elif not changed and (action in {"hover", "click", "back", "escape", "scroll_down", "scroll_up"}
                              or self.stalled >= 2):
            self.issue = {"reason": "未观察到页面进展，重新定位目标区域。", "frame": step["frame"]}
        if not changed and action in {"hover", "click", "back", "escape", "scroll_down", "scroll_up"}:
            self.failed.add(key)
        return changed or image_changed
