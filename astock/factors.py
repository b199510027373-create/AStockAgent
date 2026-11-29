from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from . import pit
from .data import load_daily_panel, load_trade_cal
from .events import stock_basic
from .recommend import parse_universe
from .stats import benjamini_hochberg, effective_n, student_t_p
from .universe import latest_size_map, market_cap_universe, pit_market_cap_universe

FACTORS = {
    "momentum_20": "20日动量",
    "momentum_60": "60日动量",
    "reversal_5": "5日反转",
    "volatility_20": "20日波动",
    "volume_ratio": "量比（20日）",
    "amount_ratio": "成交额比（20日）",
    "amihud_20": "Amihud非流动性",
    "ma_gap_20": "MA20乖离",
    "rsi_14": "RSI14",
    "macd_hist": "MACD柱",
    "atr_pct": "ATR占比",
}
HORIZONS = (5, 20)
# 因子计算依赖的 enrich 派生列：缺任何一列都说明帧没走 data.enrich（不再静默空面板）。
ENRICH_COLUMNS = ("vol_ma20", "ma20", "rsi14", "macd_hist", "atr14")


@dataclass
class FactorResult:
    ic_table: pd.DataFrame
    quantile_table: pd.DataFrame
    ic_series: pd.DataFrame
    panel: pd.DataFrame
    status: str
    horizon: int
    factors: list[str] = field(default_factory=list)
    neutralized: bool = False
    coverage: dict[str, Any] = field(default_factory=dict)
    # 横截面覆盖度摘要：请求/加载/丢弃股票数、每月样本数、缺失率、有效因子样本。
    # 由 run_factor_ic 汇总 load_daily_panel 的覆盖度 + 面板截断丢弃 + compute_ic 的
    # 逐月样本；ic_table 同时带每因子「有效样本」/「缺失率%」，导出 CSV 即可见。


def _normal_p(t: float) -> float:
    return float(2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2)))))


