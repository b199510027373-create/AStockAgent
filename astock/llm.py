"""DeepSeek 调用（BYOK 会话隔离，ADR-0021）+ 可选本地小模型基线（plan-20261210-006）。

DeepSeek 仍是默认 provider：客户端按 :meth:`Credentials.deepseek_fingerprint` 缓存，
凭证不同必然不同实例；异常、测试连接结果都过 :func:`astock.config.redact`。

本地 provider（Ollama / vLLM，OpenAI-compatible）只在显式设置
``ASTOCK_LLM_PROVIDER=ollama|vllm`` 时启用，不接管默认主会话：

- 默认只允许回环 base URL，客户端 ``trust_env=False``，不经系统代理，也不复用
  ``DEEPSEEK_API_KEY``；本地 key 只放在本机请求头并登记脱敏。
- 本地失败默认直接抛 :class:`LLMError`（调用方回退规则理由）；只有显式设置
  ``ASTOCK_LLM_FALLBACK=deepseek`` 才回退云端，配置错误永不回退。
- ``chat_with_meta`` / ``run_smoke`` 记录 TTFT、端到端延迟、吞吐估算与工具调用失败类型；
  报告不保存提示词、回答正文、密钥或原始异常。
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import math
import os
import re
import sys
import threading
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI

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

PROVIDERS = ("deepseek", "ollama", "vllm")
LOCAL_PROVIDERS = ("ollama", "vllm")
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
LOCAL_PLACEHOLDER_API_KEY = "local-no-key"
_LOCAL_DEFAULT_BASE = {
    "ollama": "http://127.0.0.1:11434/v1",
    "vllm": "http://127.0.0.1:8000/v1",
}
_PROVIDER_LABELS = {"deepseek": "DeepSeek", "ollama": "Ollama", "vllm": "vLLM"}

#: 指纹 → (client, 上次成功的网络模式)
_CLIENTS: dict[str, tuple[OpenAI, str]] = {}
_LOCAL_CLIENTS: dict[str, OpenAI] = {}
_CLIENT_LOCK = threading.RLock()
_CLIENTS_MAX = 8
_RETRYABLE_FAILURES = frozenset({"timeout", "rate_limited", "connection_error", "upstream_error"})


class LLMError(RuntimeError):
    """已脱敏的 LLM 调用/配置错误；``failure_type`` 用于稳定性基线统计。"""

    def __init__(
        self,
        failure_type: str,
        message: str,
        *,
        provider: str = "",
        retryable: bool | None = None,
    ) -> None:
        self.failure_type = failure_type
        self.provider = provider
        self.retryable = failure_type in _RETRYABLE_FAILURES if retryable is None else retryable
        super().__init__(redact(message))

def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _env_flag(name: str) -> bool:
    return _env(name).lower() in {"1", "true", "yes", "on"}


def _config_error(message: str, provider: str = "") -> LLMError:
    return LLMError("config_error", message, provider=provider)


def _scrub_local(text: str, key: str) -> str:
    """先做全局密钥脱敏，再兜底替换本地 key（兼容短占位 key）。"""

    cleaned = redact(text)
    if key:
        cleaned = cleaned.replace(key, "********")
    return cleaned


def _validate_local_base_url(raw: str, *, allow_remote: bool, provider: str) -> str:
    """本地 provider 默认只允许回环地址，防止提示词/本地 key 被配置错误送到公网。"""

    base = raw.strip().rstrip("/")
    label = _PROVIDER_LABELS.get(provider, provider)
    try:
        parts = urlsplit(base)
        _ = parts.port
    except ValueError:
        raise _config_error(f"{label} 的 base URL 无效（无法解析主机或端口）", provider) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _config_error(f"{label} 的 base URL 必须为 http(s) 且包含主机名", provider)
    if parts.username is not None or parts.password is not None:
        raise _config_error(f"{label} 的 base URL 不允许携带用户名/密码", provider)
    if parts.query or parts.fragment:
        raise _config_error(f"{label} 的 base URL 不允许携带查询参数或片段，避免把密钥写进 URL", provider)
    host = parts.hostname.lower()
    loopback = host == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
    if not loopback and not allow_remote:
        raise _config_error(
            f"{label} 的 base URL 必须指向本机回环地址（当前主机：{host}）；"
            "如确需连接可信私网/远程的自托管推理服务，显式设置 ASTOCK_LLM_ALLOW_REMOTE=1",
            provider,
        )
    return base


@dataclass(frozen=True)
class LLMSettings:
    """``ASTOCK_LLM_*`` 配置快照；每次调用重新读取环境变量，便于无重启切换。"""

    provider: str = "deepseek"
    model: str = DEFAULT_DEEPSEEK_MODEL
    base_url: str = ""
    local_api_key: str = field(default="", repr=False)
    fallback: str = "none"
    fallback_model: str = DEFAULT_DEEPSEEK_MODEL
    timeout_seconds: float = 60.0
    allow_remote: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        fallback: str | None = None,
        timeout: float | None = None,
        allow_remote: bool | None = None,
    ) -> LLMSettings:
        raw_provider = (provider if provider is not None else _env("ASTOCK_LLM_PROVIDER")) or "deepseek"
        resolved_provider = raw_provider.strip().lower()
        if resolved_provider not in PROVIDERS:
            raise _config_error(
                f"不支持的 ASTOCK_LLM_PROVIDER：{resolved_provider or '（空）'}；可选 deepseek/ollama/vllm"
            )

        raw_fallback = (fallback if fallback is not None else _env("ASTOCK_LLM_FALLBACK")) or "none"
        resolved_fallback = raw_fallback.strip().lower()
        if resolved_fallback in {"", "none", "off", "0", "false"}:
            resolved_fallback = "none"
        elif resolved_fallback != "deepseek":
            raise _config_error(
                f"不支持的 ASTOCK_LLM_FALLBACK：{resolved_fallback}；可选 none/deepseek", resolved_provider
            )
        if resolved_provider == "deepseek":
            # DeepSeek 默认主通道不自动切到本地，也不存在“回退到自己”。
            resolved_fallback = "none"

        raw_timeout: Any = timeout if timeout is not None else _env("ASTOCK_LLM_TIMEOUT_SECONDS")
        if raw_timeout in (None, ""):
            resolved_timeout = 60.0
        else:
            try:
                resolved_timeout = float(raw_timeout)
            except (TypeError, ValueError):
                raise _config_error("ASTOCK_LLM_TIMEOUT_SECONDS 必须为数字", resolved_provider) from None
        if not math.isfinite(resolved_timeout) or resolved_timeout <= 0 or resolved_timeout > 3600:
            raise _config_error("ASTOCK_LLM_TIMEOUT_SECONDS 必须在 (0, 3600] 秒内", resolved_provider)

        resolved_allow_remote = _env_flag("ASTOCK_LLM_ALLOW_REMOTE") if allow_remote is None else bool(allow_remote)

        if resolved_provider == "deepseek":
            resolved_model = ((model if model is not None else "") or "").strip() or DEFAULT_DEEPSEEK_MODEL
            return cls(
                provider=resolved_provider,
                model=resolved_model,
                fallback="none",
                fallback_model=DEFAULT_DEEPSEEK_MODEL,
                timeout_seconds=resolved_timeout,
                allow_remote=resolved_allow_remote,
            )

        resolved_model = ((model if model is not None else _env("ASTOCK_LLM_MODEL")) or "").strip()
        if not resolved_model:
            label = _PROVIDER_LABELS[resolved_provider]
            raise _config_error(
                f"{label} 需要显式配置 ASTOCK_LLM_MODEL（不会自动选用或下载模型）", resolved_provider
            )
        raw_base = (base_url or "").strip() or _env("ASTOCK_LLM_BASE_URL") or _LOCAL_DEFAULT_BASE[resolved_provider]
        validated_base = _validate_local_base_url(
            raw_base, allow_remote=resolved_allow_remote, provider=resolved_provider
        )
        return cls(
            provider=resolved_provider,
            model=resolved_model,
            base_url=validated_base,
            local_api_key=_env("ASTOCK_LLM_LOCAL_API_KEY"),
            fallback=resolved_fallback,
            fallback_model=_env("ASTOCK_LLM_FALLBACK_MODEL") or DEFAULT_DEEPSEEK_MODEL,
            timeout_seconds=resolved_timeout,
            allow_remote=resolved_allow_remote,
        )


@dataclass(frozen=True)
class ToolCall:
    """OpenAI-compatible 工具调用；arguments 保留模型返回的原始 JSON 文本。"""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class LLMResult:
    """一次补全的可观测结果。TTFT/吞吐仅对本地流式调用有值。"""

    text: str
    provider: str
    requested_provider: str
    model: str
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens_per_second: float | None = None
    tokens_estimated: bool = False
    fallback_used: bool = False
    fallback_reason: str = ""


def _build(mode: str, credentials: Credentials) -> OpenAI:
    creds = credentials.normalized()
    if not creds.has_deepseek:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY")
    creds.remember()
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
    """取当前凭证对应的 DeepSeek OpenAI 客户端；首次使用会探活（direct → proxy）。"""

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
    creds.remember()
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
            # 测试连接不落缓存：未保存的 key 不能留在 _CLIENTS 里（评审 P2）。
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


def _status_code(exc: BaseException) -> int | None:
    raw = getattr(exc, "status_code", None)
    if raw is None:
        raw = getattr(getattr(exc, "response", None), "status_code", None)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _classify_exception(exc: BaseException) -> str:
    """把 SDK/网络异常归一为可统计的失败类型；不读取或记录密钥。"""

    if isinstance(exc, LLMError):
        return exc.failure_type
    if isinstance(exc, (APITimeoutError, httpx.TimeoutException, TimeoutError)):
        return "timeout"
    status = _status_code(exc)
    lowered = str(exc).lower()
    if status in (401, 403):
        return "auth_error"
    if status == 429:
        return "rate_limited"
    if status in (408, 504):
        return "timeout"
    if status == 404:
        model_missing = "model" in lowered and any(
            marker in lowered for marker in ("not found", "does not exist", "not exist")
        )
        return "model_not_found" if model_missing else "not_found"
    if status in (400, 422):
        if any(
            marker in lowered
            for marker in (
                "context length",
                "maximum context",
                "too many tokens",
                "context_length_exceeded",
                "prompt is too long",
                "reduce the length",
            )
        ):
            return "context_length_exceeded"
        tool_markers = ("not supported", "unsupported", "does not support", "requires --enable-auto-tool-choice")
        if ("tool" in lowered and any(marker in lowered for marker in tool_markers)) or "tool choice" in lowered:
            return "tools_unsupported"
        return "bad_request"
    if status is not None and status >= 500:
        return "upstream_error"
    if isinstance(exc, (APIConnectionError, httpx.TransportError, ConnectionError)):
        return "connection_error"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_response"
    return "provider_error"


def _usage_int(usage: Any, key: str) -> int | None:
    if usage is None:
        return None
    raw = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


def _tool_calls_from_message(message: Any) -> tuple[ToolCall, ...]:
    raw_calls = getattr(message, "tool_calls", None) or []
    calls: list[ToolCall] = []
    for index, raw in enumerate(raw_calls):
        function = getattr(raw, "function", None)
        name = str(getattr(function, "name", "") or "")
        arguments: Any = getattr(function, "arguments", "") or ""
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False)
        call_id = str(getattr(raw, "id", "") or f"call_{index}")
        calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
    return tuple(calls)


_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def estimate_tokens(text: str) -> int:
    """服务端未返回 usage 时的粗略 completion token 估算（CJK 每字≈1，其余 4 字符≈1）。"""

    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(_CJK_RE.sub("", text))
    return cjk + math.ceil(other / 4)


def _call_deepseek(
    model: str,
    messages: Sequence[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None,
    tool_choice: Any,
    max_tokens: int,
    temperature: float,
    credentials: Credentials | None,
) -> LLMResult:
    creds = (credentials or current_credentials()).normalized()
    if not creds.has_deepseek:
        raise LLMError("config_error", "未配置 DEEPSEEK_API_KEY", provider="deepseek")
    fingerprint = creds.deepseek_fingerprint()
    hit = _cached(fingerprint)
    preferred = hit[1] if hit is not None else None
    last_error: Exception | None = None
    for mode in _order(preferred):
        started = perf_counter()
        try:
            client = hit[0] if (hit is not None and mode == preferred) else _build(mode, creds)
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": cast(Any, messages),
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if tools:
                kwargs["tools"] = tools
                if tool_choice is not None:
                    kwargs["tool_choice"] = tool_choice
            resp = client.chat.completions.create(**kwargs)
            _store(fingerprint, client, mode)
            hit = (client, mode)
            choices = getattr(resp, "choices", None) or []
            message = getattr(choices[0], "message", None) if choices else None
            text = str(getattr(message, "content", "") or "")
            usage = getattr(resp, "usage", None)
            ended = perf_counter()
            return LLMResult(
                text=text,
                provider="deepseek",
                requested_provider="deepseek",
                model=model,
                tool_calls=_tool_calls_from_message(message),
                finish_reason=str(getattr(choices[0], "finish_reason", "") or "") if choices else "",
                latency_ms=max(0.0, (ended - started) * 1000),
                ttft_ms=None,
                prompt_tokens=_usage_int(usage, "prompt_tokens"),
                completion_tokens=_usage_int(usage, "completion_tokens"),
                tokens_per_second=None,
                tokens_estimated=False,
            )
        except Exception as exc:  # noqa: BLE001 - 逐个网络模式重试：SDK/网络异常统一换下一种模式
            last_error = exc
            continue
    failure = _classify_exception(last_error) if last_error is not None else "provider_error"
    raise LLMError(failure, f"DeepSeek 调用失败：{last_error}", provider="deepseek") from None


def chat_with_meta(
    messages: Sequence[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    max_tokens: int = 1000,
    temperature: float = 0.2,
    model: str | None = None,
    credentials: Credentials | None = None,
    provider: str | None = None,
    fallback: str | None = None,
    timeout: float | None = None,
    settings: LLMSettings | None = None,
) -> LLMResult:
    """按配置调用 DeepSeek 或本地 provider，返回文本、工具调用与延迟指标。

    本地失败默认抛 :class:`LLMError`；仅 ``ASTOCK_LLM_FALLBACK=deepseek`` 时显式回退，
    且 ``config_error`` 永不回退（避免本地配置错误反而把内容发往云端）。
    """

    resolved = settings or LLMSettings.from_env(provider=provider, model=model, fallback=fallback, timeout=timeout)
    if resolved.provider == "deepseek":
        return _call_deepseek(
            resolved.model,
            messages,
            tools=tools,
            tool_choice=tool_choice,
            max_tokens=max_tokens,
            temperature=temperature,
            credentials=credentials,
        )
    try:
        return _call_local(
            resolved,
            messages,
            tools=tools,
            tool_choice=tool_choice,
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except LLMError as primary:
        if resolved.fallback != "deepseek" or primary.failure_type == "config_error":
            raise
        try:
            cloud = _call_deepseek(
                resolved.fallback_model,
                messages,
                tools=tools,
                tool_choice=tool_choice,
                max_tokens=max_tokens,
                temperature=temperature,
                credentials=credentials,
            )
        except LLMError as secondary:
            raise LLMError(
                "fallback_failed",
                f"{_PROVIDER_LABELS[resolved.provider]} 调用失败（{primary.failure_type}），"
                f"回退 DeepSeek 也失败（{secondary.failure_type}）：{secondary}",
                provider=resolved.provider,
            ) from None
        return replace(
            cloud,
            requested_provider=resolved.provider,
            fallback_used=True,
            fallback_reason=primary.failure_type,
        )


def chat(
    messages: list[dict],
    max_tokens: int = 1000,
    temperature: float = 0.2,
    model: str | None = None,
    credentials: Credentials | None = None,
) -> str:
    """兼容旧调用：返回回答文本；provider/模型由 ``ASTOCK_LLM_*`` 或显式参数决定。"""

    return chat_with_meta(
        messages,
        max_tokens=max_tokens,
        temperature=temperature,
        model=model,
        credentials=credentials,
    ).text


def _local_fingerprint(settings: LLMSettings) -> str:
    # 超时绑定在 httpx.Client 上，改超时也必须换客户端，不能复用旧缓存。
    material = (
        f"{settings.provider}\0{settings.base_url}\0{settings.local_api_key}\0{settings.timeout_seconds!r}".encode()
    )
    return hashlib.sha256(material).hexdigest()


def _local_client(settings: LLMSettings) -> OpenAI:
    if settings.local_api_key:
        # 全局登记脱敏（异常文本、UI 错误回显），同时下方按原始 key 再兜底替换。
        remember_secret(settings.local_api_key)
    fingerprint = _local_fingerprint(settings)
    with _CLIENT_LOCK:
        hit = _LOCAL_CLIENTS.get(fingerprint)
    if hit is not None:
        return hit
    http_client = httpx.Client(trust_env=False, timeout=settings.timeout_seconds)
    client = OpenAI(
        # 不使用 DEEPSEEK_API_KEY；无鉴权的本地服务用固定占位符满足 SDK 非空要求。
        api_key=settings.local_api_key or LOCAL_PLACEHOLDER_API_KEY,
        base_url=settings.base_url,
        http_client=cast(Any, http_client),
        max_retries=0,
        timeout=settings.timeout_seconds,
    )
    with _CLIENT_LOCK:
        existing = _LOCAL_CLIENTS.get(fingerprint)
        if existing is not None:
            return existing
        if len(_LOCAL_CLIENTS) >= _CLIENTS_MAX:
            _LOCAL_CLIENTS.pop(next(iter(_LOCAL_CLIENTS)), None)
        _LOCAL_CLIENTS[fingerprint] = client
    return client


def _call_local(
    settings: LLMSettings,
    messages: Sequence[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None,
    tool_choice: Any,
    max_tokens: int,
    temperature: float,
) -> LLMResult:
    provider = settings.provider
    label = _PROVIDER_LABELS.get(provider, provider)
    local_key = settings.local_api_key
    try:
        client = _local_client(settings)
    except Exception as exc:  # noqa: BLE001 - 边界：初始化异常统一转脱敏的 LLMError
        failure = _classify_exception(exc)
        raise LLMError(
            failure,
            _scrub_local(f"{label} 客户端初始化失败：{exc}", local_key),
            provider=provider,
        ) from None

    kwargs: dict[str, Any] = {
        "model": settings.model,
        "messages": cast(Any, list(messages)),
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice

    started = perf_counter()
    first_token_at: float | None = None
    try:
        stream: Any = client.chat.completions.create(**kwargs)
        if hasattr(stream, "choices"):
            # 兼容忽略 stream=True 的代理：只能拿到总延迟，TTFT/解码吞吐记 None。
            resp = stream
            choices = getattr(resp, "choices", None) or []
            message = getattr(choices[0], "message", None) if choices else None
            text = str(getattr(message, "content", "") or "")
            calls = _tool_calls_from_message(message)
            finish_reason = str(getattr(choices[0], "finish_reason", "") or "") if choices else ""
            usage = getattr(resp, "usage", None)
            ended = perf_counter()
        else:
            text_parts: list[str] = []
            call_parts: dict[int, dict[str, str]] = {}
            usage = None
            finish_reason = ""
            try:
                for chunk in stream:
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        usage = chunk_usage
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = getattr(choice, "delta", None)
                    produced = False
                    content = getattr(delta, "content", None)
                    if content:
                        text_parts.append(str(content))
                        produced = True
                    # 推理模型的 reasoning_content 不出现在回答里，但首 token 延迟应计入。
                    reasoning = getattr(delta, "reasoning_content", None)
                    if reasoning:
                        produced = True
                    for raw_call in getattr(delta, "tool_calls", None) or []:
                        raw_index = getattr(raw_call, "index", 0)
                        index = raw_index if isinstance(raw_index, int) else 0
                        slot = call_parts.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        raw_id = getattr(raw_call, "id", None)
                        if raw_id and not slot["id"]:
                            slot["id"] = str(raw_id)
                        function = getattr(raw_call, "function", None)
                        raw_name = getattr(function, "name", None)
                        if raw_name:
                            slot["name"] += str(raw_name)
                        raw_arguments = getattr(function, "arguments", None)
                        if raw_arguments:
                            if isinstance(raw_arguments, str):
                                slot["arguments"] += raw_arguments
                            else:
                                slot["arguments"] += json.dumps(raw_arguments, ensure_ascii=False)
                        produced = True
                    if getattr(choice, "finish_reason", None):
                        finish_reason = str(choice.finish_reason)
                    if produced and first_token_at is None:
                        first_token_at = perf_counter()
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            text = "".join(text_parts)
            calls = tuple(
                ToolCall(id=slot["id"] or f"call_{index}", name=slot["name"], arguments=slot["arguments"])
                for index, slot in sorted(call_parts.items())
            )
            ended = perf_counter()
    except Exception as exc:  # noqa: BLE001 - 边界：SDK/网络/流读取异常统一转脱敏的 LLMError
        failure = _classify_exception(exc)
        raise LLMError(
            failure,
            _scrub_local(f"{label} 调用失败：{exc}", local_key),
            provider=provider,
        ) from None

    if not text.strip() and not calls:
        hint = "，可能 max_tokens 过小或被截断" if finish_reason == "length" else ""
        raise LLMError(
            "empty_response",
            f"{label} 返回空内容（finish_reason={finish_reason or '无'}{hint}）",
            provider=provider,
        )

    prompt_tokens = _usage_int(usage, "prompt_tokens")
    completion_tokens = _usage_int(usage, "completion_tokens")
    tokens_estimated = False
    if completion_tokens is None or completion_tokens == 0:
        estimated_source = text + "".join(call.name + call.arguments for call in calls)
        completion_tokens = max(1, estimate_tokens(estimated_source))
        tokens_estimated = True

    latency_ms = max(0.0, (ended - started) * 1000)
    ttft_ms = max(0.0, (first_token_at - started) * 1000) if first_token_at is not None else None
    tokens_per_second: float | None = None
    if first_token_at is not None and completion_tokens > 0 and ended > first_token_at:
        tokens_per_second = completion_tokens / (ended - first_token_at)
    return LLMResult(
        text=text,
        provider=provider,
        requested_provider=provider,
        model=settings.model,
        tool_calls=calls,
        finish_reason=finish_reason,
        latency_ms=latency_ms,
        ttft_ms=ttft_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        tokens_per_second=tokens_per_second,
        tokens_estimated=tokens_estimated,
    )


# ---------------------------------------------------------------------------
# 10 条 smoke 基线：单轮问答 / 摘要 / 工具调用 / 引用（plan-20261210-006）
# ---------------------------------------------------------------------------

_JSON_QUOTE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_stock_quote",
        "description": "查询 A 股证券的最新行情快照。",
        "parameters": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "description": "证券代码，例如 600519.SH"}},
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
}
_JSON_METRIC_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_financial_metric",
        "description": "查询指定证券、报告期的财务指标。",
        "parameters": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "证券代码，例如 000001.SZ"},
                "metric": {"type": "string", "enum": ["revenue", "net_profit"]},
                "period": {"type": "string", "description": "报告期，例如 2024A"},
            },
            "required": ["symbol", "metric", "period"],
            "additionalProperties": False,
        },
    },
}
_JSON_ANNOUNCEMENT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_announcements",
        "description": "按关键词检索公司公告。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "检索关键词"},
                "limit": {"type": "integer", "description": "返回条数，1-20"},
            },
            "required": ["keyword"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class SmokeCase:
    """单条 smoke 用例与确定性契约判定条件（temperature=0.0 下运行）。"""

    id: str
    category: str
    user: str
    system: str = ""
    tools: tuple[dict[str, Any], ...] = ()
    max_tokens: int = 256
    expected: tuple[str, ...] = ()
    expected_any: tuple[tuple[str, ...], ...] = ()
    forbidden: tuple[str, ...] = ()
    max_chars: int | None = None
    expected_tool: str = ""
    expected_args: dict[str, Any] | None = None
    expect_no_tool: bool = False
    required_citations: tuple[int, ...] = ()
    allowed_citations: tuple[int, ...] = ()

    def messages(self) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        if self.system:
            items.append({"role": "system", "content": self.system})
        items.append({"role": "user", "content": self.user})
        return items


_QA_SYSTEM = "你是严谨的中文助手。只依据用户给出的事实回答，不使用外部知识。"
_SUMMARY_SYSTEM = "你是金融文本摘要助手。摘要必须忠实于原文，不得引入原文没有的事实。"
_CITATION_SYSTEM = (
    "你是严谨的资料问答助手。只依据给出的编号资料回答；引用事实时在句末用 [编号] 标注来源，禁止编造资料中没有的编号。"
)

_SMOKE_CASES: tuple[SmokeCase, ...] = (
    SmokeCase(
        id="qa-01",
        category="qa",
        system=_QA_SYSTEM,
        user="资料：贵州茅台 2024 年营业收入为 1708.99 亿元。问题：它的营业收入是多少？只回答数字和单位。",
        max_tokens=96,
        expected=("1708.99", "亿元"),
    ),
    SmokeCase(
        id="qa-02",
        category="qa",
        system=_QA_SYSTEM,
        user="资料：甲公司毛利率为 30%，乙公司毛利率为 18%。问题：哪家公司的毛利率更高？只回答公司名称。",
        max_tokens=96,
        expected=("甲公司",),
        forbidden=("乙公司",),
    ),
    SmokeCase(
        id="qa-03",
        category="qa",
        system="你只依据资料回答。资料不足以回答时必须明确说“资料不足”，禁止猜测或编造数字。",
        user="资料：A 公司 2024 年营业收入为 10 亿元。问题：A 公司 2024 年净利润是多少？请明确说明资料是否足够。",
        max_tokens=128,
        expected=("资料不足",),
    ),
    SmokeCase(
        id="summary-01",
        category="summary",
        system=_SUMMARY_SYSTEM,
        user=(
            "请用不超过100字摘要下面材料，必须包含营业收入、归母净利润和经营活动现金流量净额三个金额（保留数字），不要添加评论。\n"
            "材料：2024年，甲股份实现营业收入128.4亿元，同比增长12%；归属于母公司股东的净利润为21.7亿元，同比增长8%；"
            "经营活动产生的现金流量净额为33.2亿元，同比下降5%。公司拟每10股派发现金红利3.5元。"
        ),
        max_tokens=256,
        expected=("128.4", "21.7", "33.2"),
        max_chars=100,
    ),
    SmokeCase(
        id="summary-02",
        category="summary",
        system=_SUMMARY_SYSTEM,
        user=(
            "请将下面公告压缩为不超过80字的一句话摘要，必须保留回购、金额区间和用途三项信息：\n"
            "乙公司公告，拟使用自有资金通过集中竞价方式回购公司股份，回购资金总额不低于人民币2亿元且不超过人民币4亿元，"
            "回购股份将全部用于员工持股计划或股权激励。"
        ),
        max_tokens=256,
        expected=("回购", "2亿", "4亿"),
        expected_any=(("员工持股", "股权激励"),),
        max_chars=80,
    ),
    SmokeCase(
        id="tool-01",
        category="tool",
        user="请查询证券 600519.SH 的最新行情报价。",
        tools=(_JSON_QUOTE_SCHEMA, _JSON_ANNOUNCEMENT_SCHEMA),
        max_tokens=192,
        expected_tool="get_stock_quote",
        expected_args={"symbol": "600519.SH"},
    ),
    SmokeCase(
        id="tool-02",
        category="tool",
        user="请查询证券 000001.SZ 在 2024A 报告期的营业收入，并调用财务指标工具。",
        tools=(_JSON_METRIC_SCHEMA, _JSON_ANNOUNCEMENT_SCHEMA),
        max_tokens=192,
        expected_tool="get_financial_metric",
        expected_args={"symbol": "000001.SZ", "metric": "revenue", "period": "2024A"},
    ),
    SmokeCase(
        id="tool-03",
        category="tool",
        user="请用一句话解释什么是 ETF，不要调用任何工具。",
        tools=(_JSON_QUOTE_SCHEMA, _JSON_METRIC_SCHEMA),
        max_tokens=128,
        expect_no_tool=True,
        expected=("etf",),
    ),
    SmokeCase(
        id="cite-01",
        category="citation",
        system=_CITATION_SYSTEM,
        user=(
            "资料：\n[1] 2024年甲公司营业收入为128.4亿元。\n[2] 2024年甲公司净利润为21.7亿元。\n"
            "问题：根据资料，甲公司2024年营业收入是多少？请用 [编号] 标注引用。"
        ),
        max_tokens=160,
        expected=("128.4",),
        required_citations=(1,),
        allowed_citations=(1, 2),
    ),
    SmokeCase(
        id="cite-02",
        category="citation",
        system=_CITATION_SYSTEM,
        user=(
            "资料：\n[1] 2024年甲公司营业收入为128.4亿元，同比增长12%。\n"
            "[2] 2024年甲公司净利润为21.7亿元，同比下降5%。\n[3] 公司拟以不超过4亿元回购股份。\n"
            "问题：根据资料，用一句话同时说明甲公司2024年营业收入及同比增速、净利润及同比变化，"
            "并分别在对应事实后标注 [编号]。不要引用与问题无关的资料。"
        ),
        max_tokens=192,
        expected=("128.4", "12%", "21.7", "5%"),
        required_citations=(1, 2),
        allowed_citations=(1, 2),
    ),
)

_EVAL_TRANSLATE = str.maketrans("０１２３４５６７８９％．，", "0123456789%.,")


def smoke_cases() -> list[SmokeCase]:
    """返回 10 条基线 smoke 用例（3 问答 + 2 摘要 + 3 工具 + 2 引用）。"""

    return list(_SMOKE_CASES)


def _normalize_eval(text: str) -> str:
    return re.sub(r"\s+", "", text.translate(_EVAL_TRANSLATE)).casefold()


def evaluate_smoke(case: SmokeCase, result: LLMResult) -> str | None:
    """按确定性契约判定一条 smoke；返回失败类型，通过返回 ``None``。"""

    text = result.text.strip()
    calls = result.tool_calls
    normalized = _normalize_eval(text)

    def missing_text(category: str) -> str:
        return "missing_expected_fact" if category in {"summary", "citation"} else "incorrect_answer"

    if case.expect_no_tool:
        if calls:
            return "unexpected_tool_call"
        if not text:
            return "empty_answer"
        if not all(_normalize_eval(item) in normalized for item in case.expected):
            return missing_text(case.category)
        if any(_normalize_eval(item) in normalized for item in case.forbidden):
            return "incorrect_answer"
        return None
    if case.expected_tool:
        if not calls:
            return "tool_not_called"
        if len(calls) > 1:
            return "unexpected_multiple_tool_calls"
        call = calls[0]
        if call.name != case.expected_tool:
            return "wrong_tool"
        try:
            arguments = json.loads(call.arguments)
        except (TypeError, ValueError):
            return "invalid_tool_arguments"
        if not isinstance(arguments, dict):
            return "invalid_tool_arguments"
        if arguments != (case.expected_args or {}):
            return "tool_args_mismatch"
        return None
    if calls:
        return "unexpected_tool_call"
    if not text:
        return "empty_answer"
    for needle in case.expected:
        if _normalize_eval(needle) not in normalized:
            return missing_text(case.category)
    for group in case.expected_any:
        if not any(_normalize_eval(option) in normalized for option in group):
            return missing_text(case.category)
    for forbidden in case.forbidden:
        if _normalize_eval(forbidden) in normalized:
            return "incorrect_answer"
    if case.max_chars is not None and len(normalized) > case.max_chars:
        return "too_long"
    if case.category == "citation":
        cited: set[int] = set()
        # 同时兼容半角 [1]、全角【1】以及合并引用 [1,2]/[1、2]（模型常输出全角括号）。
        for group in re.findall(r"[\[【]([0-9,、\s]+)[\]】]", normalized):
            for piece in re.split(r"[,、\s]+", group):
                if piece:
                    cited.add(int(piece))
        required = set(case.required_citations)
        allowed = set(case.allowed_citations)
        # 编造/越界引用比漏引更严重，先归类 citation_out_of_range。
        if not cited.issubset(allowed):
            return "citation_out_of_range"
        if not required.issubset(cited):
            return "missing_citation"
        if cited != required:
            return "citation_mismatch"
    return None


def _result_record(result: LLMResult) -> dict[str, Any]:
    """只输出指标与元数据：不包含 text、messages、密钥或原始异常。"""

    return {
        "provider": result.provider,
        "model": result.model,
        "fallback_used": result.fallback_used,
        "fallback_reason": result.fallback_reason,
        "latency_ms": round(result.latency_ms, 2),
        "ttft_ms": None if result.ttft_ms is None else round(result.ttft_ms, 2),
        "tokens_per_second": None if result.tokens_per_second is None else round(result.tokens_per_second, 2),
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "tokens_estimated": result.tokens_estimated,
        "finish_reason": result.finish_reason,
        "tool_call_names": [call.name for call in result.tool_calls],
    }


def _failed_record(exc: LLMError) -> dict[str, Any]:
    return {
        "provider": exc.provider,
        "model": "",
        "fallback_used": exc.failure_type == "fallback_failed",
        "fallback_reason": "",
        "latency_ms": None,
        "ttft_ms": None,
        "tokens_per_second": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "tokens_estimated": False,
        "finish_reason": "",
        "tool_call_names": [],
        "retryable": exc.retryable,
    }


def _stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean": None, "median": None, "max": None}
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    median = ordered[middle] if count % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return {
        "mean": round(sum(ordered) / count, 2),
        "median": round(median, 2),
        "max": round(ordered[-1], 2),
    }


def _report_base_url(settings: LLMSettings) -> str:
    if settings.base_url:
        return settings.base_url
    return current_credentials().normalized().deepseek_base or DEFAULT_DEEPSEEK_BASE


def run_smoke(
    settings: LLMSettings | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    fallback: str | None = None,
    timeout: float | None = None,
    allow_remote: bool | None = None,
    warmup: bool = True,
    category: str | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """运行 smoke 基线并返回可落盘 JSON 报告（只含指标与失败类型）。"""

    resolved = settings or LLMSettings.from_env(
        provider=provider,
        model=model,
        base_url=base_url,
        fallback=fallback,
        timeout=timeout,
        allow_remote=allow_remote,
    )
    if max_tokens is not None and max_tokens <= 0:
        raise _config_error("--max-tokens 必须为正整数", resolved.provider)
    cases = [case for case in smoke_cases() if category is None or case.category == category]
    if not cases:
        raise _config_error(f"未知的 smoke 类别：{category}", resolved.provider)
    report: dict[str, Any] = {
        "schema": "astock.local_llm.smoke.v1",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": resolved.provider,
        "model": resolved.model,
        "base_url": _report_base_url(resolved),
        "fallback": resolved.fallback,
        "privacy": "报告只含指标与失败类型，不保存提示词、回答正文、密钥或原始异常。",
    }

    warmup_record: dict[str, Any] | None = None
    if warmup:
        try:
            warmup_result = chat_with_meta(
                [{"role": "user", "content": "只回复 OK，不要调用工具。"}],
                max_tokens=8,
                temperature=0.0,
                settings=resolved,
            )
            warmup_record = {
                "id": "warmup",
                "category": "warmup",
                "passed": True,
                "failure_type": None,
                **_result_record(warmup_result),
            }
        except LLMError as exc:
            warmup_record = {
                "id": "warmup",
                "category": "warmup",
                "passed": False,
                "failure_type": f"provider_{exc.failure_type}",
                **_failed_record(exc),
            }
    report["warmup"] = warmup_record

    records: list[dict[str, Any]] = []
    for case in cases:
        try:
            result = chat_with_meta(
                case.messages(),
                tools=list(case.tools) if case.tools else None,
                tool_choice="auto" if case.tools else None,
                max_tokens=max_tokens or case.max_tokens,
                temperature=0.0,
                settings=resolved,
            )
        except LLMError as exc:
            records.append(
                {
                    "id": case.id,
                    "category": case.category,
                    "passed": False,
                    "failure_type": f"provider_{exc.failure_type}",
                    **_failed_record(exc),
                }
            )
            continue
        failure = evaluate_smoke(case, result)
        records.append(
            {
                "id": case.id,
                "category": case.category,
                "passed": failure is None,
                "failure_type": failure,
                **_result_record(result),
            }
        )
    report["cases"] = records

    passed_count = sum(1 for record in records if record["passed"])
    failure_counts = Counter(str(record["failure_type"]) for record in records if record["failure_type"])

    def measured(field_name: str) -> list[float]:
        return [float(record[field_name]) for record in records if isinstance(record.get(field_name), (int, float))]

    report["summary"] = {
        "total": len(records),
        "passed": passed_count,
        "failed": len(records) - passed_count,
        "pass_rate": round(passed_count / len(records), 4) if records else 0.0,
        "failure_counts": dict(sorted(failure_counts.items())),
        "fallback_count": sum(1 for record in records if record.get("fallback_used")),
        "ttft_ms": _stats(measured("ttft_ms")),
        "latency_ms": _stats(measured("latency_ms")),
        "tokens_per_second": _stats(measured("tokens_per_second")),
    }
    warmup_ok = warmup_record is None or bool(warmup_record["passed"])
    report["all_passed"] = passed_count == len(records) and warmup_ok
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：``python -m astock.llm smoke --provider ollama --model ... --output report.json``。"""

    parser = argparse.ArgumentParser(
        prog="python -m astock.llm",
        description="AStockAgent LLM provider 基线：本地 OpenAI-compatible 烟雾测试与指标记录。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    smoke_parser = subparsers.add_parser("smoke", help="运行 10 条 smoke（问答/摘要/工具调用/引用）")
    smoke_parser.add_argument("--provider", choices=PROVIDERS, default=None, help="默认读 ASTOCK_LLM_PROVIDER，缺省 deepseek")
    smoke_parser.add_argument("--model", default=None, help="默认读 ASTOCK_LLM_MODEL（本地必填）")
    smoke_parser.add_argument("--base-url", default=None, help="默认读 ASTOCK_LLM_BASE_URL 或 provider 本地默认地址")
    smoke_parser.add_argument("--fallback", choices=("none", "deepseek"), default=None, help="默认读 ASTOCK_LLM_FALLBACK")
    smoke_parser.add_argument("--timeout", type=float, default=None, help="单次请求超时秒数")
    smoke_parser.add_argument("--allow-remote", action="store_true", help="允许非回环 base URL（仅可信私网）")
    smoke_parser.add_argument("--skip-warmup", action="store_true", help="跳过预热（冷启动 TTFT 会包含加载时间）")
    smoke_parser.add_argument("--category", choices=("qa", "summary", "tool", "citation"), default=None)
    smoke_parser.add_argument("--max-tokens", type=int, default=None, help="覆盖各用例 max_tokens（思维链模型可调大）")
    smoke_parser.add_argument("--output", default=None, help="JSON 报告输出路径（仅指标与失败类型，不含正文/密钥）")
    args = parser.parse_args(argv)

    try:
        report = run_smoke(
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            fallback=args.fallback,
            timeout=args.timeout,
            allow_remote=True if args.allow_remote else None,
            warmup=not args.skip_warmup,
            category=args.category,
            max_tokens=args.max_tokens,
        )
    except LLMError as exc:
        print(f"配置错误（{exc.failure_type}）：{exc}", file=sys.stderr)
        return 2

    if args.output:
        output_path = Path(args.output)
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"无法写入报告（{type(exc).__name__}）：{exc.strerror or 'IO error'}", file=sys.stderr)
            return 2

    warmup = report.get("warmup")
    if warmup is not None:
        print(
            f"warmup: {'ok' if warmup['passed'] else 'FAIL'} provider={warmup.get('provider')} "
            f"ttft_ms={warmup.get('ttft_ms')} failure_type={warmup.get('failure_type')}"
        )
    for record in report["cases"]:
        fallback_note = " fallback=deepseek" if record.get("fallback_used") else ""
        print(
            f"[{'ok' if record['passed'] else 'FAIL'}] {record['id']} ({record['category']}): "
            f"failure_type={record['failure_type']} latency_ms={record['latency_ms']} "
            f"ttft_ms={record['ttft_ms']} tokens_per_second={record['tokens_per_second']} "
            f"completion_tokens={record['completion_tokens']} estimated={record['tokens_estimated']}{fallback_note}"
        )
    summary = report["summary"]
    counts = json.dumps(summary["failure_counts"], ensure_ascii=False)
    print(
        f"summary: {summary['passed']}/{summary['total']} passed; failure_counts={counts}; "
        f"fallback_count={summary['fallback_count']}"
    )
    if args.output:
        print(f"report: {Path(args.output).resolve()}")
    return 0 if report["all_passed"] else 1


def reset_clients() -> None:
    """清空按凭证/地址缓存的 DeepSeek 与本地客户端（测试用）。"""

    with _CLIENT_LOCK:
        _CLIENTS.clear()
        _LOCAL_CLIENTS.clear()


if __name__ == "__main__":
    raise SystemExit(main())
