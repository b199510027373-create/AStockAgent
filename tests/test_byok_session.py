"""单用户私密版：BYOK 会话隔离 + 脱敏 + 设置页 + 部署资产（plan-20261210-004）。

覆盖 ADR-0021 的三条硬约束：

1. 凭证按会话登记，A 的 key 不会出现在 B 的解析结果里，也不会互相顶替 client；
2. 任何外露文本（异常、测试连接结果、设置页提示区）都不出现明文，只出现 ``********末四位``；
3. 没有注册入口——账号来自部署环境，页面只提供「登录」不提供「注册」。

再加上部署资产（Dockerfile / compose / Caddyfile / 文档）与 ``app.py`` 启动接线的静态断言：
这些文件错了不会让单测变红，所以专门钉一遍。
"""

from __future__ import annotations

import json
import os
import re
import runpy
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import requests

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
    # 演示模式连指纹也不给：否则截图/投屏仍能关联到真实凭证（评审 iss-mxwwnxne）
    assert view["fingerprint"]
    assert demo_view["fingerprint"] == ""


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


def test_drop_session_prunes_its_secrets_and_clients_but_keeps_others(
    monkeypatch: pytest.MonkeyPatch,
):
    env_token = "tsk-env-server-0123456789abcdef"
    monkeypatch.setenv("TUSHARE_TOKEN", env_token)
    cfg.register_session("a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("b", _creds(TOKEN_B, KEY_B))
    with cfg.use_session("b"):
        client_b = data_mod.get_client()
    with cfg.use_session("a"):
        client_a = data_mod.get_client()
    assert client_a.token == TOKEN_A
    assert client_b.token == TOKEN_B
    assert cfg.redact(TOKEN_A) == cfg.MASK
    assert cfg.redact(TOKEN_B) == cfg.MASK
    assert cfg.redact(env_token) == cfg.MASK

    assert cfg.drop_session("a") is True

    # A 的明文不再被脱敏表持有，cached client 也随指纹缓存一起清空。
    assert cfg.session_credentials("a") is None
    assert cfg.redact(TOKEN_A) == TOKEN_A
    assert cfg.redact(KEY_A) == KEY_A
    # B 与 .env 的密钥仍要正常脱敏，不能被 A 的清理误删。
    assert cfg.redact(TOKEN_B) == cfg.MASK
    assert cfg.redact(env_token) == cfg.MASK
    with cfg.use_session("b"):
        client_b_again = data_mod.get_client()
    assert client_b_again is not client_b
    assert client_b_again.token == TOKEN_B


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


def test_deepseek_probe_does_not_cache_an_unsaved_key(monkeypatch):
    monkeypatch.setattr(llm_mod, "OpenAI", _FakeOpenAI)
    _FakeOpenAI.instances.clear()
    result = llm_mod.probe(_creds(TOKEN_A, KEY_A))
    assert result["ok"] is True
    probe_client = _FakeOpenAI.instances[-1]
    assert probe_client.api_key == KEY_A

    cached = llm_mod.get_client(_creds(TOKEN_A, KEY_A))
    assert cached is not probe_client

    # 未保存的试连 key 可由 prune 撤回，不应永久留在脱敏表。
    cfg.prune_credential_secrets()
    assert cfg.redact(KEY_A) == KEY_A
    assert cfg.redact(TOKEN_A) == TOKEN_A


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
    assert cfg.redact(TOKEN_A) == TOKEN_A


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
    # Linux 非 root 容器不能用宿主 bind mount（属主 root 会 PermissionError），
    # 用命名卷继承镜像内 /app/data、/app/cache 的 uid 10001 属主。
    assert "astock_data:/app/data" in compose
    assert "astock_cache:/app/cache" in compose
    assert "../data:/app/data" not in compose
    assert "healthcheck" in compose
    assert "depends_on" in compose
    # 反代 80/443 暴露给公网
    assert '"80:80"' in compose and '"443:443"' in compose
    # Caddy 只负责 TLS/反代，不能拿到整份应用密钥（.env 里的 Tushare/DeepSeek/访问密码）
    caddy_block = compose.split("\n  caddy:", 1)[1].split("\nvolumes:", 1)[0]
    assert "env_file" not in caddy_block
    for secret_name in ("TUSHARE_TOKEN", "DEEPSEEK_API_KEY", "ASTOCK_ACCESS_PASSWORD"):
        assert secret_name not in caddy_block
    assert "ASTOCK_SITE_ADDRESS" in caddy_block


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
    # compose 用命名卷：备份/恢复文档必须操作真实卷名，而不是不存在的宿主 data/。
    assert "astock-single_astock_data:/data:ro" in doc
    assert "astock-single_astock_data:/data" in doc
    assert "--user 0:0" in doc
    assert "tar xzf" in doc
    assert "access_bootstrap" in doc
    assert "tar czf astock-data-$(date +%F).tgz data/" not in doc
    # 旧变量名必须消失，否则照着文档配会起不来
    assert "ASTOCK_PASSWORD=" not in doc
    assert "ASTOCK_ALLOW_NO_AUTH" not in doc


def test_launch_wires_the_access_gate_and_status_file():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "AccessGate.from_env()" in source
    assert "ensure_access_password()" in source
    assert "auth=gate.authenticate_request if gate_on else None" in source
    assert "app_kwargs=access_app_kwargs()" in source
    assert "pick_port(" in source
    assert "write_status(" in source
    # 不能再退回「无密码也能监听 0.0.0.0」的老写法
    assert "ASTOCK_ALLOW_NO_AUTH" not in source
    assert "password_gate()" not in source


def test_app_main_bootstraps_from_empty_env_example_and_serves_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """复制 .env.example 直接走 app.py __main__：空密码模板不能挡住首次启动。"""

    import gradio

    from astock import scheduler

    env_file = tmp_path / ".env"
    env_file.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    bootstrap = tmp_path / "data" / "agent" / "access_bootstrap"
    status = tmp_path / "status.json"
    monkeypatch.setenv("ASTOCK_ENV_FILE", str(env_file))
    monkeypatch.setenv("ASTOCK_ACCESS_BOOTSTRAP_FILE", str(bootstrap))
    monkeypatch.setenv("ASTOCK_STATUS_PATH", str(status))
    monkeypatch.setenv("ASTOCK_ACCESS_PASSWORD", "")
    monkeypatch.delenv("ASTOCK_ACCESS_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("ASTOCK_ACCESS_ALLOW_INSECURE", raising=False)
    monkeypatch.setenv("ASTOCK_HOST", "127.0.0.1")
    monkeypatch.setenv("ASTOCK_PORT", "7861")
    monkeypatch.setenv("ASTOCK_AUTO_RECOMMEND", "0")
    monkeypatch.setattr(scheduler, "start_background", lambda *a, **k: None)
    launch_calls: list[dict[str, Any]] = []

    def fake_launch(self, **kwargs):
        assert access_app_kwargs_from_gradio(kwargs)
        launch_calls.append(kwargs)
        return None

    monkeypatch.setattr(gradio.Blocks, "launch", fake_launch)
    runpy.run_path(str(ROOT / "app.py"), run_name="__main__")

    assert launch_calls, "app.py __main__ 应该调用 app.launch"
    kwargs = launch_calls[0]
    printed = capsys.readouterr().out
    match = re.search(r"密码\s+(\S+)", printed)
    assert match, printed
    password = match.group(1)
    assert bootstrap.read_text(encoding="utf-8").strip() == password
    assert "ASTOCK_ACCESS_PASSWORD=\n" in env_file.read_text(encoding="utf-8")
    auth = kwargs.get("auth")
    assert callable(auth)
    assert auth("owner", password) is True
    assert auth("owner", "wrong password") is False
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["gate"] == "password"
    # 密码明文被登记进统一脱敏表，异常/日志一旦打印会被抹掉
    assert cfg.redact(f"登录失败: {password}") == "登录失败: ********"
    assert password not in str(data)


def access_app_kwargs_from_gradio(kwargs: dict[str, Any]) -> bool:
    app_kwargs = kwargs.get("app_kwargs") or {}
    middleware = app_kwargs.get("middleware") or []
    return any(getattr(item, "cls", None).__name__ == "ClientAddressMiddleware" for item in middleware)


def test_app_entrypoint_real_http_login_and_health(tmp_path: Path) -> None:
    """用真实 CMD 入口（python app.py）启动，走真实 HTTP 登录与健康探针。"""

    server_tmp = tmp_path / "tmp"
    server_tmp.mkdir()
    env_file = tmp_path / ".env"
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    env_file.write_text(template, encoding="utf-8")
    bootstrap = tmp_path / "data/agent/access_bootstrap"
    status_path = tmp_path / "status.json"
    audit_path = tmp_path / "data/agent/access_log.jsonl"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        requested_port = sock.getsockname()[1]

    env = os.environ.copy()
    for key in list(env):
        if key.startswith("ASTOCK_ACCESS_") or key in {
            "TUSHARE_TOKEN",
            "TUSHARE_API_URL",
            "DEEPSEEK_API_KEY",
            "DEEPSEEK_BASE",
            "AGENT_API_KEY",
            "ASTOCK_ADVISOR_DEMO",
        }:
            env.pop(key, None)
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "TEMP": str(server_tmp),
            "TMP": str(server_tmp),
            "ASTOCK_ENV_FILE": str(env_file),
            "ASTOCK_ACCESS_BOOTSTRAP_FILE": str(bootstrap),
            "ASTOCK_STATUS_PATH": str(status_path),
            "ASTOCK_ACCESS_SESSION_DIR": str(tmp_path / "data/agent/sessions"),
            "ASTOCK_ACCESS_AUDIT_LOG": str(audit_path),
            "ASTOCK_ACCESS_SECRET_PATH": str(tmp_path / "data/agent/access_secret"),
            "ASTOCK_HOST": "127.0.0.1",
            "ASTOCK_PORT": str(requested_port),
            "ASTOCK_AUTO_RECOMMEND": "0",
            "ASTOCK_CACHE_DIR": str(tmp_path / "cache"),
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
            "GRADIO_ANALYTICS_ENABLED": "False",
        }
    )
    process = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "app.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    lines: list[str] = []
    finished = threading.Event()

    def _reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line.rstrip())
        finished.set()

    threading.Thread(target=_reader, daemon=True).start()
    session = requests.Session()
    session.trust_env = False
    try:
        deadline = time.monotonic() + 90
        password = ""
        while time.monotonic() < deadline:
            match = re.search(r"密码\s+(\S+)", "\n".join(lines))
            if match:
                password = match.group(1)
                break
            if process.poll() is not None and finished.is_set():
                pytest.fail("app.py 启动失败：\n" + "\n".join(lines[-80:]))
            time.sleep(0.2)
        assert password, "app.py 没有输出首次生成的访问密码：\n" + "\n".join(lines[-80:])

        port = requested_port
        base = ""
        while time.monotonic() < deadline:
            text = "\n".join(lines)
            started = re.search(r"启动中：http://127\.0\.0\.1:(\d+)/", text)
            if started:
                port = int(started.group(1))
                base = f"http://127.0.0.1:{port}"
            if base:
                try:
                    response = session.get(base + "/", timeout=2)
                    if response.status_code in {200, 401}:
                        break
                except requests.RequestException:
                    pass
            if process.poll() is not None and finished.is_set():
                pytest.fail("app.py 提前退出：\n" + "\n".join(lines[-80:]))
            time.sleep(0.25)
        else:
            pytest.fail("等待 app.py HTTP 服务超时：\n" + "\n".join(lines[-80:]))

        assert bootstrap.read_text(encoding="utf-8").strip() == password
        assert env_file.read_text(encoding="utf-8") == template
        assert session.get(base + "/config", timeout=10).status_code == 401
        bad = session.post(
            base + "/login",
            data={"username": "owner", "password": "wrong-password", "session_hash": "e2e"},
            timeout=10,
        )
        assert bad.status_code == 400
        good = session.post(
            base + "/login",
            data={"username": "owner", "password": password, "session_hash": "e2e"},
            timeout=10,
        )
        assert good.status_code == 200
        assert good.json().get("success") is True
        assert session.get(base + "/config", timeout=10).status_code == 200
        state = json.loads(status_path.read_text(encoding="utf-8"))
        assert state["gate"] == "password"
        assert state["port"] == port
        assert state["state"] == "starting"
        audit = audit_path.read_text(encoding="utf-8")
        assert password not in audit
        assert "login_success" in audit
    finally:
        session.close()
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_page_callbacks_use_session_credentials_and_isolate_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 env key 时，Today/Portfolio、命令面板、AI 对话都按当前页面 SID 取 BYOK。"""

    app = pytest.importorskip("app")
    for name in (
        "TUSHARE_TOKEN",
        "TUSHARE_API_URL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE",
        "AGENT_API_KEY",
        "ASTOCK_ADVISOR_DEMO",
        "ASTOCK_ADVISOR_BOOK",
        "ASTOCK_ADVISOR_IPS",
        "ASTOCK_ADVISOR_POLICY",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg.clear_sessions()
    cfg.forget_secrets()
    cfg.register_session("sid-a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("sid-b", _creds(TOKEN_B, KEY_B))

    # ---- Today / Portfolio：真实 build_today/build_portfolio_review，只替换账本取数
    for name in ("ASTOCK_ADVISOR_BOOK", "ASTOCK_ADVISOR_IPS", "ASTOCK_ADVISOR_POLICY"):
        monkeypatch.setenv(name, str(tmp_path / f"{name}.json"))
    monkeypatch.setattr(app.SecuritiesBook, "load_json", lambda path: object())
    monkeypatch.setattr(app.IpsBook, "load_json", lambda path: object())
    monkeypatch.setattr(app.AllocationPolicy, "load_json", lambda path: object())
    context = app.demo_advisor_context()
    market = app.MarketData(
        as_of=context.as_of,
        source="tushare",
        prices={},
        benchmark=None,
        profiles={},
        notes=(),
    )
    seen_tokens: list[str] = []

    def fake_context_from_tushare(book, ips, policy):
        token = cfg.current_credentials().tushare_token
        seen_tokens.append(token)
        if not token:
            raise RuntimeError("缺少 TUSHARE_TOKEN")
        return context, market

    monkeypatch.setattr(app, "_build_advisor_context_from_tushare", fake_context_from_tushare)
    markdown_a = app._advisor_workspace_markdown("sid-a")
    markdown_b = app._advisor_workspace_markdown("sid-b")
    markdown_c = app._advisor_workspace_markdown("sid-unregistered")
    assert "接入资产账本" not in markdown_a["today"]
    assert seen_tokens == [TOKEN_A, TOKEN_B, ""]
    assert "接入资产账本" not in markdown_b["today"]
    assert "接入资产账本" in markdown_c["today"]

    # ---- 命令面板：对象跳转走 single() 应使用页面 SID
    seen_tokens.clear()
    monkeypatch.setattr(app, "_SHELL", {"shell": SimpleNamespace(catalog=[])})
    monkeypatch.setattr(app, "_RESEARCH_SINGLE", {"md": object(), "plot": object(), "pattern": object()})
    monkeypatch.setattr(app, "resolve_object_target", lambda query, catalog: "600519.SH")
    monkeypatch.setattr(
        app,
        "_single_impl",
        lambda *args, **kwargs: (
            seen_tokens.append(cfg.current_credentials().tushare_token) or "md",
            "plot",
            "pattern",
        ),
    )
    assert app._open_command_object("贵州茅台", "light", "sid-a")[0] == "md"
    assert app._open_command_object("贵州茅台", "light", "sid-b")[0] == "md"
    assert seen_tokens == [TOKEN_A, TOKEN_B]

    # ---- AI 对话页面上下文：同样按 SID 解析 DeepSeek/凭证环境
    seen_keys: list[str] = []
    monkeypatch.setattr(
        app,
        "_chat_page_context_impl",
        lambda question, p_text="": seen_keys.append(
            cfg.current_credentials().deepseek_api_key
        )
        or "ctx",
    )
    assert app._chat_page_context("问题", "", "sid-a") == "ctx"
    assert app._chat_page_context("问题", "", "sid-b") == "ctx"
    assert app._chat_page_context("问题", "", "sid-unregistered") == "ctx"
    assert seen_keys == [KEY_A, KEY_B, ""]


def test_agent_controller_rebuilds_model_when_session_key_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from astock.agent import chat as agent_chat
    from astock.agent import gateway as agent_gateway

    for name in ("DEEPSEEK_API_KEY", "AGENT_API_KEY", "TUSHARE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    cfg.clear_sessions()
    cfg.forget_secrets()
    cfg.register_session("sid-a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("sid-b", _creds(TOKEN_B, KEY_B))
    created: list[str] = []

    def fake_create_agent_model(*, probe: bool = True, **kwargs: Any):
        assert probe is False
        key = cfg.current_credentials().deepseek_api_key
        created.append(key)
        return SimpleNamespace(provider="deepseek", model="fake-model")

    monkeypatch.setattr(agent_gateway, "create_agent_model", fake_create_agent_model)
    controller = agent_chat.AgentChatController(
        context_provider=lambda question: "",
        db_path=tmp_path / "agent.sqlite",
    )
    with cfg.use_session("sid-a"):
        banner = controller.model_banner()
        model_a = controller._model
    assert "fake-model" in banner and KEY_A not in banner
    with cfg.use_session("sid-b"):
        controller.model_banner()
        model_b = controller._model
    with cfg.use_session("sid-a"):
        controller.model_banner()
        model_a_again = controller._model
    assert model_a is not model_b
    assert model_a_again is not model_b and model_a_again is not model_a
    cfg.drop_session("sid-b")
    with cfg.use_session("sid-b"):
        controller.model_banner()
    assert created == [KEY_A, KEY_B, KEY_A, ""]


def test_real_gradio_worker_byok_isolation_and_error_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 Gradio worker：默认控制器/默认模型工厂按页 SID 用 BYOK，错误全链路脱敏。"""

    gr = pytest.importorskip("gradio")
    pytest.importorskip("gradio_client")
    from gradio_client import Client

    from astock.agent import gateway as gw
    from astock.agent.gateway import ChatResult
    from astock.agent_chat_ui import build_agent_chat_tab

    for name in (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE",
        "AGENT_API_KEY",
        "AGENT_PROVIDER",
        "AGENT_MODEL",
        "AGENT_BASE_URL",
        "TUSHARE_TOKEN",
        "ASTOCK_ADVISOR_DEMO",
    ):
        monkeypatch.delenv(name, raising=False)
    # 拆开拼接，避免公开仓库密钥扫描把测试里的伪密钥误判成真实 DeepSeek key。
    server_key = "-".join(("sk", "server", "fallback", "0123456789"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", server_key)
    monkeypatch.setenv("AGENT_USAGE_LOG", str(tmp_path / "usage.jsonl"))
    monkeypatch.setenv("GRADIO_ANALYTICS_ENABLED", "False")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,::1")
    cfg.clear_sessions()
    cfg.forget_secrets()
    cfg.register_session("sid-a", _creds(TOKEN_A, KEY_A))
    cfg.register_session("sid-b", _creds(TOKEN_B, KEY_B))

    calls: list[tuple[str, str]] = []

    def fake_complete(self, messages, tools, *, temperature: float = 0.2):
        current = cfg.current_credentials().deepseek_api_key
        calls.append((current, self.api_key))
        label = "A" if current == KEY_A else "B" if current == KEY_B else "?"
        return ChatResult(
            content=f"reply-{label}",
            model=self.model,
            provider=self.provider,
        )

    monkeypatch.setattr(gw.DeepSeekAdapter, "complete", fake_complete)
    db_path = tmp_path / "agent.sqlite"
    with gr.Blocks(analytics_enabled=False) as demo:
        credential_state = gr.State("")
        session_id_input = gr.Textbox(value="")
        setter = gr.Button("set")
        setter.click(
            lambda sid: sid,
            [session_id_input],
            [credential_state],
            api_name="set_session",
        )
        # 外部传入 credential_state；不传 controller，让页面走真实默认控制器和默认模型工厂。
        build_agent_chat_tab(
            credential_state=credential_state,
            db_path=db_path,
            context_provider=lambda _question: "",
        )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    demo.queue().launch(
        server_name="127.0.0.1",
        server_port=port,
        prevent_thread_lock=True,
        quiet=True,
        show_error=True,
    )
    base = f"http://127.0.0.1:{port}/"
    try:
        client_a = Client(base, verbose=False)
        client_b = Client(base, verbose=False)
        client_a.predict("sid-a", api_name="/set_session")
        client_b.predict("sid-b", api_name="/set_session")
        out_a = client_a.predict("question from A", [], [], api_name="/respond")
        out_b = client_b.predict("question from B", [], [], api_name="/respond")
        out_a_again = client_a.predict("question from A again", [], [], api_name="/respond")

        assert calls == [(KEY_A, KEY_A), (KEY_B, KEY_B), (KEY_A, KEY_A)]
        for out in (out_a, out_b, out_a_again):
            assert out[5].startswith("✅"), out[5]
        assert server_key not in repr((out_a, out_b, out_a_again))

        # 真实 ChatGateway 捕获底层 adapter 异常并降级：UI/用量日志都不能带出原文密钥。
        def boom_adapter(self, messages, tools, *, temperature: float = 0.2):
            raise RuntimeError(f"upstream boom key={KEY_B} token={TOKEN_B}")

        monkeypatch.setattr(gw.DeepSeekAdapter, "complete", boom_adapter)
        out_b_error = client_b.predict("B fallback", [], [], api_name="/respond")
        assert out_b_error[5].startswith("✅"), out_b_error[5]
        usage = (tmp_path / "usage.jsonl").read_text(encoding="utf-8")
        assert KEY_B not in usage and TOKEN_B not in usage
        assert KEY_A not in usage and TOKEN_A not in usage
        assert server_key not in usage

        # runtime 层的 model.complete 异常会进入 result.error/done/status 和审计库；
        # 这些路径都必须先 redact，不能只在 Gradio 最外层 except 里兜底。
        def boom_agent_model(self, messages, tools, *, temperature: float = 0.2):
            raise RuntimeError(f"runtime boom key={KEY_A} token={TOKEN_A}")

        monkeypatch.setattr(gw.AgentModelAdapter, "complete", boom_agent_model)
        out_a_error = client_a.predict("A runtime error", [], [], api_name="/respond")
        status = out_a_error[5]
        assert status.startswith("⚠️ 模型调用失败"), status
        assert "RuntimeError: runtime boom" in status
        assert "********" in status

        combined = repr((out_a, out_b, out_a_again, out_b_error, out_a_error))
        for secret in (KEY_A, KEY_B, TOKEN_A, TOKEN_B, server_key):
            assert secret not in combined
        raw_db = db_path.read_bytes()
        for secret in (KEY_A, KEY_B, TOKEN_A, TOKEN_B):
            assert secret.encode("utf-8") not in raw_db

        import sqlite3

        conn = sqlite3.connect(db_path)
        try:
            failed = conn.execute(
                "SELECT status, error FROM agent_runs WHERE status = 'failed'"
            ).fetchall()
        finally:
            conn.close()
        assert any(
            error and "RuntimeError: runtime boom" in str(error) and "********" in str(error)
            for _status, error in failed
        ), failed
    finally:
        demo.close()


def test_respond_exception_path_redacts_step_fields_before_rendering() -> None:
    """评审第 4 轮：异常兜底不能把 StepRecord 原文经 renderer 截断后漏出。"""

    gr = pytest.importorskip("gradio")
    from astock.agent.chat import ChatEvent
    from astock.agent.types import StepRecord, ToolResult
    from astock.agent_chat_ui import build_agent_chat_tab

    ui_key = "-".join(("sk", "ui", "ZYXWVUTSRQPONMLKJIHGFEDCBA987654"))
    cfg.register_session("ui-redaction", cfg.Credentials(deepseek_api_key=ui_key))
    step = StepRecord(
        index=1,
        plan="plan " + ui_key,
        tool="probe",
        arguments={"key": ui_key},
        result=ToolResult(
            text="credential=" + ui_key,
            error="tool-error=" + ui_key,
            source="source=" + ui_key,
        ),
        observation="observation=" + "x" * 290 + ui_key,
        reflection="reflection=" + ui_key,
        tokens=1,
        elapsed=0.1,
    )

    class _BoomController:
        def model_banner(self) -> str:
            return "boom"

        def ask(self, text: str, attachments: Any = (), files: Any = ()):
            yield ChatEvent(kind="step", step=step, text="")
            raise RuntimeError("boom " + "x" * 290 + ui_key)

        def interrupt(self) -> str:
            return ""

        def new_session(self) -> None:
            return None

    with gr.Blocks(analytics_enabled=False):
        components = build_agent_chat_tab(controller=_BoomController())
    frames = list(components["respond"]("问题", [], [], []))
    assert len(frames) >= 2

    final = frames[-1]
    assert "本轮出错" in final[5]
    assert "********" in final[5]
    assert "********" in final[2]
    dumped = repr(frames)
    assert ui_key not in dumped
    assert ui_key[:12] not in dumped
    assert ui_key[-12:] not in dumped
