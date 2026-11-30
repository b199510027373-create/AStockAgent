"""因子面板回归测试（plan-20261103-011 的性能改造证据）。

``build_panel`` 为了把 49 只 × 上百个调仓日的面板构建从 ~15s 降到 ~1s，
把逐 (日期, 股票) 的布尔索引换成了 numpy ``searchsorted``。这里用“旧算法”
（逐次 ``df[trade_date <= date].iloc[-1]`` + ``track._forward_return`` 语义）
做逐值对照，防止性能优化改变 IC 输入。

``run_factor_ic`` 的横截面数据源从 ``load_many`` 换成 ``load_daily_panel``
（直接 scan 按 trade_date 分区的数据集），这里用替身锁住调用契约。
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
import pytest

from astock import factors as F
from astock.factors import FACTORS, build_panel

CODES = ("000001.SZ", "600519.SH", "300750.SZ")


def _synthetic_frame(code: str, periods: int = 200, *, enriched: bool = True) -> pd.DataFrame:
    """确定性合成日线（含 enrich 产出的指标列），避免随机性让回归测试飘。"""
    dates = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=periods)
    seed = sum(ord(ch) for ch in code)
    steps = np.arange(periods, dtype=float)
    close = 10 + seed / 10 + steps * 0.05 + np.sin(steps / 7 + seed) * 0.3
    vol = 1_000 + (steps % 11) * 37 + seed
    frame = pd.DataFrame(
        {
            "ts_code": code,
            "trade_date": dates,
            "open": close - 0.1,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
            "pre_close": close - 0.05,
            "vol": vol,
            "amount": vol * close,
        }
    )
    if enriched:
        frame["ma20"] = frame["close"].rolling(20, min_periods=1).mean()
        frame["vol_ma20"] = frame["vol"].rolling(20, min_periods=1).mean()
        frame["rsi14"] = 45.0 + np.cos(steps / 5) * 15
        frame["macd_hist"] = np.sin(steps / 9) * 0.2
        frame["atr14"] = 0.3 + np.abs(np.sin(steps / 4)) * 0.1
    return frame


def _reference_factors(df: pd.DataFrame) -> pd.DataFrame:
    """旧实现：把 11 个因子逐列写回 DataFrame。"""
    x = df.sort_values("trade_date").reset_index(drop=True)
    close = x["close"]
    pct = close.pct_change()
    amount = x["amount"]
    x = x.assign(
        momentum_20=close / close.shift(20) - 1,
        momentum_60=close / close.shift(60) - 1,
        reversal_5=-(close / close.shift(5) - 1),
        volatility_20=pct.rolling(20, min_periods=15).std(),
        volume_ratio=x["vol"] / x["vol_ma20"],
        amount_ratio=amount / amount.rolling(20, min_periods=15).mean(),
        amihud_20=(pct.abs() / amount.replace(0, np.nan)).rolling(20, min_periods=15).mean() * 1e8,
        ma_gap_20=close / x["ma20"] - 1,
        rsi_14=x["rsi14"],
        macd_hist=x["macd_hist"],
        atr_pct=x["atr14"] / close,
    )
    return x


def _reference_panel(
    daily_map: dict[str, pd.DataFrame],
    horizon: int = 5,
    rebalance: int = 5,
    *,
    industry_map: dict[str, str] | None = None,
    universe_by_date: dict[pd.Timestamp, set[str]] | None = None,
) -> pd.DataFrame:
    """旧算法：逐 (调仓日, 股票) 取 ``<= date`` 的最后一行，收益按精确日期入场。"""
    frames = {code: _reference_factors(df) for code, df in daily_map.items() if len(df) >= 80}
    all_dates = sorted({d for frame in frames.values() for d in frame["trade_date"].tail(750)})
    dates = all_dates[60:][:: max(1, int(rebalance))]
    membership_dates = sorted(universe_by_date) if universe_by_date else []
    rows: list[dict[str, Any]] = []
    for date in dates:
        date = pd.Timestamp(date)
        allowed = None
        if membership_dates:
            assert universe_by_date is not None
            past = [d for d in membership_dates if d <= date]
            if not past:
                continue
            allowed = universe_by_date.get(past[-1], set())
        for code, frame in frames.items():
            if allowed is not None and code not in allowed:
                continue
            hist = frame[frame["trade_date"] <= date]
            if hist.empty:
                continue
            row = hist.iloc[-1]
            entry_rows = frame[frame["trade_date"] == date]
            if entry_rows.empty:
                continue
            entry = int(entry_rows.index[0])
            exit_pos = entry + horizon
            if exit_pos >= len(frame):
                continue
            base = float(frame["close"].iloc[entry])
            if not base or not np.isfinite(base):
                continue
            fwd = float(frame["close"].iloc[exit_pos]) / base - 1
            if not np.isfinite(fwd):
                continue
            values = [float(row[name]) for name in FACTORS]
            if not all(np.isfinite(v) for v in values):
                continue
            item: dict[str, Any] = {
                "date": date,
                "code": code,
                "fwd": fwd,
                "industry": (industry_map or {}).get(code, "其他") or "其他",
                "size": np.nan,
            }
            item.update(dict(zip(FACTORS, values)))
            rows.append(item)
    return pd.DataFrame(rows)


@pytest.fixture()
def daily_map() -> dict[str, pd.DataFrame]:
    return {code: _synthetic_frame(code) for code in CODES}


def test_build_panel_matches_reference_algorithm(daily_map: dict[str, pd.DataFrame]) -> None:
    expected = _reference_panel(daily_map, horizon=5, rebalance=5)
    actual = build_panel(daily_map, horizon=5, rebalance=5)

    assert not expected.empty
    assert len(actual) == len(expected)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False, check_exact=False, rtol=1e-12)


def test_build_panel_universe_filter_matches_reference(daily_map: dict[str, pd.DataFrame]) -> None:
    stamps = sorted({d for frame in daily_map.values() for d in frame["trade_date"]})
    universe = {
        pd.Timestamp(stamps[100]): set(CODES[:2]),
        pd.Timestamp(stamps[150]): set(CODES[1:]),
    }
    industry = dict.fromkeys(CODES, "银行")

    expected = _reference_panel(daily_map, universe_by_date=universe, industry_map=industry)
    actual = build_panel(daily_map, industry_map=industry, universe_by_date=universe)

    assert not expected.empty
    assert set(actual["code"]) == set(expected["code"])
    assert set(actual["industry"]) == {"银行"}
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False, check_exact=False, rtol=1e-12)


def test_build_panel_without_enriched_columns_raises() -> None:
    """未 enrich 的帧没有 vol_ma20/rsi14 等指标：显式报错，而不是静默返回空面板。"""
    raw = {code: _synthetic_frame(code, enriched=False) for code in CODES}
    with pytest.raises(ValueError, match="enrich"):
        build_panel(raw)
    assert build_panel({}).empty


def test_run_factor_ic_loads_panel_through_dataset_scan(
    daily_map: dict[str, pd.DataFrame], monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_factor_ic 必须走 ``load_daily_panel``（分区数据集 scan），不再逐股 load_many。"""
    calls: list[dict[str, Any]] = []
    sentinel = object()

    def fake_panel(codes: Any, **kwargs: Any) -> dict[str, pd.DataFrame]:
        calls.append({"codes": list(codes), **kwargs})
        return {code: daily_map[code] for code in codes}

    monkeypatch.setattr(F, "load_daily_panel", fake_panel)
    monkeypatch.setattr(F, "parse_universe", lambda text: list(CODES))
    monkeypatch.setattr(F, "stock_basic", lambda: pd.DataFrame({"ts_code": list(CODES), "industry": ["银行"] * 3}))
    monkeypatch.setattr(F, "compute_ic", lambda *args, **kwargs: sentinel)
    monkeypatch.setattr(F, "build_panel", lambda *args, **kwargs: pd.DataFrame())

    result = F.run_factor_ic(
        universe_text=",".join(CODES),
        years="3年",
        horizon=5,
        rebalance=5,
        universe_mode="自选池",
        neutralize=False,
    )

    assert result is sentinel
    assert calls and calls[0]["codes"] == list(CODES)
    assert calls[0]["years"] == 3


