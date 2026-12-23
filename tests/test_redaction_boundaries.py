"""评审第 4 轮：脱敏必须先于截断/渲染，并覆盖异常、状态和用量日志边界。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from astock import config as cfg
from astock import data as data_mod
from astock import llm as llm_mod
from astock.agent import gateway as gw

# 拆开拼接，避免公开仓库密钥扫描把测试里的伪密钥误判为真实 DeepSeek key。
KEY = "-".join(("sk", "probe", "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"))
KEY_PREFIX = KEY[:12]
KEY_SUFFIX = KEY[-12:]


@pytest.fixture(autouse=True)
def _clean_secret_state() -> None:
    cfg.clear_sessions()
    cfg.forget_secrets()
    data_mod.reset_client_cache()
    llm_mod.reset_clients()
    yield
    cfg.clear_sessions()
    cfg.forget_secrets()
    data_mod.reset_client_cache()
    llm_mod.reset_clients()


def _register_secret() -> None:
    cfg.register_session(
        "redaction-boundary", cfg.Credentials(deepseek_api_key=KEY)
    )


def _no_secret_fragments(value: Any) -> None:
    text = str(value)
    assert KEY not in text
    assert KEY_PREFIX not in text
    assert KEY_SUFFIX not in text
    assert "sk-probe" not in text


def test_truncate_redacts_full_value_before_clipping() -> None:
    _register_secret()
    raw = "x" * 290 + KEY
    for limit in (20, 200, 300, 500):
        out = gw._redact_then_truncate(raw, limit)
        _no_secret_fragments(out)

    # 直接调用历史入口也必须安全：密钥跨过 20 字符边界时不能留下前缀。
    out = gw._truncate("prefix " + KEY, 20)
    _no_secret_fragments(out)
    assert "********" in out


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, text="bad " + "x" * 290 + KEY),
        httpx.Response(200, text="not-json " + "x" * 290 + KEY),
    ],
)
def test_adapter_http_and_non_json_errors_redact_before_truncate(
    response: httpx.Response,
) -> None:
    _register_secret()
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _request: response)
    )
    adapter = gw.DeepSeekAdapter(api_key=KEY, client=client)
    try:
        with pytest.raises(gw.ChatProtocolError) as excinfo:
            adapter.complete([{"role": "user", "content": "hi"}], [])
    finally:
        client.close()

    _no_secret_fragments(excinfo.value)


class _FailingModel:
    provider = "mock"
    model = "mock-1"

    def __init__(self, error: Exception) -> None:
        self.error = error

    def complete(self, messages: Any, tools: Any, *, temperature: float = 0.2):
        raise self.error


def test_gateway_error_status_fallback_and_usage_redact_full_value(
    tmp_path: Path,
) -> None:
    _register_secret()
    raw_error = "upstream " + "x" * 290 + KEY
    usage_path = tmp_path / "usage.jsonl"
    usage = gw.UsageLogger(path=usage_path)
    gateway = gw.ChatGateway(
        _FailingModel(RuntimeError(raw_error)),
        function_calling=True,
        usage_logger=usage,
    )

    with pytest.raises(gw.ChatProtocolError) as excinfo:
        gateway._invoke(
            [{"role": "user", "content": "hi"}], [], 0.2, "tools"
        )
    _no_secret_fragments(excinfo.value)

    result = gateway.complete([{"role": "user", "content": "hi"}], [])
    _no_secret_fragments(result.content)
    _no_secret_fragments(gateway.last_error)
    _no_secret_fragments(gateway.degraded_reason)
    _no_secret_fragments(gateway.status_note())

    status = gateway.probe(force=True)
    _no_secret_fragments(status.reason)
    _no_secret_fragments(gateway.degraded_reason)
    _no_secret_fragments(gateway.status_note())

    # 规则兜底直接把用户问题/工具错误拼进回答时也要先脱敏再截断。
    fallback = gw.RuleFallback().complete(
        [{"role": "user", "content": "question " + "x" * 290 + KEY}], []
    )
    _no_secret_fragments(fallback.content)

    gateway.mark_degraded("manual " + KEY)
    _no_secret_fragments(gateway.degraded_reason)
    _no_secret_fragments(gateway.status_note())

    assert usage_path.exists()
    records = [json.loads(line) for line in usage_path.read_text(encoding="utf-8").splitlines()]
    assert records
    for record in records:
        _no_secret_fragments(record)
    for record in usage.records:
        _no_secret_fragments(record.error)

