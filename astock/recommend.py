from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import llm
from .config import BASE_DIR
from .contracts import (
    ContractError,
    action_short,
    normalize_action,
    validate_recommendation_run,
)
from .data import enrich, last_completed_trade_date, load_daily, load_index_daily, load_trade_cal, next_open_date
from .events import (
    evidence_for_stock,
    fetch_announcements,
    fetch_major_news,
    fetch_news,
    fetch_policy,
    fetch_reports,
    score_events,
    sentiment,
    stock_basic,
)
from .ledger import make_evidence_id, normalize_pub_time, transaction
from .scoring import event_scoring_params
from .tushare_client import TushareClient
from .utils import is_code, normalize_code

REC_DIR = BASE_DIR / "data" / "recommendations"
REC_DIR.mkdir(parents=True, exist_ok=True)
SCHEMA_VERSION = 2
# 展示技术分 = 绝对技术分与批内排名分的固定混合；详情/简报必须披露这两步，
# 否则「因子贡献 → 展示技术分」无法复算。
TECHNICAL_BLEND = {"absolute": 0.45, "rank": 0.55}
MISSING_PERCENTILE = "—"
_TLS = threading.local()


class StaleDataError(RuntimeError):
    """Data is older than the last completed trading day; do not publish a batch."""


@dataclass
class Recommendation:
    table: pd.DataFrame
    report: str
    evidence_md: str
    status: str
    csv_path: str
    json_path: str
    items: list[dict] = field(default_factory=list)
    market: str = ""
    evidence: dict[str, list[dict]] = field(default_factory=dict)
    as_of: str = ""
    data_as_of: str = ""
    tradable_from: str = ""
    run_id: str = ""
    diagnostics: dict = field(default_factory=dict)


def _thread_client() -> TushareClient:
    client = getattr(_TLS, "client", None)
    if client is None:
        client = TushareClient()
        _TLS.client = client
    return client


def parse_universe(text: str = "") -> list[str]:
    basic = stock_basic()
    by_name = {str(r["name"]): str(r["ts_code"]) for _, r in basic.iterrows()}
    by_alias: dict[str, str] = {}
    if "aliases" in basic.columns:
        for _, r in basic.iterrows():
            for alias in str(r.get("aliases") or "").split("|"):
                if alias and alias not in by_alias:
                    by_alias[alias] = str(r["ts_code"])
    valid = set(basic["ts_code"].astype(str))

    raw = (text or "").strip()
    if raw:
        parts = [p for p in re.split(r"[,，;；\s]+", raw) if p]
    else:
        path = BASE_DIR / "stocks.csv"
        if path.exists():
            df = pd.read_csv(path)
            parts = df["ts_code"].astype(str).tolist() if "ts_code" in df.columns else []
        else:
            parts = []

    codes: list[str] = []
    for part in parts:
        code = normalize_code(part)
        if is_code(code) and code in valid:
            codes.append(code)
            continue
        named = by_name.get(part.strip()) or by_alias.get(part.strip())
        if named:
            codes.append(named)
    return list(dict.fromkeys(codes))[:60]


def _load_one(
    code: str, start: str, end: str
) -> tuple[str, pd.DataFrame | None, str, dict]:
    try:
        df = load_daily(
            code,
            start=start,
            end=end,
            adj="qfq",
            client=_thread_client(),
        )
        quality = {}
        if df.attrs.get("degraded"):
            quality = {
                "degraded": True,
                "reason": str(df.attrs.get("degraded_reason") or "unknown"),
                "cache_as_of": df.attrs.get("cache_as_of"),
                "last_bar_date": (
                    pd.Timestamp(df["trade_date"].max()).strftime("%Y-%m-%d")
                    if not df.empty and "trade_date" in df.columns
                    else None
                ),
            }
        return code, (enrich(df) if not df.empty else None), "", quality
    except ContractError:
        # schema 漂移不是"单票缺数据"：直接失败整轮 run，不静默退出候选池。
        raise
    except Exception as exc:  # noqa: BLE001 - 单票加载失败只降级为诊断，不退出整轮候选池（ContractError 已单独 raise）
        return code, None, f"{type(exc).__name__}: {exc}", {}


def load_many(
    codes: list[str],
    progress=None,
    years: int = 3,
    diagnostics: list[dict] | None = None,
    quality: dict[str, dict] | None = None,
) -> dict[str, pd.DataFrame]:
    end = pd.Timestamp.today().strftime("%Y%m%d")
    start = (
        pd.Timestamp.today() - pd.Timedelta(days=365 * max(1, int(years)))
    ).strftime("%Y%m%d")
    out: dict[str, pd.DataFrame] = {}
    total = max(1, len(codes))
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_load_one, code, start, end): code for code in codes}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                code, df, error, item_quality = future.result()
            except ContractError:
                raise
            except Exception as exc:  # noqa: BLE001 - future.result 的非 ContractError 异常降级为该票诊断，单票失败不拖垮整批
                code, df, error, item_quality = (
                    futures[future],
                    None,
                    f"{type(exc).__name__}: {exc}",
                    {},
                )
            if df is not None and not df.empty:
                out[code] = df
                if quality is not None and item_quality.get("degraded"):
                    quality[code] = item_quality
            elif diagnostics is not None:
                diagnostics.append({"code": code, "error": error or "empty dataframe"})
            if progress is not None:
                progress(min(0.30, 0.05 + 0.30 * i / total), desc=f"加载日线 {i}/{total}")
    return out


def _contribution(
    factor: str,
    label: str,
    delta: float,
    value=None,
    unit: str = "",
    detail: str = "",
) -> dict:
    """One auditable technical-score delta.

    ``value`` is the indicator value that triggered the rule; ``unit`` tells the
    detail page how to format it (``pct``/``ratio``/``raw``).  Keeping the deltas
    next to the score changes means the arithmetic can be replayed from the JSON
    archive without re-reading prices.
    """
    return {
        "factor": factor,
        "label": label,
        "delta": round(float(delta), 4),
        "value": None if value is None else round(float(value), 6),
        "unit": unit,
        "detail": detail,
    }


def technical_score(df: pd.DataFrame) -> dict | None:
    if df is None or len(df) < 60:
        return None
    last = df.iloc[-1]
    close = float(last["close"])
    if not math.isfinite(close):
        return None

    ma20 = float(last.get("ma20", np.nan))
    ma60 = float(last.get("ma60", np.nan))
    ma120 = float(last.get("ma120", np.nan))
    rsi = float(last.get("rsi14", np.nan))
    dif = float(last.get("dif", np.nan))
    dea = float(last.get("dea", np.nan))
    hist = float(last.get("macd_hist", np.nan))
    atr = float(last.get("atr14", np.nan))
    vol_ratio = float(last["vol"] / last["vol_ma20"]) if last.get("vol_ma20") else np.nan

    ret20 = close / float(df["close"].iloc[-21]) - 1 if len(df) >= 21 else np.nan
    ret60 = close / float(df["close"].iloc[-61]) - 1 if len(df) >= 61 else np.nan
    high250 = float(df["high"].tail(250).max())
    drawdown = close / high250 - 1 if high250 else np.nan
    atr_pct = atr / close if close and math.isfinite(atr) else np.nan

    score = 50.0
    contributions = [_contribution("base", "基础分", 50.0, detail="起始 50 分")]
    reasons: list[str] = []

    if math.isfinite(ma20):
        if close > ma20:
            score += 8
            contributions.append(
                _contribution(
                    "ma20", "站上MA20", 8, close / ma20 - 1 if ma20 else None,
                    "ratio", f"收盘 {close:.2f} / MA20 {ma20:.2f}",
                )
            )
            reasons.append("站上MA20")
        if math.isfinite(ma60) and ma20 > ma60:
            score += 8
            contributions.append(
                _contribution(
                    "ma20_ma60", "MA20>MA60", 8, (ma20 - ma60) / ma60 if ma60 else None,
                    "ratio", f"MA20 {ma20:.2f} / MA60 {ma60:.2f}",
                )
            )
            reasons.append("MA20>MA60")
        if math.isfinite(ma60) and close > ma60:
            score += 5
            contributions.append(
                _contribution(
                    "ma60", "站上MA60", 5, close / ma60 - 1 if ma60 else None,
                    "ratio", f"收盘 {close:.2f} / MA60 {ma60:.2f}",
                )
            )
            reasons.append("站上MA60")
        if math.isfinite(ma120) and ma20 > ma120:
            score += 4
            contributions.append(
                _contribution(
                    "ma20_ma120", "MA20>MA120", 4, (ma20 - ma120) / ma120 if ma120 else None,
                    "ratio", f"MA20 {ma20:.2f} / MA120 {ma120:.2f}",
                )
            )
            reasons.append("MA20>MA120")
    if math.isfinite(hist):
        if hist > 0:
            score += 7
            contributions.append(
                _contribution("macd_hist", "MACD柱为正", 7, hist, "raw", f"MACD柱 {hist:+.4f}")
            )
            reasons.append("MACD柱为正")
        if math.isfinite(dif) and math.isfinite(dea) and dif > dea:
            score += 3
            contributions.append(
                _contribution("dif_dea", "DIF>DEA", 3, dif - dea, "raw", f"DIF {dif:.4f} / DEA {dea:.4f}")
            )
    if math.isfinite(rsi):
        if 45 <= rsi <= 70:
            score += 5
            contributions.append(
                _contribution("rsi", "RSI健康", 5, rsi, "raw", f"RSI {rsi:.1f} 位于 45–70")
            )
            reasons.append("RSI健康")
        elif rsi > 80:
            score -= 8
            contributions.append(
                _contribution("rsi", "RSI超买", -8, rsi, "raw", f"RSI {rsi:.1f} > 80")
            )
            reasons.append("RSI超买")
        elif rsi < 30:
            score -= 3
            contributions.append(
                _contribution("rsi", "RSI超卖", -3, rsi, "raw", f"RSI {rsi:.1f} < 30")
            )
            reasons.append("RSI超卖")
    if math.isfinite(vol_ratio):
        if 1.1 <= vol_ratio <= 2.5:
            score += 4
            contributions.append(
                _contribution("vol_ratio", "温和放量", 4, vol_ratio, "raw", f"量比 {vol_ratio:.2f}")
            )
            reasons.append("温和放量")
        elif vol_ratio > 3:
            score -= 5
            contributions.append(
                _contribution("vol_ratio", "量能过热", -5, vol_ratio, "raw", f"量比 {vol_ratio:.2f} > 3")
            )
            reasons.append("量能过热")
    if math.isfinite(ret20):
        delta = 5 if ret20 > 0 else -3
        score += delta
        if ret20 > 0:
            label = "20日动量为正"
        elif ret20 < 0:
            label = "20日动量为负"
        else:
            label = "20日动量持平（按 −3 计）"
        contributions.append(
            _contribution("ret20", label, delta, ret20, "pct", f"20日收益 {ret20:+.2%}")
        )
    if math.isfinite(ret60) and ret60 > 0:
        score += 3
        contributions.append(
            _contribution("ret60", "60日动量为正", 3, ret60, "pct", f"60日收益 {ret60:+.2%}")
        )
    if math.isfinite(atr_pct) and atr_pct > 0.07:
        score -= 5
        contributions.append(
            _contribution("atr_pct", "波动偏高", -5, atr_pct, "pct", f"ATR/收盘 {atr_pct:.2%} > 7%")
        )
        reasons.append("波动偏高")
    if math.isfinite(drawdown) and drawdown < -0.25:
        score -= 5
        contributions.append(
            _contribution("drawdown", "距高点回撤大", -5, drawdown, "pct", f"距250日高点 {drawdown:.2%}")
        )
        reasons.append("距高点回撤大")

    raw_score = score
    score = max(0.0, min(100.0, score))
    if score != raw_score:
        contributions.append(
            _contribution(
                "clip", "0–100 截断", score - raw_score, raw_score, "raw",
                f"截断前 {raw_score:.1f}",
            )
        )
    if math.isfinite(ma20) and math.isfinite(ma60):
        if close > ma20 > ma60:
            trend = "多头"
        elif close < ma20 < ma60:
            trend = "空头"
        elif close > ma20 and close > ma60:
            trend = "震荡偏多"
        elif close < ma20 and close < ma60:
            trend = "震荡偏空"
        else:
            trend = "震荡"
    else:
        trend = "震荡"
    return {
        "technical_score": round(score, 1),
        "score_before_clip": round(raw_score, 1),
        "contributions": contributions,
        "close": round(close, 2),
        "ret20": ret20,
        "ret60": ret60,
        "rsi": rsi,
        "vol_ratio": vol_ratio,
        "atr_pct": atr_pct,
        "drawdown": drawdown,
        "trend": trend,
        "reasons": reasons,
    }


def _action(score: float) -> str:
    """研究语义：只描述技术面强弱，不做买卖动作。"""
    if score >= 68:
        return "技术面强"
    if score >= 52:
        return "技术面中性"
    return "技术面弱"


def percentile_basis(n: int) -> str:
    """分位口径文案：分位一律在候选池内计算，展示时必须带上 N。"""
    return f"候选池分位（N={int(n)}）" if n else "候选池分位"


def assign_percentiles(rows: list[dict], candidate_n: int) -> list[dict]:
    """按综合分取候选池并写入分位，返回候选池。

    live 与 backfill 共用同一基准：候选池（N=min(candidate_n, len(rows))）内
    rank(pct)，因此任意批次的分位都能按同一口径复算。
    """
    pool = sorted(rows, key=lambda r: r["composite"], reverse=True)[: max(1, int(candidate_n))]
    for row, pct in zip(pool, pool_percentile([r["composite"] for r in pool])):
        row["percentile"] = pct
    return pool


def pool_percentile(scores) -> list[float | None]:
    """候选池内综合分分位（0-100，越大越靠前）；非有限值给 None。"""
    values = [float(s) for s in scores]
    ranked = pd.Series(values, dtype=float).rank(pct=True) * 100.0
    return [
        round(float(x), 1) if math.isfinite(v) and math.isfinite(x) else None
        for v, x in zip(values, ranked)
    ]


def _display_percentile(value):
    """池内分位展示值：数值原样保留，缺失/非有限值显示占位符。"""
    if isinstance(value, bool) or value is None:
        return MISSING_PERCENTILE
    try:
        return float(value) if math.isfinite(float(value)) else MISSING_PERCENTILE
    except (TypeError, ValueError):
        return MISSING_PERCENTILE


def normalize_table(table) -> pd.DataFrame:
    """统一推荐表列：旧批次的「建议」列映射为「技术面」，并补齐「技术分位」。"""
    df = table.copy() if isinstance(table, pd.DataFrame) else pd.DataFrame(list(table or []))
    if "建议" in df.columns:
        df = df.rename(columns={"建议": "技术面"}) if "技术面" not in df.columns else df.drop(columns=["建议"])
    if "技术面" not in df.columns:
        if "综合分" in df.columns:
            df["技术面"] = df["综合分"].map(
                lambda s: _action(float(s)) if pd.notna(s) else ""
            )
        else:
            df["技术面"] = ""
    df["技术面"] = df["技术面"].map(normalize_action)
    if "技术分位" not in df.columns:
        df["技术分位"] = MISSING_PERCENTILE
    else:
        df["技术分位"] = df["技术分位"].map(_display_percentile)
    preferred = [
        "排名", "代码", "名称", "行业", "综合分", "技术分位", "技术分",
        "事件分", "收盘", "20日%", "RSI", "技术面", "理由",
    ]
    if set(preferred) & set(df.columns):
        df = df[[c for c in preferred if c in df.columns] + [c for c in df.columns if c not in preferred]]
    return df


def _fallback_reason(row: dict, evidence: list[dict]) -> tuple[str, list[str], list[str], str, float]:
    parts = [row.get("trend", "震荡")]
    if row.get("reasons"):
        parts.append("、".join(row["reasons"][:3]))
    ret20 = row.get("ret20")
    if ret20 is not None and math.isfinite(ret20):
        parts.append(f"20日{ret20:+.1%}")
    if math.isfinite(row.get("rsi", np.nan)):
        parts.append(f"RSI {row['rsi']:.1f}")
    if evidence:
        parts.append(f"近期{evidence[0]['kind']}：{evidence[0]['title'][:40]}")
    reason = "；".join(parts)

    catalysts = [f"{e['kind']}：{e['title'][:50]}" for e in evidence[:2]]
    risks = []
    if math.isfinite(row.get("rsi", np.nan)) and row["rsi"] > 75:
        risks.append("短期超买，追高风险")
    if any(e["kind"] == "公告" and sentiment(e["title"])[1] > sentiment(e["title"])[0] for e in evidence):
        risks.append("存在负面公告")
    if not risks:
        risks.append("市场系统性风险；单票集中风险")
    return reason, catalysts, risks, _action(row["composite"]), min(0.85, max(0.35, row["composite"] / 100))


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    if "```" in text:
        m = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
        if m:
            text = m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):  # LLM 输出非 JSON 时退回空结果
        return {}