def _coverage_panel(n_codes: int = 12, n_dates: int = 40) -> pd.DataFrame:
    """够宽的横截面面板（每日 ≥10 只），让 IC 与覆盖度都有真实样本。"""
    rng = np.random.default_rng(7)
    rows = []
    for date in pd.bdate_range("2024-01-02", periods=n_dates):
        for index in range(n_codes):
            row: dict[str, Any] = {
                "date": date,
                "code": f"{index:06d}.SZ",
                "fwd": float(rng.normal(0, 0.02)),
                "industry": "银行",
                "size": 1e9 + index,
            }
            row.update({name: float(rng.normal()) for name in FACTORS})
            rows.append(row)
    return pd.DataFrame(rows)


def test_compute_ic_reports_coverage_summary_and_per_factor_columns() -> None:
    """FactorResult 自带覆盖度：请求/加载/丢弃、按月样本、缺失率、有效因子样本。"""
    panel = _coverage_panel()
    # 人为挖掉一小块因子值，让缺失率与「有效因子样本」有区分度。
    panel.loc[panel.index[:12], "momentum_20"] = np.nan
    result = F.compute_ic(
        panel,
        horizon=5,
        neutralize=False,
        rebalance=5,
        coverage={
            "requested_codes": 13,
            "loaded_codes": 12,
            "dropped_codes": 1,
            "dropped": [{"code": "600000.SH", "reason": "无行情数据"}],
        },
    )
    cov = result.coverage
    assert cov["requested_codes"] == 13
    assert cov["loaded_codes"] == 12
    assert cov["dropped_codes"] == 1
    assert cov["panel_codes"] == panel["code"].nunique()
    assert cov["sample_rows"] == len(panel)
    assert 0.0 < cov["missing_rate"] < 1.0
    assert 0 < cov["valid_factor_samples"] <= cov["sample_rows"]

    monthly = pd.DataFrame(cov["monthly"])
    assert list(monthly.columns) == ["月份", "样本数", "有效因子样本"]
    assert monthly["样本数"].sum() == len(panel)
    assert monthly["有效因子样本"].sum() <= monthly["样本数"].sum()

    for column in ("有效样本", "缺失率%"):
        assert column in result.ic_table.columns
    assert result.ic_table["有效样本"].max() <= len(panel)
    assert result.ic_table["缺失率%"].between(0, 100).all()
    # IC 结果 CSV 自带覆盖度，不必再翻 dataset_status。
    csv = result.ic_table.to_csv(index=False)
    assert "有效样本" in csv and "缺失率%" in csv
    assert "覆盖度" in result.status and "缺失率" in result.status

    summary, monthly_table = F.coverage_frames(cov)
    assert "请求股票数" in set(summary["指标"])
    assert "丢弃明细" in set(summary["指标"])
    assert monthly_table["样本数"].sum() == len(panel)


