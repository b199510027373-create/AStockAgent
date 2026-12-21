"""单用户私密版：BYOK 会话隔离 + 脱敏 + 设置页 + 部署资产（plan-20261210-004）。

覆盖 ADR-0021 的三条硬约束：

1. 凭证按会话登记，A 的 key 不会出现在 B 的解析结果里，也不会互相顶替 client；
2. 任何外露文本（异常、测试连接结果、设置页提示区）都不出现明文，只出现 ``********末四位``；
3. 没有注册入口——账号来自部署环境，页面只提供「登录」不提供「注册」。

再加上部署资产（Dockerfile / compose / Caddyfile / 文档）与 ``app.py`` 启动接线的静态断言：
这些文件错了不会让单测变红，所以专门钉一遍。
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from astock import config as cfg
from astock import data as data_mod
from astock import llm as llm_mod

ROOT = Path(__file__).resolve().parents[1]

TOKEN_A = "tsk-session-a-0123456789abcdef"
TOKEN_B = "tsk-session-b-fedcba9876543210"
KEY_A = "txk-session-a-0123456789abcdef"
KEY_B = "txk-session-b-fedcba9876543210"


@pytest.fixture(autouse=True)
def _isolate_process_state(monkeypatch):
    """凭证登记表 / 脱敏表 / client 缓存都是进程级状态，必须逐用例清空。"""

    monkeypatch.delenv("ASTOCK_ADVISOR_DEMO", raising=False)
    cfg.clear_sessions()
    cfg.forget_secrets()
    data_mod.reset_client_cache()
    llm_mod.reset_clients()
    yield
    cfg.clear_sessions()
    cfg.forget_secrets()
    data_mod.reset_client_cache()
    llm_mod.reset_clients()


def _creds(token: str = TOKEN_A, key: str = KEY_A) -> cfg.Credentials:
    return cfg.Credentials(tushare_token=token, deepseek_api_key=key)


# --------------------------------------------------------------- 脱敏与掩码


def test_mask_keeps_only_last_four_and_uses_ascii_star():
    assert cfg.mask_secret("abcdef1234564a48") == "********4a48"
    # 太短的值整体打码，不暴露任何位
    assert cfg.mask_secret("abcdefgh") == cfg.MASK
    assert cfg.mask_secret("") == ""
    # Windows GBK 控制台编码不了 •，所以掩码必须是纯 ASCII
    assert cfg.MASK.isascii()
    assert "•" not in cfg.MASK


def test_redact_removes_every_registered_secret():
    cfg.remember_secret(TOKEN_A)
    cfg.remember_secret(KEY_A)
    message = f"TushareError(token={TOKEN_A}) / OpenAI(key={KEY_A})"
    cleaned = cfg.redact(message)
    assert TOKEN_A not in cleaned
    assert KEY_A not in cleaned
    assert cleaned.count(cfg.MASK) == 2
    # 没登记过的短串不会被误伤
    assert cfg.redact("普通文本 12345") == "普通文本 12345"


def test_settings_view_masks_tail_in_demo_mode(monkeypatch):
    cfg.register_session("demo", _creds())
    view = cfg.settings_view("demo")
    assert view["masked"]["tushare_token"].endswith("cdef")

    monkeypatch.setenv("ASTOCK_ADVISOR_DEMO", "1")
    demo_view = cfg.settings_view("demo")
    assert demo_view["demo"] is True
    assert demo_view["masked"]["tushare_token"] == cfg.MASK
    assert demo_view["masked"]["deepseek_api_key"] == cfg.MASK
    # 演示模式指纹仍然稳定（排障用），但界面不显示末四位
    assert demo_view["fingerprint"] == view["fingerprint"]


# --------------------------------------------------------------- 会话隔离


def test_credentials_resolve_per_session_and_restore_outer():
    cfg.register_session("a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("b", _creds(TOKEN_B, KEY_B))

    with cfg.use_session("a"):
        assert cfg.current_credentials().tushare_token == TOKEN_A
        with cfg.use_session("b"):
            assert cfg.current_credentials().tushare_token == TOKEN_B
        # 内层退出后回到 a，而不是回到环境变量
        assert cfg.current_credentials().tushare_token == TOKEN_A

    assert cfg.current_credentials().tushare_token == cfg.env_credentials().tushare_token


def test_unknown_session_never_inherits_another_sessions_key():
    cfg.register_session("a", _creds(TOKEN_A, KEY_A))
    with cfg.use_session("someone-else"):
        resolved = cfg.current_credentials()
    assert resolved.tushare_token != TOKEN_A
    assert resolved.tushare_token == cfg.env_credentials().tushare_token


def test_register_session_requires_id_and_is_stable():
    with pytest.raises(ValueError):
        cfg.register_session("", _creds())
    first = cfg.register_session("a", _creds())
    second = cfg.register_session("a", _creds(TOKEN_B, KEY_B))
    assert first.fingerprint() != second.fingerprint()
    assert cfg.session_count() == 1
    assert cfg.drop_session("a") is True
    assert cfg.drop_session("a") is False


def test_tushare_client_is_cached_per_credential_fingerprint():
    cfg.register_session("a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("b", _creds(TOKEN_B, KEY_B))

    with cfg.use_session("a"):
        client_a = data_mod.get_client()
    with cfg.use_session("b"):
        client_b = data_mod.get_client()
    with cfg.use_session("a"):
        again_a = data_mod.get_client()

    assert client_a is not client_b
    # 同一会话 / 同一凭证复用，保留探活与限速状态
    assert client_a is again_a
    assert client_a.token == TOKEN_A
    assert client_b.token == TOKEN_B


class _FakeOpenAI:
    """最小的 OpenAI 替身：只需要 ``models.list()`` 与 ``chat.completions.create``。"""

    instances: ClassVar[list[_FakeOpenAI]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.api_key = kwargs["api_key"]
        self.base_url = kwargs.get("base_url")
        self.calls: list[dict[str, Any]] = []
        self.models = SimpleNamespace(list=lambda: SimpleNamespace(data=[]))
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        _FakeOpenAI.instances.append(self)

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        content = f"reply-with:{self.api_key}"
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


def test_deepseek_client_is_cached_per_credential_and_chat_uses_it(monkeypatch):
    monkeypatch.setattr(llm_mod, "OpenAI", _FakeOpenAI)
    _FakeOpenAI.instances.clear()
    cfg.register_session("a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("b", _creds(TOKEN_B, KEY_B))

    with cfg.use_session("a"):
        client_a = llm_mod.get_client()
    with cfg.use_session("b"):
        client_b = llm_mod.get_client()
    assert client_a is not client_b
    assert client_a.api_key == KEY_A
    assert client_b.api_key == KEY_B

    with cfg.use_session("b"):
        answer = llm_mod.chat([{"role": "user", "content": "hi"}])
    assert answer == f"reply-with:{KEY_B}"
    # 用的是 B 的 client，A 的 client 一次都没被调用
    client_b_used = next(c for c in _FakeOpenAI.instances if c.api_key == KEY_B)
    client_a_used = next(c for c in _FakeOpenAI.instances if c.api_key == KEY_A)
    assert client_b_used.calls
    assert not client_a_used.calls


def test_llm_errors_are_redacted(monkeypatch):
    class _BoomOpenAI(_FakeOpenAI):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._raise),
            )

        def _raise(self, **kwargs: Any) -> Any:
            raise RuntimeError(f"401 invalid api key {self.api_key}")

    monkeypatch.setattr(llm_mod, "OpenAI", _BoomOpenAI)
    with pytest.raises(RuntimeError) as excinfo:
        llm_mod.chat([{"role": "user", "content": "hi"}], credentials=_creds(TOKEN_A, KEY_A))
    message = str(excinfo.value)
    assert KEY_A not in message
    assert cfg.MASK in message


def test_deepseek_probe_reports_masked_key(monkeypatch):
    monkeypatch.setattr(llm_mod, "OpenAI", _FakeOpenAI)
    result = llm_mod.probe(_creds(TOKEN_A, KEY_A))
    assert result["ok"] is True
    assert KEY_A not in result["message"]
    assert result["masked_key"] == cfg.mask_secret(KEY_A)


def test_missing_credentials_raise_readable_errors():
    empty = cfg.Credentials()
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        llm_mod.get_client(empty)
    with pytest.raises(data_mod.TushareError, match="TUSHARE_TOKEN"):
        data_mod.client_for(empty)


# --------------------------------------------------------------- 设置页回调

app = pytest.importorskip("app", reason="app.py 需要 gradio，安装后才会跑设置页用例")


def test_settings_markdown_shows_source_and_never_leaks_plaintext():
    markdown = app._settings_markdown("")
    assert "服务端 .env" in markdown
    assert TOKEN_A not in markdown


def test_save_session_credentials_registers_session_and_clears_inputs():
    markdown, sid, ts_update, ds_update = app._save_session_credentials(
        "", TOKEN_A, "http://gw.local:8030", KEY_A, ""
    )
    assert sid and sid != ""
    assert "已保存到本会话" in markdown
    # 页面只出现末四位；明文既不进提示区，也不留在输入框里
    assert TOKEN_A not in markdown and KEY_A not in markdown
    assert "cdef" in markdown
    assert ts_update["value"] == "" and ds_update["value"] == ""
    stored = cfg.session_credentials(sid)
    assert stored is not None
    assert stored.tushare_token == TOKEN_A
    assert stored.tushare_api_url == "http://gw.local:8030"


def test_save_with_blank_fields_keeps_previous_session_values():
    _, sid, _, _ = app._save_session_credentials("", TOKEN_A, "", KEY_A, "")
    markdown, sid2, _, _ = app._save_session_credentials(sid, "", "", KEY_B, "")
    assert sid2 == sid
    stored = cfg.session_credentials(sid)
    assert stored is not None
    assert stored.tushare_token == TOKEN_A  # 留空 = 不修改
    assert stored.deepseek_api_key == KEY_B
    assert "本会话（BYOK）" in markdown


def test_save_rejects_when_both_keys_empty(monkeypatch):
    # 本机 .env 里有真 key，这里显式清空，模拟「服务器什么都没配 + 用户也没填」
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    markdown, sid, _, _ = app._save_session_credentials("", "", "", "", "")
    assert "没有可保存的凭证" in markdown
    assert cfg.session_credentials(sid) is None


def test_demo_mode_refuses_to_store_keys(monkeypatch):
    monkeypatch.setenv("ASTOCK_ADVISOR_DEMO", "1")
    markdown, sid, _, _ = app._save_session_credentials("", TOKEN_A, "", "", "")
    assert "演示模式不允许写入真实 key" in markdown
    assert cfg.session_credentials(sid) is None


def test_probe_failure_text_is_redacted_before_reaching_the_page(monkeypatch):
    def _boom(credentials, **_kwargs):
        raise RuntimeError(f"401 Unauthorized token={credentials.tushare_token}")

    monkeypatch.setattr(app, "probe_tushare", _boom)
    text = app._test_tushare("", TOKEN_A, "")
    assert text.startswith("❌ Tushare")
    assert TOKEN_A not in text
    assert cfg.MASK in text


def test_probe_success_and_failure_rendering():
    ok_text = app._probe_message({"ok": True, "message": "连接成功"}, "DeepSeek")
    # 脱敏只认「登记过」的密钥：登记发生在 key 被使用时（remember_secret）
    cfg.remember_secret(KEY_A)
    fail_text = app._probe_message({"ok": False, "message": f"bad key {KEY_A}"}, "DeepSeek")
    assert ok_text.startswith("✅ DeepSeek")
    assert fail_text.startswith("❌ DeepSeek")
    assert KEY_A not in fail_text
    assert cfg.MASK in fail_text


def test_clear_session_credentials_falls_back_to_env():
    _, sid, _, _ = app._save_session_credentials("", TOKEN_A, "", KEY_A, "")
    markdown = app._clear_session_credentials(sid)
    assert "已清除本会话凭证" in markdown
    assert cfg.session_credentials(sid) is None
    assert "服务端 .env" in markdown


# --------------------------------------------------------------- 部署资产


def _text(relative: str) -> str:
    path = ROOT / relative
    assert path.exists(), f"{relative} 不存在"
    return path.read_text(encoding="utf-8")


def test_dockerfile_is_non_root_and_never_copies_env():
    dockerfile = _text("Dockerfile")
    assert "HEALTHCHECK" in dockerfile
    assert "USER astock" in dockerfile
    assert 'CMD ["python", "app.py"]' in dockerfile
    assert "COPY .env" not in dockerfile
    assert "requirements.txt" in dockerfile


def test_dockerignore_keeps_secrets_and_data_out_of_the_image():
    ignored = _text(".dockerignore")
    patterns = ignored.splitlines()
    for pattern in (".env", "data", "cache"):
        assert pattern in patterns


def test_compose_binds_loopback_only_and_mounts_data_disk():
    compose = _text("deploy/docker-compose.yml")
    # 只有反代能连 app：应用端口只绑回环，公网入口是 Caddy
    assert "127.0.0.1:7861:7861" in compose
    assert "env_file" in compose
    assert re.search(r"\.\./data:/app/data", compose)
    assert "healthcheck" in compose
    assert "depends_on" in compose
    # 反代 80/443 暴露给公网
    assert '"80:80"' in compose and '"443:443"' in compose


def test_caddyfile_reverse_proxies_to_app_and_keeps_local_fallback():
    caddyfile = _text("deploy/Caddyfile")
    assert "reverse_proxy app:7861" in caddyfile
    assert "localhost" in caddyfile  # 没有域名时降级为 localhost / IP 访问
    assert "X-Content-Type-Options" in caddyfile


def test_deployment_doc_matches_the_access_stack():
    doc = _text("docs/单用户部署与BYOK.md")
    assert "ASTOCK_ACCESS_PASSWORD" in doc
    assert "ASTOCK_ACCESS_PASSWORD_HASH" in doc
    assert "python -m astock.health" in doc
    # 旧变量名必须消失，否则照着文档配会起不来
    assert "ASTOCK_PASSWORD=" not in doc
    assert "ASTOCK_ALLOW_NO_AUTH" not in doc


def test_launch_wires_the_access_gate_and_status_file():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "AccessGate.from_env()" in source
    assert "ensure_access_password()" in source
    assert "auth=gate.authenticate if gate_on else None" in source
    assert "pick_port(" in source
    assert "write_status(" in source
    # 不能再退回「无密码也能监听 0.0.0.0」的老写法
    assert "ASTOCK_ALLOW_NO_AUTH" not in source
    assert "password_gate()" not in source
