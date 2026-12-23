"""进程配置与**会话级凭证**。

历史背景（ADR-0021）：凭证曾是模块级全局量 ``TUSHARE_TOKEN`` / ``DEEPSEEK_API_KEY``，
客户端在 import 时用它们构建一次并全局复用。单用户私密部署引入 BYOK 后，这种写法
有三个必须消掉的后果：

1. 会话 A 填的 key 会被会话 B 的请求复用（全局 client 只要建过一次就一直是它）；
2. 异常/日志里直接带出 ``sk-...`` 明文；
3. 无法在不重启进程的前提下换 key。

因此这里引入 :class:`Credentials`（不可变值对象）+ 会话注册表 + 请求级 ambient 绑定：

- :func:`current_credentials` 的解析顺序是 **ambient 绑定 → 环境变量**，永远不回退到
  “另一个会话”的凭证；每个会话只能看到自己注册的那份。
- 客户端缓存（``astock/data.py``、``astock/llm.py``）以 :meth:`Credentials.fingerprint`
  为键，凭证不同必然是不同的 client 实例。
- 任何要外露到界面/日志/异常的文本都先过 :func:`redact`。

模块级常量 ``TUSHARE_TOKEN`` 等保留，供尚未迁移的调用方（``ts_init.py``、
``astock/tushare_client.py`` 的默认参数）继续工作；新代码请读 :func:`env_credentials`。
"""

from __future__ import annotations

import contextvars
import hashlib
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent


def _local_env_path() -> Path:
    """本机 .env 路径；``ASTOCK_ENV_FILE`` 供隔离测试/自定义部署覆盖。"""

    raw = os.environ.get("ASTOCK_ENV_FILE", "").strip()
    return Path(raw).expanduser() if raw else BASE_DIR / ".env"


def _load_local_env(path: Path) -> None:
    """填充本机 .env，但不覆盖进程环境里已有的非空值。

    优先级固定为：进程环境（非空）→ ``.env``（非空）。历史上用
    ``load_dotenv(override=True)`` 会让 `.env.example` 复制来的空
    ``ASTOCK_ACCESS_PASSWORD=`` 覆盖 shell/Compose 注入的真实密码，
    导致首次启动直接判定“缺密码”或悄悄换密；进程环境里显式留空时才允许
    .env 的非空值补位。
    """

    if not path.is_file():
        return
    try:
        values = dotenv_values(path)
    except Exception:  # noqa: BLE001 - .env 格式错误不应阻止启动
        return
    access_password_keys = (
        "ASTOCK_ACCESS_PASSWORD",
        "ASTOCK_ACCESS_PASSWORD_HASH",
    )
    explicit_access_password = any(
        str(os.environ.get(key) or "").strip() for key in access_password_keys
    )
    for key, value in values.items():
        if value is None or not str(value).strip():
            continue
        # 访问密码的“进程环境 > .env”按整组判断：进程只给了明文密码时，
        # 不能把 .env 里遗留的哈希补进环境，否则下游 HASH 优先会反客为主。
        if key in access_password_keys and explicit_access_password:
            continue
        current = os.environ.get(key)
        if current is not None and current.strip():
            continue
        os.environ[key] = value


_load_local_env(_local_env_path())

DEFAULT_TUSHARE_API_URL = "https://api.tushare.pro"
DEFAULT_DEEPSEEK_BASE = "https://api.deepseek.com"
DEFAULT_START = "20150101"

#: 密钥遮罩；界面上只出现这个符号，绝不出现明文。
#: 只用 ASCII：遮罩会进日志/控制台，Windows GBK 控制台编码不了 ``•``。
MASK = "********"


def _clean(value: Any) -> str:
    return (value or "").strip() if isinstance(value, str) else ""


def _env_flag(name: str) -> bool:
    return _clean(os.getenv(name)).lower() in {"1", "true", "yes", "on"}


def mask_secret(value: Any, *, keep: int = 4) -> str:
    """把密钥压成可安全展示的形式（只留末 ``keep`` 位）。"""

    text = _clean(value)
    if not text:
        return ""
    if len(text) <= keep * 2:
        return MASK
    return f"{MASK}{text[-keep:]}"


