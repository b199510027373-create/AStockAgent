"""单用户私密版的部署辅助：密码引导、运行状态、端口探测（ADR-0021）。

``astock.serve`` 用这里的函数把“一键启动”做得可复现：

- 首次启动没有配置访问密码时，生成一个强随机密码写入持久数据目录的
  ``data/agent/access_bootstrap`` 文件（0600，不进 .env）并打印一次，
  避免“默认无密码”把页面暴露到局域网；
- 启动成功后把 host/port/pid/门禁状态写入 ``data/agent/serve_status.json``，
  ``astock.health`` 与人工排障都读同一份状态；
- 端口依次探测，避免 ``app.py`` 和私密版入口互相抢占。

本模块只依赖标准库，不导入 gradio / 模型网关，便于在启动脚本里先跑。
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import secrets
import socket
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_ENV_PATH",
    "DEFAULT_STATUS_PATH",
    "PASSWORD_KEYS",
    "BootstrapResult",
    "bootstrap_path_for",
    "default_env_path",
    "ensure_access_password",
    "hash_password_for_cli",
    "pick_port",
    "port_available",
    "read_env_file",
    "read_status",
    "write_status",
]

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = BASE_DIR / ".env"
DEFAULT_STATUS_PATH = BASE_DIR / "data" / "agent" / "serve_status.json"
PASSWORD_KEYS = ("ASTOCK_ACCESS_PASSWORD_HASH", "ASTOCK_ACCESS_PASSWORD")
INSECURE_KEY = "ASTOCK_ACCESS_ALLOW_INSECURE"
BOOTSTRAP_RELATIVE = Path("data") / "agent" / "access_bootstrap"


def default_env_path() -> Path:
    """默认 ``.env`` 路径；``ASTOCK_ENV_FILE`` 供隔离测试与自定义目录覆盖。"""

    raw = str(os.getenv("ASTOCK_ENV_FILE") or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_ENV_PATH


def _default_status_path() -> Path:
    raw = str(os.getenv("ASTOCK_STATUS_PATH") or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_STATUS_PATH


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_env_file(path: Path) -> dict[str, str]:
    """读取 ``KEY=VALUE`` 形式的 .env；忽略注释/空行/重复键（后者覆盖前者）。"""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        # PowerShell 5 的 `Set-Content -Encoding utf8` 会带 BOM，用 utf-8-sig
        # 才能正确解析第一个键。
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def bootstrap_path_for(env_path: Path | None = None) -> Path:
    """首次生成的访问密码持久文件（放在数据目录，不污染 .env）。"""

    override = str(os.getenv("ASTOCK_ACCESS_BOOTSTRAP_FILE") or "").strip()
    if override:
        return Path(override)
    target = Path(env_path) if env_path is not None else default_env_path()
    return target.parent / BOOTSTRAP_RELATIVE


def _write_bootstrap_file(path: Path, password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(password + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(temp, 0o600)
    os.replace(temp, path)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def _remember_secret(value: str) -> None:
    if not value:
        return
    try:
        from astock import config as astock_config
    except Exception:  # noqa: BLE001 - 最小部署脚本的兜底  # pragma: no cover
        return
    astock_config.remember_secret(value)


@dataclass(frozen=True)
class BootstrapResult:
    """密码引导结果；``source`` 说明密码来自哪里，便于启动日志与排障。"""

    password: str = ""
    generated: bool = False
    source: str = "missing"
    location: str = ""

    @property
    def configured(self) -> bool:
        return self.source in {
            "env",
            "env-file",
            "env-file-hash",
            "bootstrap-file",
            "generated",
            "insecure",
        }

    @property
    def needs_login(self) -> bool:
        return self.source != "insecure"


def ensure_access_password(
    env_path: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> BootstrapResult:
    """保证存在访问密码；返回本次可打印的明文（仅首次生成时非空）。

    优先级：进程环境变量（HASH 优先）→ ``.env``（HASH 优先）→ 持久化的
    bootstrap 文件 → 生成并写入 ``data/agent/access_bootstrap``。显式
    ``ASTOCK_ACCESS_ALLOW_INSECURE=1`` 时尊重用户选择，不生成密码。
    """
    source_env: Mapping[str, str] = os.environ if env is None else env
    target = Path(env_path) if env_path is not None else default_env_path()
    if str(source_env.get(INSECURE_KEY) or "").strip().lower() in {"1", "true", "yes", "on"}:
        return BootstrapResult(source="insecure")
    for key in PASSWORD_KEYS:
        value = str(source_env.get(key) or "").strip()
        if value:
            if key == "ASTOCK_ACCESS_PASSWORD":
                _remember_secret(value)
            return BootstrapResult(
                password=value if key == "ASTOCK_ACCESS_PASSWORD" else "",
                source="env",
            )
    file_values = read_env_file(target)
    for key in PASSWORD_KEYS:
        value = str(file_values.get(key) or "").strip()
        if value:
            if key == "ASTOCK_ACCESS_PASSWORD":
                _remember_secret(value)
            return BootstrapResult(
                password=value if key == "ASTOCK_ACCESS_PASSWORD" else "",
                source="env-file-hash" if key == "ASTOCK_ACCESS_PASSWORD_HASH" else "env-file",
            )
    bootstrap_file = bootstrap_path_for(target)
    try:
        existing = bootstrap_file.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        _remember_secret(existing)
        return BootstrapResult(existing, False, "bootstrap-file", str(bootstrap_file))
    password = secrets.token_urlsafe(18)
    _write_bootstrap_file(bootstrap_file, password)
    _remember_secret(password)
    return BootstrapResult(password, True, "generated", str(bootstrap_file))


def hash_password_for_cli(password: str) -> str:
    """给命令行用的哈希入口（延迟导入，避免部署脚本加载整个 astock 包）。"""
    from astock.access import hash_password

    return hash_password(password)


def write_status(path: Path | None, payload: Mapping[str, Any]) -> Path:
    """原子写运行状态（先写临时文件再 replace），失败抛 ``OSError``。"""
    target = Path(path) if path is not None else _default_status_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"updated_at": _utc_now(), **dict(payload)}
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temp, target)
    return target


def read_status(path: Path | None = None) -> dict[str, Any] | None:
    """读运行状态；文件缺失/损坏返回 ``None``（健康检查据此判“未运行”）。"""
    target = Path(path) if path is not None else _default_status_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def port_available(host: str, port: int, *, timeout: float = 0.3) -> bool:
    """能否在 host:port 上监听；0 端口视为“由系统分配”，总是可用。"""
    if port <= 0:
        return True
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    probe = socket.socket(family, socket.SOCK_STREAM)
    probe.settimeout(timeout)
    try:
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def pick_port(host: str, start: int, count: int = 10) -> int:
    """从 ``start`` 起找第一个可监听端口；全部占用时抛 ``RuntimeError``。"""
    if count < 1:
        raise ValueError("count 必须大于等于 1")
    for port in range(start, start + count):
        if port_available(host, port):
            return port
    raise RuntimeError(
        f"{host} 的 {start}–{start + count - 1} 端口都被占用；请用 --port 指定其他端口"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m astock.deploy",
        description="AStockAgent 单用户私密版部署辅助",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    hashing = sub.add_parser(
        "hash-password", help="生成 ASTOCK_ACCESS_PASSWORD_HASH 用的哈希"
    )
    hashing.add_argument(
        "--password",
        default=None,
        help="明文密码；缺省时交互输入（避免密码出现在 shell 历史里）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "hash-password":
        try:
            password = args.password or getpass.getpass("访问密码：")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。", file=sys.stderr)
            return 2
        if not password:
            print("密码不能为空。", file=sys.stderr)
            return 2
        print(hash_password_for_cli(password))
        return 0
    return 2


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
