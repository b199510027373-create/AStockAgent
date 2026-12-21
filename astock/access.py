"""单用户访问门、会话签发与会话级隔离（ADR-0021 / plan-20261214-001）。

单用户私密版不是“没有鉴权”：它只需要一把钥匙，但也必须真的有一把钥匙。
本模块把访问控制收在一个纯标准库实现里，不依赖 Gradio / Web 框架，便于
测试与复用：

- **密码门**：``ASTOCK_ACCESS_PASSWORD``（明文，启动时哈希）或
  ``ASTOCK_ACCESS_PASSWORD_HASH``（``pbkdf2_sha256$...``，推荐）。默认必须
  配置，否则 :meth:`AccessGate.ensure_startable` 直接拒绝启动；只有显式
  ``ASTOCK_ACCESS_ALLOW_INSECURE=1`` 才允许无密码开发模式。
- **会话令牌**：HMAC-SHA256 签名的短令牌（不落库），带过期时间；签名密钥
  来自 ``ASTOCK_ACCESS_SECRET``，缺省时持久化到 ``data/agent/access_secret``，
  重启后已登录会话仍有效。
- **登录限速**：同一客户端连续失败达到阈值后锁定一段时间，审计日志记录
  失败/锁定事件，但永不记录密码或哈希。
- **会话隔离**：会话 id 只由服务端随机会话令牌派生，目录名必须匹配
  ``[0-9a-f]{32}``，因此无法用令牌做路径穿越；每个会话有独立目录，
  Agent 对话文件与导出物按会话隔离。

启动入口见 :mod:`astock.serve`；Gradio 的 ``launch(auth=gate.authenticate_request)``
通过请求级客户端地址（可选信任反代 X-Forwarded-For）做限速与审计。
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_TRUSTED_PROXIES",
    "AccessConfigError",
    "AccessDenied",
    "AccessGate",
    "AccessSettings",
    "ClientAddressMiddleware",
    "Session",
    "SessionRegistry",
    "access_app_kwargs",
    "get_client_address",
    "hash_password",
    "resolve_client_address",
    "verify_password",
]

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_USERNAME = "owner"
DEFAULT_TTL_SECONDS = 12 * 3600
DEFAULT_MAX_FAILURES = 5
DEFAULT_LOCKOUT_SECONDS = 300
DEFAULT_SESSION_DIR = BASE_DIR / "data" / "agent" / "sessions"
DEFAULT_AUDIT_PATH = BASE_DIR / "data" / "agent" / "access_log.jsonl"
DEFAULT_SECRET_PATH = BASE_DIR / "data" / "agent" / "access_secret"
#: 默认只信任本机反代（Nginx/Caddy 同机）；Compose 里的 Caddy 在 Docker 私网，
#: 由 deploy/docker-compose.yml 显式设置 ASTOCK_TRUSTED_PROXIES=172.16.0.0/12。
DEFAULT_TRUSTED_PROXIES = "127.0.0.1/32,::1/128"

_PASSWORD_SCHEME = "pbkdf2_sha256"
_PASSWORD_ITERATIONS = 200_000
_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_TOKEN_VERSION = 1
CLIENT_ADDRESS: contextvars.ContextVar[str] = contextvars.ContextVar(
    "astock_client_address", default=""
)


class AccessConfigError(RuntimeError):
    """访问门配置缺失或不合法。"""


class AccessDenied(RuntimeError):
    """凭据错误、被限速或令牌无效。"""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def hash_password(
    password: str,
    *,
    salt: bytes | None = None,
    iterations: int = _PASSWORD_ITERATIONS,
) -> str:
    """把明文密码哈希成 ``pbkdf2_sha256$iterations$salt$digest``。

    参数 ``salt`` / ``iterations`` 只用于测试向量；生产调用保持默认。
    """
    if not isinstance(password, str) or not password:
        raise ValueError("密码不能为空")
    if iterations < 1:
        raise ValueError("迭代次数必须大于 0")
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_bytes, iterations
    )
    return (
        f"{_PASSWORD_SCHEME}${iterations}$"
        f"{_b64encode(salt_bytes)}${_b64encode(digest)}"
    )


def verify_password(password: str, stored: str) -> bool:
    """常量时间校验密码；哈希格式非法时返回 ``False`` 而不是抛异常。"""
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(stored, str) or not stored:
        return False
    parts = stored.split("$")
    if len(parts) != 4 or parts[0] != _PASSWORD_SCHEME:
        return False
    try:
        iterations = int(parts[1])
        salt = _b64decode(parts[2])
        expected = _b64decode(parts[3])
    except (ValueError, TypeError):
        return False
    if iterations < 1 or not salt or not expected:
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual, expected)


def _env_value(env: Mapping[str, str], key: str) -> str:
    return str(env.get(key) or "").strip()


def _env_int(env: Mapping[str, str], key: str, default: int, minimum: int = 1) -> int:
    raw = _env_value(env, key)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} 必须是整数，当前为 {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{key} 必须大于等于 {minimum}，当前为 {value}")
    return value


def _env_hours(env: Mapping[str, str], key: str, default_hours: float) -> int:
    raw = _env_value(env, key)
    if not raw:
        return int(default_hours * 3600)
    try:
        hours = float(raw)
    except ValueError as exc:
        raise ValueError(f"{key} 必须是数字，当前为 {raw!r}") from exc
    if hours <= 0:
        raise ValueError(f"{key} 必须大于 0，当前为 {hours}")
    return max(1, int(hours * 3600))


def _env_bool(env: Mapping[str, str], key: str, default: bool = False) -> bool:
    raw = _env_value(env, key).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _credential_version(kind: str, value: str) -> str:
    """密码变化时让旧 token 失效的版本串；不暴露明文/盐。"""

    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()[:16]


def _remember_secret(value: str) -> None:
    """把访问密码/哈希登记进日志脱敏表（懒加载，避免纯标准库场景强依赖）。"""

    if not value:
        return
    try:
        from astock import config as astock_config
    except Exception:  # noqa: BLE001 - 未安装依赖时的兜底  # pragma: no cover
        return
    astock_config.remember_secret(value)


def _parse_networks(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in str(raw or "").split(","):
        text = item.strip()
        if not text:
            continue
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def resolve_client_address(
    peer: str | None,
    forwarded_for: str | None,
    trusted: str | None = None,
) -> str:
    """解析登录请求的真实客户端地址。

    只有当直连对端（socket peer）落在 ``ASTOCK_TRUSTED_PROXIES`` 内时才采信
    ``X-Forwarded-For`` 中最近一跳（最右项）；否则一律用直连对端，避免客户端
    伪造 XFF 绕开失败锁定。
    """

    peer_text = str(peer or "").strip()
    try:
        peer_ip = ipaddress.ip_address(peer_text)
    except ValueError:
        return peer_text or "local"
    raw_trusted = (
        trusted
        if trusted is not None
        else os.getenv("ASTOCK_TRUSTED_PROXIES", DEFAULT_TRUSTED_PROXIES)
    )
    networks = _parse_networks(raw_trusted)
    trusted_peer = any(
        net.version == peer_ip.version and peer_ip in net for net in networks
    )
    if trusted_peer and forwarded_for:
        # 只采信最近一跳可信反代写入的地址（最右项）：Caddy/Nginx 会把真实
        # 客户端追加在客户端自带的 XFF 之后；若取最左项，攻击者可伪造
        # ``X-Forwarded-For: 1.2.3.4`` 绕过本机失败锁定（评审 iss-mxwwmykw）。
        candidates = [part.strip() for part in str(forwarded_for).split(",") if part.strip()]
        for candidate in reversed(candidates):
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                continue
    return str(peer_ip)


def get_client_address() -> str:
    return CLIENT_ADDRESS.get() or "local"


class ClientAddressMiddleware:
    """ASGI 中间件：把（可信反代后的）客户端地址放进 contextvar。"""

    def __init__(self, app: Any, *, trusted_proxies: str | None = None) -> None:
        self.app = app
        self.trusted_proxies = trusted_proxies

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        forwarded = ""
        for name, value in scope.get("headers") or ():
            if bytes(name).lower() == b"x-forwarded-for":
                forwarded = bytes(value).decode("latin-1")
                break
        client = scope.get("client")
        peer = str(client[0]) if client else ""
        address = resolve_client_address(peer, forwarded, self.trusted_proxies)
        token = CLIENT_ADDRESS.set(address)
        try:
            await self.app(scope, receive, send)
        finally:
            CLIENT_ADDRESS.reset(token)


def access_app_kwargs() -> dict[str, Any]:
    """传给 Gradio ``launch(app_kwargs=...)`` 的中间件参数。"""

    try:
        from starlette.middleware import Middleware
    except Exception:  # noqa: BLE001 - 无 Web 依赖的场景  # pragma: no cover
        return {}
    return {"middleware": [Middleware(ClientAddressMiddleware)]}


@dataclass(frozen=True)
class AccessSettings:
    """访问门配置；``from_env`` 之外的路径便于测试与部署脚本复用。"""

    username: str = DEFAULT_USERNAME
    password_hash: str = ""
    require_password: bool = True
    allow_insecure: bool = False
    secret: bytes = b""
    session_ttl_seconds: int = DEFAULT_TTL_SECONDS
    max_failures: int = DEFAULT_MAX_FAILURES
    lockout_seconds: int = DEFAULT_LOCKOUT_SECONDS
    session_dir: Path = field(default_factory=lambda: DEFAULT_SESSION_DIR)
    audit_path: Path | None = field(default_factory=lambda: DEFAULT_AUDIT_PATH)
    secret_path: Path = field(default_factory=lambda: DEFAULT_SECRET_PATH)
    credential_version: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "username", str(self.username or DEFAULT_USERNAME))
        if self.session_ttl_seconds < 1:
            raise ValueError("会话有效期必须大于 0")
        if self.max_failures < 1:
            raise ValueError("失败阈值必须大于等于 1")
        if self.lockout_seconds < 1:
            raise ValueError("锁定时长必须大于 0")
        object.__setattr__(self, "session_dir", Path(self.session_dir))
        object.__setattr__(self, "secret_path", Path(self.secret_path))
        if self.audit_path is not None:
            object.__setattr__(self, "audit_path", Path(self.audit_path))
        if not self.credential_version and self.password_hash:
            object.__setattr__(
                self,
                "credential_version",
                _credential_version("hash", self.password_hash),
            )

    @property
    def password_configured(self) -> bool:
        return bool(self.password_hash)

    @property
    def gate_enabled(self) -> bool:
        """是否真的拦人：有密码哈希且要求密码。"""
        return self.password_configured and self.require_password

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        base_dir: str | Path | None = None,
    ) -> AccessSettings:
        source: Mapping[str, str] = os.environ if env is None else env
        root = Path(base_dir) if base_dir is not None else BASE_DIR
        password = _env_value(source, "ASTOCK_ACCESS_PASSWORD")
        stored = _env_value(source, "ASTOCK_ACCESS_PASSWORD_HASH")
        _remember_secret(password)
        _remember_secret(stored)
        credential_version = (
            _credential_version("hash", stored) if stored else ""
        )
        if not stored and password:
            stored = hash_password(password)
            credential_version = _credential_version("plain", password)
        session_raw = _env_value(source, "ASTOCK_ACCESS_SESSION_DIR")
        session_dir = Path(session_raw) if session_raw else root / "data/agent/sessions"
        audit_raw = _env_value(source, "ASTOCK_ACCESS_AUDIT_LOG")
        if audit_raw.lower() in {"off", "none", "0"}:
            audit_path: Path | None = None
        elif audit_raw:
            audit_path = Path(audit_raw)
        else:
            audit_path = root / "data/agent/access_log.jsonl"
        secret_raw = _env_value(source, "ASTOCK_ACCESS_SECRET")
        secret = secret_raw.encode("utf-8") if secret_raw else b""
        secret_env = _env_value(source, "ASTOCK_ACCESS_SECRET_PATH")
        secret_path = Path(secret_env) if secret_env else root / "data/agent/access_secret"
        return cls(
            username=_env_value(source, "ASTOCK_ACCESS_USERNAME") or DEFAULT_USERNAME,
            password_hash=stored,
            require_password=not _env_bool(source, "ASTOCK_ACCESS_OPTIONAL"),
            allow_insecure=_env_bool(source, "ASTOCK_ACCESS_ALLOW_INSECURE"),
            secret=secret,
            session_ttl_seconds=_env_hours(
                source, "ASTOCK_ACCESS_TTL_HOURS", DEFAULT_TTL_SECONDS / 3600
            ),
            max_failures=_env_int(
                source, "ASTOCK_ACCESS_MAX_FAILURES", DEFAULT_MAX_FAILURES
            ),
            lockout_seconds=_env_int(
                source, "ASTOCK_ACCESS_LOCKOUT_SECONDS", DEFAULT_LOCKOUT_SECONDS
            ),
            session_dir=session_dir,
            audit_path=audit_path,
            secret_path=secret_path,
            credential_version=credential_version,
        )


@dataclass(frozen=True)
class Session:
    """一次已校验的会话（不包含令牌本身）。"""

    session_id: str
    username: str
    issued_at: int
    expires_at: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "username": self.username,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }


def _sanitize_session_id(value: str) -> str:
    if not isinstance(value, str) or not _SESSION_ID_RE.match(value):
        raise AccessDenied("会话 id 不合法")
    return value


def _decode_secret(raw: bytes) -> bytes | None:
    """解析密钥文件内容。

    新格式是 64 位十六进制文本（可带换行）；兼容旧版直接写入的 32 字节
    随机二进制。旧实现的 ``read_bytes().strip()`` 会误删出现在首尾的
    空白字节（0x20/0x0a 等），造成重启后签名密钥变化，这里不再 strip
    二进制内容。
    """
    text = raw.strip()
    if len(text) == 64:
        try:
            decoded = bytes.fromhex(text.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            pass
        else:
            return decoded
    if len(raw) == 32:
        return raw
    return None


class AccessGate:
    """密码门 + 签名会话 + 登录限速 + 审计。"""

    def __init__(
        self,
        settings: AccessSettings,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings
        self._clock = clock or time.time
        self._secret = settings.secret or self._load_or_create_secret()
        if not self._secret:
            raise AccessConfigError("会话签名密钥为空")
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}
        self._audit_lock = threading.Lock()
        self._audit_ok = True

    # ---- 配置与启动 -------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        base_dir: str | Path | None = None,
        clock: Callable[[], float] | None = None,
    ) -> AccessGate:
        return cls(AccessSettings.from_env(env, base_dir=base_dir), clock=clock)

    def _load_or_create_secret(self) -> bytes:
        path = self.settings.secret_path
        try:
            if path.is_file():
                raw = path.read_bytes()
                secret = _decode_secret(raw)
                if not secret:
                    raise AccessConfigError(
                        f"会话签名密钥文件无法解析（长度 {len(raw)}）：{path}"
                    )
                return secret
            path.parent.mkdir(parents=True, exist_ok=True)
            value = secrets.token_bytes(32)
            # 以十六进制文本保存：随机字节里可能出现 0x20/0x0a 等空白，
            # 早期实现用 read_bytes().strip() 读取会把它们裁掉，导致
            # “重启后签名密钥变了、刚签发的令牌全部失效”的偶发故障。
            path.write_text(value.hex() + "\n", encoding="ascii")
            with contextlib.suppress(OSError):
                os.chmod(path, 0o600)
            return value
        except OSError as exc:
            raise AccessConfigError(
                f"无法读取/创建会话签名密钥 {path}：{type(exc).__name__}: {exc}"
            ) from exc

    def ensure_startable(self) -> bool:
        """校验启动条件；返回是否启用密码门。

        无密码且未显式放行时抛 :class:`AccessConfigError`，让一键启动脚本
        在监听端口前就失败，而不是把没有门的页面暴露到局域网。
        """
        if self.settings.gate_enabled:
            return True
        if self.settings.allow_insecure or not self.settings.require_password:
            return False
        raise AccessConfigError(
            "单用户私密版必须配置访问密码：设置 ASTOCK_ACCESS_PASSWORD "
            "或 ASTOCK_ACCESS_PASSWORD_HASH；确需无密码开发模式请显式设置 "
            "ASTOCK_ACCESS_ALLOW_INSECURE=1。"
        )

    # ---- 密码与登录 -------------------------------------------------------

    def _client_key(self, client: str) -> str:
        return str(client or "local")

    def _locked(self, client: str) -> bool:
        now = self._clock()
        with self._lock:
            failures = self._failures.get(client)
            if not failures:
                return False
            cutoff = now - self.settings.lockout_seconds
            while failures and failures[0] < cutoff:
                failures.popleft()
            return len(failures) >= self.settings.max_failures

    def _record_failure(self, client: str) -> None:
        now = self._clock()
        with self._lock:
            failures = self._failures.setdefault(client, deque())
            failures.append(now)
            cutoff = now - self.settings.lockout_seconds
            while failures and failures[0] < cutoff:
                failures.popleft()

    def _clear_failures(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)

    def authenticate(self, username: str, password: str, *, client: str = "local") -> bool:
        """Gradio ``launch(auth=...)`` 兼容的校验函数；失败只返回 ``False``。"""
        key = self._client_key(client)
        if self._locked(key):
            self._audit("login_locked", client=key, username=str(username or ""))
            return False
        valid = hmac.compare_digest(
            str(username or "").encode("utf-8"),
            self.settings.username.encode("utf-8"),
        )
        valid = valid and verify_password(str(password or ""), self.settings.password_hash)
        if not valid:
            self._record_failure(key)
            # 失败事件不回显用户输错的用户名：有人可能把密码贴进用户名框，
            # 审计日志里也只记录“与配置用户名是否匹配”，避免间接泄露秘密。
            self._audit(
                "login_failure",
                client=key,
                username_match=bool(
                    hmac.compare_digest(
                        str(username or "").encode("utf-8"),
                        self.settings.username.encode("utf-8"),
                    )
                ),
            )
            return False
        self._clear_failures(key)
        self._audit("login_success", client=key, username=self.settings.username)
        return True

    def authenticate_request(self, username: str, password: str) -> bool:
        """Gradio 登录回调（只传用户名/密码）：客户端地址取自请求中间件。"""

        return self.authenticate(username, password, client=get_client_address())

    def login(self, username: str, password: str, *, client: str = "local") -> str:
        """校验凭据并签发会话令牌；失败抛 :class:`AccessDenied`。"""
        key = self._client_key(client)
        if self._locked(key):
            raise AccessDenied("尝试次数过多，请稍后再试")
        if not self.authenticate(username, password, client=key):
            raise AccessDenied("用户名或密码错误")
        return self.issue_token()

    def issue_token(self) -> str:
        """签发带过期时间的 HMAC 会话令牌。"""
        now = int(self._clock())
        payload = {
            "v": _TOKEN_VERSION,
            "sid": secrets.token_hex(16),
            "sub": self.settings.username,
            "iat": now,
            "exp": now + self.settings.session_ttl_seconds,
            "cv": self.settings.credential_version,
        }
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        encoded = _b64encode(body.encode("utf-8"))
        signature = hmac.new(
            self._secret, encoded.encode("ascii"), hashlib.sha256
        ).digest()
        token = f"{encoded}.{_b64encode(signature)}"
        self._audit(
            "session_issued",
            session_id=payload["sid"],
            expires_at=payload["exp"],
        )
        return token

    def verify_token(self, token: str) -> Session | None:
        """校验令牌签名与有效期；任何异常一律视为无效。"""
        if not isinstance(token, str) or token.count(".") != 1:
            return None
        encoded, signature_text = token.split(".", 1)
        try:
            signature = _b64decode(signature_text)
        except (ValueError, TypeError):
            return None
        expected = hmac.new(
            self._secret, encoded.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        try:
            payload = json.loads(_b64decode(encoded).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return None
        if not isinstance(payload, Mapping):
            return None
        if payload.get("v") != _TOKEN_VERSION:
            return None
        if str(payload.get("cv") or "") != self.settings.credential_version:
            return None
        try:
            session_id = _sanitize_session_id(str(payload["sid"]))
            issued_at = int(payload["iat"])
            expires_at = int(payload["exp"])
            username = str(payload["sub"])
        except (KeyError, AccessDenied, TypeError, ValueError):
            return None
        if expires_at <= int(self._clock()):
            return None
        return Session(
            session_id=session_id,
            username=username,
            issued_at=issued_at,
            expires_at=expires_at,
        )

    # ---- 会话目录 ---------------------------------------------------------

    def session_dir(self, session: Session | str) -> Path:
        """会话专属目录；只接受服务端签发的合法会话 id。"""
        session_id = (
            session.session_id if isinstance(session, Session) else str(session)
        )
        safe = _sanitize_session_id(session_id)
        return self.settings.session_dir / safe

    def ensure_session_dir(self, session: Session | str) -> Path:
        target = self.session_dir(session)
        target.mkdir(parents=True, exist_ok=True)
        return target

    # ---- 审计与状态 -------------------------------------------------------

    def _audit(self, event: str, **fields: Any) -> None:
        path = self.settings.audit_path
        if path is None:
            return
        record = {"ts": _utc_now(), "event": str(event), **fields}
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._audit_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                self._audit_ok = True
            except OSError:
                # 审计写失败不能把登录/启动流程一起打断；健康检查暴露原因。
                self._audit_ok = False

    def status(self) -> dict[str, Any]:
        """健康检查用状态；永不包含密码、哈希或密钥。"""
        return {
            "gate_enabled": self.settings.gate_enabled,
            "password_configured": self.settings.password_configured,
            "allow_insecure": self.settings.allow_insecure,
            "username": self.settings.username,
            "session_ttl_seconds": self.settings.session_ttl_seconds,
            "max_failures": self.settings.max_failures,
            "lockout_seconds": self.settings.lockout_seconds,
            "session_dir": str(self.settings.session_dir),
            "audit_log": str(self.settings.audit_path) if self.settings.audit_path else None,
            "audit_writable": self._audit_ok,
        }


class SessionRegistry:
    """按浏览器会话隔离对象（单用户多标签也需要互不串话）。

    生产入口把它挂在 :func:`astock.agent_chat_ui.build_agent_chat_tab` 上：
    每个 Gradio ``session_hash`` 得到独立 :class:`AgentChatController`，
    对话历史、在途运行和会话文件互不可见。超出容量时按最近使用顺序淘汰，
    避免长时间运行后无限增长。
    """

    def __init__(
        self,
        factory: Callable[[str], Any],
        *,
        max_entries: int = 16,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries 必须大于等于 1")
        self._factory = factory
        self._max_entries = max_entries
        self._items: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        safe = str(key or "default")
        with self._lock:
            instance = self._items.get(safe)
            if instance is not None:
                self._items.move_to_end(safe)
                return instance
        instance = self._factory(safe)
        with self._lock:
            existing = self._items.get(safe)
            if existing is not None:
                return existing
            self._items[safe] = instance
            while len(self._items) > self._max_entries:
                _, dropped = self._items.popitem(last=False)
                close = getattr(dropped, "close", None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        close()
            return instance

    def discard(self, key: str) -> None:
        with self._lock:
            instance = self._items.pop(str(key or "default"), None)
        close = getattr(instance, "close", None) if instance is not None else None
        if callable(close):
            with contextlib.suppress(Exception):
                close()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
