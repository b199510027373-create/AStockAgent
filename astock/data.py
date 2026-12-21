from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Collection, Iterable, Mapping
from datetime import time as clock_time
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as pds

from . import config as _config
from . import indicators as ta
from .config import CACHE_DIR, DEFAULT_START
from .contracts import DataContractError, validate_bars
from .tushare_client import (
    TushareClient,
    TushareError,
    health_snapshot,
)
from .tushare_client import (
    get_client as _env_client_factory,
)

LOGGER = logging.getLogger(__name__)

DAILY_DIR = CACHE_DIR / "daily"
DAILY_DIR.mkdir(parents=True, exist_ok=True)
CAL_PATH = CACHE_DIR / "trade_cal.parquet"

# 复权因子必须从该证券上市起取，不能用请求区间推断基准（ADR-008 D1）：
# 供应商会回溯调整整条因子序列，拿区间首日当基准会让同一只股票在不同区间里
# 得到不同的后复权价格。19900101 用于覆盖 A 股最早上市日。
ADJ_HISTORY_START = "19900101"

PRICE_COLS = ["open", "high", "low", "close", "pre_close"]
RAW_COLS = [
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
]

_CAL_CACHE: dict[tuple[str, str], pd.DataFrame] = {}
_CAL_LOCK = threading.RLock()
_DAILY_MEM: dict[tuple[str, str, str], pd.DataFrame] = {}

MINUTE_FREQ_MAP = {
    "1min": "1MIN",
    "5min": "5MIN",
    "15min": "15MIN",
    "30min": "30MIN",
    "60min": "60MIN",
}
_MINUTE_MEM: dict[tuple[str, str, int, str], tuple[float, pd.DataFrame]] = {}
_MINUTE_TTL = 30.0
_ADJ_MEM: dict[tuple[str, str], tuple[float, pd.DataFrame]] = {}
_ADJ_TTL = 3600.0

# ---- 会话级 Tushare 客户端（BYOK，ADR-0021）-------------------------------
# 旧实现是 tushare_client 里的一个进程级单例，凭证在 import 时定死；只要会话 A
# 换过 key，会话 B 的请求就会复用 A 的 client。这里改成“凭证指纹 → client”，
# 凭证不同必然不同实例；只有与 .env 完全一致时才复用旧单例，以保留探活/熔断状态。
_SESSION_CLIENTS: dict[str, TushareClient] = {}
_SESSION_CLIENTS_LOCK = threading.RLock()
_SESSION_CLIENTS_MAX = 8


def client_for(credentials: _config.Credentials) -> TushareClient:
    """按给定凭证取客户端（测试与显式注入用）。"""

    creds = credentials.normalized()
    if not creds.has_tushare:
        raise TushareError("未配置 TUSHARE_TOKEN：请在设置页填写，或配置服务端 .env")
    key = creds.tushare_fingerprint()
    with _SESSION_CLIENTS_LOCK:
        client = _SESSION_CLIENTS.get(key)
        if client is None:
            client = TushareClient(token=creds.tushare_token, api_url=creds.tushare_api_url)
            if len(_SESSION_CLIENTS) >= _SESSION_CLIENTS_MAX:
                _SESSION_CLIENTS.pop(next(iter(_SESSION_CLIENTS)), None)
            _SESSION_CLIENTS[key] = client
        return client


def get_client() -> TushareClient:
    """解析当前请求生效的 Tushare 客户端。

    解析顺序：ambient/会话凭证 → 服务端环境变量。会话凭证为空时**不会**偷偷
    回退到服务端 key，避免“以为在用 A 的 key，其实用了服务器的”。
    """

    creds = _config.current_credentials().normalized()
    if (
        creds.tushare_token == _config.TUSHARE_TOKEN
        and creds.tushare_api_url == _config.TUSHARE_API_URL
    ):
        # 与服务端 .env 完全一致：复用旧单例（探活、熔断、限速状态连续）。
        return _env_client_factory()
    return client_for(creds)


def reset_client_cache() -> None:
    """清空按凭证缓存的客户端（测试用）。"""

    with _SESSION_CLIENTS_LOCK:
        _SESSION_CLIENTS.clear()


def probe_tushare(
    credentials: _config.Credentials | None = None, *, timeout: float = 15.0
) -> dict[str, Any]:
    """设置页「测试连接」：拉最近 10 天交易日历，验证 token 可用。

    返回 ``{ok, message, masked_token, api_url}``；message 已脱敏，不回显明文。
    """

    creds = (credentials or _config.current_credentials()).normalized()
    masked = _config.mask_secret(creds.tushare_token) or "（未填写）"
    api_url = creds.tushare_api_url
    if not creds.has_tushare:
        return {
            "ok": False,
            "message": "未填写 Tushare Token",
            "masked_token": masked,
            "api_url": api_url,
        }
    _config.remember_secret(creds.tushare_token)
    end = pd.Timestamp.now().strftime("%Y%m%d")
    start = (pd.Timestamp.now() - pd.Timedelta(days=10)).strftime("%Y%m%d")
    try:
        # 不复用缓存客户端：测的是“这把 key 现在能不能用”，不是缓存能不能读。
        client = TushareClient(
            token=creds.tushare_token, api_url=api_url, timeout=timeout, retries=1
        )
        frame = client.query(
            "trade_cal", start_date=start, end_date=end, fields="cal_date,is_open"
        )
    except Exception as exc:  # noqa: BLE001 - 任何错误都要以可读文案回给设置页
        return {
            "ok": False,
            "message": _config.redact(f"连接失败：{exc}"),
            "masked_token": masked,
            "api_url": api_url,
        }
    rows = 0 if frame is None or frame.empty else len(frame)
    if not rows:
        return {
            "ok": False,
            "message": "连接成功但返回为空：请检查 token 权限或接口地址",
            "masked_token": masked,
            "api_url": api_url,
        }
    return {
        "ok": True,
        "message": f"连接成功（近 10 天交易日历 {rows} 行）",
        "masked_token": masked,
        "api_url": api_url,
    }


#: 降级事件落盘位置：新鲜度面板/夜间校验在另一个进程也能看到"这份数据来自旧缓存"。
DEGRADED_PATH = CACHE_DIR / "degraded_sources.json"
_DEGRADED_LOCK = threading.RLock()
_DEGRADED: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return pd.Timestamp.now().isoformat(timespec="seconds")