def _llm_rank(rows: list[dict], evidence_map: dict[str, list[dict]], market: str) -> dict:
    lines = [
        "你是A股研究员。只能使用下面提供的数据，不得编造新闻、价格或业绩。",
        ("为每只候选给出 reason、catalysts、risks、evidence（引用的 E 编号）；"
        "不要给出买卖建议或动作词——技术面强弱由规则按综合分给出（池内分位仅作横截面展示），"
        "你只负责解释证据。"),
        "输出严格 JSON：{\"market\":\"一句话市场判断\",\"items\":[{\"code\":\"600519.SH\",\"reason\":\"...\",\"catalysts\":[\"...\"],\"risks\":[\"...\"],\"evidence\":[\"E1\"]}],\"risk_note\":\"...\"}",
        "",
        f"市场背景：{market}",
        "",
        "候选：",
    ]
    eid = 0
    for i, row in enumerate(rows, 1):
        lines.append(
            f"{i}) {row['code']} {row['name']} 行业={row['industry']} "
            f"综合={row['composite']:.1f} 技术={row['technical_score']:.1f} 事件={row['event_score']:.1f} "
            f"收盘={row['close']} 20日={row['ret20']*100 if math.isfinite(row.get('ret20', np.nan)) else float('nan'):.1f}% "
            f"RSI={row['rsi']:.1f} 趋势={row['trend']}"
        )
        for ev in evidence_map.get(row["code"], [])[:3]:
            eid += 1
            date = pd.Timestamp(ev["pub_time"]).strftime("%Y-%m-%d")
            lines.append(f"E{eid} [{date} {ev['kind']}] {ev['title'][:70]}（{ev.get('source','')}）")
    lines.append("")
    lines.append("只输出 JSON，不要输出其他文字。")

    try:
        raw = llm.chat(
            [
                {"role": "system", "content": "你是严谨的A股研究员，只基于给定证据写结论。"},
                {"role": "user", "content": "\n".join(lines)},
            ],
            max_tokens=1600,
            temperature=0.2,
        )
        return _parse_json(raw)
    except Exception:  # noqa: BLE001 - LLM/网关异常类型不一，失败退回规则理由（ADR-009）
        return {}


def _market_snapshot(
    daily_map: dict[str, pd.DataFrame],
    major: pd.DataFrame | None,
    policy: pd.DataFrame | None,
) -> str:
    try:
        end = pd.Timestamp.today().strftime("%Y%m%d")
        start = (pd.Timestamp.today() - pd.Timedelta(days=365)).strftime("%Y%m%d")
        idx = load_index_daily("000300.SH", start=start, end=end)
        idx_e = enrich(idx)
        last = idx_e.iloc[-1]
        idx_ret20 = last["close"] / idx_e["close"].iloc[-21] - 1 if len(idx_e) > 21 else np.nan
        idx_trend = "站上MA20" if last["close"] > last["ma20"] else "低于MA20"
        idx_text = f"沪深300 近20日 {idx_ret20:+.1%}，{idx_trend}" if math.isfinite(idx_ret20) else "沪深300 数据不足"
    except ContractError:
        # 指数 schema 漂移与其他入口一致：显式失败，不降级成"数据不可用"。
        raise
    except Exception:  # noqa: BLE001 - ContractError 已单独 raise；其余异常只降级指数文案
        idx_text = "沪深300 数据不可用"

    valid = [df for df in daily_map.values() if len(df) >= 30]
    breadth = np.nan
    avg20 = np.nan
    if valid:
        above = [df.iloc[-1]["close"] > df.iloc[-1]["ma20"] for df in valid if pd.notna(df.iloc[-1].get("ma20"))]
        breadth = sum(above) / len(above) if above else np.nan
        rets = [df["close"].iloc[-1] / df["close"].iloc[-21] - 1 for df in valid if len(df) > 21]
        avg20 = float(np.mean(rets)) if rets else np.nan

    parts = [idx_text]
    if math.isfinite(breadth):
        parts.append(f"股票池 {breadth:.0%} 站上MA20")
    if math.isfinite(avg20):
        parts.append(f"池内平均20日 {avg20:+.1%}")
    if major is not None and not major.empty:
        parts.append("要闻：" + "；".join(major["title"].head(3).tolist()))
    if policy is not None and not policy.empty:
        parts.append("政策：" + "；".join(policy["title"].head(2).tolist()))
    return "。".join(parts) + "。"


def _build_run_params(top_n: int, candidate_n: int, news_days: int, use_llm: bool) -> dict:
    """组装可审计的 run.params；事件权重快照必须随推荐一起落盘。"""
    return {
        "top_n": top_n,
        "candidate_n": candidate_n,
        "news_days": news_days,
        "use_llm": bool(use_llm),
        "composite_weights": {"technical": 0.65, "event": 0.35},
        "event_scoring": event_scoring_params(),
    }


def _report_markdown(
    result_rows: list[dict],
    market: str,
    ai: dict,
    as_of: str,
    tradable_from: str = "",
    candidate_n: int = 0,
    portfolio: dict | None = None,
) -> str:
    ai_items = {str(x.get("code")): x for x in (ai.get("items") or []) if isinstance(x, dict)}
    lines = [
        f"# 每日推荐 · {as_of}",
        "",
        (f"**数据截止**：{as_of} 收盘；**可成交起点**：{tradable_from or '下一交易日'} 开盘；"
        f"生成时间 {datetime.now():%Y-%m-%d %H:%M}"),
        "",
        f"**市场背景**：{market}",
        "",
        "## 今日候选",
    ]
    for i, row in enumerate(result_rows, 1):
        ai_row = ai_items.get(row["code"], {})
        action = normalize_action(row.get("action")) or _action(row["composite"])
        pct = row.get("percentile")
        pct_label = percentile_basis(candidate_n or len(result_rows))
        pct_text = (
            f"{pct_label}：{pct:.0f}%"
            if isinstance(pct, (int, float)) and math.isfinite(pct)
            else f"{pct_label}：—"
        )
        reason = ai_row.get("reason") or row.get("reason", "")
        lines.append(
            f"### {i}. {row['code']} {row['name']} · 综合 {row['composite']:.1f}"
        )
        lines.append(
            f"- **技术面**：{action_short(action)}；{pct_text}；技术 {row['technical_score']:.1f} / 事件 {row['event_score']:.1f}；"
            f"收盘 {row['close']}，20日 {row['ret20']*100:+.1f}%，RSI {row['rsi']:.1f}"
        )
        lines.append(f"- **逻辑**：{reason}")
        catalysts = ai_row.get("catalysts") or row.get("catalysts") or []
        risks = ai_row.get("risks") or row.get("risks") or []
        if catalysts:
            lines.append("- **催化**：" + "；".join(str(x) for x in catalysts[:3]))
        if risks:
            lines.append("- **风险**：" + "；".join(str(x) for x in risks[:3]))
        lines.append("")

    portfolio_section = _portfolio_markdown(portfolio, level=2)
    if portfolio_section:
        lines.extend(["", portfolio_section])

    risk_note = ai.get("risk_note") or "以上为量化+文本证据的初筛结果，不构成投资建议；需结合仓位、流动性和自身风险承受能力复核。"
    lines.extend(
        [
            "## 风险提示",
            risk_note,
            "",
            ("> 数据来源：Tushare 日线/公告/研报/新闻/政策库；AI 只做归因和表述，不改变量化排序。"
            "本页仅供研究，不构成投资建议。"),
        ]
    )
    return "\n".join(lines)


def _evidence_markdown(result_rows: list[dict], evidence_map: dict[str, list[dict]]) -> str:
    lines = ["### 证据链", ""]
    eid = 0
    for row in result_rows:
        lines.append(f"**{row['code']} {row['name']}**")
        items = evidence_map.get(row["code"], [])
        if not items:
            lines.append("- 暂无可匹配的公告/研报/新闻/政策。")
        for ev in items[:4]:
            eid += 1
            date = pd.Timestamp(ev["pub_time"]).strftime("%Y-%m-%d")
            title = str(ev["title"])
            if ev.get("url"):
                title = f"[{title}]({ev['url']})"
            lines.append(f"- [E{eid}] {date} · {ev['kind']} · {title}（{ev.get('source', '')}）")
        lines.append("")
    return "\n".join(lines)


def _clean_json(obj):
    """Recursively remove NaN/Inf/NaT so json.dumps(allow_nan=False) is safe."""
    if obj is None or obj is pd.NaT:
        return None
    if isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        value = float(obj)
        return value if math.isfinite(value) else None
    if isinstance(obj, (pd.Timestamp, datetime)):
        return obj.isoformat()
    if isinstance(obj, np.ndarray):
        return [_clean_json(x) for x in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): _clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_clean_json(x) for x in obj]
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return str(obj)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _save(
    result_rows: list[dict],
    market: str,
    ai: dict,
    evidence_map: dict[str, list[dict]],
    data_as_of: str,
    tradable_from: str,
    run_id: str,
    generated_at: str,
    source: str = "live",
    params: dict | None = None,
    diagnostics: dict | None = None,
    report_md: str = "",
    status_line: str = "",
    portfolio: dict | None = None,
) -> tuple[str, str]:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    table = pd.DataFrame(
        [
            {
                "排名": i,
                "代码": row["code"],
                "名称": row["name"],
                "行业": row["industry"],
                "综合分": round(row["composite"], 1),
                "技术分位": row.get("percentile"),
                "技术分": round(row["technical_score"], 1),
                "事件分": round(row["event_score"], 1),
                "收盘": row["close"],
                "20日%": round(row["ret20"] * 100, 2) if math.isfinite(row.get("ret20", np.nan)) else None,
                "RSI": round(row["rsi"], 1) if math.isfinite(row.get("rsi", np.nan)) else None,
                "技术面": normalize_action(row.get("action")) or _action(row["composite"]),
                "理由": row.get("reason", ""),
                "数据质量": "降级" if row.get("data_quality") == "degraded" else "正常",
                "缓存截至": row.get("cache_as_of") or "",
            }
            for i, row in enumerate(result_rows, 1)
        ]
    )
    suffix = run_id[-8:] if run_id else uuid.uuid4().hex[:8]
    csv_path = REC_DIR / f"recommend_{stamp}_{suffix}.csv"

    weights = dict(
        (params or {}).get("composite_weights")
        or {"technical": 0.65, "event": 0.35}
    )
    # 证据链落盘：单条推荐的因子贡献、信号快照与 evidence_id 必须能脱离
    # 页面从 JSON/台账复算；旧批次没有该字段时读取侧降级，不伪造贡献。
    items_detail = {}
    for i, row in enumerate(result_rows, 1):
        code = str(row["code"])
        evs = evidence_map.get(code) or []
        items_detail[code] = {
            "rank": i,
            "code": code,
            "name": row.get("name", ""),
            "industry": row.get("industry", ""),
            "run_id": run_id,
            "data_as_of": data_as_of,
            "tradable_from": tradable_from,
            "generated_at": generated_at,
            "source": source,
            "data_quality": row.get("data_quality", "ok"),
            "cache_as_of": row.get("cache_as_of"),
            "degraded_reason": row.get("degraded_reason", ""),
            "scores": {
                "composite": round(row["composite"], 1),
                "technical": round(row["technical_score"], 1),
                "technical_raw": round(row.get("technical_raw", row["technical_score"]), 1),
                "technical_rank": row.get("technical_rank"),
                "score_before_clip": row.get("score_before_clip"),
                "event": round(row["event_score"], 1),
                "percentile": row.get("percentile"),
            },
            "weights": weights,
            "technical_blend": TECHNICAL_BLEND,
            "factor_contributions": row.get("contributions") or [],
            "signals": {
                key: row.get(key)
                for key in (
                    "close", "ret20", "ret60", "rsi", "vol_ratio",
                    "atr_pct", "drawdown", "trend",
                )
            },
            "event_stats": row.get("stats") or {},
            "evidence_ids": [make_evidence_id(run_id, code, ev) for ev in evs],
            "reason": row.get("reason", ""),
            "catalysts": row.get("catalysts") or [],
            "risks": row.get("risks") or [],
            "confidence": row.get("confidence"),
        }

    payload = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "generated_at": generated_at,
        "as_of": data_as_of,
        "data_as_of": data_as_of,
        "tradable_from": tradable_from,
        "source": source,
        "params": params or {},
        "diagnostics": diagnostics or {},
        "data_quality": {
            "market_degraded": bool((diagnostics or {}).get("market_degraded")),
            "degraded_codes": (diagnostics or {}).get("degraded_codes") or [],
        },
        "market": market,
        "ai": ai,
        "report_md": report_md,
        "status_line": status_line,
        "table": table.to_dict("records"),
        "items_detail": items_detail,
        "evidence": {
            code: [
                {
                    "evidence_id": make_evidence_id(run_id, code, ev),
                    "kind": ev.get("kind", ""),
                    "pub_time": normalize_pub_time(ev.get("pub_time")),
                    "title": ev.get("title", ""),
                    "source": ev.get("source", ""),
                    "url": ev.get("url", ""),
                    "content": ev.get("content", ""),
                }
                for ev in items
            ]
            for code, items in evidence_map.items()
        },
    }
    if portfolio:
        # 组合层与推荐同 run 落盘：权重、约束、换手成本与净值都从这一份 JSON 追溯。
        payload["portfolio"] = portfolio
    payload = _clean_json(payload)
    # 写盘前过 RecommendationRun 契约（DATA-01：schema_version=2、必填字段、
    # 证据字段、无 NaN）；失败抛 ContractError，不再静默产出残缺 JSON 或空结果。
    payload = validate_recommendation_run(payload, source=f"recommend._save({run_id})")
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    tmp_csv = csv_path.with_suffix(".csv.tmp")
    table.to_csv(tmp_csv, index=False, encoding="utf-8-sig")
    os.replace(tmp_csv, csv_path)
    json_path = REC_DIR / f"recommend_{stamp}_{suffix}.json"
    _atomic_write_text(json_path, text)
    _atomic_write_text(REC_DIR / "latest.json", text)
    try:
        from .ledger import save_run

        save_run(payload, json_path=str(json_path), csv_path=str(csv_path))
    except Exception:  # noqa: BLE001, S110 - JSON 仍是主产物；ledger 故障不应阻断推荐生成
        pass
    return str(csv_path), str(json_path)


def _pick_diverse(rows: list[dict], n: int, max_per_industry: int = 2) -> list[dict]:
    """按综合分排序，但同一行业最多取 N 只；池内行业不足时宁缺毋滥。"""
    picked: list[dict] = []
    counts: dict[str, int] = {}
    for row in rows:
        industry = row.get("industry", "") or "其他"
        if counts.get(industry, 0) >= max_per_industry:
            continue
        picked.append(row)
        counts[industry] = counts.get(industry, 0) + 1
        if len(picked) >= n:
            return picked
    return picked


# ---------------------------------------------------------------------------
# 组合层（约束型）：波动率目标 / 行业 / 市值 / beta / 单票上限 / 换手与成本
#
# 口径（plan-20261128-003）：
# 1. 只做约束型组合——等权起点 + 上限裁剪 + beta 区间平移 + 波动率目标缩放 +
#    换手上限混合；不引入均值方差 / 风险平价优化器（不依赖 scipy.optimize，
#    也不解二次规划）。先把约束做对。
# 2. 输入是上游 TopN 的有序列表，组合层只改权重，不重排、不改成员；
#    weights 的输出顺序与输入一致，便于和 table / items_detail 逐行对齐。
# 3. holdings / cov / previous_weights / params 与最终权重一起写入 run JSON，
#    replay_portfolio() 用同一份 inputs 可复算同一组权重与 digest。
# ---------------------------------------------------------------------------

PORTFOLIO_VERSION = 1
_TRADING_DAYS = 252


