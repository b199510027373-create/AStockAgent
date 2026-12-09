"""Portfolio 工作区（ADR-019 / plan-20261207-003）。

覆盖配置、风险 X 光、压力测试、绩效归因与再平衡五块分析能力：

- **配置**：SAA/TAA 生效目标、区间、偏离、账户/币种/行业暴露；
- **风险 X 光**：集中度、beta、波动率、规模/价值/动量/低波因子、行业与市值分布；
- **压力测试**：权益下跌、利率上行与组合冲击，逐项列出假设；
- **绩效**：当前持仓近似归因（明确标注方法），组合/基准/超额；
- **再平衡**：规则触发状态、逐桶偏离、建议交易与成本。

数据约束：行情只接受 ``source="tushare"``；demo 数据必须显式
``allow_demo=True``。没有行情历史时，相关指标标记 ``unavailable``，
不填 0、不编造。每个数字都带 ``data_as_of`` 与 ``source``，并保留
``Evidence`` 供下钻。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, Literal

import pandas as pd

from astock.advisor.ips import AdvisorContext
from astock.advisor.model import BUCKET_ORDER, SaaBucket
from astock.advisor.today import Evidence, Metric

SCHEMA_VERSION = 1
WORKSPACE = "portfolio"
DEFAULT_WINDOW_DAYS = 252
MIN_OBS = 60
COVERAGE_FLOOR = 0.8
TRADING_DAYS = 252
DEFAULT_RATE_DURATION = 5.0

DISCLAIMER = (
    "本页仅为组合分析与风险提示，不构成投资建议；压力测试与归因均基于假设，"
    "历史表现不代表未来收益，交易决策与后果由用户自行承担。"
)

_BUCKET_LABELS: Mapping[SaaBucket, str] = {
    SaaBucket.EQUITY: "权益",
    SaaBucket.FIXED_INCOME: "固收",
    SaaBucket.CASH: "现金",
    SaaBucket.OTHER: "其他",
}
_CAP_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("小盘 (<200亿)", 0.0, 20_000_000_000.0),
    ("中盘 (200-1000亿)", 20_000_000_000.0, 100_000_000_000.0),
    ("大盘 (1000-5000亿)", 100_000_000_000.0, 500_000_000_000.0),
    ("超大盘 (≥5000亿)", 500_000_000_000.0, math.inf),
)


class PortfolioReviewError(ValueError):
    """Portfolio 驾驶舱输入不合法。"""


class MarketDataError(PortfolioReviewError):
    """行情数据缺失、时点越界或结构不合法。"""


class NonTushareDataError(PortfolioReviewError):
    """非 Tushare 行情未显式允许。"""


def _text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} 不能为空")
    return value.strip()


def _money(value: float, currency: str) -> str:
    symbol = {"CNY": "¥", "USD": "$", "HKD": "HK$", "EUR": "€", "JPY": "¥"}.get(currency, f"{currency} ")
    sign = "-" if value < 0 else ""
    return f"{sign}{symbol}{abs(value):,.0f}"


def _pct(value: float, digits: int = 2) -> str:
    return f"{value * 100:.{digits}f}%"


def _cell(value: str) -> str:
    return value.replace("|", "/").replace("\n", " ")


def _optional_number(frame: pd.DataFrame, row: pd.Series, name: str) -> float | None:
    if name not in frame.columns:
        return None
    value = row[name]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass(frozen=True)
class SecurityProfile:
    """证券静态画像；市值单位为基准币（元）。"""

    ts_code: str
    industry: str = ""
    market_cap: float | None = None
    pe: float | None = None
    pb: float | None = None
    source: str = "tushare"
    as_of: date | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ts_code", _text(self.ts_code, "ts_code"))
        object.__setattr__(self, "source", _text(self.source, "source"))
        if self.market_cap is not None and self.market_cap <= 0:
            raise ValueError("market_cap 必须为正")
        if self.pe is not None and not math.isfinite(self.pe):
            raise ValueError("pe 必须为有限数")
        if self.pb is not None and not math.isfinite(self.pb):
            raise ValueError("pb 必须为有限数")

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_code": self.ts_code,
            "industry": self.industry,
            "market_cap": self.market_cap,
            "pe": self.pe,
            "pb": self.pb,
            "source": self.source,
            "as_of": _iso(self.as_of),
        }


@dataclass(frozen=True)
class PriceSeries:
    """单一证券的日线收盘价；``as_of`` 是这批行情的可用截止日。"""

    ts_code: str
    frame: pd.DataFrame
    source: str = "tushare"
    as_of: date | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ts_code", _text(self.ts_code, "ts_code"))
        object.__setattr__(self, "source", _text(self.source, "source"))
        if not isinstance(self.frame, pd.DataFrame):
            raise MarketDataError("frame 必须是 pandas.DataFrame")
        missing = {"trade_date", "close"} - set(self.frame.columns)
        if missing:
            raise MarketDataError(f"{self.ts_code} 缺少列：{sorted(missing)}")
        data = self.frame.loc[:, ["trade_date", "close"]].copy()
        try:
            data["trade_date"] = pd.to_datetime(data["trade_date"], errors="raise").dt.date
            data["close"] = pd.to_numeric(data["close"], errors="raise")
        except (ValueError, TypeError) as exc:
            raise MarketDataError(f"{self.ts_code} 行情无法解析：{exc}") from exc
        data = data.dropna(subset=["trade_date", "close"])
        data = data[data["close"] > 0]
        data = data.sort_values("trade_date").drop_duplicates("trade_date", keep="last").reset_index(drop=True)
        if data.empty:
            raise MarketDataError(f"{self.ts_code} 没有有效行情")
        cutoff = self.as_of
        if cutoff is not None and data["trade_date"].max() > cutoff:
            raise MarketDataError(f"{self.ts_code} 行情日期晚于 as_of {cutoff.isoformat()}，疑似未来数据")
        object.__setattr__(self, "frame", data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_code": self.ts_code,
            "source": self.source,
            "as_of": _iso(self.as_of),
            "rows": len(self.frame),
            "first_date": self.frame["trade_date"].min().isoformat(),
            "last_date": self.frame["trade_date"].max().isoformat(),
        }


@dataclass(frozen=True)
class MarketData:
    """Portfolio 驾驶舱需要的行情集合（收盘价 + 基准 + 画像）。"""

    as_of: date
    source: str = "tushare"
    prices: Mapping[str, PriceSeries] = field(default_factory=dict)
    benchmark: PriceSeries | None = None
    profiles: Mapping[str, SecurityProfile] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _text(self.source, "source"))
        object.__setattr__(self, "notes", tuple(str(item) for item in self.notes if str(item).strip()))
        prices = dict(self.prices)
        for code, series in prices.items():
            if code != series.ts_code:
                raise MarketDataError(f"prices 键 {code} 与 series.ts_code {series.ts_code} 不一致")
            if series.as_of is not None and series.as_of > self.as_of:
                raise MarketDataError(f"{code} 行情时点晚于 MarketData.as_of")
        object.__setattr__(self, "prices", prices)
        object.__setattr__(self, "profiles", dict(self.profiles))
        if self.benchmark is not None and self.benchmark.as_of is not None and self.benchmark.as_of > self.as_of:
            raise MarketDataError("基准行情时点晚于 MarketData.as_of")

    @classmethod
    def empty(cls, as_of: date, source: str = "tushare") -> MarketData:
        return cls(as_of=as_of, source=source)

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "prices": {code: series.to_dict() for code, series in self.prices.items()},
            "benchmark": self.benchmark.to_dict() if self.benchmark else None,
            "profiles": {code: profile.to_dict() for code, profile in self.profiles.items()},
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class ExposureRow:
    label: str
    value: float
    weight: float
    evidence: tuple[Evidence, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "value": self.value,
            "weight": self.weight,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class AllocationRow:
    bucket: SaaBucket
    current_value: float
    target_value: float
    current_weight: float
    target_weight: float
    band_low: float
    band_high: float
    drift: float
    status: Literal["in_band", "out_of_band"]
    evidence: tuple[Evidence, ...] = ()

    @property
    def label(self) -> str:
        return _BUCKET_LABELS.get(self.bucket, self.bucket.value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket.value,
            "label": self.label,
            "current_value": self.current_value,
            "target_value": self.target_value,
            "current_weight": self.current_weight,
            "target_weight": self.target_weight,
            "band_low": self.band_low,
            "band_high": self.band_high,
            "drift": self.drift,
            "status": self.status,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class AllocationView:
    as_of: date
    source: str
    method: str
    rows: tuple[AllocationRow, ...]
    by_account: tuple[ExposureRow, ...]
    by_currency: tuple[ExposureRow, ...]
    by_industry: tuple[ExposureRow, ...]
    cash_weight: float
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "method": self.method,
            "rows": [row.to_dict() for row in self.rows],
            "by_account": [row.to_dict() for row in self.by_account],
            "by_currency": [row.to_dict() for row in self.by_currency],
            "by_industry": [row.to_dict() for row in self.by_industry],
            "cash_weight": self.cash_weight,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class FactorExposure:
    factor_id: str
    label: str
    value: float | None
    display: str
    unit: str
    coverage: float
    status: Literal["ok", "unavailable", "partial"]
    data_as_of: date | None
    source: str
    evidence: tuple[Evidence, ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor_id": self.factor_id,
            "label": self.label,
            "value": self.value,
            "display": self.display,
            "unit": self.unit,
            "coverage": self.coverage,
            "status": self.status,
            "data_as_of": _iso(self.data_as_of),
            "source": self.source,
            "evidence": [item.to_dict() for item in self.evidence],
            "note": self.note,
        }


@dataclass(frozen=True)
class RiskXRay:
    concentration: tuple[Metric, ...]
    beta: Metric
    volatility: Metric
    factors: tuple[FactorExposure, ...]
    industries: tuple[ExposureRow, ...]
    market_caps: tuple[ExposureRow, ...]
    coverage: float
    beta_coverage: float = 0.0
    vol_coverage: float = 0.0
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "concentration": [item.to_dict() for item in self.concentration],
            "beta": self.beta.to_dict(),
            "volatility": self.volatility.to_dict(),
            "factors": [item.to_dict() for item in self.factors],
            "industries": [item.to_dict() for item in self.industries],
            "market_caps": [item.to_dict() for item in self.market_caps],
            "coverage": self.coverage,
            "beta_coverage": self.beta_coverage,
            "vol_coverage": self.vol_coverage,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class StressResult:
    scenario_id: str
    name: str
    description: str
    equity_shock: float
    rate_shock_bp: float
    impact: float
    impact_pct: float
    projected_value: float
    status: Literal["ok", "assumption"]
    assumptions: tuple[str, ...]
    evidence: tuple[Evidence, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "name": self.name,
            "description": self.description,
            "equity_shock": self.equity_shock,
            "rate_shock_bp": self.rate_shock_bp,
            "impact": self.impact,
            "impact_pct": self.impact_pct,
            "projected_value": self.projected_value,
            "status": self.status,
            "assumptions": list(self.assumptions),
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class Contribution:
    key: str
    label: str
    weight: float
    return_value: float
    contribution: float
    value_contribution: float
    evidence: tuple[Evidence, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "weight": self.weight,
            "return_value": self.return_value,
            "contribution": self.contribution,
            "value_contribution": self.value_contribution,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class PerformanceView:
    method: str
    window_start: date | None
    window_end: date | None
    portfolio_return: Metric
    benchmark_return: Metric
    excess_return: Metric
    coverage: float
    contributions: tuple[Contribution, ...]
    by_bucket: tuple[Contribution, ...]
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "window_start": _iso(self.window_start),
            "window_end": _iso(self.window_end),
            "portfolio_return": self.portfolio_return.to_dict(),
            "benchmark_return": self.benchmark_return.to_dict(),
            "excess_return": self.excess_return.to_dict(),
            "coverage": self.coverage,
            "contributions": [item.to_dict() for item in self.contributions],
            "by_bucket": [item.to_dict() for item in self.by_bucket],
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class RebalanceRow:
    bucket: SaaBucket
    current_weight: float
    target_weight: float
    drift: float
    band_low: float
    band_high: float
    action: str
    trade_value: float
    reason: str
    evidence: tuple[Evidence, ...] = ()

    @property
    def label(self) -> str:
        return _BUCKET_LABELS.get(self.bucket, self.bucket.value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket.value,
            "label": self.label,
            "current_weight": self.current_weight,
            "target_weight": self.target_weight,
            "drift": self.drift,
            "band_low": self.band_low,
            "band_high": self.band_high,
            "action": self.action,
            "trade_value": self.trade_value,
            "reason": self.reason,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class RebalanceView:
    as_of: date
    triggered: bool
    trigger: str | None
    trigger_detail: str
    rows: tuple[RebalanceRow, ...]
    skipped: tuple[str, ...]
    estimated_cost: float
    gross_trade_value: float
    evidence: tuple[Evidence, ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "triggered": self.triggered,
            "trigger": self.trigger,
            "trigger_detail": self.trigger_detail,
            "rows": [row.to_dict() for row in self.rows],
            "skipped": list(self.skipped),
            "estimated_cost": self.estimated_cost,
            "gross_trade_value": self.gross_trade_value,
            "evidence": [item.to_dict() for item in self.evidence],
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class PortfolioReview:
    schema_version: int
    workspace: str
    book_name: str
    as_of: date
    source: str
    market_source: str | None
    market_as_of: date | None
    base_currency: str
    allocation: AllocationView
    risk: RiskXRay
    stress: tuple[StressResult, ...]
    performance: PerformanceView
    rebalance: RebalanceView
    notes: tuple[str, ...] = ()
    disclaimer: str = DISCLAIMER

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"schema_version 必须为 {SCHEMA_VERSION}")
        if self.workspace != WORKSPACE:
            raise ValueError(f"workspace 必须为 {WORKSPACE!r}")
        object.__setattr__(self, "stress", tuple(self.stress))
        object.__setattr__(self, "notes", tuple(self.notes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workspace": self.workspace,
            "book_name": self.book_name,
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "market_source": self.market_source,
            "market_as_of": _iso(self.market_as_of),
            "base_currency": self.base_currency,
            "allocation": self.allocation.to_dict(),
            "risk": self.risk.to_dict(),
            "stress": [item.to_dict() for item in self.stress],
            "performance": self.performance.to_dict(),
            "rebalance": self.rebalance.to_dict(),
            "notes": list(self.notes),
            "disclaimer": self.disclaimer,
        }

    def to_markdown(self) -> str:
        lines: list[str] = [
            f"# 组合驾驶舱 · {self.book_name}",
            "",
            f"- 估值时点：{self.as_of.isoformat()}",
            f"- 行情时点：{self.market_as_of.isoformat() if self.market_as_of else '未提供'}",
            f"- 数据来源：{self.market_source or self.source}",
            f"- 基准币种：{self.base_currency}",
            "",
            "## 配置",
            "",
            f"方法：{self.allocation.method}",
            "",
            "| 资产桶 | 当前 | 目标 | 区间 | 偏离 | 状态 | 金额 | 数据时点 | 来源 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for alloc_row in self.allocation.rows:
            source = alloc_row.evidence[0].source if alloc_row.evidence else self.allocation.source
            data_as_of = alloc_row.evidence[0].data_as_of if alloc_row.evidence else self.allocation.as_of
            status = "区间内" if alloc_row.status == "in_band" else "越界"
            lines.append(
                f"| {alloc_row.label} | {_pct(alloc_row.current_weight)} | {_pct(alloc_row.target_weight)} | "
                f"{_pct(alloc_row.band_low)}–{_pct(alloc_row.band_high)} | {alloc_row.drift:+.2%} | {status} | "
                f"{_money(alloc_row.current_value, self.base_currency)} | "
                f"{data_as_of.isoformat() if data_as_of else '—'} | {source} |"
            )
        lines.extend(["", "按行业：", "", "| 行业 | 权重 | 金额 | 来源 |", "| --- | --- | --- | --- |"])
        for industry_row in self.allocation.by_industry:
            industry_source = industry_row.evidence[0].source if industry_row.evidence else self.allocation.source
            lines.append(
                f"| {industry_row.label} | {_pct(industry_row.weight)} | "
                f"{_money(industry_row.value, self.base_currency)} | {industry_source} |"
            )

        lines.extend(["", "## 风险 X 光", ""])
        lines.append(
            f"行情覆盖：Beta {_pct(self.risk.beta_coverage)} · 波动 {_pct(self.risk.vol_coverage)}；"
            "未覆盖部分按 0 计，指标为下限。"
        )
        lines.extend(["", "| 指标 | 数值 | 说明 | 数据时点 | 来源 |", "| --- | --- | --- | --- | --- |"])
        for metric in (*self.risk.concentration, self.risk.beta, self.risk.volatility):
            lines.append(
                f"| {metric.label} | {metric.display} | {_cell(metric.note) or '—'} | "
                f"{metric.data_as_of.isoformat() if metric.data_as_of else '—'} | {metric.source} |"
            )
        lines.extend(["", "因子暴露：", "", "| 因子 | 暴露 | 覆盖权重 | 数据时点 | 来源 | 说明 |", "| --- | --- | --- | --- | --- | --- |"])
        for factor in self.risk.factors:
            lines.append(
                f"| {factor.label} | {factor.display} | {_pct(factor.coverage)} | "
                f"{factor.data_as_of.isoformat() if factor.data_as_of else '—'} | "
                f"{factor.source} | {_cell(factor.note) or '—'} |"
            )
        lines.extend(["", "市值分布：", "", "| 市值段 | 权重 | 金额 | 来源 |", "| --- | --- | --- | --- |"])
        for cap_row in self.risk.market_caps:
            cap_source = cap_row.evidence[0].source if cap_row.evidence else self.source
            lines.append(
                f"| {cap_row.label} | {_pct(cap_row.weight)} | "
                f"{_money(cap_row.value, self.base_currency)} | {cap_source} |"
            )

        lines.extend(["", "## 压力测试", "", "| 情景 | 权益冲击 | 利率冲击 | 影响金额 | 影响 | 压力后净资产 | 状态 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for scenario in self.stress:
            lines.append(
                f"| {scenario.name} | {scenario.equity_shock:+.1%} | {scenario.rate_shock_bp:+.0f}bp | "
                f"{_money(scenario.impact, self.base_currency)} | {scenario.impact_pct:+.2%} | "
                f"{_money(scenario.projected_value, self.base_currency)} | {scenario.status} |"
            )
        if self.stress:
            lines.extend(["", "假设："])
            for assumption in self.stress[0].assumptions:
                lines.append(f"- {assumption}")

        lines.extend(["", "## 绩效与归因", "", "| 指标 | 数值 | 数据时点 | 来源 | 说明 |", "| --- | --- | --- | --- | --- |"])
        for metric in (self.performance.portfolio_return, self.performance.benchmark_return, self.performance.excess_return):
            lines.append(
                f"| {metric.label} | {metric.display} | "
                f"{metric.data_as_of.isoformat() if metric.data_as_of else '—'} | "
                f"{metric.source} | {_cell(metric.note) or '—'} |"
            )
        lines.extend(["", "贡献（当前持仓近似）：", "", "| 标的 | 权重 | 区间收益 | 贡献 | 金额贡献 |", "| --- | --- | --- | --- | --- |"])
        for contribution in self.performance.contributions:
            lines.append(
                f"| {contribution.label} | {_pct(contribution.weight)} | "
                f"{contribution.return_value:+.2%} | "
                f"{contribution.contribution:+.2%} | {contribution.value_contribution:+,.0f} |"
            )

        lines.extend(["", "## 再平衡", "", f"- 触发：{'是' if self.rebalance.triggered else '否'} · {self.rebalance.trigger or '未触发'}", f"- 说明：{self.rebalance.trigger_detail}", f"- 预计成本：{self.rebalance.estimated_cost:,.2f} · 交易额：{self.rebalance.gross_trade_value:,.2f}", ""])
        lines.extend(["| 资产桶 | 当前 | 目标 | 偏离 | 动作 | 交易额 | 理由 |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for rebalance_row in self.rebalance.rows:
            lines.append(
                f"| {rebalance_row.label} | {_pct(rebalance_row.current_weight)} | "
                f"{_pct(rebalance_row.target_weight)} | {rebalance_row.drift:+.2%} | "
                f"{rebalance_row.action} | {rebalance_row.trade_value:+,.0f} | "
                f"{_cell(rebalance_row.reason)} |"
            )
        if self.rebalance.skipped:
            lines.extend(["", "未调整："])
            for skip_reason in self.rebalance.skipped:
                lines.append(f"- {skip_reason}")

        lines.extend(["", "## 口径与限制", ""])
        for note in (*self.notes, *self.allocation.notes, *self.risk.notes, *self.performance.notes):
            lines.append(f"- {note}")
        lines.extend(["", "## 证据索引", ""])
        seen: set[tuple[str, str, str]] = set()
        for evidence in _all_evidence(self):
            key = (evidence.evidence_id, evidence.ref, evidence.source)
            if key in seen:
                continue
            seen.add(key)
            as_of = evidence.data_as_of.isoformat() if evidence.data_as_of else "—"
            detail = f"（{_cell(evidence.detail)}）" if evidence.detail else ""
            lines.append(
                f"- `{evidence.evidence_id}` · {evidence.label} · {evidence.value}{detail} "
                f"[来源 {evidence.source} · {as_of}]"
            )
        lines.extend(["", f"> {self.disclaimer}", ""])
        return "\n".join(lines)


def _returns(series: PriceSeries) -> pd.Series:
    values = series.frame.set_index("trade_date")["close"].astype(float)
    return values.pct_change().dropna()


def _window_returns(series: PriceSeries, window_days: int) -> pd.Series:
    values = series.frame.tail(window_days + 1).set_index("trade_date")["close"].astype(float)
    return values.pct_change().dropna()


def _position_evidence(position: Any, *, tag: str = "position") -> Evidence:
    return Evidence(
        evidence_id=f"{tag}:{position.ts_code}",
        label=position.name,
        value=f"{_money(position.base_value, position.currency)} · 权重 {_pct(position.weight)}",
        source=position.quote_source,
        data_as_of=position.quote_as_of,
        detail=f"{position.account_id} 持有 {position.quantity:g}，行情延迟 {position.quote_age_days} 天",
        ref=f"portfolio:position/{position.ts_code}",
    )


def _allocation_view(context: AdvisorContext) -> AllocationView:
    report = context.portfolio.valuation
    targets = context.policy.effective_targets()
    bands = context.policy.saa.bands
    total = report.total_value
    rows: list[AllocationRow] = []
    for bucket in BUCKET_ORDER:
        current_value = report.by_bucket.get(bucket, 0.0)
        current_weight = report.weights.get(bucket, 0.0)
        target_weight = float(targets.get(bucket, 0.0))
        low, high = bands.get(bucket, (0.0, 1.0))
        drift = current_weight - target_weight
        status: Literal["in_band", "out_of_band"] = "in_band" if low - 1e-9 <= current_weight <= high + 1e-9 else "out_of_band"
        rows.append(
            AllocationRow(
                bucket=bucket,
                current_value=current_value,
                target_value=target_weight * total,
                current_weight=current_weight,
                target_weight=target_weight,
                band_low=float(low),
                band_high=float(high),
                drift=drift,
                status=status,
                evidence=(
                    Evidence(
                        evidence_id=f"alloc:{bucket.value}",
                        label=f"配置 · {_BUCKET_LABELS[bucket]}",
                        value=f"当前 {_pct(current_weight)} / 目标 {_pct(target_weight)}",
                        source=context.source,
                        data_as_of=report.as_of,
                        detail=f"偏离 {drift:+.2%}，区间 {_pct(low)}–{_pct(high)}",
                        ref=f"portfolio:allocation/{bucket.value}",
                    ),
                ),
            )
        )

    def _exposures(mapping: Mapping[str, float], prefix: str, source: str) -> tuple[ExposureRow, ...]:
        result = []
        for label, value in sorted(mapping.items(), key=lambda item: item[1], reverse=True):
            if value <= 0:
                continue
            result.append(
                ExposureRow(
                    label=label,
                    value=value,
                    weight=value / total if total > 0 else 0.0,
                    evidence=(
                        Evidence(
                            evidence_id=f"{prefix}:{label}",
                            label=f"{prefix} · {label}",
                            value=_money(value, context.base_currency),
                            source=source,
                            data_as_of=report.as_of,
                            detail=f"权重 {_pct(value / total if total > 0 else 0.0)}",
                            ref=f"portfolio:{prefix}/{label}",
                        ),
                    ),
                )
            )
        return tuple(result)

    by_account = _exposures(report.by_account, "account", context.source)
    by_currency = _exposures(report.by_currency, "currency", context.source)
    industry_values: dict[str, float] = {}
    for position in report.positions:
        key = position.industry or "未分类"
        industry_values[key] = industry_values.get(key, 0.0) + position.base_value
    industry_values["现金"] = report.cash_value
    by_industry = _exposures(industry_values, "industry", context.source)
    method = "SAA 生效目标"
    if context.policy.taa is not None:
        method += f" + TAA（{context.policy.taa.as_of.isoformat()}，{context.policy.taa.confidence}）"
    return AllocationView(
        as_of=report.as_of,
        source=context.source,
        method=method,
        rows=tuple(rows),
        by_account=by_account,
        by_currency=by_currency,
        by_industry=by_industry,
        cash_weight=report.weights.get(SaaBucket.CASH, 0.0),
        notes=("配置权重按 base_value 计算；TAA 目标已限制在 SAA 区间内。",),
    )


def _concentration_metrics(context: AdvisorContext) -> tuple[Metric, ...]:
    report = context.portfolio.valuation
    positions = report.positions
    if not positions:
        return (
            Metric(
                metric_id="concentration_top1",
                label="最大单一持仓",
                value=None,
                display="—",
                unit="ratio",
                status="unavailable",
                data_as_of=report.as_of,
                source=context.source,
                note="没有证券持仓",
            ),
        )
    by_code: dict[str, dict[str, Any]] = {}
    for position in positions:
        entry = by_code.setdefault(
            position.ts_code,
            {"position": position, "value": 0.0, "weight": 0.0, "quantity": 0.0},
        )
        entry["value"] += position.base_value
        entry["weight"] += position.weight
        entry["quantity"] += position.quantity
    ranked = sorted(by_code.values(), key=lambda item: item["weight"], reverse=True)
    top = ranked[0]
    top_position = top["position"]
    top1 = Metric(
        metric_id="concentration_top1",
        label="最大单一持仓",
        value=top["weight"],
        display=_pct(top["weight"]),
        unit="ratio",
        status="ok",
        data_as_of=report.as_of,
        source=context.source,
        evidence=(
            Evidence(
                evidence_id=f"position:{top_position.ts_code}",
                label=top_position.name,
                value=f"{_money(top['value'], context.base_currency)} · {_pct(top['weight'])}",
                source=top_position.quote_source,
                data_as_of=top_position.quote_as_of,
                detail=f"合计 {top['quantity']:g} 股/份",
                ref=f"portfolio:position/{top_position.ts_code}",
            ),
        ),
        note="按证券代码合并多账户持仓；现金未计入",
    )
    top5_weight = sum(item["weight"] for item in ranked[:5])
    top5 = Metric(
        metric_id="concentration_top5",
        label="前五大持仓",
        value=top5_weight,
        display=_pct(top5_weight),
        unit="ratio",
        status="ok",
        data_as_of=report.as_of,
        source=context.source,
        evidence=tuple(
            Evidence(
                evidence_id=f"position:{item['position'].ts_code}",
                label=item["position"].name,
                value=_pct(item["weight"]),
                source=item["position"].quote_source,
                data_as_of=item["position"].quote_as_of,
                detail=f"{item['quantity']:g} 股/份",
                ref=f"portfolio:position/{item['position'].ts_code}",
            )
            for item in ranked[:5]
        ),
        note="按证券代码合并多账户持仓",
    )
    hhi = sum(item["weight"] ** 2 for item in ranked)
    effective_n = 1.0 / hhi if hhi > 0 else 0.0
    hhi_metric = Metric(
        metric_id="concentration_hhi",
        label="集中度 HHI",
        value=hhi,
        display=f"{hhi:.3f} / 有效持仓 {effective_n:.1f}",
        unit="index",
        status="ok",
        data_as_of=report.as_of,
        source=context.source,
        evidence=tuple(
            Evidence(
                evidence_id=f"position:{item['position'].ts_code}",
                label=item["position"].name,
                value=_pct(item["weight"]),
                source=item["position"].quote_source,
                data_as_of=item["position"].quote_as_of,
                detail="HHI 输入权重",
                ref=f"portfolio:position/{item['position'].ts_code}",
            )
            for item in ranked
        ),
        note="HHI=Σw²；有效持仓=1/HHI；现金未计入",
    )
    return (top1, top5, hhi_metric)


def _beta_metric(
    context: AdvisorContext,
    market: MarketData | None,
    window_days: int,
    min_obs: int,
    coverage_floor: float,
) -> tuple[Metric, dict[str, float], float]:
    report = context.portfolio.valuation
    positions = report.positions
    unavailable = Metric(
        metric_id="beta",
        label="组合 Beta",
        value=None,
        display="—",
        unit="ratio",
        status="unavailable",
        data_as_of=market.as_of if market else report.as_of,
        source=market.source if market else context.source,
        note="缺少基准或足够长的行情历史",
    )
    if market is None or market.benchmark is None or not positions:
        note = "缺少基准行情" if market is not None and market.benchmark is None else "缺少基准或足够长的行情历史"
        return replace(unavailable, note=note), {}, 0.0
    bench_returns = _window_returns(market.benchmark, window_days)
    if len(bench_returns) < min_obs:
        return (
            replace(
                unavailable,
                note=f"基准 {market.benchmark.ts_code} 仅 {len(bench_returns)} 个交易日，低于 min_obs={min_obs}",
            ),
            {},
            0.0,
        )
    betas: dict[str, float] = {}
    evidence: list[Evidence] = []
    covered_weight = 0.0
    beta_sum = 0.0
    for position in positions:
        series = market.prices.get(position.ts_code)
        if series is None:
            continue
        series_returns = _window_returns(series, window_days)
        joined = pd.concat(
            [series_returns.rename("asset"), bench_returns.rename("bench")],
            axis=1,
            join="inner",
        ).dropna()
        if len(joined) < min_obs:
            continue
        variance = float(joined["bench"].var(ddof=1))
        if not math.isfinite(variance) or variance <= 0:
            continue
        beta = float(joined["asset"].cov(joined["bench"]) / variance)
        if not math.isfinite(beta):
            continue
        betas[position.ts_code] = beta
        covered_weight += position.weight
        beta_sum += position.weight * beta
        evidence.append(
            Evidence(
                evidence_id=f"beta:{position.ts_code}",
                label=f"Beta · {position.name}",
                value=f"{beta:.3f} · 权重 {_pct(position.weight)}",
                source=series.source,
                data_as_of=series.as_of,
                detail=f"样本 {len(joined)} 个交易日，基准 {market.benchmark.ts_code}",
                ref=f"portfolio:beta/{position.ts_code}",
            )
        )
    if covered_weight < coverage_floor:
        unavailable = Metric(
            metric_id="beta",
            label="组合 Beta",
            value=None,
            display="—",
            unit="ratio",
            status="unavailable",
            data_as_of=market.as_of,
            source=market.source,
            evidence=tuple(evidence),
            note=f"行情覆盖权重仅 {_pct(covered_weight)}，低于 {_pct(coverage_floor)} 门槛",
        )
        return unavailable, betas, covered_weight
    status: Literal["ok", "stale"] = "stale" if market.as_of < report.as_of else "ok"
    metric = Metric(
        metric_id="beta",
        label="组合 Beta",
        value=beta_sum,
        display=f"{beta_sum:.2f}",
        unit="ratio",
        status=status,
        data_as_of=market.as_of,
        source=market.source,
        evidence=tuple(evidence),
        note=f"现金 beta=0；行情覆盖权重 {_pct(covered_weight)}；未覆盖权重按 0 计，Beta 为下限",
    )
    return metric, betas, covered_weight


def _volatility_metric(
    context: AdvisorContext,
    market: MarketData | None,
    window_days: int,
    min_obs: int,
    coverage_floor: float,
) -> tuple[Metric, float]:
    report = context.portfolio.valuation
    positions = report.positions
    unavailable = Metric(
        metric_id="volatility",
        label="组合年化波动",
        value=None,
        display="—",
        unit="ratio",
        status="unavailable",
        data_as_of=market.as_of if market else report.as_of,
        source=market.source if market else context.source,
        note="缺少足够长的行情历史",
    )
    if market is None or not positions:
        return unavailable, 0.0
    frames: list[pd.Series] = []
    weights: list[float] = []
    evidence: list[Evidence] = []
    covered_weight = 0.0
    for position in positions:
        series = market.prices.get(position.ts_code)
        if series is None:
            continue
        returns = _window_returns(series, window_days)
        if len(returns) < min_obs:
            continue
        frames.append(returns.rename(position.ts_code))
        weights.append(position.weight)
        covered_weight += position.weight
        evidence.append(
            Evidence(
                evidence_id=f"vol:{position.ts_code}",
                label=f"波动 · {position.name}",
                value=_pct(float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS))),
                source=series.source,
                data_as_of=series.as_of,
                detail=f"样本 {len(returns)} 个交易日",
                ref=f"portfolio:vol/{position.ts_code}",
            )
        )
    if covered_weight < coverage_floor:
        note = (
            "无持仓行情历史"
            if not frames
            else f"行情覆盖权重仅 {_pct(covered_weight)}，低于 {_pct(coverage_floor)} 门槛"
        )
        return (
            replace(
                unavailable,
                data_as_of=market.as_of,
                source=market.source,
                evidence=tuple(evidence),
                note=note,
            ),
            covered_weight,
        )
    joined = pd.concat(frames, axis=1, join="inner").dropna()
    if len(joined) < min_obs:
        return (
            replace(
                unavailable,
                data_as_of=market.as_of,
                source=market.source,
                evidence=tuple(evidence),
                note=f"持仓与基准重叠样本仅 {len(joined)} 个交易日，低于 min_obs={min_obs}",
            ),
            covered_weight,
        )
    portfolio_returns = joined.mul(pd.Series(weights, index=joined.columns), axis=1).sum(axis=1)
    volatility = float(portfolio_returns.std(ddof=1) * math.sqrt(TRADING_DAYS))
    status: Literal["ok", "stale"] = "stale" if market.as_of < report.as_of else "ok"
    metric = Metric(
        metric_id="volatility",
        label="组合年化波动",
        value=volatility,
        display=_pct(volatility),
        unit="ratio",
        status=status,
        data_as_of=market.as_of,
        source=market.source,
        evidence=tuple(evidence),
        note=(
            f"按当前权重合成日收益，年化 √252；覆盖权重 {_pct(covered_weight)}；"
            "未覆盖权重按 0 计，波动为下限"
        ),
    )
    return metric, covered_weight


def _factor_exposures(
    context: AdvisorContext,
    market: MarketData | None,
    window_days: int,
    min_obs: int,
    coverage_floor: float,
    betas: Mapping[str, float],
) -> tuple[FactorExposure, ...]:
    report = context.portfolio.valuation
    positions = report.positions
    total = report.total_value
    source = market.source if market else context.source
    data_as_of = market.as_of if market else report.as_of
    factors: list[FactorExposure] = []

    def _coverage(values: Mapping[str, float]) -> float:
        return sum(
            position.weight
            for position in positions
            if position.ts_code in values and total > 0
        )

    # 规模因子：按持仓市值加权的平均市值
    cap_values = {
        position.ts_code: profile.market_cap
        for position in positions
        if (profile := (market.profiles.get(position.ts_code) if market else None)) is not None
        and profile.market_cap is not None
    }
    cap_coverage = _coverage(cap_values)
    if cap_values and cap_coverage >= coverage_floor:
        weighted_cap = sum(
            position.weight * cap_values[position.ts_code]
            for position in positions
            if position.ts_code in cap_values
        )
        factors.append(
            FactorExposure(
                factor_id="size",
                label="规模（加权平均市值）",
                value=weighted_cap,
                display=f"{weighted_cap / 100_000_000:,.1f} 亿元",
                unit="currency",
                coverage=cap_coverage,
                status="ok",
                data_as_of=data_as_of,
                source=source,
                evidence=tuple(
                    Evidence(
                        evidence_id=f"profile:{code}",
                        label=f"画像 · {code}",
                        value=f"市值 {value / 100_000_000:,.1f} 亿元",
                        source=market.profiles[code].source if market else source,
                        data_as_of=market.profiles[code].as_of if market else data_as_of,
                        detail="Tushare daily_basic.total_mv 折算",
                        ref=f"portfolio:profile/{code}",
                    )
                    for code, value in cap_values.items()
                ),
                note="按持仓权重加权；仅覆盖有画像的证券",
            )
        )
    else:
        factors.append(
            FactorExposure(
                factor_id="size",
                label="规模（加权平均市值）",
                value=None,
                display="—",
                unit="currency",
                coverage=cap_coverage,
                status="unavailable",
                data_as_of=data_as_of,
                source=source,
                note="缺少证券市值画像（Tushare daily_basic）",
            )
        )

    # 价值因子：盈利收益率 1/PE
    pe_values = {
        position.ts_code: profile.pe
        for position in positions
        if (profile := (market.profiles.get(position.ts_code) if market else None)) is not None
        and profile.pe is not None
        and profile.pe > 0
    }
    pe_coverage = _coverage(pe_values)
    if pe_values and pe_coverage >= coverage_floor:
        earnings_yield = sum(
            position.weight * (1.0 / pe_values[position.ts_code])
            for position in positions
            if position.ts_code in pe_values
        )
        factors.append(
            FactorExposure(
                factor_id="value",
                label="价值（加权盈利收益率）",
                value=earnings_yield,
                display=_pct(earnings_yield),
                unit="ratio",
                coverage=pe_coverage,
                status="ok",
                data_as_of=data_as_of,
                source=source,
                evidence=tuple(
                    Evidence(
                        evidence_id=f"profile:{code}",
                        label=f"画像 · {code}",
                        value=f"PE {market.profiles[code].pe:.2f}" if market else f"PE {pe:.2f}",
                        source=market.profiles[code].source if market else source,
                        data_as_of=market.profiles[code].as_of if market else data_as_of,
                        detail="盈利收益率=1/PE",
                        ref=f"portfolio:profile/{code}",
                    )
                    for code, pe in pe_values.items()
                ),
                note="仅纳入 PE>0 的证券",
            )
        )
    else:
        factors.append(
            FactorExposure(
                factor_id="value",
                label="价值（加权盈利收益率）",
                value=None,
                display="—",
                unit="ratio",
                coverage=pe_coverage,
                status="unavailable",
                data_as_of=data_as_of,
                source=source,
                note="缺少 PE 画像或正 PE 覆盖不足",
            )
        )

    # 动量因子：12-1 月收益
    momentum_values: dict[str, float] = {}
    momentum_evidence: list[Evidence] = []
    if market is not None:
        for position in positions:
            series = market.prices.get(position.ts_code)
            if series is None:
                continue
            closes = series.frame["close"].to_numpy(dtype=float)
            skip = 21
            if len(closes) < skip + 2:
                continue
            end = len(closes) - 1 - skip
            start = max(0, end - window_days)
            if end <= start:
                continue
            value = float(closes[end] / closes[start] - 1.0)
            momentum_values[position.ts_code] = value
            momentum_evidence.append(
                Evidence(
                    evidence_id=f"momentum:{position.ts_code}",
                    label=f"动量 · {position.name}",
                    value=_pct(value),
                    source=series.source,
                    data_as_of=series.as_of,
                    detail=f"{series.frame['trade_date'].iloc[start]} → {series.frame['trade_date'].iloc[end]}",
                    ref=f"portfolio:momentum/{position.ts_code}",
                )
            )
    mom_coverage = _coverage(momentum_values)
    if momentum_values and mom_coverage >= coverage_floor:
        momentum = sum(
            position.weight * momentum_values[position.ts_code]
            for position in positions
            if position.ts_code in momentum_values
        )
        factors.append(
            FactorExposure(
                factor_id="momentum",
                label="动量（12-1 月）",
                value=momentum,
                display=_pct(momentum),
                unit="ratio",
                coverage=mom_coverage,
                status="ok",
                data_as_of=data_as_of,
                source=source,
                evidence=tuple(momentum_evidence),
                note="跳过最近 21 个交易日，按当前权重加权",
            )
        )
    else:
        factors.append(
            FactorExposure(
                factor_id="momentum",
                label="动量（12-1 月）",
                value=None,
                display="—",
                unit="ratio",
                coverage=mom_coverage,
                status="unavailable",
                data_as_of=data_as_of,
                source=source,
                note="行情历史不足或覆盖不足",
            )
        )

    # 低波因子：加权年化波动
    vol_values: dict[str, float] = {}
    vol_evidence: list[Evidence] = []
    if market is not None:
        for position in positions:
            series = market.prices.get(position.ts_code)
            if series is None:
                continue
            returns = _window_returns(series, window_days)
            if len(returns) < min_obs:
                continue
            value = float(returns.std(ddof=1) * math.sqrt(TRADING_DAYS))
            vol_values[position.ts_code] = value
            vol_evidence.append(
                Evidence(
                    evidence_id=f"vol:{position.ts_code}",
                    label=f"年化波动 · {position.name}",
                    value=_pct(value),
                    source=series.source,
                    data_as_of=series.as_of,
                    detail=f"样本 {len(returns)} 个交易日",
                    ref=f"portfolio:vol/{position.ts_code}",
                )
            )
    vol_coverage = _coverage(vol_values)
    if vol_values and vol_coverage >= coverage_floor:
        weighted_vol = sum(
            position.weight * vol_values[position.ts_code]
            for position in positions
            if position.ts_code in vol_values
        )
        factors.append(
            FactorExposure(
                factor_id="low_volatility",
                label="低波（加权年化波动）",
                value=weighted_vol,
                display=_pct(weighted_vol),
                unit="ratio",
                coverage=vol_coverage,
                status="ok",
                data_as_of=data_as_of,
                source=source,
                evidence=tuple(vol_evidence),
                note="波动越低，低波暴露越高；按当前权重加权",
            )
        )
    else:
        factors.append(
            FactorExposure(
                factor_id="low_volatility",
                label="低波（加权年化波动）",
                value=None,
                display="—",
                unit="ratio",
                coverage=vol_coverage,
                status="unavailable",
                data_as_of=data_as_of,
                source=source,
                note="行情历史不足或覆盖不足",
            )
        )

    if betas:
        beta_coverage = _coverage(betas)
        benchmark_label = market.benchmark.ts_code if market and market.benchmark else "基准"
        beta_evidence = tuple(
            Evidence(
                evidence_id=f"beta-factor:{position.ts_code}",
                label=f"Beta · {position.name}",
                value=f"{betas[position.ts_code]:.3f} · 权重 {_pct(position.weight)}",
                source=(
                    market.prices[position.ts_code].source
                    if market and position.ts_code in market.prices
                    else source
                ),
                data_as_of=(
                    market.prices[position.ts_code].as_of
                    if market and position.ts_code in market.prices
                    else data_as_of
                ),
                detail=f"相对基准 {benchmark_label}",
                ref=f"portfolio:beta/{position.ts_code}",
            )
            for position in positions
            if position.ts_code in betas
        )
        factors.append(
            FactorExposure(
                factor_id="market_beta",
                label="市场 Beta",
                value=sum(
                    position.weight * betas[position.ts_code]
                    for position in positions
                    if position.ts_code in betas
                ),
                display=f"{sum(position.weight * betas[position.ts_code] for position in positions if position.ts_code in betas):.2f}",
                unit="ratio",
                coverage=beta_coverage,
                status="ok" if beta_coverage >= coverage_floor else "partial",
                data_as_of=data_as_of,
                source=source,
                evidence=beta_evidence,
                note="相对基准；现金 beta=0",
            )
        )
    return tuple(factors)


def _risk_xray(
    context: AdvisorContext,
    market: MarketData | None,
    *,
    window_days: int,
    min_obs: int,
    coverage_floor: float,
    allocation: AllocationView,
) -> RiskXRay:
    report = context.portfolio.valuation
    concentration = _concentration_metrics(context)
    beta, betas, beta_coverage = _beta_metric(context, market, window_days, min_obs, coverage_floor)
    volatility, vol_coverage = _volatility_metric(context, market, window_days, min_obs, coverage_floor)
    factors = _factor_exposures(context, market, window_days, min_obs, coverage_floor, betas)
    cap_values: list[tuple[float | None, float, Any]] = []
    for position in report.positions:
        profile = market.profiles.get(position.ts_code) if market else None
        cap_values.append((profile.market_cap if profile else None, position.base_value, position))
    cap_rows: dict[str, float] = {}
    for cap, value, _position in cap_values:
        label = (
            "未知"
            if cap is None
            else next((name for name, low, high in _CAP_BUCKETS if low <= cap < high), "未知")
        )
        cap_rows[label] = cap_rows.get(label, 0.0) + value
    ordered_labels = [name for name, _low, _high in _CAP_BUCKETS] + ["未知"]
    market_caps = tuple(
        ExposureRow(
            label=label,
            value=cap_rows.get(label, 0.0),
            weight=cap_rows.get(label, 0.0) / report.total_value if report.total_value > 0 else 0.0,
            evidence=(
                Evidence(
                    evidence_id=f"cap:{label}",
                    label=f"市值段 · {label}",
                    value=_money(cap_rows.get(label, 0.0), context.base_currency),
                    source=market.source if market else context.source,
                    data_as_of=market.as_of if market else report.as_of,
                    detail="按持仓 base_value 汇总；未知=缺少画像",
                    ref=f"portfolio:cap/{label}",
                ),
            ),
        )
        for label in ordered_labels
        if cap_rows.get(label, 0.0) > 0
    )
    notes = [
        "风险指标基于当前持仓与历史行情，不代表未来；现金按 0 beta 处理。",
        f"行情覆盖权重：Beta {_pct(beta_coverage)}，波动 {_pct(vol_coverage)}。",
    ]
    overall_coverage = vol_coverage if beta_coverage <= 0 else min(beta_coverage, vol_coverage)
    if market is None:
        notes.append("未提供 Tushare 行情历史，beta/波动/因子/绩效不可用。")
    elif market.benchmark is None:
        notes.append("缺少基准行情，Beta 与相对基准因子不可用；波动仅按持仓行情计算。")
    return RiskXRay(
        concentration=concentration,
        beta=beta,
        volatility=volatility,
        factors=factors,
        industries=allocation.by_industry,
        market_caps=market_caps,
        coverage=overall_coverage,
        beta_coverage=beta_coverage,
        vol_coverage=vol_coverage,
        notes=tuple(notes),
    )


def _stress_tests(
    context: AdvisorContext,
    market: MarketData | None,
    risk: RiskXRay,
    *,
    rate_duration: float,
) -> tuple[StressResult, ...]:
    report = context.portfolio.valuation
    total = report.total_value
    equity_weight = report.weights.get(SaaBucket.EQUITY, 0.0)
    fi_weight = report.weights.get(SaaBucket.FIXED_INCOME, 0.0)
    beta_metric = risk.beta
    beta = beta_metric.value if beta_metric.value is not None else 1.0
    beta_assumed = beta_metric.value is None
    source = market.source if market else context.source
    data_as_of = market.as_of if market else report.as_of
    scenarios = (
        ("equity_down_10", "权益下跌 10%", "权益资产按 beta 放大 10% 跌幅", -0.10, 0.0),
        ("equity_down_20", "权益下跌 20%", "权益资产按 beta 放大 20% 跌幅", -0.20, 0.0),
        ("rates_up_100bp", "利率上行 100bp", "固收按久期估算价格跌幅", 0.0, 100.0),
        ("stagflation", "股债双杀", "权益 -15% + 利率 +75bp", -0.15, 75.0),
    )
    results: list[StressResult] = []
    for scenario_id, name, description, equity_shock, rate_bp in scenarios:
        # 组合 beta 已包含权益权重（现金/固收按 beta=0 计入），不能再乘一次权益权重；
        # beta 不可得时才退回“权益权重 × 假设 beta 1.0”。
        if beta_assumed:
            equity_impact = total * equity_weight * beta * equity_shock
            equity_basis = f"权益权重 {_pct(equity_weight)}（beta 不可得，假设 1.0）"
        else:
            equity_impact = total * beta * equity_shock
            equity_basis = f"组合 beta {beta:.2f} 作用于全部净资产（现金/固收 beta=0）"
        rate_impact = -total * fi_weight * rate_duration * (rate_bp / 10_000.0)
        impact = equity_impact + rate_impact
        assumptions = [
            f"权益冲击：{equity_basis}",
            f"固收按修正久期 {rate_duration:.1f} 年估算，利率冲击 {rate_bp:+.0f}bp",
            "未考虑相关性变化、流动性折价、税费与汇率变动",
        ]
        results.append(
            StressResult(
                scenario_id=scenario_id,
                name=name,
                description=description,
                equity_shock=equity_shock,
                rate_shock_bp=rate_bp,
                impact=impact,
                impact_pct=impact / total if total > 0 else 0.0,
                projected_value=total + impact,
                status="assumption" if beta_assumed or rate_bp != 0 else "ok",
                assumptions=tuple(assumptions),
                evidence=(
                    Evidence(
                        evidence_id=f"stress:{scenario_id}",
                        label=f"压力测试 · {name}",
                        value=f"影响 {_money(impact, context.base_currency)}",
                        source=source,
                        data_as_of=data_as_of,
                        detail=(
                            f"权益权重 {_pct(equity_weight)}，固收权重 {_pct(fi_weight)}，"
                            f"beta {beta:.2f}，久期 {rate_duration:.1f}"
                        ),
                        ref=f"portfolio:stress/{scenario_id}",
                    ),
                ),
            )
        )
    return tuple(results)


def _performance_view(
    context: AdvisorContext,
    market: MarketData | None,
    *,
    window_days: int,
    min_obs: int,
    coverage_floor: float,
) -> PerformanceView:
    report = context.portfolio.valuation
    positions = report.positions
    method = "current_holdings_proxy"
    if market is None:
        unavailable = Metric(
            metric_id="portfolio_return",
            label="组合区间收益",
            value=None,
            display="—",
            unit="ratio",
            status="unavailable",
            data_as_of=report.as_of,
            source=context.source,
            note="未提供行情历史",
        )
        return PerformanceView(
            method=method,
            window_start=None,
            window_end=None,
            portfolio_return=unavailable,
            benchmark_return=unavailable,
            excess_return=unavailable,
            coverage=0.0,
            contributions=(),
            by_bucket=(),
            notes=("未提供 Tushare 行情历史，无法计算绩效与归因。",),
        )
    contributions: list[Contribution] = []
    window_dates: list[date] = []
    covered_weight = 0.0
    for position in positions:
        series = market.prices.get(position.ts_code)
        if series is None:
            continue
        frame = series.frame.tail(window_days + 1)
        if len(frame) < 2:
            continue
        first = frame.iloc[0]
        last = frame.iloc[-1]
        price_return = float(last["close"] / first["close"] - 1.0)
        if not math.isfinite(price_return):
            continue
        window_dates.extend([first["trade_date"], last["trade_date"]])
        covered_weight += position.weight
        contributions.append(
            Contribution(
                key=position.ts_code,
                label=position.name,
                weight=position.weight,
                return_value=price_return,
                contribution=position.weight * price_return,
                value_contribution=position.base_value * price_return,
                evidence=(
                    Evidence(
                        evidence_id=f"perf:{position.ts_code}",
                        label=f"绩效 · {position.name}",
                        value=f"{price_return:+.2%} · 贡献 {position.weight * price_return:+.2%}",
                        source=series.source,
                        data_as_of=series.as_of,
                        detail=(
                            f"{first['trade_date']} {float(first['close']):g} → "
                            f"{last['trade_date']} {float(last['close']):g}"
                        ),
                        ref=f"portfolio:perf/{position.ts_code}",
                    ),
                ),
            )
        )
    contributions.sort(key=lambda item: item.contribution, reverse=True)
    portfolio_return = sum(item.contribution for item in contributions)
    metric_status: Literal["ok", "stale", "unavailable"] = "ok"
    if market.as_of < report.as_of:
        metric_status = "stale"
    if covered_weight < coverage_floor:
        metric_status = "unavailable"
    portfolio_metric = Metric(
        metric_id="portfolio_return",
        label="组合区间收益",
        value=portfolio_return if metric_status != "unavailable" else None,
        display=_pct(portfolio_return) if metric_status != "unavailable" else "—",
        unit="ratio",
        status=metric_status,
        data_as_of=market.as_of,
        source=market.source,
        evidence=tuple(evidence for item in contributions for evidence in item.evidence),
        note=(
            f"当前持仓近似，覆盖权重 {_pct(covered_weight)}；未覆盖权重按 0 收益计，收益为下限"
            + (f"；低于覆盖门槛 {_pct(coverage_floor)}，不可用" if metric_status == "unavailable" else "")
        ),
    )
    benchmark_return: float | None = None
    if market.benchmark is not None:
        bench_frame = market.benchmark.frame.tail(window_days + 1)
        if len(bench_frame) >= 2:
            benchmark_return = float(bench_frame.iloc[-1]["close"] / bench_frame.iloc[0]["close"] - 1.0)
    benchmark_evidence: tuple[Evidence, ...] = ()
    if market.benchmark is not None and benchmark_return is not None:
        benchmark_evidence = (
            Evidence(
                evidence_id=f"benchmark:{market.benchmark.ts_code}",
                label=f"基准 · {market.benchmark.ts_code}",
                value=_pct(benchmark_return),
                source=market.benchmark.source,
                data_as_of=market.benchmark.as_of,
                detail=f"{market.benchmark.frame['trade_date'].min()} → {market.benchmark.frame['trade_date'].max()}",
                ref=f"portfolio:benchmark/{market.benchmark.ts_code}",
            ),
        )
    benchmark_status: Literal["ok", "stale", "unavailable"]
    if benchmark_return is None or market.benchmark is None:
        benchmark_status = "unavailable"
    elif market.benchmark.as_of is not None and market.benchmark.as_of < report.as_of:
        benchmark_status = "stale"
    else:
        benchmark_status = "ok"
    benchmark_note = (
        f"{market.benchmark.ts_code} 收盘价区间收益"
        if market.benchmark is not None
        else "缺少基准行情"
    )
    if benchmark_status == "stale":
        benchmark_note += "；行情早于估值时点，已过期（stale）"
    benchmark_metric = Metric(
        metric_id="benchmark_return",
        label="基准区间收益",
        value=benchmark_return,
        display=_pct(benchmark_return) if benchmark_return is not None else "—",
        unit="ratio",
        status=benchmark_status,
        data_as_of=market.benchmark.as_of if market.benchmark is not None else market.as_of,
        source=market.benchmark.source if market.benchmark is not None else market.source,
        evidence=benchmark_evidence,
        note=benchmark_note,
    )
    excess = (
        portfolio_return - benchmark_return
        if benchmark_return is not None and covered_weight >= coverage_floor
        else None
    )
    excess_status: Literal["ok", "stale", "unavailable"]
    if excess is None:
        excess_status = "unavailable"
    elif "stale" in {portfolio_metric.status, benchmark_status}:
        excess_status = "stale"
    else:
        excess_status = "ok"
    excess_note = "组合区间收益 - 基准区间收益；当前持仓近似，非时间加权"
    if covered_weight < coverage_floor:
        excess_note += f"；组合覆盖权重低于 {_pct(coverage_floor)} 门槛"
    elif benchmark_status == "stale" or portfolio_metric.status == "stale":
        excess_note += "；输入行情早于估值时点，已标记 stale"
    excess_metric = Metric(
        metric_id="excess_return",
        label="超额收益",
        value=excess,
        display=_pct(excess) if excess is not None else "—",
        unit="ratio",
        status=excess_status,
        data_as_of=market.as_of,
        source=market.source,
        evidence=portfolio_metric.evidence + benchmark_metric.evidence,
        note=excess_note,
    )
    bucket_values: dict[SaaBucket, float] = {}
    bucket_weights: dict[SaaBucket, float] = {}
    bucket_evidence: dict[SaaBucket, list[Evidence]] = {}
    for contribution in contributions:
        matched_position = report.position_for(contribution.key)
        bucket = matched_position.bucket if matched_position is not None else SaaBucket.OTHER
        bucket_values[bucket] = bucket_values.get(bucket, 0.0) + contribution.contribution
        bucket_weights[bucket] = bucket_weights.get(bucket, 0.0) + contribution.weight
        bucket_evidence.setdefault(bucket, []).append(contribution.evidence[0])
    by_bucket = tuple(
        Contribution(
            key=bucket.value,
            label=_BUCKET_LABELS[bucket],
            weight=bucket_weights[bucket],
            return_value=bucket_values[bucket] / bucket_weights[bucket] if bucket_weights[bucket] else 0.0,
            contribution=bucket_values[bucket],
            value_contribution=sum(
                contribution.value_contribution
                for contribution in contributions
                if (matched := report.position_for(contribution.key)) is not None
                and matched.bucket == bucket
            ),
            evidence=tuple(bucket_evidence.get(bucket, ())),
        )
        for bucket in BUCKET_ORDER
        if bucket in bucket_values
    )
    window_start = min(window_dates) if window_dates else None
    window_end = max(window_dates) if window_dates else None
    notes = (
        (
            "绩效为当前持仓近似归因：用当前权重乘以区间价格收益，"
            "未还原历史调仓、现金流、税费与分红，不能替代时间加权收益。"
        ),
        (
            f"区间：{window_start.isoformat() if window_start else '—'} 至 "
            f"{window_end.isoformat() if window_end else '—'}；覆盖权重 {_pct(covered_weight)}。"
        ),
    )
    return PerformanceView(
        method=method,
        window_start=window_start,
        window_end=window_end,
        portfolio_return=portfolio_metric,
        benchmark_return=benchmark_metric,
        excess_return=excess_metric,
        coverage=covered_weight,
        contributions=tuple(contributions),
        by_bucket=by_bucket,
        notes=notes,
    )


def _rebalance_view(context: AdvisorContext) -> RebalanceView:
    proposal = context.rebalance
    bands = context.policy.saa.bands
    trades = {trade.bucket: trade for trade in proposal.trades}
    rows: list[RebalanceRow] = []
    for bucket in BUCKET_ORDER:
        current_weight = proposal.current_weights.get(bucket, 0.0)
        target_weight = proposal.target_weights.get(bucket, 0.0)
        low, high = bands.get(bucket, (0.0, 1.0))
        trade = trades.get(bucket)
        rows.append(
            RebalanceRow(
                bucket=bucket,
                current_weight=current_weight,
                target_weight=target_weight,
                drift=current_weight - target_weight,
                band_low=float(low),
                band_high=float(high),
                action=trade.action if trade else "hold",
                trade_value=trade.trade_value if trade else 0.0,
                reason=trade.reason if trade else "在区间内或无需调整",
                evidence=(
                    Evidence(
                        evidence_id=f"rebalance:{bucket.value}",
                        label=f"再平衡 · {_BUCKET_LABELS[bucket]}",
                        value=f"当前 {_pct(current_weight)} / 目标 {_pct(target_weight)}",
                        source="ips",
                        data_as_of=proposal.as_of,
                        detail=f"偏离 {current_weight - target_weight:+.2%}；动作 {trade.action if trade else 'hold'}",
                        ref=f"portfolio:rebalance/{bucket.value}",
                    ),
                ),
            )
        )
    return RebalanceView(
        as_of=proposal.as_of,
        triggered=proposal.triggered,
        trigger=proposal.trigger,
        trigger_detail=proposal.trigger_detail,
        rows=tuple(rows),
        skipped=proposal.skipped,
        estimated_cost=proposal.estimated_cost,
        gross_trade_value=proposal.gross_trade_value,
        evidence=(
            Evidence(
                evidence_id="rebalance:proposal",
                label="再平衡建议",
                value=f"{len(proposal.trades)} 笔 · 成本 {proposal.estimated_cost:,.2f}",
                source="ips",
                data_as_of=proposal.as_of,
                detail=proposal.trigger_detail,
                ref="portfolio:rebalance",
            ),
        ),
        notes=("再平衡仅生成提示建议，不自动下单；执行前需用户确认。",),
    )


def build_portfolio_review(
    context: AdvisorContext,
    market: MarketData | None = None,
    *,
    allow_demo: bool = False,
    window_days: int = DEFAULT_WINDOW_DAYS,
    min_obs: int = MIN_OBS,
    coverage_floor: float = COVERAGE_FLOOR,
    rate_duration: float = DEFAULT_RATE_DURATION,
) -> PortfolioReview:
    """构建 Portfolio 驾驶舱；无行情时仍返回配置与再平衡，其余显式不可用。"""

    if window_days <= 0:
        raise PortfolioReviewError("window_days 必须为正")
    if min_obs < 2:
        raise PortfolioReviewError("min_obs 至少为 2")
    if not 0.0 < coverage_floor <= 1.0:
        raise PortfolioReviewError("coverage_floor 必须在 (0, 1]")
    if rate_duration < 0:
        raise PortfolioReviewError("rate_duration 不能为负")
    if market is not None:
        if market.source != "tushare" and not allow_demo:
            raise NonTushareDataError(f"行情来源必须是 tushare，收到 {market.source!r}；demo 需显式 allow_demo=True")
        if market.as_of > context.as_of:
            raise MarketDataError(
                f"行情时点 {market.as_of.isoformat()} 晚于估值时点 {context.as_of.isoformat()}，疑似未来数据"
            )
    report = context.portfolio.valuation
    allocation = _allocation_view(context)
    risk = _risk_xray(
        context,
        market,
        window_days=window_days,
        min_obs=min_obs,
        coverage_floor=coverage_floor,
        allocation=allocation,
    )
    stress = _stress_tests(context, market, risk, rate_duration=rate_duration)
    performance = _performance_view(
        context,
        market,
        window_days=window_days,
        min_obs=min_obs,
        coverage_floor=coverage_floor,
    )
    rebalance = _rebalance_view(context)
    notes = [
        "配置基于当前估值与 SAA/TAA 生效目标；再平衡建议来自 IPS 规则。",
        "风险、压力测试与绩效均依赖行情历史；缺失时标记 unavailable，不填充默认值。",
        f"组合 base currency 为 {context.base_currency}。",
    ]
    if market is not None and market.as_of < report.as_of:
        notes.append(
            f"行情截止 {market.as_of.isoformat()} 早于估值时点 {report.as_of.isoformat()}，相关指标标记为 stale。"
        )
    return PortfolioReview(
        schema_version=SCHEMA_VERSION,
        workspace=WORKSPACE,
        book_name=context.portfolio.book_name,
        as_of=report.as_of,
        source=context.source,
        market_source=market.source if market else None,
        market_as_of=market.as_of if market else None,
        base_currency=context.base_currency,
        allocation=allocation,
        risk=risk,
        stress=stress,
        performance=performance,
        rebalance=rebalance,
        notes=tuple(notes),
    )


def load_market_data(
    context: AdvisorContext,
    *,
    start: date | None = None,
    benchmark: str = "000300.SH",
    client: Any = None,
) -> MarketData:
    """从 Tushare 载入持仓与基准日线（显式调用，不在构建时联网）。

    仅处理 A 股代码（.SH/.SZ/.BJ）；港股/美股暂不纳入组合驾驶舱，
    避免用非 Tushare 行情拼凑。单个证券缺失不会中断整体加载。
    """

    from astock.data import load_daily, load_index_daily
    from astock.tushare_client import TushareError, get_client

    report = context.portfolio.valuation
    as_of = report.as_of
    client = client or get_client()
    start_date = start or (as_of - timedelta(days=365 * 2))
    prices: dict[str, PriceSeries] = {}
    profiles: dict[str, SecurityProfile] = {}
    position_by_code = {position.ts_code: position for position in report.positions}
    for code, position in position_by_code.items():
        if not code.endswith((".SH", ".SZ", ".BJ")):
            continue
        try:
            frame = load_daily(code, start=start_date.isoformat(), end=as_of.isoformat(), adj="qfq", client=client)
        except (TushareError, ValueError, KeyError, TypeError, OSError):
            continue
        if frame.empty:
            continue
        prices[code] = PriceSeries(ts_code=code, frame=frame, source="tushare", as_of=as_of)
        try:
            daily_basic = client.query("daily_basic", ts_code=code, trade_date=as_of.strftime("%Y%m%d"))
        except (TushareError, ValueError, KeyError, TypeError, OSError):
            daily_basic = None
        if daily_basic is not None and not daily_basic.empty:
            row = daily_basic.iloc[0]
            total_mv = _optional_number(daily_basic, row, "total_mv")
            profiles[code] = SecurityProfile(
                ts_code=code,
                industry=position.industry,
                market_cap=total_mv * 10_000.0 if total_mv is not None and total_mv > 0 else None,
                pe=_optional_number(daily_basic, row, "pe"),
                pb=_optional_number(daily_basic, row, "pb"),
                source="tushare",
                as_of=as_of,
            )
    benchmark_series: PriceSeries | None = None
    try:
        benchmark_frame = load_index_daily(benchmark, start=start_date.isoformat(), end=as_of.isoformat(), client=client)
    except (TushareError, ValueError, KeyError, TypeError, OSError):
        benchmark_frame = None
    if benchmark_frame is not None and not benchmark_frame.empty:
        benchmark_series = PriceSeries(
            ts_code=benchmark,
            frame=benchmark_frame,
            source="tushare",
            as_of=as_of,
        )
    return MarketData(
        as_of=as_of,
        source="tushare",
        prices=prices,
        benchmark=benchmark_series,
        profiles=profiles,
    )


def _all_evidence(review: PortfolioReview) -> Iterable[Evidence]:
    for alloc_row in review.allocation.rows:
        yield from alloc_row.evidence
    for exposure_row in (*review.allocation.by_account, *review.allocation.by_currency, *review.allocation.by_industry):
        yield from exposure_row.evidence
    for risk_metric in (*review.risk.concentration, review.risk.beta, review.risk.volatility):
        yield from risk_metric.evidence
    for factor in review.risk.factors:
        yield from factor.evidence
    for cap_row in review.risk.market_caps:
        yield from cap_row.evidence
    for scenario in review.stress:
        yield from scenario.evidence
    for perf_metric in (
        review.performance.portfolio_return,
        review.performance.benchmark_return,
        review.performance.excess_return,
    ):
        yield from perf_metric.evidence
    for contribution in (*review.performance.contributions, *review.performance.by_bucket):
        yield from contribution.evidence
    for rebalance_row in review.rebalance.rows:
        yield from rebalance_row.evidence


__all__ = [
    "DEFAULT_RATE_DURATION",
    "DEFAULT_WINDOW_DAYS",
    "DISCLAIMER",
    "WORKSPACE",
    "AllocationRow",
    "AllocationView",
    "Contribution",
    "ExposureRow",
    "FactorExposure",
    "MarketData",
    "MarketDataError",
    "NonTushareDataError",
    "PerformanceView",
    "PortfolioReview",
    "PortfolioReviewError",
    "PriceSeries",
    "RebalanceRow",
    "RebalanceView",
    "RiskXRay",
    "SecurityProfile",
    "StressResult",
    "build_portfolio_review",
    "load_market_data",
]
