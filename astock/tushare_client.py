from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
import requests

from .config import CACHE_DIR, TUSHARE_API_URL, TUSHARE_TOKEN

LOGGER = logging.getLogger(__name__)

HEALTH_PATH = CACHE_DIR / "tushare_health.json"
_HEALTH_SCHEMA = 1
_MAX_ALERTS = 20
_PERSIST_INTERVAL = 5.0
_ALERT_MAX_BYTES = 5 * 1024 * 1024


def _env_number(name: str, default: float, *, integer: bool = False) -> float | int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return int(default) if integer else float(default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        LOGGER.warning("环境变量 %s=%r 不是数字，使用默认值 %s", name, raw, default)
        return int(default) if integer else float(default)
    if value <= 0:
        LOGGER.warning("环境变量 %s=%r 必须为正数，使用默认值 %s", name, raw, default)
        return int(default) if integer else float(default)
    return int(value) if integer else value


DEFAULT_TIMEOUT = float(_env_number("TUSHARE_TIMEOUT", 30.0))
DEFAULT_RETRIES = int(_env_number("TUSHARE_RETRIES", 3, integer=True))
DEFAULT_BACKOFF = float(_env_number("TUSHARE_BACKOFF", 1.2))
DEFAULT_FAILURE_THRESHOLD = int(
    _env_number("TUSHARE_FAILURE_THRESHOLD", 3, integer=True)
)
DEFAULT_COOLDOWN = float(_env_number("TUSHARE_COOLDOWN_SECONDS", 60.0))


class TushareError(RuntimeError):
    """Tushare 接口调用失败。"""


class TusharePermissionError(TushareError):
    """当前 token 没有该接口权限（如分钟线）。"""


class TushareUnavailable(TushareError):
    """重试耗尽或熔断中：调用方应降级到缓存/上一份数据。"""


@dataclass
class ApiHealth:
    """单个 Tushare 接口的健康状态。

    ``consecutive_failures`` 的口径是“连续失败的调用次数”（一次调用内部已按
    ``retries`` 重试），不是 HTTP 请求数；``param_errors`` 单独统计 token/参数
    类错误，不参与熔断，避免把配置问题误报成网络故障。
    """

    api: str
    calls: int = 0
    attempts: int = 0
    successes: int = 0
    failures: int = 0
    param_errors: int = 0
    retries: int = 0
    consecutive_failures: int = 0
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    last_failure_at: str | None = None
    last_error: str | None = None
    circuit_open_until: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_HEALTH_LOCK = threading.RLock()
_HEALTH: dict[str, ApiHealth] = {}
_ALERTS: list[dict[str, Any]] = []
_LAST_PERSIST = 0.0
_ALERT_SINK: Callable[[dict[str, Any]], None] | None = None
_ALERT_FILE_LOCK = threading.RLock()


def _now() -> datetime:
    return datetime.now().astimezone()


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _optional_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _ensure(api: str) -> ApiHealth:
    record = _HEALTH.get(api)
    if record is None:
        record = ApiHealth(api=api)
        _HEALTH[api] = record
    return record


def _load_persisted_locked() -> None:
    try:
        payload = json.loads(HEALTH_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    for api, raw in (payload.get("api") or {}).items():
        if api in _HEALTH or not isinstance(raw, dict):
            continue
        try:
            _HEALTH[api] = ApiHealth(
                api=api,
                calls=int(raw.get("calls") or 0),
                attempts=int(raw.get("attempts") or 0),
                successes=int(raw.get("successes") or 0),
                failures=int(raw.get("failures") or 0),
                param_errors=int(raw.get("param_errors") or 0),
                retries=int(raw.get("retries") or 0),
                consecutive_failures=int(raw.get("consecutive_failures") or 0),
                last_attempt_at=_optional_text(raw.get("last_attempt_at")),
                last_success_at=_optional_text(raw.get("last_success_at")),
                last_failure_at=_optional_text(raw.get("last_failure_at")),
                last_error=_optional_text(raw.get("last_error")),
                circuit_open_until=_optional_text(raw.get("circuit_open_until")),
            )
        except (TypeError, ValueError):  # 旧版本/损坏记录：跳过而不是让面板整体失败
            continue
    alerts = payload.get("alerts")
    if isinstance(alerts, list):
        _ALERTS[:] = [item for item in alerts if isinstance(item, dict)][-_MAX_ALERTS:]


def _persist_locked(force: bool = False) -> None:
    global _LAST_PERSIST
    now = time.monotonic()
    if not force and now - _LAST_PERSIST < _PERSIST_INTERVAL:
        return
    _LAST_PERSIST = now
    payload = {
        "schema": _HEALTH_SCHEMA,
        "updated_at": _now_iso(),
        "api": {api: record.to_dict() for api, record in sorted(_HEALTH.items())},
        "alerts": list(_ALERTS[-_MAX_ALERTS:]),
    }
    try:
        HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = HEALTH_PATH.with_name(
            f"{HEALTH_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, HEALTH_PATH)
    except OSError as exc:  # 状态落盘失败不能影响行情主流程
        LOGGER.warning("Tushare 健康状态写入失败：%s", exc)


def _emit_alert_locked(event: str, message: str, **extra: Any) -> None:
    alert = {
        "at": _now_iso(),
        "event": event,
        "message": message,
        **extra,
    }
    _ALERTS.append(alert)
    if len(_ALERTS) > _MAX_ALERTS:
        del _ALERTS[: len(_ALERTS) - _MAX_ALERTS]
    LOGGER.warning("Tushare 告警[%s] %s", event, message)
    sink = _ALERT_SINK
    if sink is not None:
        try:
            sink(dict(alert))
        except Exception:
            LOGGER.exception("Tushare 告警回调失败")
    _persist_locked(force=True)


def set_alert_sink(sink: Callable[[dict[str, Any]], None] | None) -> None:
    """注册失败告警回调（日志之外的通知通道，如企业微信/邮件）。"""

    global _ALERT_SINK
    _ALERT_SINK = sink


def _append_alert_line(
    target: Path,
    alert: dict[str, Any],
    *,
    max_bytes: int,
) -> None:
    """追加一条 JSONL；写前按大小轮转，避免无人值守时无限膨胀。"""

    with _ALERT_FILE_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if max_bytes > 0 and target.exists() and target.stat().st_size >= max_bytes:
                rotated = target.with_name(f"{target.name}.1")
                os.replace(target, rotated)
        except OSError as exc:
            LOGGER.warning("Tushare 告警文件轮转失败 %s：%s", target, exc)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(alert, ensure_ascii=False) + "\n")


def install_file_alert_sink(
    path: str | os.PathLike[str] | None = None,
    *,
    max_bytes: int | None = None,
) -> Path:
    """注册落盘告警通道（JSONL），供夜间任务/CLI 做生产可观测入口。

    告警同时仍会写入 logger 与 ``tushare_health.json``；这个文件是给
    调度器/运维 tail 的追加日志，不改变主流程。默认 5MB 轮转为 ``.1``。
    """

    target = Path(path) if path is not None else CACHE_DIR / "tushare_alerts.jsonl"
    limit = _ALERT_MAX_BYTES if max_bytes is None else max(0, int(max_bytes))

    def _sink(alert: dict[str, Any]) -> None:
        _append_alert_line(target, alert, max_bytes=limit)

    set_alert_sink(_sink)
    return target


def reset_health() -> None:
    """只清空进程内健康状态；磁盘文件保留，供跨进程面板读取。

    需要同时删除持久化状态时用 :func:`forget_health`（故障演练/测试隔离）。
    """

    global _LAST_PERSIST
    with _HEALTH_LOCK:
        _HEALTH.clear()
        _ALERTS.clear()
        _LAST_PERSIST = 0.0


def forget_health() -> None:
    """清空进程内状态并删除 ``HEALTH_PATH``（演练/测试用）。"""

    reset_health()
    with _HEALTH_LOCK, contextlib.suppress(OSError):
        HEALTH_PATH.unlink()


def _circuit_remaining_locked(record: ApiHealth) -> float:
    until = _parse_iso(record.circuit_open_until)
    if until is None:
        return 0.0
    remaining = (until - _now()).total_seconds()
    if remaining <= 0:
        record.circuit_open_until = None
        return 0.0
    return remaining


def health_snapshot() -> dict[str, Any]:
    """返回各接口健康状态、当前熔断与最近告警（只读，不发网络请求）。"""

    with _HEALTH_LOCK:
        _load_persisted_locked()
        now = _now()
        api: dict[str, Any] = {}
        open_circuits: list[str] = []
        for name, record in sorted(_HEALTH.items()):
            item = record.to_dict()
            until = _parse_iso(record.circuit_open_until)
            if until is not None and until > now:
                open_circuits.append(name)
            elif until is not None:
                item["circuit_open_until"] = None
            item["degraded"] = name in open_circuits
            api[name] = item
        return {
            "schema": _HEALTH_SCHEMA,
            "updated_at": _now_iso(),
            "api": api,
            "alerts": list(_ALERTS),
            "open_circuits": open_circuits,
            "degraded": bool(open_circuits)
            or any(item["consecutive_failures"] > 0 for item in api.values()),
        }


def degraded_apis() -> list[str]:
    return list(health_snapshot()["open_circuits"])


class TushareClient:
    """轻量 Tushare HTTP 客户端。

    与官方 SDK 的区别：
    1. 强制 ``trust_env = False``，绕过 Windows 系统代理（Clash 等）。
       否则 requests 会把请求发到 127.0.0.1:7890，代理再转发失败，表现为 502。
    2. 超时/重试/退避/熔断可用环境变量配置（``TUSHARE_TIMEOUT``、
       ``TUSHARE_RETRIES``、``TUSHARE_BACKOFF``、
       ``TUSHARE_FAILURE_THRESHOLD``、``TUSHARE_COOLDOWN_SECONDS``）。
    3. 每个接口的成功/失败/重试/熔断状态写入进程内注册表并持久化到
       ``CACHE_DIR/tushare_health.json``，供新鲜度面板与夜间校验读取。
    4. 网络类错误抛 :class:`TushareUnavailable`，调用方可据此降级到缓存；
       权限/参数错误仍抛不可重试的 :class:`TushareError`。
    """

    def __init__(
        self,
        token: str | None = None,
        api_url: str | None = None,
        timeout: float | None = None,
        retries: int | None = None,
        backoff: float | None = None,
        failure_threshold: int | None = None,
        cooldown: float | None = None,
        alert_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.token = (token if token is not None else TUSHARE_TOKEN).strip()
        self.api_url = (api_url if api_url is not None else TUSHARE_API_URL).rstrip("/")
        self.timeout = float(DEFAULT_TIMEOUT if timeout is None else timeout)
        self.retries = max(1, int(DEFAULT_RETRIES if retries is None else retries))
        self.backoff = max(
            0.0, float(DEFAULT_BACKOFF if backoff is None else backoff)
        )
        self.failure_threshold = max(
            1,
            int(
                DEFAULT_FAILURE_THRESHOLD
                if failure_threshold is None
                else failure_threshold
            ),
        )
        self.cooldown = max(
            0.0, float(DEFAULT_COOLDOWN if cooldown is None else cooldown)
        )
        self.alert_sink = alert_sink
        self._circuit_until: dict[str, float] = {}
        if alert_sink is not None:
            # 告警通道是进程级配置：后注册的客户端覆盖先前的回调。
            set_alert_sink(alert_sink)

        if not self.token:
            raise TushareError("未配置 TUSHARE_TOKEN，请检查项目根目录 .env")

        self.session = requests.Session()
        # 关键：不要让系统代理接管请求
        self.session.trust_env = False

    # ------------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        """本客户端视角的健康快照（含全局注册表）。"""

        return health_snapshot()

    def _check_circuit(self, api_name: str) -> None:
        remaining = self._circuit_until.get(api_name, 0.0) - time.monotonic()
        with _HEALTH_LOCK:
            record = _ensure(api_name)
            remaining = max(remaining, _circuit_remaining_locked(record))
            error = record.last_error
        if remaining > 0:
            raise TushareUnavailable(
                f"{api_name}: 熔断中，约 {remaining:.0f} 秒后重试"
                f"（最近错误：{error}）"
            )

    def _open_circuit(self, api_name: str, record: ApiHealth) -> None:
        self._circuit_until[api_name] = time.monotonic() + self.cooldown
        record.circuit_open_until = (
            _now().replace(microsecond=0) + timedelta(seconds=self.cooldown)
        ).isoformat(timespec="seconds")
        _emit_alert_locked(
            "circuit_open",
            f"{api_name} 连续失败 {record.consecutive_failures} 次，"
            f"熔断 {self.cooldown:.0f} 秒",
            api=api_name,
            consecutive_failures=record.consecutive_failures,
        )

    def _record_success(self, api_name: str) -> None:
        with _HEALTH_LOCK:
            record = _ensure(api_name)
            was_degraded = (
                record.consecutive_failures >= self.failure_threshold
                or bool(record.circuit_open_until)
            )
            record.successes += 1
            record.consecutive_failures = 0
            record.circuit_open_until = None
            record.last_success_at = _now_iso()
            self._circuit_until.pop(api_name, None)
            _persist_locked()
            if was_degraded:
                _emit_alert_locked(
                    "api_recovered", f"{api_name} 已恢复正常", api=api_name
                )

    def _record_failure(
        self,
        api_name: str,
        exc: Exception,
        *,
        open_circuit: bool = True,
        param_error: bool = False,
    ) -> None:
        with _HEALTH_LOCK:
            record = _ensure(api_name)
            if param_error:
                # token/参数错误是配置问题：单独计数、不参与熔断，也不把
                # consecutive_failures 清零后让面板误以为网络已恢复。
                record.param_errors += 1
                record.last_failure_at = _now_iso()
                record.last_error = str(exc)[:500]
                _persist_locked()
                _emit_alert_locked(
                    "api_param_error",
                    f"{api_name} 参数/权限错误：{str(exc)[:300]}",
                    api=api_name,
                    param_errors=record.param_errors,
                )
                return
            record.failures += 1
            record.consecutive_failures += 1
            record.last_failure_at = _now_iso()
            record.last_error = str(exc)[:500]
            _persist_locked()
            _emit_alert_locked(
                "api_failure",
                f"{api_name} 调用失败：{str(exc)[:300]}",
                api=api_name,
                consecutive_failures=record.consecutive_failures,
            )
            if open_circuit and record.consecutive_failures >= self.failure_threshold:
                self._open_circuit(api_name, record)

    def _before_attempt(self, api_name: str, attempt: int) -> None:
        self._check_circuit(api_name)
        with _HEALTH_LOCK:
            record = _ensure(api_name)
            if attempt == 0:
                record.calls += 1
            else:
                record.retries += 1
            record.attempts += 1
            record.last_attempt_at = _now_iso()

    def _sleep(self, attempt: int, *, rate_limited: bool = False) -> None:
        if attempt >= self.retries - 1 or self.backoff <= 0:
            return
        factor = attempt + (3 if rate_limited else 1)
        time.sleep(self.backoff * factor)

    # ------------------------------------------------------------------ 调用
    def query(self, api_name: str, fields: str = "", **params: Any) -> pd.DataFrame:
        """调用一个 Tushare 接口，返回 DataFrame；空结果返回空表。"""

        payload: dict[str, Any] = {
            "api_name": api_name,
            "token": self.token,
            "params": params,
            "fields": fields,
        }
        url = f"{self.api_url}/{api_name}"
        last_error: Exception | None = None

        for attempt in range(self.retries):
            self._before_attempt(api_name, attempt)
            error: TushareError
            try:
                resp = self.session.post(url, json=payload, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = TushareUnavailable(f"{api_name}: 网络异常 {exc}")
                self._sleep(attempt)
                continue

            if resp.status_code == 403:
                error = TusharePermissionError(
                    f"{api_name}: 当前 token 无权限（HTTP 403）。"
                    "分钟线等接口需要单独联系数据商开通。"
                )
                self._record_failure(
                    api_name, error, open_circuit=False, param_error=True
                )
                raise error
            if resp.status_code in (401, 404):
                error = TushareError(
                    f"{api_name}: HTTP {resp.status_code} {resp.text[:160]}"
                )
                self._record_failure(
                    api_name, error, open_circuit=False, param_error=True
                )
                raise error
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = TushareUnavailable(
                    f"{api_name}: HTTP {resp.status_code} {resp.text[:160]}"
                )
                self._sleep(attempt, rate_limited=resp.status_code == 429)
                continue
            if resp.status_code != 200:
                error = TushareError(
                    f"{api_name}: HTTP {resp.status_code} {resp.text[:160]}"
                )
                self._record_failure(
                    api_name, error, open_circuit=False, param_error=True
                )
                raise error

            try:
                body = resp.json()
            except ValueError:
                last_error = TushareUnavailable(
                    f"{api_name}: 返回不是 JSON: {resp.text[:160]}"
                )
                self._sleep(attempt)
                continue

            code = body.get("code")
            if str(code) == "403":
                error = TusharePermissionError(
                    f"{api_name}: {body.get('msg') or '无权限'}"
                )
                self._record_failure(
                    api_name, error, open_circuit=False, param_error=True
                )
                raise error
            if str(code) != "0":
                message = str(body.get("msg") or body)
                # 频率限制/服务端繁忙：退避后重试
                if any(
                    word in message
                    for word in (
                        "频率",
                        "每分钟",
                        "限制",
                        "busy",
                        "超时",
                        "timeout",
                        "系统繁忙",
                        "稍后",
                    )
                ):
                    last_error = TushareUnavailable(f"{api_name}: {message}")
                    self._sleep(attempt, rate_limited=True)
                    continue
                error = TushareError(f"{api_name}: {message}")
                self._record_failure(
                    api_name, error, open_circuit=False, param_error=True
                )
                raise error

            data = body.get("data") or {}
            columns = data.get("fields") or []
            items = data.get("items") or []
            self._record_success(api_name)
            if not columns:
                return pd.DataFrame()
            return pd.DataFrame(items, columns=columns)

        error = TushareUnavailable(
            f"{api_name}: 重试 {self.retries} 次仍失败：{last_error}"
        )
        self._record_failure(api_name, error)
        raise error from last_error

    def query_all(
        self,
        api_name: str,
        fields: str = "",
        limit: int = 5000,
        max_rows: int = 200_000,
        **params: Any,
    ) -> pd.DataFrame:
        """分页拉取全部数据（分钟线等大结果集用）。"""
        frames: list[pd.DataFrame] = []
        offset = 0
        while offset < max_rows:
            df = self.query(
                api_name, fields=fields, limit=limit, offset=offset, **params
            )
            if df.empty:
                break
            frames.append(df)
            if len(df) < limit:
                break
            offset += limit
        if not frames:
            return pd.DataFrame()
        out = pd.concat(frames, ignore_index=True)
        # 服务端忽略 offset 时，去重避免重复追加到 max_rows
        subset = [c for c in ("ts_code", "trade_date", "trade_time", "ann_date") if c in out.columns]
        return out.drop_duplicates(subset=subset or None, keep="first").reset_index(drop=True)

    # 明确允许的旧式调用；拼写错误直接报错，不再走到网络才 404
    _LEGACY_APIS: ClassVar[frozenset[str]] = frozenset({
        "daily", "adj_factor", "weekly", "monthly", "index_daily", "trade_cal",
        "stock_basic", "daily_basic", "stk_mins", "rt_min", "anns_d",
        "report_rc", "research_report", "npr", "news", "major_news", "index_weight",
    })

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._LEGACY_APIS:
            raise AttributeError(f"TushareClient 不支持接口 {name!r}")

        def _call(**params: Any) -> pd.DataFrame:
            return self.query(name, **params)

        return _call


_CLIENT: TushareClient | None = None


def get_client() -> TushareClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = TushareClient()
    return _CLIENT