@dataclass(frozen=True)
class PortfolioParams:
    """组合层参数：全部为显式常量，随 run 一起落盘以便复现。"""

    vol_target: float = 0.15
    vol_lookback: int = 60
    beta_lookback: int = 120
    single_name_cap: float = 0.20
    industry_cap: float = 0.40
    small_cap_cap: float = 0.30
    small_cap_threshold: float = 500_000.0  # 万元，约 50 亿
    large_cap_threshold: float = 2_000_000.0  # 万元，约 200 亿
    beta_lo: float = 0.80
    beta_hi: float = 1.20
    max_turnover: float = 0.30
    cost_bps: float = 10.0
    max_gross: float = 1.00

    def as_dict(self) -> dict:
        return asdict(self)


def _pf_num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _round6(value) -> float:
    number = _pf_num(value)
    return 0.0 if number is None else round(number, 6)


def _pf_pct(value) -> str:
    number = _pf_num(value)
    return "—" if number is None else f"{number * 100:.2f}%"


def _pf_ratio(value) -> str:
    number = _pf_num(value)
    return "—" if number is None else f"{number:.2f}"


def _pf_bp(value: float | None) -> str:
    number = _pf_num(value)
    return "—" if number is None else f"{number * 10000:.1f}bp"


def _pf_amount(value) -> str:
    number = _pf_num(value)
    return "—" if number is None else f"{number:,.0f}"


def resolve_portfolio_params(overrides: dict | None = None) -> PortfolioParams:
    """把（可能来自旧 JSON 或页面输入的）参数收敛到可计算范围。"""
    raw = dict(overrides or {})
    base = PortfolioParams()

    def pick(key: str, fallback: float, lo: float, hi: float) -> float:
        value = _pf_num(raw.get(key))
        return float(min(hi, max(lo, fallback if value is None else value)))

    def pick_int(key: str, fallback: int, lo: int, hi: int) -> int:
        value = _pf_num(raw.get(key))
        return int(min(hi, max(lo, fallback if value is None else round(value))))

    band = raw.get("beta_band")
    if isinstance(band, (list, tuple)) and len(band) == 2:
        lo_raw, hi_raw = _pf_num(band[0]), _pf_num(band[1])
    else:
        lo_raw, hi_raw = _pf_num(raw.get("beta_lo")), _pf_num(raw.get("beta_hi"))
    beta_lo = base.beta_lo if lo_raw is None else max(0.05, lo_raw)
    beta_hi = base.beta_hi if hi_raw is None else hi_raw
    if beta_hi <= beta_lo:
        beta_hi = beta_lo + 0.05
    return PortfolioParams(
        vol_target=pick("vol_target", base.vol_target, 0.01, 1.0),
        vol_lookback=pick_int("vol_lookback", base.vol_lookback, 20, 252),
        beta_lookback=pick_int("beta_lookback", base.beta_lookback, 20, 252),
        single_name_cap=pick("single_name_cap", base.single_name_cap, 0.01, 1.0),
        industry_cap=pick("industry_cap", base.industry_cap, 0.01, 1.0),
        small_cap_cap=pick("small_cap_cap", base.small_cap_cap, 0.01, 1.0),
        small_cap_threshold=pick("small_cap_threshold", base.small_cap_threshold, 0.0, 1e12),
        large_cap_threshold=pick("large_cap_threshold", base.large_cap_threshold, 0.0, 1e12),
        beta_lo=beta_lo,
        beta_hi=beta_hi,
        max_turnover=pick("max_turnover", base.max_turnover, 0.0, 1.0),
        cost_bps=pick("cost_bps", base.cost_bps, 0.0, 200.0),
        max_gross=pick("max_gross", base.max_gross, 0.0, 1.0),
    )


def cap_bucket(total_mv, params: PortfolioParams) -> str:
    """市值档：small / mid / large / unknown（缺市值时不猜测）。"""
    cap = _pf_num(total_mv)
    if cap is None or cap <= 0:
        return "unknown"
    if cap < params.small_cap_threshold:
        return "small"
    if cap < params.large_cap_threshold:
        return "mid"
    return "large"


def _weights_differ(left: dict[str, float], right: dict[str, float], eps: float = 1e-9) -> bool:
    keys = set(left) | set(right)
    return any(abs(left.get(k, 0.0) - right.get(k, 0.0)) > eps for k in keys)


def _cap_single_name(weights: dict[str, float], cap: float) -> dict[str, float]:
    """单票上限：超限部分按剩余空间比例再分配，全满时留现金。"""
    out = dict(weights)
    for _ in range(64):
        over = [code for code, weight in out.items() if weight > cap + 1e-12]
        if not over:
            break
        freed = 0.0
        for code in over:
            freed += out[code] - cap
            out[code] = cap
        room = {code: cap - weight for code, weight in out.items() if weight < cap - 1e-12}
        total_room = sum(room.values())
        if total_room <= 1e-12:
            break
        add = min(freed, total_room)
        for code, remainder in room.items():
            out[code] += add * (remainder / total_room)
    return out


def _cap_groups(
    weights: dict[str, float],
    group_of: dict[str, str],
    group_caps: dict[str, float],
    single_cap: float,
    *,
    block_of: dict[str, str] | None = None,
    block_caps: dict[str, float] | None = None,
) -> dict[str, float]:
    """分组上限（行业 / 市值档）：超额部分按剩余空间分给组外股票。

    block_of/block_caps 给出第二维上限（例如裁剪行业时同时受小市值档约束）：
    接收方只会拿到“两维都放得下”的权重，避免裁剪一维时撑破另一维。
    """
    out = dict(weights)
    for _ in range(64):
        totals: dict[str, float] = {}
        block_totals: dict[str, float] = {}
        for code, weight in out.items():
            group = group_of.get(code, "")
            totals[group] = totals.get(group, 0.0) + weight
            if block_of is not None:
                block = block_of.get(code, "")
                block_totals[block] = block_totals.get(block, 0.0) + weight
        over = [
            group
            for group, total in totals.items()
            if total > group_caps.get(group, math.inf) + 1e-12
        ]
        if not over:
            break
        moved = False
        for group in sorted(over):
            cap = group_caps[group]
            scale = cap / totals[group]
            freed = 0.0
            for code in [c for c in out if group_of.get(c, "") == group and out[c] > 1e-12]:
                new_weight = out[code] * scale
                freed += out[code] - new_weight
                out[code] = new_weight
            if freed <= 1e-12:
                continue
            room: dict[str, float] = {}
            block_room: dict[str, float] = {}
            for code, weight in out.items():
                if group_of.get(code, "") == group or weight >= single_cap - 1e-12:
                    continue
                limit = single_cap - weight
                if block_of is not None and block_caps is not None:
                    block = block_of.get(code, "")
                    block_cap = block_caps.get(block, math.inf)
                    if not math.isinf(block_cap):
                        if block not in block_room:
                            block_room[block] = max(0.0, block_cap - block_totals.get(block, 0.0))
                        limit = min(limit, block_room[block])
                if limit > 1e-12:
                    room[code] = limit
            total_room = sum(room.values())
            if total_room <= 1e-12:
                continue
            add = min(freed, total_room)
            shares = {code: add * (limit / total_room) for code, limit in room.items()}
            # 同一 block 的多个接收方共用一份余量：按 block 压缩后再落权重，避免重复使用额度。
            blocks: dict[str, str] = block_of if block_of is not None else {}
            for block, left in block_room.items():
                block_alloc = sum(
                    share for code, share in shares.items() if blocks.get(code, "") == block
                )
                if block_alloc > left + 1e-12 and block_alloc > 0:
                    factor = left / block_alloc
                    for code, share in shares.items():
                        if blocks.get(code, "") == block:
                            shares[code] = share * factor
            for code, share in shares.items():
                out[code] += share
            moved = True
        if not moved:
            break
    return out


def _weighted_beta(weights: dict[str, float], betas: dict[str, float | None]) -> float | None:
    total = 0.0
    weighted = 0.0
    for code, weight in weights.items():
        if weight <= 0:
            continue
        beta = _pf_num(betas.get(code))
        if beta is None:
            continue
        weighted += weight * beta
        total += weight
    return weighted / total if total > 1e-12 else None


def _shift_beta(
    weights: dict[str, float],
    betas: dict[str, float | None],
    lo: float,
    hi: float,
    single_cap: float,
) -> dict[str, float]:
    """beta 区间：从高 beta 股票向低 beta 股票平移权重（反向同理）。

    只平移有 beta 的个票：缺失 beta 的权重保持不变（与报告口径一致，不按 1.0 顶替）。
    """
    out = dict(weights)
    known = {
        code: value
        for code, value in ((code, _pf_num(betas.get(code))) for code in out)
        if value is not None
    }
    if len(known) < 2:
        return out
    ordered = sorted(known, key=lambda code: (known[code], code))
    for _ in range(128):
        beta_now = _weighted_beta(out, betas)
        if beta_now is None or lo - 1e-9 <= beta_now <= hi + 1e-9:
            break
        if beta_now > hi:
            donors = list(reversed(ordered))
            receivers = ordered
            gap = beta_now - hi
        else:
            donors = ordered
            receivers = list(reversed(ordered))
            gap = lo - beta_now
        donor = next((code for code in donors if out[code] > 1e-12), None)
        if donor is None:
            break
        receiver = next(
            (
                code
                for code in receivers
                if code != donor
                and known[code] != known[donor]
                and out[code] < single_cap - 1e-12
            ),
            None,
        )
        if receiver is None:
            break
        spread = abs(known[donor] - known[receiver])
        if spread <= 1e-12:
            break
        amount = min(gap / spread, out[donor], single_cap - out[receiver])
        if amount <= 1e-12:
            break
        out[donor] -= amount
        out[receiver] += amount
    return out


def _cap_breaches(
    weights: dict[str, float],
    industry_of: dict[str, str],
    bucket_of: dict[str, str],
    params: PortfolioParams,
) -> list[str]:
    """硬上限终检：单票 / 行业 / 小市值档越界项（beta 是软约束，单独记录）。"""
    breaches: list[str] = []
    industries: dict[str, float] = {}
    small = 0.0
    for code, weight in weights.items():
        if weight <= 1e-9:
            continue
        if weight > params.single_name_cap + 1e-6:
            breaches.append(f"single_name:{code}")
        industry = industry_of.get(code, "")
        industries[industry] = industries.get(industry, 0.0) + weight
        if bucket_of.get(code, "") == "small":
            small += weight
    for industry, total in sorted(industries.items()):
        if total > params.industry_cap + 1e-6:
            breaches.append(f"industry:{industry}")
    if small > params.small_cap_cap + 1e-6:
        breaches.append("market_cap:small")
    return breaches


def _apply_constraints(
    weights: dict[str, float],
    industry_of: dict[str, str],
    bucket_of: dict[str, str],
    betas: dict[str, float | None],
    params: PortfolioParams,
) -> tuple[dict[str, float], dict[str, bool], list[str]]:
    """单票 → 行业 → 市值档 → beta 交替裁剪；末尾压实硬上限并返回越界项。"""
    current = dict(weights)
    binding = {"single_name": False, "industry": False, "market_cap": False, "beta": False}
    industry_caps = dict.fromkeys(set(industry_of.values()), params.industry_cap)
    small_caps = {"small": params.small_cap_cap}

    def _cap_industry(state: dict[str, float]) -> dict[str, float]:
        # 行业裁剪时接收方同时受小市值档剩余空间限制，避免拆东墙补西墙。
        return _cap_groups(
            state,
            industry_of,
            industry_caps,
            params.single_name_cap,
            block_of=bucket_of,
            block_caps=small_caps,
        )

    def _cap_small(state: dict[str, float]) -> dict[str, float]:
        return _cap_groups(
            state,
            bucket_of,
            small_caps,
            params.single_name_cap,
            block_of=industry_of,
            block_caps=industry_caps,
        )

    for _ in range(6):
        start = dict(current)
        current = _cap_single_name(current, params.single_name_cap)
        binding["single_name"] = binding["single_name"] or _weights_differ(start, current)
        step_start = dict(current)
        current = _cap_industry(current)
        binding["industry"] = binding["industry"] or _weights_differ(step_start, current)
        step_start = dict(current)
        current = _cap_small(current)
        binding["market_cap"] = binding["market_cap"] or _weights_differ(step_start, current)
        step_start = dict(current)
        current = _shift_beta(current, betas, params.beta_lo, params.beta_hi, params.single_name_cap)
        binding["beta"] = binding["beta"] or _weights_differ(step_start, current)
        if not _weights_differ(start, current):
            break
    # 硬上限必须最终成立：beta 平移/换手混合都可能把权重推回上限之外。
    for _ in range(4):
        before = dict(current)
        current = _cap_single_name(current, params.single_name_cap)
        current = _cap_industry(current)
        current = _cap_small(current)
        if not _weights_differ(before, current):
            break
    return current, binding, _cap_breaches(current, industry_of, bucket_of, params)


def _risk_stats(
    weights: dict[str, float],
    cov: pd.DataFrame | None,
    vols: dict[str, float | None],
) -> tuple[float | None, str, list[str]]:
    """组合年化波动率：(sigma, 模型, 缺失波动率的代码)。

    协方差完整时用协方差；否则退化为对角（各票独立）。缺失个票的波动率不再当作 0：
    全部缺失返回 (None, "unavailable")，部分缺失返回可用个票的下界并标 "partial"。
    """
    codes = [code for code, weight in weights.items() if weight > 0]
    if not codes:
        return None, "none", []
    if cov is not None and all(code in cov.index and code in cov.columns for code in codes):
        sub = cov.loc[codes, codes]
        if not sub.isna().to_numpy().any():
            vector = np.array([weights[code] for code in codes], dtype=float)
            variance = float(vector @ sub.to_numpy(dtype=float) @ vector)
            return math.sqrt(max(variance, 0.0)), "covariance", []
    missing = [code for code in codes if _pf_num(vols.get(code)) is None]
    present = [code for code in codes if code not in missing]
    if not present:
        return None, "unavailable", missing
    variance = sum(
        (weights[code] * float(_pf_num(vols[code]) or 0.0)) ** 2 for code in present
    )
    return math.sqrt(max(variance, 0.0)), ("partial" if missing else "diagonal"), missing


def _apply_vol_target(
    weights: dict[str, float],
    params: PortfolioParams,
    cov: pd.DataFrame | None,
    vols: dict[str, float | None],
) -> dict:
    """波动率目标：只向下缩放，不加杠杆；被换手上限拉回后可能高于目标。"""
    gross = sum(weight for weight in weights.values() if weight > 0)
    sigma, _, missing_vol = _risk_stats(weights, cov, vols)
    scale = 1.0
    if sigma is not None and sigma > 0:
        scale = min(scale, params.vol_target / sigma)
    if gross > 0:
        scale = min(scale, params.max_gross / gross)
    scaled = dict(weights) if scale >= 1.0 else {code: weight * scale for code, weight in weights.items()}
    sigma_after, model_after, missing_after = _risk_stats(scaled, cov, vols)
    breached = bool(
        sigma_after is not None and sigma_after > params.vol_target * (1 + 1e-6)
    )
    return {
        "weights": scaled,
        "risk_model": model_after,
        "vol_missing": sorted(set(missing_vol) | set(missing_after)),
        "sigma_before_scale": None if sigma is None else round(sigma, 6),
        "sigma_after": None if sigma_after is None else round(sigma_after, 6),
        "scale": round(scale, 6),
        "vol_breached": breached,
    }


def _previous_map(previous_weights: dict[str, float] | None) -> dict[str, float]:
    return {
        str(code): number
        for code, value in (previous_weights or {}).items()
        if (number := _pf_num(value)) is not None
    }


def _blend_toward_previous(
    target: dict[str, float],
    previous_weights: dict[str, float] | None,
    params: PortfolioParams,
) -> tuple[dict[str, float], float, bool]:
    """换手上限：只在当前 TopN 成员内做凸组合，成员始终由上游推荐决定。"""
    previous = _previous_map(previous_weights)
    base = {code: float(previous.get(code, 0.0)) for code in target}
    traded_target = sum(abs(target[code] - base[code]) for code in target)
    traded_target += sum(
        abs(weight) for code, weight in previous.items() if code not in target
    )
    one_way_target = 0.5 * traded_target
    capped = bool(previous) and one_way_target > params.max_turnover + 1e-12
    alpha = params.max_turnover / one_way_target if capped and one_way_target > 0 else 1.0
    blended = {code: base[code] + alpha * (target[code] - base[code]) for code in target}
    return blended, alpha, capped