def _factor_matrix(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """按 trade_date 排序后算 11 个因子，返回 (日期轴, 收盘价, 因子矩阵)。

    计算口径与逐列写入 DataFrame 的旧实现完全相同（同样走 pandas 的 shift/rolling），
    只是省掉每只股票 11 次列插入的固定开销——49 只股票时这是面板构建的主要成本。
    """
    x = df.sort_values("trade_date")
    dates_axis = x["trade_date"].to_numpy(dtype="datetime64[ns]")
    close = x["close"]
    closes = close.to_numpy(dtype=float)
    sources = ("vol", "vol_ma20", "amount", "ma20", "rsi14", "macd_hist", "atr14")
    if any(name not in x.columns for name in sources):  # 未 enrich 的帧：因子全 NaN，调仓日全部跳过
        return dates_axis, closes, np.full((len(x), len(FACTORS)), np.nan)
    pct = close.pct_change()
    amount = x["amount"]
    columns = (
        close / close.shift(20) - 1,
        close / close.shift(60) - 1,
        -(close / close.shift(5) - 1),
        pct.rolling(20, min_periods=15).std(),
        x["vol"] / x["vol_ma20"],
        amount / amount.rolling(20, min_periods=15).mean(),
        (pct.abs() / amount.replace(0, np.nan)).rolling(20, min_periods=15).mean() * 1e8,
        close / x["ma20"] - 1,
        x["rsi14"],
        x["macd_hist"],
        x["atr14"] / close,
    )
    matrix = np.column_stack([col.to_numpy(dtype=float) for col in columns])
    return dates_axis, closes, matrix


def build_panel(
    daily_map: dict[str, pd.DataFrame],
    horizon: int = 5,
    rebalance: int = 5,
    industry_map: dict[str, str] | None = None,
    size_map: dict[str, float] | None = None,
    universe_by_date: dict[pd.Timestamp, set[str]] | None = None,
    size_by_date: dict[pd.Timestamp, dict[str, float]] | None = None,
    industry_by_date: dict[pd.Timestamp, dict[str, str]] | None = None,
) -> pd.DataFrame:
    if not daily_map:
        return pd.DataFrame()
    # 未 enrich 的帧会让每个调仓日都因因子 NaN 被跳过、最后静默返回空面板
    # （旧实现是 KeyError）。误用（如 load_daily_panel(enrich_frames=False)）
    # 必须显式报错，否则 IC 页只会显示空结果，无法区分「没样本」与「没 enrich」。
    for code, frame in daily_map.items():
        if frame is None or frame.empty:
            continue
        missing = [name for name in ENRICH_COLUMNS if name not in frame.columns]
        if missing:
            raise ValueError(
                f"build_panel 需要 enrich 后的帧：{code} 缺少 {missing}；"
                "请用 load_daily_panel(..., enrich_frames=True) 或 data.enrich 后再构建面板。"
            )
    # 逐 (调仓日, 股票) 的 O(rows) 布尔索引是这里的历史瓶颈：49 只 × 上百个调仓日
    # 会把同一份 time×factor 面板扫上千遍。改为每只股票预计算一次 numpy 轴，
    # 调仓日用 searchsorted 做 O(log n) 定位；取到的行、收益与原来逐值一致。
    axes: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    all_dates: set[pd.Timestamp] = set()
    for code, df in daily_map.items():
        if df is None or len(df) < 80:
            continue
        x = df.sort_values("trade_date")
        dates_axis, closes, matrix = _factor_matrix(x)
        axes[code] = (dates_axis, closes, matrix)
        all_dates |= set(x["trade_date"].tail(250 * 3))
    if not axes or not all_dates:
        return pd.DataFrame()

    date_values = sorted(all_dates)
    date_values = date_values[60:]
    date_values = date_values[:: max(1, int(rebalance))]
    rows = []
    membership_dates = sorted(universe_by_date) if universe_by_date else []
    membership = universe_by_date or {}
    column_order = list(FACTORS)
    for date in date_values:
        date = pd.Timestamp(date)
        stamp = date.to_datetime64()
        allowed = None
        current_sizes = size_map or {}
        current_industry = industry_map or {}
        if membership_dates:
            past = [d for d in membership_dates if d <= date]
            if not past:
                continue
            mdate = past[-1]
            allowed = membership.get(mdate, set())
            current_sizes = (size_by_date or {}).get(mdate, current_sizes)
            current_industry = (industry_by_date or {}).get(mdate, current_industry)
        for code in axes:
            if allowed is not None and code not in allowed:
                continue
            dates_axis, closes, matrix = axes[code]
            # 因子取“<= date 的最后一根 bar”（原 df.index[df.trade_date <= date][-1]）
            pos = int(np.searchsorted(dates_axis, stamp, side="right")) - 1
            if pos < 0:
                continue
            # 收益要求 date 当天恰有一根 bar（原 track._forward_return 的精确匹配）
            entry = int(np.searchsorted(dates_axis, stamp, side="left"))
            if entry >= len(dates_axis) or dates_axis[entry] != stamp:
                continue
            exit_pos = entry + horizon
            if exit_pos >= len(dates_axis):
                continue
            base = float(closes[entry])
            if not base or not math.isfinite(base):
                continue
            fwd = float(closes[exit_pos]) / base - 1
            if not math.isfinite(fwd):
                continue
            values = matrix[pos]
            if not np.all(np.isfinite(values)):
                continue
            item = {
                "date": date,
                "code": code,
                "fwd": fwd,
                "industry": current_industry.get(code, "其他") or "其他",
                "size": current_sizes.get(code, np.nan),
            }
            item.update(zip(column_order, (float(v) for v in values)))
            rows.append(item)
    return pd.DataFrame(rows)


def _rank_corr(x, y) -> float | None:
    xs = pd.Series(x, dtype=float).rank(method="average")
    ys = pd.Series(y, dtype=float).rank(method="average")
    if xs.std(ddof=0) == 0 or ys.std(ddof=0) == 0:
        return None
    value = xs.corr(ys)
    return float(value) if pd.notna(value) else None


def _rank_ic(values: pd.Series, fwd: pd.Series) -> float | None:
    x = pd.to_numeric(values, errors="coerce")
    y = pd.to_numeric(fwd, errors="coerce")
    mask = x.notna() & y.notna()
    if mask.sum() < 10:
        return None
    x = x[mask].rank(method="average")
    y = y[mask].rank(method="average")
    if x.std(ddof=0) == 0 or y.std(ddof=0) == 0:
        return None
    return float(x.corr(y))


def _neutralize(sub: pd.DataFrame, factor: str) -> pd.Series:
    """横截面残差：对行业哑变量 + log(市值) 回归，取残差。"""
    y = pd.to_numeric(sub[factor], errors="coerce")
    mask = y.notna() & sub["fwd"].notna()
    if mask.sum() < 20 or "industry" not in sub.columns:
        return y
    industry = sub.loc[mask, "industry"].fillna("其他").astype(str)
    dummies = pd.get_dummies(industry, drop_first=True, dtype=float)
    size = pd.to_numeric(sub.loc[mask, "size"], errors="coerce").clip(lower=1)
    log_size = np.log(size)
    med = log_size.median()
    log_size = log_size.fillna(med if pd.notna(med) else 0.0)
    X = pd.concat([dummies, log_size.rename("log_size")], axis=1)
    X.insert(0, "const", 1.0)
    X = X.fillna(0.0)
    try:
        beta = np.linalg.lstsq(X.to_numpy(dtype=float), y[mask].to_numpy(dtype=float), rcond=None)[0]
        resid = y[mask].to_numpy(dtype=float) - X.to_numpy(dtype=float) @ beta
        out = pd.Series(np.nan, index=sub.index)
        out.loc[mask] = resid
        return out
    except (np.linalg.LinAlgError, ValueError, TypeError):  # 回归退化（共线/样本不足）时返回原始 y
        return y


def compute_ic(
    panel: pd.DataFrame,
    horizon: int = 5,
    neutralize: bool = True,
    rebalance: int = 5,
    coverage: dict[str, Any] | None = None,
) -> FactorResult:
    if panel is None or panel.empty:
        raise ValueError("因子面板为空：股票数量或历史长度不足")
    panel = panel.dropna(subset=["fwd"]).copy()
    active = [
        f for f in FACTORS
        if f in panel.columns and panel[f].notna().sum() >= 10
    ]
    if not active:
        raise ValueError("因子面板中没有可用因子列")
    sample_rows = len(panel)
    panel_codes = int(panel["code"].nunique()) if "code" in panel.columns else 0
    factor_mask = panel[active].notna()
    valid_samples = int(factor_mask.any(axis=1).sum())
    total_cells = sample_rows * len(active)
    missing_rate = 1.0 - (int(factor_mask.to_numpy().sum()) / total_cells) if total_cells else 0.0
    monthly: list[dict[str, Any]] = []
    if "date" in panel.columns:
        for period, sub in panel.groupby(panel["date"].dt.to_period("M")):
            monthly.append(
                {
                    "月份": str(period),
                    "样本数": len(sub),
                    "有效因子样本": int(sub[active].notna().any(axis=1).sum()),
                }
            )
    stats: dict[str, Any] = dict(coverage or {})
    stats.setdefault("requested_codes", panel_codes)
    stats.setdefault("loaded_codes", panel_codes)
    stats.setdefault("dropped_codes", 0)
    stats.setdefault("dropped", [])
    stats.update(
        panel_codes=panel_codes,
        sample_rows=sample_rows,
        valid_factor_samples=valid_samples,
        missing_rate=round(missing_rate, 4),
        monthly=monthly,
    )
    ic_series = pd.DataFrame(index=sorted(panel["date"].unique()))
    quantile_records: dict[str, list[pd.Series]] = {f: [] for f in active}
    rows = []
    overlap = max(1, math.ceil(horizon / max(1, int(rebalance))))

    for factor in active:
        ics = []
        valid = int(panel[factor].notna().sum())
        for date, sub in panel.groupby("date"):
            sub = sub.dropna(subset=[factor, "fwd"])
            if len(sub) < 10:
                continue
            values = _neutralize(sub, factor) if neutralize else sub[factor]
            ic = _rank_ic(values, sub["fwd"])
            if ic is None or not math.isfinite(ic):
                continue
            ics.append((date, ic))
            rank = values.rank(method="first")
            try:
                buckets = pd.qcut(rank, 5, labels=False, duplicates="drop")
            except (ValueError, TypeError):  # 分位切分退化（样本过少/重复值）时跳过该期
                continue
            q = sub.groupby(buckets)["fwd"].mean().reindex(range(5))
            if q.notna().sum() >= 3:
                quantile_records[factor].append(q)

        if ics:
            series = pd.Series(dict(ics))
            ic_series[factor] = series
            arr = series.dropna().to_numpy(dtype=float)
            mean = float(arr.mean())
            std = float(arr.std(ddof=1)) if len(arr) > 1 else float("nan")
            icir = mean / std if std and math.isfinite(std) else float("nan")
            t = mean / (std / math.sqrt(len(arr))) if std and math.isfinite(std) else float("nan")
            eff = effective_n(len(arr), overlap)
            p_value = student_t_p(t, max(1.0, eff - 1)) if eff >= 10 and math.isfinite(t) else None
            rows.append(
                {
                    "因子": FACTORS[factor],
                    "IC均值": round(mean, 4),
                    "IC标准差": round(std, 4) if math.isfinite(std) else None,
                    "ICIR": round(icir, 3) if math.isfinite(icir) else None,
                    "IC>0占比%": round(float((arr > 0).mean() * 100), 1),
                    "t值": round(t, 2) if math.isfinite(t) else None,
                    "p值": round(p_value, 4) if p_value is not None else None,
                    "样本日数": len(arr),
                    "有效独立样本": round(eff, 1),
                    "有效样本": valid,
                    "缺失率%": round((1 - valid / sample_rows) * 100, 1) if sample_rows else None,
                }
            )
        else:
            ic_series[factor] = np.nan
            rows.append(
                {
                    "因子": FACTORS[factor],
                    "IC均值": None,
                    "样本日数": 0,
                    "有效样本": valid,
                    "缺失率%": round((1 - valid / sample_rows) * 100, 1) if sample_rows else None,
                }
            )

    ic_table = pd.DataFrame(rows)
    # 小股票池（每日横截面不足 10 只）时所有因子都走“无 IC”分支，ic_table 只有
    # 因子/IC均值/样本日数/有效样本/缺失率 五列，不能直接按 ICIR 排序。
    if "ICIR" in ic_table.columns:
        ic_table["_abs_icir"] = ic_table["ICIR"].abs().fillna(0)
        ic_table = ic_table.sort_values("_abs_icir", ascending=False).drop(columns=["_abs_icir"]).reset_index(drop=True)
    else:
        ic_table = ic_table.reset_index(drop=True)
    if "p值" in ic_table.columns:
        adjusted = benjamini_hochberg(list(ic_table["p值"]))
        ic_table["p值(BH)"] = [
            round(x, 4) if x is not None and math.isfinite(float(x)) else None
            for x in adjusted
        ]

    qrows = []
    for factor, records in quantile_records.items():
        if not records:
            continue
        qdf = pd.concat(records, axis=1)
        means = qdf.mean(axis=1)
        long_short = means.get(4, np.nan) - means.get(0, np.nan)
        mono = _rank_corr(means.values, np.arange(len(means)))
        qrows.append(
            {
                "因子": FACTORS[factor],
                "Q1(低)": round(float(means.get(0, np.nan)) * 100, 2),
                "Q2": round(float(means.get(1, np.nan)) * 100, 2),
                "Q3": round(float(means.get(2, np.nan)) * 100, 2),
                "Q4": round(float(means.get(3, np.nan)) * 100, 2),
                "Q5(高)": round(float(means.get(4, np.nan)) * 100, 2),
                "Q5-Q1%": round(float(long_short) * 100, 2),
                "单调性": round(float(mono), 3) if mono is not None and math.isfinite(float(mono)) else None,
                "样本日数": len(records),
            }
        )
    quantile_table = pd.DataFrame(qrows)
    if not quantile_table.empty:
        quantile_table = quantile_table.sort_values("Q5-Q1%", ascending=False).reset_index(drop=True)

    usable = int(ic_table["样本日数"].fillna(0).max()) if not ic_table.empty else 0
    max_eff = float(ic_table["有效独立样本"].fillna(0).max()) if "有效独立样本" in ic_table.columns and not ic_table.empty else 0.0
    neutral_text = "行业+市值中性化" if neutralize else "原始因子"
    status = (
        f"因子 {len(active)} 个 · {neutral_text} · "
        f"覆盖度 请求 {stats['requested_codes']} / 加载 {stats['loaded_codes']} / "
        f"丢弃 {stats['dropped_codes']} 只 · "
        f"横截面样本 {sample_rows} 行（有效因子样本 {valid_samples}，"
        f"缺失率 {missing_rate * 100:.1f}%）· "
        f"IC 日数最多 {usable} 天 · 重叠倍数 {overlap} · 有效独立样本最多 {max_eff:.1f} · "
        f"前向窗口 T+{horizon}。"
    )
    if max_eff < 10:
        status += " 有效独立样本 <10，p 值已隐藏。"
    if usable == 0:
        status += " 每日横截面不足 10 只股票，IC 未能计算；覆盖度与缺失率仍可见。"
    status += " 股票池较小时 IC 噪声较大，仅作研究。"
    return FactorResult(
        ic_table=ic_table,
        quantile_table=quantile_table,
        ic_series=ic_series,
        panel=panel,
        status=status,
        horizon=horizon,
        factors=active,
        neutralized=neutralize,
        coverage=stats,
    )


def coverage_frames(coverage: dict[str, Any] | None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """把 :attr:`FactorResult.coverage` 转成 UI/CSV 用的两张表。

    返回 ``(摘要, 按月样本)``：摘要为「指标/数值」两列（含请求/加载/丢弃股票数、
    面板股票数与样本行数、有效因子样本、缺失率、丢弃明细）；按月份表为
    ``月份/样本数/有效因子样本``。覆盖度缺失（如直接调用 ``compute_ic``）时返回空表。
    """
    if not coverage:
        return pd.DataFrame(), pd.DataFrame()
    labels = {
        "requested_codes": "请求股票数",
        "loaded_codes": "加载股票数",
        "dropped_codes": "丢弃股票数",
        "panel_codes": "入面板股票数",
        "sample_rows": "面板样本行数",
        "valid_factor_samples": "有效因子样本",
        "missing_rate": "因子值缺失率",
    }
    rows = [
        {"指标": labels[key], "数值": coverage.get(key)}
        for key in labels
        if key in coverage
    ]
    dropped = coverage.get("dropped") or []
    if dropped:
        detail = "；".join(
            f"{item.get('code')}: {item.get('reason')}" for item in dropped[:10] if isinstance(item, dict)
        )
        if len(dropped) > 10:
            detail += f"；另 {len(dropped) - 10} 只"
        rows.append({"指标": "丢弃明细", "数值": detail})
    monthly = pd.DataFrame(coverage.get("monthly") or [])
    if not monthly.empty:
        monthly = monthly[["月份", "样本数", "有效因子样本"]]
    return pd.DataFrame(rows), monthly


def run_factor_ic(
    universe_text: str = "",
    years: str = "3年",
    horizon: int = 5,
    rebalance: int = 5,
    universe_mode: str = "自选池",
    neutralize: bool = True,
    progress=None,
) -> FactorResult:
    if progress is not None:
        progress(0.05, desc="读取股票池")
    days = {"1年": 365, "3年": 365 * 3, "5年": 365 * 5}.get(years) or 365 * 5
    cutoff = pd.Timestamp.today() - pd.Timedelta(days=days)
    sizes: dict[str, float] = {}
    membership = None
    size_by_date = None
    industry_by_date = None
    pit_daily = "PIT" in universe_mode
    index_mode = universe_mode in {"PIT沪深300", "PIT中证500", "PIT中证1000"}
    if universe_text.strip():
        codes = parse_universe(universe_text)
    elif index_mode:
        index_code = {
            "PIT沪深300": "000300.SH",
            "PIT中证500": "000905.SH",
            "PIT中证1000": "000852.SH",
        }[universe_mode]
        if progress is not None:
            progress(0.10, desc=f"构建 {universe_mode} 快照")
        snapshot = pit.build_index_snapshot(
            index_code,
            start=(pd.Timestamp.today() - pd.Timedelta(days=days)).strftime("%Y-%m-%d"),
            end=pd.Timestamp.today().strftime("%Y-%m-%d"),
        )
        membership, size_by_date, industry_by_date = pit.snapshot_maps(snapshot)
        codes = sorted(set().union(*membership.values())) if membership else []
    elif pit_daily:
        n = int(re.sub(r"\D", "", universe_mode) or 100)
        cal = load_trade_cal()
        dates = cal[
            (cal["cal_date"] >= cutoff)
            & (cal["cal_date"] <= pd.Timestamp.today())
            & (cal["is_open"] == 1)
        ]["cal_date"].sort_values()
        dates = list(dates[::20])
        if progress is not None:
            progress(0.10, desc=f"构建 PIT 市值前 {n} 股票池")
        union, membership, size_by_date = pit_market_cap_universe(dates, n)
        freq = Counter(code for members in membership.values() for code in members)
        codes = sorted(union, key=lambda c: (-freq.get(c, 0), c))[:400]
    elif universe_mode.startswith("市值前"):
        n = int(re.sub(r"\D", "", universe_mode) or 100)
        codes, sizes = market_cap_universe(n)
    else:
        codes = parse_universe("")
    if not codes:
        raise ValueError("股票池为空")
    year_n = {"1年": 1, "3年": 3, "5年": 5}.get(years, 3)
    if progress is not None:
        progress(0.15, desc=f"加载 {len(codes)} 只股票日线")
    # 横截面面板直接 scan 按 trade_date 分区的数据集，不再逐股 load + concat
    # （plan-20261103-011）；返回同构 dict[str, enriched DataFrame]，口径不变。
    coverage: dict[str, Any] = {}
    diagnostics: list[dict[str, Any]] = []
    daily_map = load_daily_panel(codes, years=year_n, diagnostics=diagnostics, coverage=coverage)
    requested_codes = sorted(set(codes))
    raw_loaded = set(daily_map)
    # 按选择区间截断
    if days:
        daily_map = {
            code: df[df["trade_date"] >= cutoff]
            for code, df in daily_map.items()
            if len(df[df["trade_date"] >= cutoff]) >= 80
        }
    loaded = set(daily_map)
    errors = {
        str(item.get("code")): str(item.get("error") or "")
        for item in diagnostics
        if isinstance(item, dict) and item.get("code")
    }
    dropped = [
        {
            "code": code,
            "reason": errors.get(code)
            or ("区间内可用样本不足 80 行" if code in raw_loaded else "未加载到日线"),
        }
        for code in requested_codes
        if code not in loaded
    ]
    coverage.update(
        requested_codes=len(requested_codes),
        loaded_codes=len(loaded),
        dropped_codes=len(dropped),
        dropped=dropped,
    )
    if not sizes and not pit_daily and not index_mode:
        sizes = latest_size_map() if neutralize else {}
    basic = stock_basic()
    industry_map = dict(zip(basic["ts_code"], basic["industry"].fillna("其他")))
    if progress is not None:
        progress(0.55, desc="构建因子面板")
    panel = build_panel(
        daily_map,
        horizon=horizon,
        rebalance=rebalance,
        industry_map=industry_map,
        size_map=sizes,
        universe_by_date=membership,
        size_by_date=size_by_date,
        industry_by_date=industry_by_date,
    )
    if progress is not None:
        progress(0.75, desc="计算 RankIC 与分层收益")
    result = compute_ic(panel, horizon=horizon, neutralize=neutralize, rebalance=rebalance, coverage=coverage)
    if pit_daily and not index_mode:
        result.status += " 股票池为每个调仓日按总市值选前 N（PIT，仍只含当前仍上市股票）。"
    if index_mode:
        result.status += " 股票池来自 index_weight 历史成分 + stock_basic 退市过滤 + bak_basic 历史行业。"
    if progress is not None:
        progress(1.0, desc="完成")
    return result


def ic_figure(result: FactorResult) -> go.Figure:
    if result.ic_table is None or result.ic_table.empty:
        return go.Figure()
    df = result.ic_table.dropna(subset=["IC均值"]).iloc[::-1]
    colors = ["#EF5350" if v >= 0 else "#26A69A" for v in df["IC均值"]]
    fig = go.Figure(
        go.Bar(
            x=df["IC均值"],
            y=df["因子"],
            orientation="h",
            marker_color=colors,
            text=[f"{v:.3f}" if pd.notna(v) else "" for v in df["IC均值"]],
            textposition="outside",
        )
    )
    fig.add_vline(x=0, line_color="#999", line_width=1)
    fig.update_layout(
        title=f"RankIC 均值（T+{result.horizon}）",
        template="plotly_white",
        height=380,
        margin={"t": 50, "b": 30, "l": 100, "r": 30},
        xaxis_title="IC",
    )
    return fig
