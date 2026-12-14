"""单用户访问门、会话令牌与隔离测试（plan-20261214-001 / ADR-0021）。"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from astock.access import (
    AccessConfigError,
    AccessDenied,
    AccessGate,
    AccessSettings,
    SessionRegistry,
    hash_password,
    verify_password,
)

PASSWORD = "correct horse battery staple"


def _settings(tmp_path: Path, **overrides: object) -> AccessSettings:
    base: dict[str, object] = {
        "password_hash": hash_password(PASSWORD, salt=b"salt" * 4, iterations=1000),
        "secret": b"unit-test-secret",
        "session_dir": tmp_path / "sessions",
        "audit_path": tmp_path / "audit.jsonl",
        "secret_path": tmp_path / "secret",
        "session_ttl_seconds": 3600,
    }
    base.update(overrides)
    return AccessSettings(**base)  # type: ignore[arg-type]


def _gate(tmp_path: Path, *, now: list[float] | None = None, **overrides: object) -> AccessGate:
    clock = (lambda: now[0]) if now is not None else None
    return AccessGate(_settings(tmp_path, **overrides), clock=clock)


# ---- 密码哈希 -------------------------------------------------------------


def test_hash_and_verify_roundtrip() -> None:
    stored = hash_password(PASSWORD)
    assert stored.startswith("pbkdf2_sha256$200000$")
    assert PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password("wrong", stored)


def test_verify_rejects_malformed_hashes() -> None:
    assert not verify_password(PASSWORD, "")
    assert not verify_password(PASSWORD, "plain-text")
    assert not verify_password(PASSWORD, "md5$1$abc$def")
    assert not verify_password("", hash_password(PASSWORD))
    assert not verify_password(PASSWORD, "pbkdf2_sha256$0$abc$def")


def test_hash_rejects_empty_password() -> None:
    with pytest.raises(ValueError):
        hash_password("")


# ---- 配置与启动门 ---------------------------------------------------------


def test_env_password_is_hashed_and_gate_defaults_on(tmp_path: Path) -> None:
    settings = AccessSettings.from_env(
        {"ASTOCK_ACCESS_PASSWORD": PASSWORD}, base_dir=tmp_path
    )
    assert settings.gate_enabled
    assert settings.password_hash.startswith("pbkdf2_sha256$")
    assert verify_password(PASSWORD, settings.password_hash)
    # 同一明文密码两次启动的盐不同，哈希不可复用比较。
    again = AccessSettings.from_env(
        {"ASTOCK_ACCESS_PASSWORD": PASSWORD}, base_dir=tmp_path
    )
    assert again.password_hash != settings.password_hash


def test_missing_password_refuses_to_start(tmp_path: Path) -> None:
    gate = AccessGate(AccessSettings.from_env({}, base_dir=tmp_path))
    assert gate.settings.password_configured is False
    with pytest.raises(AccessConfigError, match="ASTOCK_ACCESS_PASSWORD"):
        gate.ensure_startable()


def test_insecure_opt_in_allows_passwordless_start(tmp_path: Path) -> None:
    gate = AccessGate(
        AccessSettings.from_env(
            {"ASTOCK_ACCESS_ALLOW_INSECURE": "1"}, base_dir=tmp_path
        )
    )
    assert gate.ensure_startable() is False
    assert gate.authenticate("owner", "") is False


def test_optional_gate_disables_authentication_but_keeps_hash(tmp_path: Path) -> None:
    settings = AccessSettings.from_env(
        {
            "ASTOCK_ACCESS_PASSWORD": PASSWORD,
            "ASTOCK_ACCESS_OPTIONAL": "true",
        },
        base_dir=tmp_path,
    )
    assert settings.password_configured
    gate = AccessGate(settings)
    assert gate.ensure_startable() is False


def test_env_parsing_errors_are_loud(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ASTOCK_ACCESS_TTL_HOURS"):
        AccessSettings.from_env(
            {"ASTOCK_ACCESS_TTL_HOURS": "abc"}, base_dir=tmp_path
        )
    with pytest.raises(ValueError, match="ASTOCK_ACCESS_MAX_FAILURES"):
        AccessSettings.from_env(
            {"ASTOCK_ACCESS_MAX_FAILURES": "0"}, base_dir=tmp_path
        )


def test_env_custom_paths_and_audit_off(tmp_path: Path) -> None:
    settings = AccessSettings.from_env(
        {
            "ASTOCK_ACCESS_SESSION_DIR": str(tmp_path / "custom-sessions"),
            "ASTOCK_ACCESS_AUDIT_LOG": "off",
            "ASTOCK_ACCESS_SECRET": "explicit-secret",
        },
        base_dir=tmp_path,
    )
    assert settings.session_dir == tmp_path / "custom-sessions"
    assert settings.audit_path is None
    assert settings.secret == b"explicit-secret"


# ---- 登录与限速 -----------------------------------------------------------


def test_login_issues_verifiable_token(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    token = gate.login("owner", PASSWORD)
    session = gate.verify_token(token)
    assert session is not None
    assert session.username == "owner"
    assert len(session.session_id) == 32
    assert session.expires_at - session.issued_at == 3600


def test_login_rejects_wrong_username_or_password(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    with pytest.raises(AccessDenied):
        gate.login("intruder", PASSWORD)
    with pytest.raises(AccessDenied):
        gate.login("owner", "wrong")
    assert gate.authenticate("owner", PASSWORD) is True


def test_login_throttles_after_repeated_failures(tmp_path: Path) -> None:
    gate = _gate(tmp_path, max_failures=3, lockout_seconds=60)
    for _ in range(3):
        assert gate.authenticate("owner", "wrong", client="10.0.0.9") is False
    # 达到阈值后连正确密码也先被限速挡住。
    assert gate.authenticate("owner", PASSWORD, client="10.0.0.9") is False
    with pytest.raises(AccessDenied, match="尝试次数过多"):
        gate.login("owner", PASSWORD, client="10.0.0.9")
    # 其他客户端不受影响。
    assert gate.authenticate("owner", PASSWORD, client="10.0.0.10") is True

    events = [
        json.loads(line)
        for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    kinds = [item["event"] for item in events]
    assert kinds.count("login_failure") == 3
    assert "login_locked" in kinds
    assert "login_success" in kinds
    raw = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert PASSWORD not in raw
    assert "pbkdf2" not in raw


def test_lockout_expires_after_window(tmp_path: Path) -> None:
    now = [1000.0]
    gate = _gate(tmp_path, now=now, max_failures=2, lockout_seconds=30)
    assert gate.authenticate("owner", "wrong", client="c") is False
    assert gate.authenticate("owner", "wrong", client="c") is False
    assert gate.authenticate("owner", PASSWORD, client="c") is False
    now[0] += 31
    assert gate.authenticate("owner", PASSWORD, client="c") is True


# ---- 令牌 ---------------------------------------------------------------


def test_expired_token_is_rejected(tmp_path: Path) -> None:
    now = [1000.0]
    gate = _gate(tmp_path, now=now, session_ttl_seconds=60)
    token = gate.issue_token()
    assert gate.verify_token(token) is not None
    now[0] += 61
    assert gate.verify_token(token) is None


def test_tampered_token_is_rejected(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    token = gate.issue_token()
    payload, signature = token.split(".")
    assert gate.verify_token(payload + "." + "A" * len(signature)) is None
    assert gate.verify_token(payload + ".x") is None
    assert gate.verify_token("not-a-token") is None
    assert gate.verify_token("") is None
    # 换一个密钥的网关也不能验过别人的令牌。
    other = _gate(tmp_path, secret=b"another-secret")
    assert other.verify_token(token) is None


def test_secret_persists_across_restarts(tmp_path: Path) -> None:
    settings = AccessSettings(
        password_hash=hash_password(PASSWORD),
        session_dir=tmp_path / "sessions",
        audit_path=tmp_path / "audit.jsonl",
        secret_path=tmp_path / "secret",
    )
    first = AccessGate(settings)
    token = first.issue_token()
    second = AccessGate(settings)
    assert second.verify_token(token) is not None
    secret_file = tmp_path / "secret"
    assert secret_file.is_file()
    if os.name == "posix":
        # Windows 上 chmod 语义不同，只在 POSIX 上强制权限。
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600


def test_new_secret_file_is_hex_text(tmp_path: Path) -> None:
    """新密钥文件用十六进制文本保存，避免随机字节被 strip 误删。"""
    settings = AccessSettings(
        password_hash=hash_password(PASSWORD),
        session_dir=tmp_path / "sessions",
        audit_path=tmp_path / "audit.jsonl",
        secret_path=tmp_path / "secret",
    )
    AccessGate(settings)
    text = (tmp_path / "secret").read_text(encoding="ascii").strip()
    assert len(text) == 64
    assert bytes.fromhex(text)


def test_legacy_binary_secret_with_whitespace_bytes_survives_restart(
    tmp_path: Path,
) -> None:
    """回归：旧实现 reload 时 read_bytes().strip() 会裁掉首尾空白字节。

    随机 32 字节密钥里出现 0x20/0x0a 等空白的概率约 4.6%，一旦出现，
    重启后签名密钥就变了，刚签发的令牌全部失效（全量回归里偶发失败）。
    """
    secret_file = tmp_path / "secret"
    legacy = b"\x20" * 32  # 全空白字节：strip 后会变成空密钥
    secret_file.write_bytes(legacy)
    settings = AccessSettings(
        password_hash=hash_password(PASSWORD),
        session_dir=tmp_path / "sessions",
        audit_path=tmp_path / "audit.jsonl",
        secret_path=secret_file,
    )
    token = AccessGate(settings).issue_token()

    restarted = AccessGate(settings)
    assert restarted.verify_token(token) is not None
    assert secret_file.read_bytes() == legacy


# ---- 会话目录与审计状态 ---------------------------------------------------


def test_session_dir_is_derived_and_path_safe(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    token = gate.issue_token()
    session = gate.verify_token(token)
    assert session is not None
    target = gate.ensure_session_dir(session)
    assert target == tmp_path / "sessions" / session.session_id
    assert target.is_dir()

    with pytest.raises(AccessDenied):
        gate.session_dir("../../etc")
    with pytest.raises(AccessDenied):
        gate.session_dir("A" * 32)
    with pytest.raises(AccessDenied):
        gate.session_dir("")


def test_status_never_leaks_secrets(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    token = gate.issue_token()
    status = gate.status()
    text = json.dumps(status, ensure_ascii=False)
    assert status["gate_enabled"] is True
    assert status["audit_writable"] is True
    assert token not in text
    assert PASSWORD not in text
    assert "pbkdf2" not in text


def test_audit_failure_does_not_break_login(tmp_path: Path) -> None:
    blocker = tmp_path / "audit-dir"
    blocker.mkdir()
    # 把审计路径指到一个目录，写入必然失败。
    gate = _gate(tmp_path, audit_path=blocker)
    assert gate.login("owner", PASSWORD)
    assert gate.status()["audit_writable"] is False


# ---- 会话注册表 -----------------------------------------------------------


class _Fake:
    def __init__(self, key: str) -> None:
        self.key = key
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_registry_reuses_one_instance_per_key() -> None:
    created: list[str] = []

    def factory(key: str) -> _Fake:
        created.append(key)
        return _Fake(key)

    registry = SessionRegistry(factory, max_entries=2)
    first = registry.get("a")
    assert registry.get("a") is first
    assert created == ["a"]
    assert registry.get("b") is not first
    assert len(registry) == 2


def test_registry_evicts_least_recently_used_and_closes() -> None:
    registry = SessionRegistry(lambda key: _Fake(key), max_entries=2)
    a = registry.get("a")
    b = registry.get("b")
    assert registry.get("a") is a  # 让 a 变成最近使用
    c = registry.get("c")
    assert c.key == "c"
    assert b.closed is True
    assert a.closed is False
    assert len(registry) == 2


def test_registry_discard_closes_instance() -> None:
    registry = SessionRegistry(lambda key: _Fake(key))
    instance = registry.get("x")
    registry.discard("x")
    assert instance.closed is True
    assert len(registry) == 0
    registry.discard("missing")  # 幂等
