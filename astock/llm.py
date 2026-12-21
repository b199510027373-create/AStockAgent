"""DeepSeek 调用（BYOK 会话隔离，ADR-0021）。

旧实现把 ``OpenAI`` 客户端和 ``_MODE`` 放在模块全局：只要会话 A 建过一次 client，
会话 B 的所有请求都会拿 A 的 key 去调用。这里改成按 :meth:`Credentials.fingerprint`
缓存 client —— 凭证不同必然不同实例，凭证相同才复用（含探活/模式记忆）。

另外所有对外文本（异常、测试连接结果）都过 :func:`astock.config.redact`，
避免 ``sk-...`` 明文进入界面、日志或 ``ds_chat`` 的错误回显。
"""

from __future__ import annotations

import os
import threading
from typing import Any, cast

import httpx
from openai import OpenAI

from .config import (
    DEFAULT_DEEPSEEK_BASE,
    Credentials,
    current_credentials,
    mask_secret,
    redact,
    remember_secret,
)

_PROXY = os.getenv("ASTOCK_LLM_PROXY", "http://127.0.0.1:7890")
_MODES = ("direct", "proxy")

#: 指纹 → (client, 上次成功的网络模式)
_CLIENTS: dict[str, tuple[OpenAI, str]] = {}
_CLIENT_LOCK = threading.RLock()
_CLIENTS_MAX = 8


def _build(mode: str, credentials: Credentials) -> OpenAI:
    creds = credentials.normalized()
    if not creds.has_deepseek:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY")
    remember_secret(creds.deepseek_api_key)
    if mode == "proxy":
        http_client = httpx.Client(proxy=_PROXY, timeout=60)
    else:
        # 绕过 Windows 系统代理，避免 Clash 等代理导致的 SSL EOF
        http_client = httpx.Client(trust_env=False, timeout=60)
    return OpenAI(
        api_key=creds.deepseek_api_key,
        base_url=creds.deepseek_base or DEFAULT_DEEPSEEK_BASE,
        http_client=cast(Any, http_client),
        max_retries=1,
    )


def _order(preferred: str | None) -> list[str]:
    order: list[str] = []
    if preferred in _MODES:
        order.append(preferred)
    order.extend(mode for mode in _MODES if mode != preferred)
    return order


def _store(fingerprint: str, client: OpenAI, mode: str) -> None:
    with _CLIENT_LOCK:
        if fingerprint not in _CLIENTS and len(_CLIENTS) >= _CLIENTS_MAX:
            _CLIENTS.pop(next(iter(_CLIENTS)), None)
        _CLIENTS[fingerprint] = (client, mode)


def _cached(fingerprint: str) -> tuple[OpenAI, str] | None:
    with _CLIENT_LOCK:
        return _CLIENTS.get(fingerprint)


def get_client(credentials: Credentials | None = None) -> OpenAI:
    """取当前凭证对应的 OpenAI 客户端；首次使用会探活（direct → proxy）。"""

    creds = (credentials or current_credentials()).normalized()
    if not creds.has_deepseek:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY")
    fingerprint = creds.deepseek_fingerprint()
    hit = _cached(fingerprint)
    if hit is not None:
        return hit[0]
    last_error: Exception | None = None
    for mode in _MODES:
        try:
            client = _build(mode, creds)
            # 轻量探活
            client.models.list()
            _store(fingerprint, client, mode)
            return client
        except Exception as exc:  # noqa: BLE001 - 逐个网络模式探活，失败换下一种
            last_error = exc
            continue
    raise RuntimeError(
        redact(f"DeepSeek 客户端初始化失败（直连/代理均不可用）：{last_error}")
    )


def chat(
    messages: list[dict],
    max_tokens: int = 1000,
    temperature: float = 0.2,
    model: str = "deepseek-chat",
    credentials: Credentials | None = None,
) -> str:
    """对话调用；凭证来自当前请求上下文（会话级 BYOK）。"""

    creds = (credentials or current_credentials()).normalized()
    if not creds.has_deepseek:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY")
    fingerprint = creds.deepseek_fingerprint()
    hit = _cached(fingerprint)
    preferred = hit[1] if hit is not None else None
    last_error: Exception | None = None
    for mode in _order(preferred):
        try:
            client = hit[0] if (hit is not None and mode == preferred) else _build(mode, creds)
            resp = client.chat.completions.create(
                model=model,
                messages=cast(Any, messages),
                max_tokens=max_tokens,
                temperature=temperature,
            )
            _store(fingerprint, client, mode)
            hit = (client, mode)
            return resp.choices[0].message.content or ""
        except Exception as exc:  # noqa: BLE001 - 逐个网络模式探活：SDK/网络异常统一换下一种模式重试
            last_error = exc
            continue
    raise RuntimeError(redact(f"DeepSeek 调用失败：{last_error}"))


def probe(credentials: Credentials | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
    """设置页「测试连接」：只看能否列出模型，不消耗对话额度。

    返回结构固定为 ``{ok, message, masked_key, base_url}``，message 已脱敏。
    """

    creds = (credentials or current_credentials()).normalized()
    masked = mask_secret(creds.deepseek_api_key) or "（未填写）"
    base = creds.deepseek_base or DEFAULT_DEEPSEEK_BASE
    if not creds.has_deepseek:
        return {
            "ok": False,
            "message": "未填写 DeepSeek API Key",
            "masked_key": masked,
            "base_url": base,
        }
    remember_secret(creds.deepseek_api_key)
    last_error: Exception | None = None
    for mode in _MODES:
        try:
            if mode == "proxy":
                http_client = httpx.Client(proxy=_PROXY, timeout=timeout)
            else:
                http_client = httpx.Client(trust_env=False, timeout=timeout)
            client = OpenAI(
                api_key=creds.deepseek_api_key,
                base_url=base,
                http_client=cast(Any, http_client),
                max_retries=0,
            )
            models = client.models.list()
            count = len(getattr(models, "data", []) or [])
            _store(creds.deepseek_fingerprint(), client, mode)
            return {
                "ok": True,
                "message": f"连接成功（{mode}，可见 {count} 个模型）",
                "masked_key": masked,
                "base_url": base,
            }
        except Exception as exc:  # noqa: BLE001 - 探活失败继续换网络模式
            last_error = exc
            continue
    return {
        "ok": False,
        "message": redact(f"连接失败：{last_error}"),
        "masked_key": masked,
        "base_url": base,
    }


def reset_clients() -> None:
    """清空按凭证缓存的客户端（测试用）。"""

    with _CLIENT_LOCK:
        _CLIENTS.clear()
