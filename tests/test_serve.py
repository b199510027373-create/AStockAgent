"""一键启动入口（astock.serve）的单元测试：引导、门禁、状态与参数。"""

from __future__ import annotations

import json
import os

import pytest

from astock import serve
from astock.access import AccessConfigError, hash_password
from astock.deploy import read_env_file


@pytest.fixture(autouse=True)
def _clean_access_env():
    """进程环境里不能残留上个用例的 ASTOCK_ACCESS_*。"""

    def _keys():
        return [key for key in os.environ if key.startswith("ASTOCK_ACCESS_")]

    for key in _keys():
        os.environ.pop(key, None)
    yield
    for key in _keys():
        os.environ.pop(key, None)


def _write_env(path, **values):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )
    return path


def test_parser_defaults():
    args = serve.build_parser().parse_args([])
    assert args.host == "127.0.0.1"
    assert args.port == 7861
    assert args.share is False
    assert args.no_bootstrap is False
    assert args.env_file.endswith(".env")


def test_prepare_environment_reads_env_file(tmp_path):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="pw-from-file")
    result = serve.prepare_environment(env_file)
    assert result.source == "env-file"
    assert result.generated is False
    assert os.environ["ASTOCK_ACCESS_PASSWORD"] == "pw-from-file"


def test_prepare_environment_overrides_empty_password_from_template(tmp_path):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="")
    os.environ["ASTOCK_ACCESS_PASSWORD"] = ""
    result = serve.prepare_environment(env_file)
    assert result.generated is True
    assert result.password
    # 空模板不能挡住首次启动：运行时环境必须被生成的密码覆盖
    assert os.environ["ASTOCK_ACCESS_PASSWORD"] == result.password
    assert env_file.read_text(encoding="utf-8") == "ASTOCK_ACCESS_PASSWORD=\n"
    restored = (tmp_path / "data/agent/access_bootstrap").read_text(encoding="utf-8").strip()
    assert restored == result.password


def test_prepare_environment_generates_when_missing(tmp_path):
    env_file = tmp_path / ".env"
    result = serve.prepare_environment(env_file)
    assert result.generated is True
    assert os.environ["ASTOCK_ACCESS_PASSWORD"] == result.password
    bootstrap = tmp_path / "data/agent/access_bootstrap"
    assert bootstrap.read_text(encoding="utf-8").strip() == result.password
    assert not env_file.exists()


def test_prepare_environment_restores_generated_password_on_restart(tmp_path):
    env_file = tmp_path / ".env"
    first = serve.prepare_environment(env_file)
    assert first.generated is True
    os.environ.pop("ASTOCK_ACCESS_PASSWORD", None)
    second = serve.prepare_environment(env_file)
    assert second.generated is False
    assert second.source == "bootstrap-file"
    assert second.password == first.password
    assert os.environ["ASTOCK_ACCESS_PASSWORD"] == first.password


def test_prepare_environment_process_password_wins_over_file_hash(tmp_path, monkeypatch):
    env_file = _write_env(
        tmp_path / ".env",
        ASTOCK_ACCESS_PASSWORD_HASH=hash_password("file-pw"),
    )
    monkeypatch.setenv("ASTOCK_ACCESS_PASSWORD", "process-pw")
    monkeypatch.delenv("ASTOCK_ACCESS_PASSWORD_HASH", raising=False)

    result = serve.prepare_environment(env_file)
    assert result.source == "env"
    assert result.password == "process-pw"
    assert "ASTOCK_ACCESS_PASSWORD_HASH" not in os.environ

    gate, enabled = serve.build_gate(env_file)
    assert enabled is True
    assert gate.authenticate("owner", "process-pw", client="precedence-ok") is True
    assert gate.authenticate("owner", "file-pw", client="precedence-bad") is False


def test_build_gate_process_password_wins_over_file_hash(tmp_path, monkeypatch):
    env_file = _write_env(
        tmp_path / ".env",
        ASTOCK_ACCESS_PASSWORD_HASH=hash_password("file-pw"),
    )
    monkeypatch.setenv("ASTOCK_ACCESS_PASSWORD", "process-pw")
    monkeypatch.delenv("ASTOCK_ACCESS_PASSWORD_HASH", raising=False)

    gate, enabled = serve.build_gate(env_file)
    assert enabled is True
    assert gate.authenticate("owner", "process-pw", client="precedence-direct") is True
    assert gate.authenticate("owner", "file-pw", client="precedence-direct-bad") is False