def test_compute_ic_with_thin_cross_section_keeps_coverage_visible() -> None:
    """每日不足 10 只股票时也要返回结果（旧实现按 ICIR 排序会 KeyError）。"""
    panel = _coverage_panel(n_codes=3, n_dates=40)
    result = F.compute_ic(panel, horizon=5, neutralize=False, rebalance=5)
    assert result.ic_table["样本日数"].eq(0).all()
    assert {"因子", "有效样本", "缺失率%"}.issubset(result.ic_table.columns)
    # 没有可用横截面时不伪造 IC 列，但仍要能看到覆盖度与缺失率。
    assert "ICIR" not in result.ic_table.columns
    assert "覆盖度" in result.status
    assert "IC 未能计算" in result.status
    summary, _ = F.coverage_frames(result.coverage)
    assert "请求股票数" in set(summary["指标"])
    assert F.ic_figure(result) is not None


def test_run_factor_ic_reports_dropped_codes_in_coverage(
    daily_map: dict[str, pd.DataFrame], monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_factor_ic 汇总调用侧丢弃：请求 4 只、只加载 3 只时丢弃 1 只并带原因。"""
    ghost = "600000.SH"
    monkeypatch.setattr(F, "parse_universe", lambda text: [*CODES, ghost])
    monkeypatch.setattr(F, "stock_basic", lambda: pd.DataFrame({"ts_code": list(CODES), "industry": ["银行"] * 3}))

    def fake_panel(codes: Any, **kwargs: Any) -> dict[str, pd.DataFrame]:
        if kwargs.get("diagnostics") is not None:
            kwargs["diagnostics"].append({"code": ghost, "error": "TushareError: 无行情数据"})
        return {code: daily_map[code] for code in codes if code in daily_map}

    captured: dict[str, Any] = {}

    def fake_compute_ic(panel: pd.DataFrame, **kwargs: Any) -> F.FactorResult:
        captured.update(kwargs.get("coverage") or {})
        return F.FactorResult(
            ic_table=pd.DataFrame(),
            quantile_table=pd.DataFrame(),
            ic_series=pd.DataFrame(),
            panel=panel,
            status="ok",
            horizon=5,
            coverage=kwargs.get("coverage") or {},
        )

    monkeypatch.setattr(F, "load_daily_panel", fake_panel)
    monkeypatch.setattr(F, "compute_ic", fake_compute_ic)
    result = F.run_factor_ic(
        universe_text=",".join((*CODES, ghost)),
        years="3年",
        horizon=5,
        rebalance=5,
        universe_mode="自选池",
        neutralize=False,
    )

    cov = result.coverage
    assert cov["requested_codes"] == 4
    assert cov["loaded_codes"] == 3
    assert cov["dropped_codes"] == 1
    assert cov["dropped"][0]["code"] == ghost
    assert "无行情数据" in cov["dropped"][0]["reason"]
    assert captured["dropped_codes"] == 1


def test_factor_ui_returns_coverage_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    """因子页把覆盖度摘要/按月样本作为独立输出展示（不再只能看 dataset_status）。"""
    pytest.importorskip("gradio")
    from astock import factor_ui

    result = F.FactorResult(
        ic_table=pd.DataFrame({"因子": ["动量"], "IC均值": [0.1]}),
        quantile_table=pd.DataFrame(),
        ic_series=pd.DataFrame(),
        panel=pd.DataFrame(),
        status="ok",
        horizon=5,
        coverage={
            "requested_codes": 2,
            "loaded_codes": 1,
            "dropped_codes": 1,
            "dropped": [{"code": "600000.SH", "reason": "无行情数据"}],
            "monthly": [{"月份": "2025-01", "样本数": 3, "有效因子样本": 2}],
        },
    )
    monkeypatch.setattr(factor_ui, "run_factor_ic", lambda **kwargs: result)
    monkeypatch.setattr(factor_ui, "ic_figure", lambda r: None)
    out = factor_ui.run_factor("x", "自选池", "3年", 5, 5, False, progress=lambda *a, **k: None)
    assert len(out) == 6
    status, ic_table, _quantile, summary, monthly, figure = out
    assert status == "ok"
    assert ic_table.equals(result.ic_table)
    assert list(summary.columns) == ["指标", "数值"]
    assert "请求股票数" in list(summary["指标"])
    assert monthly.iloc[0]["样本数"] == 3
    assert figure is None


QUANTILE_COLUMNS = ["因子", "Q1(低)", "Q2", "Q3", "Q4", "Q5(高)", "Q5-Q1%", "单调性", "样本日数"]
IC_COLUMNS = [
    "因子",
    "IC均值",
    "IC标准差",
    "ICIR",
    "IC>0占比%",
    "t值",
    "p值",
    "样本日数",
    "有效独立样本",
    "有效样本",
    "缺失率%",
    "p值(BH)",
]


def _mixed_missing_panel(n_dates: int = 60, n_codes: int = 30) -> pd.DataFrame:
    """每个因子缺失模式都不同的面板：覆盖共用样本、中性化退化、重并列分位等分支。"""
    rng = np.random.default_rng(20261130)
    industries = ["银行", "券商", "半导体", "医药", "白酒"]
    dates = pd.bdate_range("2024-01-02", periods=n_dates)
    rows: list[dict[str, Any]] = []
    for date in dates:
        inds = rng.integers(0, len(industries), size=n_codes)
        for index in range(n_codes):
            row: dict[str, Any] = {
                "date": date,
                "code": f"{index:06d}.SZ",
                "fwd": float(rng.normal(0, 0.02)),
                "industry": industries[inds[index]],
                "size": float(np.exp(rng.normal(22.0, 1.0))),
            }
            row.update({name: float(rng.normal()) for name in FACTORS})
            rows.append(row)
    panel = pd.DataFrame(rows)
    codes = sorted(panel["code"].unique())
    # momentum_20：每 3 只挖 1 只 → 与其它因子掩码不同
    panel.loc[panel["code"].isin(codes[::3]), "momentum_20"] = np.nan
    # momentum_60：后半段整段缺失
    panel.loc[panel["date"] >= dates[n_dates // 2], "momentum_60"] = np.nan
    # reversal_5：随机 8%
    panel.loc[rng.random(len(panel)) < 0.08, "reversal_5"] = np.nan
    # volume_ratio：某些日期只剩 12 只（>=10 但 <20：走「样本不足 20 不中性化」分支）
    panel.loc[(panel["date"] == dates[-1]) & panel["code"].isin(codes[12:]), "volume_ratio"] = np.nan
    panel.loc[(panel["date"] == dates[-2]) & panel["code"].isin(codes[2:]), "volume_ratio"] = np.nan
    # amount_ratio：随机 3%
    panel.loc[rng.random(len(panel)) < 0.03, "amount_ratio"] = np.nan
    # amihud_20：前 3 个交易日整段缺失（有效样本 < 10：该期直接跳过）
    panel.loc[panel["date"] < dates[3], "amihud_20"] = np.nan
    # rsi_14：重度并列（分位边界大量重复）
    panel["rsi_14"] = (panel["rsi_14"].round(0) * 10).astype(float)
    # size / industry 也有缺失：log 市值中位数填充与「其他」行业
    panel.loc[rng.random(len(panel)) < 0.1, "size"] = np.nan
    panel.loc[rng.random(len(panel)) < 0.05, "industry"] = np.nan
    # fwd 缺失会被 dropna 掉
    panel.loc[rng.random(len(panel)) < 0.02, "fwd"] = np.nan
    return panel


def _legacy_rank_corr(x: Any, y: Any) -> float | None:
    xs = pd.Series(x, dtype=float).rank(method="average")
    ys = pd.Series(y, dtype=float).rank(method="average")
    if xs.std(ddof=0) == 0 or ys.std(ddof=0) == 0:
        return None
    value = xs.corr(ys)
    return float(value) if pd.notna(value) else None


def _legacy_rank_ic(values: pd.Series, fwd: pd.Series) -> float | None:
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


def _legacy_neutralize(sub: pd.DataFrame, factor: str) -> pd.Series:
    """优化前的逐因子横截面回归实现（作为 1e-9 等价性的对照）。"""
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
    except (np.linalg.LinAlgError, ValueError, TypeError):
        return y


def _legacy_cells(
    panel: pd.DataFrame, neutralize: bool
) -> tuple[list[str], dict[str, list[tuple[Any, float]]], dict[str, list[pd.Series]]]:
    """逐因子、逐日期跑旧实现，返回 (active, 逐因子 IC 序列, 逐因子分位桶均值)。"""
    panel = panel.dropna(subset=["fwd"]).copy()
    active = [f for f in FACTORS if f in panel.columns and panel[f].notna().sum() >= 10]
    ics: dict[str, list[tuple[Any, float]]] = {f: [] for f in active}
    quantile: dict[str, list[pd.Series]] = {f: [] for f in active}
    for factor in active:
        for date, sub in panel.groupby("date"):
            sub = sub.dropna(subset=[factor, "fwd"])
            if len(sub) < 10:
                continue
            values = _legacy_neutralize(sub, factor) if neutralize else sub[factor]
            ic = _legacy_rank_ic(values, sub["fwd"])
            if ic is None or not math.isfinite(ic):
                continue
            ics[factor].append((date, ic))
            rank = values.rank(method="first")
            try:
                buckets = pd.qcut(rank, 5, labels=False, duplicates="drop")
            except (ValueError, TypeError):
                continue
            q = sub.groupby(buckets)["fwd"].mean().reindex(range(5))
            if q.notna().sum() >= 3:
                quantile[factor].append(q)
    return active, ics, quantile


def _close(actual: Any, expected: Any, label: str) -> None:
    if expected is None:
        assert actual is None, f"{label}: {actual!r} != None"
        return
    if isinstance(expected, float) and math.isnan(expected):
        assert actual is not None and math.isnan(float(actual)), f"{label}: {actual!r} != NaN"
        return
    assert actual == pytest.approx(expected, abs=1e-9), f"{label}: {actual!r} != {expected!r}"


@pytest.mark.parametrize("neutralize", [True, False])
def test_compute_ic_matches_legacy_per_factor_implementation(neutralize: bool) -> None:
    """优化后必须与「逐因子构建设计矩阵 + 逐因子 qcut」的旧实现在 1e-9 内等价。"""
    panel = _mixed_missing_panel()
    result = F.compute_ic(panel, horizon=5, neutralize=neutralize, rebalance=5)
    active, legacy_ics, legacy_quantile = _legacy_cells(panel, neutralize)
    overlap = max(1, math.ceil(5 / 5))

    ic_table = result.ic_table.set_index("因子")
    quantile_table = result.quantile_table.set_index("因子")
    for factor in active:
        label = FACTORS[factor]
        entries = legacy_ics[factor]
        assert entries, f"{factor} 应当有 IC 样本"
        series = pd.Series(dict(entries))
        actual_series = result.ic_series[factor].dropna()
        assert set(actual_series.index) == set(series.index)
        pd.testing.assert_series_equal(actual_series, series, check_names=False, check_freq=False, atol=1e-9, rtol=0)

        arr = series.dropna().to_numpy(dtype=float)
        mean = float(arr.mean())
        std = float(arr.std(ddof=1)) if len(arr) > 1 else float("nan")
        t = mean / (std / math.sqrt(len(arr))) if std and math.isfinite(std) else float("nan")
        eff = F.effective_n(len(arr), overlap)
        p_value = F.student_t_p(t, max(1.0, eff - 1)) if eff >= 10 and math.isfinite(t) else None
        _close(ic_table.loc[label, "IC均值"], round(mean, 4), f"{factor}.IC均值")
        _close(ic_table.loc[label, "IC标准差"], round(std, 4) if math.isfinite(std) else None, f"{factor}.IC标准差")
        _close(ic_table.loc[label, "t值"], round(t, 2) if math.isfinite(t) else None, f"{factor}.t值")
        _close(ic_table.loc[label, "p值"], round(p_value, 4) if p_value is not None else None, f"{factor}.p值")
        assert ic_table.loc[label, "样本日数"] == len(arr)
        _close(ic_table.loc[label, "有效独立样本"], round(eff, 1), f"{factor}.有效独立样本")

        records = legacy_quantile[factor]
        if not records:
            assert label not in quantile_table.index
            continue
        means = pd.concat(records, axis=1).mean(axis=1)
        for column, bucket in zip(["Q1(低)", "Q2", "Q3", "Q4", "Q5(高)"], range(5), strict=True):
            _close(
                quantile_table.loc[label, column],
                round(float(means.get(bucket, np.nan)) * 100, 2),
                f"{factor}.{column}",
            )
        long_short = means.get(4, np.nan) - means.get(0, np.nan)
        _close(quantile_table.loc[label, "Q5-Q1%"], round(float(long_short) * 100, 2), f"{factor}.Q5-Q1%")
        mono = _legacy_rank_corr(means.values, np.arange(len(means)))
        _close(
            quantile_table.loc[label, "单调性"],
            round(float(mono), 3) if mono is not None and math.isfinite(float(mono)) else None,
            f"{factor}.单调性",
        )
        assert quantile_table.loc[label, "样本日数"] == len(records)


@pytest.mark.parametrize("neutralize", [True, False])
def test_compute_ic_daily_quantile_means_match_legacy_at_raw_precision(neutralize: bool) -> None:
    """原始精度对照：逐日分位均值与 IC（未 round）必须与旧实现在 1e-9 内一致。

    分位表只保留 2 位小数（分辨率 1e-4），因此表值对照不能证明验收 #2 的 1e-9；
    这里直接调用 ``_daily_ic_quantiles`` 取回旧实现同样粒度的逐日 5 桶均值，
    逐日期、逐桶、逐因子比对，同时复核 t/p 的原始值（非表内 round 值）。
    """
    panel = _mixed_missing_panel().dropna(subset=["fwd"]).copy()
    active, legacy_ics, legacy_quantile = _legacy_cells(panel, neutralize)
    overlap = max(1, math.ceil(5 / 5))
    daily_ics, daily_quantiles = F._daily_ic_quantiles(panel, active, neutralize)

    for factor in active:
        new_entries = daily_ics[factor]
        old_entries = legacy_ics[factor]
        assert [date for date, _ in new_entries] == [date for date, _ in old_entries], factor
        new_ic = np.asarray([value for _, value in new_entries], dtype=float)
        old_ic = np.asarray([value for _, value in old_entries], dtype=float)
        np.testing.assert_allclose(new_ic, old_ic, rtol=0, atol=1e-9, err_msg=f"{factor}.IC 原始值")

        new_mean, new_std = float(new_ic.mean()), float(new_ic.std(ddof=1))
        old_mean, old_std = float(old_ic.mean()), float(old_ic.std(ddof=1))
        new_t = new_mean / (new_std / math.sqrt(len(new_ic)))
        old_t = old_mean / (old_std / math.sqrt(len(old_ic)))
        new_p = F.student_t_p(new_t, max(1.0, F.effective_n(len(new_ic), overlap) - 1))
        old_p = F.student_t_p(old_t, max(1.0, F.effective_n(len(old_ic), overlap) - 1))
        assert new_t == pytest.approx(old_t, abs=1e-9, rel=0), f"{factor}.t 原始值"
        assert new_p == pytest.approx(old_p, abs=1e-9, rel=0), f"{factor}.p 原始值"

        new_q = daily_quantiles[factor]
        old_q = legacy_quantile[factor]
        assert len(new_q) == len(old_q), factor
        for index, (means, legacy_series) in enumerate(zip(new_q, old_q, strict=True)):
            expected = legacy_series.to_numpy(dtype=float)
            assert np.isnan(means).tolist() == np.isnan(expected).tolist(), f"{factor} 第 {index} 日空桶位置"
            valid = ~np.isnan(expected)
            np.testing.assert_allclose(
                means[valid], expected[valid], rtol=0, atol=1e-9, err_msg=f"{factor} 第 {index} 日分位均值"
            )


def test_compute_ic_neutralize_false_skips_neutralization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """neutralize=False 快路径不得调用中性化（也不应构造行业/市值输入）。"""
    calls: list[int] = []

    def _forbidden(*args: Any, **kwargs: Any) -> np.ndarray:
        calls.append(1)
        raise AssertionError("neutralize=False 不应触发中性化")

    monkeypatch.setattr(F, "_neutralize_matrix", _forbidden)
    result = F.compute_ic(_mixed_missing_panel(), horizon=5, neutralize=False, rebalance=5)
    assert calls == []
    assert not result.quantile_table.empty


def test_compute_ic_does_not_share_samples_between_missing_patterns() -> None:
    """不同缺失模式的因子不得共用样本：移除别的因子必须不改变本因子任何数字。"""
    panel = _mixed_missing_panel()
    full = F.compute_ic(panel, horizon=5, neutralize=True, rebalance=5)
    dropped = "amihud_20"
    narrowed = F.compute_ic(panel.drop(columns=[dropped]), horizon=5, neutralize=True, rebalance=5)

    full_quantile = full.quantile_table.set_index("因子")
    narrowed_quantile = narrowed.quantile_table.set_index("因子")
    checked = 0
    for factor in FACTORS:
        if factor == dropped or factor not in panel.columns:
            continue
        label = FACTORS[factor]
        pd.testing.assert_series_equal(
            full.ic_series[factor].dropna(),
            narrowed.ic_series[factor].dropna(),
            check_names=False,
            check_freq=False,
            atol=1e-12,
            rtol=0,
        )
        for column in QUANTILE_COLUMNS[1:]:
            _close(full_quantile.loc[label, column], narrowed_quantile.loc[label, column], f"{factor}.{column}")
        checked += 1
    assert checked == len(FACTORS) - 1


def test_compute_ic_output_columns_and_order_unchanged() -> None:
    """分位/桶均值输出列与顺序不变，中性化开关不影响表结构。"""
    panel = _mixed_missing_panel()
    for neutralize in (True, False):
        result = F.compute_ic(panel, horizon=5, neutralize=neutralize, rebalance=5)
        assert list(result.quantile_table.columns) == QUANTILE_COLUMNS
        assert list(result.ic_table.columns) == IC_COLUMNS
        assert result.ic_table["因子"].is_unique
        assert result.quantile_table["样本日数"].between(1, panel["date"].nunique()).all()
        q = result.quantile_table
        assert q["Q5-Q1%"].is_monotonic_decreasing or q["Q5-Q1%"].isna().any()
        assert result.status


def test_run_factor_ic_keeps_short_history_in_coverage(
    daily_map: dict[str, pd.DataFrame], monkeypatch: pytest.MonkeyPatch
) -> None:
    """load_daily_panel 的短历史诊断要穿过 run_factor_ic 汇总，并在覆盖度表里可见。"""
    short = {
        "code": "000001.SZ",
        "cache_start": "20241101",
        "requested_start": "20231130",
        "gap_days": 20,
        "status": "degraded",
    }

    def fake_panel(codes: Any, **kwargs: Any) -> dict[str, pd.DataFrame]:
        coverage = kwargs.get("coverage")
        if coverage is not None:
            coverage["short_history"] = [dict(short)]
        return {code: daily_map[code] for code in codes}

    captured: dict[str, Any] = {}

    def fake_compute_ic(panel: pd.DataFrame, **kwargs: Any) -> F.FactorResult:
        captured.update(kwargs.get("coverage") or {})
        return F.FactorResult(
            ic_table=pd.DataFrame(),
            quantile_table=pd.DataFrame(),
            ic_series=pd.DataFrame(),
            panel=panel,
            status="ok",
            horizon=5,
            coverage=kwargs.get("coverage") or {},
        )

    monkeypatch.setattr(F, "parse_universe", lambda text: list(CODES))
    monkeypatch.setattr(F, "stock_basic", lambda: pd.DataFrame({"ts_code": list(CODES), "industry": ["银行"] * 3}))
    monkeypatch.setattr(F, "load_daily_panel", fake_panel)
    monkeypatch.setattr(F, "build_panel", lambda *args, **kwargs: pd.DataFrame())
    monkeypatch.setattr(F, "compute_ic", fake_compute_ic)

    result = F.run_factor_ic(
        universe_text=",".join(CODES),
        years="3年",
        horizon=5,
        rebalance=5,
        universe_mode="自选池",
        neutralize=False,
    )

    assert result.coverage["short_history"] == [short]  # 未被 run_factor_ic 的 update 覆盖掉
    assert captured["short_history"] == [short]
    summary, _ = F.coverage_frames(result.coverage)
    row = summary[summary["指标"] == "短历史"]
    assert len(row) == 1
    assert "000001.SZ" in row.iloc[0]["数值"]
    assert "20241101" in row.iloc[0]["数值"]
