"""健康检查（astock.health）的单元测试：门禁、provider、库、目录、探针。"""

from __future__ import annotations

import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from astock import health
from astock.access import AccessSettings
from astock.health import Check, HealthReport


def _gateway(**overrides):
    values = {"provider": "rule", "model": "", "base_url": "", "api_key": ""}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_access_gate_configured_ok(tmp_path):
    settings = AccessSettings(password_hash="x", session_dir=tmp_path / "s")
    check = health.check_access_gate(settings)
    assert check.ok is True
    assert check.required is True


def test_access_gate_missing_password_fails():
    check = health.check_access_gate(AccessSettings())
    assert check.ok is False
    assert check.required is True
    assert "ASTOCK_ACCESS_PASSWORD" in check.detail


def test_access_gate_insecure_is_a_warning():
    check = health.check_access_gate(
        AccessSettings(allow_insecure=True, require_password=True)
    )
    assert check.ok is False
    assert check.required is False


def test_access_gate_optional_is_a_warning():
    check = health.check_access_gate(
        AccessSettings(password_hash="x", require_password=False)
    )
    assert check.ok is False
    assert check.required is False


def test_model_provider_rule_ok():
    assert health.check_model_provider(_gateway()).ok is True


def test_model_provider_deepseek_without_key_fails():
    check = health.check_model_provider(_gateway(provider="deepseek"))
    assert check.ok is False
    assert "AGENT_API_KEY" in check.detail


def test_model_provider_deepseek_with_key_ok():
    check = health.check_model_provider(
        _gateway(provider="deepseek", api_key="sk-x", model="deepseek-chat")
    )
    assert check.ok is True


def test_model_provider_openai_compatible_needs_base_url():
    assert (
        health.check_model_provider(_gateway(provider="openai_compatible")).ok
        is False
    )
    check = health.check_model_provider(
        _gateway(
            provider="openai_compatible",
            base_url="http://127.0.0.1:8000/v1",
            model="qwen2.5-7b-instruct",
        )
    )
    assert check.ok is True
    assert "127.0.0.1:8000" in check.detail


def test_model_provider_unknown_fails():
    check = health.check_model_provider(_gateway(provider="mystery"))
    assert check.ok is False
    assert "mystery" in check.detail


def test_check_writable_dir_ok_and_failure(tmp_path):
    good = health.check_writable_dir(tmp_path / "exports", "导出")
    assert good.ok is True
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    bad = health.check_writable_dir(blocker / "child", "导出")
    assert bad.ok is False


def test_check_database_creates_detection_and_quick_check(tmp_path):
    missing = health.check_database(tmp_path / "new.db")
    assert missing.ok is True
    assert "首次运行" in missing.detail

    db_path = tmp_path / "astock.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE audit (id INTEGER)")
    connection.commit()
    connection.close()
    alive = health.check_database(db_path)
    assert alive.ok is True
    assert "完整性检查通过" in alive.detail

    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a sqlite file" * 100)
    assert health.check_database(broken).ok is False


def test_check_status_file_missing_and_present(tmp_path):
    status = tmp_path / "serve_status.json"
    optional = health.check_status_file(status, expect_running=False)
    assert optional.ok is False and optional.required is False
    required = health.check_status_file(status, expect_running=True)
    assert required.ok is False and required.required is True

    import os

    from astock.deploy import write_status

    write_status(status, {"host": "127.0.0.1", "port": 7861, "pid": os.getpid()})
    present = health.check_status_file(status, expect_running=True)
    assert present.ok is True
    assert "7861" in present.detail


def test_pid_alive_detects_current_and_dead_processes():
    import os

    assert health._pid_alive(os.getpid()) is True
    assert health._pid_alive(999_999) is False
    assert health._pid_alive(None) is False
    assert health._pid_alive("not-a-pid") is False


def test_check_status_file_marks_stale_process(tmp_path):
    from astock.deploy import write_status

    status = tmp_path / "serve_status.json"
    write_status(status, {"host": "127.0.0.1", "port": 7861, "pid": 999_999})
    check = health.check_status_file(status, expect_running=False)
    assert check.ok is False
    assert "进程已退出" in check.detail


class _UnauthorizedHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.end_headers()

    def log_message(self, *args):  # 静音测试输出
        pass


@pytest.fixture
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UnauthorizedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def test_check_http_accepts_auth_required(http_server):
    check = health.check_http(http_server)
    assert check.ok is True
    assert "401" in check.detail


def test_check_http_unreachable_fails():
    check = health.check_http("http://127.0.0.1:9/", timeout=0.5)
    assert check.ok is False


def test_health_report_failed_and_warned():
    report = HealthReport(
        [
            Check("a", True, "ok"),
            Check("b", False, "bad", required=False),
            Check("c", False, "boom"),
        ]
    )
    assert report.ok is False
    assert [item.name for item in report.failed] == ["c"]
    assert [item.name for item in report.warned] == ["b"]
    assert report.to_dict()["ok"] is False


def test_run_health_ok_without_status_file(tmp_path):
    report = health.run_health(
        access=AccessSettings(
            password_hash="x",
            session_dir=tmp_path / "sessions",
            secret_path=tmp_path / "secret",
        ),
        gateway=_gateway(),
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "astock.db",
        export_dir=tmp_path / "exports",
        status_path=tmp_path / "status.json",
    )
    assert report.ok is True
    assert any(item.name == "访问门" and item.ok for item in report.checks)
    assert report.render().endswith("结果：通过")


def test_run_health_requires_status_when_expect_running(tmp_path):
    report = health.run_health(
        access=AccessSettings(password_hash="x", session_dir=tmp_path / "s"),
        gateway=_gateway(),
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "astock.db",
        export_dir=tmp_path / "exports",
        status_path=tmp_path / "status.json",
        expect_running=True,
    )
    assert report.ok is False
    assert any("serve_status" in item.detail for item in report.failed)


def test_cli_json_ok(tmp_path, capsys):
    code = health.main(
        [
            "--json",
            "--data-dir",
            str(tmp_path / "data"),
            "--db-path",
            str(tmp_path / "data" / "astock.db"),
            "--export-dir",
            str(tmp_path / "exports"),
            "--status-path",
            str(tmp_path / "status.json"),
        ]
    )
    # 没有配置密码时退出码为 1；这里只验证 JSON 结构与输出契约。
    assert code in {0, 1}
    payload = capsys.readouterr().out
    assert '"checks"' in payload
    assert '"ok"' in payload
