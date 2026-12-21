"""Standalone Playwright driver copied to the sandbox, without model access."""

import base64
import hashlib
import json
import re
import sys
import time
from importlib.metadata import version
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import Error, sync_playwright

FIELD_KIND = r"""el => {
  if (!el.matches('input,textarea,[contenteditable=true]')) return '';
  const identity = [el.autocomplete, el.type, el.id, el.name, el.placeholder,
    el.getAttribute('aria-label'), el.labels?.[0]?.innerText].join(' ');
  if (el.tagName === 'INPUT' && /one-time-code|otp|验证码|verification.?code/i.test(identity)) return 'otp';
  if (el.type === 'file' || /password|passcode|密码|api.?key|secret|token|credit.?card|cc-number/i.test(identity)
      || /\b(?:sk-[\w-]{10,}|bearer\s+\S+)/i.test(el.value || el.innerText)) return 'private';
  return '';
}"""

# Keep element handles only until the next observation. Reordered DOM nodes cannot
# silently turn a click on an old element into a click on a new one.
OBSERVE = r"""() => {
  const fieldKind = """ + FIELD_KIND + r""";
  const targets = [], controls = [], texts = new Set(), regions = new Map();
  const landmark = 'aside,nav,header,main,footer,dialog,[role=dialog],[role=region],[role=menu],[role=list],[role=tabpanel],[role=complementary]';
  const region = el => {
    const node = el.closest(landmark) || document.body;
    if (!regions.has(node)) {
      const r = node.getBoundingClientRect();
      regions.set(node, {id:'r'+(regions.size+1), role:node.getAttribute('role') || node.tagName,
        x:Math.round(r.x),y:Math.round(r.y),text:'',icons:[]});
    }
    return regions.get(node);
  };
  const visible = el => {
    const r = el.getBoundingClientRect();
    return r.width && r.height && r.bottom > 0 && r.top < innerHeight &&
      r.right > 0 && r.left < innerWidth && el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  };
  const selector = 'a[href],button,input,textarea,select,summary,[role=button],[role=tab],[role=link],[role=checkbox],[role=menuitem],[contenteditable=true],[aria-haspopup]';
  // Include custom list rows without mistaking inherited pointer styles for separate targets.
  const extra = '[role=option],[role=treeitem],[role=switch],[role=radio],[onclick],[tabindex="0"]';
  const native = Array.from(document.querySelectorAll(selector));
  const custom = [];
  for (const el of document.querySelectorAll('div,li,tr,span,label,'+extra)) {
    if (el.closest(selector) || !visible(el)) continue;
    const pointer = getComputedStyle(el).cursor === 'pointer';
    if (!el.matches(extra) && !(pointer && getComputedStyle(el.parentElement).cursor !== 'pointer')) continue;
    if (!el.innerText.trim() && !el.title && !el.getAttribute('aria-label')) continue;
    if (el.closest('label')?.control || el.querySelector('input,textarea,[contenteditable=true]')) continue;
    custom.push(el);
    if (custom.length === 40) break;
  }
  let hiddenControls = 0;
  for (const el of [...native, ...custom]) {
    if (!visible(el)) {if (!el.getClientRects().length && el.type !== 'hidden') hiddenControls++; continue;}
    if (targets.length >= 80) break;
    const r = el.getBoundingClientRect();
    const buttonText = el.tagName === 'INPUT' && ['submit','button','reset'].includes(el.type) ? el.value : '';
    const label = (el.getAttribute('aria-label') || el.labels?.[0]?.innerText || buttonText ||
        el.placeholder || el.innerText || el.title || el.name || '').trim().slice(0,100);
    const kind = fieldKind(el), otp = kind === 'otp', privateField = kind === 'private';
    const readonly = el.matches('input,textarea') && (el.readOnly || el.getAttribute('aria-readonly') === 'true');
    const output = readonly && !kind ? el.value.slice(0,240) : undefined;
    if (output) texts.add(output);
    targets.push(el);
    controls.push({id:targets.length,tag:el.tagName, type:el.type, label, otp, region:region(el).id,
      ...(readonly ? {readonly, output} : {}),
      disabled:!!(el.disabled || privateField || el.getAttribute('aria-disabled') === 'true'),
      x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
      populated:!privateField && !otp && el.matches("input,textarea") ? !!el.value : null,
      role:el.getAttribute("role") || (custom.includes(el) ? "clickable" : null), checked:el.getAttribute("aria-checked")??el.checked,
      pressed:el.getAttribute("aria-pressed"), expanded:el.getAttribute("aria-expanded"),
      selected:el.getAttribute("aria-selected"), state:el.getAttribute("data-state"),
      options:el.options ? Array.from(el.options).slice(0,20).map(o=>o.label.slice(0,80)) : undefined});
  }
  const walker = document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  const range = document.createRange(), lines = [];
  while (walker.nextNode() && lines.length < 320) {
    const node = walker.currentNode, el = node.parentElement, text = node.textContent.trim();
    if (!text || el.closest('input,textarea,select,script,style,noscript,svg,[contenteditable]') || !visible(el)) continue;
    range.selectNodeContents(node);
    const r = range.getBoundingClientRect();
    const hit = document.elementFromPoint(Math.max(0,Math.min(innerWidth-1,r.x+r.width/2)),
      Math.max(0,Math.min(innerHeight-1,r.y+r.height/2)));
    if (!hit || !(el.contains(hit) || hit.contains(el))) continue;
    const area = region(el);
    area.text = (area.text+' '+text).trim().slice(0,1200);
    lines.push(text);
    if (texts.size < 160) texts.add(text.slice(0,240));
  }
  for (const el of document.querySelectorAll('svg')) {
    if (!visible(el)) continue;
    const icon = el.getAttribute('aria-label') || el.getAttribute('data-icon') ||
      [...el.classList].find(c=>/^(lucide|icon|fa)-[a-z-]+$/.test(c));
    const area = region(el);
    if (icon && area.icons.length < 16) area.icons.push({name:icon.slice(0,60),y:Math.round(el.getBoundingClientRect().y)});
  }
  return {targets, state:{controls, texts:Array.from(texts), title:document.title.slice(0,120),
    language:document.documentElement.lang, theme:document.documentElement.dataset.theme,
    viewport:{width:innerWidth,height:innerHeight},hiddenControls,regions:[...regions.values()].slice(0,24),
    live_region:Array.from(document.querySelectorAll('output,[aria-live]:not([aria-live=off]),[role=status]')).some(visible),
    page_incomplete:lines.length>=320,text:lines.join('\n'),scrollY:Math.round(scrollY)}};
}"""


def origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


class Browser:
    def __init__(self, browser, spec, output):
        self.browser = browser
        self.base = spec["browser_url"]
        self.origins = {origin(url) for url in [self.base, *spec["services"]]}
        self.output = output
        self.context = None
        self.secrets = []
        self.targets = {}
        self.events, self.errors = [], []

    def allowed(self, url):
        return origin(url) in self.origins

    def started(self, request):
        if request.resource_type not in {"document", "xhr", "fetch"} or not self.allowed(request.url):
            return
        try:
            if request.frame != self.page.main_frame:
                return
            previous = self.started_requests.get(request.redirected_from)
            meta = {"trigger": self.trigger, "seq": self.seq, "main_frame": True}
            if previous:
                meta.update(previous)
                meta["redirects"] = [*previous.get("redirects", []), previous["path"]][-8:]
            parts = urlsplit(request.url)
            meta["path"] = parts.path[:200]
            meta["same_origin"] = origin(request.url) == origin(self.base)
            if request.method == "GET":
                meta["request_key"] = hashlib.sha256(request.url.encode()).hexdigest()
            # Only expose values the controller actually typed, never hidden fields or a raw body.
            pairs = parse_qsl(parts.query[:4096], max_num_fields=80)
            if request.method == "POST" and "urlencoded" in request.headers.get("content-type", ""):
                pairs += parse_qsl((request.post_data or "")[:8192], max_num_fields=100)
            inputs = {k: v for k, v in pairs if v and v in self.entered and v not in self.secrets
                      and re.fullmatch(r"[\w.-]{1,64}", k)
                      and not re.search("pass|secret|cookie|token|(?:^|[_-])key$|api[_-]?key|auth|otp", k, re.I)}
            if inputs:
                meta["submitted"] = inputs
            self.started_requests[request] = meta
            if len(self.started_requests) > 100:
                self.started_requests.pop(next(iter(self.started_requests)))
        except (Error, ValueError, UnicodeError):
            return

    def response(self, request):
        if not self.allowed(request.url) or request.resource_type not in {"document", "xhr", "fetch"}:
            return
        try:
            response = request.response()
            if response is None:
                return
            meta = self.started_requests.get(request)
            if not meta:
                return
            event = {**meta, "method": request.method, "status": response.status,
                     "resource": request.resource_type}
            self.events.append(event)
            del self.events[:-40]
            headers = response.headers
            length = int(headers.get("content-length", "0"))
            if "json" in headers.get("content-type", "") and 0 < length < 32768 and "content-encoding" not in headers:
                body = response.json()
                if isinstance(body, list):
                    event["count"] = len(body)
                elif isinstance(body, dict):
                    event["fields"] = [k for k in body if re.fullmatch(r"[a-zA-Z_]{1,32}", k)][:12]
                    for k in ("ok", "success", "count", "total"):
                        if type(body.get(k)) in (bool, int, float):
                            event[k] = body[k]
                    event["has_error"] = bool(body.get("error"))
                lists = {"items": body} if isinstance(body, list) else {
                    k: body[k] for k in event.get("fields", []) if isinstance(body[k], list)}
                for key, items in lists.items():
                    statuses = [row.get("status") for row in items[:16] if isinstance(row, dict)]
                    event.setdefault("collections", {})[key] = {
                        "count": len(items), "statuses": [s for s in statuses if isinstance(s, str)
                                                         and re.fullmatch("[a-zA-Z_-]{1,24}", s)]}
        except (Error, ValueError, TypeError):
            pass

    def websocket(self, ws):
        if not self.allowed(ws.url.replace("ws:", "http:", 1)):
            return ws.close()
        server = ws.connect_to_server()

        def forward(target, direction, payload):
            target.send(payload)
            item = {"direction": direction, "size": len(payload), "path": urlsplit(ws.url).path[:160]}
            if isinstance(payload, str) and len(payload) < 16384:
                try:
                    data = json.loads(payload)
                    kind = data.get("type") if isinstance(data, dict) else None
                    if isinstance(kind, str) and re.fullmatch("[a-zA-Z_]{1,40}", kind):
                        item["type"] = kind
                except ValueError:
                    pass
            self.sockets.append(item)
            del self.sockets[:-40]

        ws.on_message(lambda data: forward(server, "out", data))
        server.on_message(lambda data: forward(ws, "in", data))

    def open(self):
        self.sockets = []
        self.context = self.browser.new_context(viewport={"width": 1100, "height": 720},
                                                locale="zh-CN", service_workers="block")
        self.context.route("**/*", lambda r: r.continue_() if self.allowed(r.request.url) else r.abort())
        if hasattr(self.context, "route_web_socket"):
            self.context.route_web_socket("**/*", self.websocket)
        self.tracing = not self.secrets
        if self.tracing:
            self.context.tracing.start(screenshots=True, snapshots=True, sources=False)
        self.page = self.context.new_page()
        self.page.set_default_timeout(4000)
        self.started_requests, self.entered = {}, set()
        self.page.on("request", self.started)
        self.page.on("requestfinished", self.response)
        self.page.on("pageerror", lambda err: self.errors.append(str(err)[:200]) if len(self.errors) < 12 else None)
        self.page.on("console", lambda msg: self.errors.append(msg.text[:200])
                     if msg.type == "error" and len(self.errors) < 12 else None)
        self.page.on("popup", lambda page: page.close())
        response = self.page.goto(self.base, wait_until="domcontentloaded", timeout=12000)
        if not response:
            raise RuntimeError("Application navigation produced no response")

    def finish(self, trace):
        result = {}
        try:
            if self.tracing and trace and re.fullmatch("[a-z0-9_-]{1,64}", trace):
                self.context.tracing.stop(path=self.output / (trace + ".zip"))
                result["trace"] = True
            elif self.tracing:
                self.context.tracing.stop()
        except (Error, OSError):
            result["trace_error"] = True
        finally:
            self.context.close()
            self.context = None
            self.targets.clear()
            self.events.clear()
            self.errors.clear()
        return result

    def act(self, request):
        name = request["action"]
        target = self.targets.get(request.get("target"))
        match name:
            case "open":
                self.open()
            case "click":
                target.click()
            case "hover":
                target.hover()
            case "wide":
                self.page.set_viewport_size({"width": 1440, "height": 900})
            case "escape":
                self.page.keyboard.press("Escape")
            case "fill":
                self.entered.add(request["value"])
                target.fill(request["value"])
            case "otp":
                if self.tracing:
                    self.context.tracing.stop()
                    self.tracing = False
                self.secrets.append(request["value"])
                target.fill(request["value"])
            case "press":
                target.press(request["value"])
            case "select":
                target.select_option(label=request["value"])
            case "wait":
                self.page.wait_for_timeout(650)
            case "scroll_up" | "scroll_down":
                self.page.mouse.wheel(0, 540 if name == "scroll_down" else -540)
            case "back":
                self.page.go_back(wait_until="domcontentloaded")
            case "reload":
                self.page.reload(wait_until="domcontentloaded")
            case "snapshot":
                pass
            case _:
                raise ValueError("Unknown action")

    def frame(self, error):
        page = self.page
        page.wait_for_timeout(320)
        if not self.allowed(page.url):
            raise RuntimeError("Page outside configured origins")
        for handle in self.targets.values():
            handle.dispose()
        self.targets.clear()
        tree = page.evaluate_handle(OBSERVE)
        state = tree.get_property("state").json_value()
        state["page_sha256"] = hashlib.sha256(state["text"].encode()).hexdigest()
        state["text"] = state["text"][:3500]
        handles = tree.get_property("targets")
        self.targets = {int(k) + 1: v.as_element() for k, v in handles.get_properties().items() if k.isdecimal()}
        handles.dispose()
        tree.dispose()
        state.update(path=urlsplit(page.url).path[:200], requests=list(self.events), sockets=list(self.sockets),
                     console_errors=[] if self.secrets else list(self.errors), error=error)
        self.events.clear()
        self.sockets.clear()
        self.errors.clear()
        fields = page.locator("input,textarea,[contenteditable=true]")
        protected = fields.evaluate_all("els => els.map(" + FIELD_KIND + ")")
        masks = [fields.nth(i) for i, kind in enumerate(protected) if kind]
        for secret in self.secrets:
            masks.append(page.get_by_text(secret, exact=False))
        try:
            jpeg = page.screenshot(type="jpeg", quality=68, mask=masks, mask_color="#475569", timeout=4000)
        except Error:
            return {"capture_error": "screenshot_failed", "requests": state["requests"]}
        if self.secrets:
            def hide(value):
                if isinstance(value, str):
                    for secret in self.secrets:
                        value = value.replace(secret, "[redacted]")
                if isinstance(value, list):
                    return [hide(item) for item in value]
                if isinstance(value, dict):
                    return {key: hide(item) for key, item in value.items()}
                return value
            state = hide(state)
        return {"state": state, "jpeg": base64.b64encode(jpeg).decode(),
                "environment": {"playwright": version("playwright"), "chromium": self.browser.version,
                                "python": sys.version.split()[0]}}

    def turn(self, request):
        if request["action"] == "finish":
            return self.finish(request.get("trace"))
        error = None
        self.trigger, self.seq = request["action"], request["seq"]
        try:
            self.act(request)
        except (Error, ValueError, AttributeError) as exc:
            error = f"{type(exc).__name__}: action failed, inspect the new frame and choose another control."
        try:
            return self.frame(error)
        except Error:
            # A navigation can replace the execution context during observation.
            # Retry only the frame, never the action.
            self.page.wait_for_load_state("domcontentloaded")
            return self.frame(error)


def main(directory, output):
    spec = json.loads((directory / "settings.json").read_bytes())
    inbox = directory / "request.json"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        session = Browser(browser, spec, output)
        current = 0
        while True:
            try:
                request = json.loads(inbox.read_bytes())
                if request["seq"] != current + 1:
                    time.sleep(.08)
                    continue
            except (OSError, ValueError, KeyError):
                time.sleep(.08)
                continue
            current += 1
            if request["action"] == "stop":
                break
            if request["action"] == "otp":
                inbox.unlink(missing_ok=True)
            try:
                reply = session.turn(request)
            except (Error, RuntimeError, ValueError, OSError, AttributeError, KeyError, TypeError) as exc:
                reply = {"fatal": type(exc).__name__, "requests": list(session.events)}
            staged = directory / "response.tmp"
            staged.write_text(json.dumps({"seq": current, **reply}), encoding="utf-8")
            staged.replace(directory / "response.json")
        browser.close()


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