def _load_degraded_locked() -> None:
    if _DEGRADED:
        return
    try:
        payload = json.loads(DEGRADED_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(payload, dict):
        _DEGRADED.update(
            {
                str(source): record
                for source, record in payload.items()
                if isinstance(record, dict)
            }
        )


def _persist_degraded_locked() -> None:
    try:
        if not _DEGRADED:
            DEGRADED_PATH.unlink(missing_ok=True)
            return
        DEGRADED_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DEGRADED_PATH.with_name(
            f"{DEGRADED_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        tmp.write_text(
            json.dumps(_DEGRADED, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, DEGRADED_PATH)
    except OSError as exc:  # 降级标记写不进去也不能影响主流程
        LOGGER.warning("降级状态写入失败：%s", exc)


def _record_degraded(source: str, reason: Any, *, as_of: Any = None) -> None:
    """记录一次降级（同一 source 保留首次发生时间并累加次数）。"""

    with _DEGRADED_LOCK:
        _load_degraded_locked()
        previous = _DEGRADED.get(source) or {}
        record = {
            "source": source,
            "since": previous.get("since") or _now_iso(),
            "at": _now_iso(),
            "count": int(previous.get("count") or 0) + 1,
            "reason": str(reason)[:500],
            "as_of": None if as_of is None else str(as_of)[:32],
        }
        _DEGRADED[source] = record
        # 源键可能按股票/周期展开；限制历史条目，避免长期运行后文件无限增长。
        if len(_DEGRADED) > 500:
            keep = sorted(
                _DEGRADED.items(), key=lambda item: item[1].get("at") or "", reverse=True
            )[:500]
            _DEGRADED.clear()
            _DEGRADED.update(dict(keep))
        _persist_degraded_locked()
        LOGGER.warning("数据源降级[%s] %s", source, reason)


def _clear_degraded(source: str) -> None:
    """成功拉取后清除该源的降级状态（恢复不是人工动作）。"""

    with _DEGRADED_LOCK:
        _load_degraded_locked()
        if source not in _DEGRADED:
            return
        _DEGRADED.pop(source, None)
        _persist_degraded_locked()
        LOGGER.info("数据源恢复[%s]", source)


def degraded_sources() -> dict[str, dict[str, Any]]:
    """当前/历史降级源（含持久化记录），只读、不发网络请求。"""

    with _DEGRADED_LOCK:
        _load_degraded_locked()
        return {source: dict(record) for source, record in _DEGRADED.items()}


def clear_degraded() -> None:
    """清空降级登记（测试/故障恢复后人工确认用）。"""

    with _DEGRADED_LOCK:
        _DEGRADED.clear()
        _persist_degraded_locked()


def _mark_degraded(
    df: pd.DataFrame,
    *,
    source: str,
    reason: Any,
    as_of: Any = None,
) -> pd.DataFrame:
    """给降级返回的 frame 打上显式标记，并登记到面板可见的状态表。"""

    out = df.copy()
    stamp = None
    if as_of is not None:
        parsed = _parse_timestamp(as_of)
        stamp = None if parsed is None else _format_latest(parsed)
    out.attrs["degraded"] = True
    out.attrs["degraded_reason"] = str(reason)
    out.attrs["cache_as_of"] = stamp
    _record_degraded(source, reason, as_of=stamp)
    return out


def _format_latest(stamp: pd.Timestamp | str) -> str:
    stamp = pd.Timestamp(stamp)
    if stamp.hour or stamp.minute or stamp.second:
        return stamp.strftime("%Y-%m-%d %H:%M:%S")
    return stamp.strftime("%Y-%m-%d")


def _fmt(value: str | pd.Timestamp) -> str:
    return pd.Timestamp(value).strftime("%Y%m%d")


def _atomic_parquet(df: pd.DataFrame, path: Path) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def _atomic_text(text: str, path: Path) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _cache_put(cache: dict, key, value, maxsize: int = 512) -> None:
    """Small bounded module cache; evict oldest insertion when full."""
    if len(cache) >= maxsize and key not in cache:
        with contextlib.suppress(StopIteration):
            cache.pop(next(iter(cache)))
    cache[key] = value


def last_completed_trade_date(now: str | pd.Timestamp | None = None) -> pd.Timestamp | None:
    """最近一个“已完成收盘”的交易日。

    盘前（15:00 前）即使今天是交易日，也只能用上一交易日的数据；
    盘后/收盘后返回今天（若今天开市）。
    """
    now_ts = pd.Timestamp.now() if now is None else pd.Timestamp(now)
    cal = load_trade_cal()
    open_days = cal.loc[cal["is_open"] == 1, "cal_date"].sort_values()
    today = now_ts.normalize()
    if now_ts.weekday() < 5 and now_ts.hour < 15:
        open_days = open_days[open_days < today]
    else:
        open_days = open_days[open_days <= today]
    return open_days.max() if len(open_days) else None


def next_open_date(day: str | pd.Timestamp) -> pd.Timestamp | None:
    cal = load_trade_cal()
    start = pd.Timestamp(day).normalize()
    future = cal.loc[(cal["is_open"] == 1) & (cal["cal_date"] > start), "cal_date"]
    return future.min() if len(future) else None


def _today() -> pd.Timestamp:
    return pd.Timestamp.today().normalize()


def _load_trade_cal_impl(start: str = "20150101", end: str | None = None, refresh: bool = False) -> pd.DataFrame:
    """交易日历（SSE），本地缓存；返回 cal_date / is_open / pretrade_date。"""
    key = (start, end or "auto")
    if key in _CAL_CACHE and not refresh:
        return _CAL_CACHE[key].copy()

    end = end or _fmt(_today() + timedelta(days=370))
    client = get_client()

    if CAL_PATH.exists() and not refresh:
        try:
            cal = pd.read_parquet(CAL_PATH)
            cal["cal_date"] = pd.to_datetime(cal["cal_date"])
        except (OSError, ValueError, KeyError, TypeError):  # 缓存缺失/损坏/缺列时按空日历处理
            cal = pd.DataFrame()
        if not cal.empty:
            last = cal["cal_date"].max()
            if last < pd.Timestamp(end):
                missing = client.query(
                    "trade_cal",
                    exchange="SSE",
                    start_date=_fmt(last + timedelta(days=1)),
                    end_date=end,
                )
                if not missing.empty:
                    missing["cal_date"] = pd.to_datetime(missing["cal_date"])
                    cal = pd.concat([cal, missing], ignore_index=True)
        else:
            cal = client.query("trade_cal", exchange="SSE", start_date=start, end_date=end)
            if cal.empty:
                raise TushareError("trade_cal 返回为空，请检查 token/代理")
            cal["cal_date"] = pd.to_datetime(cal["cal_date"])
    else:
        cal = client.query("trade_cal", exchange="SSE", start_date=start, end_date=end)
        if cal.empty:
            raise TushareError("trade_cal 返回为空，请检查 token/代理")
        cal["cal_date"] = pd.to_datetime(cal["cal_date"])

    cal = cal.drop_duplicates("cal_date").sort_values("cal_date").reset_index(drop=True)
    cal["is_open"] = pd.to_numeric(cal["is_open"], errors="coerce").fillna(0).astype(int)
    _atomic_parquet(cal, CAL_PATH)
    _CAL_CACHE[key] = cal
    begin = pd.Timestamp(start)
    return cal[cal["cal_date"] >= begin].copy()


def load_trade_cal(start: str = "20150101", end: str | None = None, refresh: bool = False) -> pd.DataFrame:
    # 多个加载线程会同时调用；日历只允许一个线程写缓存
    with _CAL_LOCK:
        return _load_trade_cal_impl(start=start, end=end, refresh=refresh)


def last_open_date(end: str | pd.Timestamp) -> pd.Timestamp | None:
    cal = load_trade_cal()
    end_ts = pd.Timestamp(end)
    open_days = cal.loc[cal["is_open"] == 1, "cal_date"]
    valid = open_days[open_days <= end_ts]
    return valid.max() if len(valid) else None


def non_trading_days(start: str | pd.Timestamp, end: str | pd.Timestamp) -> list[str]:
    """区间内的工作日休市日（周末由 Plotly rangebreaks 的 bounds 处理）。"""
    cal = load_trade_cal()
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
    closed = cal[(cal["cal_date"] >= start_ts) & (cal["cal_date"] <= end_ts) & (cal["is_open"] == 0)]["cal_date"]
    return [d.strftime("%Y-%m-%d") for d in closed if d.weekday() < 5]


def _normalize_adj(adj: str | None) -> str | None:
    """复权口径归一：``qfq``/``hfq``/``None``（原始价）。

    未知口径显式报错，绝不静默按前复权处理（评审 P0：raw 切换失效的根因）。
    """
    if adj in (None, ""):
        return None
    if adj not in ("qfq", "hfq"):
        raise ValueError(f"未知复权方式: {adj!r}（只支持 qfq/hfq/None）")
    return adj


def _adj_key(adj: str | None) -> str:
    """复权口径的缓存/数据集目录名（``qfq``/``hfq``/``raw``）。"""
    return adj or "raw"


def _cache_suffix(adj: str | None) -> str:
    # qfq 口径 v3：保留原始价列（raw_*），用于涨跌停/交易规则判断
    return (adj or "raw") + ("_v3" if adj else "")


def _cache_paths(ts_code: str, adj: str | None) -> tuple[Path, Path]:
    stem = f"{ts_code.replace('.', '_')}_{_cache_suffix(adj)}"
    return DAILY_DIR / f"{stem}.parquet", DAILY_DIR / f"{stem}.json"


# --------------------------------------------------------------------------- #
# 日线横截面数据集（plan-20261103-011）
#
# 旧缓存逐 (code, adj) 一个 parquet，横截面研究只能"逐股 load + concat"，PIT
# 因子对齐被 O(股票数) 的文件读放大拖慢。这里把同一口径的逐股缓存按
# ``trade_date`` 重排成 hive 分区的 Parquet dataset::
#
#     cache/daily/_dataset/adj=<adj>/build=<build_id>/trade_date=YYYYMMDD/part-000.parquet
#
# 读取用 pyarrow.dataset，可直接按日期区间/代码集合下推过滤；写入前统一
# 数值 dtype，避免同一 dataset 内 arrow schema 冲突。数据集只是逐股缓存的
# **派生索引**，不新增数据来源：meta 记录每个 code 的文件签名与
# ``base_factor``/``adj_base``，任何逐股缓存变化（重拉/复权基准变化）都会
# 让数据集失效并按 ADR-011 的同一套规则重建，复权口径不回退。
# --------------------------------------------------------------------------- #

DATASET_VERSION = 3
"""分区数据集布局版本；布局或 meta 语义变化时递增，旧数据集自动失效重建。

v2：复用门禁不再看 ``built_day``/``fetched_at==today``，改为按 ``end_eff``
与逐 code ``end_confirmed``（缓存有 bar，或落定后确认停牌）判定。

v3：逐 code 校验缓存起点是否覆盖请求 ``start_eff``；起点更晚的代码记
``short_history`` 缺口（补抓验证）或在 meta 里带 ``short_history`` 标记（已核实
行情确实从更晚开始），不再静默把短窗口当完整横截面。旧数据集没有这些字段，
按版本失效重建一次。
"""

_DATASET_LOCK = threading.RLock()

TOLERATED_GAPS = ("no_rows_in_window", "empty")
"""重拉也修不好的缺口：该 code 在请求区间内根本没有行（退市早于窗口/代码不存在）。

这类缺口只要求逐股缓存未被改动就不再重建，否则每次横截面扫描都会白重建一次。
``no_rows_in_window`` 仅在缓存已按本次 ``end_eff`` 拉过时才会被记录（缓存自证覆盖），
「旧缓存 + 窗口整个后移」记 ``stale_end`` 走一次补抓。
"""

UNFETCHABLE_GAP = "unfetchable"
"""补抓也拿不到数据的缺口（退市日早于请求 start、代码不存在、无缓存文件）。

``load_daily`` 在拿到空行情时会在写 meta 之前抛 ``TushareError``，逐股缓存的
``fetched_at``/``end`` 永远不会前进；若不记为已知缺口，这类 code 会让数据集对
整个股票池永久不可用（每次扫描都重建 + 退回逐股拼接）。记录时带 ``attempted_at``
与（若有缓存）文件签名：当天不再重拉，缓存被改写或跨日即重试。
"""

SHORT_HISTORY_GAP = "short_history"
"""缓存起点晚于请求 ``start_eff`` 的缺口：数据集不再静默当完整窗口。

逐股缓存的最小 ``trade_date`` 比请求起点晚时，窗口切片只留下「后半段」——
旧实现照常入集，横截面看起来完整、实际每只股票都少了历史。现在：
缓存当天没有按 ``<= start_eff`` 请求验证过 → 记 ``short_history`` 缺口并排除，
``scan_daily`` 按请求起点补抓一次；补抓后仍晚（新股/停牌/退市）→ 入集但带
``short_history`` 标记，覆盖度显示为 ``degraded``（显式降级）。
"""

USABLE_GAPS = (*TOLERATED_GAPS, "stale_end", UNFETCHABLE_GAP, SHORT_HISTORY_GAP)
"""容许数据集「可用」的缺口。

``stale_end``（缓存最后 bar 早于 ``end_eff``）单独处理：它进 ``excluded`` 让数据集
仍然可用（不再两次重建），但不抑制逐股重拉——横截面扫描会针对它调一次
``load_daily``，重拉后 ``meta.end`` 覆盖到 ``end_eff``，该股自动转为「入集但
``stale_end``」（停牌/退市股在 ADR-007 语义下历史行照常入集）。补抓失败时转
``unfetchable``，当天的后续扫描不再重拉、也不再整池重建。

``short_history`` 同样进 ``USABLE_GAPS``（数据集可用），但**不**算 known gap：
``scan_daily`` 会把它交给 ``load_daily`` 按请求起点补抓一次，验证是不是新股/
停牌导致的真实短历史。
"""

UNFETCHABLE_TRANSIENT = "transient"
UNFETCHABLE_PERMANENT = "permanent"
"""``unfetchable`` 缺口的失败性质。

- ``transient``：网络抖动/限流/临时 5xx 等，补抓一次失败不代表没有数据；
  同一交易日内过了 TTL 就允许重试（避免盘中一次抖动把股票锁死一整天）。
- ``permanent``：无行情数据/无权限/代码不存在/已退市，重拉也修不好；
  当天不再请求；跨日 ``_carry_unfetchable`` 不再携带该记录，重建后重新尝试。

旧版 meta 只有日期形式的 ``attempted_at``、没有 ``failure_kind``：按
``permanent`` 处理，保持「当天不重复请求」的既有语义。
"""

UNFETCHABLE_TTL_ENV = "ASTOCK_UNFETCHABLE_TTL_SECONDS"
DEFAULT_UNFETCHABLE_TTL_SECONDS = 1800.0
"""瞬时失败的默认 TTL（秒）：30 分钟内不重试，过期后同一交易日内允许再补抓一次。"""

DAILY_SETTLE_ENV = "ASTOCK_DAILY_SETTLE_TIME"
DEFAULT_DAILY_SETTLE_TIME = "16:40"
"""日线数据「落定」时刻：晚于该时刻的补抓才被视为已包含当日收盘 bar。

盘中（如 15:05）补抓时请求的 ``end`` 已经是当天，但数据源尚未产出当日 bar；
若只看 ``meta.end >= end_eff`` 会把这种「请求覆盖、数据未到」的缓存误判为完整。
落定时刻与调度器 close 时段对齐（``ASTOCK_RECOMMEND_TIME``，默认 16:40），
可用 ``ASTOCK_DAILY_SETTLE_TIME`` 覆盖。早于该时刻的补抓不写入内存缓存，
避免 15:05 的不完整结果在 16:00 被同一 ``(code, adj, start-end)`` 命中。
"""

SCAN_THREADS_ENV = "ASTOCK_SCAN_USE_THREADS"
"""分区数据集扫描的线程策略：``auto``（默认）/``serial``/``threads``。

``auto`` 解析为串行：727 个分区文件时 pyarrow 默认多线程受 GIL/IO 争用影响，
实测 34s，串行 1.7s（见 :func:`_scan_dataset`）。需要多线程时可显式设
``ASTOCK_SCAN_USE_THREADS=threads``。
"""


def _dataset_root(adj: str | None) -> Path:
    return DAILY_DIR / "_dataset" / f"adj={_adj_key(adj)}"


def _dataset_meta_path(adj: str | None) -> Path:
    return _dataset_root(adj) / "_meta.json"


def _file_signature(path: Path) -> dict[str, int] | None:
    """逐股缓存文件的轻量签名；文件不存在返回 ``None``。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    return {"mtime_ns": int(stat.st_mtime_ns), "size": int(stat.st_size)}


def _iter_cache_codes(adj: str | None) -> list[str]:
    """从逐股缓存文件名反推证券代码（旧缓存迁移的发现入口）。"""
    tail = f"_{_cache_suffix(adj)}.parquet"
    codes = []
    for path in DAILY_DIR.glob(f"*{tail}"):
        codes.append(path.name[: -len(tail)].replace("_", "."))
    return sorted(set(codes))


def _normalize_codes(codes: Iterable[str] | str | None) -> list[str]:
    if codes is None:
        return []
    if isinstance(codes, str):
        codes = [codes]
    out: list[str] = []
    for code in codes:
        text = str(code).strip().upper()
        if text and text not in out:
            out.append(text)
    return out


def _now() -> pd.Timestamp:
    """本地当前时间；日期跟随 :func:`_today`，时分秒取墙钟。

    日期取 ``_today()`` 是为了让测试/回放固定「今天」时，``attempted_at``、
    ``fetched_at_ts`` 与 TTL 判定仍落在同一个「今天」；时分秒必须真实，否则
    无法表达「同一天内过了 TTL」或「收盘后数据已落定」。测试可直接 patch
    本函数固定时刻。
    """
    wall = pd.Timestamp.now()
    return _today().normalize() + (wall - wall.normalize())


def _attempted_at_now() -> str:
    """完整补抓时间戳（ISO 秒级，含日期+时分秒），写入 ``unfetchable`` 记录。"""
    return _now().isoformat(timespec="seconds")


def _parse_timestamp(value: Any) -> pd.Timestamp | None:
    """宽松解析 meta 里的时间戳；兼容旧版纯日期 ``attempted_at``。"""
    if value is None or value == "":
        return None
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(stamp):
        return None
    return stamp.tz_localize(None) if stamp.tz is not None else stamp


def _daily_settle_clock() -> tuple[int, int]:
    """日线落定时刻（时, 分）：``ASTOCK_DAILY_SETTLE_TIME`` → 调度 close 时刻 → 16:40。"""
    raw = (
        os.environ.get(DAILY_SETTLE_ENV)
        or os.environ.get("ASTOCK_RECOMMEND_TIME")
        or DEFAULT_DAILY_SETTLE_TIME
    )
    try:
        hour_text, minute_text = str(raw).strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (TypeError, ValueError):
        hour, minute = 16, 40
    return min(max(hour, 0), 23), min(max(minute, 0), 59)


def _daily_settle_at(day: Any) -> pd.Timestamp:
    """某个交易日的日线落定时刻（本地时区、与 :func:`_now` 同口径）。"""
    hour, minute = _daily_settle_clock()
    return pd.Timestamp(day).normalize() + pd.Timedelta(hours=hour, minutes=minute)


def _is_calendar_unavailable(exc: TushareError) -> bool:
    """日历不可用（无 token / 代理返回空）时允许调用方用已完成交易日兜底。"""
    text = str(exc)
    return "未配置 TUSHARE_TOKEN" in text or "trade_cal 返回为空" in text


def _last_open_or(end: Any, fallback: pd.Timestamp) -> pd.Timestamp:
    """``last_open_date`` 的容错版本：日历不可用时返回 ``fallback``。

    测试与无 token 环境不应为了判定缓存是否可用而触发全局 Tushare 客户端；
    真实环境仍优先使用交易日历。
    """
    try:
        return pd.Timestamp(last_open_date(end) or fallback).normalize()
    except (TushareError, AssertionError) as exc:
        if isinstance(exc, TushareError) and not _is_calendar_unavailable(exc):
            raise
        return pd.Timestamp(fallback).normalize()


def _effective_end(end: Any) -> pd.Timestamp:
    """本次请求的有效截止交易日（数据集与逐股缓存共用同一口径）。

    - 先落到 ``last_open_date(end)``（周末/节假日回退到最近开市日）；
    - 仅当请求 ``end`` 是今天或未来时，才夹到 ``last_completed_trade_date``：
      盘前/周末/节假日把「今天」当结束日会逼着缓存补抓一个尚未收盘的交易日，
      而缓存其实已经覆盖最近完成日（2026-11-30 盘前 profile：76s → 预期 ~4s）。
    - 显式历史区间（``end < today``）不受影响：回放/研究必须能按原区间取数。
    """
    end_ts = pd.Timestamp(end).normalize()
    try:
        end_eff = pd.Timestamp(last_open_date(end_ts) or end_ts).normalize()
    except (TushareError, AssertionError) as exc:
        # 测试/无日历环境不应为了日历去碰全局客户端；用已完成的交易日兜底，
        # 仍保留周末/节假日落到最近已完成交易日的行为。
        if isinstance(exc, TushareError) and not _is_calendar_unavailable(exc):
            raise
        try:
            completed = last_completed_trade_date(_now())
        except TushareError as inner:
            if not _is_calendar_unavailable(inner):
                raise
            completed = None
        if completed is None:
            return end_ts
        return min(end_ts, pd.Timestamp(completed).normalize())
    if end_ts < _today().normalize():
        return end_eff
    try:
        completed = last_completed_trade_date(_now())
    except TushareError as exc:
        if not _is_calendar_unavailable(exc):
            raise
        completed = None
    if completed is None:
        try:
            completed = last_open_date(_today())
        except TushareError as exc:
            if not _is_calendar_unavailable(exc):
                raise
            completed = None
    if completed is not None:
        completed = pd.Timestamp(completed).normalize()
        if end_eff > completed:
            end_eff = completed
    return end_eff


def _fetched_after_settle(meta: Mapping[str, Any], end_eff: Any) -> bool:
    """逐股缓存的补抓时刻是否晚于 ``end_eff`` 的落定时刻。

    优先用新版 ``fetched_at_ts``（ISO 秒级）；旧版 meta 只有日期形式的
    ``fetched_at``，只有日期严格晚于 ``end_eff`` 时才能证明「已收盘后抓过」，
    同日旧缓存按未落定处理（保守重拉一次，不猜时分秒）。
    """
    settle = _daily_settle_at(end_eff)
    stamp = _parse_timestamp(meta.get("fetched_at_ts"))
    if stamp is not None:
        return stamp >= settle
    fetched = _parse_timestamp(meta.get("fetched_at"))
    if fetched is None:
        return False
    return fetched.normalize() > pd.Timestamp(end_eff).normalize()


def _confirmation_day(meta: Mapping[str, Any]) -> pd.Timestamp | None:
    """缓存「落定后确认无 bar」的日期；旧版 meta 用 ``fetched_at`` 日期兜底。"""
    stamp = _parse_timestamp(meta.get("fetched_at_ts"))
    if stamp is not None:
        return stamp.normalize()
    fetched = _parse_timestamp(meta.get("fetched_at"))
    if fetched is not None:
        return fetched.normalize()
    return None


def _end_confirmed(meta: Mapping[str, Any], last_bar: Any, end_eff: Any) -> bool:
    """缓存是否已「确认覆盖」``end_eff``。

    - 缓存里有 ``end_eff`` 及之后的 bar：直接确认；
    - 末行早于 ``end_eff``：只有缓存确实是按 ``meta.end >= end_eff`` 请求、
      且补抓发生在 ``end_eff`` 落定之后，才能确认「该股当天就是没有 bar」
      （停牌/退市/未上市），否则只是数据还没到，必须重拉。
    - 落定后的「无 bar」确认只对确认日所在的最近开市日有效：数据源可能晚于
      落定时刻才发布 K 线，下一个开市日首次扫描必须复核一次。复核后仍无 bar
      时写入 ``end_checked_on``，该开市日后续扫描不再重复请求（停牌股不反复联网）。
      周末/节假日 ``_today`` 会前进但最近开市日不变，复核边界必须按
      ``last_open_date(_today())`` 计算，否则停牌股会在每个休市日各联网一次。
    """
    end_eff = pd.Timestamp(end_eff).normalize()
    if last_bar is not None and pd.Timestamp(last_bar).normalize() >= end_eff:
        return True
    requested_end = _parse_timestamp(meta.get("end"))
    if requested_end is None or requested_end.normalize() < end_eff:
        return False
    checked = _parse_timestamp(meta.get("end_checked_on"))
    # 只允许「当天已复核」走快速路径；跨日必须继续走 recheck_day。
    # 否则 D 收盘后写入的 end_checked_on=D 会让 D+1 盘前直接返回已确认，
    # 漏掉数据源迟到补发的 D K 线。
    if checked is not None and checked.normalize() >= _today().normalize():
        return True
    recheck_day = _last_open_or(_today(), _today())
    if checked is not None and checked.normalize() >= recheck_day:
        return True
    if not _fetched_after_settle(meta, end_eff):
        return False
    completed = last_completed_trade_date(_now())
    horizon = pd.Timestamp(completed).normalize() if completed is not None else _today().normalize()
    if end_eff >= horizon:
        confirmed = _confirmation_day(meta)
        return confirmed is not None and confirmed.normalize() >= recheck_day
    return True


def _unfetchable_ttl_seconds() -> float:
    """瞬时失败 TTL（秒）：``ASTOCK_UNFETCHABLE_TTL_SECONDS``，非法值回落默认。"""
    raw = os.environ.get(UNFETCHABLE_TTL_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_UNFETCHABLE_TTL_SECONDS
    try:
        value = float(str(raw).strip())
    except ValueError:
        return DEFAULT_UNFETCHABLE_TTL_SECONDS
    if not np.isfinite(value):
        return DEFAULT_UNFETCHABLE_TTL_SECONDS
    return max(0.0, float(value))


_PERMANENT_FAILURE_MARKERS = (
    "无行情数据",
    "无权限",
    "权限",
    "不存在",
    "未上市",
    "退市",
    "积分",
    "no data",
    "no rows",
    "not found",
    "not exist",
    "invalid",
    "unknown ts_code",
    "permission",
)
_TRANSIENT_FAILURE_MARKERS = (
    "timeout",
    "timed out",
    "connection",
    "network",
    "temporary",
    "temporarily",
    "http 5",
    "502",
    "503",
    "504",
    "429",
    "reset",
    "broken pipe",
    "too many requests",
    "频率",
    "限流",
    "超时",
    "网络",
    "稍后",
    "retry",
    "busy",
    "unavailable",
)


def _classify_unfetchable(error: Any) -> str:
    """把补抓失败文本分类成 ``transient``/``permanent``。

    判定顺序：先认「永久」关键词（无行情/无权限/不存在/退市），再认瞬时关键词。
    顺序不能反：``TushareError("当前 token 无权限（HTTP 403）")`` 同时含
    ``http`` 与 ``权限``，按瞬时处理会每小时白打一次权限接口。
    空错误（调用方只给了代码、没有异常详情）沿用旧语义按 ``permanent``；
    其余未知异常默认 ``transient``——宁可过 TTL 再试一次，也不把一次抖动
    当成永久失败。
    """
    text = str(error or "").strip().lower()
    if not text:
        return UNFETCHABLE_PERMANENT
    if any(marker in text for marker in _PERMANENT_FAILURE_MARKERS):
        return UNFETCHABLE_PERMANENT
    if any(marker in text for marker in _TRANSIENT_FAILURE_MARKERS):
        return UNFETCHABLE_TRANSIENT
    return UNFETCHABLE_TRANSIENT


def _unfetchable_retry_after(attempted_at: Any, kind: str, ttl: float | None = None) -> str | None:
    """瞬时缺口的下次可重试时刻；永久缺口返回 ``None``。"""
    if kind != UNFETCHABLE_TRANSIENT:
        return None
    attempted = _parse_timestamp(attempted_at)
    if attempted is None:
        return None
    seconds = _unfetchable_ttl_seconds() if ttl is None else max(0.0, float(ttl))
    return (attempted + pd.Timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _unfetchable_entries(unfetchable: Any) -> dict[str, Any]:
    """把 ``unfetchable`` 参数归一化成 ``{code: 详情}``。

    兼容三种调用形态：``None``、代码可迭代（旧接口）、``{code: 错误文本}`` 或
    ``{code: 记录 dict}``（``scan_daily`` 需要区分本次失败与携带的旧记录）。
    """
    if unfetchable is None:
        return {}
    if isinstance(unfetchable, Mapping):
        out: dict[str, Any] = {}
        for code, detail in unfetchable.items():
            names = _normalize_codes((str(code),))
            if names:
                out[names[0]] = detail
        return out
    return dict.fromkeys(_normalize_codes(unfetchable), "")


def _unfetchable_record(detail: Any, signature: dict[str, int] | None) -> dict[str, Any]:
    """构造一条 ``unfetchable`` 缺口记录（完整 attempted_at + 分类 + TTL + 签名）。"""
    if isinstance(detail, Mapping):
        error = str(detail.get("last_error") or detail.get("error") or "")
        attempted_at = str(detail.get("attempted_at") or _attempted_at_now())
        kind = str(detail.get("failure_kind") or _classify_unfetchable(error))
        if kind not in (UNFETCHABLE_TRANSIENT, UNFETCHABLE_PERMANENT):
            kind = _classify_unfetchable(error)
    else:
        error = str(detail or "")
        attempted_at = _attempted_at_now()
        kind = _classify_unfetchable(error)
    ttl = _unfetchable_ttl_seconds()
    record: dict[str, Any] = {
        **(signature or {"mtime_ns": None, "size": None}),
        "reason": UNFETCHABLE_GAP,
        "attempted_at": attempted_at,
        "failure_kind": kind,
        "ttl_seconds": ttl,
        "retry_after": _unfetchable_retry_after(attempted_at, kind, ttl),
        "last_error": error[:200] or None,
    }
    if isinstance(detail, Mapping):
        # 短历史补抓失败时把缺口上下文（缓存起点/请求起点/缺口天数）一并带进
        # unfetchable 记录：当天后续扫描不再重拉，覆盖度仍能说清「为什么短」，
        # 而不是退化成笼统的「扫描无数据或未加载到日线」。
        for key in ("cache_start", "requested_start", "gap_days"):
            value = detail.get(key)
            if value is not None:
                record[key] = value
    return record


def _trading_gap_days(start: pd.Timestamp, cache_start: pd.Timestamp) -> int:
    """请求起点到缓存起点之间缺了几个工作日（诊断用，不含缓存起点当天）。"""
    return len(pd.bdate_range(start, cache_start, inclusive="left"))


def _short_history_records(meta: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """从数据集 meta 提取 ``short_history`` 诊断（不读 parquet、不联网）。

    - ``codes`` 里带 ``short_history`` 的记录：当天已按请求起点补抓验证过，行情
      确实从更晚日期开始（新股/停牌/退市）→ ``status="degraded"``；
    - ``excluded`` 里 ``reason=short_history`` 的记录：缓存起点晚于请求起点且当天
      还没按请求起点验证过 → ``status="pending"``，等 ``scan_daily`` 补抓；
    - ``excluded`` 里带 ``cache_start`` 的 ``unfetchable`` 记录：短历史补抓失败 →
      ``status="dropped"``，保留失败原因，当天二次扫描不再重拉但覆盖度仍可见。
    """
    records: dict[str, dict[str, Any]] = {}
    data = meta or {}
    requested_start = data.get("requested_start")
    for code, record in (data.get("codes") or {}).items():
        if not record.get("short_history"):
            continue
        records[str(code)] = {
            "code": str(code),
            "cache_start": record.get("cache_start"),
            "requested_start": record.get("requested_start") or requested_start,
            "gap_days": record.get("gap_days"),
            "status": "degraded",
        }
    for code, record in (data.get("excluded") or {}).items():
        reason = record.get("reason")
        if reason == SHORT_HISTORY_GAP:
            records.setdefault(
                str(code),
                {
                    "code": str(code),
                    "cache_start": record.get("cache_start"),
                    "requested_start": record.get("requested_start") or requested_start,
                    "gap_days": record.get("gap_days"),
                    "status": "pending",
                },
            )
        elif reason == UNFETCHABLE_GAP and record.get("cache_start") is not None:
            records.setdefault(
                str(code),
                {
                    "code": str(code),
                    "cache_start": record.get("cache_start"),
                    "requested_start": record.get("requested_start") or requested_start,
                    "gap_days": record.get("gap_days"),
                    "status": "dropped",
                    "reason": record.get("last_error"),
                },
            )
    return records


def _short_history_applies(record: Mapping[str, Any], start_eff: pd.Timestamp | None) -> bool:
    """诊断是否仍适用于本次请求窗口（窗口变晚时不能报假短历史）。"""
    if start_eff is None:
        return True
    cache_start = record.get("cache_start")
    if not cache_start:
        return True
    try:
        return pd.Timestamp(str(cache_start)).normalize() > pd.Timestamp(start_eff).normalize()
    except (TypeError, ValueError):
        return True


def _scan_thread_mode() -> str:
    """解析 ``ASTOCK_SCAN_USE_THREADS``：``auto``/``serial`` → 串行，``threads`` → 多线程。"""
    raw = str(os.environ.get(SCAN_THREADS_ENV) or "auto").strip().lower()
    aliases = {
        "": "auto",
        "auto": "auto",
        "serial": "serial",
        "0": "serial",
        "false": "serial",
        "no": "serial",
        "off": "serial",
        "threads": "threads",
        "threaded": "threads",
        "1": "threads",
        "true": "threads",
        "yes": "threads",
        "on": "threads",
    }
    return aliases.get(raw, "auto")


def _scan_use_threads() -> bool:
    """当前扫描是否使用 pyarrow 多线程；默认（auto/serial）保持串行。"""
    return _scan_thread_mode() == "threads"


def _order_daily_columns(df: pd.DataFrame) -> pd.DataFrame:
    """按 ``load_daily`` 的列序重排，保证面板帧与逐股读取可逐列对比。"""
    head = [c for c in RAW_COLS if c in df.columns]
    raw = [c for c in df.columns if c.startswith("raw_")]
    tail = [c for c in df.columns if c not in head and c not in raw]
    return df[head + raw + tail]


def _write_dataset_partitions(df: pd.DataFrame, build_dir: Path) -> int:
    """按 ``trade_date`` 写 hive 分区；分区列不落文件（避免与分区名重复）。

    单次 ``pds.write_dataset`` 比逐分区 ``DataFrame.to_parquet`` 快一个量级：
    后者每个文件都要走一遍 pandas→arrow 转换与 writer 初始化，700+ 个分区时
    写盘本身就是几十秒。原子性由 meta 保证——build 目录名唯一，meta 只在写
    完后原子替换，读者不会看到一个半成品 build。
    """
    dates = pd.to_datetime(df["trade_date"]).dt.strftime("%Y%m%d")
    table = pa.Table.from_pandas(df.drop(columns=["trade_date"]), preserve_index=False)
    table = table.append_column("trade_date", pa.array(dates.to_numpy(), type=pa.string()))
    pds.write_dataset(
        table,
        str(build_dir),
        format="parquet",
        partitioning=["trade_date"],
        partitioning_flavor="hive",
        existing_data_behavior="overwrite_or_ignore",
    )
    return len(list(build_dir.glob("trade_date=*")))


def _cleanup_dataset_builds(root: Path, keep: str) -> None:
    """保留当前 build 与上一代（旧目录被 Windows 句柄占用时留到下次清理）。

    上一代必须留着：``jobs`` 是独立进程，另一进程可能刚读到旧 meta 指向的目录，
    若这里立刻删掉，它的 ``pds.dataset`` 就会抛 ``FileNotFoundError``（CACHE-01
    读侧容错）。build id 以日期开头，按名称倒序即为新旧顺序。
    """
    kept = {f"build={keep}"}
    for old in sorted(root.glob("build=*"), key=lambda path: path.name, reverse=True):
        if old.name in kept:
            continue
        if len(kept) < 2:
            kept.add(old.name)
            continue
        shutil.rmtree(old, ignore_errors=True)


def _read_dataset_meta(adj: str | None) -> dict:
    return _read_meta(_dataset_meta_path(adj))


def _read_meta(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # 元数据缺失/非 JSON 时返回空 dict
        return {}


def _clean_adj_factors(fct: pd.DataFrame | None, *, ts_code: str, source: str) -> pd.DataFrame:
    """校验并归一化复权因子（ADR-008 D1）。

    空表、缺列、NaN、inf、``<= 0`` 一律抛 :class:`DataContractError`；
    不 ffill/bfill、不填充 1.0、不回退 qfq——因子异常时宁可报错，也不给出错误口径。
    """
    if fct is None or fct.empty:
        raise DataContractError(
            "AdjFactor",
            f"{ts_code} adj_factor 复权因子为空（{source}）",
            invalid=["adj_factor"],
        )
    missing = [c for c in ("trade_date", "adj_factor") if c not in fct.columns]
    if missing:
        raise DataContractError(
            "AdjFactor",
            f"{ts_code} 复权因子缺少列 {missing}（{source}）；实际列: {list(fct.columns)}",
            missing=missing,
        )
    out = fct[["trade_date", "adj_factor"]].copy()
    out["trade_date"] = pd.to_datetime(out["trade_date"])
    out["adj_factor"] = pd.to_numeric(out["adj_factor"], errors="coerce")
    bad = out["adj_factor"].isna() | ~np.isfinite(out["adj_factor"]) | (out["adj_factor"] <= 0)
    if bad.any():
        sample = [
            {"trade_date": str(pd.Timestamp(r["trade_date"]).date()), "adj_factor": r["adj_factor"]}
            for r in out.loc[bad].head(3).to_dict("records")
        ]
        raise DataContractError(
            "AdjFactor",
            f"{ts_code} 复权因子存在 {int(bad.sum())} 行非法值（缺失/NaN/inf/<=0，{source}）：{sample}",
            invalid=["adj_factor"],
        )
    return out.drop_duplicates("trade_date").sort_values("trade_date").reset_index(drop=True)


def _query_adj_history(client: TushareClient, ts_code: str, end: str) -> pd.DataFrame:
    """拉取自 ``ADJ_HISTORY_START`` 起的全部 adj_factor（ADR-008 D1）。

    单次 ``query`` 会被服务端行数上限截断：实测 000001.SZ 从 19900101 起
    单次查询只返回 6000 行（最早 20020304），而该股票 19910403 就上市；
    换成 ``query_all`` 分页后为 8692 行、最早 19910403。截断落在最早一端时
    hfq 基准会静默取错，因此这里优先分页，并把覆盖校验交给调用方。
    """
    params = {"ts_code": ts_code, "start_date": ADJ_HISTORY_START, "end_date": end}
    query_all = getattr(client, "query_all", None)
    if callable(query_all):
        df = query_all("adj_factor", **params)
        if isinstance(df, pd.DataFrame):
            return df
    return client.query("adj_factor", **params)


def _check_factor_coverage(fct: pd.DataFrame, raw: pd.DataFrame, adj: str, *, ts_code: str) -> None:
    """因子表必须覆盖行情区间两端（ADR-008 D1）。

    服务端对单次查询有行数上限，截断若落在最早一段，``_adj_base`` 会拿到
    错误的"最早因子"且全序列整体缩放错误、没有任何异常——这里显式报错。
    """
    first_raw = pd.Timestamp(raw["trade_date"].min())
    last_raw = pd.Timestamp(raw["trade_date"].max())
    first_fct = pd.Timestamp(fct["trade_date"].min())
    last_fct = pd.Timestamp(fct["trade_date"].max())
    if adj == "hfq" and first_fct > first_raw:
        raise DataContractError(
            "AdjFactor",
            f"{ts_code} 复权因子最早 {first_fct:%Y-%m-%d} 晚于行情最早 "
            f"{first_raw:%Y-%m-%d}（{adj}）：因子历史疑似被截断，"
            "hfq 基准必须是该证券最早可用交易日的因子",
            invalid=["adj_factor"],
        )
    if adj == "qfq" and last_fct < last_raw:
        raise DataContractError(
            "AdjFactor",
            f"{ts_code} 复权因子最新 {last_fct:%Y-%m-%d} 早于行情最新 {last_raw:%Y-%m-%d}（{adj}）：因子历史疑似被截断",
            invalid=["adj_factor"],
        )


def _adj_base(factors: pd.DataFrame, adj: str) -> tuple[float, pd.Timestamp]:
    """复权基准因子与基准日（ADR-008 D1）。

    - ``qfq``：区间最新复权因子为基准（等价于最新收盘价）；
    - ``hfq``：该证券**最早可用交易日**的因子为基准，令其为 1.0；
      不得把最新因子当 1.0（那是 qfq），也不得假设最早因子恰好等于 1.0
      （供应商会回溯调整整条因子序列）。
    """
    row = factors.iloc[-1] if adj == "qfq" else factors.iloc[0]
    return float(row["adj_factor"]), pd.Timestamp(row["trade_date"])


def _adjustment_meta(adj: str | None, base_factor: float | None, base_date: Any) -> dict[str, Any]:
    """复权标注（ADR-008 D1）：``adj``/``adj_base``/``base_factor``/``adj_source``。"""
    return {
        "adj": adj or "none",
        "adj_base": (None if base_date is None else pd.Timestamp(base_date).strftime("%Y-%m-%d")),
        "base_factor": None if base_factor is None else float(base_factor),
        "adj_source": "daily",
    }


def _cache_base_valid(meta: dict, cached: pd.DataFrame, adj: str | None, end_eff: Any = None) -> bool:
    """缓存 meta 的 ``base_factor`` 与缓存数据不一致时视为失效（ADR-008 §5）。

    只做可自证的内部一致性检查，不联网：

    - 任何复权口径都必须带 ``adj_base``：旧版 meta 缺它说明基准口径不可考
      （历史 qfq 缓存曾以"缓存末行因子"为基准、hfq 曾以 1.0 为基准），
      一律失效重拉，避免命中缓存后返回 ``adj_base=None`` 的标注；
    - qfq：基准必须等于缓存中 ``trade_date <= end_eff`` 的最后一行因子。
      ``_fetch_daily`` 用请求 ``end`` 的最新因子做基准，若命中缓存时改用
      缓存末行（可能更晚）的因子，同一个请求会随缓存状态漂移；
    - hfq：缓存必须覆盖基准日且该日因子等于 ``base_factor``。缓存按请求区间
      切片，通常不含上市首日，无法自证时按失效处理（CACHE-01：基准不可证即失效）。
    """
    if not adj:
        return True
    stored = meta.get("base_factor")
    try:
        stored = float(stored)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if not np.isfinite(stored) or stored <= 0:
        return False
    if not meta.get("adj_base"):
        return False
    if "adj_factor" not in cached.columns or cached.empty:
        return False
    ordered = cached.sort_values("trade_date").reset_index(drop=True)
    horizon = pd.Timestamp(end_eff) if end_eff is not None else ordered["trade_date"].max()
    if adj == "qfq":
        window = ordered[ordered["trade_date"] <= horizon]
        if window.empty:
            return False
        return bool(np.isclose(float(window["adj_factor"].iloc[-1]), stored))
    row = ordered[ordered["trade_date"] == pd.Timestamp(meta["adj_base"])]
    if row.empty:
        return False  # 基准日不在缓存窗口内，无法自证 → 失效重拉
    return bool(np.isclose(float(row["adj_factor"].iloc[0]), stored))


def _fetch_daily(
    client: TushareClient,
    ts_code: str,
    start: str,
    end: str,
    adj: str | None,
) -> pd.DataFrame:
    raw = client.query("daily", ts_code=ts_code, start_date=start, end_date=end)
    if raw.empty:
        return pd.DataFrame()
    # 供应商列漂移（缺 ts_code/trade_date/OHLC/vol/amount）在这里显式报错，
    # 不再让 KeyError 被上层 except 吞成"没有行情"（评审 D18）。
    raw = validate_bars(raw, source=f"{ts_code} daily")
    raw = raw.sort_values("trade_date").reset_index(drop=True)

    adjust_meta = _adjustment_meta(adj, None, None)
    if adj:
        # 因子必须取全历史：hfq 的基准是"最早可用交易日"，不能用请求区间首日。
        # 用分页 query_all 拉取，并校验因子表两端覆盖行情（服务端截断会让
        # hfq 基准静默取错）。
        fct = _clean_adj_factors(
            _query_adj_history(client, ts_code, end),
            ts_code=ts_code,
            source=f"{adj} 日线复权因子",
        )
        _check_factor_coverage(fct, raw, adj, ts_code=ts_code)
        merged = raw.merge(fct, on="trade_date", how="left")
        missing = merged["adj_factor"].isna()
        if missing.any():
            dates = merged.loc[missing, "trade_date"].head(3).dt.strftime("%Y-%m-%d").tolist()
            raise DataContractError(
                "AdjFactor",
                f"{ts_code} 以下交易日缺少 adj_factor（{adj}）：{dates}；禁止用 1.0 填充或回退 qfq",
                invalid=["adj_factor"],
            )
        # 保留原始价：涨跌停/ST/新股规则必须用交易所原始价判断
        for col in PRICE_COLS:
            if col in merged.columns:
                merged[f"raw_{col}"] = merged[col].astype(float)
        # 口径基准（ADR-008 D1）：
        # - qfq：以最新复权因子为基准（可能对应今天，即使今天日线尚未更新）
        # - hfq：以该证券最早可用交易日的因子为基准并令其为 1.0，
        #   价格 = raw * adj_factor / base_factor；不得把最新因子当 1.0（那是 qfq），
        #   也不得全市场共用一个基准日。
        base_factor, base_date = _adj_base(fct, adj)
        ratio = merged["adj_factor"] / base_factor
        for col in PRICE_COLS:
            if col in merged.columns:
                merged[col] = merged[col].astype(float) * ratio
        merged["change"] = merged["close"] - merged["pre_close"]
        merged["pct_chg"] = merged["close"] / merged["pre_close"].replace(0, np.nan) * 100 - 100
        raw = merged
        adjust_meta = _adjustment_meta(adj, base_factor, base_date)

    keep = [c for c in RAW_COLS if c in raw.columns]
    keep += [f"raw_{c}" for c in PRICE_COLS if f"raw_{c}" in raw.columns]
    if adj and "adj_factor" in raw.columns:
        keep.append("adj_factor")
    out = validate_bars(
        raw[keep].reset_index(drop=True),
        require_adj=bool(adj),
        source=f"{ts_code} daily",
    )
    out.attrs["adjustment"] = adjust_meta
    return out


def load_daily(
    ts_code: str,
    start: str | None = None,
    end: str | None = None,
    adj: str | None = "qfq",
    refresh: bool = False,
    client: TushareClient | None = None,
    allow_degraded: bool = True,
) -> pd.DataFrame:
    """加载日线，默认前复权。

    - ``adj="qfq"``（默认）：以最新复权因子为基准做前复权；
    - ``adj="hfq"``：标准后复权，以该证券最早可用交易日的因子为基准（令其为 1.0）；
      因子=raw*adj_factor/base_factor，最早交易日价格与 raw 相同但量级可跨区间比较；
    - ``adj=None``：不复权（原始成交价），涨跌停/成交异常判断用。
    - 复权因子的 metadata 写在 ``df.attrs["adjustment"]``（adj/adj_base/adj_source）。
    - 本地 parquet 缓存，按代码/复权方式分文件
    - 缓存覆盖请求区间、复权基准自证、且已确认 ``end_eff`` 时直接复用；
      不再要求「今天抓过」——跨日盘前/周末/节假日不该为同一份已完成数据重复联网
    - 只有「请求了今天/未来」才把 ``end_eff`` 夹到最近已完成交易日
    - 返回按 trade_date 升序、DatetimeIndex 之外的普通列
    - ``allow_degraded=False`` 时网络失败不回退旧缓存（数据集扫描/PIT 必须显式失败）
    """
    ts_code = ts_code.strip().upper()
    if not ts_code:
        return pd.DataFrame()
    adj = _normalize_adj(adj)

    end = end or _fmt(_today())
    start = start or DEFAULT_START
    end_eff = _effective_end(end)
    start_eff = pd.Timestamp(start)

    # 当前最近完成日的「无 bar 确认」只对确认当天有效；内存缓存必须按天失效，
    # 否则次日盘前会直接命中昨天 17:00 记住的结果，绕过磁盘复核。
    # 显式 client（测试/注入）不应触发全局交易日历；交易日历只在默认生产路径加载。
    completed = last_completed_trade_date(_now()) if client is None else None
    horizon = pd.Timestamp(completed).normalize() if completed is not None else _today().normalize()
    mem_marker = _fmt(_today()) if end_eff >= horizon else ""
    mem_key = (ts_code, adj or "raw", f"{_fmt(start_eff)}-{_fmt(end_eff)}:{mem_marker}")
    if mem_key in _DAILY_MEM and not refresh:
        hit = _DAILY_MEM[mem_key]
        if not hit.attrs.get("degraded"):
            return hit.copy()

    client = client or get_client()
    path, meta_path = _cache_paths(ts_code, adj)
    meta = _read_meta(meta_path)
    cached: pd.DataFrame | None = None
    cache_ok = False

    if path.exists() and not refresh:
        try:
            cached = pd.read_parquet(path)
        except (OSError, ValueError):
            # 文件损坏/半写：当作无缓存重拉（不算契约问题）
            cached = None
        if cached is not None:
            # 旧缓存缺列/类型漂移必须显式报错，不再静默重拉掩盖问题（D18）
            cached = validate_bars(
                cached,
                require_adj=bool(adj),
                allow_empty=True,
                source=f"load_daily 缓存({ts_code})",
            )
        if cached is not None and not cached.empty:
            last_bar = pd.Timestamp(cached["trade_date"].max()).normalize()
            # 复用条件：覆盖请求起点 + 已确认 end_eff（有 bar，或落定后确认停牌）
            # + 复权基准自证。不再看 fetched_at==today：缓存没变就不该跨日重拉。
            covers = cached["trade_date"].min() <= start_eff and _end_confirmed(meta, last_bar, end_eff)
            # 缓存 meta 的 base_factor 与数据不一致即失效（ADR-008 §5），
            # 否则会把按旧基准计算的价格继续当作 qfq/hfq 返回。
            # qfq 还要按请求 end_eff 取基准行，避免命中缓存后基准随缓存窗口漂移。
            cache_ok = covers and _cache_base_valid(meta, cached, adj, end_eff=end_eff)

    # 旧缓存若已在落定后确认「end_eff 当天没有 bar」，本次重拉是对上一交易日
    # 缺口的复核：复核后仍无 bar 就记下 end_checked_on，当天不再反复联网。
    stale_no_bar = False
    if not cache_ok and cached is not None and not cached.empty:
        cached_last = pd.Timestamp(cached["trade_date"].max()).normalize()
        requested_end = _parse_timestamp(meta.get("end"))
        checked_before = _parse_timestamp(meta.get("end_checked_on"))
        stale_no_bar = (
            cached_last < end_eff
            and requested_end is not None
            and requested_end.normalize() >= end_eff
            and (_fetched_after_settle(meta, end_eff) or checked_before is not None)
        )

    fresh_meta: dict[str, Any] | None = None
    source_key = f"daily:{_adj_key(adj)}"
    if cache_ok and cached is not None:
        result = cached[(cached["trade_date"] >= start_eff) & (cached["trade_date"] <= pd.Timestamp(end))].copy()
        adjust_meta = _adjustment_meta(adj, meta.get("base_factor"), meta.get("adj_base"))
        _clear_degraded(source_key)
    else:
        # 网络类失败时的降级：返回最近一次成功落盘的缓存，并在 attrs/面板上显式标
        # degraded。契约类错误（DataContractError）不降级——宁可报错也不喂错口径。
        # 复权缓存必须能自证基准一致（CACHE-01），否则仍抛错。
        fallback_ok = (
            cached is not None
            and not cached.empty
            and (
                not adj
                or _cache_base_valid(
                    meta, cached, adj, end_eff=cached["trade_date"].max()
                )
            )
        )
        try:
            result = _fetch_daily(client, ts_code, _fmt(start_eff), _fmt(end_eff), adj)
            if result.empty:
                raise TushareError(
                    f"{ts_code} 无行情数据（区间 {_fmt(start_eff)}-{_fmt(end_eff)}）"
                )
        except TushareError as exc:
            if not allow_degraded or not fallback_ok or cached is None:
                raise
            result = cached[
                (cached["trade_date"] >= start_eff)
                & (cached["trade_date"] <= pd.Timestamp(end))
            ].copy()
            if result.empty:
                raise
            result = _mark_degraded(
                result,
                source=source_key,
                reason=f"Tushare 取数失败，降级为 {_fmt(cached['trade_date'].max())} 缓存：{exc}",
                as_of=cached["trade_date"].max(),
            )
            adjust_meta = _adjustment_meta(
                adj, meta.get("base_factor"), meta.get("adj_base")
            )
        else:
            _atomic_parquet(result, path)
            fresh = dict(result.attrs.get("adjustment") or {})
            adjust_meta = _adjustment_meta(adj, fresh.get("base_factor"), fresh.get("adj_base"))
            fresh_meta = {
                "ts_code": ts_code,
                "adj": adj,
                "base_factor": adjust_meta["base_factor"],
                "adj_base": adjust_meta["adj_base"],
                "adj_source": "daily",
                "start": _fmt(start_eff),
                "end": _fmt(end_eff),
                "rows": len(result),
                "fetched_at": _today().strftime("%Y-%m-%d"),
                # 秒级补抓时刻：区分「盘中请求了今天」与「收盘后确实没有当日 bar」。
                # 旧字段 fetched_at 的日期语义保持不变（ADR-011 向后兼容）。
                "fetched_at_ts": _now().isoformat(timespec="seconds"),
            }
            if stale_no_bar:
                result_last = pd.Timestamp(result["trade_date"].max()).normalize()
                completed = last_completed_trade_date(_now())
                horizon = (
                    pd.Timestamp(completed).normalize()
                    if completed is not None
                    else _today().normalize()
                )
                if result_last < end_eff and end_eff >= horizon:
                    # 复核仍无 bar：当天后续扫描视为已确认，不重复请求；下一交易日会再复核。
                    fresh_meta["end_checked_on"] = _today().strftime("%Y-%m-%d")
            _atomic_text(
                json.dumps(fresh_meta, ensure_ascii=False),
                meta_path,
            )
            _clear_degraded(source_key)

    result = result.sort_values("trade_date").drop_duplicates("trade_date").reset_index(drop=True)
    # 缓存与增量两条路径统一过契约：旧 parquet 缺列时显式报错，而不是返回残表。
    degraded_attrs = {
        key: value
        for key, value in result.attrs.items()
        if key in ("degraded", "degraded_reason", "cache_as_of")
    }
    result = validate_bars(
        result,
        require_adj=bool(adj),
        allow_empty=True,
        source=f"load_daily({ts_code})",
    )
    result.attrs.update(degraded_attrs)
    result.attrs["adjustment"] = adjust_meta
    # 只有「确认覆盖 end_eff」的结果才进内存缓存：15:05 抓到的「请求了今天、
    # 但当日 bar 还没出」的结果若被记住，16:00 同一 start-end 会直接命中旧内存，
    # 绕过上面的磁盘新鲜度判定。
    memory_ok = cache_ok or (
        fresh_meta is not None
        and _end_confirmed(
            fresh_meta,
            pd.Timestamp(result["trade_date"].max()) if not result.empty else None,
            end_eff,
        )
    )
    if memory_ok and not result.attrs.get("degraded"):
        _cache_put(_DAILY_MEM, mem_key, result)
    return result.copy()


def build_daily_dataset(
    codes: Iterable[str] | None = None,
    *,
    start: str | None = None,
    end: str | None = None,
    adj: str | None = "qfq",
    write: bool = True,
    unfetchable: Iterable[str] | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把逐股日线缓存重排成按 ``trade_date`` 分区的 Parquet dataset。

    旧缓存是逐 ``(code, adj)`` 一个文件，横截面研究只能逐股 ``load_daily`` 再
    ``concat``。本函数只读这些**已有的本地缓存**、不联网，按日期分区写出:

    ``DAILY_DIR/_dataset/adj=<adj>/build=<id>/trade_date=YYYYMMDD/part-000.parquet``

    写入 ``_meta.json``（原子替换）记录 ``build``/``end_eff``/逐 code 文件签名与
    ``base_factor``/``adj_base``。数据集是派生索引而非新数据源：逐股缓存一旦
    重拉（文件签名变化）或按请求 ``end_eff`` 无法自证 ``base_factor``（ADR-011），
    对应代码就被排除、数据集整体失效并按同一套契约重建。

    Args:
        codes: 要纳入的代码；``None`` 时从现有逐股缓存文件名反推（旧缓存迁移入口）。
        start: 数据集保留的最早日期（默认 ``DEFAULT_START``）。
        end: 请求截止日；实际按最近已收盘交易日 ``end_eff`` 切片。
        adj: ``qfq``/``hfq``/``None``（原始价），与逐股缓存口径一一对应。
        write: ``False`` 时只统计不落盘（预估行数/可纳入代码）。
        unfetchable: ``scan_daily`` 本次补抓失败、或当天已确认抓不到的代码。可以是
            代码可迭代，也可以是 ``{code: 错误文本或旧记录}``。每条缺口记录都写
            完整 ``attempted_at``（ISO 秒级）、``failure_kind``（transient/permanent）、
            ``ttl_seconds`` 与 ``retry_after``：瞬时失败过了 TTL 允许当天重试，
            永久失败当天不再请求。它们以 ``unfetchable`` 缺口记入 ``excluded``，
            不让整池退化；缓存被改写或跨日会重新尝试。

    Returns:
        含 ``build``（未写出为 ``None``）、``start``/``end``/``end_eff``、
        ``codes``（逐 code 签名与复权基准）、``rows``、``partition_files``、
        ``skipped``（未纳入原因，便于排查）的 dict。
    """
    adj = _normalize_adj(adj)
    start_eff = pd.Timestamp(start or DEFAULT_START).normalize()
    end_ts = pd.Timestamp(end or _fmt(_today())).normalize()
    end_eff = _effective_end(end_ts)
    today = _today().strftime("%Y-%m-%d")
    code_list = _normalize_codes(codes) if codes is not None else _iter_cache_codes(adj)
    failed = _unfetchable_entries(unfetchable)

    frames: list[pd.DataFrame] = []
    included: dict[str, dict[str, Any]] = {}
    skipped: dict[str, str] = {}
    excluded: dict[str, dict[str, Any]] = {}
    for code in code_list:
        path, meta_path = _cache_paths(code, adj)
        signature = _file_signature(path)
        if code in failed:
            # 补抓过且拿不到数据：记 unfetchable 缺口（带签名/attempted_at/分类/TTL 自证）。
            skipped[code] = UNFETCHABLE_GAP
            excluded[code] = _unfetchable_record(failed[code], signature)
            continue
        if signature is None:
            skipped[code] = "missing_cache"
            continue
        try:
            cached = pd.read_parquet(path)
            cached = validate_bars(
                cached,
                require_adj=bool(adj),
                allow_empty=True,
                source=f"build_daily_dataset({code})",
            )
        except DataContractError as exc:
            # 契约问题不静默吞掉：记入 skipped，调用方回退逐股 load_daily 时会显式报错。
            skipped[code] = f"contract:{str(exc)[:80]}"
            continue
        except (OSError, ValueError) as exc:
            skipped[code] = f"unreadable:{type(exc).__name__}"
            continue
        if cached.empty:
            skipped[code] = "empty"
            excluded[code] = {**signature, "reason": "empty", "fetched_at": None}
            continue
        meta = _read_meta(meta_path)
        # ADR-011：base_factor 与缓存数据不一致 / adj_base 不可考 → 不进入数据集。
        if not _cache_base_valid(meta, cached, adj, end_eff=end_eff):
            skipped[code] = "base_factor_invalid"
            continue
        window = cached[(cached["trade_date"] >= start_eff) & (cached["trade_date"] <= end_eff)]
        last_bar = pd.Timestamp(cached["trade_date"].max()).normalize()
        # 缓存是否已「确认覆盖 end_eff」：有当日 bar，或请求过 end_eff 且补抓发生在
        # 该日数据落定之后（停牌/退市/未上市）。不再用 fetched_at==today：跨日盘前
        # 复用同一份已落定缓存，不能因为「不是今天抓的」就整池重拉。
        end_confirmed = _end_confirmed(meta, last_bar, end_eff)
        if window.empty:
            # 「区间内没有行」只有在缓存确实确认覆盖 end_eff 时才算已知缺口（重拉
            # 也修不好）；缓存停在更早日期、或盘中抓的还没落定（15:05 请求今天），
            # 必须记 stale_end 让 scan_daily 补抓一次，否则会静默返回空帧。
            reason = "no_rows_in_window" if end_confirmed else "stale_end"
            skipped[code] = reason
            excluded[code] = {
                **signature,
                "reason": reason,
                "fetched_at": meta.get("fetched_at"),
                "last_bar": last_bar.strftime("%Y%m%d"),
                "end_confirmed": end_confirmed,
            }
            continue
        if last_bar < end_eff and not end_confirmed:
            # 缓存没确认覆盖 end_eff（例如昨日缓存、盘中未落定）：不拿旧数据冒充
            # 当日可用，记为 stale_end 让 scan 针对该 code 补抓一次。
            skipped[code] = "stale_end"
            excluded[code] = {
                **signature,
                "reason": "stale_end",
                "fetched_at": meta.get("fetched_at"),
                "last_bar": last_bar.strftime("%Y%m%d"),
                "end_confirmed": False,
            }
            continue
        # 缓存起点晚于请求起点：窗口只切到后半段，不能静默当成完整横截面。
        # 只有「当天已按 <= start_eff 的起点请求过」才算核实过（新股/停牌/退市），
        # 否则先排除、交给 scan_daily 按请求起点补抓一次。
        requested_start = pd.Timestamp(meta["start"]).normalize() if meta.get("start") else None
        cache_start = pd.Timestamp(cached["trade_date"].min()).normalize()
        short = bool(cache_start > start_eff)
        verified_start = bool(short and requested_start is not None and requested_start <= start_eff)
        if short and not verified_start:
            skipped[code] = SHORT_HISTORY_GAP
            excluded[code] = {
                **signature,
                "reason": SHORT_HISTORY_GAP,
                "cache_start": _fmt(cache_start),
                "requested_start": _fmt(start_eff),
                "gap_days": _trading_gap_days(start_eff, cache_start),
                "fetched_at": meta.get("fetched_at"),
                "last_bar": last_bar.strftime("%Y%m%d"),
            }
            continue
        frames.append(window)
        included[code] = {
            **signature,
            "rows": len(window),
            "base_factor": meta.get("base_factor"),
            "adj_base": meta.get("adj_base"),
            "fetched_at": meta.get("fetched_at"),
            "first_date": pd.Timestamp(window["trade_date"].min()).strftime("%Y%m%d"),
            "last_date": pd.Timestamp(window["trade_date"].max()).strftime("%Y%m%d"),
            "last_bar": last_bar.strftime("%Y%m%d"),
            "stale_end": bool(last_bar < end_eff),
            "end_confirmed": end_confirmed,
        }
        if short:
            # 当天已按请求起点验证过、行情确实从更晚开始：入集但显式降级。
            included[code].update(
                {
                    "short_history": True,
                    "cache_start": _fmt(cache_start),
                    "requested_start": _fmt(start_eff),
                    "gap_days": _trading_gap_days(start_eff, cache_start),
                }
            )

    summary: dict[str, Any] = {
        "version": DATASET_VERSION,
        "adj": _adj_key(adj),
        "build": None,
        "start": None,
        "end": None,
        "end_eff": _fmt(end_eff),
        "requested_start": _fmt(start_eff),
        "built_at": None,
        "built_day": today,
        "end_confirmed": bool(included),
        "codes": included,
        "excluded": excluded,
        "rows": 0,
        "partition_files": 0,
        "skipped": skipped,
        "root": str(_dataset_root(adj)),
    }
    if not frames:
        return summary

    work = pd.concat(frames, ignore_index=True)
    work["trade_date"] = pd.to_datetime(work["trade_date"]).dt.normalize()
    work["ts_code"] = work["ts_code"].astype(str)
    work = work.drop_duplicates(["ts_code", "trade_date"]).sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    # 同一个 dataset 里 arrow schema 必须一致：数值列统一 float64。
    for column in work.columns:
        if column not in ("ts_code", "trade_date"):
            work[column] = pd.to_numeric(work[column], errors="coerce").astype("float64")

    build_id = f"{_today():%Y%m%d}-{time.time_ns()}"
    summary.update(
        {
            "build": build_id,
            "start": work["trade_date"].min().strftime("%Y%m%d"),
            "end": work["trade_date"].max().strftime("%Y%m%d"),
            "built_at": pd.Timestamp.now().isoformat(timespec="seconds"),
            "rows": len(work),
            "partition_files": int(work["trade_date"].nunique()),
        }
    )
    if not write:
        return summary

    root = _dataset_root(adj)
    build_dir = root / f"build={build_id}"
    with _DATASET_LOCK:
        summary["partition_files"] = _write_dataset_partitions(work, build_dir)
        _atomic_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            _dataset_meta_path(adj),
        )
        _cleanup_dataset_builds(root, keep=build_id)
    return summary


def _dataset_usable(
    meta: dict,
    adj: str | None,
    codes: Iterable[str] | None,
    start_eff: pd.Timestamp,
    end_eff: pd.Timestamp,
) -> bool:
    """数据集能否原样服务本次请求（不读逐股 parquet，只查 meta + 文件签名）。

    判定与 ``load_daily`` 的 ``cache_ok`` 同源：数据集必须按同一 ``end_eff`` 构建、
    逐个 code 的缓存仍是构建时那一份（mtime/size 一致）、且该 code 已确认覆盖
    ``end_eff``（有 bar，或落定后确认停牌）；复权基准按请求 ``end_eff`` 自证过。
    不再要求「今天构建 / 今天抓过」——盘前、周末、节假日复用昨日已落定的数据集，
    只有出现新交易日（``end_eff`` 变化）或缓存被改写时才重建。
    """
    if not meta or meta.get("version") != DATASET_VERSION:
        return False
    if meta.get("adj") != _adj_key(adj) or not meta.get("build"):
        return False
    try:
        if pd.Timestamp(meta["end_eff"]) != pd.Timestamp(end_eff):
            return False
        # 数据集实际末行覆盖 end_eff，或构建时已逐只确认「当天确实没有 bar」。
        dataset_end = pd.Timestamp(meta["end"]).normalize() if meta.get("end") else None
        if dataset_end is None or (dataset_end < pd.Timestamp(end_eff) and not meta.get("end_confirmed")):
            return False
        # 数据集覆盖到请求起点即可；请求更早时只要构建时就是按更早起点切的
        # （requested_start <= 请求 start_eff）也算可用——缓存里本来就没有更早的行，
        # 否则「请求 DEFAULT_START + 缓存只有近三年」会每次扫描都白重建一遍。
        if pd.Timestamp(meta["start"]) > pd.Timestamp(start_eff) and pd.Timestamp(
            meta.get("requested_start") or "9999-12-31"
        ) > pd.Timestamp(start_eff):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    table = meta.get("codes") or {}
    # 已知缺口（缓存没覆盖 end_eff 的停牌/退市股、窗口内无行的代码、补抓失败的代码）
    # 不参与行数据，但只要逐股缓存没变就容忍——否则一只停牌股会让整个横截面每次
    # 扫描都重建+联网。stale_end 缺口即便尚未确认也容忍数据集本身可用：scan_daily
    # 不会把它当 known gap，仍会针对该 code 补抓一次；unfetchable 的跨日重试同理
    # （_carry_unfetchable 只携带今天确认过的缺口）。
    known_gaps: dict[str, dict[str, Any]] = {}
    for code, record in (meta.get("excluded") or {}).items():
        if record.get("reason") not in USABLE_GAPS:
            continue
        known_gaps[code] = record
    wanted = _normalize_codes(codes) if codes is not None else None
    if wanted is not None and not set(wanted) <= (set(table) | set(known_gaps)):
        return False
    for code, record in table.items():
        if wanted is not None and code not in wanted:
            continue
        # 入集记录必须已确认 end_eff：有 bar 直接确认；停牌/退市则必须带
        # end_confirmed（构建时按落定时刻判定），否则就是未落定的旧数据。
        last_bar = pd.Timestamp(record.get("last_bar") or "19000101").normalize()
        if last_bar < pd.Timestamp(end_eff) and not record.get("end_confirmed"):
            return False
        cache_meta = _read_meta(_cache_paths(code, adj)[1])
        # 逐股缓存 meta 的复权基准被改写（即使 parquet 签名没变）也必须重建：
        # 数据集里的价格是按构建时 base_factor/adj_base 解释的。
        if cache_meta.get("base_factor") != record.get("base_factor"):
            return False
        if cache_meta.get("adj_base") != record.get("adj_base"):
            return False
        # end_confirmed 只是构建时刻的结论；数据源可能晚于落定才发 K 线，
        # 因此对**有明确复核日、且早于 end_eff** 的入集记录要再复核。
        # 节假日/周末的已确认记录（复核日 >= end_eff，或旧缓存没有该字段）
        # 直接沿用数据集构建时的结论，避免为了复核再去碰交易日历。
        # end_confirmed 只是构建时刻的结论；数据源可能晚于落定才发 K 线，
        # 因此每次复用都要按当前时点复核「无 bar 确认」是否仍成立。
        if last_bar < pd.Timestamp(end_eff) and not _end_confirmed(cache_meta, last_bar, end_eff):
            return False
        signature = _file_signature(_cache_paths(code, adj)[0])
        if not signature:
            return False
        if signature["mtime_ns"] != record.get("mtime_ns") or signature["size"] != record.get("size"):
            return False
    for code, record in known_gaps.items():
        if wanted is not None and code not in wanted:
            continue
        signature = _file_signature(_cache_paths(code, adj)[0])
        if signature is None:
            # 从来就没有缓存文件（退市/代码不存在）：本次构建已确认的缺口按无签名容忍；
            # 一旦缓存出现，签名比对会失败并触发重建，把新代码纳入。
            if record.get("mtime_ns") is not None or record.get("size") is not None:
                return False
            continue
        if signature["mtime_ns"] != record.get("mtime_ns") or signature["size"] != record.get("size"):
            # 缓存被刷新过：重建即可把它纳入（或重新确认缺口）。
            return False
    return True


def _carry_unfetchable(meta: dict, adj: str | None) -> dict[str, dict[str, Any]]:
    """把「今天已确认补抓失败、且逐股缓存自那以后没变」的缺口带到下一次重建。

    ``build_daily_dataset`` 只从逐股缓存重建；没有缓存文件的代码会退回
    ``missing_cache``（不在 ``USABLE_GAPS``），让数据集重建后再次不可用、整个
    股票池退化成逐股 ``load_daily``。重建时把这些缺口原样带上，同一天只补抓
    一次（返回 ``{code: 记录}``，保留 ``attempted_at``/``failure_kind``）。

    瞬时失败（网络抖动/限流）只锁 TTL：同一天内过了 ``retry_after`` 就不再携带，
    允许本次扫描重新补抓；永久失败（无行情/无权限/代码不存在）当天一直携带。
    跨日（``attempted_at`` 不是今天）或缓存被改写时不携带，交给重建重新尝试。
    旧 meta 没有 ``failure_kind`` 的记录按永久失败处理，保持原有「当天不重试」语义。
    """
    today = _today().normalize()
    now = _now()
    default_ttl = _unfetchable_ttl_seconds()
    carried: dict[str, dict[str, Any]] = {}
    for code, record in (meta.get("excluded") or {}).items():
        if record.get("reason") != UNFETCHABLE_GAP:
            continue
        attempted = _parse_timestamp(record.get("attempted_at"))
        if attempted is None or attempted.normalize() != today:
            continue
        kind = record.get("failure_kind") or UNFETCHABLE_PERMANENT
        if kind == UNFETCHABLE_TRANSIENT:
            retry_after = _parse_timestamp(record.get("retry_after"))
            if retry_after is None:
                ttl = record.get("ttl_seconds", default_ttl)
                try:
                    ttl = max(0.0, float(ttl))
                except (TypeError, ValueError):
                    ttl = default_ttl
                retry_after = attempted + pd.Timedelta(seconds=ttl)
            if now >= retry_after:
                continue  # TTL 已过：瞬时失败允许同一交易日内再试一次
        signature = _file_signature(_cache_paths(code, adj)[0])
        if signature is None:
            if record.get("mtime_ns") is None and record.get("size") is None:
                carried[code] = dict(record)  # 本来就没有缓存文件：继续按缺口处理
        elif signature["mtime_ns"] == record.get("mtime_ns") and signature["size"] == record.get("size"):
            carried[code] = dict(record)  # 缓存没变：TTL 内不必再抓一次
    return dict(sorted(carried.items()))


def _merge_unfetchable(
    meta: dict,
    adj: str | None,
    failed: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """重建数据集时携带的 unfetchable 缺口：既有记录 + 本次新失败。

    既有记录原样保留（保留 ``attempted_at``/TTL，避免 TTL 被每次扫描续期）；
    本次失败按当前缓存签名重新记录，并带上真实错误文本供分类与排障。
    """
    merged: dict[str, dict[str, Any]] = {
        code: dict(record) for code, record in _carry_unfetchable(meta, adj).items()
    }
    # 短历史补抓失败的 code 要把缺口上下文（缓存起点/请求起点/缺口天数）带进
    # unfetchable 记录：当天后续扫描不再重拉，但覆盖度仍能说明「为什么短」。
    short = _short_history_records(meta)
    for code, error in failed.items():
        detail: dict[str, Any] = {"last_error": error, "failure_kind": _classify_unfetchable(error)}
        context = short.get(code) or {}
        for key in ("cache_start", "requested_start", "gap_days"):
            if context.get(key) is not None:
                detail[key] = context[key]
        merged[code] = _unfetchable_record(detail, _file_signature(_cache_paths(code, adj)[0]))
    return dict(sorted(merged.items()))


def _scan_dataset(
    meta: dict,
    adj: str | None,
    codes: list[str] | None,
    start_eff: pd.Timestamp,
    end_eff: pd.Timestamp,
) -> pd.DataFrame:
    """直接 scan 分区数据集（日期区间/代码集合下推到 parquet 扫描）。

    列投影故意不在这里做：``_finalize_scan`` 的 BarFrame 契约要校验完整字段，
    投影留给 ``scan_daily`` 在契约校验之后裁剪（列下推省下的时间远小于一次误判）。
    """
    root = _dataset_root(adj) / f"build={meta['build']}"
    partitioning = pds.partitioning(pa.schema([("trade_date", pa.string())]), flavor="hive")
    dataset = pds.dataset(str(root), format="parquet", partitioning=partitioning)
    expression = (pds.field("trade_date") >= _fmt(start_eff)) & (pds.field("trade_date") <= _fmt(end_eff))
    if codes is not None:
        expression &= pds.field("ts_code").isin(list(codes))
    # 727 个分区文件时 pyarrow 默认多线程严重争用（实测 34s → 1.7s），默认串行；
    # 需要多线程可用 ASTOCK_SCAN_USE_THREADS=threads 显式打开（auto 仍解析为串行）。
    table = dataset.to_table(filter=expression, use_threads=_scan_use_threads())
    out = table.to_pandas()
    out["trade_date"] = pd.to_datetime(out["trade_date"], format="%Y%m%d")
    return out


def _finalize_scan(
    df: pd.DataFrame,
    adj: str | None,
    meta: dict | None,
    *,
    from_dataset: bool,
    short_history: Mapping[str, Mapping[str, Any]] | None = None,
    resolved: Collection[str] | None = None,
    start_eff: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """统一排序/去重/契约校验，并写复权标注（不把 hfq 当不复权）。

    ``short_history`` 是 ``scan_daily`` 本次汇总的短历史诊断（含补抓失败的
    上下文）；``resolved`` 是当天已补抓成功、不再算缺口的代码；``start_eff``
    用来过滤「请求窗口变晚后已不成立」的旧短历史记录。三者都写进
    ``attrs["short_history"]``，让面板与因子覆盖度能显式看到「哪些股票的历史
    确实更短」，而不是静默返回短横截面。
    """
    resolved_set = {str(code) for code in (resolved or ())}
    records: dict[str, dict[str, Any]] = {
        str(code): dict(record)
        for code, record in (short_history or {}).items()
        if isinstance(record, Mapping) and str(code) not in resolved_set
    }
    for code, record in _short_history_records(meta).items():
        if code in resolved_set:
            continue
        records.setdefault(code, record)
    records = {
        code: record
        for code, record in records.items()
        if _short_history_applies(record, start_eff)
    }
    short = [records[code] for code in sorted(records)]
    if df is None or df.empty:
        empty = pd.DataFrame()
        empty.attrs["adjustment"] = _adjustment_meta(adj, None, None)
        if short:
            empty.attrs["short_history"] = short
        return empty
    out = df.copy()
    out["trade_date"] = pd.to_datetime(out["trade_date"])
    out["ts_code"] = out["ts_code"].astype(str)
    out = out.drop_duplicates(["ts_code", "trade_date"]).sort_values(["trade_date", "ts_code"]).reset_index(drop=True)
    out = validate_bars(
        out,
        require_adj=bool(adj),
        allow_empty=True,
        source="scan_daily 分区数据集" if from_dataset else "scan_daily",
    )
    out = _order_daily_columns(out)
    adjust = _adjustment_meta(adj, None, None)
    # 横截面帧混了多只股票、各有自己的复权基准：base_factor/adj_base 不唯一，
    # 只标口径与来源，逐 code 基准放在 adj_bases 里供审计。
    adjust["adj_source"] = "daily_dataset" if from_dataset else "daily"
    if meta and meta.get("build"):
        adjust["dataset_build"] = meta["build"]
    bases = {
        code: record.get("adj_base")
        for code, record in ((meta or {}).get("codes") or {}).items()
        if record.get("adj_base")
    }
    if bases:
        adjust["adj_bases"] = bases
    out.attrs["adjustment"] = adjust
    if short:
        out.attrs["short_history"] = short
    return out


def dataset_status(adj: str | None = "qfq") -> dict[str, Any]:
    """当前分区数据集的状态（审计/排障用；不触发重建、不联网）。"""
    adj = _normalize_adj(adj)
    meta = _read_dataset_meta(adj)
    short_records = _short_history_records(meta)
    status: dict[str, Any] = {
        "adj": _adj_key(adj),
        "root": str(_dataset_root(adj)),
        "available": bool(meta.get("build")),
        "version": meta.get("version"),
        "build": meta.get("build"),
        "built_day": meta.get("built_day"),
        "built_at": meta.get("built_at"),
        "start": meta.get("start"),
        "end": meta.get("end"),
        "end_eff": meta.get("end_eff"),
        "end_confirmed": meta.get("end_confirmed"),
        "codes": len(meta.get("codes") or {}),
        "rows": meta.get("rows"),
        # 已知缺口（停牌/退市/窗口内无行）：不参与行数据，但数据集仍可用，
        # 排障时能看出「哪些代码被跳过了、为什么」，而不是静默少几只股票。
        "skipped": dict(meta.get("skipped") or {}),
        "stale_codes": sorted(
            code for code, record in (meta.get("codes") or {}).items() if record.get("stale_end")
        ),
        "unfetchable_codes": sorted(
            code
            for code, record in (meta.get("excluded") or {}).items()
            if record.get("reason") == UNFETCHABLE_GAP
        ),
        # 每条缺口的失败性质/时间/TTL/重试时刻/最后错误：不必再翻 meta 文件排障。
        "unfetchable_details": {
            code: {
                "failure_kind": record.get("failure_kind") or UNFETCHABLE_PERMANENT,
                "attempted_at": record.get("attempted_at"),
                "ttl_seconds": record.get("ttl_seconds"),
                "retry_after": record.get("retry_after"),
                "last_error": record.get("last_error"),
            }
            for code, record in (meta.get("excluded") or {}).items()
            if record.get("reason") == UNFETCHABLE_GAP
        },
        # 短历史（缓存起点晚于请求起点）：degraded=已核实、pending=待补抓、
        # dropped=补抓失败。排障时不必再猜「为什么只有后半段历史」。
        "short_history": [short_records[code] for code in sorted(short_records)],
        "short_history_codes": sorted(short_records),
        "usable": False,
    }
    if status["available"]:
        try:
            status["usable"] = _dataset_usable(
                meta,
                adj,
                None,
                pd.Timestamp(meta.get("start") or DEFAULT_START),
                pd.Timestamp(meta.get("end_eff") or _fmt(_today())),
            )
        except (TypeError, ValueError):
            status["usable"] = False
    return status


def scan_daily(
    codes: Iterable[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    adj: str | None = "qfq",
    columns: Iterable[str] | None = None,
    refresh: bool = False,
    diagnostics: list[dict[str, Any]] | None = None,
    gaps: dict[str, dict[str, Any]] | None = None,
) -> pd.DataFrame:
    """横截面读取日线：直接 scan 按 ``trade_date`` 分区的数据集。

    与逐股 ``load_daily`` 的语义保持一致（同一 ``adj`` 口径、同一 ``end_eff``
    截止、同一 ADR-011 复权基准校验），但只读一个分区数据集、不再逐股拼接：

    - 数据集可用（今天构建、逐股缓存未变、基准自证）→ 直接 scan；
    - 不可用 → 先用本地逐股缓存重建（不联网），仍缺的代码回退 ``load_daily``，
      并把补齐后的缓存重新落成数据集，下一次扫描即命中；
    - 返回列与 ``load_daily`` 相同（含 ``raw_*``/``adj_factor``），行按
      ``trade_date, ts_code`` 排序。

    Args:
        codes: 证券代码集合；``None`` 表示数据集内全部代码；空集合返回空帧。
        start/end: 日期区间；``end`` 按最近已收盘交易日截止。
        adj: ``qfq``（默认）/``hfq``/``None``；口径与逐股缓存一一对应，不做回退。
        columns: 需要的列；``ts_code``/``trade_date`` 始终保留，未知列名抛 ``ValueError``。
        refresh: 绕过数据集并强制重拉逐股缓存。
        diagnostics: 传入 list 时逐条记录回退失败（不吞成“没有行情”）。
        gaps: 传入 dict 时回填「未进入本次横截面」的缺口记录（当天被抑制的已知缺口
            与本次补抓失败的代码），键为 ``ts_code``、值为带 ``reason``/
            ``last_error``/``failure_kind`` 的记录。用于让面板覆盖度在当天二次运行时
            仍能给出真实原因。

    Notes:
        缓存没覆盖 ``end_eff`` 的代码（停牌/退市/昨日的旧缓存）记为 meta 的
        ``excluded`` 已知缺口：只要逐股缓存文件没变，数据集仍算可用、不整体重建。
        ``stale_end`` 缺口会针对该 code 补抓一次：抓到了就 ``meta.end`` 覆盖到
        ``end_eff``、下次扫描入集；抓不到（退市日早于请求 start、代码不存在、
        本来就没有缓存）则记为 ``unfetchable``，当天的后续扫描不再重拉、也不再
        整池重建（跨日该记录不再被携带、重建后重新尝试；缓存文件被改写时
        立即重试）。同一天内的重建（缓存在别处被刷新、build 目录被另一进程清理）
        会携带当天已确认的 ``unfetchable`` 缺口，避免一只永久抓不到的代码把整池
        又降级回逐股 ``load_daily``。
        ``no_rows_in_window``/``empty`` 重拉也修不好，不重拉。``codes=None`` 时缺口
        可在 :func:`dataset_status`（``skipped``/``unfetchable_codes``）里看到，
        不会静默消失。
    """
    adj = _normalize_adj(adj)
    end = end or _fmt(_today())
    if gaps is not None:
        gaps.clear()
    start = start or DEFAULT_START
    end_eff = _effective_end(end)
    start_eff = pd.Timestamp(start).normalize()
    requested = _normalize_codes(codes) if codes is not None else None
    if requested is not None and not requested:
        # 空股票池必须返回空帧：不能让 isin([]) 退化成「不过滤 = 全市场」。
        return _finalize_scan(pd.DataFrame(), adj, {}, from_dataset=False)
    missing: list[str] = []
    frames: list[pd.DataFrame] = []
    used_dataset = False
    meta: dict = {}
    present: set[str] = set()
    short_history: dict[str, dict[str, Any]] = {}
    # 当天补抓后起点已经覆盖请求起点的代码：即使旧 meta 还留着 pending 记录，
    # 也不能再把它们标成短历史（评审 rev-20261130-004 P2-1）。
    resolved: set[str] = set()
    loaded_first: dict[str, pd.Timestamp] = {}

    with _DATASET_LOCK:
        meta = _read_dataset_meta(adj)
        # 当天已确认抓不到的代码要带进重建：重建只读逐股缓存，无缓存的代码会退回
        # missing_cache（不在 USABLE_GAPS），让整池每天首次扫描都退化一次。
        carry = _carry_unfetchable(meta, adj)
        usable = not refresh and _dataset_usable(meta, adj, requested, start_eff, end_eff)
        if not usable:
            scope = requested if requested is not None else _iter_cache_codes(adj)
            meta = build_daily_dataset(scope, start=_fmt(start_eff), end=end, adj=adj, unfetchable=carry)
            # refresh 明确要求绕过数据集：即使刚用本地缓存重建成功，也不能拿它
            # 冒充「已强制重拉」的结果；下面会逐股 load_daily(refresh=True)。
            usable = not refresh and _dataset_usable(meta, adj, requested, start_eff, end_eff)
        if usable:
            try:
                frame = _scan_dataset(meta, adj, requested, start_eff, end_eff)
            except (FileNotFoundError, OSError):
                # jobs 是独立进程：另一进程的 cleanup 可能刚删掉这个 build。
                # 重建一次再扫，而不是把裸 pyarrow 异常抛给调用方（CACHE-01）。
                scope = requested if requested is not None else _iter_cache_codes(adj)
                meta = build_daily_dataset(scope, start=_fmt(start_eff), end=end, adj=adj, unfetchable=carry)
                frame = _scan_dataset(meta, adj, requested, start_eff, end_eff)
            frames.append(frame)
            used_dataset = True
            present = set(frame["ts_code"].astype(str)) if not frame.empty else set()
    # 数据集里已核实的短历史（新股/停牌）与等待补抓的 short_history 缺口先带出来；
    # 补抓结果在下面按 code 更新为 resolved/degraded/dropped。
    short_history.update(_short_history_records(meta))
    # 只有「重拉也修不好」的缺口才抑制重拉；stale_end 必须补抓一次，否则一只
    # 昨日缓存的活跃股会永久缺席横截面（ADR-007 只容忍真的没有行）。补抓失败的
    # code 记成 unfetchable（attempted_at=当天），当天的后续扫描不再重复失败；
    # 跨日重试由 _carry_unfetchable 只携带当天记录保证（旧记录在重建后重新尝试）。
    known = {
        code: record
        for code, record in (meta.get("excluded") or {}).items()
        if record.get("reason") in TOLERATED_GAPS
        or (record.get("reason") == UNFETCHABLE_GAP and code in carry)
    }
    if gaps is not None:
        # 被抑制的代码不会再走 load_daily，也就没有 diagnostics 可读；把 meta 里的
        # 缺口记录原样交给调用方，覆盖度才能显示首次失败的真实原因（含 last_error）。
        gaps.update({code: dict(record) for code, record in known.items() if code not in present})
    candidates = requested if requested is not None else _iter_cache_codes(adj)
    if refresh:
        # 强制刷新：所有候选代码都重拉，不被数据集命中或 known gap 短路。
        missing = list(candidates)
    else:
        missing = [code for code in candidates if code not in present and code not in known]

    loaded: list[str] = []
    failed: dict[str, str] = {}
    if missing:
        for code in missing:
            try:
                part = load_daily(
                    code,
                    start=_fmt(start_eff),
                    end=end,
                    adj=adj,
                    refresh=refresh,
                    allow_degraded=False,
                )
            except DataContractError:
                raise  # 契约问题必须显式报错，不能降级成“缺一只股票”
            except Exception as exc:  # noqa: BLE001 - 单只失败不拖垮整批，但要留痕
                error = f"{type(exc).__name__}: {exc}"
                if diagnostics is not None:
                    diagnostics.append({"code": code, "error": error})
                failed[code] = error
                continue
            if part is not None and not part.empty:
                frames.append(part)
                loaded.append(code)
                loaded_first[code] = pd.Timestamp(part["trade_date"].min()).normalize()
            else:
                failed[code] = "load_daily 返回空帧（扫描无数据）"
        if loaded or failed:
            # 补齐的缓存重新落盘、补抓失败的 code 记成 unfetchable 缺口，让下一次
            # 横截面扫描直接命中数据集（失败不影响本次结果）。
            # scope 取「现有缓存里的全部代码」，避免一次窄请求把数据集缩成单只股票；
            # 当天既有的 unfetchable 缺口一并带上，避免重建后整池再次退化。
            scope = sorted(set(_iter_cache_codes(adj)) | set(loaded) | set(failed))
            known_failed = _merge_unfetchable(meta, adj, failed)
            # refresh=True 会重试当天的已知缺口；本次已成功抓回的代码必须从旧缺口里
            # 剔除，否则 build_daily_dataset 仍按 carry 记录把它排除出数据集：新数据
            # 滞留在逐股缓存里，缺口还会按新签名续期，直到 TTL 到期才恢复
            # （review rev-20261129-003 r2，iss-mx1zqr0u-0a298f）。
            for code in loaded:
                known_failed.pop(code, None)
            try:
                with _DATASET_LOCK:
                    meta = build_daily_dataset(
                        scope, start=_fmt(start_eff), end=end, adj=adj, unfetchable=known_failed
                    )
            except Exception as exc:  # noqa: BLE001 - 重建失败不能悄悄拿旧 meta 冒充结果
                # 旧 meta 会把本次已补抓成功的代码继续标成缺口（setdefault 复活），
                # 也可能让后续横截面读到过期 build：显式写诊断，由覆盖度暴露。
                if diagnostics is not None:
                    diagnostics.append(
                        {"code": "", "error": f"数据集重建失败：{type(exc).__name__}: {exc}"}
                    )
            else:
                # 重建后的 meta 才是最新缺口全集（含本次失败/已核实短历史）。
                short_history.update(_short_history_records(meta))
            # 本次补抓已解决的不再算短历史：起点覆盖请求起点 → 完整窗口。
            for code in list(short_history):
                if code in failed:
                    short_history[code] = {**short_history[code], "status": "dropped", "reason": failed[code]}
                    continue
                first = loaded_first.get(code)
                if first is None:
                    continue
                if first <= start_eff:
                    short_history.pop(code)
                    resolved.add(code)
                else:
                    short_history[code] = {
                        **short_history[code],
                        "status": "degraded",
                        "cache_start": _fmt(first),
                        "requested_start": _fmt(start_eff),
                        "gap_days": _trading_gap_days(start_eff, first),
                        "first_date": _fmt(first),
                    }

    if gaps is not None:
        # 本次补抓失败的代码同样没有进入横截面：把真实错误填进 gaps，覆盖度就不必
        # 依赖调用方是否传了 diagnostics（factor 面板默认不传）。
        gaps.update(
            {
                code: {
                    "reason": UNFETCHABLE_GAP,
                    "failure_kind": _classify_unfetchable(error),
                    "last_error": error,
                }
                for code, error in failed.items()
            }
        )

    if not frames:
        if diagnostics:
            raise TushareError(f"扫描日线失败：{diagnostics[0].get('error')}")
        return _finalize_scan(
            pd.DataFrame(),
            adj,
            meta,
            from_dataset=used_dataset,
            short_history=short_history,
            resolved=resolved,
            start_eff=start_eff,
        )

    out = pd.concat(frames, ignore_index=True)
    out = _finalize_scan(
        out,
        adj,
        meta,
        from_dataset=used_dataset and not loaded,
        short_history=short_history,
        resolved=resolved,
        start_eff=start_eff,
    )
    if columns is not None and not out.empty:
        # 空结果没有列可校验：窗口内没有行 ≠ 请求了未知列，直接返回空帧。
        requested_columns = [str(c) for c in columns]
        unknown = [c for c in requested_columns if c not in out.columns]
        if unknown:
            raise ValueError(f"scan_daily 未知列 {unknown}；可用列: {list(out.columns)}")
        # ts_code/trade_date 是帧的键：投影时强制保留，否则下游 groupby 直接 KeyError。
        keep = [c for c in ("ts_code", "trade_date") if c in out.columns]
        keep += [c for c in requested_columns if c not in keep]
        out = out[keep]
    return out


def _panel_coverage(
    requested: list[str],
    loaded: Mapping[str, Any],
    diagnostics: list[dict[str, Any]] | None,
    gaps: Mapping[str, Mapping[str, Any]] | None = None,
    short_history: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """横截面面板覆盖度：请求/加载/丢弃代码数与逐只丢弃原因。

    ``gaps`` 是 ``scan_daily`` 回填的「当天被抑制的缺口」记录：这些代码不会重抓，
    因而没有 diagnostics；原因优先取记录里的 ``last_error``，否则按缺口类型给出
    稳定文案（``no_rows_in_window`` 等），避免退化成笼统的「扫描无数据」。

    ``short_history`` 是短历史诊断（degraded/pending/dropped）：原样放进覆盖度，
    补抓失败时用记录里的原因填充丢弃明细，不让短面板看起来像完整横截面。
    """
    errors = {
        str(item.get("code")): str(item.get("error") or "")
        for item in (diagnostics or [])
        if isinstance(item, Mapping) and item.get("code")
    }
    short_list = [dict(item) for item in (short_history or []) if isinstance(item, Mapping)]
    short_reasons = {
        str(item.get("code")): str(item.get("reason"))
        for item in short_list
        if item.get("code") and item.get("reason")
    }
    dropped: list[dict[str, str]] = []
    for code in requested:
        if code in loaded:
            continue
        reason = errors.get(code) or short_reasons.get(code)
        if not reason:
            record = (gaps or {}).get(code) or {}
            if record.get("reason") == UNFETCHABLE_GAP:
                kind = str(record.get("failure_kind") or UNFETCHABLE_PERMANENT)
                reason = str(record.get("last_error") or f"unfetchable({kind})")
            elif record.get("reason"):
                reason = str(record.get("reason"))
        dropped.append({"code": code, "reason": reason or "扫描无数据或未加载到日线"})
    return {
        "requested_codes": len(requested),
        "loaded_codes": len(loaded),
        "dropped_codes": len(dropped),
        "dropped": dropped,
        "short_history": short_list,
    }


def load_daily_panel(
    codes: Iterable[str],
    *,
    start: str | None = None,
    end: str | None = None,
    adj: str | None = "qfq",
    years: int | None = None,
    enrich_frames: bool = True,
    refresh: bool = False,
    diagnostics: list[dict[str, Any]] | None = None,
    coverage: dict[str, Any] | None = None,
    progress: Any = None,
) -> dict[str, pd.DataFrame]:
    """横截面日线面板：``load_many`` 的分区数据集实现，返回同构 dict。

    每只股票一个 frame（含 ``ts_code`` 列与 enrich 指标、逐 code 的复权标注），
    与 :func:`astock.recommend.load_many` 的输出形状一致，可原位替换：

    - 数据来自 :func:`scan_daily`（默认 qfq，口径与逐股读取逐值一致）；
    - ``years`` 给定时区间为最近 N 年（默认 ``start=DEFAULT_START``）；
    - ``enrich_frames`` 为真时补技术指标（因子模块依赖 ``vol_ma20``/``rsi14`` 等）；
    - 单只失败写入 ``diagnostics``（``{"code","error"}``），不中断整批。

    Args:
        codes: 证券代码集合。
        start/end: 日期区间（``years`` 优先于 ``start``）。
        adj: 复权口径。
        years: 最近 N 年；``None`` 时用 ``start``。
        enrich_frames: 是否追加技术指标。
        refresh: 强制重拉逐股缓存。
        diagnostics: 失败留痕列表。
        coverage: 传入 dict 时回填横截面覆盖度（``requested_codes``/``loaded_codes``/
            ``dropped_codes``/``dropped``：逐只 ``{"code","reason"}``）；当天被抑制的
            缺口也带上 meta 里的真实 ``last_error``，当天二次运行不会退化成通用文案。
        progress: 可选的 ``progress(value, desc=...)`` 回调。

    Returns:
        ``{ts_code: enriched DataFrame}``；无数据的代码不出现。
    """
    code_list = _normalize_codes(codes)
    if not code_list:
        return {}
    end = end or _fmt(_today())
    if start is None:
        start = _fmt(pd.Timestamp(_today()) - pd.Timedelta(days=365 * max(1, int(years)))) if years else DEFAULT_START
    if progress is not None:
        with contextlib.suppress(TypeError):
            progress(0.05, desc=f"扫描 {len(code_list)} 只股票日线（分区数据集）")

    gaps: dict[str, dict[str, Any]] = {}
    frame = scan_daily(
        code_list,
        start=start,
        end=end,
        adj=adj,
        refresh=refresh,
        diagnostics=diagnostics,
        gaps=gaps,
    )
    short_history = list(frame.attrs.get("short_history") or [])
    result: dict[str, pd.DataFrame] = {}
    if frame.empty:
        if coverage is not None:
            coverage.clear()
            coverage.update(_panel_coverage(code_list, result, diagnostics, gaps, short_history))
        return result
    for code, chunk in frame.groupby("ts_code", sort=False):
        code = str(code)
        item = _order_daily_columns(chunk.reset_index(drop=True))
        meta = _read_meta(_cache_paths(code, _normalize_adj(adj))[1])
        item.attrs["adjustment"] = _adjustment_meta(adj, meta.get("base_factor"), meta.get("adj_base"))
        result[code] = enrich(item) if enrich_frames else item
    if coverage is not None:
        coverage.clear()
        coverage.update(_panel_coverage(code_list, result, diagnostics, gaps, short_history))
    if progress is not None:
        with contextlib.suppress(TypeError):
            progress(0.6, desc=f"日线面板 {len(result)}/{len(code_list)} 只就绪")
    return result


def load_index_daily(
    ts_code: str = "000300.SH",
    start: str | None = None,
    end: str | None = None,
    client: TushareClient | None = None,
) -> pd.DataFrame:
    """指数日线（基准用），不复权，带简单缓存。"""
    client = client or get_client()
    start = start or DEFAULT_START
    end = end or _fmt(_today())
    path = DAILY_DIR / f"{ts_code.replace('.', '_')}_index.parquet"
    meta_path = path.with_suffix(".json")
    meta = _read_meta(meta_path)
    source = f"index_daily:{ts_code}"
    cached: pd.DataFrame | None = None

    if path.exists():
        try:
            cached = pd.read_parquet(path)
            cached["trade_date"] = pd.to_datetime(cached["trade_date"])
        except (OSError, ValueError, KeyError, TypeError):  # 缓存损坏/缺列时当作无缓存
            cached = None
        if (
            cached is not None
            and not cached.empty
            and (
                meta.get("fetched_at") == _today().strftime("%Y-%m-%d")
                and cached["trade_date"].min() <= pd.Timestamp(start)
                and cached["trade_date"].max() >= _last_open_or(end, pd.Timestamp(end))
            )
        ):
            cached = validate_bars(
                cached[
                    (cached["trade_date"] >= pd.Timestamp(start)) & (cached["trade_date"] <= pd.Timestamp(end))
                ].copy(),
                allow_empty=True,
                source=f"index_daily({ts_code})",
            )
            _clear_degraded(source)
            return cached

    try:
        df = client.query("index_daily", ts_code=ts_code, start_date=_fmt(start), end_date=_fmt(end))
    except TushareError as exc:
        if cached is None or cached.empty:
            raise
        df = cached[
            (cached["trade_date"] >= pd.Timestamp(start))
            & (cached["trade_date"] <= pd.Timestamp(end))
        ].copy()
        if df.empty:
            raise
        df = validate_bars(df, allow_empty=True, source=f"index_daily({ts_code})")
        return _mark_degraded(
            df,
            source=source,
            reason=f"Tushare 指数取数失败，降级为 {_fmt(cached['trade_date'].max())} 缓存：{exc}",
            as_of=cached["trade_date"].max(),
        )
    if df.empty:
        return pd.DataFrame()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.sort_values("trade_date").reset_index(drop=True)
    df = validate_bars(df, source=f"index_daily({ts_code})")
    _atomic_parquet(df, path)
    _atomic_text(
        json.dumps(
            {"ts_code": ts_code, "fetched_at": _today().strftime("%Y-%m-%d")},
            ensure_ascii=False,
        ),
        meta_path,
    )
    _clear_degraded(source)
    return df


_MINUTE_CHUNK_DAYS = {
    "1min": 10,
    "5min": 20,
    "15min": 40,
    "30min": 80,
    "60min": 80,
}
_MINUTE_HIST_TTL = 300.0


def _normalize_minute(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    if "time" in df.columns and "trade_time" not in df.columns:
        df = df.rename(columns={"time": "trade_time"})
    if "trade_time" not in df.columns:
        raise TushareError(f"分钟线缺少 time/trade_time 字段: {list(df.columns)}")

    df = df.copy()
    df["trade_time"] = pd.to_datetime(df["trade_time"])
    df = df.sort_values("trade_time").reset_index(drop=True)
    df["trade_date"] = df["trade_time"].dt.normalize()

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)

    # stk_mins / rt_min：vol 股 -> 手；amount 元 -> 千元
    df["vol"] = pd.to_numeric(df["vol"], errors="coerce").fillna(0.0) / 100.0 if "vol" in df.columns else 0.0
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0) / 1000.0 if "amount" in df.columns else 0.0
    df["pre_close"] = df["close"].shift(1)
    df["change"] = df["close"].diff()
    df["pct_chg"] = df["close"].pct_change() * 100.0

    cols = [
        "ts_code",
        "trade_date",
        "trade_time",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ]
    return df[[c for c in cols if c in df.columns]]


def _query_stk_mins(
    client: TushareClient,
    ts_code: str,
    freq: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> pd.DataFrame:
    """分块拉取 stk_mins，避开单次返回行数上限。"""
    frames: list[pd.DataFrame] = []
    chunk_days = _MINUTE_CHUNK_DAYS[freq]
    cursor = start.normalize()
    end = end.normalize()
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=chunk_days - 1), end)
        df = client.query(
            "stk_mins",
            ts_code=ts_code,
            freq=MINUTE_FREQ_MAP[freq],
            start_date=f"{cursor:%Y-%m-%d} 09:00:00",
            end_date=f"{chunk_end:%Y-%m-%d} 15:30:00",
        )
        if df is not None and not df.empty:
            frames.append(df)
        cursor = chunk_end + timedelta(days=1)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def load_adj_factors(
    ts_code: str,
    end: str | None = None,
    client: TushareClient | None = None,
) -> pd.DataFrame:
    """复权因子全历史（自上市起，含最新一日），供分钟线复权使用。内存缓存 1 小时。

    必须从 ``ADJ_HISTORY_START`` 起取：hfq 的基准是该证券最早可用交易日的因子，
    只取近几月会得到错误的基准（ADR-008 D1）。因子异常抛 :class:`DataContractError`。
    """
    code = ts_code.strip().upper()
    end = end or _fmt(_today())
    key = (code, end)
    if key in _ADJ_MEM:
        ts, cached = _ADJ_MEM[key]
        if time.time() - ts < _ADJ_TTL:
            return cached.copy()

    stale = _ADJ_MEM[key][1] if key in _ADJ_MEM else None
    client = client or get_client()
    try:
        df = _clean_adj_factors(
            _query_adj_history(client, code, end),
            ts_code=code,
            source=f"分钟线复权因子(end={end})",
        )
    except TushareError as exc:
        if stale is None or stale.empty:
            raise
        return _mark_degraded(
            stale,
            source=f"adj_factor:{code}",
            reason=f"Tushare 复权因子取数失败，降级为 {_fmt(stale['trade_date'].max())} 缓存：{exc}",
            as_of=stale["trade_date"].max(),
        )
    _cache_put(_ADJ_MEM, key, (time.time(), df), maxsize=512)
    _clear_degraded(f"adj_factor:{code}")
    return df.copy()


def _apply_minute_adj(
    df: pd.DataFrame,
    factors: pd.DataFrame,
    adj: str = "qfq",
    *,
    ts_code: str = "",
) -> pd.DataFrame:
    """按交易日日线复权因子调整分钟 OHLC（ADR-008 D1）。

    - qfq：以最新已发布因子为基准；
    - hfq：以该证券最早可用交易日因子为基准（令其为 1.0）；
    - 缺因子/NaN/inf/``<=0`` 一律抛 :class:`DataContractError`，不 ffill/bfill；
    - 盘中当日 bar 例外：Tushare 当日 adj_factor 收盘后才发布，而 ``rt_min``
      的当日 bar 盘中就存在。仅当"缺因子的行都是今天、且因子表末行早于今天"
      时，用最近已发布因子复权，并在 metadata 标 ``partial=true`` /
      ``factor_as_of``（下游图注可提示"盘中近似"）；其它任何缺因子仍硬失败；
    - 分钟路径不另设覆盖断言：因子历史由 ``_query_adj_history`` 分页拉取，
      截断若落在行情窗口之内，会表现为窗口内某些交易日缺因子，由上面的
      缺因子硬失败（盘中当日例外）直接拦下——此时再做首末覆盖比较恒为真，
      属不可达代码，故不保留（评审 iss-mwixznmz-2f393e）；截断恰好早于窗口
      起点、且窗口内每天都有因子的情形无法在分钟内自证，只能靠分页完整性，
      边界见 ADR-008 第 8 条；
    - vol/amount 保持原始值（复权只作用于价格）；
    - metadata 写 ``out.attrs["adjustment"]``：adj/adj_base/adj_source=daily，
      分钟 hfq 不与日线 hfq 拼连续序列。
    """
    if adj not in ("qfq", "hfq"):
        return df
    if df is None or df.empty:
        return df
    fct = _clean_adj_factors(factors, ts_code=ts_code or "?", source=f"分钟线({ts_code or '?'})")
    base_factor, base_date = _adj_base(fct, adj)
    merged = df.merge(fct, on="trade_date", how="left")
    missing = merged["adj_factor"].isna()
    intraday = pd.Series(False, index=merged.index)
    partial = False
    factor_as_of: str | None = None
    if missing.any():
        today = pd.Timestamp(_today()).normalize()
        last_factor_day = pd.Timestamp(fct["trade_date"].max()).normalize()
        days = pd.to_datetime(merged["trade_date"]).dt.normalize()
        # 只放行"当日盘中且因子还没发布"这一种缺因子情形
        intraday = missing & (days == today) & (last_factor_day < today)
        unexpected = missing & ~intraday
        if unexpected.any():
            dates = merged.loc[unexpected, "trade_date"].head(3).dt.strftime("%Y-%m-%d").tolist()
            raise DataContractError(
                "AdjFactor",
                f"{ts_code or '?'} 分钟线以下交易日缺少 adj_factor（{adj}）：{dates}；禁止用 1.0 填充或回退 qfq",
                invalid=["adj_factor"],
            )
        merged.loc[intraday, "adj_factor"] = float(fct["adj_factor"].iloc[-1])
        partial = True
        factor_as_of = last_factor_day.strftime("%Y-%m-%d")
    ratio = merged["adj_factor"] / base_factor
    for col in ("open", "high", "low", "close", "pre_close"):
        if col in merged.columns:
            merged[col] = pd.to_numeric(merged[col], errors="coerce") * ratio
    merged["change"] = merged["close"] - merged["pre_close"]
    merged["pct_chg"] = merged["close"] / merged["pre_close"].replace(0, np.nan) * 100 - 100
    out = merged.drop(columns=["adj_factor"])
    meta = _adjustment_meta(adj, base_factor, base_date)
    if partial:
        # 盘中当日 bar 用前一交易日因子近似：图注/下游必须能看到这一点。
        meta["partial"] = True
        meta["factor_as_of"] = factor_as_of
    out.attrs["adjustment"] = meta
    return out


def _fetch_minute_frame(
    client: TushareClient, code: str, freq: str, days: int
) -> pd.DataFrame:
    """拉取未复权的分钟线（rt_min / stk_mins），失败抛 :class:`TushareError`。"""

    if days <= 1:
        df = _normalize_minute(client.query("rt_min", ts_code=code, freq=MINUTE_FREQ_MAP[freq]))
        if df.empty:
            # 非交易时段/接口异常时，退回最近几天 stk_mins，取最后一个交易日
            today = pd.Timestamp.today().normalize()
            hist = _query_stk_mins(client, code, freq, today - pd.Timedelta(days=7), today)
            df = _normalize_minute(hist)
            if not df.empty:
                df = df[df["trade_date"] == df["trade_date"].max()].reset_index(drop=True)
            if df.empty:
                raise TushareError(f"{code} 分钟线为空：rt_min / stk_mins 均无数据")
        return df

    today = pd.Timestamp.today().normalize()
    cal = load_trade_cal()
    open_days = cal.loc[(cal["is_open"] == 1) & (cal["cal_date"] <= today), "cal_date"]
    start = open_days.sort_values().tail(days).min() if len(open_days) else today - pd.Timedelta(days=days * 2 + 7)
    df = _normalize_minute(_query_stk_mins(client, code, freq, start, today))
    # stk_mins 通常只含已完成的交易日；把当日 rt_min 补上
    try:
        rt = _normalize_minute(client.query("rt_min", ts_code=code, freq=MINUTE_FREQ_MAP[freq]))
        if not rt.empty:
            df = pd.concat([df, rt], ignore_index=True) if not df.empty else rt
    except Exception:  # noqa: BLE001, S110 - 实时分钟线是可选增强（权限/额度受限），失败保留日线
        pass
    if df.empty:
        raise TushareError(f"{code} 历史分钟线为空（stk_mins 无返回）")
    df = df.drop_duplicates("trade_time").sort_values("trade_time").reset_index(drop=True)
    dates = df["trade_date"].drop_duplicates().sort_values().tail(days)
    return df[df["trade_date"].isin(dates)].reset_index(drop=True)


def load_minute(
    ts_code: str,
    freq: str = "5min",
    days: int = 1,
    adj: str | None = "qfq",
    refresh: bool = False,
    client: TushareClient | None = None,
) -> pd.DataFrame:
    """分钟线加载。

    - ``days <= 1``：走 ``rt_min`` 实时接口，取当日（或最近交易日）
    - ``days > 1``：走 ``stk_mins`` 历史接口，按块拉取，再补当日 ``rt_min``
    - ``adj="qfq"``：按每日复权因子、以最新因子为基准做前复权（默认）
    - ``adj="hfq"``：按每日复权因子、以最早可用交易日因子为基准做后复权
    - ``adj=None``：不复权（原始成交价）
    - 复权标注写在 ``df.attrs["adjustment"]``（adj/adj_base/adj_source=daily），
      分钟 hfq 是"逐日独立"序列，不与日线 hfq 拼连续序列（ADR-008 D1）
    - vol 统一为手、amount 统一为千元
    - 当日缓存 30 秒，历史缓存 5 分钟
    """
    code = ts_code.strip().upper()
    if freq not in MINUTE_FREQ_MAP:
        raise ValueError(f"未知分钟周期: {freq}")
    adj = _normalize_adj(adj)
    days = max(1, int(days))

    key = (code, freq, days, adj or "raw")
    now = time.time()
    ttl = _MINUTE_TTL if days <= 1 else _MINUTE_HIST_TTL
    if not refresh and key in _MINUTE_MEM:
        ts, cached = _MINUTE_MEM[key]
        if now - ts < ttl:
            return cached.copy()
    stale = _MINUTE_MEM[key][1] if key in _MINUTE_MEM else None

    client = client or get_client()

    try:
        df = _fetch_minute_frame(client, code, freq, days)
    except TushareError as exc:
        if stale is None or stale.empty:
            raise
        out = validate_bars(
            stale.copy(), allow_empty=True, source=f"load_minute({code},{freq})"
        )
        if stale.attrs.get("adjustment"):
            out.attrs["adjustment"] = dict(stale.attrs["adjustment"])
        return _mark_degraded(
            out,
            source=f"minute:{code}:{freq}",
            reason=f"Tushare 分钟线取数失败，降级为 {_format_latest(stale['trade_time'].max())} 缓存：{exc}",
            as_of=stale["trade_time"].max(),
        )

    # 单只股票接口：旧版 rt_min/stk_mins 返回不带 ts_code，用请求参数补全后再校验
    df = df.copy()
    df["ts_code"] = code

    adjust_meta: dict[str, Any] = {}
    if adj and not df.empty:
        try:
            factors = load_adj_factors(code, end=_fmt(_today()), client=client)
        except TushareError as exc:
            if stale is None or stale.empty:
                raise
            out = validate_bars(
                stale.copy(), allow_empty=True, source=f"load_minute({code},{freq})"
            )
            if stale.attrs.get("adjustment"):
                out.attrs["adjustment"] = dict(stale.attrs["adjustment"])
            return _mark_degraded(
                out,
                source=f"minute:{code}:{freq}",
                reason=f"复权因子取数失败，降级为上一份分钟线缓存：{exc}",
                as_of=stale["trade_time"].max(),
            )
        df = _apply_minute_adj(df, factors, adj, ts_code=code)
        adjust_meta = dict(df.attrs.get("adjustment") or {})

    df = validate_bars(df, allow_empty=True, source=f"load_minute({code},{freq})")
    if adjust_meta:
        df.attrs["adjustment"] = adjust_meta
    _cache_put(_MINUTE_MEM, key, (now, df), maxsize=128)
    _clear_degraded(f"minute:{code}:{freq}")
    return df.copy()


def _empty_with_attrs(df: pd.DataFrame | None) -> pd.DataFrame:
    """空帧也要带着输入 frame 的 ``attrs`` 返回（plan-20261120-001 评审 P2）。

    空区间（停牌整段/窗口内无交易日）走快速返回时若直接 ``pd.DataFrame()``，
    ``attrs["adjustment"]`` 会丢，图注/回测就退回调用方传的 adj，标注与数据脱节。
    """
    out = pd.DataFrame()
    attrs = getattr(df, "attrs", None)
    if attrs:
        out.attrs.update(attrs)
    return out


def resample_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """日线聚合到周/月/季线。rule: W-FRI / ME / QE。

    周期标签用该周期内最后一个实际交易日，而不是自然月末，
    避免图上出现 10-31 这种尚未发生的日期。
    """
    if df is None or df.empty:
        return _empty_with_attrs(df)
    x = df.copy()
    x["_date"] = pd.to_datetime(x["trade_date"])
    x = x.set_index("trade_date").sort_index()
    agg = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "vol": "sum",
        "amount": "sum",
    }
    agg = {k: v for k, v in agg.items() if k in x.columns}
    g = x.resample(rule, label="right", closed="right")
    out = g.agg(agg).dropna(subset=["close"])
    last_dates = g["_date"].max().reindex(out.index)
    out["trade_date"] = last_dates.to_numpy()
    out = out.reset_index(drop=True)
    out["trade_date"] = pd.to_datetime(out["trade_date"])
    out = out.sort_values("trade_date").reset_index(drop=True)
    # 聚合会新建 DataFrame，attrs（如 attrs["adjustment"] 复权标注）默认丢失；
    # 周期线沿用日线口径，故显式带回（plan-20261114-003 验收⑥）。
    if df.attrs:
        out.attrs.update(df.attrs)
    return out


def enrich(df: pd.DataFrame) -> pd.DataFrame:
    """追加技术指标；保留输入 frame 的 ``attrs``（复权标注不因加指标而丢失）。"""
    if df is None or df.empty:
        return _empty_with_attrs(df)
    out = ta.add_all(df)
    # indicators.add_all 通过 join/replace 生成新 frame，必须显式带回
    # attrs["adjustment"]，否则回测/图表链路拿不到 qfq|hfq|none 与 adj_base。
    if df.attrs:
        out.attrs.update(df.attrs)
    return out


def period_frame(df: pd.DataFrame, period: str) -> pd.DataFrame:
    rules = {"day": None, "week": "W-FRI", "month": "ME", "quarter": "QE"}
    if period not in rules:
        raise ValueError(f"未知周期: {period}")
    rule = rules[period]
    out = df.copy() if rule is None else resample_ohlcv(df, rule)
    return enrich(out)


#: ``latest_bar_time`` 接受的频率（与 ChartSpec ``data.period`` 同构：分钟档带 min）。
BAR_FREQS = ("D", "W", "M", "1min", "5min", "15min", "30min", "60min")
_PERIOD_FREQ_ALIASES = {"day": "D", "week": "W", "month": "M"}
_MINUTE_FREQS = ("1min", "5min", "15min", "30min", "60min")
_DAILY_BAR_CLOSE = "15:00"
#: 行情时区：bar 时间语义一律按北京时间解释（ADR-005/ADR-018，Q7）。
MARKET_TZ = ZoneInfo("Asia/Shanghai")
#: bar 所处时段（Q7）：集合竞价 / 连续竞价 / 盘后固定价 / 其他（休市）/ 日线收盘。
BAR_SESSIONS = ("pre", "continuous", "post", "closed", "close")
#: A 股连续竞价两段闭区间（午休 11:30–13:00 不是交易时段）。
_MORNING_OPEN = clock_time(9, 30)
_MORNING_CLOSE = clock_time(11, 30)
_AFTERNOON_OPEN = clock_time(13, 0)
_AFTERNOON_CLOSE = clock_time(15, 0)
#: 集合竞价 bar 的最早时间（09:15 起接受申报，09:25 出成交价）。
_PRE_OPEN = clock_time(9, 15)


def _freq_key(freq: str) -> str:
    key = _PERIOD_FREQ_ALIASES.get(freq, freq)
    if key not in BAR_FREQS:
        raise ValueError(f"未知频率: {freq}（允许 {BAR_FREQS}）")
    return key


def market_timestamp(value: Any) -> pd.Timestamp:
    """把任意 bar 时间戳归一到 ``Asia/Shanghai``：naive 视为本地时间，aware 直接换算。"""
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        return stamp.tz_localize(MARKET_TZ)
    return stamp.tz_convert(MARKET_TZ)


def classify_bar_time(stamp: Any, freq: str = "D") -> str:
    """bar 时间属于哪个时段（Q7 唯一判定入口，返回值见 :data:`BAR_SESSIONS`）。

    - ``pre``：09:15–09:29 集合竞价（09:25 的成交价 bar 是合法行情，不是脏数据）；
    - ``continuous``：09:30–11:30、13:00–15:00 连续竞价；
    - ``post``：15:00 之后（盘后固定价格交易）；
    - ``closed``：其余时间（含午休、开盘前、隔夜）；
    - ``close``：日/周/月线（收盘价 bar，不按盘中时段判定）。

    时区按 :data:`MARKET_TZ` 解释：naive 视为北京时间，aware 先换算再判定。
    """
    key = _freq_key(freq)
    if key not in _MINUTE_FREQS:
        return "close"
    clock = market_timestamp(stamp).time()
    if _PRE_OPEN <= clock < _MORNING_OPEN:
        return "pre"
    if _MORNING_OPEN <= clock <= _MORNING_CLOSE or _AFTERNOON_OPEN <= clock <= _AFTERNOON_CLOSE:
        return "continuous"
    if clock > _AFTERNOON_CLOSE:
        return "post"
    return "closed"


def bar_sessions(df: pd.DataFrame, *, freq: str = "D") -> pd.Series:
    """逐行标注时段（索引与 ``df`` 对齐）；无时间列时返回空 Series。

    分钟档按 ``trade_time`` 判定，日/周/月线统一 ``close``；缺列时退回 ``trade_date``，
    两列都没有时返回空 Series（时点语义由调用方显式判定，不猜）。
    """
    if df is None or df.empty:
        return pd.Series(dtype=object)
    column = "trade_time" if "trade_time" in df.columns else "trade_date"
    if column not in df.columns:
        return pd.Series(dtype=object)
    stamps = pd.to_datetime(df[column], errors="coerce")
    return stamps.map(lambda value: classify_bar_time(value, freq) if pd.notna(value) else "closed")


def continuous_bars(df: pd.DataFrame, *, freq: str = "D") -> pd.DataFrame:
    """只保留连续竞价 bar（Q7：集合竞价/盘后固定价不参与 MA/BOLL/MACD 等连续指标）。"""
    sessions = bar_sessions(df, freq=freq)
    if sessions.empty:
        return df.iloc[0:0].copy()
    return df.loc[sessions.to_numpy() == "continuous"].copy()


def latest_bar_time(
    df: pd.DataFrame,
    *,
    freq: str = "D",
    strict: bool = False,
    notes: list[str] | None = None,
) -> tuple[str, str]:
    """返回 ``(data_as_of, data_time)``，是全局唯一的时点格式化入口（ADR-018 C1）。

    冻结语义见《接口冻结清单》§6.1/§6.2：

    - ``data_as_of``：``YYYY-MM-DD``，最后一根有效 bar 所在交易日；
    - ``data_time``：``YYYY-MM-DD HH:MM``，日/周/月线固定 ``15:00``，分钟线取 bar 结束时间；
    - 不变量：``data_time[:10] == data_as_of``；空 DataFrame 抛 ``ValueError``
      （不允许返回空串骗过必填校验）。

    Q7（2026-11-14 裁决）：分钟档的集合竞价（09:25）与盘后固定价（15:0x）bar 都是
    **合法行情**，默认直接接受并取时间最大值，不再跳过、也不回退前一日；时段由
    :func:`classify_bar_time` 标注，连续指标由 :func:`continuous_bars` 排除。
    ``strict=True`` 仅保留给数据校验/研究场景：最新 bar 不是连续竞价 bar 时抛 ``ValueError``；
    通用的硬校验入口是 :func:`validate_bar_time`。

    工具与渲染器**不得**自行 ``strftime`` 拼时点，一律经此函数。
    """
    key = _freq_key(freq)
    if df is None or df.empty:
        raise ValueError("空 DataFrame 没有有效 bar，无法确定 data_as_of/data_time")

    column = "trade_time" if "trade_time" in df.columns else "trade_date"
    if column not in df.columns:
        raise ValueError("缺少 trade_date/trade_time 列，无法确定时点")
    series = pd.to_datetime(df[column], errors="coerce").dropna()
    if series.empty:
        raise ValueError(f"{column} 全部无效，无法确定时点")
    # 取时间最大值而不是 iloc[-1]：调用方可能传入 sort desc 或未排序的 DataFrame。
    stamp = pd.Timestamp(series.sort_values().iloc[-1])
    as_of = stamp.strftime("%Y-%m-%d")
    if key in _MINUTE_FREQS:
        data_time = stamp.strftime("%Y-%m-%d %H:%M")
        session = classify_bar_time(stamp, key)
        if strict and session != "continuous":
            raise ValueError(
                f"最新分钟 bar {data_time} 的 session={session}（非连续竞价），"
                "strict=True 拒绝该数据；需要渲染请改用 strict=False 或 validate_bar_time"
            )
        if notes is not None and session != "continuous":
            label = {"pre": "集合竞价", "post": "盘后固定价"}.get(session, "非连续竞价时段")
            notes.append(f"最新分钟 bar {data_time} 属{label}（session={session}）")
    else:
        data_time = f"{as_of} {_DAILY_BAR_CLOSE}"
        session = "close"
    if data_time[:10] != as_of:  # pragma: no cover - 构造上恒成立，守住不变量
        raise ValueError(f"data_time {data_time} 与 data_as_of {as_of} 不同日")
    return as_of, data_time


def validate_bar_time(df: pd.DataFrame, *, freq: str = "D", strict: bool = True) -> str:
    """校验数据里存在合法交易时段的 bar，返回最新 bar 的时段（Q7 硬校验入口）。

    ``strict=True``（默认）时，出现集合竞价/盘后固定价/休市 bar 或全天无连续竞价 bar
    一律抛 ``ValueError``；``strict=False`` 只返回时段、不抛错。渲染层**不调用**本函数
    （图上要能画 09:25 bar），它只服务数据质量门禁与研究口径。
    """
    key = _freq_key(freq)
    if df is None or df.empty:
        raise ValueError("空 DataFrame 没有有效 bar")
    sessions = bar_sessions(df, freq=key)
    if sessions.empty:
        raise ValueError("缺少 trade_date/trade_time 列，无法判定 bar 时段")
    counts = sessions.value_counts()
    session = str(sessions.iloc[-1])
    if not strict:
        return session
    allowed = {"continuous"} if key in _MINUTE_FREQS else {"close"}
    bad = sorted(set(counts.index) - allowed)
    if bad:
        detail = "、".join(f"{name}×{int(counts[name])}" for name in bad)
        raise ValueError(
            f"{key} 频率下出现非法时段的 bar：{detail}；"
            f"合法时段为 {sorted(allowed)}（集合竞价/盘后固定价只能在渲染层标注，不能进数据门禁）"
        )
    return session


# --------------------------------------------------------------------------- #
# 数据可靠性：新鲜度面板 / 夜间完整性校验 / 备份
# --------------------------------------------------------------------------- #

FRESHNESS_COLUMNS = [
    "source",
    "kind",
    "label",
    "latest",
    "expected",
    "gap_days",
    "status",
    "degraded",
    "detail",
    "checked_at",
]

_PULL_SOURCES = (
    ("announcements", "公告", ("anns_d",)),
    ("research", "研报", ("report_rc", "research_report")),
    ("news", "新闻", ("news", "major_news")),
)


def _cached_trade_cal() -> pd.DataFrame | None:
    """只读本地交易日历；面板/夜间校验不允许因为读状态而联网。"""

    try:
        cal = pd.read_parquet(CAL_PATH)
    except (OSError, ValueError, KeyError):
        return None
    if "cal_date" not in cal.columns or "is_open" not in cal.columns:
        return None
    cal = cal.copy()
    cal["cal_date"] = pd.to_datetime(cal["cal_date"], errors="coerce")
    cal["is_open"] = pd.to_numeric(cal["is_open"], errors="coerce").fillna(0)
    return cal.dropna(subset=["cal_date"])


def _resolve_now(today: str | pd.Timestamp | None) -> pd.Timestamp:
    """面板/校验的“现在”：显式日期视为收盘后，带时间的值保留盘中语义。"""

    if today is None:
        return pd.Timestamp.now()
    value = pd.Timestamp(today)
    if value == value.normalize():
        return value.replace(hour=15)
    return value


def _expected_trade_date(
    today: str | pd.Timestamp,
    cal: pd.DataFrame | None,
    *,
    now: str | pd.Timestamp | None = None,
) -> pd.Timestamp:
    """最近一个应有行情的交易日；无本地日历时退回工作日近似（不联网）。

    盘中（15:00 前）当天日线尚未收盘，不能把今天算作“应有数据”，否则
    09:30–15:00 整张新鲜度面板会误报 stale；15:00 整开始按当日要求。
    """

    stamp = pd.Timestamp(now if now is not None else today)
    cutoff = stamp.normalize()
    if now is not None and stamp.hour < 15:
        cutoff -= pd.Timedelta(days=1)
    if cal is not None and not cal.empty:
        open_days = cal.loc[cal["is_open"] == 1, "cal_date"]
        open_days = open_days[open_days <= cutoff]
        if len(open_days):
            return pd.Timestamp(open_days.max()).normalize()
    fallback = cutoff
    while fallback.weekday() >= 5:
        fallback -= pd.Timedelta(days=1)
    return fallback


def _gap_days(
    latest: pd.Timestamp | None,
    expected: pd.Timestamp | None,
    cal: pd.DataFrame | None,
) -> int | None:
    if latest is None or expected is None:
        return None
    latest = pd.Timestamp(latest).normalize()
    expected = pd.Timestamp(expected).normalize()
    if latest >= expected:
        return 0
    if cal is not None and not cal.empty:
        mask = (
            (cal["is_open"] == 1)
            & (cal["cal_date"] > latest)
            & (cal["cal_date"] <= expected)
        )
        return int(mask.sum())
    return int(
        np.busday_count(
            (latest + pd.Timedelta(days=1)).date(),
            (expected + pd.Timedelta(days=1)).date(),
        )
    )


def _dataset_latest(adj: str | None) -> pd.Timestamp | None:
    """从 dataset 分区目录读取实际最新交易日；不读 parquet、不联网。"""

    latest: pd.Timestamp | None = None
    for path in _dataset_root(adj).glob("build=*/trade_date=*"):
        value = _parse_timestamp(path.name.split("=", 1)[-1])
        if value is not None and (latest is None or value > latest):
            latest = value
    return latest


def _scan_daily_meta(adj: str | None) -> tuple[pd.Timestamp | None, pd.Timestamp | None, int]:
    """逐股缓存兜底：返回（实际最新交易日、抓取日、文件数）。"""

    tail = f"_{_cache_suffix(adj)}.parquet"
    latest: pd.Timestamp | None = None
    fetched: pd.Timestamp | None = None
    files = 0
    for path in DAILY_DIR.glob(f"*{tail}"):
        files += 1
        try:
            dates = pd.read_parquet(path, columns=["trade_date"])
        except (OSError, ValueError, KeyError, TypeError):
            dates = pd.DataFrame()
        if not dates.empty:
            value = _parse_timestamp(pd.to_datetime(dates["trade_date"]).max())
            if value is not None and (latest is None or value > latest):
                latest = value
        meta = _read_meta(path.with_suffix(".json"))
        fetched_at = _parse_timestamp(meta.get("fetched_at"))
        if fetched_at is not None and (fetched is None or fetched_at > fetched):
            fetched = fetched_at
    return latest, fetched, files


def _daily_freshness_row(
    adj: str | None,
    *,
    expected: pd.Timestamp,
    cal: pd.DataFrame | None,
    checked_at: str,
) -> dict[str, Any]:
    key = _adj_key(adj)
    source = f"daily:{key}"
    record = degraded_sources().get(source)
    meta = _read_dataset_meta(adj)
    latest: pd.Timestamp | None = None
    gap_codes: int | None = None
    details: list[str] = []

    if meta.get("end_eff"):
        latest = _dataset_latest(adj) or _parse_timestamp(meta.get("end_eff"))
        details.append(
            f"dataset build={meta.get('build')} built={meta.get('built_at')} "
            f"codes={meta.get('codes')} rows={meta.get('rows')}"
        )
        gap_codes = int(meta.get("skipped") or 0) + len(meta.get("excluded") or [])
        if not meta.get("usable", True):
            details.append("数据集不可用")
    else:
        latest, fetched, files = _scan_daily_meta(adj)
        details.append(f"逐股缓存 {files} 个文件")
        if fetched is not None:
            details.append(f"最近抓取 {_format_latest(fetched)}")
        if latest is not None:
            details.append("最新时间取缓存请求末日")

    if gap_codes:
        details.append(f"缺口 {gap_codes} 只（skipped/excluded）")
    degraded = bool(record)
    if record:
        details.append(f"降级自 {record.get('since')}：{record.get('reason')}")
    if latest is None:
        status = "missing"
    elif degraded:
        status = "degraded"
    elif latest.normalize() < expected:
        status = "stale"
    else:
        status = "ok"

    return {
        "source": source,
        "kind": "market",
        "label": f"日线 {key}",
        "latest": None if latest is None else _format_latest(latest),
        "expected": _format_latest(expected),
        "gap_days": _gap_days(latest, expected, cal),
        "status": status,
        "degraded": degraded,
        "detail": "；".join(details),
        "checked_at": checked_at,
    }


def _index_freshness_row(
    *,
    expected: pd.Timestamp,
    cal: pd.DataFrame | None,
    checked_at: str,
) -> dict[str, Any]:
    ts_code = "000300.SH"
    source = f"index_daily:{ts_code}"
    record = degraded_sources().get(source)
    # 成功路径（含今日缓存）都视为恢复；降级只在失败分支登记。
    path = DAILY_DIR / f"{ts_code.replace('.', '_')}_index.parquet"
    latest: pd.Timestamp | None = None
    details: list[str] = []
    if path.exists():
        try:
            dates = pd.read_parquet(path, columns=["trade_date"])
            if not dates.empty:
                latest = _parse_timestamp(dates["trade_date"].max())
        except (OSError, ValueError, KeyError, TypeError):
            details.append("指数缓存不可读")
    if latest is None:
        details.append("无指数缓存")
    else:
        fetched = _read_meta(path.with_suffix(".json")).get("fetched_at")
        details.append(f"最近抓取 {fetched or '未知'}")
    if record:
        details.append(f"降级：{record.get('reason')}")
    degraded = bool(record)
    if latest is None:
        status = "missing"
    elif degraded:
        status = "degraded"
    elif latest.normalize() < expected:
        status = "stale"
    else:
        status = "ok"
    return {
        "source": source,
        "kind": "market",
        "label": "指数 沪深300",
        "latest": None if latest is None else _format_latest(latest),
        "expected": _format_latest(expected),
        "gap_days": _gap_days(latest, expected, cal),
        "status": status,
        "degraded": degraded,
        "detail": "；".join(details),
        "checked_at": checked_at,
    }


def _calendar_freshness_row(
    cal: pd.DataFrame | None,
    *,
    expected: pd.Timestamp,
    checked_at: str,
) -> dict[str, Any]:
    if cal is None or cal.empty:
        return {
            "source": "calendar",
            "kind": "reference",
            "label": "交易日历",
            "latest": None,
            "expected": _format_latest(expected),
            "gap_days": None,
            "status": "missing",
            "degraded": False,
            "detail": "本地 trade_cal.parquet 缺失或不可读",
            "checked_at": checked_at,
        }
    latest = pd.Timestamp(cal["cal_date"].max()).normalize()
    status = "ok" if latest >= expected else "stale"
    return {
        "source": "calendar",
        "kind": "reference",
        "label": "交易日历",
        "latest": _format_latest(latest),
        "expected": _format_latest(expected),
        "gap_days": _gap_days(latest, expected, cal),
        "status": status,
        "degraded": False,
        "detail": f"覆盖 {latest}，共 {len(cal)} 行；日历覆盖不足会阻塞新鲜度判定",
        "checked_at": checked_at,
    }


def _api_freshness_row(
    api: str,
    record: Mapping[str, Any],
    *,
    checked_at: str,
) -> dict[str, Any]:
    """把 Tushare 接口健康状态展开成面板行，暴露熔断/告警/最近错误。"""

    circuit_open = bool(record.get("circuit_open_until"))
    consecutive = int(record.get("consecutive_failures") or 0)
    degraded = circuit_open or consecutive > 0
    latest = _parse_timestamp(record.get("last_success_at"))
    details = [
        (
            f"调用={int(record.get('calls') or 0)} 成功={int(record.get('successes') or 0)} "
            f"失败={int(record.get('failures') or 0)} 参数错误={int(record.get('param_errors') or 0)} "
            f"重试={int(record.get('retries') or 0)} 连续失败={consecutive}"
        )
    ]
    if record.get("last_error"):
        details.append(f"最近错误：{record['last_error']}")
    if circuit_open:
        details.append(f"熔断至 {record['circuit_open_until']}（告警见 tushare_health.json）")
    return {
        "source": f"api:{api}",
        "kind": "api",
        "label": f"接口 {api}",
        "latest": None if latest is None else _format_latest(latest),
        "expected": "",
        "gap_days": None,
        "status": "degraded" if degraded else ("ok" if latest is not None else "missing"),
        "degraded": degraded,
        "detail": "；".join(details),
        "checked_at": checked_at,
    }


def _pull_freshness_row(
    source: str,
    label: str,
    apis: tuple[str, ...],
    *,
    expected: pd.Timestamp,
    cal: pd.DataFrame | None,
    checked_at: str,
) -> dict[str, Any]:
    from . import events as event_store

    snapshot = health_snapshot()
    records = [
        snapshot.get("api", {}).get(api)
        for api in apis
        if snapshot.get("api", {}).get(api)
    ]
    success_times = [
        _parse_timestamp(record.get("last_success_at")) for record in records
    ]
    failure_times = [
        _parse_timestamp(record.get("last_failure_at")) for record in records
    ]
    successes_at: list[pd.Timestamp] = [
        value for value in success_times if value is not None
    ]
    failures_at: list[pd.Timestamp] = [
        value for value in failure_times if value is not None
    ]
    latest_api = max(successes_at) if successes_at else None
    last_failure = max(failures_at) if failures_at else None
    failures = sum(int(record.get("failures") or 0) for record in records)
    successes = sum(int(record.get("successes") or 0) for record in records)
    retries = sum(int(record.get("retries") or 0) for record in records)
    param_errors = sum(int(record.get("param_errors") or 0) for record in records)
    open_circuits = set(snapshot.get("open_circuits") or [])
    record = degraded_sources().get(source)
    content = event_store.event_freshness().get(source)

    recent_failed = bool(
        last_failure is not None
        and (latest_api is None or last_failure >= latest_api)
        and any(int(item.get("consecutive_failures") or 0) > 0 for item in records)
    )
    degraded = bool(record) or bool(open_circuits.intersection(apis)) or recent_failed
    last_error = next(
        (
            record_item.get("last_error")
            for record_item in sorted(
                records,
                key=lambda item: item.get("last_failure_at") or "",
                reverse=True,
            )
            if record_item.get("last_error")
        ),
        None,
    )

    details = [
        (
            f"接口={','.join(apis)} 成功={successes} 失败={failures} "
            f"参数错误={param_errors} 重试={retries}"
        )
    ]
    if content:
        latest = _parse_timestamp(content.get("latest"))
        last_rows = int(content.get("last_rows") or 0)
        details.append(
            f"内容最新={_format_latest(latest) if latest is not None else '无'}"
            f" 本次拉取={last_rows} 行 拉取时间={content.get('at') or '未知'}"
        )
        if degraded:
            status = "degraded"
        elif last_rows == 0:
            # 接口成功但没有新内容：既不是 ok（会假装今天有数据），也不该报错。
            status = "idle"
        elif latest is None:
            status = "idle"
        elif latest.normalize() < expected:
            status = "stale"
        else:
            status = "ok"
    else:
        # 尚未接入内容级时间戳：回退到接口成功时间，并明确标注不是内容时间。
        latest = latest_api
        details.append("无内容时间戳，回退接口成功时间（内容新鲜度 unknown）")
        if not records:
            # 没有接口健康记录 = 从未成功/失败拉取，和“接口成功但缺内容时间戳”
            # 是两种不同状态，不能都叫 unknown。
            status = "degraded" if degraded else "missing"
        elif latest is None:
            status = "degraded" if degraded else "missing"
        elif degraded:
            status = "degraded"
        elif latest.normalize() < expected:
            status = "stale"
        else:
            status = "unknown"

    if record:
        details.append(f"降级：{record.get('reason')}")
    if last_error:
        details.append(f"最近错误：{last_error}")
    return {
        "source": source,
        "kind": "pull",
        "label": label,
        "latest": None if latest is None else _format_latest(latest),
        "expected": _format_latest(expected),
        "gap_days": _gap_days(latest, expected, cal),
        "status": status,
        "degraded": degraded,
        "detail": "；".join(details),
        "checked_at": checked_at,
    }


def data_freshness_panel(
    today: str | pd.Timestamp | None = None,
) -> pd.DataFrame:
    """数据新鲜度面板：各源最新时间、交易缺口与降级状态。

    **只读本地状态**：日线缓存/dataset 元数据、交易日历、Tushare 健康状态、
    降级登记；不调用 Tushare、不重复抓数，也不读取论文面板 v2。
    返回值列见 :data:`FRESHNESS_COLUMNS`；``status`` 取
    ``ok|stale|degraded|missing|unknown|idle``。``idle`` 表示接口成功但本次
    没有新内容（例如公告/研报区间内 0 行），不是故障。
    """

    now = _resolve_now(today)
    cal = _cached_trade_cal()
    expected = _expected_trade_date(now, cal, now=now)
    checked_at = _now_iso()
    rows = [
        _daily_freshness_row(adj, expected=expected, cal=cal, checked_at=checked_at)
        for adj in ("qfq", "hfq", None)
    ]
    rows.append(
        _index_freshness_row(expected=expected, cal=cal, checked_at=checked_at)
    )
    rows.append(
        _calendar_freshness_row(cal, expected=expected, checked_at=checked_at)
    )
    rows.extend(
        _pull_freshness_row(
            source,
            label,
            apis,
            expected=expected,
            cal=cal,
            checked_at=checked_at,
        )
        for source, label, apis in _PULL_SOURCES
    )
    for api, record in sorted(health_snapshot().get("api", {}).items()):
        if isinstance(record, dict):
            rows.append(_api_freshness_row(api, record, checked_at=checked_at))
    return pd.DataFrame(rows, columns=FRESHNESS_COLUMNS)


def backup_daily_cache(
    *,
    dest: str | Path | None = None,
    keep: int = 3,
    now: str | pd.Timestamp | None = None,
) -> dict[str, Any]:
    """复制 ``DAILY_DIR`` 到备份目录并保留最近 ``keep`` 份（夜间任务调用）。

    默认排除 ``_dataset``：分区数据集可由日线缓存重建，备份它既膨胀又可能
    在恢复时把旧 build 一起带回来；逐股 parquet 才是事实源。
    """

    source = Path(DAILY_DIR)
    if not source.exists():
        return {"created": False, "reason": f"日线缓存目录不存在：{source}"}
    stamp = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    dest_dir = Path(dest) if dest is not None else source.parent / "backups" / "daily"
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"daily-{stamp.strftime('%Y%m%d-%H%M%S')}"
    suffix = 1
    while target.exists():
        suffix += 1
        target = dest_dir / f"daily-{stamp.strftime('%Y%m%d-%H%M%S')}-{suffix}"
    partial = dest_dir / f".{target.name}.partial"
    if partial.exists():
        shutil.rmtree(partial, ignore_errors=True)
    try:
        shutil.copytree(
            source,
            partial,
            ignore=shutil.ignore_patterns("_dataset"),
        )
        os.replace(partial, target)
    except OSError as exc:
        shutil.rmtree(partial, ignore_errors=True)
        return {"created": False, "reason": f"备份失败：{exc}"}

    backups = sorted(
        (
            path
            for path in dest_dir.iterdir()
            if path.is_dir() and path.name.startswith("daily-")
        ),
        key=lambda path: path.name,
    )
    removed: list[str] = []
    for old in backups[: max(0, len(backups) - max(1, int(keep)))]:
        shutil.rmtree(old, ignore_errors=True)
        removed.append(str(old))
    file_paths = [path for path in target.rglob("*") if path.is_file()]
    return {
        "created": True,
        "path": str(target),
        "files": len(file_paths),
        "bytes": sum(path.stat().st_size for path in file_paths),
        "removed": removed,
    }


def _check_market_cache() -> tuple[dict[str, Any], list[dict[str, str]]]:
    """校验逐股行情缓存的关键列/空值/重复日期与复权元数据。"""

    issues: list[dict[str, str]] = []
    files = 0
    rows = 0
    codes: set[str] = set()
    required = ("ts_code", "trade_date", "open", "high", "low", "close")
    for path in sorted(DAILY_DIR.glob("*.parquet")):
        files += 1
        try:
            frame = pd.read_parquet(path)
        except (OSError, ValueError, KeyError) as exc:
            files -= 1
            issues.append(
                {
                    "severity": "error",
                    "section": "market",
                    "message": f"{path.name} 不可读：{exc}",
                }
            )
            continue
        if frame.empty:
            issues.append(
                {
                    "severity": "error",
                    "section": "market",
                    "message": f"{path.name} 是空表",
                }
            )
            continue
        missing = [column for column in required if column not in frame.columns]
        if missing:
            issues.append(
                {
                    "severity": "error",
                    "section": "market",
                    "message": f"{path.name} 缺少关键列 {missing}",
                }
            )
            continue
        rows += len(frame)
        codes.update(str(code) for code in frame["ts_code"].dropna().unique())
        if frame["close"].isna().any():
            issues.append(
                {
                    "severity": "error",
                    "section": "market",
                    "message": f"{path.name} close 存在空值",
                }
            )
        if frame.duplicated(["ts_code", "trade_date"]).any():
            issues.append(
                {
                    "severity": "warning",
                    "section": "market",
                    "message": f"{path.name} 存在重复 (ts_code, trade_date)",
                }
            )
        if path.name.endswith(("_qfq_v3.parquet", "_hfq_v3.parquet")):
            meta = _read_meta(path.with_suffix(".json"))
            if meta.get("base_factor") is None or not meta.get("adj_base"):
                issues.append(
                    {
                        "severity": "warning",
                        "section": "market",
                        "message": f"{path.name} 缺少可自证的复权基准（base_factor/adj_base）",
                    }
                )
    return {"files": files, "rows": rows, "codes": len(codes)}, issues


def _check_datasets() -> tuple[dict[str, Any], list[dict[str, str]]]:
    issues: list[dict[str, str]] = []
    sections: dict[str, Any] = {}
    for adj in ("qfq", "hfq", None):
        status = dataset_status(adj)
        key = _adj_key(adj)
        sections[key] = {
            "available": status.get("available"),
            "usable": status.get("usable"),
            "build": status.get("build"),
            "end_eff": status.get("end_eff"),
            "codes": status.get("codes"),
            "skipped": status.get("skipped"),
        }
        if not status.get("available"):
            issues.append(
                {
                    "severity": "warning",
                    "section": "dataset",
                    "message": f"{key} 分区数据集未构建",
                }
            )
            continue
        if not status.get("usable"):
            issues.append(
                {
                    "severity": "warning",
                    "section": "dataset",
                    "message": f"{key} 数据集存在不可用缺口（stale/unfetchable）",
                }
            )
        if status.get("version") != DATASET_VERSION:
            issues.append(
                {
                    "severity": "warning",
                    "section": "dataset",
                    "message": f"{key} 数据集版本 {status.get('version')} != {DATASET_VERSION}",
                }
            )
    return sections, issues


def nightly_integrity_check(
    *,
    today: str | pd.Timestamp | None = None,
    backup: bool = False,
    backup_keep: int = 3,
    client: TushareClient | None = None,
    probe: bool = False,
) -> dict[str, Any]:
    """夜间完整性校验：行情缓存/分区数据集/公告/研报/交易日历，可选备份。

    - 默认只读本地状态（``probe=False``），不阻塞推荐主流程；
    - ``probe=True`` 时用 ``client`` 实际抽查 ``anns_d``/``report_rc`` 关键接口；
    - ``backup=True`` 时复制日线缓存并按 ``backup_keep`` 保留最近几份；
    - 返回 ``status=ok|warn|fail`` 与逐条 ``issues``，供调度器告警。
    """

    now = _resolve_now(today)
    cal = _cached_trade_cal()
    expected = _expected_trade_date(now, cal, now=now)
    checked_at = _now_iso()
    issues: list[dict[str, str]] = []
    sections: dict[str, Any] = {}

    calendar_rows = 0 if cal is None else len(cal)
    sections["calendar"] = {
        "available": cal is not None,
        "rows": calendar_rows,
        "latest": None if cal is None or cal.empty else _format_latest(cal["cal_date"].max()),
    }
    if cal is None or cal.empty:
        issues.append(
            {
                "severity": "error",
                "section": "calendar",
                "message": "交易日历缺失或不可读",
            }
        )
    elif _gap_days(pd.Timestamp(cal["cal_date"].max()), expected, cal):
        issues.append(
            {
                "severity": "warning",
                "section": "calendar",
                "message": f"交易日历未覆盖到 {expected:%Y-%m-%d}",
            }
        )

    market, market_issues = _check_market_cache()
    sections["market"] = market
    issues.extend(market_issues)
    datasets, dataset_issues = _check_datasets()
    sections["datasets"] = datasets
    issues.extend(dataset_issues)

    panel = data_freshness_panel(today=now)
    for row in panel.loc[panel["kind"] == "market"].itertuples(index=False):
        if row.status == "degraded":
            issues.append(
                {
                    "severity": "error",
                    "section": "freshness",
                    "message": f"{row.label} 处于降级状态：{row.detail}",
                }
            )
        elif row.status == "missing":
            issues.append(
                {
                    "severity": "warning",
                    "section": "freshness",
                    "message": f"{row.label} 没有本地数据",
                }
            )
        elif row.status == "stale":
            issues.append(
                {
                    "severity": "warning",
                    "section": "freshness",
                    "message": f"{row.label} 最新 {row.latest} 早于 {row.expected}",
                }
            )
    pull_sections: dict[str, Any] = {}
    for source, label, apis in _PULL_SOURCES:
        row = panel.loc[panel["source"] == source].iloc[0]
        pull_sections[source] = {
            "label": label,
            "status": row["status"],
            "latest": row["latest"],
            "failures": sum(
                int((health_snapshot().get("api", {}).get(api) or {}).get("failures") or 0)
                for api in apis
            ),
        }
        if row["status"] == "missing":
            issues.append(
                {
                    "severity": "warning",
                    "section": source,
                    "message": f"{label}源没有可观测的成功拉取记录（status=missing）",
                }
            )
        elif row["status"] == "unknown":
            issues.append(
                {
                    "severity": "warning",
                    "section": source,
                    "message": (
                        f"{label}源未接入内容时间戳，仅能回退接口成功时间"
                        "（status=unknown，内容新鲜度不可判定）"
                    ),
                }
            )
        elif row["status"] == "degraded":
            issues.append(
                {
                    "severity": "error",
                    "section": source,
                    "message": f"{label}源处于降级状态：{row['detail']}",
                }
            )
        elif row["status"] == "stale":
            issues.append(
                {
                    "severity": "warning",
                    "section": source,
                    "message": f"{label}源最新可观测数据早于 {expected:%Y-%m-%d}",
                }
            )

    api_rows: dict[str, Any] = {}
    for row in panel.loc[panel["kind"] == "api"].itertuples(index=False):
        api_rows[str(row.source).removeprefix("api:")] = {
            "status": row.status,
            "degraded": bool(row.degraded),
            "latest": row.latest,
            "detail": row.detail,
        }
        if row.status == "degraded":
            detail = str(row.detail)
            if "熔断至" in detail:
                issues.append(
                    {
                        "severity": "error",
                        "section": "api",
                        "message": f"{row.label} 已熔断：{detail}",
                    }
                )
            else:
                match = re.search(r"连续失败=(\d+)", detail)
                count = match.group(1) if match else "?"
                issues.append(
                    {
                        "severity": "warning",
                        "section": "api",
                        "message": f"{row.label} 连续失败 {count} 次（未熔断）：{detail}",
                    }
                )
    sections["api"] = api_rows

    if probe:
        if client is None:
            try:
                client = get_client()
            except TushareError as exc:
                issues.append(
                    {
                        "severity": "error",
                        "section": "probe",
                        "message": f"无法创建 Tushare 客户端：{exc}",
                    }
                )
                client = None
        if client is not None:
            sample = "000001.SZ"
            start = (expected - pd.Timedelta(days=7)).strftime("%Y%m%d")
            end = expected.strftime("%Y%m%d")
            probes: dict[str, Any] = {}
            for api in ("anns_d", "report_rc"):
                try:
                    frame = client.query(
                        api, ts_code=sample, start_date=start, end_date=end
                    )
                except TushareError as exc:
                    probes[api] = {"ok": False, "error": str(exc)}
                    issues.append(
                        {
                            "severity": "error",
                            "section": "probe",
                            "message": f"{api} 抽查失败：{exc}",
                        }
                    )
                    continue
                # 0 行不代表接口故障：该样本区间可能确实没有公告/研报。
                probes[api] = {
                    "ok": True,
                    "rows": len(frame),
                    "empty": bool(frame.empty),
                }
            pull_sections["probe"] = {"sample": sample, "start": start, "end": end, **probes}
    sections["pull"] = pull_sections

    backup_result: dict[str, Any] | None = None
    if backup:
        backup_result = backup_daily_cache(keep=backup_keep)
        sections["backup"] = backup_result
        if not backup_result.get("created"):
            issues.append(
                {
                    "severity": "error",
                    "section": "backup",
                    "message": f"日线缓存备份失败：{backup_result.get('reason')}",
                }
            )
    else:
        sections["backup"] = {"created": False, "reason": "未启用"}

    errors = sum(1 for issue in issues if issue["severity"] == "error")
    warnings = sum(1 for issue in issues if issue["severity"] == "warning")
    status = "fail" if errors else ("warn" if warnings else "ok")
    return {
        "checked_at": checked_at,
        "today": now.strftime("%Y-%m-%d"),
        "expected_latest": expected.strftime("%Y-%m-%d"),
        "status": status,
        "errors": errors,
        "warnings": warnings,
        "sections": sections,
        "issues": issues,
        "panel": panel.to_dict(orient="records"),
        "backup": backup_result,
    }
