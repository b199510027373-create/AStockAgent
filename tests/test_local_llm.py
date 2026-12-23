"""本地小模型 provider、回退策略、隐私边界与 10 条 smoke 基线（plan-20261210-006）。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import astock.config as cfg
from astock import llm as llm_mod

LOCAL_KEY = "local-e2e-secret-123456"
# 仅测试夹具；拆分前缀，避免公开仓库密钥扫描把虚构字符串误判为真实 key。
CLOUD_KEY = "sk-" + "cloud-deepseek-secret-987654"
LOCAL_MODEL = "qwen2.5:14b-instruct-q4_K_M"


class _StatusError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self.closed = False

    def __iter__(self) -> Iterator[Any]:
        return iter(self._chunks)

    def close(self) -> None:
        self.closed = True


def _delta_chunk(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls: list[Any] | None = None,
    finish_reason: str | None = None,
    usage: Any = None,
    empty_choices: bool = False,
) -> Any:
    choice = SimpleNamespace(
        delta=SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=tool_calls or []),
        finish_reason=finish_reason,
    )
    return SimpleNamespace(choices=[] if empty_choices else [choice], usage=usage)


def _tool_delta(index: int, *, call_id: str | None = None, name: str | None = None, args: str | None = None) -> Any:
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=args),
    )


def _usage(prompt: int, completion: int) -> Any:
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)


def _text_stream(
    text: str,
    *,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    include_usage: bool = True,
) -> _FakeStream:
    chunks = [_delta_chunk(), _delta_chunk(content=text[:1])]
    if text[1:]:
        chunks.append(_delta_chunk(content=text[1:], finish_reason="stop"))
    else:
        chunks.append(_delta_chunk(content="", finish_reason="stop"))
    if include_usage:
        chunks.append(_delta_chunk(empty_choices=True, usage=_usage(prompt_tokens, completion_tokens)))
    return _FakeStream(chunks)


def _tool_stream(
    call_id: str,
    name: str,
    args: str,
    *,
    prompt_tokens: int = 12,
    completion_tokens: int = 6,
) -> _FakeStream:
    return _FakeStream(
        [
            _delta_chunk(),
            _delta_chunk(tool_calls=[_tool_delta(0, call_id=call_id, name=name, args=args[:4])]),
            _delta_chunk(tool_calls=[_tool_delta(0, args=args[4:])], finish_reason="tool_calls"),
            _delta_chunk(empty_choices=True, usage=_usage(prompt_tokens, completion_tokens)),
        ]
    )


def _install_fake(monkeypatch: pytest.MonkeyPatch, responder: Callable[[Any, dict[str, Any]], Any]) -> list[Any]:
    """替换 llm.OpenAI：保留 SDK 构造参数并记录每次 create 请求。"""

    created: list[Any] = []

    class _Fake:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.api_key = kwargs["api_key"]
            self.base_url = kwargs.get("base_url", "")
            self.http_client = kwargs.get("http_client")
            self.calls: list[dict[str, Any]] = []
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
            created.append(self)

        def _create(self, **kwargs: Any) -> Any:
            self.calls.append(kwargs)
            return responder(self, kwargs)

    monkeypatch.setattr(llm_mod, "OpenAI", _Fake)
    return created


@pytest.fixture(autouse=True)
def _clean_llm_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in list(cfg.os.environ):
        if name.startswith("ASTOCK_LLM_") and name != "ASTOCK_LLM_PROXY":
            monkeypatch.delenv(name, raising=False)
    cfg.forget_secrets()
    llm_mod.reset_clients()
    yield
    llm_mod.reset_clients()
    cfg.forget_secrets()


def _set_local_env(monkeypatch: pytest.MonkeyPatch, provider: str = "ollama", model: str = LOCAL_MODEL) -> None:
    monkeypatch.setenv("ASTOCK_LLM_PROVIDER", provider)
    monkeypatch.setenv("ASTOCK_LLM_MODEL", model)


# ---------------------------------------------------------------------------
# 配置切换、默认值与回环地址保护
# ---------------------------------------------------------------------------


def test_default_provider_stays_deepseek_even_if_local_model_env_remains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTOCK_LLM_MODEL", LOCAL_MODEL)
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK", "deepseek")

    settings = llm_mod.LLMSettings.from_env()

    assert settings.provider == "deepseek"
    assert settings.model == "deepseek-chat"
    assert settings.fallback == "none"
    assert settings.base_url == ""
    assert "local" not in repr(settings).lower() or settings.local_api_key == ""


@pytest.mark.parametrize(
    ("provider", "expected_base"),
    [
        ("ollama", "http://127.0.0.1:11434/v1"),
        ("vllm", "http://127.0.0.1:8000/v1"),
    ],
)
def test_local_settings_defaults_are_loopback_and_require_explicit_model(
    monkeypatch: pytest.MonkeyPatch, provider: str, expected_base: str
) -> None:
    monkeypatch.setenv("ASTOCK_LLM_PROVIDER", provider)
    with pytest.raises(llm_mod.LLMError) as missing:
        llm_mod.LLMSettings.from_env()
    assert missing.value.failure_type == "config_error"
    assert "ASTOCK_LLM_MODEL" in str(missing.value)

    monkeypatch.setenv("ASTOCK_LLM_MODEL", LOCAL_MODEL)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("ASTOCK_LLM_TIMEOUT_SECONDS", "120")
    settings = llm_mod.LLMSettings.from_env()

    assert settings.provider == provider
    assert settings.model == LOCAL_MODEL
    assert settings.base_url == expected_base
    assert settings.fallback == "none"
    assert settings.timeout_seconds == 120.0
    assert settings.local_api_key == LOCAL_KEY
    assert LOCAL_KEY not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value", "marker"),
    [
        ("ASTOCK_LLM_PROVIDER", "openai_compatible", "ASTOCK_LLM_PROVIDER"),
        ("ASTOCK_LLM_FALLBACK", "ollama", "ASTOCK_LLM_FALLBACK"),
        ("ASTOCK_LLM_TIMEOUT_SECONDS", "abc", "TIMEOUT"),
        ("ASTOCK_LLM_TIMEOUT_SECONDS", "0", "TIMEOUT"),
        ("ASTOCK_LLM_TIMEOUT_SECONDS", "nan", "TIMEOUT"),
        ("ASTOCK_LLM_TIMEOUT_SECONDS", "99999", "TIMEOUT"),
    ],
)
def test_invalid_local_env_is_config_error(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, marker: str
) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.LLMSettings.from_env()
    assert info.value.failure_type == "config_error"
    assert marker in str(info.value)
    assert info.value.retryable is False


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.20:11434/v1",
        "http://gpu-host:8000/v1",
        "https://api.deepseek.com/v1",
        "http://0.0.0.0:8000/v1",
    ],
)
def test_local_url_must_be_loopback_unless_explicitly_allowed(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_BASE_URL", url)

    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.LLMSettings.from_env()
    assert info.value.failure_type == "config_error"
    assert "ASTOCK_LLM_ALLOW_REMOTE=1" in str(info.value)

    monkeypatch.setenv("ASTOCK_LLM_ALLOW_REMOTE", "1")
    assert llm_mod.LLMSettings.from_env().base_url == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://user:leak-password@127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1?api_key=leak-query",
        "http://127.0.0.1:11434/v1#leak-fragment",
        "file:///C:/models/llm",
        "http://127.0.0.1:not-a-port/v1",
    ],
)
def test_local_url_rejects_embedded_secrets_and_non_http(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_BASE_URL", url)
    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.LLMSettings.from_env()
    message = str(info.value)
    assert info.value.failure_type == "config_error"
    for secret in ("leak-password", "leak-query", "leak-fragment", "C:/models"):
        assert secret not in message


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434/v1/",
        "http://127.0.0.1:11434/v1",
        "http://127.1.2.3:11434/v1",
        "http://[::1]:11434/v1",
        "https://localhost:8443/v1",
    ],
)
def test_local_url_allows_loopback_variants(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_BASE_URL", url)
    assert llm_mod.LLMSettings.from_env().base_url == url.rstrip("/")


# ---------------------------------------------------------------------------
# DeepSeek 默认通道 & BYOK 兼容
# ---------------------------------------------------------------------------


def test_deepseek_remains_default_call_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTOCK_LLM_MODEL", LOCAL_MODEL)

    def responder(client: Any, _kwargs: dict[str, Any]) -> Any:
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="云端回答"), finish_reason="stop")],
            usage=_usage(21, 7),
        )

    created = _install_fake(monkeypatch, responder)
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY, deepseek_base="https://api.deepseek.com")

    result = llm_mod.chat_with_meta(
        [{"role": "user", "content": "你好"}], max_tokens=32, temperature=0.1, credentials=credentials
    )

    assert result.provider == result.requested_provider == "deepseek"
    assert result.model == "deepseek-chat"
    assert result.text == "云端回答"
    assert result.prompt_tokens == 21
    assert result.completion_tokens == 7
    assert result.ttft_ms is None
    assert result.tokens_per_second is None
    assert result.tool_calls == ()
    assert result.fallback_used is False
    assert result.latency_ms >= 0
    assert len(created) == 1
    assert created[0].api_key == CLOUD_KEY
    assert created[0].base_url == "https://api.deepseek.com"
    call = created[0].calls[0]
    assert call["model"] == "deepseek-chat"
    assert "stream" not in call
    assert call["max_tokens"] == 32
    assert call["temperature"] == 0.1


def test_legacy_chat_returns_text_for_deepseek(monkeypatch: pytest.MonkeyPatch) -> None:
    def responder(_client: Any, _kwargs: dict[str, Any]) -> Any:
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="legacy-ok"))])

    _install_fake(monkeypatch, responder)
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY)
    assert llm_mod.chat([{"role": "user", "content": "hi"}], credentials=credentials) == "legacy-ok"


# ---------------------------------------------------------------------------
# 本地流式调用：TTFT / 吞吐 / 工具调用 / 隐私
# ---------------------------------------------------------------------------


def test_local_streaming_text_metrics_and_request_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", CLOUD_KEY)
    stream = _FakeStream(
        [
            _delta_chunk(),
            _delta_chunk(content="你"),
            _delta_chunk(content="好", finish_reason="stop"),
            _delta_chunk(empty_choices=True, usage=_usage(12, 2)),
        ]
    )
    created = _install_fake(monkeypatch, lambda _client, _kwargs: stream)
    ticks = iter([100.0, 100.25, 101.25])
    monkeypatch.setattr(llm_mod, "perf_counter", lambda: next(ticks))

    result = llm_mod.chat_with_meta(
        [{"role": "user", "content": "问候"}], max_tokens=64, temperature=0.0
    )

    assert result.text == "你好"
    assert result.provider == result.requested_provider == "ollama"
    assert result.model == LOCAL_MODEL
    assert result.tool_calls == ()
    assert result.finish_reason == "stop"
    assert result.prompt_tokens == 12
    assert result.completion_tokens == 2
    assert result.tokens_estimated is False
    assert result.ttft_ms == pytest.approx(250.0)
    assert result.latency_ms == pytest.approx(1250.0)
    assert result.tokens_per_second == pytest.approx(2.0)
    assert result.fallback_used is False
    assert stream.closed is True

    assert len(created) == 1
    client = created[0]
    assert client.api_key == LOCAL_KEY
    assert client.api_key != CLOUD_KEY
    assert client.base_url == "http://127.0.0.1:11434/v1"
    assert client.http_client.trust_env is False
    assert client.kwargs["max_retries"] == 0
    assert client.kwargs["timeout"] == 60.0
    call = client.calls[0]
    assert call["model"] == LOCAL_MODEL
    assert call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}
    assert call["messages"] == [{"role": "user", "content": "问候"}]
    assert call["max_tokens"] == 64
    assert call["temperature"] == 0.0
    assert "tools" not in call
    assert LOCAL_KEY not in cfg.redact(f"token={LOCAL_KEY}")


def test_local_without_key_uses_placeholder_not_deepseek_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch, provider="vllm", model="mock-vllm")
    monkeypatch.setenv("DEEPSEEK_API_KEY", CLOUD_KEY)
    created = _install_fake(monkeypatch, lambda _client, _kwargs: _text_stream("abcd", prompt_tokens=3, completion_tokens=1))

    result = llm_mod.chat([{"role": "user", "content": "hi"}])

    assert result == "abcd"
    assert len(created) == 1
    assert created[0].api_key == llm_mod.LOCAL_PLACEHOLDER_API_KEY
    assert created[0].api_key != CLOUD_KEY
    assert created[0].base_url == "http://127.0.0.1:8000/v1"


def test_local_missing_usage_falls_back_to_estimated_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch, provider="vllm", model="mock-vllm")
    stream = _FakeStream([_delta_chunk(content="abcd"), _delta_chunk(content="efgh", finish_reason="stop")])
    _install_fake(monkeypatch, lambda _client, _kwargs: stream)
    ticks = iter([1.0, 1.1, 1.5])
    monkeypatch.setattr(llm_mod, "perf_counter", lambda: next(ticks))

    result = llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], temperature=0.0)

    assert result.text == "abcdefgh"
    assert result.prompt_tokens is None
    assert result.completion_tokens == llm_mod.estimate_tokens("abcdefgh") == 2
    assert result.tokens_estimated is True
    assert result.ttft_ms == pytest.approx(100.0)
    assert result.latency_ms == pytest.approx(500.0)
    assert result.tokens_per_second == pytest.approx(5.0)
    assert llm_mod.estimate_tokens("你好abcde") == 4
    assert llm_mod.estimate_tokens("") == 0


def test_local_reasoning_delta_counts_for_ttft_but_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    stream = _FakeStream(
        [
            _delta_chunk(reasoning="先思考"),
            _delta_chunk(content="答案", finish_reason="stop"),
            _delta_chunk(empty_choices=True, usage=_usage(5, 2)),
        ]
    )
    _install_fake(monkeypatch, lambda _client, _kwargs: stream)
    ticks = iter([0.0, 0.2, 1.2])
    monkeypatch.setattr(llm_mod, "perf_counter", lambda: next(ticks))

    result = llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], temperature=0.0)
    assert result.text == "答案"
    assert result.ttft_ms == pytest.approx(200.0)
    assert result.tokens_per_second == pytest.approx(2.0)


def test_local_streams_tool_call_fragments_and_passes_tool_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    tools = [llm_mod.smoke_cases()[5].tools[0]]
    stream = _FakeStream(
        [
            _delta_chunk(),
            _delta_chunk(tool_calls=[_tool_delta(0, call_id="call_1", name="get_", args='{"symbol":')]),
            _delta_chunk(tool_calls=[_tool_delta(0, name="stock_quote", args='"600519.SH"}')], finish_reason="tool_calls"),
            _delta_chunk(empty_choices=True, usage=_usage(20, 9)),
        ]
    )
    created = _install_fake(monkeypatch, lambda _client, _kwargs: stream)
    ticks = iter([0.0, 0.5, 0.8])
    monkeypatch.setattr(llm_mod, "perf_counter", lambda: next(ticks))

    result = llm_mod.chat_with_meta(
        [{"role": "user", "content": "查询 600519.SH"}], tools=tools, tool_choice="auto", temperature=0.0
    )

    assert result.text == ""
    assert result.finish_reason == "tool_calls"
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.id == "call_1"
    assert call.name == "get_stock_quote"
    assert json.loads(call.arguments) == {"symbol": "600519.SH"}
    assert result.prompt_tokens == 20
    assert result.completion_tokens == 9
    assert result.tokens_estimated is False
    assert result.ttft_ms == pytest.approx(500.0)
    assert result.latency_ms == pytest.approx(800.0)
    assert result.tokens_per_second == pytest.approx(30.0)
    request = created[0].calls[0]
    assert request["tools"] == tools
    assert request["tool_choice"] == "auto"
    assert request["stream"] is True


def test_local_client_cache_keys_on_provider_base_and_key_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    created = _install_fake(monkeypatch, lambda _client, _kwargs: _text_stream("ok"))

    llm_mod.chat([{"role": "user", "content": "one"}])
    llm_mod.chat([{"role": "user", "content": "two"}])
    assert len(created) == 1

    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", "another-local-key-abcdef")
    llm_mod.chat([{"role": "user", "content": "three"}])
    assert len(created) == 2
    assert created[1].api_key == "another-local-key-abcdef"
    assert created[0].api_key == llm_mod.LOCAL_PLACEHOLDER_API_KEY

    llm_mod.reset_clients()
    llm_mod.chat([{"role": "user", "content": "four"}])
    assert len(created) == 3


def test_local_client_cache_refreshes_when_timeout_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    created = _install_fake(monkeypatch, lambda _client, _kwargs: _text_stream("ok"))

    llm_mod.chat([{"role": "user", "content": "one"}])
    assert created[0].kwargs["timeout"] == 60.0

    monkeypatch.setenv("ASTOCK_LLM_TIMEOUT_SECONDS", "12.5")
    llm_mod.chat([{"role": "user", "content": "two"}])
    assert len(created) == 2
    assert created[1].kwargs["timeout"] == 12.5

    # 模型名不绑定客户端，切换模型仍复用同一连接配置。
    monkeypatch.setenv("ASTOCK_LLM_MODEL", "another-served-model")
    result = llm_mod.chat_with_meta([{"role": "user", "content": "three"}])
    assert result.model == "another-served-model"
    assert len(created) == 2
    assert created[1].calls[-1]["model"] == "another-served-model"


def test_local_empty_response_is_typed_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    stream = _FakeStream([_delta_chunk(), _delta_chunk(content="", finish_reason="length")])
    _install_fake(monkeypatch, lambda _client, _kwargs: stream)

    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.chat([{"role": "user", "content": "hi"}])
    assert info.value.failure_type == "empty_response"
    assert info.value.provider == "ollama"
    assert "length" in str(info.value)


def test_local_non_stream_response_has_latency_but_no_ttft(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="完整回答"), finish_reason="stop")],
        usage=_usage(4, 2),
    )
    _install_fake(monkeypatch, lambda _client, _kwargs: response)

    result = llm_mod.chat_with_meta([{"role": "user", "content": "hi"}])
    assert result.text == "完整回答"
    assert result.latency_ms >= 0
    assert result.ttft_ms is None
    assert result.tokens_per_second is None


# ---------------------------------------------------------------------------
# 本地失败：默认不外发；显式回退；脱敏与失败类型
# ---------------------------------------------------------------------------


class _DeepSeekReply:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, client: Any, _kwargs: dict[str, Any]) -> Any:
        self.calls += 1
        assert client.api_key == CLOUD_KEY
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="云端回退回答"), finish_reason="stop")],
            usage=_usage(11, 4),
        )


def test_local_failure_without_fallback_never_calls_deepseek(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", CLOUD_KEY)
    deepseek_reply = _DeepSeekReply()

    def responder(client: Any, kwargs: dict[str, Any]) -> Any:
        if str(client.base_url).startswith("http://127.0.0.1"):
            raise _StatusError(401, f"401 invalid api key {LOCAL_KEY}")
        return deepseek_reply(client, kwargs)

    created = _install_fake(monkeypatch, responder)

    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.chat_with_meta([{"role": "user", "content": "敏感问题"}])

    error = info.value
    assert error.failure_type == "auth_error"
    assert error.provider == "ollama"
    assert error.retryable is False
    assert LOCAL_KEY not in str(error)
    assert CLOUD_KEY not in str(error)
    assert "********" in str(error)
    # 只有本地 client；没有用 DEEPSEEK_API_KEY 代发，也没有回退云端。
    assert len(created) == 1
    assert created[0].api_key == LOCAL_KEY
    assert deepseek_reply.calls == 0
    assert isinstance(error, RuntimeError)


def test_short_local_key_is_still_masked_in_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", "abc1")

    def responder(_client: Any, _kwargs: dict[str, Any]) -> Any:
        raise _StatusError(401, "invalid api key abc1")

    _install_fake(monkeypatch, responder)
    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.chat([{"role": "user", "content": "hi"}])
    assert "abc1" not in str(info.value)
    assert "********" in str(info.value)


def test_local_timeout_falls_back_to_deepseek_only_when_explicitly_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK", "deepseek")
    deepseek_reply = _DeepSeekReply()

    def responder(client: Any, kwargs: dict[str, Any]) -> Any:
        if str(client.base_url).startswith("http://127.0.0.1"):
            raise TimeoutError("read timed out")
        return deepseek_reply(client, kwargs)

    created = _install_fake(monkeypatch, responder)
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY, deepseek_base="https://api.deepseek.com")

    result = llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], credentials=credentials)

    assert result.text == "云端回退回答"
    assert result.provider == "deepseek"
    assert result.requested_provider == "ollama"
    assert result.model == "deepseek-chat"
    assert result.fallback_used is True
    assert result.fallback_reason == "timeout"
    assert result.prompt_tokens == 11
    assert result.completion_tokens == 4
    assert result.ttft_ms is None
    assert deepseek_reply.calls == 1
    assert len(created) == 2
    local_client, cloud_client = created
    assert local_client.api_key == LOCAL_KEY
    assert cloud_client.api_key == CLOUD_KEY
    assert cloud_client.base_url == "https://api.deepseek.com"
    assert cloud_client.calls[0]["model"] == "deepseek-chat"


def test_fallback_model_can_be_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK", "deepseek")
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK_MODEL", "deepseek-reasoner")
    created = _install_fake(
        monkeypatch,
        lambda client, kwargs: (_ for _ in ()).throw(TimeoutError("local timeout"))
        if str(client.base_url).startswith("http://127.0.0.1")
        else SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))]),
    )
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY)
    result = llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], credentials=credentials)
    assert result.fallback_used is True
    assert result.model == "deepseek-reasoner"
    assert created[-1].calls[0]["model"] == "deepseek-reasoner"


def test_config_error_never_falls_back_to_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK", "deepseek")
    monkeypatch.setenv("ASTOCK_LLM_BASE_URL", "http://192.168.1.50:11434/v1")

    def responder(_client: Any, _kwargs: dict[str, Any]) -> Any:
        raise AssertionError("配置错误时不得创建任何 client 或外发提示词")

    created = _install_fake(monkeypatch, responder)
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY)
    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.chat_with_meta([{"role": "user", "content": "本地私密数据"}], credentials=credentials)
    assert info.value.failure_type == "config_error"
    assert "ASTOCK_LLM_ALLOW_REMOTE=1" in str(info.value)
    assert created == []


def test_fallback_double_failure_is_typed_and_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("ASTOCK_LLM_FALLBACK", "deepseek")

    def responder(client: Any, _kwargs: dict[str, Any]) -> Any:
        if str(client.base_url).startswith("http://127.0.0.1"):
            raise TimeoutError("local timed out")
        raise _StatusError(401, f"cloud invalid api key {CLOUD_KEY}")

    created = _install_fake(monkeypatch, responder)
    credentials = cfg.Credentials(deepseek_api_key=CLOUD_KEY)

    with pytest.raises(llm_mod.LLMError) as info:
        llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], credentials=credentials)

    error = info.value
    assert error.failure_type == "fallback_failed"
    assert error.provider == "ollama"
    assert error.retryable is False
    message = str(error)
    assert "timeout" in message
    assert "auth_error" in message
    assert "********" in message
    assert LOCAL_KEY not in message
    assert CLOUD_KEY not in message
    # 1 个本地 client + DeepSeek 直连/代理两种模式各 1 个
    assert len(created) == 3
    assert [client.api_key for client in created[1:]] == [CLOUD_KEY, CLOUD_KEY]


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_StatusError(401, "bad key"), "auth_error"),
        (_StatusError(403, "forbidden"), "auth_error"),
        (_StatusError(429, "too many requests"), "rate_limited"),
        (_StatusError(404, "model 'qwen' not found, try pulling it first"), "model_not_found"),
        (_StatusError(404, "The model 'qwen' does not exist."), "model_not_found"),
        (_StatusError(404, "Not Found: route missing"), "not_found"),
        (_StatusError(400, "This model's maximum context length is 8192 tokens"), "context_length_exceeded"),
        (_StatusError(400, "tools are not supported by this model"), "tools_unsupported"),
        (_StatusError(400, "auto tool choice requires --enable-auto-tool-choice"), "tools_unsupported"),
        (_StatusError(400, "invalid parameter"), "bad_request"),
        (_StatusError(422, "unprocessable"), "bad_request"),
        (_StatusError(500, "internal error"), "upstream_error"),
        (_StatusError(503, "overloaded"), "upstream_error"),
        (_StatusError(408, "request timeout"), "timeout"),
        (_StatusError(504, "gateway timeout"), "timeout"),
        (TimeoutError("timed out"), "timeout"),
        (httpx.ReadTimeout("read timeout"), "timeout"),
        (httpx.ConnectError("refused"), "connection_error"),
        (ConnectionRefusedError("refused"), "connection_error"),
        (RuntimeError("unexpected"), "provider_error"),
    ],
)
def test_transport_error_classification(exc: BaseException, expected: str) -> None:
    assert llm_mod._classify_exception(exc) == expected


def test_invalid_response_json_classified() -> None:
    try:
        json.loads("{broken")
    except json.JSONDecodeError as exc:
        assert llm_mod._classify_exception(exc) == "invalid_response"
    else:  # pragma: no cover - 仅确保上面的 JSON 确实非法
        raise AssertionError("expected JSONDecodeError")


# ---------------------------------------------------------------------------
# 真实本机 HTTP / SSE：OpenAI SDK 解析、代理绕过、错误脱敏
# ---------------------------------------------------------------------------


class _SseHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body: dict[str, Any] = json.loads(self.rfile.read(length).decode("utf-8"))
        headers = {key.lower(): value for key, value in self.headers.items()}
        self.server.requests.append({"path": self.path, "headers": headers, "body": body})  # type: ignore[attr-defined]
        self.server.script(self, body)  # type: ignore[attr-defined]


def _event(model: str, choice: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": model,
        "choices": [choice],
    }


def _usage_event(model: str, prompt: int, completion: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": model,
        "choices": [],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def _send_sse(handler: BaseHTTPRequestHandler, events: list[dict[str, Any]]) -> None:
    payload = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events) + "data: [DONE]\n\n"
    data = payload.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)
    handler.wfile.flush()


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)
    handler.wfile.flush()


def _script_text_sse(handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
    model = body["model"]
    _send_sse(
        handler,
        [
            _event(model, {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}),
            _event(model, {"index": 0, "delta": {"content": "本地"}, "finish_reason": None}),
            _event(model, {"index": 0, "delta": {"content": "可用"}, "finish_reason": None}),
            _event(model, {"index": 0, "delta": {}, "finish_reason": "stop"}),
            _usage_event(model, 7, 2),
        ],
    )


def _script_tool_sse(handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
    model = body["model"]
    tool_delta = {
        "index": 0,
        "id": "call_mock",
        "type": "function",
        "function": {"name": "get_stock_quote", "arguments": '{"symbol":"600519.SH"}'},
    }
    _send_sse(
        handler,
        [
            _event(model, {"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}),
            _event(model, {"index": 0, "delta": {"tool_calls": [tool_delta]}, "finish_reason": None}),
            _event(model, {"index": 0, "delta": {}, "finish_reason": "tool_calls"}),
            _usage_event(model, 18, 6),
        ],
    )


def _script_auth_error(handler: BaseHTTPRequestHandler, _body: dict[str, Any]) -> None:
    token = handler.headers.get("Authorization", "").removeprefix("Bearer ")
    _send_json(
        handler,
        401,
        {"error": {"message": f"invalid api key {token}", "type": "authentication_error", "code": "invalid_api_key"}},
    )


@contextmanager
def _mock_openai(script: Callable[[BaseHTTPRequestHandler, dict[str, Any]], None]) -> Iterator[tuple[str, list[Any]]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    server.requests = []  # type: ignore[attr-defined]
    server.script = script  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}/v1", server.requests  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_real_loopback_openai_compatible_sse_text_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    monkeypatch.setenv("DEEPSEEK_API_KEY", CLOUD_KEY)
    # 若客户端开启 trust_env，系统代理指向不可用地址会连接失败；本地通道必须直连回环。
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")

    with _mock_openai(_script_text_sse) as (base_url, requests):
        monkeypatch.setenv("ASTOCK_LLM_BASE_URL", base_url)
        result = llm_mod.chat_with_meta(
            [{"role": "user", "content": "你好"}], max_tokens=32, temperature=0.0
        )

    assert result.text == "本地可用"
    assert result.provider == "ollama"
    assert result.finish_reason == "stop"
    assert result.tool_calls == ()
    assert result.prompt_tokens == 7
    assert result.completion_tokens == 2
    assert result.tokens_estimated is False
    assert result.ttft_ms is not None and result.ttft_ms >= 0
    assert result.latency_ms >= result.ttft_ms
    assert result.tokens_per_second is not None and result.tokens_per_second > 0

    assert len(requests) == 1
    request = requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["authorization"] == f"Bearer {LOCAL_KEY}"
    assert CLOUD_KEY not in request["headers"]["authorization"]
    assert request["body"]["model"] == LOCAL_MODEL
    assert request["body"]["stream"] is True
    assert request["body"]["stream_options"] == {"include_usage": True}
    assert request["body"]["messages"] == [{"role": "user", "content": "你好"}]


def test_real_loopback_openai_compatible_sse_tool_call(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch, provider="vllm", model="mock-vllm")
    monkeypatch.setenv("DEEPSEEK_API_KEY", CLOUD_KEY)
    tools = [llm_mod.smoke_cases()[5].tools[0]]

    with _mock_openai(_script_tool_sse) as (base_url, requests):
        monkeypatch.setenv("ASTOCK_LLM_BASE_URL", base_url)
        result = llm_mod.chat_with_meta(
            [{"role": "user", "content": "查行情"}], tools=tools, tool_choice="auto", temperature=0.0
        )

    assert result.text == ""
    assert result.provider == "vllm"
    assert result.finish_reason == "tool_calls"
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.id == "call_mock"
    assert call.name == "get_stock_quote"
    assert json.loads(call.arguments) == {"symbol": "600519.SH"}
    assert result.prompt_tokens == 18
    assert result.completion_tokens == 6
    assert result.ttft_ms is not None and result.ttft_ms >= 0
    assert result.tokens_per_second is not None and result.tokens_per_second > 0
    assert len(requests) == 1
    body = requests[0]["body"]
    assert body["tools"] == tools
    assert body["tool_choice"] == "auto"
    assert requests[0]["headers"]["authorization"] == f"Bearer {llm_mod.LOCAL_PLACEHOLDER_API_KEY}"
    assert CLOUD_KEY not in requests[0]["headers"]["authorization"]


def test_real_loopback_auth_error_is_classified_and_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)

    with _mock_openai(_script_auth_error) as (base_url, requests):
        monkeypatch.setenv("ASTOCK_LLM_BASE_URL", base_url)
        with pytest.raises(llm_mod.LLMError) as info:
            llm_mod.chat_with_meta([{"role": "user", "content": "hi"}], max_tokens=16, temperature=0.0)

    error = info.value
    assert error.failure_type == "auth_error"
    assert error.provider == "ollama"
    assert error.retryable is False
    assert LOCAL_KEY not in str(error)
    assert "********" in str(error)
    assert len(requests) == 1
    assert requests[0]["headers"]["authorization"] == f"Bearer {LOCAL_KEY}"


# ---------------------------------------------------------------------------
# 10 条 smoke：定义、判定契约、失败类型、报告脱敏、CLI
# ---------------------------------------------------------------------------


def test_smoke_cases_cover_required_categories() -> None:
    cases = llm_mod.smoke_cases()
    assert len(cases) == 10
    assert len({case.id for case in cases}) == 10
    counts = {category: sum(1 for case in cases if case.category == category) for category in ("qa", "summary", "tool", "citation")}
    assert counts == {"qa": 3, "summary": 2, "tool": 3, "citation": 2}
    # 工具用例必须真的带 OpenAI tools schema；文本用例不应夹带工具。
    assert all(case.tools for case in cases if case.category == "tool")
    assert all(not case.tools for case in cases if case.category != "tool")


def _smoke_responder(_client: Any, kwargs: dict[str, Any]) -> Any:
    user = kwargs["messages"][-1]["content"]
    if user.startswith("只回复 OK"):
        return _text_stream("OK")
    if "1708.99" in user:
        return _text_stream("1708.99 亿元")
    if "毛利率" in user:
        return _text_stream("甲公司")
    if "A 公司 2024 年净利润" in user:
        return _text_stream("资料不足，无法判断。")
    if "甲股份实现营业收入128.4" in user:
        return _text_stream("甲股份2024年营业收入128.4亿元，归母净利润21.7亿元，经营活动现金流量净额33.2亿元。")
    if "乙公司公告" in user:
        return _text_stream("乙公司拟回购股份，金额不低于2亿元且不超过4亿元，用于股权激励。")
    if "600519.SH 的最新行情" in user:
        return _tool_stream("call_quote", "get_stock_quote", '{"symbol":"600519.SH"}')
    if "财务指标工具" in user:
        return _tool_stream(
            "call_metric",
            "get_financial_metric",
            '{"symbol":"000001.SZ","metric":"revenue","period":"2024A"}',
        )
    if "什么是 ETF" in user:
        return _text_stream("ETF 是可在证券交易所买卖的交易型开放式指数基金。")
    if "甲公司2024年营业收入是多少" in user:
        return _text_stream("甲公司2024年营业收入为128.4亿元[1]。")
    if "并分别在对应事实后标注" in user:
        return _text_stream("甲公司2024年营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%[2]。")
    raise AssertionError(f"unexpected smoke prompt: {user[:30]}")


def test_run_smoke_all_ten_pass_and_report_never_contains_content_or_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    created = _install_fake(monkeypatch, _smoke_responder)

    report = llm_mod.run_smoke()

    assert report["schema"] == "astock.local_llm.smoke.v1"
    assert report["provider"] == "ollama"
    assert report["model"] == LOCAL_MODEL
    assert report["fallback"] == "none"
    assert report["all_passed"] is True
    assert report["warmup"]["passed"] is True
    assert report["warmup"]["failure_type"] is None
    assert len(report["cases"]) == 10
    assert all(record["passed"] is True for record in report["cases"])
    assert all(record["failure_type"] is None for record in report["cases"])
    for record in report["cases"]:
        assert record["provider"] == "ollama"
        assert record["ttft_ms"] is not None and record["ttft_ms"] >= 0
        assert record["latency_ms"] is not None and record["latency_ms"] >= 0
        assert record["tokens_per_second"] is not None and record["tokens_per_second"] > 0
        assert record["completion_tokens"] and record["completion_tokens"] > 0
        assert record["tokens_estimated"] is False
        assert record["fallback_used"] is False

    tool_records = [record for record in report["cases"] if record["category"] == "tool"]
    assert tool_records[0]["tool_call_names"] == ["get_stock_quote"]
    assert tool_records[1]["tool_call_names"] == ["get_financial_metric"]
    assert tool_records[2]["tool_call_names"] == []

    summary = report["summary"]
    assert summary["total"] == 10
    assert summary["passed"] == 10
    assert summary["failed"] == 0
    assert summary["pass_rate"] == 1.0
    assert summary["failure_counts"] == {}
    assert summary["fallback_count"] == 0
    for metric in ("ttft_ms", "latency_ms", "tokens_per_second"):
        assert summary[metric]["mean"] is not None
        assert summary[metric]["median"] is not None
        assert summary[metric]["max"] is not None

    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in (
        LOCAL_KEY,
        CLOUD_KEY,
        "1708.99",
        "资料不足",
        "128.4",
        "600519",
        "000001.SZ",
        "贵州茅台",
        "乙公司公告",
        '"text"',
    ):
        assert forbidden not in serialized
    # 报告只保留代码内置的工具名用于失败归类，不保留模型生成的参数或回答。
    assert report["cases"][5]["tool_call_names"] == ["get_stock_quote"]
    assert "arguments" not in serialized
    assert '"messages"' not in serialized
    assert len(created) == 1
    assert created[0].api_key == LOCAL_KEY
    assert created[0].http_client.trust_env is False
    assert len(created[0].calls) == 11  # 1 次预热 + 10 条 smoke


def test_evaluate_smoke_contracts_and_failure_taxonomy() -> None:
    cases = {case.id: case for case in llm_mod.smoke_cases()}
    tc = llm_mod.ToolCall

    def result(text: str = "", calls: tuple[Any, ...] = ()) -> llm_mod.LLMResult:
        return llm_mod.LLMResult(
            text=text, provider="ollama", requested_provider="ollama", model="mock", tool_calls=calls
        )

    table: list[tuple[str, llm_mod.LLMResult, str | None]] = [
        ("qa-01", result("1708.99 亿元"), None),
        ("qa-01", result(""), "empty_answer"),
        ("qa-01", result("1708.99 元"), "incorrect_answer"),
        ("qa-02", result("甲公司"), None),
        ("qa-02", result("乙公司的毛利率更高"), "incorrect_answer"),
        ("qa-03", result("资料不足，无法判断。"), None),
        ("qa-03", result("大约 5 亿元"), "incorrect_answer"),
        ("summary-01", result("甲股份2024年营业收入128.4亿元，归母净利润21.7亿元，经营活动现金流量净额33.2亿元。"), None),
        ("summary-01", result("营业收入128.4亿元，净利润21.7亿元。"), "missing_expected_fact"),
        ("summary-01", result("营业收入128.4亿元，净利润21.7亿元，现金流净额33.2亿元。" + "啊" * 80), "too_long"),
        ("summary-02", result("乙公司拟回购股份，金额不低于2亿元且不超过4亿元，用于股权激励。"), None),
        ("summary-02", result("乙公司拟回购股份，金额不低于2亿元且不超过4亿元，用于员工持股计划。"), None),
        ("summary-02", result("乙公司拟回购股份，金额不低于2亿元且不超过4亿元。"), "missing_expected_fact"),
        ("summary-02", result("乙公司拟回购股份，金额2亿元，用于股权激励。"), "missing_expected_fact"),
        ("tool-01", result("", (tc("c1", "get_stock_quote", '{"symbol":"600519.SH"}'),)), None),
        ("tool-01", result("", ()), "tool_not_called"),
        ("tool-01", result("", (tc("c1", "search_announcements", '{"keyword":"600519"}'),)), "wrong_tool"),
        ("tool-01", result("", (tc("c1", "get_stock_quote", "{not json"),)), "invalid_tool_arguments"),
        ("tool-01", result("", (tc("c1", "get_stock_quote", '["600519.SH"]'),)), "invalid_tool_arguments"),
        ("tool-01", result("", (tc("c1", "get_stock_quote", '{"symbol":"000001.SZ"}'),)), "tool_args_mismatch"),
        (
            "tool-01",
            result(
                "",
                (
                    tc("c1", "get_stock_quote", '{"symbol":"600519.SH"}'),
                    tc("c2", "get_stock_quote", '{"symbol":"600519.SH"}'),
                ),
            ),
            "unexpected_multiple_tool_calls",
        ),
        ("tool-03", result("ETF 是交易型开放式指数基金。"), None),
        ("tool-03", result("", (tc("c1", "get_stock_quote", '{"symbol":"600519.SH"}'),)), "unexpected_tool_call"),
        ("tool-03", result(""), "empty_answer"),
        ("cite-01", result("2024年营业收入为128.4亿元[1]。"), None),
        ("cite-01", result("2024年营业收入为128.4亿元【1】。"), None),
        ("cite-01", result("2024年营业收入为128.4亿元。"), "missing_citation"),
        ("cite-01", result("2024年营业收入为128.4亿元[3]。"), "citation_out_of_range"),
        ("cite-01", result("2024年营业收入为128.4亿元[1][2]。"), "citation_mismatch"),
        ("cite-02", result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%[2]。"), None),
        ("cite-02", result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%[1,2]。"), None),
        ("cite-02", result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%[1]。"), "missing_citation"),
        (
            "cite-02",
            result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%[2][3]。"),
            "citation_out_of_range",
        ),
        ("cite-02", result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元[2]。"), "missing_expected_fact"),
        ("cite-02", result("营业收入128.4亿元，同比增长12%[1]；净利润21.7亿元，同比下降5%。"), "missing_citation"),
    ]
    for case_id, case_result, expected in table:
        assert llm_mod.evaluate_smoke(cases[case_id], case_result) == expected, case_id


def test_run_smoke_records_provider_failure_type_and_metrics_are_null(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)

    def responder(_client: Any, _kwargs: dict[str, Any]) -> Any:
        raise _StatusError(404, "model 'qwen2.5:14b-instruct-q4_K_M' not found, try pulling it first")

    _install_fake(monkeypatch, responder)

    report = llm_mod.run_smoke(warmup=False, category="tool")

    assert report["warmup"] is None
    assert report["all_passed"] is False
    assert len(report["cases"]) == 3
    for record in report["cases"]:
        assert record["passed"] is False
        assert record["failure_type"] == "provider_model_not_found"
        assert record["retryable"] is False
        assert record["ttft_ms"] is None
        assert record["latency_ms"] is None
        assert record["tool_call_names"] == []
    assert report["summary"]["total"] == 3
    assert report["summary"]["passed"] == 0
    assert report["summary"]["failed"] == 3
    assert report["summary"]["failure_counts"] == {"provider_model_not_found": 3}
    assert report["summary"]["ttft_ms"] == {"mean": None, "median": None, "max": None}


def test_run_smoke_records_contract_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_local_env(monkeypatch)
    _install_fake(monkeypatch, lambda _client, _kwargs: _text_stream("我不知道"))
    report = llm_mod.run_smoke(warmup=False, category="citation")
    assert report["summary"]["total"] == 2
    assert report["summary"]["failure_counts"] == {"missing_expected_fact": 2}
    assert report["all_passed"] is False


def test_cli_smoke_writes_metrics_only_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_local_env(monkeypatch)
    monkeypatch.setenv("ASTOCK_LLM_LOCAL_API_KEY", LOCAL_KEY)
    _install_fake(monkeypatch, _smoke_responder)
    output = tmp_path / "reports" / "local-smoke.json"

    code = llm_mod.main(["smoke", "--provider", "ollama", "--model", LOCAL_MODEL, "--output", str(output)])

    captured = capsys.readouterr()
    assert code == 0
    assert "summary: 10/10 passed" in captured.out
    assert "warmup: ok" in captured.out
    assert "report:" in captured.out
    assert captured.err == ""
    saved_text = output.read_text(encoding="utf-8")
    report = json.loads(saved_text)
    assert report["summary"]["passed"] == 10
    assert report["summary"]["total"] == 10
    assert report["all_passed"] is True
    for text in (captured.out, captured.err, saved_text):
        for forbidden in (LOCAL_KEY, "1708.99", "资料不足", "128.4", "贵州茅台"):
            assert forbidden not in text


def test_cli_returns_1_on_contract_failure_without_echoing_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_local_env(monkeypatch)
    _install_fake(monkeypatch, lambda _client, _kwargs: _text_stream("我是随便编的回答"))
    code = llm_mod.main(["smoke", "--provider", "ollama", "--model", LOCAL_MODEL, "--skip-warmup", "--category", "qa"])
    captured = capsys.readouterr()
    assert code == 1
    assert "summary: 0/3 passed" in captured.out
    assert "FAIL" in captured.out
    assert "我是随便编的回答" not in captured.out
    assert "http://" not in captured.out


def test_cli_config_error_returns_2_without_leaking_url_secret(capsys: pytest.CaptureFixture[str]) -> None:
    code = llm_mod.main(
        [
            "smoke",
            "--provider",
            "ollama",
            "--model",
            LOCAL_MODEL,
            "--base-url",
            "http://user:leak-password@127.0.0.1:11434/v1",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "config_error" in captured.err
    assert "leak-password" not in captured.err
    assert "****" not in captured.err or "leak-password" not in captured.err