# --------------------------------------------------------------------- 脱敏
_SECRET_LOCK = threading.RLock()
_SECRETS: set[str] = set()
#: 随会话/测试临时登记的用户凭证（BYOK）；可由 :func:`prune_credential_secrets` 重建。
#: 与 ``_SECRETS`` 分开保存：访问密码/哈希长驻脱敏表，不随会话凭据清理而丢失。
_CREDENTIAL_SECRETS: set[str] = set()
#: 短于该长度的字符串不登记，避免把 "1"、"a" 之类的普通文本当密钥全文替换。
_MIN_SECRET_LEN = 8


def remember_secret(value: Any) -> None:
    """登记一个需要在日志/异常/界面中被抹掉的字符串。"""

    text = _clean(value)
    if len(text) < _MIN_SECRET_LEN:
        return
    with _SECRET_LOCK:
        _SECRETS.add(text)


def _remember_credential(value: Any) -> None:
    """登记会话/环境里的用户 API 密钥；可由 :func:`prune_credential_secrets` 撤回。"""

    text = _clean(value)
    if len(text) < _MIN_SECRET_LEN:
        return
    with _SECRET_LOCK:
        _CREDENTIAL_SECRETS.add(text)


def _known_secrets() -> tuple[str, ...]:
    with _SECRET_LOCK:
        # 长的先替换，避免短密钥把长密钥切碎后留下残片
        return tuple(sorted(_SECRETS | _CREDENTIAL_SECRETS, key=len, reverse=True))


def redact(text: Any) -> str:
    """抹掉文本里所有已登记密钥；非字符串退回 ``str()`` 后再抹。"""

    out = text if isinstance(text, str) else str(text)
    for secret in _known_secrets():
        if secret in out:
            out = out.replace(secret, MASK)
    return out


def forget_secrets() -> None:
    """清空登记表（测试用）。"""

    with _SECRET_LOCK:
        _SECRETS.clear()
        _CREDENTIAL_SECRETS.clear()


def _credential_secrets(creds: Credentials) -> tuple[str, ...]:
    norm = creds.normalized()
    values = (norm.tushare_token, norm.deepseek_api_key)
    return tuple(value for value in values if len(value) >= _MIN_SECRET_LEN)


def prune_credential_secrets(*, reset_clients: bool = True) -> None:
    """按当前存活会话/环境重建凭据脱敏表，并让客户端缓存失效。

    ``clear/drop_session`` 只删注册表时，明文仍会留在 ``_CREDENTIAL_SECRETS`` 和按
    指纹缓存的 Tushare/LLM client 里。此处在会话变更后调用：脱敏表只保留当前
    环境与仍登记会话的密钥（其他会话正常使用的密钥不会被误删），并清空缓存以便
    已清除的凭证不再被持有。
    """

    with _SECRET_LOCK:
        with _SESSION_LOCK:
            active = [env_credentials(), _env_at_import, *_SESSIONS.values()]
        refreshed = {
            secret for creds in active for secret in _credential_secrets(creds)
        }
        _CREDENTIAL_SECRETS.clear()
        _CREDENTIAL_SECRETS.update(refreshed)
    if not reset_clients:
        return
    for module_name, func_name in (
        ("astock.data", "reset_client_cache"),
        ("astock.llm", "reset_clients"),
    ):
        try:
            module = __import__(module_name, fromlist=[func_name])
            getattr(module, func_name)()
        except Exception:  # noqa: BLE001, S112 - 缓存模块未加载时无需清理
            continue