def test_config_local_env_does_not_mix_file_hash_with_process_password(
    tmp_path, monkeypatch
):
    from astock import config as astock_config

    env_file = tmp_path / ".env"
    env_file.write_text(
        f"ASTOCK_ACCESS_PASSWORD_HASH={hash_password('file-pw')}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ASTOCK_ACCESS_PASSWORD", "process-pw")
    monkeypatch.delenv("ASTOCK_ACCESS_PASSWORD_HASH", raising=False)

    astock_config._load_local_env(env_file)

    assert os.environ["ASTOCK_ACCESS_PASSWORD"] == "process-pw"
    assert "ASTOCK_ACCESS_PASSWORD_HASH" not in os.environ


def test_prepare_environment_without_bootstrap_does_not_write(tmp_path):
    env_file = tmp_path / ".env"
    result = serve.prepare_environment(env_file, bootstrap=False)
    assert result.source == "missing"
    assert not env_file.exists()


def test_build_gate_enabled_and_secret_path(tmp_path):
    env_file = _write_env(tmp_path / "env" / ".env", ASTOCK_ACCESS_PASSWORD="pw")
    gate, enabled = serve.build_gate(env_file)
    assert enabled is True
    assert gate.settings.secret_path == tmp_path / "env" / "data/agent/access_secret"
    assert gate.authenticate("owner", "pw") is True
    assert gate.authenticate("owner", "wrong") is False


def test_build_gate_fails_without_password(tmp_path):
    env_file = tmp_path / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("", encoding="utf-8")
    with pytest.raises(AccessConfigError):
        serve.build_gate(env_file)


def test_build_gate_allows_explicit_insecure(tmp_path):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_ALLOW_INSECURE="1")
    gate, enabled = serve.build_gate(env_file)
    assert enabled is False
    assert gate.settings.allow_insecure is True


def test_record_started_writes_status(tmp_path):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="pw")
    gate, enabled = serve.build_gate(env_file)
    status_path = tmp_path / "serve_status.json"
    serve._record_started(
        status_path, gate=gate, enabled=enabled, host="127.0.0.1", port=7861
    )
    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload["entrypoint"] == "astock.serve"
    assert payload["gate_enabled"] is True
    assert payload["pid"] == os.getpid()
    assert "started_at" in payload


def test_main_launches_with_gate_and_status(tmp_path, monkeypatch):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="pw")
    status_path = tmp_path / "serve_status.json"
    calls = {}

    def fake_launch(gate, enabled, *, host, port, share=False):
        calls.update(gate=gate, enabled=enabled, host=host, port=port, share=share)

    monkeypatch.setattr(serve, "launch", fake_launch)
    code = serve.main(
        [
            "--env-file",
            str(env_file),
            "--status-path",
            str(status_path),
            "--port",
            "7861",
            "--no-port-scan",
        ]
    )
    assert code == 0
    assert calls["enabled"] is True
    assert calls["host"] == "127.0.0.1"
    assert calls["port"] == 7861
    assert calls["share"] is False
    assert read_env_file(env_file)["ASTOCK_ACCESS_PASSWORD"] == "pw"
    assert json.loads(status_path.read_text(encoding="utf-8"))["gate_enabled"] is True


def test_main_threads_share_flag(tmp_path, monkeypatch):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="pw")
    calls = {}
    monkeypatch.setattr(
        serve,
        "launch",
        lambda gate, enabled, *, host, port, share=False: calls.update(share=share),
    )
    code = serve.main(
        [
            "--env-file",
            str(env_file),
            "--status-path",
            str(tmp_path / "status.json"),
            "--port",
            "7861",
            "--no-port-scan",
            "--share",
        ]
    )
    assert code == 0
    assert calls["share"] is True


def test_main_fails_without_password_when_bootstrap_disabled(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / "missing.env"
    monkeypatch.setattr(serve, "launch", lambda *a, **k: pytest.fail("不应启动"))

    code = serve.main(
        [
            "--env-file",
            str(env_file),
            "--status-path",
            str(tmp_path / "status.json"),
            "--no-bootstrap",
            "--port",
            "7861",
            "--no-port-scan",
        ]
    )
    assert code == 2
    assert "启动失败" in capsys.readouterr().err
    assert not env_file.exists()


def test_main_reports_port_exhaustion(tmp_path, monkeypatch, capsys):
    env_file = _write_env(tmp_path / ".env", ASTOCK_ACCESS_PASSWORD="pw")
    monkeypatch.setattr(serve, "launch", lambda *a, **k: pytest.fail("不应启动"))

    def exhausted(host, start, count):
        raise RuntimeError("端口都被占用")

    monkeypatch.setattr(serve, "pick_port", exhausted)
    code = serve.main(["--env-file", str(env_file), "--port", "7861"])
    assert code == 2
    assert "端口都被占用" in capsys.readouterr().err
