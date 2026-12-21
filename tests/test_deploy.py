"""部署辅助（astock.deploy）的单元测试：密码引导、状态文件、端口探测。"""

from __future__ import annotations

import json
import os
import socket

import pytest

from astock import deploy


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_read_env_file_parses_comments_quotes_and_export(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "\n"
        "export ASTOCK_ACCESS_USERNAME=alice\n"
        "ASTOCK_ACCESS_PASSWORD='plain password'\n"
        'ASTOCK_ACCESS_TTL_HOURS="6"\n'
        "ASTOCK_ACCESS_PASSWORD=later-wins\n",
        encoding="utf-8",
    )
    values = deploy.read_env_file(env_file)
    assert values["ASTOCK_ACCESS_USERNAME"] == "alice"
    assert values["ASTOCK_ACCESS_PASSWORD"] == "later-wins"
    assert values["ASTOCK_ACCESS_TTL_HOURS"] == "6"


def test_read_env_file_missing_returns_empty(tmp_path):
    assert deploy.read_env_file(tmp_path / "nope.env") == {}


def test_read_env_file_handles_utf8_bom(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_bytes("\ufeffASTOCK_ACCESS_PASSWORD=pw\n".encode("utf-8"))
    assert deploy.read_env_file(env_file) == {"ASTOCK_ACCESS_PASSWORD": "pw"}


def test_ensure_access_password_generates_and_persists(tmp_path):
    env_file = tmp_path / ".env"
    result = deploy.ensure_access_password(env_file, env={})
    assert result.generated is True
    assert result.source == "generated"
    assert result.password and len(result.password) >= 20
    assert result.needs_login is True
    bootstrap = tmp_path / "data/agent/access_bootstrap"
    assert result.location == str(bootstrap)
    assert bootstrap.read_text(encoding="utf-8").strip() == result.password
    assert not env_file.exists()
    if os.name != "nt":
        assert (bootstrap.stat().st_mode & 0o777) == 0o600

    second = deploy.ensure_access_password(env_file, env={})
    assert second.generated is False
    assert second.source == "bootstrap-file"
    assert second.password == result.password


def test_ensure_access_password_prefers_process_env(tmp_path):
    result = deploy.ensure_access_password(
        tmp_path / ".env", env={"ASTOCK_ACCESS_PASSWORD": "from-env"}
    )
    assert result.source == "env"
    assert result.password == "from-env"
    assert not (tmp_path / ".env").exists()


def test_ensure_access_password_accepts_hash_without_plaintext(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ASTOCK_ACCESS_PASSWORD_HASH=pbkdf2_sha256$1$a$b\n", encoding="utf-8")
    result = deploy.ensure_access_password(env_file, env={})
    assert result.source == "env-file-hash"
    assert result.password == ""
    assert result.configured is True


def test_ensure_access_password_respects_insecure_opt_in(tmp_path):
    env_file = tmp_path / ".env"
    result = deploy.ensure_access_password(
        env_file, env={"ASTOCK_ACCESS_ALLOW_INSECURE": "1"}
    )
    assert result.source == "insecure"
    assert result.needs_login is False
    assert not env_file.exists()


def test_write_read_status_roundtrip(tmp_path):
    status_path = tmp_path / "data/serve_status.json"
    written = deploy.write_status(status_path, {"port": 7861, "pid": 42})
    assert written == status_path
    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload["port"] == 7861
    assert "updated_at" in payload
    assert deploy.read_status(status_path)["pid"] == 42


def test_read_status_invalid_returns_none(tmp_path):
    status_path = tmp_path / "status.json"
    status_path.write_text("{not json", encoding="utf-8")
    assert deploy.read_status(status_path) is None
    assert deploy.read_status(tmp_path / "missing.json") is None


def test_port_available_and_zero_port():
    assert deploy.port_available("127.0.0.1", 0) is True
    port = _free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", port))
        busy.listen(1)
        assert deploy.port_available("127.0.0.1", port) is False
        with pytest.raises(RuntimeError):
            deploy.pick_port("127.0.0.1", port, count=1)


def test_pick_port_skips_busy_port():
    port = _free_port()
    start = max(1, port - 25)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", port))
        busy.listen(1)
        chosen = deploy.pick_port("127.0.0.1", start, count=port - start + 26)
    assert chosen != port
    assert deploy.port_available("127.0.0.1", chosen)


def test_pick_port_rejects_invalid_count():
    with pytest.raises(ValueError):
        deploy.pick_port("127.0.0.1", 8000, count=0)


def test_hash_password_cli_prints_verifiable_hash(capsys):
    code = deploy.main(["hash-password", "--password", "s3cret"])
    assert code == 0
    stored = capsys.readouterr().out.strip()
    from astock.access import verify_password

    assert stored.startswith("pbkdf2_sha256$")
    assert verify_password("s3cret", stored) is True
    assert verify_password("wrong", stored) is False


def test_cli_without_command_errors():
    with pytest.raises(SystemExit) as excinfo:
        deploy.main([])
    assert excinfo.value.code == 2


def test_bootstrap_file_survives_container_rebuild(tmp_path):
    """模拟镜像重建：.env 仍是空模板，只有数据卷里的 bootstrap 文件保留。"""

    env_file = tmp_path / ".env"
    env_file.write_text("ASTOCK_ACCESS_PASSWORD=\n", encoding="utf-8")
    first = deploy.ensure_access_password(env_file, env={})
    assert first.generated is True
    # 重建 = 新的空环境 + 同一个数据目录；密码必须能恢复而不是悄悄换密
    rebuilt = deploy.ensure_access_password(env_file, env={})
    assert rebuilt.generated is False
    assert rebuilt.source == "bootstrap-file"
    assert rebuilt.password == first.password
    assert env_file.read_text(encoding="utf-8") == "ASTOCK_ACCESS_PASSWORD=\n"


def test_bootstrap_path_can_be_overridden(tmp_path, monkeypatch):
    target = tmp_path / "custom" / "access_bootstrap"
    monkeypatch.setenv("ASTOCK_ACCESS_BOOTSTRAP_FILE", str(target))
    result = deploy.ensure_access_password(tmp_path / ".env", env={})
    assert result.generated is True
    assert target.read_text(encoding="utf-8").strip() == result.password
    assert not (tmp_path / "data/agent/access_bootstrap").exists()


def test_ensure_access_password_leaves_existing_env_untouched(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("TUSHARE_TOKEN=abc", encoding="utf-8")
    result = deploy.ensure_access_password(env_file, env={})
    text = env_file.read_text(encoding="utf-8")
    assert text == "TUSHARE_TOKEN=abc"
    assert result.password not in text
    bootstrap = tmp_path / "data/agent/access_bootstrap"
    assert bootstrap.read_text(encoding="utf-8").strip() == result.password
    if os.name != "nt":
        assert (bootstrap.stat().st_mode & 0o777) == 0o600


def test_generated_password_is_registered_for_log_redaction(tmp_path):
    from astock import config

    config.forget_secrets()
    try:
        env_file = tmp_path / ".env"
        env_file.write_text("ASTOCK_ACCESS_PASSWORD=\n", encoding="utf-8")
        result = deploy.ensure_access_password(env_file, env={})
        assert result.password
        assert result.password not in config.redact(f"启动失败: {result.password}")
        assert "********" in config.redact(f"启动失败: {result.password}")
        # 生成后重启（从 bootstrap 文件恢复）也要能脱敏
        config.forget_secrets()
        restored = deploy.ensure_access_password(env_file, env={})
        assert restored.password == result.password
        assert result.password not in config.redact(f"恢复: {restored.password}")
    finally:
        config.forget_secrets()


def test_bootstrap_file_is_created_under_persistent_data_dir_for_compose(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ASTOCK_ACCESS_PASSWORD=\n", encoding="utf-8")
    result = deploy.ensure_access_password(env_file, env={})
    bootstrap = tmp_path / "data/agent/access_bootstrap"
    assert result.location == str(bootstrap)
    assert bootstrap.parent.name == "agent" and bootstrap.parent.parent.name == "data"
    assert bootstrap.read_text(encoding="utf-8").strip() == result.password
