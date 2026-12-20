"""Controller-side multimodal client. No model credentials cross the sandbox boundary."""

import asyncio
import base64
import json
import os
import re
import sys
from dataclasses import dataclass, field
from getpass import getpass
from urllib.parse import urlsplit

import httpx

from agent_platform.execution.services import StageError
from agent_platform.execution.visual.interaction import hidden_input
from agent_platform.llm import client as deepseek


def clean(text: str) -> str:
    text = re.sub(r"(?i)\b(?:sk-[\w-]{10,}|bearer\s+\S+)", "[redacted]", text)
    return re.sub(r"""(?i)((?:api[_-]?key|token|password|secret)["']?\s*[:=]\s*["']?)[^"'\s,}]+""",
                  r"\1[redacted]", text)


def sanitize(data):
    if isinstance(data, str):
        return clean(data)
    if isinstance(data, dict):
        return {key: sanitize(value) for key, value in data.items()}
    if isinstance(data, list):
        return [sanitize(value) for value in data]
    return data


def prompt_key(host: str) -> str:
    try:
        return getpass(f"[vision] 向 {host} 发送验收截图。输入该视觉服务的 API Key（仅本次使用，回车跳过） ").strip()
    except EOFError:
        return ""


@dataclass
class Vision:
    url: str
    model: str
    key: str = field(repr=False)
    interactive: bool = False
    calls: list[dict] = field(default_factory=list, init=False, repr=False)

    @classmethod
    def configured(cls, interactive=False):
        interactive = interactive and sys.stdin.isatty()
        url = os.getenv("VISION_API_URL", "").strip()
        model = os.getenv("VISION_MODEL", "").strip()
        key = os.getenv("VISION_API_KEY", "").strip()
        if not (url or model or key):
            url = deepseek.API_URL
        if url == deepseek.API_URL:
            model = model or deepseek.MODEL
            if not key:
                try:
                    key = deepseek.api_key()
                except RuntimeError as error:
                    if not interactive:
                        raise StageError("needs_input", str(error)) from None
        if interactive and (not url or not model):
            try:
                url = url or input("[vision] 输入可信的视觉模型 Chat Completions 完整地址，回车跳过 ").strip()
                if url:
                    model = model or input("[vision] 输入该服务的视觉模型名称 ").strip()
            except EOFError:
                pass
        if not url or not model:
            raise StageError("needs_input", "请设置 VISION_API_URL（完整的多模态聊天接口地址）和 VISION_MODEL。")
        try:
            parsed = urlsplit(url)
            if httpx.URL(url).host != parsed.hostname:
                raise ValueError
        except (ValueError, httpx.InvalidURL):
            raise StageError("needs_input", "无效的视觉模型地址。") from None
        local = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
                or "\\" in url or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))):
            raise StageError("needs_input", "视觉服务需使用 HTTPS 或本机回环地址，URL 中不能携带凭据。")
        if not key and not local and interactive:
            key = prompt_key(parsed.netloc)
        if not key and not local:
            raise StageError("needs_input", "缺少视觉服务凭据。请设置 VISION_API_KEY 或在交互式终端输入。")
        return cls(url, model, key, interactive)

    async def ask(self, instructions: str, facts: dict, jpeg: bytes, *, before: bytes | None = None,
                  intermediate: bytes | None = None) -> dict:
        image = base64.b64encode(jpeg).decode("ascii")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": [
                    {"type": "text", "text": json.dumps(sanitize(facts), ensure_ascii=False)},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}},
                ]},
            ],
        }
        if before is not None:
            payload["messages"][1]["content"].insert(1, {"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(before).decode("ascii")}})
            if intermediate is not None:
                payload["messages"][1]["content"].insert(2, {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(intermediate).decode("ascii")}})
        if self.url == deepseek.API_URL:
            payload.update(thinking={"type": "disabled"}, response_format={"type": "json_object"}, max_tokens=2400)
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            for attempt in range(2):
                frame = (facts.get("state") or facts.get("initial") or {}).get("frame")
                record = {"frame": frame, "stage": "verify" if before is not None else (
                          "plan" if "initial" in facts else "decision"),
                          "model": self.model, "attempt": attempt + 1}
                self.calls.append(record)
                headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
                try:
                    response = await client.post(self.url, headers=headers, json=payload)
                except (httpx.RequestError, httpx.InvalidURL, UnicodeError):
                    record["error"] = "request_failed"
                    if attempt:
                        raise StageError("model_error", "视觉服务连接失败或请求超时。") from None
                    continue
                record["http_status"] = response.status_code
                if response.status_code in (401, 403):
                    if not attempt and self.interactive:
                        host = urlsplit(self.url).netloc
                        self.key = await hidden_input(f"[vision] {host} 拒绝了凭据，输入新的视觉服务 API Key 或回车跳过")
                        if self.key:
                            continue
                    raise StageError("needs_input", "视觉服务拒绝凭据，请检查 VISION_API_KEY。")
                if response.status_code in (429, 500, 502, 503, 504) and not attempt:
                    await asyncio.sleep(1)
                    continue
                if not response.is_success:
                    raise StageError("model_error", f"视觉模型请求失败 HTTP {response.status_code}，请核对多模态接口和额度。")
                try:
                    data = response.json()
                    if self.url == deepseek.API_URL:
                        record.update(response_id=data.get("id"), returned_model=data.get("model"),
                                      usage=data.get("usage"))
                    choice = data["choices"][0]
                    content = choice["message"]["content"].strip()
                    content = re.sub(r"^`{3}(?:json)?\s*", "", content).removesuffix("```")
                    result = json.loads(content)
                    if choice.get("finish_reason") == "length" or not isinstance(result, dict):
                        raise ValueError
                    return sanitize(result)
                except (AttributeError, KeyError, IndexError, TypeError, ValueError):
                    raise ValueError("视觉模型未返回完整的 JSON 对象。") from None
