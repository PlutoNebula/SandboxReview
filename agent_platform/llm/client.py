import asyncio
import json
import os
import sys
from getpass import getpass

import httpx
import keyring
from keyring.errors import KeyringError

API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
KEYRING_SERVICE = "OpenSandbox File Agent"
KEYRING_ACCOUNT = "deepseek-api-key"


def save_key() -> None:
    if not sys.stdin.isatty():
        raise RuntimeError("请在交互式终端运行 set-deepseek-key，或设置 DEEPSEEK_API_KEY。")
    value = getpass("DeepSeek API Key: ").strip()
    if not value:
        raise ValueError("API Key 不能为空。")
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, value)
    except KeyringError:
        raise RuntimeError("系统凭据库不可用，请设置 DEEPSEEK_API_KEY。") from None


def api_key() -> str:
    value = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not value:
        try:
            value = keyring.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT) or ""
        except KeyringError:
            raise RuntimeError("系统凭据库不可用，请设置 DEEPSEEK_API_KEY。") from None
    if not value:
        raise RuntimeError("请先运行 set-deepseek-key，或设置 DEEPSEEK_API_KEY。")
    return value


async def complete(payload: dict, *, key: str | None = None) -> dict:
    key = key or api_key()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            for attempt in range(3):
                response = await client.post(API_URL, headers={"Authorization": f"Bearer {key}"}, json=payload)
                if response.status_code != 429 or attempt == 2:
                    break
                retry_after = response.headers.get("Retry-After")
                delay = int(retry_after) if retry_after and retry_after.isdecimal() else 2 ** attempt
                if delay > 10:
                    break
                await asyncio.sleep(delay)
    except httpx.RequestError:
        raise RuntimeError("无法连接 DeepSeek API 或请求超时。") from None
    if response.status_code == 401:
        raise RuntimeError("DeepSeek 拒绝了 API Key（HTTP 401）。请检查或更新凭据。")
    if not response.is_success:
        raise RuntimeError(f"DeepSeek API 请求失败（HTTP {response.status_code}）。")
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError("DeepSeek 返回了无法解析的响应。") from None
    return data


class InvalidModelJSON(RuntimeError):
    """The provider returned a response, but its content was truncated or invalid."""


async def ask_json(key: str, prompt: str, data: dict, max_tokens: int, *, model: str = MODEL) -> dict:
    response = await complete({
        "model": model,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
    }, key=key)
    try:
        choice = response["choices"][0]
        result = json.loads(choice["message"]["content"])
        if choice.get("finish_reason") == "length" or not isinstance(result, dict):
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise InvalidModelJSON("DeepSeek 没有返回完整的 JSON 对象。") from None
    return result