# ----------------------------------------------------------------- 凭证值对象
@dataclass(frozen=True)
class Credentials:
    """一份凭证快照；不可变，可安全地跨线程传递。"""

    tushare_token: str = ""
    tushare_api_url: str = DEFAULT_TUSHARE_API_URL
    deepseek_api_key: str = ""
    deepseek_base: str = DEFAULT_DEEPSEEK_BASE

    def normalized(self) -> Credentials:
        """去空白、补默认地址；比较与缓存键都用规范化后的值。"""

        return replace(
            self,
            tushare_token=_clean(self.tushare_token),
            tushare_api_url=_clean(self.tushare_api_url).rstrip("/")
            or DEFAULT_TUSHARE_API_URL,
            deepseek_api_key=_clean(self.deepseek_api_key),
            deepseek_base=_clean(self.deepseek_base) or DEFAULT_DEEPSEEK_BASE,
        )

    @property
    def has_tushare(self) -> bool:
        return bool(_clean(self.tushare_token))

    @property
    def has_deepseek(self) -> bool:
        return bool(_clean(self.deepseek_api_key))

    def missing(self) -> tuple[str, ...]:
        if self.has_tushare and self.has_deepseek:
            return ()
        names: list[str] = []
        if not self.has_tushare:
            names.append("tushare_token")
        if not self.has_deepseek:
            names.append("deepseek_api_key")
        return tuple(names)

    def fingerprint(self) -> str:
        """凭证指纹（sha256 前 16 位），用作 client 缓存键。

        只暴露摘要，不含明文；同一对 (token, base) 稳定，换 key 必换指纹。
        """

        norm = self.normalized()
        material = "\x1f".join(
            (
                norm.tushare_token,
                norm.tushare_api_url,
                norm.deepseek_api_key,
                norm.deepseek_base,
            )
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    def tushare_fingerprint(self) -> str:
        norm = self.normalized()
        material = "\x1f".join((norm.tushare_token, norm.tushare_api_url))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    def deepseek_fingerprint(self) -> str:
        norm = self.normalized()
        material = "\x1f".join((norm.deepseek_api_key, norm.deepseek_base))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    def masked(self) -> dict[str, str]:
        """可安全展示的字段快照。"""

        norm = self.normalized()
        return {
            "tushare_token": mask_secret(norm.tushare_token),
            "tushare_api_url": norm.tushare_api_url,
            "deepseek_api_key": mask_secret(norm.deepseek_api_key),
            "deepseek_base": norm.deepseek_base,
        }

    def with_updates(self, **updates: Any) -> Credentials:
        """只覆盖显式给出的字段；``None`` 视为“不改”。"""

        allowed = {
            key: value
            for key, value in updates.items()
            if key in self.__dataclass_fields__ and value is not None
        }
        return replace(self, **allowed).normalized()

    def remember(self) -> Credentials:
        """把本快照里的密钥登记进脱敏表，返回自身（便于链式调用）。"""

        _remember_credential(self.tushare_token)
        _remember_credential(self.deepseek_api_key)
        return self


def env_credentials() -> Credentials:
    """服务端默认凭证（``.env`` / 进程环境）。

    每次都重新读环境变量：测试与容器内改环境后无需重载模块。
    """

    return Credentials(
        tushare_token=_clean(os.getenv("TUSHARE_TOKEN")),
        tushare_api_url=_clean(os.getenv("TUSHARE_API_URL")) or DEFAULT_TUSHARE_API_URL,
        deepseek_api_key=_clean(os.getenv("DEEPSEEK_API_KEY")),
        deepseek_base=_clean(os.getenv("DEEPSEEK_BASE")) or DEFAULT_DEEPSEEK_BASE,
    ).normalized()


# 兼容常量：老调用方在 import 时绑定（ts_init.py / tushare_client.py 默认参数）。
_env_at_import = env_credentials()
TUSHARE_TOKEN = _env_at_import.tushare_token
TUSHARE_API_URL = _env_at_import.tushare_api_url
DEEPSEEK_API_KEY = _env_at_import.deepseek_api_key
DEEPSEEK_BASE = _env_at_import.deepseek_base
_env_at_import.remember()

CACHE_DIR = Path(os.getenv("ASTOCK_CACHE_DIR") or (BASE_DIR / "cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)


# ----------------------------------------------------------------- 会话注册表
_MAX_SESSIONS = 64
_SESSION_LOCK = threading.RLock()
_SESSIONS: dict[str, Credentials] = {}
_AMBIENT: contextvars.ContextVar[Credentials | None] = contextvars.ContextVar(
    "astock_credentials", default=None
)


def demo_mode() -> bool:
    """招聘会/面试演示模式：页面用虚构持仓，且界面一律不展示任何真实 key。"""

    return _env_flag("ASTOCK_ADVISOR_DEMO")


def register_session(session_id: str, credentials: Credentials) -> Credentials:
    """把凭证绑定到某个浏览器会话；返回规范化后的快照。"""

    sid = _clean(session_id)
    if not sid:
        raise ValueError("session_id 不能为空：BYOK 凭证必须绑定到会话")
    creds = credentials.normalized().remember()
    with _SESSION_LOCK:
        if sid not in _SESSIONS and len(_SESSIONS) >= _MAX_SESSIONS:
            # 最老的一条先出局；单用户版不会真的走到，但避免无界增长。
            _SESSIONS.pop(next(iter(_SESSIONS)), None)
        _SESSIONS[sid] = creds
    prune_credential_secrets()
    return creds


def session_credentials(session_id: str | None) -> Credentials | None:
    """读某个会话的凭证；**只**返回该会话自己的那份，不跨会话回退。"""

    sid = _clean(session_id)
    if not sid:
        return None
    with _SESSION_LOCK:
        return _SESSIONS.get(sid)


def drop_session(session_id: str | None) -> bool:
    sid = _clean(session_id)
    if not sid:
        return False
    with _SESSION_LOCK:
        removed = _SESSIONS.pop(sid, None) is not None
    if removed:
        prune_credential_secrets()
    return removed


def clear_sessions() -> None:
    """清空全部会话绑定（测试 / 运维用）。"""

    with _SESSION_LOCK:
        _SESSIONS.clear()
    prune_credential_secrets()


def session_count() -> int:
    with _SESSION_LOCK:
        return len(_SESSIONS)


def current_credentials() -> Credentials:
    """当前请求生效的凭证：ambient 绑定优先，其次服务端环境变量。"""

    ambient = _AMBIENT.get()
    if ambient is not None:
        return ambient
    return env_credentials()


@contextmanager
def use_credentials(credentials: Credentials | None) -> Iterator[Credentials]:
    """在 with 块内把凭证设为 ambient；``None`` 表示沿用外层/环境。"""

    if credentials is None:
        yield current_credentials()
        return
    token = _AMBIENT.set(credentials.normalized())
    try:
        yield current_credentials()
    finally:
        _AMBIENT.reset(token)


@contextmanager
def use_session(session_id: str | None) -> Iterator[Credentials]:
    """在 with 块内使用某会话的凭证；会话没登记则沿用当前解析结果。"""

    credentials = session_credentials(session_id)
    with use_credentials(credentials) as creds:
        yield creds


def settings_view(session_id: str | None) -> dict[str, Any]:
    """设置页要展示的状态（全部已脱敏）。"""

    session_creds = session_credentials(session_id)
    env_creds = env_credentials()
    source = "session" if session_creds is not None else "server"
    active = session_creds or env_creds
    masked = active.masked()
    if demo_mode():
        # 演示模式：连末四位都不给，避免截图/投屏泄露。
        masked = {
            "tushare_token": MASK if active.has_tushare else "",
            "tushare_api_url": active.normalized().tushare_api_url,
            "deepseek_api_key": MASK if active.has_deepseek else "",
            "deepseek_base": active.normalized().deepseek_base,
        }
    return {
        "source": source,
        "demo": demo_mode(),
        "session_active": session_creds is not None,
        "masked": masked,
        "missing": list(active.missing()),
        "fingerprint": "" if demo_mode() else active.fingerprint(),
    }


__all__ = [
    "BASE_DIR",
    "CACHE_DIR",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE",
    "DEFAULT_DEEPSEEK_BASE",
    "DEFAULT_START",
    "DEFAULT_TUSHARE_API_URL",
    "MASK",
    "TUSHARE_API_URL",
    "TUSHARE_TOKEN",
    "Credentials",
    "clear_sessions",
    "current_credentials",
    "demo_mode",
    "drop_session",
    "env_credentials",
    "forget_secrets",
    "mask_secret",
    "prune_credential_secrets",
    "redact",
    "register_session",
    "remember_secret",
    "session_count",
    "session_credentials",
    "settings_view",
    "use_credentials",
    "use_session",
]
