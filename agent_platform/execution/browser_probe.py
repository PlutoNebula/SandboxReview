"""Playwright entry point copied by the controller into each application sandbox."""

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error, expect, sync_playwright

STEP_TIMEOUT = 4000
MAX_EVENTS = 60
MAX_BODY = 64 * 1024


def capture_value(record, value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    record["actual_identity"] = {"type": type(value).__name__, "sha256": hashlib.sha256(raw.encode()).hexdigest()}
    record["actual"] = clip(value)
    record["actual_truncated"] = type(value) in (list, dict) or isinstance(value, str) and len(value) > 1000


def clip(value):
    if isinstance(value, str):
        return value[:1000]
    if value is None or type(value) in {int, bool, float}:
        return value
    return {"type": type(value).__name__}


def origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


def response_target(step):
    path, sep, query = step["target"].partition("?")
    return step["method"], path, query if sep else None, origin(step["origin"]) if step.get("origin") else None


@dataclass
class ResponseMatch:
    """One candidate for all fields checked against the same endpoint."""

    request: object = None
    sequence: int = 0
    endpoint: tuple = ()
    response: object = None
    ambiguous: bool = False
    pinned: bool = False

    def consider(self, request, sequence, endpoint):
        if self.pinned:
            return
        if self.endpoint and self.endpoint != endpoint:
            self.ambiguous = True
            return
        self.request, self.sequence, self.endpoint = request, sequence, endpoint
        self.response = None


class ResponseScope:
    """Keep only requests started by the current interaction, independent of the log budget."""

    def __init__(self, page, steps):
        self.page = page
        self.targets = {response_target(s) for s in steps if s["action"] == "response"}
        self.sequence = 0
        self.events = []
        self.inflight = {}
        self.begin(None)
        page.on("request", self.started)
        page.on("response", self.received)

    def begin(self, trigger):
        self.trigger = trigger
        self.matches = {key: ResponseMatch() for key in self.targets}

    def started(self, request):
        self.sequence += 1
        parts = urlsplit(request.url)
        source = origin(request.url)
        if len(self.events) < MAX_EVENTS:
            # A late response updates the event on its original step.
            event = {"method": request.method, "path": parts.path, "status": None,
                     "trigger": self.trigger, "request_seq": self.sequence}
            self.events.append(event)
            self.inflight[id(request)] = request, event
        # A path-only assertion can target a separate backend or dynamic query.
        # Multiple distinct candidates require a more specific suite selector.
        for (method, path, query, server), match in self.matches.items():
            if method != request.method or path != parts.path:
                continue
            if (query is not None and parts.query != query) or (server is not None and source != server):
                continue
            match.consider(request, self.sequence, (source, parts.query))

    def received(self, response):
        if logged := self.inflight.pop(id(response.request), None):
            logged[1]["status"] = response.status
        for match in self.matches.values():
            if match.request is response.request:
                match.response = response

    def has_response(self, step):
        return self.matches[response_target(step)].response is not None

    def resolve(self, step, record):
        key = response_target(step)
        match = self.matches[key]
        record["response"] = {"method": key[0], "path": key[1], "field": step["field"], "trigger": self.trigger}
        if match.response is None and not match.ambiguous:
            self.page.wait_for_event("response", predicate=lambda event: match.ambiguous or match.response is event)
        if match.ambiguous:
            raise RuntimeError("Ambiguous response. Specify the origin and query of the expected request.")
        # Pin the first assertion's response so subsequent fields cannot come from a different request.
        match.pinned = True
        scheme, host, port = match.endpoint[0]
        record["response"].update(status=match.response.status, request_seq=match.sequence,
                                  origin=f"{scheme}://{host}:{port}")
        return match.response


def response_field(response, field):
    if field == "$status":
        return response.status
    size = response.headers.get("content-length", "")
    if not size.isdigit() or int(size) > MAX_BODY:
        raise ValueError("Response field requires a bounded Content-Length.")
    raw = response.body()
    if len(raw) > MAX_BODY:
        raise ValueError("Response body exceeds the evidence budget.")
    value = json.loads(raw)
    for key in field.split("."):
        value = value[key]
    return value


def execute(page, step, base, responses, record):
    action, target, expected = step["action"], step["target"], step["value"]
    if action in {"goto", "click", "fill"}:
        responses.begin(step["id"])
    locator = page.locator(target) if action not in {"goto", "response"} else None
    match action:
        case "goto":
            url = urljoin(base, target)
            if origin(url) != origin(base):
                raise ValueError("Unexpected navigation origin.")
            response = page.goto(url, wait_until="domcontentloaded")
            if response is None:
                raise RuntimeError("Navigation produced no response.")
            record["navigation"] = {"method": response.request.method, "target": target,
                                    "status": response.status, "url": response.url,
                                    "same_origin": origin(response.url) == origin(base)}
            if not response.ok:
                raise RuntimeError(f"HTTP {response.status} during navigation.")
            record["actual"] = response.status
        case "click":
            locator.click()
        case "fill":
            locator.fill(expected)
        case "wait":
            locator.wait_for(state="visible")
        case "text":
            record.update(expected=expected, actual=None)
            try:
                assertion = expect(locator)
                if step["match"] == "contains":
                    assertion.to_contain_text(expected, timeout=STEP_TIMEOUT)
                else:
                    assertion.to_have_text(expected, timeout=STEP_TIMEOUT)
            finally:
                try:
                    capture_value(record, locator.inner_text(timeout=500))
                except Error:
                    pass
        case "response":
            record.update(expected=expected, actual=None)
            response = responses.resolve(step, record)
            value = response_field(response, step["field"])
            capture_value(record, value)
            if type(value) is not type(expected) or value != expected:
                raise AssertionError("The response field differs from the expected value.")


def readonly_handler(page, base, target):
    """Only the approved document and passive same-origin assets may reach the network."""
    url = urljoin(base, target)

    def handle(route):
        request = route.request
        parts = urlsplit(request.url)
        if (origin(request.url) != origin(base) or request.method != "GET"
                or parts.username is not None or parts.password is not None):
            return route.abort()
        document = (request.resource_type == "document" and request.frame == page.main_frame
                    and request.url == url)
        if not document and not (request.resource_type in {"stylesheet", "font", "image"}
                                 and re.fullmatch(r"/[\w./-]+\.(css|png|jpe?g|svg|webp|woff2?|ttf)", parts.path)
                                 and not parts.query):
            return route.abort()
        # No implicit redirects: the next URL is not part of the approved visit.
        try:
            response = route.fetch(max_redirects=0, timeout=STEP_TIMEOUT)
            if 300 <= response.status < 400:
                return route.abort()
            route.fulfill(response=response)
        except Error:
            route.abort()
    return handle


def run_case(browser, base, origins, output, case):
    readonly = case.get("read_only", False)
    context = browser.new_context(locale="zh-CN", service_workers="block", java_script_enabled=not readonly)
    context.tracing.start(screenshots=True, snapshots=True, sources=False)
    page = context.new_page()
    if readonly:
        context.route("**/*", readonly_handler(page, base, case["steps"][0]["target"]))
    else:
        context.route("**/*", lambda route: route.continue_() if origin(route.request.url) in origins else route.abort())
    page.set_default_timeout(STEP_TIMEOUT)
    responses = ResponseScope(page, case["steps"])
    events, console = responses.events, []

    def browser_error(message):
        if len(console) < MAX_EVENTS:
            console.append(clip(message))

    page.on("pageerror", lambda error: browser_error(str(error)))
    page.on("console", lambda message: browser_error(message.text) if message.type == "error" else None)
    result = {"id": case["id"], "title": case["title"], "status": "passed", "steps": [],
              "attachments": [], "diagnostics": []}
    try:
        blocked = None
        for step in case["steps"]:
            if blocked and (step["action"] != "response" or not responses.has_response(step)):
                result.setdefault("not_run", []).append({"id": step["id"], "blocked_by": blocked})
                continue
            event_index, console_index = len(events), len(console)
            record = {"id": step["id"], "action": step["action"], "target": step["target"], "status": "passed"}
            result["steps"].append(record)
            try:
                execute(page, step, base, responses, record)
            except (AssertionError, Error, RuntimeError, ValueError, KeyError, TypeError) as error:
                assertion = isinstance(error, AssertionError) and (step["action"] != "text" or record.get("actual") is not None)
                record["status"] = "assertion_failed" if assertion else "execution_error"
                if result["status"] == "passed" or not assertion:
                    result["status"] = record["status"]
                record["error"] = str(error)[:1400]
            record.update(page={"url": page.url}, requests=events[event_index:], console_errors=console[console_index:])
            if record["status"] == "execution_error":
                navigation = record.get("navigation", {})
                if not (navigation.get("same_origin") and navigation["status"] >= 400):
                    break
                blocked = record["id"]

        def attach(name, save):
            try:
                save(output / name)
                result["attachments"].append(name)
            except (Error, OSError) as error:
                result["diagnostics"].append({"artifact": name, "error": clip(str(error))})

        attach(f"{case['id']}.png", lambda path: page.screenshot(path=path, timeout=3000))
        if f"{case['id']}.png" in result["attachments"]:
            owner = next((s for s in result["steps"] if s["id"] == blocked), result["steps"][-1])
            owner["frame"] = f"{case['id']}.png"
        if result["status"] == "passed":
            try:
                context.tracing.stop()
            except Error as error:
                result["diagnostics"].append({"artifact": "trace", "error": clip(str(error))})
        else:
            attach(f"{case['id']}.zip", lambda path: context.tracing.stop(path=path))
        result["capture_limits"] = {"requests_cap_reached": len(events) == MAX_EVENTS,
                                    "console_cap_reached": len(console) == MAX_EVENTS}
    finally:
        context.close()
    return result


def main(configuration, output):
    spec = json.loads(Path(configuration).read_text(encoding="utf-8"))
    output = Path(output)
    output.mkdir(exist_ok=True)
    base = spec["browser_url"]
    origins = {origin(value) for value in [base, *spec["services"]]}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        report = {"cases": [], "environment": {"python": sys.version.split()[0], "playwright": version("playwright"),
                                                 "chromium": browser.version}}
        for case in spec["cases"]:
            print(f"Running {case['id']}", flush=True)
            report["cases"].append(run_case(browser, base, origins, output, case))
            filename = spec.get("filename", "browser.json")
            temporary = output / "browser.tmp"
            temporary.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            temporary.replace(output / filename)
        browser.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