def _turnover_stats(
    final: dict[str, float],
    previous_weights: dict[str, float] | None,
    params: PortfolioParams,
    target: dict[str, float],
    *,
    alpha: float,
    capped: bool,
    forced: bool,
    previous_run_id: str | None = None,
    previous_data_as_of: str | None = None,
    basis_source: str | None = None,
    basis_error: str | None = None,
) -> dict:
    """按最终权重结算换手与成本（换手上限被硬约束推翻时如实记为 relaxed）。"""
    previous = _previous_map(previous_weights)
    codes = list(dict.fromkeys([*final, *target, *previous]))

    def _one_way(weights: dict[str, float]) -> tuple[float, float]:
        traded = sum(
            abs(float(weights.get(code, 0.0)) - float(previous.get(code, 0.0)))
            for code in codes
        )
        return traded, 0.5 * traded

    traded_target, one_way_target = _one_way(target)
    traded, one_way = _one_way(final)
    if one_way > params.max_turnover + 1e-12 and capped:
        status = "relaxed"
    elif capped:
        status = "capped"
    else:
        status = "ok"
    return {
        "previous_available": bool(previous),
        "previous_run_id": previous_run_id if previous else None,
        "previous_data_as_of": previous_data_as_of if previous else None,
        "one_way_target": round(one_way_target, 6),
        "one_way": round(one_way, 6),
        "traded_notional": round(traded, 6),
        "cost_pct": round(traded * params.cost_bps / 10_000.0, 6),
        "cost_target_pct": round(traded_target * params.cost_bps / 10_000.0, 6),
        "capped": capped,
        "forced_by_constraints": forced,
        "blend_alpha": round(alpha, 6),
        "max_turnover": params.max_turnover,
        "cost_bps": params.cost_bps,
        "dropped_codes": sorted(code for code in previous if code not in target),
        "status": status,
        "basis": "previous_run" if previous else "cash",
        "basis_source": basis_source or ("ledger" if previous else "cash"),
        "basis_error": basis_error,
    }


def _exposures(
    weights: dict[str, float],
    params: PortfolioParams,
    betas: dict[str, float | None],
    vols: dict[str, float | None],
    cov: pd.DataFrame | None,
    industry_of: dict[str, str],
    bucket_of: dict[str, str],
) -> dict:
    positive = {code: float(weight) for code, weight in weights.items() if weight > 1e-9}
    gross = sum(positive.values())
    industries: dict[str, float] = {}
    buckets: dict[str, float] = {}
    for code, weight in positive.items():
        group = industry_of.get(code) or "其他"
        industries[group] = industries.get(group, 0.0) + weight
        bucket = bucket_of.get(code) or "unknown"
        buckets[bucket] = buckets.get(bucket, 0.0) + weight
    sigma, model, vol_missing = _risk_stats(positive, cov, vols)
    beta = _weighted_beta(positive, betas)
    top_industry = max(industries.items(), key=lambda item: item[1]) if industries else ("", 0.0)
    return {
        "gross": _round6(gross),
        "cash": _round6(max(0.0, 1.0 - gross)),
        "names": len(positive),
        "max_name": _round6(max(positive.values())) if positive else 0.0,
        "vol": None if sigma is None else _round6(sigma),
        "vol_target": params.vol_target,
        "beta": None if beta is None else _round6(beta),
        "top_industry": {"name": top_industry[0], "weight": _round6(top_industry[1])},
        "industries": {key: _round6(value) for key, value in sorted(industries.items())},
        "cap_buckets": {key: _round6(value) for key, value in sorted(buckets.items())},
        "risk_model": model,
        "vol_missing": sorted(vol_missing),
    }


def _cov_digest(cov: pd.DataFrame | None, codes: list[str]) -> dict[str, dict[str, float | None]]:
    """协方差快照：始终输出 codes × codes 全矩阵，缺失行列与 NaN 都记 null。

    不能只输出 cov 实际拥有的行列：replay 会按 holdings 重建完整矩阵并补 null，
    快照若是子集就会出现“整行整列 null 多出来”，digest 不可复现。
    """
    if cov is None:
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for left in codes:
        row: dict[str, float | None] = {}
        for right in codes:
            number = None
            if left in cov.index and right in cov.columns:
                number = _pf_num(cov.loc[left, right])
            row[right] = None if number is None else round(number, 8)
        out[left] = row
    return out


