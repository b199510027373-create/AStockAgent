"""单用户私密版健康检查（plan-20261214-001 验收 4）。

``python -m astock.health`` 在没有 Web 框架、没有网络请求的前提下检查
“这台机器现在能不能跑、跑得安不安全”：

- 访问门是否配置（无密码且未显式放行 → 失败）；
- 模型 provider 配置是否自洽（rule 可用；deepseek 需要 key；OpenAI
  兼容/本地 vLLM 需要 base_url）；
- 数据目录、SQLite 审计库、图表导出目录是否可写/可读；
- 运行状态文件与可选的 HTTP 探针（判断服务是否真的在跑）。

全部检查只读环境与本地文件；HTTP 探针显式传 ``--url`` 才执行，并绕开系统
代理，避免 127.0.0.1 被代理劫持。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astock.access import AccessSettings
from astock.deploy import read_status

__all__ = [
    "Check",
    "HealthReport",
    "check_access_gate",
    "check_database",
    "check_http",
    "check_model_provider",
    "check_status_file",
    "check_writable_dir",
    "main",
    "run_health",
]

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


@dataclass
class HealthReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.checks if item.required)

    @property
    def failed(self) -> list[Check]:
        return [item for item in self.checks if item.required and not item.ok]

    @property
    def warned(self) -> list[Check]:
        return [item for item in self.checks if not item.required and not item.ok]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": [
                {
                    "name": item.name,
                    "ok": item.ok,
                    "required": item.required,
                    "detail": item.detail,
                }
                for item in self.checks
            ],
        }

    def render(self) -> str:
        lines = []
        for item in self.checks:
            if item.ok:
                mark = "[OK]"
            elif item.required:
                mark = "[FAIL]"
            else:
                mark = "[WARN]"
            lines.append(f"{mark} {item.name}：{item.detail}")
        lines.append("结果：" + ("通过" if self.ok else "存在必须修复的问题"))
        return "\n".join(lines)


def check_access_gate(settings: AccessSettings) -> Check:
    if settings.gate_enabled:
        ttl = settings.session_ttl_seconds
        return Check(
            "访问门",
            True,
            f"已启用密码门，用户 {settings.username}，会话有效期 {ttl / 3600:g} 小时",
        )
    if settings.allow_insecure or not settings.require_password:
        return Check(
            "访问门",
            False,
            "密码门被显式关闭（ASTOCK_ACCESS_ALLOW_INSECURE/ASTOCK_ACCESS_OPTIONAL）",
            required=False,
        )
    return Check(
        "访问门",
        False,
        "未配置 ASTOCK_ACCESS_PASSWORD / ASTOCK_ACCESS_PASSWORD_HASH，"
        "单用户私密版不允许无密码启动",
    )


def check_model_provider(settings: Any) -> Check:
    provider = str(getattr(settings, "provider", "") or "").strip()
    model = str(getattr(settings, "model", "") or "").strip()
    base_url = str(getattr(settings, "base_url", "") or "").strip()
    api_key = str(getattr(settings, "api_key", "") or "").strip()
    if provider == "rule":
        return Check("模型 provider", True, "rule 规则回退（无外部依赖，可离线运行）")
    if provider == "deepseek":
        if not api_key:
            return Check(
                "模型 provider",
                False,
                "deepseek 缺少 AGENT_API_KEY/DEEPSEEK_API_KEY，提问会降级为规则回退",
            )
        return Check("模型 provider", True, f"deepseek/{model or 'deepseek-chat'}")
    if provider == "openai_compatible":
        if not base_url:
            return Check(
                "模型 provider",
                False,
                "openai_compatible 缺少 AGENT_BASE_URL（如 http://localhost:11434/v1）",
            )
        key_note = "带 key" if api_key else "无 key（本地推理服务可接受）"
        return Check(
            "模型 provider",
            True,
            f"openai_compatible/{model or '默认模型'} @ {base_url}（{key_note}）",
        )
    return Check("模型 provider", False, f"未知 AGENT_PROVIDER={provider!r}")


def check_writable_dir(path: str | Path, label: str) -> Check:
    target = Path(path)
    try:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target, prefix=".health-", delete=True):
            pass
    except OSError as exc:
        return Check(label, False, f"{target} 不可写：{type(exc).__name__}: {exc}")
    return Check(label, True, f"{target} 可写")


def check_database(path: str | Path) -> Check:
    target = Path(path)
    if not target.exists():
        parent = check_writable_dir(target.parent, "审计库目录")
        if not parent.ok:
            return Check("审计库", False, parent.detail)
        return Check("审计库", True, f"{target} 尚不存在，首次运行会自动创建")
    try:
        connection = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            result = connection.execute("PRAGMA quick_check").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return Check("审计库", False, f"{target} 无法打开：{exc}")
    if not result or result[0] != "ok":
        return Check("审计库", False, f"{target} 完整性检查失败：{result}")
    return Check("审计库", True, f"{target} 可读且完整性检查通过")


def check_status_file(path: str | Path | None, *, expect_running: bool) -> Check:
    status = read_status(Path(path) if path is not None else None)
    if status is None:
        return Check(
            "运行状态",
            False,
            "没有 serve_status.json（服务未通过 astock.serve 启动）",
            required=expect_running,
        )
    port = status.get("port")
    pid = status.get("pid")
    alive = _pid_alive(pid)
    return Check(
        "运行状态",
        alive,
        f"最近启动于 {status.get('started_at', '未知')}，pid={pid}，"
        f"http://{status.get('host', '?')}:{port}"
        + ("" if alive else "（进程已退出，状态文件是旧的）"),
        required=expect_running,
    )


def _pid_alive(pid: Any) -> bool:
    """判断状态文件里的进程是否还活着（不依赖 psutil）。

    Windows 的 ``os.kill(pid, 0)`` 会真的结束进程，必须用 OpenProcess 探测。
    """
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        process = kernel32.OpenProcess(0x1000, False, value)
        if not process:
            return False
        kernel32.CloseHandle(process)
        return True
    try:
        os.kill(value, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True
def check_http(url: str, *, timeout: float = 3.0) -> Check:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            code = response.status
    except urllib.error.HTTPError as exc:
        # 带密码门的服务对未登录请求返回 401/403，说明进程确实在跑。
        code = exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return Check("HTTP 探针", False, f"{url} 不可达：{exc}")
    if code in {200, 301, 302, 401, 403}:
        return Check("HTTP 探针", True, f"{url} 返回 {code}")
    return Check("HTTP 探针", False, f"{url} 返回异常状态码 {code}")


def run_health(
    *,
    access: AccessSettings | None = None,
    gateway: Any | None = None,
    data_dir: str | Path | None = None,
    db_path: str | Path | None = None,
    export_dir: str | Path | None = None,
    status_path: str | Path | None = None,
    url: str | None = None,
    expect_running: bool = False,
) -> HealthReport:
    """跑完整健康检查；所有路径可注入，便于测试与部署脚本复用。"""
    access_settings = access or AccessSettings.from_env()
    if gateway is None:
        from astock.agent.gateway import GatewaySettings

        gateway = GatewaySettings.from_env()
    if db_path is None:
        db_path = os.getenv("ASTOCK_DB_PATH") or (BASE_DIR / "data" / "astock.db")
    if export_dir is None:
        export_dir = os.getenv("ASTOCK_AGENT_EXPORT_DIR") or (
            Path(tempfile.gettempdir()) / "astock-agent-exports"
        )
    checks = [
        check_access_gate(access_settings),
        check_model_provider(gateway),
        check_writable_dir(Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR, "数据目录"),
        check_database(db_path),
        check_writable_dir(export_dir, "图表导出目录"),
        check_status_file(status_path, expect_running=expect_running),
    ]
    if url:
        checks.append(check_http(url))
    return HealthReport(checks)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m astock.health",
        description="AStockAgent 单用户私密版健康检查",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON（脚本/CI 用）")
    parser.add_argument("--url", default=None, help="额外探测这个 HTTP 地址")
    parser.add_argument(
        "--expect-running",
        action="store_true",
        help="要求 serve_status.json 存在（服务应已启动）",
    )
    parser.add_argument("--db-path", default=None, help="覆盖 SQLite 审计库路径")
    parser.add_argument("--data-dir", default=None, help="覆盖数据目录")
    parser.add_argument("--export-dir", default=None, help="覆盖图表导出目录")
    parser.add_argument("--status-path", default=None, help="覆盖运行状态文件路径")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_health(
            db_path=args.db_path,
            data_dir=args.data_dir,
            export_dir=args.export_dir,
            status_path=args.status_path,
            url=args.url,
            expect_running=args.expect_running,
        )
    except Exception as exc:  # noqa: BLE001 - 健康检查本身不能崩
        print(f"健康检查执行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        # Windows 控制台默认 GBK：JSON 模式输出 ASCII 转义，保证可被程序解析。
        print(json.dumps(report.to_dict(), ensure_ascii=True, indent=2))
    else:
        print(report.render())
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
