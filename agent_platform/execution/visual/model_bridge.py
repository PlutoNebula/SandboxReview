"""Optional, per-run DeepSeek connection for applications using standard SDKs."""

import asyncio
import json
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from opensandbox.models.execd import RunCommandOpts

from agent_platform.execution.services import StageError
from agent_platform.llm.client import API_URL, MODEL, api_key

ROOT = "/tmp/acceptance"
BASE = "http://127.0.0.1:18941"
SAMPLE = BASE + "/sample"
ENDPOINTS = {"/v1/messages": "https://api.deepseek.com/anthropic/v1/messages",
             "/v1/chat/completions": API_URL}
# No filesystem, messaging, shell, script execution or external browsing for application tests.
READ_ONLY = re.compile(r"(?:(?:browser|page)[_.-])?(?:navigate|goto|open_url|snapshot|extract(?:_info|_text)?|"
                       r"get_text|read_page|finish(?:_[a-z]+)?|final_answer|done|respond)", re.IGNORECASE)


def enabled():
    return os.getenv("ACCEPTANCE_APP_MODEL", "") == "deepseek"


def prepare_request(payload):
    if not isinstance(payload.get("messages"), list) or payload.get("stream"):
        raise ValueError("Expected non-streaming messages")
    request = {k: payload[k] for k in ("system", "messages") if k in payload}
    tools = [item for item in payload.get("tools", [])
             if READ_ONLY.fullmatch(item.get("function", item).get("name", ""))]
    if tools:
        request["tools"] = tools
    request.update(model=MODEL, max_tokens=2048, thinking={"type": "disabled"})
    return request


def check_response(data, path, names):
    if path == "/v1/messages":
        actions = [(b["name"], b["input"]) for b in data["content"] if b["type"] == "tool_use"]
    else:
        actions = [(c["function"]["name"], json.loads(c["function"]["arguments"]))
                   for c in data["choices"][0]["message"].get("tool_calls", [])]
    for name, args in actions:
        if name not in names or not READ_ONLY.fullmatch(name):
            raise ValueError("Unexpected tool")
        if re.search("navigate|goto|open_url", name, re.IGNORECASE) and args.get("url") != SAMPLE:
            raise ValueError("Only the isolated test page is available")
    return [name for name, _ in actions]


async def serve(sandbox, records, marker, key):
    last = 0
    async with httpx.AsyncClient(timeout=28, trust_env=False, follow_redirects=False) as client:
        while True:
            await asyncio.sleep(.35)
            raw = await sandbox.files.read_bytes(ROOT + "/model_request.json", range_header="bytes=0-2100000")
            item = json.loads(raw)
            seq = item["seq"]
            if not isinstance(seq, int) or seq <= last:
                continue
            last = seq
            await sandbox.files.write_file(ROOT + "/model_request.json", b'{"seq":0}')
            entry = {"seq": seq, "model": MODEL}
            records.append(entry)
            try:
                if len(records) > 12 or len(raw) > 2_100_000:
                    raise ValueError("Request limit")
                path = item["path"]
                payload = prepare_request(item["payload"])
                names = {t.get("function", t)["name"] for t in payload.get("tools", [])}
                response = await client.post(ENDPOINTS[path], json=payload, headers={
                    "Authorization": "Bearer " + key, "anthropic-version": "2023-06-01",
                })
                entry["http_status"] = response.status_code
                response.raise_for_status()
                body = response.json()
                calls = check_response(body, path, names)
                entry.update(response_id=body.get("id"), returned_model=body.get("model"), tools=calls,
                             sample_in_request=marker in json.dumps(payload["messages"]),
                             sample_in_response=marker in json.dumps(body.get("content", body.get("choices", []))))
                if any(re.search("navigate|goto|open_url", name, re.I) for name in calls):
                    entry["sample_navigation"] = True  # check_response validated the URL
                if item.get("sample_after") == seq - 1 and seq > 1:
                    entry["sample_receipt"] = {"after_call": seq - 1, "path": "/sample", "status": 200}
                reply = {"seq": seq, "status": 200, "body": body}
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, httpx.HTTPError) as exc:
                entry.update(error=type(exc).__name__, delivered=False)
                reply = {"seq": seq, "status": 400, "body": {"type": "error", "error": {
                    "type": "invalid_request_error", "message": "Isolated model request unavailable"}}}
            await sandbox.files.write_file(ROOT + "/model_reply.json", json.dumps(reply).encode())
            entry["delivered"] = reply["status"] == 200


@asynccontextmanager
async def bridge(sandbox, config, evidence):
    if not enabled():
        yield {}
        return
    if any(urlsplit(s.ready).port == 18941 for s in config.services):
        raise StageError("setup_error", "测试模型服务端口被占用")
    key = api_key()
    marker = "TEST-" + secrets.token_hex(5).upper()
    records = []
    evidence["application_model"] = {"provider": "deepseek", "sample": SAMPLE, "marker": marker,
                                     "calls": records, "limit": 12}
    path = ROOT + "/model_endpoint.py"
    await sandbox.files.write_file(path, Path(__file__).with_name("model_endpoint.py").read_bytes())
    await sandbox.files.write_file(ROOT + "/model_request.json", b'{"seq":0}')
    await sandbox.commands.run(["python3", path, marker], opts=RunCommandOpts(background=True, working_directory=ROOT))
    worker = asyncio.create_task(serve(sandbox, records, marker, key))
    try:
        yield {"ANTHROPIC_BASE_URL": BASE, "ANTHROPIC_API_KEY": "sandbox-local",
               "OPENAI_BASE_URL": BASE + "/v1", "OPENAI_API_KEY": "sandbox-local"}
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