def build_portfolio(
    holdings: list[dict],
    *,
    params: dict | None = None,
    cov: pd.DataFrame | None = None,
    previous_weights: dict[str, float] | None = None,
    previous_run_id: str | None = None,
    previous_data_as_of: str | None = None,
    basis_source: str | None = None,
    basis_error: str | None = None,
) -> dict:
    """约束型组合：输入 TopN 有序列表，输出可复算的权重与约束证据。

    holdings 每项：{code, name, industry, total_mv, vol, beta, rank?}；
    cov 为年化协方差矩阵（缺失时退化为对角波动率）；previous_weights 为上一批组合权重，
    previous_run_id/previous_data_as_of 记录换手基准来自哪一批，便于追溯与复算；
    basis_source/basis_error 记录基准来源（ledger/missing/unavailable）与台账错误。
    """
    resolved = resolve_portfolio_params(params)
    items = [item for item in holdings if isinstance(item, dict) and item.get("code")]
    codes = [str(item["code"]) for item in items]
    names = {str(item["code"]): str(item.get("name") or item["code"]) for item in items}
    industry_of = {
        str(item["code"]): str(item.get("industry") or "其他") for item in items
    }
    total_mv = {str(item["code"]): _pf_num(item.get("total_mv")) for item in items}
    bucket_of = {code: cap_bucket(total_mv.get(code), resolved) for code in codes}
    vols = {str(item["code"]): _pf_num(item.get("vol")) for item in items}
    betas = {str(item["code"]): _pf_num(item.get("beta")) for item in items}
    ranks = {
        str(item["code"]): item.get("rank") if item.get("rank") is not None else index + 1
        for index, item in enumerate(items)
    }
    beta_missing = [code for code in codes if betas.get(code) is None]

    equal = {code: (1.0 / len(codes) if codes else 0.0) for code in codes}
    exposures_before = _exposures(
        equal, resolved, betas, vols, cov, industry_of, bucket_of
    )

    constrained, binding, breaches = _apply_constraints(
        equal, industry_of, bucket_of, betas, resolved
    )
    vol_state = _apply_vol_target(constrained, resolved, cov, vols)
    target = vol_state["weights"]
    blended, alpha, capped = _blend_toward_previous(target, previous_weights, resolved)
    final = blended
    forced = False
    if capped:
        # 硬约束优先：换手混合把权重推回上限之外时重新裁剪，成本按实际成交结算。
        rechecked, rebound, rebreaches = _apply_constraints(
            blended, industry_of, bucket_of, betas, resolved
        )
        if _weights_differ(rechecked, blended):
            final = rechecked
            forced = True
            breaches = rebreaches
            binding = {**binding, **{key: value for key, value in rebound.items() if value}}
    final = {code: weight for code, weight in final.items() if weight > 1e-9}
    turnover = _turnover_stats(
        final,
        previous_weights,
        resolved,
        target,
        alpha=alpha,
        capped=capped,
        forced=forced,
        previous_run_id=previous_run_id,
        previous_data_as_of=previous_data_as_of,
        basis_source=basis_source,
        basis_error=basis_error,
    )
    exposures_after = _exposures(final, resolved, betas, vols, cov, industry_of, bucket_of)

    rows = []
    for code in codes:
        rows.append(
            {
                "code": code,
                "name": names[code],
                "industry": industry_of[code],
                "rank": ranks[code],
                "weight": _round6(final.get(code, 0.0)),
                "vol": None if vols.get(code) is None else _round6(vols[code]),
                "beta": None if betas.get(code) is None else _round6(betas[code]),
                "total_mv": None if total_mv.get(code) is None else _round6(total_mv[code]),
                "cap_bucket": bucket_of[code],
            }
        )

    inputs = {
        "holdings": [
            {
                "code": str(item["code"]),
                "name": names[str(item["code"])],
                "industry": industry_of[str(item["code"])],
                "rank": ranks[str(item["code"])],
                "total_mv": total_mv.get(str(item["code"])),
                "vol": vols.get(str(item["code"])),
                "beta": betas.get(str(item["code"])),
            }
            for item in items
        ],
        "cov": _cov_digest(cov, codes),
        "previous_weights": {
            str(code): number
            for code, value in (previous_weights or {}).items()
            if (number := _pf_num(value)) is not None
        },
        "previous_run_id": previous_run_id,
        "previous_data_as_of": previous_data_as_of,
        "risk_model": vol_state["risk_model"],
    }
    weight_map = {row["code"]: row["weight"] for row in rows}
    digest_payload = {
        "params": resolved.as_dict(),
        "holdings": inputs["holdings"],
        "cov": inputs["cov"],
        "previous_weights": inputs["previous_weights"],
        "weights": weight_map,
    }
    digest = "pf_" + hashlib.sha1(
        json.dumps(digest_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]

    beta_after = exposures_after.get("beta")
    beta_in_band = bool(
        beta_after is not None
        and resolved.beta_lo - 1e-6 <= float(beta_after) <= resolved.beta_hi + 1e-6
    )
    # 缺失与越界必须分开披露：只报 partial 会把“beta 已越出区间”藏起来。
    if beta_after is None:
        beta_status = "unavailable"
    elif not beta_in_band:
        beta_status = "relaxed"
    elif beta_missing:
        beta_status = "partial"
    else:
        beta_status = "ok"
    final_vol = exposures_after.get("vol")
    vol_model = exposures_after.get("risk_model")
    if final_vol is None:
        vol_status = "unavailable"
    elif vol_state["vol_breached"] or float(final_vol) > resolved.vol_target + 1e-6:
        vol_status = "breached"
    elif vol_model == "partial":
        vol_status = "partial"
    else:
        vol_status = "ok"
    # 波动率目标缩放同样是约束：触发时必须在 binding/status 里可见，
    # 否则报告会出现「未触发」与「留现金 33%」自相矛盾。
    binding["vol_target"] = bool(vol_state["scale"] < 1.0 - 1e-12)
    if binding["vol_target"] and vol_status == "ok":
        vol_status = "binding"
    unknown_buckets = [code for code in codes if bucket_of[code] == "unknown"]
    if not unknown_buckets:
        cap_status = "ok"
    elif len(unknown_buckets) == len(codes):
        cap_status = "unavailable"
    else:
        cap_status = "partial"
    constraints = {
        "limits": {
            "vol_target": resolved.vol_target,
            "single_name_cap": resolved.single_name_cap,
            "industry_cap": resolved.industry_cap,
            "small_cap_cap": resolved.small_cap_cap,
            "small_cap_threshold": resolved.small_cap_threshold,
            "large_cap_threshold": resolved.large_cap_threshold,
            "beta_band": [resolved.beta_lo, resolved.beta_hi],
            "max_turnover": resolved.max_turnover,
            "cost_bps": resolved.cost_bps,
            "max_gross": resolved.max_gross,
        },
        "binding": binding,
        "status": {
            "market_cap": cap_status,
            "beta": beta_status,
            "vol_target": vol_status,
            "turnover": turnover["status"],
            "hard_caps": "relaxed" if breaches else "ok",
            "risk_model": vol_state["risk_model"],
            "cash": "constraints_bind" if exposures_after["cash"] > 1e-6 else "fully_invested",
        },
        "beta_missing": beta_missing,
        "beta_in_band": beta_in_band,
        "cap_unknown": unknown_buckets,
        "vol_missing": exposures_after.get("vol_missing") or [],
        "breaches": breaches,
        "beta_portfolio": beta_after,
    }
    notes = [
        (
            "约束型组合：等权起点 + 单票/行业/市值档上限裁剪 + beta 区间平移 + 波动率目标缩放 + "
            "换手上限混合；不使用均值方差或风险平价优化器。"
        ),
        (
            "波动率目标只向下缩放（不加杠杆）；缺失波动率历史时不按 0 处理：全部缺失记 "
            "vol_target=unavailable，部分缺失按可用个票估算（下界）并记 partial。"
        ),
        (
            "硬约束优先于换手：换手混合把权重推回单票/行业/市值上限之外时会重新裁剪，"
            "实际换手超过 max_turnover 时 constraints.status.turnover 记为 relaxed；"
            "硬上限终检越界项写在 constraints.breaches 并记 hard_caps=relaxed。"
        ),
        (
            "权重按上游 TopN 顺序输出，组合层不重排、不改成员；为满足约束允许降为 0 权重并留现金。"
        ),
    ]
    return {
        "version": PORTFOLIO_VERSION,
        "params": resolved.as_dict(),
        "constraints": constraints,
        "weights": rows,
        "exposures": {"before": exposures_before, "after": exposures_after},
        "turnover": turnover,
        "volatility": {
            "sigma_after_constraints": vol_state["sigma_before_scale"],
            "sigma_after_scale": vol_state["sigma_after"],
            "scale": vol_state["scale"],
            "target": resolved.vol_target,
        },
        "digest": digest,
        "inputs": inputs,
        "notes": notes,
    }


def _cov_value(cov_raw: dict, left: str, right: str) -> float:
    """把落盘的协方差快照还原成数值：null/缺失还原为 NaN，保持原风险模型判定。"""
    row = cov_raw.get(left)
    value = row.get(right) if isinstance(row, dict) else None
    number = _pf_num(value)
    return math.nan if number is None else number


def replay_portfolio(portfolio: dict) -> dict:
    """用落盘的 inputs/params 复算组合，供审计验证 digest 与权重可复现。"""
    inputs = portfolio.get("inputs") or {}
    holdings = inputs.get("holdings") or []
    codes = [str(item.get("code")) for item in holdings if isinstance(item, dict) and item.get("code")]
    cov_raw = inputs.get("cov") or {}
    cov = None
    if cov_raw and codes:
        cov = pd.DataFrame(
            [
                [_cov_value(cov_raw, left, right) for right in codes]
                for left in codes
            ],
            index=codes,
            columns=codes,
            dtype=float,
        )
    return build_portfolio(
        holdings,
        params=portfolio.get("params"),
        cov=cov,
        previous_weights=inputs.get("previous_weights"),
        previous_run_id=inputs.get("previous_run_id"),
        previous_data_as_of=inputs.get("previous_data_as_of"),
    )


def _close_returns(frame: pd.DataFrame | None, lookback: int) -> pd.Series | None:
    if frame is None or getattr(frame, "empty", True):
        return None
    if "trade_date" not in frame.columns or "close" not in frame.columns:
        return None
    data = frame[["trade_date", "close"]].copy()
    data["trade_date"] = pd.to_datetime(data["trade_date"])
    data = data.dropna().sort_values("trade_date").drop_duplicates("trade_date")
    series = data.set_index("trade_date")["close"].astype(float).pct_change()
    series = series.replace([np.inf, -np.inf], np.nan).dropna()
    if series.empty:
        return None
    return series.tail(int(lookback)) if lookback > 0 else series


def _covariance(returns: dict[str, pd.Series], lookback: int) -> pd.DataFrame | None:
    usable = {code: series for code, series in returns.items() if series is not None and len(series) >= 20}
    if len(usable) < 2:
        return None
    frame = pd.DataFrame(usable).tail(int(lookback))
    if len(frame.dropna(how="all")) < 20:
        return None
    cov = frame.cov(min_periods=20)
    if cov.to_numpy(dtype=float).size == 0 or np.isnan(cov.to_numpy(dtype=float)).all():
        return None
    return cov * _TRADING_DAYS


def _beta_vs(series: pd.Series | None, benchmark: pd.Series | None) -> float | None:
    if series is None or benchmark is None or series.empty or benchmark.empty:
        return None
    joined = pd.concat([series.rename("stock"), benchmark.rename("bench")], axis=1).dropna()
    if len(joined) < 30:
        return None
    variance = float(joined["bench"].var(ddof=1))
    if variance <= 0:
        return None
    return float(joined["stock"].cov(joined["bench"]) / variance)


def _index_returns(as_of: str, lookback: int) -> pd.Series | None:
    try:
        end = pd.Timestamp(as_of)
        start = end - pd.Timedelta(days=int(max(lookback, 20) * 2) + 30)
        frame = load_index_daily("000300.SH", start=start, end=end)
    except ContractError:
        raise
    except Exception:  # noqa: BLE001 - 基准缺失时 beta 与基准净值降级，不阻断组合生成
        return None
    return _close_returns(frame, int(lookback))


def _market_caps(as_of: str) -> tuple[dict[str, float], str]:
    try:
        from .pit import _caps_on

        caps = _caps_on(as_of)
    except ContractError:
        raise
    except Exception:  # noqa: BLE001 - 市值缓存/数据源不可用时按 unknown 处理，不阻断推荐
        return {}, "unavailable"
    out: dict[str, float] = {}
    for code, value in (caps or {}).items():
        number = _pf_num(value)
        if number is not None and number > 0:
            out[str(code)] = number
    return (out, "ok") if out else ({}, "unavailable")


def _previous_weights_detail(
    run_id: str,
) -> tuple[dict[str, float] | None, str | None, str | None, str, str | None]:
    """上一批组合权重及来源状态：ledger / missing / unavailable。

    基准来源是台账 runs 表（LEDGER-01），不是推荐目录里的 JSON 文件：
    只有同一次 _save 成功登记过 json_path 的批次才可能成为上一批。孤儿 JSON、
    mtime 被复制/恢复改掉的文件、文件名 stamp 与 run 语义时间不一致的历史批次，
    都不会再让换手基准漂移。只取 run_id 严格早于当前批次的最大者，并显式排除
    回填批次（source=backfill_technical 或 run_id 以 backfill_ 开头）。

    返回 (weights, previous_run_id, previous_data_as_of, source, error)：
    source=ledger 表示找到可用基准；missing 表示台账里没有更早的组合批次；
    unavailable 表示台账查询/归档读取失败，error 保留异常文本供报告与诊断。
    """
    try:
        with transaction() as conn:
            rows = conn.execute(
                """SELECT run_id, data_as_of, source, json_path
                   FROM runs
                   WHERE json_path IS NOT NULL AND run_id < ?
                   ORDER BY run_id DESC
                   LIMIT 50""",
                (run_id,),
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - 台账不可用时退化为从现金建仓，不阻断推荐
        return None, None, None, "unavailable", f"{type(exc).__name__}: {exc}"
    if not rows:
        return None, None, None, "missing", None
    read_error: str | None = None
    for row in rows:
        candidate_id = str(row["run_id"] or "")
        if not candidate_id or candidate_id == run_id:
            continue
        source = str(row["source"] or "")
        if candidate_id.startswith("backfill_") or source.startswith("backfill"):
            continue
        try:
            payload = json.loads(
                Path(str(row["json_path"])).read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            read_error = f"{type(exc).__name__}: {exc}"
            continue
        if not isinstance(payload, dict):
            read_error = "归档内容不是 JSON 对象"
            continue
        # 台账 json_path 必须指向同 run 的归档，防止复制/错配的文件被当成基准。
        if str(payload.get("run_id") or "") != candidate_id:
            read_error = f"归档 run_id 与台账不一致：{payload.get('run_id')}"
            continue
        block = payload.get("portfolio") or {}
        weights = {
            str(item.get("code")): number
            for item in block.get("weights") or []
            if isinstance(item, dict) and (number := _pf_num(item.get("weight"))) is not None
        }
        weights = {code: number for code, number in weights.items() if number > 0}
        if weights:
            previous_as_of = str(payload.get("data_as_of") or "") or None
            return weights, candidate_id, previous_as_of, "ledger", None
    if read_error:
        return None, None, None, "unavailable", read_error
    return None, None, None, "missing", None


def _previous_weights(
    run_id: str,
) -> tuple[dict[str, float] | None, str | None, str | None]:
    """兼容入口：只返回权重/批次/日期；来源状态由 _previous_weights_detail 提供。"""
    weights, previous_run_id, previous_data_as_of, _source, _error = (
        _previous_weights_detail(run_id)
    )
    return weights, previous_run_id, previous_data_as_of


def portfolio_nav(
    weights: dict[str, float],
    price_frames: dict[str, pd.DataFrame],
    lookback: int = 60,
    benchmark_returns: pd.Series | None = None,
) -> dict:
    """静态权重回看净值：权重固定为组合输出，逐日按收益加总（现金收益按 0）。"""
    series_map: dict[str, pd.Series] = {}
    for code, weight in weights.items():
        number = _pf_num(weight)
        if number is None or number <= 1e-9:
            continue
        returns = _close_returns(price_frames.get(code), int(lookback))
        if returns is not None and not returns.empty:
            series_map[code] = returns
    base: dict = {"basis": "static_weight_index", "lookback": int(lookback), "points": []}
    if not series_map:
        base["reason"] = "缺少可对齐的收盘价历史"
        return base
    frame = pd.DataFrame(series_map).sort_index().tail(int(lookback)).fillna(0.0)
    weight_vector = pd.Series({code: float(weights[code]) for code in frame.columns})
    portfolio_returns = frame.mul(weight_vector, axis=1).sum(axis=1)
    baseline_returns = frame.mean(axis=1)
    bench = None
    if benchmark_returns is not None and not benchmark_returns.empty:
        bench = benchmark_returns.reindex(frame.index).fillna(0.0)
    points = []
    nav_portfolio = nav_baseline = nav_bench = 1.0
    for date in frame.index:
        nav_portfolio *= 1.0 + float(portfolio_returns.loc[date])
        nav_baseline *= 1.0 + float(baseline_returns.loc[date])
        point = {
            "date": pd.Timestamp(date).strftime("%Y-%m-%d"),
            "portfolio": _round6(nav_portfolio),
            "baseline": _round6(nav_baseline),
        }
        if bench is not None:
            nav_bench *= 1.0 + float(bench.loc[date])
            point["benchmark"] = _round6(nav_bench)
        points.append(point)
    base.update(
        {
            "start": points[0]["date"],
            "end": points[-1]["date"],
            "points": points,
            "portfolio_total": _round6(nav_portfolio - 1.0),
            "baseline_total": _round6(nav_baseline - 1.0),
        }
    )
    if bench is not None:
        base["benchmark"] = "000300.SH"
        base["benchmark_total"] = _round6(nav_bench - 1.0)
    return base


def build_run_portfolio(
    final_rows: list[dict],
    daily_map: dict[str, pd.DataFrame],
    data_as_of: str,
    run_id: str,
    params: dict | None = None,
) -> dict:
    """把一次推荐的 TopN 变成组合层结果：市值/beta/波动率取自同一批日线。"""
    resolved = resolve_portfolio_params(params)
    index_returns = _index_returns(data_as_of, resolved.beta_lookback)
    caps_map, caps_status = _market_caps(data_as_of)
    holdings = []
    series_map: dict[str, pd.Series] = {}
    for index, row in enumerate(final_rows):
        code = str(row["code"])
        long_returns = _close_returns(daily_map.get(code), resolved.beta_lookback)
        returns = long_returns.tail(resolved.vol_lookback) if long_returns is not None else None
        if returns is not None and not returns.empty:
            series_map[code] = returns
        vol = None
        if returns is not None and len(returns) >= 20:
            vol = float(returns.std(ddof=1) * math.sqrt(_TRADING_DAYS))
        holdings.append(
            {
                "code": code,
                "rank": index + 1,
                "name": str(row.get("name") or code),
                "industry": str(row.get("industry") or "其他"),
                "total_mv": caps_map.get(code),
                "vol": vol,
                "beta": _beta_vs(long_returns, index_returns),
            }
        )
    cov = _covariance(series_map, resolved.vol_lookback)
    previous, previous_run_id, previous_data_as_of, basis_source, basis_error = (
        _previous_weights_detail(run_id)
    )
    portfolio = build_portfolio(
        holdings,
        params=resolved.as_dict(),
        cov=cov,
        previous_weights=previous,
        previous_run_id=previous_run_id,
        previous_data_as_of=previous_data_as_of,
        basis_source=basis_source,
        basis_error=basis_error,
    )
    portfolio["run_id"] = run_id
    portfolio["data_as_of"] = data_as_of
    weights = {row["code"]: float(row["weight"]) for row in portfolio["weights"]}
    portfolio["nav"] = portfolio_nav(
        weights,
        daily_map,
        lookback=resolved.vol_lookback,
        benchmark_returns=index_returns,
    )
    status = portfolio["constraints"]["status"]
    status["market_cap"] = caps_status if caps_status != "ok" else status["market_cap"]
    status["benchmark"] = "000300.SH" if index_returns is not None else "unavailable"
    return portfolio


def _portfolio_markdown(block: dict | None, *, level: int = 2) -> str:
    if not block:
        return ""
    hashes = "#" * max(1, min(6, int(level)))
    params = block.get("params") or {}
    constraints = block.get("constraints") or {}
    limits = constraints.get("limits") or {}
    status = constraints.get("status") or {}
    binding = constraints.get("binding") or {}
    before = (block.get("exposures") or {}).get("before") or {}
    after = (block.get("exposures") or {}).get("after") or {}
    turnover = block.get("turnover") or {}
    nav = block.get("nav") or {}
    weights = block.get("weights") or []
    band = limits.get("beta_band") or [params.get("beta_lo"), params.get("beta_hi")]
    lines = [
        f"{hashes} 组合层（约束型）",
        "",
        (f"**参数**：目标波动率 {_pf_pct(limits.get('vol_target'))} · 单票上限 {_pf_pct(limits.get('single_name_cap'))}"
         f" · 行业上限 {_pf_pct(limits.get('industry_cap'))} · 小市值上限 {_pf_pct(limits.get('small_cap_cap'))}"
         f"（阈值 {_pf_amount(limits.get('small_cap_threshold'))} 万元）"
         f" · beta 区间 [{_pf_ratio(band[0])}, {_pf_ratio(band[1])}]"
         f" · 单边换手上限 {_pf_pct(limits.get('max_turnover'))}"
         f" · 单边成本 {_pf_ratio(limits.get('cost_bps'))} bp"
         f" · 波动率/协方差窗口 {params.get('vol_lookback') or '—'} 日"
         f" · beta 窗口 {params.get('beta_lookback') or '—'} 日"),
        "",
    ]
    active = [
        label
        for key, label in (
            ("single_name", "单票上限"),
            ("industry", "行业上限"),
            ("market_cap", "小市值上限"),
            ("beta", "beta 区间"),
            ("vol_target", "波动率目标"),
        )
        if binding.get(key)
    ]
    lines.append(
        "**约束状态**：" + ("触发 " + "、".join(active) if active else "未触发（等权组合本身满足全部上限与波动率目标）")
    )
    if status.get("market_cap") == "unavailable":
        lines.append("- 市值档：上游市值缓存不可用，本次全部按 unknown 处理，未施加小市值上限。")
    elif status.get("market_cap") == "partial":
        lines.append("- 市值档：部分股票缺少市值，缺失者按 unknown 处理。")
    beta_text = (
        f"组合 beta {_pf_ratio(constraints.get('beta_portfolio'))}"
        f"，目标区间 [{_pf_ratio(band[0])}, {_pf_ratio(band[1])}]"
    )
    missing_beta = constraints.get("beta_missing") or []
    missing_text = (
        f"；{len(missing_beta)} 只缺少 beta 历史，不参与组合 beta 与 beta 平移" if missing_beta else ""
    )
    if status.get("beta") == "unavailable":
        lines.append(f"- beta：缺少可用的 beta 历史，本次未做 beta 校验（{beta_text}）。")
    elif status.get("beta") == "relaxed":
        lines.append(
            f"- beta：受单票/行业上限限制，组合 beta 未能落在目标区间（{beta_text}{missing_text}）。"
        )
    elif status.get("beta") == "partial":
        lines.append(
            "- beta：部分股票缺少 beta 历史，这些个票不参与组合 beta 与 beta 平移（保留为缺失）；"
            f"缺失不影响区间判断（{beta_text}）。"
        )
    if status.get("vol_target") == "unavailable":
        lines.append("- 波动率：缺少可用的个股波动率历史，本次未做波动率目标校验（缺失不按 0 处理）。")
    elif status.get("vol_target") == "partial":
        lines.append("- 波动率：部分个票缺少波动率历史，组合波动率按可用个票估算（下界）。")
    elif status.get("vol_target") == "breached":
        lines.append("- 波动率：按最终权重复算的组合波动率高于目标（换手混合或硬约束裁剪导致）。")
    if status.get("turnover") == "relaxed":
        lines.append("- 换手：硬约束优先于换手上限，实际换手超过上限，按实际成交计成本。")
    if status.get("hard_caps") == "relaxed":
        breaches = constraints.get("breaches") or []
        lines.append(
            "- 硬上限：迭代后仍有越界项（" + ("、".join(breaches) or "见 constraints.breaches") + "）。"
        )
    lines.append("")

    def _industry_weight(exposures: dict) -> str:
        return _pf_pct((exposures.get("top_industry") or {}).get("weight"))

    lines.extend(
        [
            "**约束前后对比**",
            "",
            "| 指标 | 约束前（等权） | 约束后 |",
            "| --- | --- | --- |",
            f"| 股票数 | {before.get('names', 0)} | {after.get('names', 0)} |",
            f"| 总权重 | {_pf_pct(before.get('gross'))} | {_pf_pct(after.get('gross'))} |",
            f"| 现金 | {_pf_pct(before.get('cash'))} | {_pf_pct(after.get('cash'))} |",
            f"| 最大单票 | {_pf_pct(before.get('max_name'))} | {_pf_pct(after.get('max_name'))} |",
            f"| 年化波动率 | {_pf_pct(before.get('vol'))} | {_pf_pct(after.get('vol'))} |",
            f"| 目标波动率 | {_pf_pct(before.get('vol_target'))} | {_pf_pct(after.get('vol_target'))} |",
            f"| 组合 beta | {_pf_ratio(before.get('beta'))} | {_pf_ratio(after.get('beta'))} |",
            f"| 最大行业权重 | {_industry_weight(before)} | {_industry_weight(after)} |",
            (f"| 小市值权重 | {_pf_pct((before.get('cap_buckets') or {}).get('small'))}"
             f" | {_pf_pct((after.get('cap_buckets') or {}).get('small'))} |"),
            "",
        ]
    )
    if weights:
        lines.extend(
            [
                "**组合权重（按 TopN 顺序，不重排）**",
                "",
                "| 排名 | 代码 | 名称 | 行业 | 权重 | 年化波动 | beta | 市值档 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for row in weights:
            rank = row.get("rank")
            lines.append(
                f"| {rank if rank is not None else '—'} | {row.get('code', '')} | {row.get('name', '')} | "
                f"{row.get('industry', '')} | {_pf_pct(row.get('weight'))} | {_pf_pct(row.get('vol'))} | "
                f"{_pf_ratio(row.get('beta'))} | {row.get('cap_bucket', '')} |"
            )
        lines.append("")
    if turnover.get("previous_available"):
        previous_text = "- 上一批次权重：可用（按上一批组合权重计换手"
        if turnover.get("previous_run_id"):
            previous_text += (
                f"：{turnover.get('previous_run_id')}"
                f" · data_as_of {turnover.get('previous_data_as_of') or '—'}"
                f" · 来源 {turnover.get('basis_source') or 'ledger'}"
            )
        previous_text += "）"
    else:
        basis_source = str(turnover.get("basis_source") or "cash")
        if basis_source == "missing":
            previous_text = "- 上一批次权重：无（台账中没有更早的组合批次，按从现金建仓计换手）"
        elif basis_source == "unavailable":
            basis_error = turnover.get("basis_error")
            detail = f"；{basis_error}" if basis_error else ""
            previous_text = (
                "- 上一批次权重：台账不可用（按从现金建仓计换手，不施加上限"
                f"{detail}）"
            )
        else:
            previous_text = "- 上一批次权重：不可用（按从现金建仓计换手，不施加上限）"
    lines.extend(
        [
            "**换手与成本**",
            "",
            (f"- 单边换手 {_pf_pct(turnover.get('one_way'))}"
             f"（上限 {_pf_pct(turnover.get('max_turnover'))}；目标换手 {_pf_pct(turnover.get('one_way_target'))}；"
             f"{'已按上限截断' if turnover.get('capped') else '未截断'}；"
             f"混合系数 {_pf_ratio(turnover.get('blend_alpha'))}；"
             f"状态 {turnover.get('status') or 'ok'}）"),
            (f"- 成交额占比 {_pf_pct(turnover.get('traded_notional'))}"
             f"；成本 {_pf_bp(turnover.get('cost_pct'))}"
             f"（{_pf_ratio(turnover.get('cost_bps'))} bp/单边）"),
            previous_text,
            "",
        ]
    )
    if nav.get("points"):
        bench_text = (
            f" vs 基准 {_pf_pct(nav.get('benchmark_total'))}"
            if nav.get("benchmark_total") is not None
            else ""
        )
        lines.extend(
            [
                "**净值（静态权重回看）**",
                "",
                (f"- 区间 {nav.get('start')} → {nav.get('end')}（{nav.get('basis')}）"
                 f"；组合 {_pf_pct(nav.get('portfolio_total'))}"
                 f" vs 等权基线 {_pf_pct(nav.get('baseline_total'))}{bench_text}"),
                "",
            ]
        )
    else:
        lines.extend(["**净值**：历史对齐不足，未生成静态权重净值。", ""])
    lines.extend(
        [
            (f"**追溯**：run_id {block.get('run_id') or '—'} · "
             f"data_as_of {block.get('data_as_of') or '—'} · digest {block.get('digest') or '—'}"),
            "",
            (
                "> 约束型组合：等权起点 + 上限裁剪 + beta 平移 + 波动率目标缩放 + 换手混合；"
                "不使用均值方差/风险平价优化器。权重为研究口径，不构成投资建议。"
            ),
        ]
    )
    return "\n".join(lines)


def _load_run_payload(run_id: str | None) -> tuple[dict | None, str]:
    try:
        from .ledger import get_run, latest_run

        row = get_run(str(run_id)) if run_id else latest_run()
    except Exception as exc:  # noqa: BLE001 - 台账不可用时页面降级为提示，不影响推荐主流程
        return None, f"读取台账失败：{type(exc).__name__}: {exc}"
    if not row:
        return None, "未找到该批次（台账为空或 run_id 不存在）。"
    path = row.get("json_path")
    if not path:
        return None, "台账缺少 JSON 路径，无法读取组合层。"
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"读取批次 JSON 失败：{type(exc).__name__}: {exc}"
    return (payload, "") if isinstance(payload, dict) else (None, "批次 JSON 结构异常。")


def portfolio_view_markdown(run_id: str | None = None) -> str:
    """组合层页面视图：按 run_id 读回同一份 JSON 的组合块，不重算权重。"""
    payload, error = _load_run_payload(run_id)
    if error:
        return f"### 组合层（约束型）\n\n{error}"
    block = (payload or {}).get("portfolio")
    if not block:
        diag = ((payload or {}).get("diagnostics") or {}).get("portfolio") or {}
        if isinstance(diag, dict) and diag.get("status") == "failed":
            detail = diag.get("error") or "未知原因"
            return (
                "### 组合层（约束型）\n\n"
                f"本次组合层生成失败，未落盘权重：{detail}\n\n"
                "推荐结果本身不受影响；可重跑一次生成组合层。"
            )
        return (
            "### 组合层（约束型）\n\n"
            "该批次未落盘组合层（批次生成于 plan-20261128-003 之前）。"
            "重新生成一次即可得到权重、约束与成本。"
        )
    return _portfolio_markdown(block, level=3)


def generate_recommendation(
    universe_text: str = "",
    top_n: int = 5,
    candidate_n: int = 15,
    news_days: int = 7,
    use_llm: bool = True,
    progress=None,
) -> Recommendation:
    started = time.time()
    top_n = max(1, min(10, int(top_n)))
    candidate_n = max(top_n, min(30, int(candidate_n)))
    news_days = max(1, min(30, int(news_days)))
    now = datetime.now()
    generated_at = now.isoformat(timespec="seconds")
    run_id = f"rec_{now:%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:8]}"

    def step(value: float, text: str) -> None:
        if progress is not None:
            progress(value, desc=text)

    step(0.02, "读取股票池")
    codes = parse_universe(universe_text)
    if not codes:
        raise ValueError("股票池为空：请在 stocks.csv 中加入代码，或手动输入 6 位代码")

    basic = stock_basic()
    meta = basic.set_index("ts_code")
    failed: list[dict] = []
    degraded: dict[str, dict] = {}
    step(0.05, f"加载 {len(codes)} 只股票日线")
    daily_map = load_many(codes, progress, diagnostics=failed, quality=degraded)

    # 停牌/长期无新 bar 的股票不参与打分，也不再拉高全池 as_of
    last_dates = {
        code: pd.Timestamp(df["trade_date"].max())
        for code, df in daily_map.items()
        if df is not None and not df.empty
    }
    if not last_dates:
        detail = "；".join(f"{x['code']}:{x['error']}" for x in failed[:8]) or "全部为空"
        raise ValueError(f"没有可计算技术分的股票；加载失败明细：{detail}")
    market_as_of = max(last_dates.values())
    expected = last_completed_trade_date(now)
    # 数据可靠性策略：只有“全部已加载标的都来自降级缓存”时才放行陈旧守卫。
    # 否则 Tushare 夜间故障会让推荐完全不可用；放行后每一行仍带 data_quality 标记，
    # 并在 diagnostics/status 中显式说明，不能伪装成正常新鲜数据。
    market_degraded = bool(last_dates) and len(degraded) == len(last_dates)
    bypassed_stale_guard = False
    if expected is not None and pd.Timestamp(market_as_of) < pd.Timestamp(expected) and now.hour >= 15:
        if market_degraded:
            bypassed_stale_guard = True
        else:
            raise StaleDataError(
                f"日线数据未更新：data_as_of={market_as_of:%Y-%m-%d} < expected={expected:%Y-%m-%d}；"
                "本次不生成推荐，等待数据源更新后重试。"
            )
    trade_cal = load_trade_cal()
    open_days = trade_cal.loc[trade_cal["is_open"] == 1, "cal_date"]

    def _gap(last, market) -> int:
        return int(
            ((open_days > pd.Timestamp(last)) & (open_days <= pd.Timestamp(market))).sum()
        )

    stale_codes = [
        code for code, last in last_dates.items()
        if _gap(last, market_as_of) > 5
    ]
    for code in stale_codes:
        daily_map.pop(code, None)
        failed.append({"code": code, "error": f"stale last_bar={last_dates[code]:%Y-%m-%d}"})
    if not daily_map:
        raise ValueError("全部股票都停牌/数据过期，无法生成推荐")

    step(0.36, "计算技术分")
    rows = []
    for code, df in daily_map.items():
        ts = technical_score(df)
        if not ts:
            failed.append({"code": code, "error": "insufficient history for technical score"})
            continue
        info = meta.loc[code] if code in meta.index else None
        item_quality = degraded.get(code) or {}
        rows.append(
            {
                "code": code,
                "name": str(info["name"]) if info is not None else code,
                "industry": str(info["industry"]) if info is not None else "",
                "last_bar_date": pd.Timestamp(df["trade_date"].max()).strftime("%Y-%m-%d"),
                "data_quality": "degraded" if item_quality else "ok",
                "cache_as_of": item_quality.get("cache_as_of"),
                "degraded_reason": item_quality.get("reason", ""),
                **ts,
            }
        )
    if not rows:
        raise ValueError("没有可计算技术分的股票（日线不足 60 根）")
    rows.sort(key=lambda x: x["technical_score"], reverse=True)

    # 绝对分容易在 100 附近饱和；混入横截面排名，避免所有候选都是 100 分
    raw_scores = pd.Series([r["technical_score"] for r in rows], dtype=float)
    ranks = raw_scores.rank(pct=True) * 100.0
    for row, rank in zip(rows, ranks):
        row["technical_raw"] = row["technical_score"]
        row["technical_rank"] = float(rank)
        row["technical_score"] = round(
            TECHNICAL_BLEND["absolute"] * row["technical_raw"]
            + TECHNICAL_BLEND["rank"] * row["technical_rank"],
            1,
        )
    rows.sort(key=lambda x: x["technical_score"], reverse=True)
    candidates = rows[:candidate_n]

    step(0.46, "抓取公告/研报/新闻/政策")
    cand_codes = [r["code"] for r in candidates]
    announcements = fetch_announcements(cand_codes, days=30)
    reports = fetch_reports(days=7)
    news = fetch_news(days=min(3, news_days))
    major = fetch_major_news(days=news_days)
    policy = fetch_policy(days=news_days)

    step(0.64, "聚合事件分")
    evidence_map: dict[str, list[dict]] = {}
    evidence_dropped = 0
    generated_ts = pd.Timestamp(generated_at)
    for row in candidates:
        evidence = evidence_for_stock(
            row["code"],
            row["name"],
            row["industry"],
            announcements,
            reports,
            news,
            major,
            policy,
            limit=8,
        )
        kept = []
        for ev in evidence:
            try:
                pub = pd.Timestamp(ev.get("pub_time"))
                if pub > generated_ts:
                    evidence_dropped += 1
                    continue
            except (TypeError, ValueError):  # 发布时间非法时丢弃该条证据
                evidence_dropped += 1
                continue
            kept.append(ev)
        evidence = kept
        event_score, stats = score_events(evidence)
        evidence_map[row["code"]] = evidence
        row["evidence"] = evidence
        row["event_score"] = event_score
        row["stats"] = stats
        row["composite"] = 0.65 * row["technical_score"] + 0.35 * event_score
        row["action"] = _action(row["composite"])
        reason, catalysts, risks, action, confidence = _fallback_reason(row, evidence)
        row["reason"] = reason
        row["catalysts"] = catalysts
        row["risks"] = risks
        row["action"] = action
        row["confidence"] = confidence

    candidates.sort(key=lambda x: x["composite"], reverse=True)
    # ADR-010 C1：分位基准 = 候选池（N=candidate_n），与 backfill 共用 assign_percentiles。
    assign_percentiles(candidates, len(candidates))
    ai_rows = candidates[: min(8, len(candidates))]

    step(0.78, "生成市场背景与 AI 归因")
    market = _market_snapshot(daily_map, major, policy)
    ai = _llm_rank(ai_rows, evidence_map, market) if use_llm else {}
    ai_items = {str(x.get("code")): x for x in (ai.get("items") or []) if isinstance(x, dict)}
    for row in candidates:
        ai_row = ai_items.get(row["code"])
        if ai_row:
            # AI-01：action 由规则决定，LLM 只能补充理由/催化/风险。
            row["reason"] = ai_row.get("reason") or row["reason"]
            if ai_row.get("catalysts"):
                row["catalysts"] = ai_row["catalysts"]
            if ai_row.get("risks"):
                row["risks"] = ai_row["risks"]

    final_rows = _pick_diverse(candidates, top_n, max_per_industry=2)
    data_as_of_ts = market_as_of
    data_as_of = pd.Timestamp(data_as_of_ts).strftime("%Y-%m-%d")
    expected = last_completed_trade_date(now)
    stale_data = expected is not None and pd.Timestamp(data_as_of) < pd.Timestamp(expected)
    next_open = next_open_date(data_as_of_ts)
    # 若下一个开市日就是今天且已经开盘，今天开盘价不可再获得，顺延到再下一个开市日
    if (
        next_open is not None
        and pd.Timestamp(next_open).normalize() == pd.Timestamp(now.date())
        and (now.hour, now.minute) >= (9, 30)
    ):
        next_open = next_open_date(next_open)
    tradable_from = (
        pd.Timestamp(next_open).strftime("%Y-%m-%d")
        if next_open is not None
        else (pd.Timestamp(data_as_of_ts) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    )
    degraded_items = [
        {"code": code, **item_quality} for code, item_quality in sorted(degraded.items())
    ]
    diagnostics = {
        "failed_codes": failed,
        "stale_codes": stale_codes,
        "degraded_codes": degraded_items,
        "market_degraded": market_degraded,
        "stale_guard": "bypassed_all_degraded" if bypassed_stale_guard else "enforced",
        "accepted_degraded_stale": bypassed_stale_guard,
        "evidence_dropped": evidence_dropped,
        "generated_at": generated_at,
        "expected_trade_date": expected.strftime("%Y-%m-%d") if expected is not None else None,
        "data_as_of": data_as_of,
        "tradable_from": tradable_from,
        "stale_data": bool(stale_data),
        "industry_relaxed": len(final_rows) < top_n,
        # 审计链：分位在候选池内计算，落盘只保留 final_rows，因此把池快照一并写入，
        # 供「读回 JSON → 对 candidate_pool 复算 pool_percentile → 与 table 逐行相等」复现。
        "candidate_n": len(candidates),
        "technical_rank_n": len(rows),
        "candidate_pool": [
            {"code": r["code"], "composite": float(r["composite"])} for r in candidates
        ],
        "percentile_basis": "candidate_pool",
    }

    step(0.88, "构建约束型组合")
    portfolio: dict | None
    try:
        portfolio = build_run_portfolio(final_rows, daily_map, data_as_of, run_id, params=None)
        diagnostics["portfolio"] = {
            "status": "ok",
            "digest": portfolio.get("digest"),
            "weights_sum": sum(item["weight"] for item in portfolio.get("weights") or []),
            "turnover_basis_source": (portfolio.get("turnover") or {}).get("basis_source"),
            "turnover_basis_error": (portfolio.get("turnover") or {}).get("basis_error"),
        }
    except Exception as exc:  # noqa: BLE001 - 组合层失败不能阻断推荐主产物，只记诊断
        portfolio = None
        diagnostics["portfolio"] = {
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    report = _report_markdown(
        final_rows,
        market,
        ai,
        data_as_of,
        tradable_from,
        candidate_n=len(candidates),
        portfolio=portfolio,
    )
    evidence_md = _evidence_markdown(final_rows, evidence_map)

    elapsed = time.time() - started
    ai_ok = bool((ai or {}).get("items"))
    industry_note = ""
    if len(final_rows) < top_n:
        industry_note = f" · 行业上限导致输出少于 {top_n} 只"
    status = (
        f"股票池 {len(codes)} 只 · 有效日线 {len(rows)} 只 · 技术预筛 {len(candidates)} · "
        f"输出 {len(final_rows)} 只（同行业最多 2 只）{industry_note} · "
        f"新闻 {min(3, news_days)} 天 / 公告 30 天 / 研报 7 天 / 政策 {news_days} 天 · "
        f"AI归因 {'已生成' if ai_ok else '未生成（使用规则理由）'} · 用时 {elapsed:.1f}s · "
        f"data_as_of {data_as_of} · tradable_from {tradable_from} · run_id {run_id}"
    )
    if bypassed_stale_guard:
        status += " · 全池降级，陈旧守卫已放行（仅输出标注降级数据，禁止当作正常新鲜数据）"
    if degraded_items:
        status += f" · 降级数据 {len(degraded_items)} 只（详见 JSON diagnostics 与数据质量列）"
    if failed:
        status += f" · 失败/剔除 {len(failed)} 只（详见 JSON diagnostics）"
    step(0.92, "保存结果")
    params = _build_run_params(top_n, candidate_n, news_days, use_llm)
    csv_path, json_path = _save(
        final_rows,
        market,
        ai,
        {r["code"]: evidence_map[r["code"]] for r in final_rows},
        data_as_of,
        tradable_from,
        run_id,
        generated_at,
        source="live",
        params=params,
        diagnostics=diagnostics,
        report_md=report,
        status_line=status,
        portfolio=portfolio,
    )
    return Recommendation(
        table=pd.DataFrame(
            [
                {
                    "排名": i,
                    "代码": r["code"],
                    "名称": r["name"],
                    "行业": r["industry"],
                    "综合分": round(r["composite"], 1),
                    "技术分位": r.get("percentile"),
                    "技术分": round(r["technical_score"], 1),
                    "事件分": round(r["event_score"], 1),
                    "收盘": r["close"],
                    "20日%": round(r["ret20"] * 100, 2) if math.isfinite(r.get("ret20", np.nan)) else None,
                    "RSI": round(r["rsi"], 1) if math.isfinite(r.get("rsi", np.nan)) else None,
                    "技术面": normalize_action(r.get("action")) or _action(r["composite"]),
                    "理由": r["reason"],
                }
                for i, r in enumerate(final_rows, 1)
            ]
        ),
        report=report,
        evidence_md=evidence_md,
        status=status,
        csv_path=csv_path,
        json_path=json_path,
        items=final_rows,
        market=market,
        evidence={r["code"]: evidence_map[r["code"]] for r in final_rows},
        as_of=data_as_of,
        data_as_of=data_as_of,
        tradable_from=tradable_from,
        run_id=run_id,
        diagnostics=diagnostics,
    )


# ---------------------------------------------------------------------------
# 证据链：单条详情 / 批次复盘 / 单批简报
# 所有函数只读推荐结果（JSON payload 或 ledger.get_run 的 dict），不重算推荐
# 排序、不改 alpha 声明；因此页面和导出共用同一套可追溯口径。
# ---------------------------------------------------------------------------


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _fmt_pct(value) -> str:
    number = _num(value)
    return "—" if number is None else f"{number * 100:+.2f}%"


def _fmt_score(value) -> str:
    number = _num(value)
    return "—" if number is None else f"{number:.1f}"


def _fmt_contribution_value(item: dict) -> str:
    value = _num(item.get("value"))
    if value is None:
        return "—"
    unit = item.get("unit") or ""
    if unit == "pct":
        return f"{value * 100:+.2f}%"
    if unit == "ratio":
        return f"{value:+.4f}"
    if abs(value) >= 10:
        return f"{value:.2f}"
    return f"{value:+.4f}"


def recommendation_detail(run: dict | None, code: str) -> dict | None:
    """Assemble one recommendation's auditable detail from a persisted run."""
    if not run:
        return None
    code = str(code or "").strip()
    items = list(run.get("items") or [])
    item = next((x for x in items if str(x.get("code")) == code), None)
    if item is None:
        return None

    run_id = str(run.get("run_id") or "")
    diagnostics = run.get("diagnostics") or {}
    candidate_n = _num(diagnostics.get("candidate_n"))
    technical_rank_n = _num(diagnostics.get("technical_rank_n"))
    details = run.get("items_detail")
    stored = details.get(code) if isinstance(details, dict) else None
    stored = stored or {}

    scores: list[float] = []
    for row in items:
        number = _num(row.get("composite"))
        if number is not None:
            scores.append(number)
    batch_size = len(items)
    mean = sum(scores) / len(scores) if scores else None
    median = float(statistics.median(scores)) if scores else None
    top_score = max(scores) if scores else None

    industry = item.get("industry")
    same = [x for x in items if x.get("industry") == industry]
    same_sorted = sorted(
        same, key=lambda x: (x.get("rank") is None, x.get("rank") or 0)
    )
    same_rank = next(
        (i for i, x in enumerate(same_sorted, 1) if str(x.get("code")) == code), None
    )
    ranked = sorted(items, key=lambda x: (x.get("rank") is None, x.get("rank") or 0))

    evidence = []
    for ev in run.get("evidence") or []:
        if str(ev.get("code")) != code:
            continue
        entry = dict(ev)
        entry["evidence_id"] = entry.get("evidence_id") or make_evidence_id(
            run_id, code, entry
        )
        evidence.append(entry)
    evidence.sort(key=lambda x: str(x.get("pub_time") or ""), reverse=True)

    tracking = {}
    for row in run.get("tracking") or []:
        if str(row.get("code")) != code:
            continue
        horizon = int(row.get("horizon") or 0)
        tracking[str(horizon)] = {
            "horizon": horizon,
            "entry_date": row.get("entry_date"),
            "exit_date": row.get("exit_date"),
            "ret": _num(row.get("ret")),
            "excess": _num(row.get("excess")),
        }

    contributions = list(stored.get("factor_contributions") or [])
    notes = []
    if not stored:
        notes.append("该批次未落盘因子贡献（旧批次），仅保留技术分/事件分与规则理由。")
    elif not contributions:
        notes.append("该批次未记录逐条因子贡献。")

    stored_scores = stored.get("scores") or {}
    return {
        "run_id": run_id,
        "data_as_of": run.get("data_as_of") or run.get("as_of") or "",
        "tradable_from": run.get("tradable_from") or "",
        "generated_at": run.get("generated_at") or "",
        "source": run.get("source") or "",
        "item": {
            key: item.get(key)
            for key in (
                "rank", "code", "name", "industry", "composite", "technical",
                "event", "percentile", "close", "ret20", "rsi", "action", "reason",
            )
        },
        "rank": item.get("rank"),
        "batch_size": batch_size,
        "candidate_n": int(candidate_n) if candidate_n else None,
        "peer": {
            "rank": item.get("rank"),
            "n": batch_size,
            "mean": mean,
            "median": median,
            "max": top_score,
            "percentile": _num(item.get("percentile")),
            "same_industry": industry,
            "same_industry_count": len(same),
            "same_industry_rank": same_rank,
            "top": [
                {
                    "rank": x.get("rank"),
                    "code": x.get("code"),
                    "name": x.get("name"),
                    "composite": _num(x.get("composite")),
                    "technical": _num(x.get("technical")),
                    "event": _num(x.get("event")),
                    "percentile": _num(x.get("percentile")),
                }
                for x in ranked[:10]
            ],
        },
        "scores": {
            "composite": _num(item.get("composite")),
            "technical": _num(item.get("technical")),
            "technical_raw": _num(stored_scores.get("technical_raw")),
            "technical_rank": _num(stored_scores.get("technical_rank")),
            "technical_rank_n": int(technical_rank_n) if technical_rank_n else None,
            "score_before_clip": _num(stored_scores.get("score_before_clip")),
            "event": _num(item.get("event")),
            "percentile": _num(item.get("percentile")),
        },
        "weights": stored.get("weights") or {"technical": 0.65, "event": 0.35},
        "technical_blend": stored.get("technical_blend") or TECHNICAL_BLEND,
        "factor_contributions": contributions,
        "signals": stored.get("signals") or {},
        "event_stats": stored.get("event_stats") or {},
        "evidence": evidence,
        "evidence_ids": [e["evidence_id"] for e in evidence],
        "tracking": tracking,
        "notes": notes,
    }


def _scoring_bridge(detail: dict) -> list[str]:
    """Two-step bridge: factor sum -> raw technical -> displayed technical.

    The displayed technical score is a fixed blend of the clipped absolute
    score and the batch rank; the detail page must show both steps, otherwise
    the contribution table cannot reproduce the number on screen.
    """
    scores = detail.get("scores") or {}
    raw = _num(scores.get("technical_raw"))
    rank = _num(scores.get("technical_rank"))
    before = _num(scores.get("score_before_clip"))
    tech = _num(scores.get("technical"))
    event = _num(scores.get("event"))
    composite = _num(scores.get("composite"))
    weights = detail.get("weights") or {"technical": 0.65, "event": 0.35}
    blend = detail.get("technical_blend") or TECHNICAL_BLEND
    lines = []
    if raw is not None:
        lines.append(f"- Σ因子贡献 = 技术原始分 {_fmt_score(raw)}（截断后）")
    if before is not None and raw is not None:
        lines.append(
            f"- 截断：{_fmt_score(before)} → {_fmt_score(raw)}（clip {raw - before:+.1f}）"
        )
    if raw is not None and rank is not None and tech is not None:
        rank_n = _num(scores.get("technical_rank_n"))
        if rank_n:
            rank_label = (
                f"加载标的分位 {_fmt_score(rank)}"
                f"（全池 N={int(rank_n)}，rank(pct)×100；候选池内综合分分位另算）"
            )
        else:
            rank_label = (
                f"加载标的技术排名分 {_fmt_score(rank)}"
                "（对全部可打分标的 rank(pct)×100；候选池内综合分分位另算）"
            )
        lines.append(
            f"- 技术分构成：展示技术 {_fmt_score(tech)} = "
            f"{blend['absolute']:.2f}×技术原始分 {_fmt_score(raw)} + "
            f"{blend['rank']:.2f}×{rank_label}"
        )
    if tech is not None and event is not None:
        lines.append(
            f"- 综合 {_fmt_score(composite)} = "
            f"{weights.get('technical', 0.65):.2f}×技术 {_fmt_score(tech)} + "
            f"{weights.get('event', 0.35):.2f}×事件 {_fmt_score(event)}"
        )
    return lines


def recommendation_detail_markdown(run: dict | None, code: str) -> str:
    detail = recommendation_detail(run, code)
    if detail is None:
        return f"⚠️ 未找到 {code or '该代码'} 的推荐详情；请确认批次与代码是否匹配。"

    item = detail["item"]
    peer = detail["peer"]
    lines = [
        f"### 推荐详情：{item.get('name') or item.get('code')}（`{item.get('code')}`）",
        "",
        "> 研究候选，不是交易指令。以下每个数字都能回到 run_id / evidence_id。",
        "",
        (
            f"- **批次**：`{detail['run_id']}` ｜ data_as_of {detail['data_as_of'] or '—'} ｜ "
            f"tradable_from {detail['tradable_from'] or '—'} ｜ generated_at {detail['generated_at'] or '—'} ｜ "
            f"source {detail['source'] or '—'}"
        ),
        (
            f"- **技术面**：{item.get('action') or '—'} ｜ 收盘 {_fmt_score(item.get('close'))} ｜ "
            f"20日 {_fmt_pct(item.get('ret20'))} ｜ RSI {_fmt_score(item.get('rsi'))}"
        ),
    ]

    same_text = ""
    if peer.get("same_industry_count"):
        same_text = (
            f"；同业 {peer['same_industry']} {peer['same_industry_count']} 只中第 "
            f"{peer['same_industry_rank'] or '—'}"
        )
    lines.append(
        f"- **同批对比**：第 {peer['rank'] or '—'}/{peer['n']} 名；综合分 "
        f"{_fmt_score(detail['scores']['composite'])}（均值 {_fmt_score(peer['mean'])} / "
        f"中位 {_fmt_score(peer['median'])} / 最高 {_fmt_score(peer['max'])}）；"
        f"综合分分位 {_fmt_score(peer['percentile'])}%"
        + (
            f"（候选池 N={detail['candidate_n']}）"
            if detail.get("candidate_n")
            else "（候选池内 rank(pct)）"
        )
        + f"{same_text}"
    )

    lines += ["", "#### 打分拆解", ""]
    lines += _scoring_bridge(detail)

    lines += ["", "#### 因子贡献（技术分规则逐条）", ""]
    if detail["factor_contributions"]:
        lines += ["| 因子 | 贡献 | 指标值 | 说明 |", "|---|---:|---|---|"]
        for contribution in detail["factor_contributions"]:
            lines.append(
                f"| {contribution.get('label') or contribution.get('factor')} | "
                f"{float(contribution.get('delta') or 0):+.1f} | "
                f"{_fmt_contribution_value(contribution)} | "
                f"{contribution.get('detail') or '—'} |"
            )
        raw = _num(detail["scores"].get("technical_raw"))
        before_clip = _num(detail["scores"].get("score_before_clip"))
        total = round(
            sum(float(c.get("delta") or 0) for c in detail["factor_contributions"]),
            1,
        )
        lines.append(
            f"| **Σ贡献（截断后）** | **{total:+.1f}** | — | "
            f"技术原始分 {_fmt_score(raw)} |"
        )
        if before_clip is not None and raw is not None:
            lines.append(
                f"| **截断** | **{raw - before_clip:+.1f}** | — | "
                f"{_fmt_score(before_clip)} → {_fmt_score(raw)} |"
            )
    else:
        lines.append("- 该批次未记录逐条因子贡献（旧批次）；技术分/事件分仍可追溯。")

    lines += ["", f"#### 事件证据（{len(detail['evidence'])} 条，pub_time ≤ generated_at）", ""]
    if detail["evidence"]:
        lines += ["| evidence_id | 发布时间 | 类型 | 标题 | 来源 |", "|---|---|---|---|---|"]
        for ev in detail["evidence"]:
            title = str(ev.get("title") or "").replace("|", "\\|")
            lines.append(
                f"| `{ev['evidence_id']}` | {str(ev.get('pub_time') or '')[:19]} | "
                f"{ev.get('kind') or '—'} | {title} | {ev.get('source') or '—'} |"
            )
    else:
        lines.append("- 暂无匹配的公告/研报/新闻/政策证据。")

    lines += ["", "#### 同批入选对比", ""]
    lines += ["| 排名 | 代码 | 名称 | 综合分 | 技术分 | 事件分 | 综合分位 |", "|---:|---|---|---:|---:|---:|---:|"]
    for row in peer["top"]:
        marker = "→ " if str(row.get("code")) == item.get("code") else ""
        lines.append(
            f"| {row.get('rank') or '—'} | {marker}`{row.get('code')}` | {row.get('name') or ''} | "
            f"{_fmt_score(row.get('composite'))} | {_fmt_score(row.get('technical'))} | "
            f"{_fmt_score(row.get('event'))} | {_fmt_score(row.get('percentile'))}% |"
        )

    lines += ["", "#### 后续表现（ledger.tracking，已结算记录）", ""]
    if detail["tracking"]:
        lines += ["| 期限 | 收益 | 超额 | 入场日 | 结算日 |", "|---|---:|---:|---|---|"]
        for horizon in (1, 5, 20):
            row = detail["tracking"].get(str(horizon))
            if not row:
                lines.append(f"| T+{horizon} | 待结算 | 待结算 | — | — |")
                continue
            lines.append(
                f"| T+{horizon} | {_fmt_pct(row.get('ret'))} | {_fmt_pct(row.get('excess'))} | "
                f"{row.get('entry_date') or '—'} | {row.get('exit_date') or '—'} |"
            )
    else:
        lines.append("- 该批次尚无 T+N 跟踪记录（尚未结算）。")

    lines += ["", "#### 追溯", ""]
    lines.append(f"- run_id：`{detail['run_id']}`")
    lines.append(f"- data_as_of：{detail['data_as_of'] or '—'}；tradable_from：{detail['tradable_from'] or '—'}")
    lines.append(
        "- evidence_id：" + ("、".join(f"`{x}`" for x in detail["evidence_ids"]) or "—")
    )
    for note in detail["notes"]:
        lines.append(f"- 口径提示：{note}")
    return "\n".join(lines)


def run_detail_markdown(run_id: str, code: str) -> str:
    """UI 只传 run_id/code；读取台账与渲染口径留在本模块。"""
    from .ledger import get_run

    run = get_run(str(run_id or "").strip())
    if not run:
        return f"⚠️ 未找到批次 `{run_id}`。"
    return recommendation_detail_markdown(run, code)


DRAWDOWN_HORIZON = 20


def _review_window(entry: pd.Timestamp) -> pd.Timestamp:
    """Last settled day of the fixed T+20 review window.

    The window is anchored at ``tradable_from`` and never extends to
    ``now``: a batch's drawdown must not change every day.  Business days are
    used as the trading-day proxy so the bound is deterministic offline.
    """
    cutoff = pd.bdate_range(entry, periods=DRAWDOWN_HORIZON + 1)[-1]
    return min(cutoff, pd.Timestamp.now().normalize())


def _review_price_frames(
    codes: list[str], entry: pd.Timestamp, window_end: pd.Timestamp
) -> tuple[dict[str, pd.DataFrame], list[dict]]:
    start = (entry - pd.Timedelta(days=10)).strftime("%Y%m%d")
    end = window_end.strftime("%Y%m%d")
    frames: dict[str, pd.DataFrame] = {}
    failed: list[dict] = []
    for code in codes:
        try:
            frame = load_daily(code, start=start, end=end, adj="qfq")
        except Exception as exc:  # noqa: BLE001 - 单票失败记入 failed_codes，不静默换口径
            failed.append({"code": code, "error": str(exc)[:160]})
            continue
        if frame is None or frame.empty:
            failed.append({"code": code, "error": "empty daily frame"})
            continue
        frames[code] = frame
    return frames, failed


def _drawdown_from_prices(
    frames: dict[str, pd.DataFrame],
    entry: pd.Timestamp,
    window_end: pd.Timestamp,
    failed_codes: list[dict] | None = None,
    skipped_codes: list[dict] | None = None,
) -> dict | None:
    closes = {}
    entry_price = {}
    skipped = list(skipped_codes or [])
    for code, frame in (frames or {}).items():
        if frame is None or frame.empty or not {"trade_date", "open", "close"} <= set(frame.columns):
            skipped.append({"code": code, "reason": "missing_columns"})
            continue
        daily = frame.copy()
        daily["trade_date"] = pd.to_datetime(daily["trade_date"], errors="coerce").dt.normalize()
        daily = (
            daily.dropna(subset=["trade_date"])
            .sort_values("trade_date")
            .drop_duplicates("trade_date", keep="last")
            .set_index("trade_date")
        )
        if entry not in daily.index:
            skipped.append({"code": code, "reason": "missing_entry_bar"})
            continue
        base = _num(daily.loc[entry, "open"])
        if base is None or base <= 0:
            skipped.append({"code": code, "reason": "missing_entry_open"})
            continue
        close = pd.to_numeric(daily["close"], errors="coerce")
        close = close[(close > 0) & (close.index >= entry) & (close.index <= window_end)]
        if close.empty:
            skipped.append({"code": code, "reason": "no_close_in_window"})
            continue
        if entry not in close.index:
            skipped.append({"code": code, "reason": "missing_entry_close"})
            continue
        closes[code] = close
        entry_price[code] = base
    if not closes:
        return None

    prices = pd.DataFrame(closes).sort_index()
    prices = prices.ffill()
    nav = (prices / pd.Series(entry_price, dtype=float)).mean(axis=1).dropna()
    if nav.empty:
        return None
    # 入场基准 1.0：entry 日 open→close 的跌幅必须计入回撤，不能被首点 cummax 抹掉。
    running_peak = nav.cummax().clip(lower=1.0)
    drawdown = float((nav / running_peak - 1.0).min())
    return {
        "value": round(drawdown, 4),
        "caliber": "daily_nav",
        "start": nav.index[0].date().isoformat(),
        "end": nav.index[-1].date().isoformat(),
        "as_of": nav.index[-1].date().isoformat(),
        "window": {
            "start": entry.date().isoformat(),
            "end": window_end.date().isoformat(),
        },
        "observations": len(nav),
        "n_codes": len(closes),
        "codes": sorted(closes),
        "failed_codes": list(failed_codes or []),
        "skipped_codes": sorted(skipped, key=lambda x: str(x.get("code"))),
    }


def _drawdown_from_horizons(
    horizons: list[dict],
    failed_codes: list[dict] | None = None,
    reason: str = "daily_frames_unavailable",
    skipped_codes: list[dict] | None = None,
) -> dict:
    points = [
        (int(row["horizon"]), 1.0 + float(row["mean_ret"]))
        for row in horizons
        if row.get("mean_ret") is not None
    ]
    if not points:
        return {
            "value": None,
            "caliber": "unavailable",
            "observations": 0,
            "horizons": [],
            "reason": reason,
            "failed_codes": list(failed_codes or []),
            "skipped_codes": sorted(
                skipped_codes or [], key=lambda x: str(x.get("code"))
            ),
        }
    nav = pd.Series([value for _, value in points], index=[h for h, _ in points], dtype=float)
    nav = nav.sort_index()
    # 与日线净值同口径：先放 1.0 入场基准，T+1 单点亏损才不会被 cummax 抹掉。
    path = pd.concat([pd.Series([1.0], index=[0], dtype=float), nav]).sort_index()
    drawdown = float((path / path.cummax() - 1.0).min())
    return {
        "value": round(drawdown, 4),
        "caliber": "settled_horizons",
        "start": "T+0",
        "end": f"T+{nav.index[-1]}",
        "observations": len(path),
        "horizons": [int(x) for x in nav.index],
        "reason": reason,
        "failed_codes": list(failed_codes or []),
        "skipped_codes": sorted(
            skipped_codes or [], key=lambda x: str(x.get("code"))
        ),
    }


def batch_review(
    run: dict | None,
    tracking: list[dict] | None = None,
    top_n: int = 5,
    price_frames: dict[str, pd.DataFrame] | None = None,
) -> dict:
    """Aggregate a batch's TopN forward returns from ledger tracking rows.

    ``price_frames`` is for tests/offline callers: ``None`` loads qfq daily
    bars for the daily-NAV drawdown, ``{}`` forces the settled-horizon fallback
    (no I/O).  No new empirical run and no re-ranking happens here.
    """
    if not run:
        return {
            "run_id": "", "data_as_of": "", "tradable_from": "", "source": "",
            "top_n": top_n, "batch_size": 0, "topn_size": 0,
            "horizons": [], "drawdown": {"value": None, "caliber": "unavailable"},
            "settled_total": 0,
        }

    items = list(run.get("items") or [])
    tracked = list(tracking) if tracking is not None else list(run.get("tracking") or [])
    top_items = [
        x for x in items
        if x.get("rank") is not None and int(x["rank"]) <= int(top_n)
    ]
    expected = len(top_items)

    horizons = []
    for horizon in (1, 5, 20):
        rows = []
        for row in tracked:
            if int(row.get("horizon") or 0) != horizon:
                continue
            rank = row.get("rank")
            if rank is None or int(rank) > int(top_n):
                continue
            rows.append(row)
        settled = []
        rets: list[float] = []
        excess: list[float] = []
        for row in rows:
            ret = _num(row.get("ret"))
            exc = _num(row.get("excess"))
            if ret is None or exc is None:
                continue
            settled.append(row)
            rets.append(ret)
            excess.append(exc)
        count = len(settled)
        horizons.append(
            {
                "horizon": horizon,
                "samples": count,
                "expected": expected,
                "coverage": round(count / expected, 4) if expected else None,
                "mean_ret": round(sum(rets) / count, 6) if count else None,
                "mean_excess": round(sum(excess) / count, 6) if count else None,
                "hit_rate": round(sum(1 for x in excess if x > 0) / count, 4) if count else None,
                "win_rate": round(sum(1 for x in rets if x > 0) / count, 4) if count else None,
                "entry_date": min((str(row.get("entry_date")) for row in settled), default=None),
                "exit_date": max((str(row.get("exit_date")) for row in settled), default=None),
            }
        )

    drawdown = None
    failed_codes: list[dict] = []
    skipped_codes: list[dict] = []
    entry_raw = run.get("tradable_from") or run.get("data_as_of")
    try:
        entry = pd.Timestamp(entry_raw).normalize() if entry_raw else None
    except (TypeError, ValueError):
        entry = None
    window_end = _review_window(entry) if entry is not None else None
    if price_frames is None and window_end is not None and top_items:
        price_frames, failed_codes = _review_price_frames(
            [str(x.get("code")) for x in top_items], entry, window_end
        )
    if price_frames and window_end is not None:
        drawdown = _drawdown_from_prices(
            price_frames, entry, window_end, failed_codes, skipped_codes
        )
    if drawdown is None:
        if entry is None:
            reason = "no_tradable_from"
        elif not price_frames:
            reason = "no_daily_frames"
        else:
            reason = "insufficient_daily_data"
        drawdown = _drawdown_from_horizons(
            horizons, failed_codes, reason, skipped_codes
        )
    if drawdown.get("caliber") == "daily_nav":
        expected_codes = {str(x.get("code")) for x in top_items}
        covered = set(drawdown.get("codes") or [])
        drawdown["gap_codes"] = sorted(expected_codes - covered)
        drawdown["partial"] = bool(drawdown["gap_codes"])

    # _drawdown_from_prices 内部复制传入列表，这里回填顶层字段，避免
    # review["skipped_codes"] 与 review["drawdown"]["skipped_codes"] 不一致。
    skipped_codes = list((drawdown or {}).get("skipped_codes") or [])

    return {
        "run_id": str(run.get("run_id") or ""),
        "data_as_of": run.get("data_as_of") or run.get("as_of") or "",
        "tradable_from": run.get("tradable_from") or "",
        "generated_at": run.get("generated_at") or "",
        "source": run.get("source") or "",
        "top_n": int(top_n),
        "batch_size": len(items),
        "topn_size": expected,
        "horizons": horizons,
        "primary_horizon": 5,
        "drawdown": drawdown,
        "failed_codes": failed_codes,
        "skipped_codes": skipped_codes,
        "settled_total": sum(row["samples"] for row in horizons),
        "caveat": "样本为已结算的 T+N 跟踪记录；回撤窗口固定为 tradable_from 起 20 个交易日，口径见 drawdown.caliber；仅作研究记录，不构成 alpha 声明。",
    }


def batch_review_markdown(run: dict | None, review: dict | None = None) -> str:
    review = review or batch_review(run)
    lines = [
        f"### 批次复盘 · `{review.get('run_id') or '—'}`",
        "",
        (
            f"- data_as_of {review.get('data_as_of') or '—'} ｜ tradable_from "
            f"{review.get('tradable_from') or '—'} ｜ source {review.get('source') or '—'}"
        ),
        (
            f"- 批内 {review.get('batch_size', 0)} 只，TopN {review.get('topn_size', 0)} 只；"
            f"已结算跟踪记录 {review.get('settled_total', 0)} 条"
        ),
        "",
        "| 期限 | 样本数 | TopN 平均收益 | 平均超额 | 命中率（超额>0） | 胜率（收益>0） |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in review.get("horizons") or []:
        lines.append(
            f"| T+{row['horizon']} | {row['samples']}/{row['expected']} | "
            f"{_fmt_pct(row.get('mean_ret'))} | {_fmt_pct(row.get('mean_excess'))} | "
            f"{_fmt_score(row.get('hit_rate') * 100 if row.get('hit_rate') is not None else None)}% | "
            f"{_fmt_score(row.get('win_rate') * 100 if row.get('win_rate') is not None else None)}% |"
        )
    if not review.get("settled_total"):
        lines.append("")
        lines.append("- 暂无已结算的 T+N 记录；请先在跟踪页刷新结算后再复盘。")

    drawdown = review.get("drawdown") or {}
    value = _num(drawdown.get("value"))
    failed = drawdown.get("failed_codes") or []
    failed_text = (
        "；日线失败：" + "、".join(str(x.get("code")) for x in failed)
        if failed
        else ""
    )
    skipped = drawdown.get("skipped_codes") or []
    skipped_text = (
        "；跳过："
        + "、".join(
            f"{x.get('code')}({x.get('reason') or 'unknown'})" for x in skipped
        )
        if skipped
        else ""
    )
    gap = drawdown.get("gap_codes") or []
    partial_text = f"；缺口 {len(gap)} 只，TopN 不完整" if gap else ""
    lines += ["", "#### 回撤", ""]
    if value is None:
        lines.append(
            f"- 回撤：暂不可算（原因 {drawdown.get('reason') or '无已结算期限'}"
            f"{failed_text}{skipped_text}）。"
        )
    elif drawdown.get("caliber") == "daily_nav":
        lines.append(
            f"- 回撤：**{value * 100:.2f}%**（口径：TopN 等权日净值，"
            f"窗口 {drawdown.get('window', {}).get('start')} 至 "
            f"{drawdown.get('window', {}).get('end')}，as_of {drawdown.get('as_of')}，"
            f"{drawdown.get('observations')} 个交易日，{drawdown.get('n_codes')} 只成分"
            f"{failed_text}{skipped_text}{partial_text}）"
        )
    else:
        lines.append(
            f"- 回撤：**{value * 100:.2f}%**（口径：已结算 T+N 等权净值路径，"
            f"{drawdown.get('observations')} 个观测点；原因 {drawdown.get('reason') or '日线不可得'}"
            f"{failed_text}{skipped_text}；仅作期限结构参考）"
        )

    lines += ["", f"> {review.get('caveat') or '仅作研究记录，不构成 alpha 声明。'}"]
    return "\n".join(lines)


def run_review_markdown(run_id: str) -> str:
    from .ledger import get_run

    run = get_run(str(run_id or "").strip())
    if not run:
        return f"⚠️ 未找到批次 `{run_id}`。"
    return batch_review_markdown(run)


def _tracking_lookup(run: dict) -> dict[tuple[str, int], dict]:
    lookup = {}
    for row in run.get("tracking") or []:
        try:
            horizon = int(row.get("horizon") or 0)
        except (TypeError, ValueError):
            continue
        lookup[(str(row.get("code")), horizon)] = row
    return lookup


def export_batch_brief(
    run: dict,
    review: dict | None = None,
    out_dir: Path | str | None = None,
) -> str:
    """Write a single-batch Markdown brief and return its path.

    The brief embeds the same run_id/data_as_of/evidence_id values as the UI so
    a PDF/email copy can still be traced back to the ledger.
    """
    if not run:
        raise ValueError("run is required")
    review = review or batch_review(run)
    run_id = str(run.get("run_id") or "latest")
    tracking = _tracking_lookup(run)
    ranked = sorted(
        (x for x in run.get("items") or [] if x.get("rank") is not None),
        key=lambda x: int(x["rank"]),
    )
    top_items = [x for x in ranked if int(x["rank"]) <= int(review.get("top_n") or 5)]
    details = [recommendation_detail(run, str(x.get("code"))) for x in top_items]

    lines = [
        f"# 单批简报 · `{run_id}`",
        "",
        "> 研究候选，不是交易指令。本简报中的每个数字都能回到 run_id / evidence_id。",
        "",
        "## 批次信息",
        "",
        f"- data_as_of：{review.get('data_as_of') or '—'}",
        f"- tradable_from：{review.get('tradable_from') or '—'}",
        f"- generated_at：{review.get('generated_at') or '—'}",
        f"- source：{review.get('source') or '—'}",
        f"- 批内 {review.get('batch_size', 0)} 只，TopN {review.get('topn_size', 0)} 只",
        f"- JSON 归档：`{run.get('json_path') or '—'}`",
        "",
        batch_review_markdown(run, review),
        "",
        "## TopN 明细与后续",
        "",
        "| 排名 | 代码 | 名称 | 综合分 | 技术分 | 事件分 | 综合分位 | T+5 | 超额T+5 | 证据数 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for item in top_items:
        code = str(item.get("code"))
        row5 = tracking.get((code, 5)) or {}
        row_detail = recommendation_detail(run, code) or {}
        lines.append(
            f"| {item.get('rank')} | `{code}` | {item.get('name') or ''} | "
            f"{_fmt_score(item.get('composite'))} | {_fmt_score(item.get('technical'))} | "
            f"{_fmt_score(item.get('event'))} | {_fmt_score(item.get('percentile'))}% | "
            f"{_fmt_pct(row5.get('ret'))} | {_fmt_pct(row5.get('excess'))} | "
            f"{len(row_detail.get('evidence') or [])} |"
        )

    lines += ["", "## 因子贡献与证据", ""]
    for index, detail in enumerate(details, 1):
        if not detail:
            continue
        item = detail["item"]
        lines.append(f"### {index}. {item.get('code')} {item.get('name') or ''}")
        lines.append("")
        lines.append("- 打分拆解：")
        lines.extend(f"  {line}" for line in _scoring_bridge(detail))
        contributions = detail.get("factor_contributions") or []
        if contributions:
            parts = [
                f"{c.get('label')} {float(c.get('delta') or 0):+.1f}"
                for c in contributions
            ]
            lines.append("- 因子贡献：" + "；".join(parts))
        else:
            lines.append("- 因子贡献：未记录（旧批次）")
        evidence = detail.get("evidence") or []
        if evidence:
            lines.append(f"- 事件证据（{len(evidence)} 条）：")
            for ev in evidence:
                lines.append(
                    f"  - `{ev['evidence_id']}` {str(ev.get('pub_time') or '')[:19]} "
                    f"{ev.get('kind') or '—'} · {ev.get('title') or ''}"
                    f"（{ev.get('source') or '—'}）"
                )
        else:
            lines.append("- 事件证据：无")
        lines.append("")

    evidence_ids = sorted(
        {
            e.get("evidence_id")
            for d in details
            if d
            for e in d.get("evidence") or []
            if e.get("evidence_id")
        }
    )
    lines += [
        "## 追溯口径",
        "",
        f"- run_id：`{run_id}`",
        (
            f"- data_as_of / tradable_from：{review.get('data_as_of') or '—'} / "
            f"{review.get('tradable_from') or '—'}"
        ),
        f"- evidence_id：{len(evidence_ids)} 个"
        + ("：" + "、".join(f"`{x}`" for x in evidence_ids) if evidence_ids else ""),
        f"- 回撤口径：{review.get('drawdown', {}).get('caliber') or '—'}",
        (
            "- 研究语义：复用现有推荐结果与 ledger.tracking，不另跑实证；"
            "不改变推荐排序，不声明 alpha。"
        ),
        "",
    ]

    folder = Path(out_dir or REC_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", run_id) or "latest"
    path = folder / f"brief_{safe}.md"
    _atomic_write_text(path, "\n".join(lines))
    return str(path)


def export_run_brief(run_id: str) -> str:
    from .ledger import get_run

    run = get_run(str(run_id or "").strip())
    if not run:
        raise ValueError(f"未找到批次 `{run_id}`")
    return export_batch_brief(run)
