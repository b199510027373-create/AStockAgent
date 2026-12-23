"""单用户私密版的一键启动入口（ADR-0021 / plan-20261214-001）。

与 ``python app.py`` 的区别只有一件事：**先过密码门，再开页面**。

- 默认只监听 ``127.0.0.1``（``ASTOCK_HOST`` 可改），不主动暴露到局域网；
- 启动前强制检查访问密码，缺密码时首次生成一个强随机密码写入持久数据目录
  ``data/agent/access_bootstrap`` 并打印一次，杜绝“裸奔启动”；
- ``launch(auth=gate.authenticate_request)`` 复用 Gradio 登录页，登录限速
  按真实客户端地址（可信反代时取 X-Forwarded-For）计数；会话令牌与会话目录
  由 :mod:`astock.access` 签发；
- 启动后写 ``data/agent/serve_status.json``，供 ``python -m astock.health``
  和人工排障使用；
- 端口被占用时依次尝试后续端口（与 ``app.py`` 的 7861 起习惯一致）。

用法::

    python -m astock.serve                 # 自动引导密码并启动
    python -m astock.serve --port 7870     # 指定端口
    python -m astock.serve --share         # 临时公网分享（Gradio share）

密码配置见 ``.env.example``：``ASTOCK_ACCESS_PASSWORD`` 或
``ASTOCK_ACCESS_PASSWORD_HASH``（推荐后者，用
``python -m astock.deploy hash-password`` 生成）。
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from astock.access import AccessConfigError, AccessGate, access_app_kwargs
from astock.deploy import (
    DEFAULT_ENV_PATH,
    DEFAULT_STATUS_PATH,
    PASSWORD_KEYS,
    BootstrapResult,
    ensure_access_password,
    pick_port,
    read_env_file,
    write_status,
)

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "build_gate",
    "build_parser",
    "launch",
    "load_blocks",
    "main",
    "prepare_environment",
]

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7861
PORT_TRIES = 10


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m astock.serve",
        description="AStockAgent 单用户私密版（密码门 + 会话隔离 + 健康状态）",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("ASTOCK_HOST", DEFAULT_HOST),
        help="监听地址（默认 127.0.0.1；局域网访问用 0.0.0.0 并自备防火墙）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("ASTOCK_PORT", DEFAULT_PORT)),
        help=f"监听端口（默认 {DEFAULT_PORT}，被占用时自动顺延）",
    )
    parser.add_argument(
        "--no-port-scan", action="store_true", help="端口被占用时直接失败，不自动顺延"
    )
    parser.add_argument("--share", action="store_true", help="生成临时 Gradio 公网链接")
    parser.add_argument(
        "--env-file", default=str(DEFAULT_ENV_PATH), help="密码引导写入的 .env 路径"
    )
    parser.add_argument(
        "--status-path", default=str(DEFAULT_STATUS_PATH), help="运行状态文件路径"
    )
    parser.add_argument(
        "--no-bootstrap",
        action="store_true",
        help="不自动生成密码；缺密码时按访问门配置直接失败",
    )
    return parser


def prepare_environment(
    env_path: str | Path = DEFAULT_ENV_PATH,
    *,
    bootstrap: bool = True,
) -> BootstrapResult:
    """把 ``.env`` 里的访问配置导入进程环境，必要时生成密码。

    进程环境变量优先；缺失（或为空串）时读 ``.env``；仍缺失且允许引导时
    生成并持久化到 bootstrap 文件。生成的明文只通过返回值交给调用方打印一次。
    """
    path = Path(env_path)
    result = ensure_access_password(path) if bootstrap else BootstrapResult()
    values = read_env_file(path)
    explicit_access_password = any(
        str(os.environ.get(key) or "").strip() for key in PASSWORD_KEYS
    )
    if not explicit_access_password:
        for key in PASSWORD_KEYS:
            value = str(values.get(key) or "").strip()
            if value and not str(os.environ.get(key) or "").strip():
                os.environ[key] = value
    if result.password:
        os.environ["ASTOCK_ACCESS_PASSWORD"] = result.password
    return result


def build_gate(env_path: str | Path = DEFAULT_ENV_PATH) -> tuple[AccessGate, bool]:
    """构建访问门并校验启动条件；无密码且未放行时抛 ``AccessConfigError``。

    ``.env`` 先读进来、进程环境覆盖它，再显式传给 ``AccessGate``：这样
    ``--env-file`` 指向任意目录时，会话目录/密钥文件也跟着落在该目录下，
    不会写到仓库的 ``data/`` 里。
    """
    root = Path(env_path).parent
    values = read_env_file(Path(env_path))
    env_values = {
        key: value
        for key, value in os.environ.items()
        if key.startswith("ASTOCK_ACCESS_") and str(value or "").strip()
    }
    if any(key in env_values for key in PASSWORD_KEYS):
        # 进程环境已给出一组密码配置时，忽略 .env 里的另一组，避免
        # 进程明文 + .env 旧哈希并存时被 HASH 优先规则反超。
        for key in PASSWORD_KEYS:
            values.pop(key, None)
    values.update(env_values)
    gate = AccessGate.from_env(values, base_dir=root)
    enabled = gate.ensure_startable()
    return gate, enabled


def load_blocks() -> Any:
    """延迟导入 ``app.py`` 里已装配好的 Blocks（导入会构建全部 Tab）。"""
    root = str(BASE_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)
    import app as app_module

    blocks = getattr(app_module, "app", None)
    if blocks is None:
        raise RuntimeError("app.py 没有导出 Blocks 对象 app")
    return blocks


def _launch_kwargs() -> dict[str, Any]:
    """复用 app.py 的视觉外壳；外壳缺失时退回 Gradio 默认主题。"""
    options: dict[str, Any] = {"app_kwargs": access_app_kwargs()}
    try:
        from astock.advisor.design import advisor_css, advisor_theme
        from astock.advisor.shell import advisor_js
        from astock.agent_chat_ui import agent_export_allowed_paths
    except Exception:  # noqa: BLE001 - 外壳只影响观感，不能挡住启动
        return options
    options.update({
        "theme": advisor_theme(),
        "css": advisor_css(),
        "head": advisor_js(),
        "allowed_paths": agent_export_allowed_paths(),
    })
    return options


def launch(
    gate: AccessGate,
    enabled: bool,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    share: bool = False,
) -> None:
    """构建页面并带密码门启动（阻塞直到进程退出）。"""
    blocks = load_blocks()
    blocks.queue(default_concurrency_limit=8, max_size=64)
    options = _launch_kwargs()
    print(
        "[门禁] "
        + (f"已启用（用户 {gate.settings.username}）" if enabled else "未启用（显式放行）")
    )
    print(f"[监听] http://{host}:{port}")
    blocks.launch(
        server_name=host,
        server_port=port,
        share=share,
        auth=gate.authenticate_request if enabled else None,
        **options,
    )


def _record_started(
    status_path: str | Path, *, gate: AccessGate, enabled: bool, host: str, port: int
) -> None:
    try:
        write_status(
            Path(status_path),
            {
                "host": host,
                "port": port,
                "pid": os.getpid(),
                "gate_enabled": enabled,
                "username": gate.settings.username,
                "session_ttl_seconds": gate.settings.session_ttl_seconds,
                "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "entrypoint": "astock.serve",
            },
        )
    except OSError as exc:  # 状态文件失败只影响健康检查，不挡住服务
        print(f"[警告] 运行状态写入失败：{exc}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    bootstrap = prepare_environment(args.env_file, bootstrap=not args.no_bootstrap)
    if bootstrap.generated:
        print(
            "[密码] 首次启动，已生成访问密码并写入持久数据文件（只显示这一次）："
            f"\n   {bootstrap.password}\n"
            f"   位置：{bootstrap.location}（请把 data 目录纳入备份；也可在 .env "
            "配置 ASTOCK_ACCESS_PASSWORD_HASH 覆盖它）。"
        )
    elif bootstrap.source == "bootstrap-file":
        print(f"[密码] 已从持久数据文件恢复访问密码：{bootstrap.location}")
    elif bootstrap.source == "insecure":
        print("[警告] 检测到 ASTOCK_ACCESS_ALLOW_INSECURE=1：本次启动没有密码门。")
    try:
        gate, enabled = build_gate(args.env_file)
    except AccessConfigError as exc:
        print(f"[失败] 启动失败：{exc}", file=sys.stderr)
        return 2
    host = args.host
    try:
        port = args.port if args.no_port_scan else pick_port(host, args.port, PORT_TRIES)
    except RuntimeError as exc:
        print(f"[失败] {exc}", file=sys.stderr)
        return 2
    _record_started(args.status_path, gate=gate, enabled=enabled, host=host, port=port)
    try:
        launch(gate, enabled, host=host, port=port, share=args.share)
    except KeyboardInterrupt:
        print("\n已停止。")
        return 0
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
