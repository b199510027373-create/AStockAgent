"""可复现的 ``compute_ic`` 基准：确定性面板 + 旧实现参照 + 新实现计时。

用法（仓库根目录）::

    python tools/bench_compute_ic.py            # 新实现 repeat=3，旧实现 repeat=1
    python tools/bench_compute_ic.py --repeat 5 --legacy-repeat 2

面板固定为 133 个交易日 × 49 只股票 × 11 个因子（``seed=20261130``）：
``complete`` 无缺失，``mixed`` 给每个因子分别挖空 ``3% * (j + 1)`` 的单元，
即 11 个因子的缺失模式互不相同。旧实现参照是从优化前的 ``compute_ic``
逐因子循环（dropna → 设计矩阵 → lstsq → rank/qcut/groupby）原样摘出的等价实现，
用于给出“改前”数值并在同一面板上做 1e-9 等价校验。
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from astock import factors as F  # noqa: E402

N_DATES = 133
N_CODES = 49
INDUSTRIES = ["银行", "医药", "电子", "化工", "汽车"]
SEED = 20261130
N_FACTORS = len(F.FACTORS)


def make_panel(missing: bool) -> pd.DataFrame:
    rng = np.random.default_rng(SEED)
    dates = pd.bdate_range("2023-01-02", periods=N_DATES)
    rows = []
    for date in dates:
        inds = rng.integers(0, len(INDUSTRIES), size=N_CODES)
        size = np.exp(rng.normal(22.0, 1.1, size=N_CODES))
        ind_signal = rng.normal(0, 0.01, size=len(INDUSTRIES))
        factor_block = rng.normal(size=(N_CODES, N_FACTORS))
        signal = factor_block[:, 1] * 0.02 + ind_signal[inds] + rng.normal(0, 0.02, size=N_CODES)
        for i in range(N_CODES):
            row = {
                "date": date,
                "code": f"{i:06d}.SZ",
                "fwd": float(signal[i]),
                "industry": INDUSTRIES[inds[i]],
                "size": float(size[i]),
            }
            row.update({name: float(factor_block[i, j]) for j, name in enumerate(F.FACTORS)})
            rows.append(row)
    panel = pd.DataFrame(rows)
    if missing:
        rng2 = np.random.default_rng(7)
        for j, name in enumerate(F.FACTORS):
            mask = rng2.random(len(panel)) < 0.03 * (j + 1)
            panel.loc[mask, name] = np.nan
    return panel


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
    design = pd.concat([dummies, log_size.rename("log_size")], axis=1)
    design.insert(0, "const", 1.0)
    design = design.fillna(0.0)
    try:
        beta = np.linalg.lstsq(design.to_numpy(dtype=float), y[mask].to_numpy(dtype=float), rcond=None)[0]
        resid = y[mask].to_numpy(dtype=float) - design.to_numpy(dtype=float) @ beta
        out = pd.Series(np.nan, index=sub.index)
        out.loc[mask] = resid
        return out
    except (np.linalg.LinAlgError, ValueError, TypeError):
        return y


def legacy_cells(
    panel: pd.DataFrame, neutralize: bool
) -> tuple[list[str], dict[str, list[tuple[object, float]]], dict[str, list[pd.Series]]]:
    """优化前的逐因子循环（dropna → 中性化 → rank/qcut/groupby）。"""
    panel = panel.dropna(subset=["fwd"]).copy()
    active = [f for f in F.FACTORS if f in panel.columns and panel[f].notna().sum() >= 10]
    ics: dict[str, list[tuple[object, float]]] = {f: [] for f in active}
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


def bench_current(panel: pd.DataFrame, neutralize: bool, repeat: int) -> tuple[F.FactorResult, list[float]]:
    times: list[float] = []
    result: F.FactorResult | None = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = F.compute_ic(panel, horizon=5, neutralize=neutralize, rebalance=5)
        times.append(time.perf_counter() - start)
    assert result is not None
    return result, times


def bench_legacy(
    panel: pd.DataFrame, neutralize: bool, repeat: int
) -> tuple[tuple[list[str], dict[str, list[tuple[object, float]]], dict[str, list[pd.Series]]], list[float]]:
    times: list[float] = []
    out = None
    for _ in range(repeat):
        start = time.perf_counter()
        out = legacy_cells(panel, neutralize)
        times.append(time.perf_counter() - start)
    assert out is not None
    return out, times


def check_equivalence(
    panel: pd.DataFrame,
    neutralize: bool,
    active: list[str],
    legacy_ics: dict[str, list[tuple[object, float]]],
    legacy_quantile: dict[str, list[pd.Series]],
    result: F.FactorResult,
) -> None:
    daily_ics, daily_quantiles = F._daily_ic_quantiles(panel.dropna(subset=["fwd"]).copy(), active, neutralize)
    ic_series = result.ic_series
    for factor in active:
        old_dates = [date for date, _ in legacy_ics[factor]]
        new_dates = [date for date, _ in daily_ics[factor]]
        assert old_dates == new_dates, f"{factor}: 日期序列不一致"
        np.testing.assert_allclose(
            np.asarray([v for _, v in daily_ics[factor]], dtype=float),
            np.asarray([v for _, v in legacy_ics[factor]], dtype=float),
            rtol=0,
            atol=1e-9,
            err_msg=f"{factor}: IC 不一致",
        )
        if factor in ic_series.columns:
            pd.testing.assert_series_equal(
                ic_series[factor].dropna(),
                pd.Series(dict(legacy_ics[factor])),
                check_names=False,
                check_freq=False,
                atol=1e-9,
                rtol=0,
            )
        if not legacy_quantile[factor]:
            continue
        legacy_means = pd.concat(legacy_quantile[factor], axis=1).mean(axis=1).to_numpy(dtype=float)
        new_stack = np.vstack(daily_quantiles[factor])
        new_means = np.full(5, np.nan, dtype=float)
        filled = np.count_nonzero(~np.isnan(new_stack), axis=0) > 0
        new_means[filled] = np.nanmean(new_stack[:, filled], axis=0)
        valid = ~np.isnan(legacy_means)
        np.testing.assert_allclose(
            new_means[valid], legacy_means[valid], rtol=0, atol=1e-9, err_msg=f"{factor}: 分位均值不一致"
        )
        table = result.quantile_table.set_index("因子").loc[F.FACTORS[factor]]
        for column, bucket in zip(["Q1(低)", "Q2", "Q3", "Q4", "Q5(高)"], range(5), strict=True):
            expected = round(float(legacy_means[bucket]) * 100, 2)
            assert abs(float(table[column]) - expected) <= 1e-9, f"{factor}.{column}: {table[column]!r} != {expected!r}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3, help="新实现重复次数（默认 3）")
    parser.add_argument("--legacy-repeat", type=int, default=1, help="旧实现重复次数（默认 1，较慢）")
    args = parser.parse_args()
    for name, panel in (("complete", make_panel(False)), ("mixed", make_panel(True))):
        for neutralize in (True, False):
            result, new_times = bench_current(panel, neutralize, args.repeat)
            (active, legacy_ics, legacy_quantile), legacy_times = bench_legacy(panel, neutralize, args.legacy_repeat)
            check_equivalence(panel, neutralize, active, legacy_ics, legacy_quantile, result)
            print(
                f"{name:<8} neutralize={neutralize!s:<5} "
                f"new min={min(new_times):.3f}s runs={[round(t, 3) for t in new_times]} | "
                f"legacy min={min(legacy_times):.3f}s runs={[round(t, 3) for t in legacy_times]} | "
                f"1e-9 等价 OK"
            )
    print("ALL EQUIVALENT (1e-9)")


if __name__ == "__main__":
    main()
