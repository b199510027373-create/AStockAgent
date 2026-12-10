"""季度报告与预测台账（Reports 工作区 · ms-advisor）。

设计约束（ADR-019「Advisor Shell 与决策闭环」与 ADR-012 研究语义的落地）：

* **事实与推断分列**：所有数字进入 ``facts``（带 ``source`` 与 ``data_as_of``）；
  解释、外推、因果判断进入 ``inferences``，任何推断不得进入事实表。
* **不夸大收益**：alpha 未证明的声明常驻每份报告、每页 PDF 页脚与 PNG 标题；
  季度收益只在有季初/季末净值时计算，缺失时写「不可用」而不是估算。
* **可复盘**：预测台账把预测、置信度、结算结果、误差（Brier）与决策复盘连起来；
  ``score_forecasts`` 是纯函数，可对任意 :class:`ForecastRecord` 序列评分。
* **报告复用 ledger 与 chart_service**：数据来自 ``astock.advisor.memory`` 快照、
  Today 简报、Portfolio 复核；PNG 走 ``chart_render.render_figure``（chart_service
  的纯渲染内核），本模块不写审计库。

导出格式：HTML（自包含文本）、PDF（手写最小 Type0/STSong-Light PDF，不依赖
reportlab）、PNG（净值折线或目标进度柱）。文件名与报告头都带数据时点。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from astock.advisor.memory import (
    Calibration,
    DecisionLogEntry,
    ForecastRecord,
    ForecastStatus,
    MemorySnapshot,
    OutcomeReview,
    forecast_calibration,
)
from astock.advisor.portfolio import Contribution, PortfolioReview
from astock.advisor.today import Evidence, GoalSnapshot, RiskItem, TodayBriefing

SCHEMA_VERSION = 1
WORKSPACE = "reports"
FACT = "fact"
INFERENCE = "inference"
REPORT_FORMATS = ("html", "pdf", "png")
PNG_MODES = ("auto", "require", "off")
MAX_ATTRIBUTION_ROWS = 12
MAX_DECISION_ROWS = 20
MAX_FACT_ROWS = 80
ALPHA_STATEMENT = (
    "alpha 未证明：本报告只陈述可复核的历史事实，不证明组合具备超越基准的持续能力；"
    "任何超额收益都可能来自风格暴露、样本区间或运气。"
)
DISCLAIMER = (
    "本报告为个人投资研究记录，不构成投资建议；所有数字以标注的数据时点为准，"
    "跨期不可直接比较。"
)

_KINDS = (FACT, INFERENCE)
_REPORT_ID_RE = re.compile(r"^report-\d{4}Q[1-4]$")


class ReportError(ValueError):
    """报告构建或导出错误。"""


class ReportExportError(ReportError):
    """报告导出失败（显式请求的格式不得静默降级）。"""


# ---------------------------------------------------------------------------
# 基础值对象
# ---------------------------------------------------------------------------


def _day(value: Any, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ReportError(f"{label} 必须是 date，实际 {value!r}")
    return value


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


@dataclass(frozen=True)
class Quarter:
    """自然季度；``end`` 是该季度最后一个自然日。"""

    year: int
    quarter: int

    def __post_init__(self) -> None:
        if not isinstance(self.year, int) or isinstance(self.year, bool) or not 1900 <= self.year <= 2200:
            raise ReportError(f"年份非法：{self.year!r}")
        if self.quarter not in (1, 2, 3, 4):
            raise ReportError(f"季度必须是 1-4，实际 {self.quarter!r}")

    @classmethod
    def from_date(cls, day: date) -> Quarter:
        day = _day(day, "日期")
        return cls(day.year, (day.month - 1) // 3 + 1)

    @property
    def code(self) -> str:
        return f"{self.year}Q{self.quarter}"

    @property
    def label(self) -> str:
        return f"{self.year} 年 Q{self.quarter}"

    @property
    def start(self) -> date:
        return date(self.year, 3 * (self.quarter - 1) + 1, 1)

    @property
    def end(self) -> date:
        return _month_end(self.year, 3 * self.quarter)

    @property
    def previous(self) -> Quarter:
        return Quarter(self.year - 1, 4) if self.quarter == 1 else Quarter(self.year, self.quarter - 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "label": self.label,
            "year": self.year,
            "quarter": self.quarter,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
        }


@dataclass(frozen=True)
class NavPoint:
    """一个净值点（日期 + 净资产）。只接受真实观测，不做插值。"""

    day: date
    value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "day", _day(self.day, "净值日期"))
        value = float(self.value)
        if not math.isfinite(value) or value <= 0:
            raise ReportError(f"净值必须为正有限数，实际 {self.value!r}")
        object.__setattr__(self, "value", value)

    def to_dict(self) -> dict[str, Any]:
        return {"date": self.day.isoformat(), "value": self.value}


@dataclass(frozen=True)
class NavBlock:
    """净值与收益；季度收益只在有季初/季末净值时计算，绩效窗口单独标注。"""

    currency: str
    start_value: float | None
    end_value: float | None
    period_return: float | None
    window_start: date | None
    window_end: date | None
    window_return: float | None
    benchmark_return: float | None
    excess_return: float | None
    coverage: float | None
    status: str
    data_as_of: date
    source: str
    note: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"ok", "partial", "unavailable"}:
            raise ReportError(f"未知净值状态：{self.status!r}")
        if self.window_start is not None and self.window_end is not None and self.window_start > self.window_end:
            raise ReportError("绩效窗口起点晚于终点")

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "start_value": self.start_value,
            "end_value": self.end_value,
            "period_return": self.period_return,
            "window_start": None if self.window_start is None else self.window_start.isoformat(),
            "window_end": None if self.window_end is None else self.window_end.isoformat(),
            "window_return": self.window_return,
            "benchmark_return": self.benchmark_return,
            "excess_return": self.excess_return,
            "coverage": self.coverage,
            "status": self.status,
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
            "note": self.note,
        }


@dataclass(frozen=True)
class ReportEntry:
    """事实或推断的一条记录；事实必须带来源与数据时点。"""

    entry_id: str
    label: str
    value: str
    kind: str
    source: str
    data_as_of: date
    ref: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        for name in ("entry_id", "label", "value", "source"):
            text = str(getattr(self, name) or "").strip()
            if not text:
                raise ReportError(f"报告条目 {name} 不能为空")
            object.__setattr__(self, name, text)
        if self.kind not in _KINDS:
            raise ReportError(f"未知条目类型：{self.kind!r}")
        object.__setattr__(self, "data_as_of", _day(self.data_as_of, "条目数据时点"))
        object.__setattr__(self, "ref", str(self.ref or "").strip())
        object.__setattr__(self, "note", str(self.note or "").strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "label": self.label,
            "value": self.value,
            "kind": self.kind,
            "source": self.source,
            "data_as_of": self.data_as_of.isoformat(),
            "ref": self.ref,
            "note": self.note,
        }


@dataclass(frozen=True)
class AttributionRow:
    """单只持仓/桶对组合收益的算术贡献（权重 × 区间收益，非 Brinson）。"""

    key: str
    label: str
    weight: float
    return_value: float | None
    contribution: float | None
    value_contribution: float | None
    data_as_of: date
    source: str
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", str(self.key or "").strip())
        object.__setattr__(self, "label", str(self.label or "").strip() or self.key)
        object.__setattr__(self, "data_as_of", _day(self.data_as_of, "归因数据时点"))
        object.__setattr__(self, "source", str(self.source or "").strip() or "portfolio")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "weight": self.weight,
            "return_value": self.return_value,
            "contribution": self.contribution,
            "value_contribution": self.value_contribution,
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
            "note": self.note,
        }


@dataclass(frozen=True)
class DecisionSummary:
    decision_id: str
    title: str
    status: str
    recommendation: str
    data_as_of: date
    confirmed_at: str = ""
    forecasts: int = 0
    outcomes: int = 0
    outcome_verdicts: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "title": self.title,
            "status": self.status,
            "recommendation": self.recommendation,
            "data_as_of": self.data_as_of.isoformat(),
            "confirmed_at": self.confirmed_at,
            "forecasts": self.forecasts,
            "outcomes": self.outcomes,
            "outcome_verdicts": list(self.outcome_verdicts),
        }


@dataclass(frozen=True)
class RiskRow:
    code: str
    severity: str
    message: str
    data_as_of: date
    source: str
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class GoalRow:
    goal_id: str
    name: str
    currency: str
    target_amount: float
    funded_value: float
    remaining: float
    progress: float
    target_date: date
    on_track: bool | None
    required_return: float | None
    data_as_of: date
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "name": self.name,
            "currency": self.currency,
            "target_amount": self.target_amount,
            "funded_value": self.funded_value,
            "remaining": self.remaining,
            "progress": self.progress,
            "target_date": self.target_date.isoformat(),
            "on_track": self.on_track,
            "required_return": self.required_return,
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
        }


# ---------------------------------------------------------------------------
# 预测台账（可评分、可复盘）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoredForecast:
    """一条预测的评分视图；``outcome`` 1=命中 0=未中 None=未结算/作废。"""

    forecast_id: str
    decision_id: str
    statement: str
    probability: float
    due_date: date
    status: str
    resolution: str
    outcome: int | None
    error: float | None
    brier: float | None
    resolved_at: datetime | None
    created_at: datetime
    outcome_verdict: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "forecast_id": self.forecast_id,
            "decision_id": self.decision_id,
            "statement": self.statement,
            "probability": self.probability,
            "due_date": self.due_date.isoformat(),
            "status": self.status,
            "resolution": self.resolution,
            "outcome": self.outcome,
            "error": self.error,
            "brier": self.brier,
            "resolved_at": None if self.resolved_at is None else self.resolved_at.isoformat(),
            "created_at": self.created_at.isoformat(),
            "outcome_verdict": self.outcome_verdict,
        }


def _outcome_of(status: ForecastStatus) -> int | None:
    if status is ForecastStatus.HIT:
        return 1
    if status is ForecastStatus.MISS:
        return 0
    return None


def score_forecast(record: ForecastRecord, *, outcome_verdict: str | None = None) -> ScoredForecast:
    """把一条预测转成可评分记录：误差 = p − outcome，Brier = 误差²。"""

    if not isinstance(record, ForecastRecord):
        raise ReportError(f"预测记录类型非法：{type(record).__name__}")
    outcome = _outcome_of(record.status)
    error = None if outcome is None else float(record.probability) - outcome
    return ScoredForecast(
        forecast_id=record.forecast_id,
        decision_id=record.decision_id,
        statement=record.statement,
        probability=float(record.probability),
        due_date=record.due_date,
        status=record.status.value,
        resolution=record.resolution,
        outcome=outcome,
        error=error,
        brier=None if error is None else error * error,
        resolved_at=record.resolved_at,
        created_at=record.created_at,
        outcome_verdict=outcome_verdict,
    )


def _latest_verdicts(outcomes: Iterable[OutcomeReview]) -> dict[str, str]:
    latest: dict[str, OutcomeReview] = {}
    for item in outcomes:
        current = latest.get(item.decision_id)
        if current is None or (item.created_at, item.as_of) >= (current.created_at, current.as_of):
            latest[item.decision_id] = item
    return {key: value.verdict.value for key, value in latest.items()}


def score_forecasts(
    records: Iterable[ForecastRecord],
    outcomes: Iterable[OutcomeReview] = (),
) -> tuple[ScoredForecast, ...]:
    """给一批预测评分；按截止日、创建时间排序，结果可复现。"""

    verdicts = _latest_verdicts(outcomes)
    scored = [score_forecast(item, outcome_verdict=verdicts.get(item.decision_id)) for item in records]
    scored.sort(key=lambda item: (item.due_date, item.created_at, item.decision_id, item.forecast_id))
    return tuple(scored)


def _empty_calibration() -> Calibration:
    return Calibration(resolved=0, hits=0, misses=0, voids=0, open=0, brier_score=None, hit_rate=None)


@dataclass(frozen=True)
class ForecastLedger:
    """预测台账视图：预测/置信度/结果/误差 + 校准摘要 + 复盘表。"""

    entries: tuple[ScoredForecast, ...]
    calibration: Calibration
    data_as_of: date
    source: str
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "data_as_of", _day(self.data_as_of, "台账数据时点"))
        keys = [(item.decision_id, item.forecast_id) for item in self.entries]
        if len(keys) != len(set(keys)):
            raise ReportError("预测台账存在重复 (decision_id, forecast_id)")

    @classmethod
    def from_memory(
        cls,
        snapshot: MemorySnapshot | None,
        *,
        data_as_of: date,
        source: str = "memory",
    ) -> ForecastLedger:
        if snapshot is None:
            return cls((), _empty_calibration(), data_as_of, source, "未加载预测台账：memory_snapshot 不可用")
        entries = score_forecasts(snapshot.forecasts, snapshot.outcomes)
        calibration = snapshot.calibration or forecast_calibration(list(snapshot.forecasts))
        return cls(entries, calibration, data_as_of, source, "")

    @property
    def open(self) -> tuple[ScoredForecast, ...]:
        return tuple(item for item in self.entries if item.status == ForecastStatus.OPEN.value)

    @property
    def resolved(self) -> tuple[ScoredForecast, ...]:
        return tuple(item for item in self.entries if item.outcome is not None)

    @property
    def scored(self) -> tuple[ScoredForecast, ...]:
        return tuple(item for item in self.entries if item.brier is not None)

    def summary(self) -> dict[str, Any]:
        return {
            "total": len(self.entries),
            "scored": len(self.scored),
            "open": len(self.open),
            "resolved": len(self.resolved),
            "brier_score": self.calibration.brier_score,
            "hit_rate": self.calibration.hit_rate,
        }

    def review_markdown(self) -> str:
        """可复盘的台账表：预测 / 置信度 / 结果 / 误差 / 复盘结论。"""

        if not self.entries:
            return "（暂无预测记录）"
        lines = [
            "| 预测 | 决策 | 置信度 | 结果 | 误差 | Brier | 复盘 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in self.entries:
            if item.status == ForecastStatus.HIT.value:
                result = "命中"
            elif item.status == ForecastStatus.MISS.value:
                result = "未中"
            elif item.status == ForecastStatus.VOID.value:
                result = "作废"
            else:
                result = "未结算"
            lines.append(
                "| {statement} | {decision} | {prob} | {result} | {error} | {brier} | {review} |".format(
                    statement=_cell(item.statement),
                    decision=_cell(item.decision_id),
                    prob=f"{item.probability:.0%}",
                    result=result,
                    error="—" if item.error is None else f"{item.error:+.3f}",
                    brier="—" if item.brier is None else f"{item.brier:.3f}",
                    review=_cell(item.resolution or "未结算"),
                )
            )
        rows = self.summary()
        brier = "—" if rows["brier_score"] is None else f"{rows['brier_score']:.3f}"
        hit = "—" if rows["hit_rate"] is None else f"{rows['hit_rate']:.1%}"
        lines.extend(
            [
                "",
                (
                    f"校准：已结算 {rows['scored']} 条，Brier {brier}，命中率 {hit}；"
                    f"未结算 {rows['open']} 条。样本量小，评分只用于自我校验。"
                ),
            ]
        )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [item.to_dict() for item in self.entries],
            "calibration": self.calibration.to_dict(),
            "summary": self.summary(),
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
            "note": self.note,
        }


# ---------------------------------------------------------------------------
# 格式化工具
# ---------------------------------------------------------------------------


def _pct(value: float | None, *, sign: bool = False) -> str:
    if value is None:
        return "不可用"
    return f"{value * 100:+.2f}%" if sign else f"{value * 100:.2f}%"


def _money(value: float | None, currency: str) -> str:
    if value is None:
        return "不可用"
    return f"{currency} {value:,.2f}"


def _cell(text: str) -> str:
    return str(text).replace("|", "／").replace("\n", " ").strip()


def _metric_text(metric: Any) -> tuple[str, str]:
    """返回（展示值，状态）；不可用时展示「不可用」。"""

    if metric is None:
        return "不可用", "unavailable"
    display = str(getattr(metric, "display", "") or "")
    status = str(getattr(metric, "status", "") or "ok")
    if status == "unavailable" or not display:
        return "不可用", "unavailable"
    return display, status


# ---------------------------------------------------------------------------
# 构建季度报告
# ---------------------------------------------------------------------------


def _normalize_nav(nav_series: Sequence[NavPoint | tuple[date, float]]) -> tuple[NavPoint, ...]:
    points: list[NavPoint] = []
    for item in nav_series:
        if isinstance(item, NavPoint):
            points.append(item)
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            points.append(NavPoint(item[0], float(item[1])))
        else:
            raise ReportError(f"nav_series 元素必须是 NavPoint 或 (date, value)，实际 {item!r}")
    points.sort(key=lambda point: point.day)
    days = [point.day for point in points]
    if len(days) != len(set(days)):
        raise ReportError("nav_series 存在重复日期")
    return tuple(points)


def _nav_facts(
    context: Any,
    briefing: TodayBriefing | None,
    portfolio: PortfolioReview | None,
    nav: tuple[NavPoint, ...],
    quarter: Quarter,
    data_as_of: date,
) -> tuple[NavBlock, tuple[ReportEntry, ...]]:
    currency = context.portfolio.base_currency
    end_value = briefing.net_assets.value if briefing and briefing.net_assets.status != "unavailable" else None
    if briefing is not None:
        end_source = "today:net_assets"
        end_ref = "today.net_assets"
        end_note = "估值时点值，不是季末交易日收盘净值。"
    else:
        end_source = "advisor:valuation"
        end_ref = "context.portfolio.valuation"
        end_note = ""

    start_value: float | None = None
    period_return: float | None = None
    start_ref = "nav_series"
    note = "季初净值缺失：只展示估值时点净资产，不估算季度收益。"
    if nav:
        in_quarter = [
            (index, point) for index, point in enumerate(nav) if quarter.start <= point.day <= quarter.end
        ]
        if len(in_quarter) >= 2:
            start_index, start_point = in_quarter[0]
            end_index, end_point = in_quarter[-1]
            start_value = start_point.value
            end_value = end_point.value
            start_ref = f"nav_series[{start_index}]"
            end_source = "memory:nav"
            end_ref = f"nav_series[{end_index}]"
            end_note = f"季内最后一个净值点（{end_point.day.isoformat()}），不是估值时点值。"
            if start_value > 0:
                period_return = end_value / start_value - 1.0
            note = (
                f"季度收益按净值得分 {start_point.day.isoformat()} → "
                f"{end_point.day.isoformat()} 计算，覆盖 {len(in_quarter)} 个观测点。"
            )
        elif len(in_quarter) == 1:
            end_index, end_point = in_quarter[0]
            end_value = end_point.value
            end_source = "memory:nav"
            end_ref = f"nav_series[{end_index}]"
            end_note = f"季内唯一净值点（{end_point.day.isoformat()}），不是估值时点值。"
            note = f"季度内只有 1 个净值点（{end_point.day.isoformat()}），不计算季度收益。"

    performance = portfolio.performance if portfolio is not None else None
    window_return = benchmark_return = excess_return = None
    window_start = window_end = None
    coverage = None
    if performance is not None:
        window_start = performance.window_start
        window_end = performance.window_end
        window_return = (
            performance.portfolio_return.value
            if performance.portfolio_return.status != "unavailable"
            else None
        )
        benchmark_return = (
            performance.benchmark_return.value if performance.benchmark_return.status != "unavailable" else None
        )
        excess_return = (
            performance.excess_return.value if performance.excess_return.status != "unavailable" else None
        )
        coverage = performance.coverage

    if briefing is None and not nav and performance is None:
        status = "unavailable"
        note = "未提供 Today 简报、净值序列或绩效复核，净值与收益全部不可用。"
    elif start_value is not None and period_return is not None:
        status = "ok"
    else:
        status = "partial"

    if performance is not None and window_start and window_end:
        span = f"{window_start.isoformat()} → {window_end.isoformat()}"
        note = f"{note} 绩效窗口 {span}（不是季报区间）。" if note else f"绩效窗口 {span}（不是季报区间）。"

    block = NavBlock(
        currency=currency,
        start_value=start_value,
        end_value=end_value,
        period_return=period_return,
        window_start=window_start,
        window_end=window_end,
        window_return=window_return,
        benchmark_return=benchmark_return,
        excess_return=excess_return,
        coverage=coverage,
        status=status,
        data_as_of=data_as_of,
        source=end_source,
        note=note,
    )

    entries: list[ReportEntry] = [
        _fact(
            "nav-end",
            "期末净资产（估值时点）" if end_source != "memory:nav" else "期末净资产（季内最后净值点）",
            _money(end_value, currency),
            source=end_source,
            data_as_of=data_as_of,
            ref=end_ref,
            note=end_note,
        ),
    ]
    if start_value is not None:
        entries.append(
            _fact(
                "nav-start",
                "季初净资产",
                _money(start_value, currency),
                source="nav_series",
                data_as_of=data_as_of,
                ref=start_ref,
            )
        )
        entries.append(
            _fact(
                "nav-quarter-return",
                "季度收益（净值口径）",
                _pct(period_return, sign=True),
                source="nav_series",
                data_as_of=data_as_of,
                ref="nav_series",
                note="仅由观测净值计算，不含外部现金流调整。",
            )
        )
    if performance is not None:
        entries.append(
            _fact(
                "nav-window-return",
                "绩效窗口收益",
                _pct(window_return, sign=True) if window_return is not None else "不可用",
                source="portfolio:performance",
                data_as_of=data_as_of,
                ref=f"window:{window_start}→{window_end}",
                note=f"覆盖度 {_pct(coverage)}" if coverage is not None else "",
            )
        )
        entries.append(
            _fact(
                "nav-benchmark",
                "绩效窗口基准收益",
                _pct(benchmark_return, sign=True) if benchmark_return is not None else "不可用",
                source="portfolio:performance",
                data_as_of=data_as_of,
                ref="performance.benchmark_return",
                note="基准缺口时不可用，不补零。" if benchmark_return is None else "",
            )
        )
        entries.append(
            _fact(
                "nav-excess",
                "绩效窗口超额收益（未做显著性检验）",
                _pct(excess_return, sign=True) if excess_return is not None else "不可用",
                source="portfolio:performance",
                data_as_of=data_as_of,
                ref="performance.excess_return",
                note="仅算术差，不构成 alpha 证据。",
            )
        )
    return block, tuple(entries)


def _fact(
    entry_id: str,
    label: str,
    value: str,
    *,
    source: str,
    data_as_of: date,
    ref: str = "",
    note: str = "",
) -> ReportEntry:
    return ReportEntry(
        entry_id=entry_id,
        label=label,
        value=value,
        kind=FACT,
        source=source,
        data_as_of=data_as_of,
        ref=ref,
        note=note,
    )


def _inference(
    entry_id: str,
    label: str,
    value: str,
    *,
    source: str,
    data_as_of: date,
    ref: str = "",
    note: str = "",
) -> ReportEntry:
    return ReportEntry(
        entry_id=entry_id,
        label=label,
        value=value,
        kind=INFERENCE,
        source=source,
        data_as_of=data_as_of,
        ref=ref,
        note=note,
    )


def _attribution(
    portfolio: PortfolioReview | None,
    data_as_of: date,
) -> tuple[tuple[AttributionRow, ...], tuple[ReportEntry, ...]]:
    if portfolio is None or portfolio.performance is None:
        return (), ()
    rows: list[AttributionRow] = []
    for item in portfolio.performance.contributions[:MAX_ATTRIBUTION_ROWS]:
        if not isinstance(item, Contribution):
            continue
        rows.append(
            AttributionRow(
                key=item.key,
                label=item.label or item.key,
                weight=float(item.weight),
                return_value=None if item.return_value is None else float(item.return_value),
                contribution=None if item.contribution is None else float(item.contribution),
                value_contribution=None if item.value_contribution is None else float(item.value_contribution),
                data_as_of=data_as_of,
                source="portfolio:contributions",
                note="算术贡献 = 权重 × 区间收益，非 Brinson。",
            )
        )
    entries: list[ReportEntry] = [
        _fact(
            "attribution-method",
            "归因口径",
            "权重 × 区间收益求和（非 Brinson 行业/风格归因）",
            source="portfolio:performance",
            data_as_of=data_as_of,
            ref="performance.notes",
            note="；".join(portfolio.performance.notes) if portfolio.performance.notes else "",
        )
    ]
    for row in rows:
        entries.append(
            _fact(
                f"attribution-{row.key}",
                f"归因 · {row.label}",
                f"权重 {_pct(row.weight)}；区间收益 {_pct(row.return_value, sign=True)}；"
                f"贡献 {_pct(row.contribution, sign=True)}",
                source=row.source,
                data_as_of=data_as_of,
                ref=f"contribution:{row.key}",
                note=row.note,
            )
        )
    return tuple(rows), tuple(entries)


def _decisions(
    snapshot: MemorySnapshot | None,
    data_as_of: date,
) -> tuple[tuple[DecisionSummary, ...], tuple[ReportEntry, ...]]:
    if snapshot is None:
        return (), (
            _fact(
                "decisions-unavailable",
                "决策记录",
                "不可用（未加载 memory 快照）",
                source="memory",
                data_as_of=data_as_of,
                note="决策日志缺失时报告不得编造决策。",
            ),
        )

    def _decision_day(item: DecisionLogEntry) -> date:
        try:
            return date.fromisoformat(item.data_as_of)
        except (TypeError, ValueError):
            return item.as_of

    rows = [
        DecisionSummary(
            decision_id=item.decision_id,
            title=item.title,
            status=str(item.status),
            recommendation=item.recommendation,
            data_as_of=_decision_day(item),
            confirmed_at=item.confirmed_at,
            forecasts=len(item.forecasts),
            outcomes=len(item.outcomes),
            outcome_verdicts=tuple(outcome.verdict.value for outcome in item.outcomes),
        )
        for item in snapshot.decisions[:MAX_DECISION_ROWS]
    ]
    entries: list[ReportEntry] = [
        _fact(
            "decisions-count",
            "决策记录数",
            f"{len(snapshot.decisions)} 条（报告列示前 {len(rows)} 条）",
            source="memory:decisions",
            data_as_of=data_as_of,
            ref="memory_snapshot.decisions",
        )
    ]
    for row in rows:
        entries.append(
            _fact(
                f"decision-{row.decision_id}",
                f"决策 · {row.title}",
                f"状态 {row.status}；建议：{row.recommendation}；预测 {row.forecasts} 条 / 复盘 {row.outcomes} 条",
                source="memory:decisions",
                data_as_of=row.data_as_of,
                ref=row.decision_id,
                note="；".join(row.outcome_verdicts),
            )
        )
    return tuple(rows), tuple(entries)


def _risks(
    briefing: TodayBriefing | None,
    data_as_of: date,
) -> tuple[tuple[RiskRow, ...], tuple[ReportEntry, ...]]:
    if briefing is None:
        return (), (
            _fact(
                "risks-unavailable",
                "风险 X 光",
                "不可用（未提供 Today 简报）",
                source="today",
                data_as_of=data_as_of,
                note="没有风险检查结果时不得写「无风险」。",
            ),
        )
    rows: list[RiskRow] = []
    for item in briefing.risk_items:
        if not isinstance(item, RiskItem):
            continue
        evidence = tuple(e for e in item.evidence if isinstance(e, Evidence))
        row_day = (evidence[0].data_as_of if evidence else None) or briefing.as_of
        rows.append(
            RiskRow(
                code=item.code,
                severity=item.severity,
                message=item.message,
                data_as_of=row_day,
                source=evidence[0].source if evidence else "today:risk_items",
                evidence_refs=tuple(e.ref or e.evidence_id for e in evidence),
            )
        )
    counts = {level: sum(1 for row in rows if row.severity == level) for level in ("breach", "warning", "unsupported", "info")}
    entries: list[ReportEntry] = [
        _fact(
            "risks-summary",
            "风险计数",
            f"越界 {counts['breach']} / 提示 {counts['warning']} / 数据不支持 {counts['unsupported']} / 说明 {counts['info']}",
            source="today:risk_items",
            data_as_of=briefing.as_of,
            ref="briefing.risk_items",
            note=f"风险级别 {briefing.risk_level}",
        )
    ]
    for row in rows:
        entries.append(
            _fact(
                f"risk-{row.code}",
                f"风险 · {row.code}",
                f"[{row.severity}] {row.message}",
                source=row.source,
                data_as_of=row.data_as_of,
                ref=",".join(row.evidence_refs),
            )
        )
    return tuple(rows), tuple(entries)


def _goals(
    briefing: TodayBriefing | None,
    data_as_of: date,
) -> tuple[tuple[GoalRow, ...], tuple[ReportEntry, ...]]:
    if briefing is None:
        return (), (
            _fact(
                "goals-unavailable",
                "目标进度",
                "不可用（未提供 Today 简报）",
                source="today",
                data_as_of=data_as_of,
            ),
        )
    rows = [
        GoalRow(
            goal_id=item.goal_id,
            name=item.name,
            currency=item.currency,
            target_amount=item.target_amount,
            funded_value=item.funded_value,
            remaining=item.remaining,
            progress=item.progress,
            target_date=item.target_date,
            on_track=item.on_track,
            required_return=item.required_return,
            data_as_of=(item.evidence[0].data_as_of if item.evidence else None) or briefing.as_of,
            source=item.evidence[0].source if item.evidence else "today:goals",
        )
        for item in briefing.goals
        if isinstance(item, GoalSnapshot)
    ]
    entries: list[ReportEntry] = []
    for row in rows:
        on_track = "未评估" if row.on_track is None else ("按计划" if row.on_track else "落后于计划")
        entries.append(
            _fact(
                f"goal-{row.goal_id}",
                f"目标 · {row.name}",
                f"进度 {_pct(row.progress)}；还差 {_money(row.remaining, row.currency)}；"
                f"目标日 {row.target_date.isoformat()}；{on_track}；所需年化 "
                f"{_pct(row.required_return) if row.required_return is not None else '不可用'}",
                source=row.source,
                data_as_of=row.data_as_of,
                ref=row.goal_id,
            )
        )
    if not rows:
        entries.append(
            _fact(
                "goals-empty",
                "目标进度",
                "未配置目标",
                source="today:goals",
                data_as_of=briefing.as_of,
            )
        )
    return tuple(rows), tuple(entries)


def _ledger_facts(ledger: ForecastLedger, data_as_of: date) -> tuple[ReportEntry, ...]:
    summary = ledger.summary()
    voids = int(ledger.calibration.voids)
    brier = "—" if summary["brier_score"] is None else f"{summary['brier_score']:.3f}"
    hit = "—" if summary["hit_rate"] is None else f"{summary['hit_rate']:.1%}"
    entries = [
        _fact(
            "ledger-count",
            "预测台账规模",
            f"共 {summary['total']} 条（已结算 {summary['scored']} / 未结算 {summary['open']} / 作废 {voids}）",
            source="memory:forecasts",
            data_as_of=data_as_of,
            ref="forecast_ledger",
            note=ledger.note,
        ),
        _fact(
            "ledger-calibration",
            "预测校准（Brier 越低越好）",
            f"Brier {brier}；命中率 {hit}；已结算 {summary['scored']} 条",
            source="memory:calibration",
            data_as_of=data_as_of,
            ref="calibration",
            note="VOID/OPEN 不计入 Brier。" if summary["scored"] else "样本不足，不作能力结论。",
        ),
    ]
    for item in ledger.entries[:MAX_FACT_ROWS]:
        result = (
            "未结算"
            if item.outcome is None
            else ("命中" if item.outcome == 1 else "未中")
        )
        entries.append(
            _fact(
                f"ledger-{item.decision_id}-{item.forecast_id}",
                f"预测 · {item.statement}",
                f"置信度 {item.probability:.0%}；截止 {item.due_date.isoformat()}；结果 {result}；"
                f"误差 {('—' if item.error is None else f'{item.error:+.3f}')}；"
                f"Brier {('—' if item.brier is None else f'{item.brier:.3f}')}",
                source="memory:forecasts",
                data_as_of=data_as_of,
                ref=item.decision_id,
                note=item.resolution,
            )
        )
    return tuple(entries)


def _inferences(
    nav: NavBlock,
    attribution: tuple[AttributionRow, ...],
    ledger: ForecastLedger,
    goals: tuple[GoalRow, ...],
    data_as_of: date,
) -> tuple[ReportEntry, ...]:
    items: list[ReportEntry] = []
    if nav.excess_return is not None:
        items.append(
            _inference(
                "infer-excess",
                "超额收益能否推断 alpha",
                f"绩效窗口超额收益 {_pct(nav.excess_return, sign=True)}，但覆盖度 "
                f"{_pct(nav.coverage)}、未做显著性检验或风格拆解，不能推断 alpha 或持续跑赢基准。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="nav-excess",
            )
        )
    else:
        items.append(
            _inference(
                "infer-excess",
                "超额收益能否推断 alpha",
                "绩效窗口收益/基准不可用，无法推断超额收益；不以单点估值或短期涨跌代替区间证据。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="nav-window-return",
            )
        )
    if attribution:
        items.append(
            _inference(
                "infer-attribution",
                "归因的解释边界",
                "权重×收益求和只说明持仓对组合收益的算术贡献，不是 Brinson 行业/风格归因；"
                "不能据此断言某一板块或风格贡献了 alpha。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="attribution-method",
            )
        )
    if ledger.scored:
        items.append(
            _inference(
                "infer-calibration",
                "预测校准的解释边界",
                f"已结算 {len(ledger.scored)} 条预测，Brier "
                f"{ledger.calibration.brier_score:.3f}；样本量小且存在选择偏差，"
                "只能用于自我校验，不能证明预测能力。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="ledger-calibration",
            )
        )
    else:
        items.append(
            _inference(
                "infer-calibration",
                "预测校准的解释边界",
                "暂无已结算预测，无法评估预测能力；未结算预测不做胜负推断。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="ledger-calibration",
            )
        )
    if goals:
        items.append(
            _inference(
                "infer-goals",
                "目标进度的解释边界",
                "目标进度按当前净资产与目标日线性外推，未计税费、通胀与波动；"
                "required_return 是所需年化，不是承诺收益。",
                source="reports:inference",
                data_as_of=data_as_of,
                ref="goals",
            )
        )
    return tuple(items)


@dataclass(frozen=True)
class QuarterlyReport:
    """一份季度报告：净值/归因/决策/风险/目标 + 预测台账 + 事实与推断分列。"""

    schema_version: int
    workspace: str
    report_id: str
    quarter: Quarter
    book_name: str
    base_currency: str
    generated_at: datetime
    data_as_of: date
    source: str
    nav: NavBlock
    attribution: tuple[AttributionRow, ...]
    decisions: tuple[DecisionSummary, ...]
    risks: tuple[RiskRow, ...]
    goals: tuple[GoalRow, ...]
    facts: tuple[ReportEntry, ...]
    inferences: tuple[ReportEntry, ...]
    ledger: ForecastLedger
    nav_series: tuple[NavPoint, ...] = ()
    notes: tuple[str, ...] = ()
    alpha_statement: str = ALPHA_STATEMENT
    disclaimer: str = DISCLAIMER
    no_auto_trade: bool = True

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ReportError(f"schema_version 必须为 {SCHEMA_VERSION}")
        if self.workspace != WORKSPACE:
            raise ReportError(f"workspace 必须为 {WORKSPACE!r}")
        if self.data_as_of < self.quarter.start:
            raise ReportError("数据时点早于季度起点")
        if self.alpha_statement != ALPHA_STATEMENT:
            raise ReportError("alpha 未证明声明不得改写或删除")
        if not self.no_auto_trade:
            raise ReportError("报告不得声明自动交易")
        if _REPORT_ID_RE.fullmatch(self.report_id) is None:
            raise ReportError(f"report_id 必须形如 report-YYYYQn，实际为 {self.report_id!r}")
        entries = self.facts + self.inferences
        ids = [item.entry_id for item in entries]
        if len(ids) != len(set(ids)):
            raise ReportError("报告条目 entry_id 重复")
        if any(item.kind != FACT for item in self.facts):
            raise ReportError("facts 只能包含事实条目")
        if any(item.kind != INFERENCE for item in self.inferences):
            raise ReportError("inferences 只能包含推断条目")
        object.__setattr__(self, "attribution", tuple(self.attribution))
        object.__setattr__(self, "decisions", tuple(self.decisions))
        object.__setattr__(self, "risks", tuple(self.risks))
        object.__setattr__(self, "goals", tuple(self.goals))
        object.__setattr__(self, "facts", tuple(self.facts))
        object.__setattr__(self, "inferences", tuple(self.inferences))
        object.__setattr__(self, "nav_series", tuple(self.nav_series))
        object.__setattr__(self, "notes", tuple(str(note) for note in self.notes if str(note).strip()))

    # -- 序列化 ---------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workspace": self.workspace,
            "report_id": self.report_id,
            "quarter": self.quarter.to_dict(),
            "book_name": self.book_name,
            "base_currency": self.base_currency,
            "generated_at": self.generated_at.isoformat(),
            "data_as_of": self.data_as_of.isoformat(),
            "source": self.source,
            "nav": self.nav.to_dict(),
            "attribution": [item.to_dict() for item in self.attribution],
            "decisions": [item.to_dict() for item in self.decisions],
            "risks": [item.to_dict() for item in self.risks],
            "goals": [item.to_dict() for item in self.goals],
            "facts": [item.to_dict() for item in self.facts],
            "inferences": [item.to_dict() for item in self.inferences],
            "ledger": self.ledger.to_dict(),
            "nav_series": [point.to_dict() for point in self.nav_series],
            "notes": list(self.notes),
            "alpha_statement": self.alpha_statement,
            "disclaimer": self.disclaimer,
            "no_auto_trade": self.no_auto_trade,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    # -- Markdown -------------------------------------------------------

    def to_markdown(self) -> str:
        lines: list[str] = [
            f"# {self.quarter.label}季度报告 · {self.book_name}",
            "",
            f"- 报告 ID：{self.report_id}",
            f"- 生成时点：{self.generated_at.isoformat()}",
            f"- **数据时点：{self.data_as_of.isoformat()}**",
            f"- 账本：{self.book_name}（{self.base_currency}），来源 {self.source}",
            f"- 交易约束：{'仅研究记录，不自动下单' if self.no_auto_trade else '未声明'}",
            "",
            f"> {self.alpha_statement}",
            "",
            f"## 一、净值与收益（数据时点 {self.data_as_of.isoformat()}）",
            "",
            f"- 期末净资产：{_money(self.nav.end_value, self.nav.currency)}",
            f"- 季初净资产：{_money(self.nav.start_value, self.nav.currency)}",
            f"- 季度收益（净值口径）：{_pct(self.nav.period_return, sign=True)}",
        ]
        if self.nav.window_start is not None and self.nav.window_end is not None:
            lines.append(
                f"- 绩效窗口：{self.nav.window_start.isoformat()} → {self.nav.window_end.isoformat()}，"
                f"组合 {_pct(self.nav.window_return, sign=True)} / 基准 "
                f"{_pct(self.nav.benchmark_return, sign=True)} / 超额 "
                f"{_pct(self.nav.excess_return, sign=True)}（覆盖度 {_pct(self.nav.coverage)}）"
            )
        if self.nav.note:
            lines.append(f"- 口径说明：{self.nav.note}")
        lines.extend(["", "## 二、归因（算术贡献，非 Brinson）", ""])
        if self.attribution:
            lines.extend(
                [
                    "| 持仓/桶 | 权重 | 区间收益 | 贡献 |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for row in self.attribution:
                lines.append(
                    f"| {_cell(row.label)} | {_pct(row.weight)} | "
                    f"{_pct(row.return_value, sign=True)} | {_pct(row.contribution, sign=True)} |"
                )
            lines.append("")
            lines.append("> 贡献 = 权重 × 区间收益求和；不区分行业/风格/选股，不构成 alpha 证据。")
        else:
            lines.append("（绩效复核不可用：没有归因数据，不估算。）")
        lines.extend(["", "## 三、决策记录", ""])
        if self.decisions:
            for decision in self.decisions:
                verdict = (
                    f"；复盘 {'、'.join(decision.outcome_verdicts)}" if decision.outcome_verdicts else ""
                )
                lines.append(
                    f"- `{decision.decision_id}` {decision.title}｜状态 {decision.status}｜"
                    f"建议：{decision.recommendation}"
                    f"｜预测 {decision.forecasts} 条 / 复盘 {decision.outcomes} 条{verdict}"
                )
        else:
            lines.append("（无决策记录或 memory 快照不可用。）")
        lines.extend(["", "## 四、风险", ""])
        if self.risks:
            for risk in self.risks:
                lines.append(
                    f"- [{risk.severity}] {risk.code}：{risk.message}（数据时点 {risk.data_as_of.isoformat()}）"
                )
        else:
            lines.append("（风险检查不可用；不写「无风险」。）")
        lines.extend(["", "## 五、目标进度", ""])
        if self.goals:
            for goal in self.goals:
                on_track = "未评估" if goal.on_track is None else ("按计划" if goal.on_track else "落后于计划")
                lines.append(
                    f"- {goal.name}：进度 {_pct(goal.progress)}，还差 {_money(goal.remaining, goal.currency)}，"
                    f"目标日 {goal.target_date.isoformat()}，{on_track}"
                )
        else:
            lines.append("（未提供目标快照。）")
        lines.extend(
            [
                "",
                "## 六、预测台账（可评分、可复盘）",
                "",
                self.ledger.review_markdown(),
                "",
                "## 七、事实清单（每个数字带来源与数据时点）",
                "",
            ]
        )
        lines.extend(_markdown_entries(self.facts))
        lines.extend(["", "## 八、推断清单（与事实分列，禁止当作事实引用）", ""])
        lines.extend(_markdown_entries(self.inferences))
        lines.extend(["", "## 数据来源", ""])
        for source in _sources(self):
            lines.append(f"- {source}")
        if self.notes:
            lines.extend(["", "## 备注", ""] + [f"- {note}" for note in self.notes])
        lines.extend(["", "## 免责声明", "", self.disclaimer, ""])
        return "\n".join(lines)

    # -- HTML -----------------------------------------------------------

    def to_html(self) -> str:
        title = f"{self.quarter.label}季度报告 · {self.book_name}"
        parts: list[str] = [
            "<!DOCTYPE html>",
            '<html lang="zh-CN">',
            "<head>",
            '<meta charset="utf-8">',
            f'<meta name="data-as-of" content="{self.data_as_of.isoformat()}">',
            f"<title>{html_lib.escape(title)}</title>",
            "<style>",
            (
                "body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;"
                "max-width:1040px;margin:32px auto;padding:0 20px;color:#1f2933;line-height:1.6}"
            ),
            (
                "h1{font-size:26px;margin-bottom:4px}h2{margin-top:32px;"
                "border-bottom:1px solid #d9e2ec;"
                "padding-bottom:4px}table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}"
            ),
            "th,td{border:1px solid #d9e2ec;padding:6px 8px;text-align:left;vertical-align:top}",
            (
                "th{background:#f0f4f8}.banner{background:#fffbea;border-left:4px solid #f0b429;"
                "padding:10px 14px;margin:16px 0}.muted{color:#627d98}.badge{display:inline-block;"
                "padding:1px 8px;border-radius:10px;background:#e6f6ff;font-size:12px}"
            ),
            "</style>",
            "</head>",
            "<body>",
            f"<h1>{html_lib.escape(title)}</h1>",
            (
                f'<p class="muted">报告 ID {html_lib.escape(self.report_id)} · 生成时点 '
                f"{html_lib.escape(self.generated_at.isoformat())} · "
                f'<strong>数据时点 {self.data_as_of.isoformat()}</strong> · '
                f"账本 {html_lib.escape(self.book_name)}（{html_lib.escape(self.base_currency)}）</p>"
            ),
            f'<div class="banner">{html_lib.escape(self.alpha_statement)}</div>',
            f"<h2>一、净值与收益（数据时点 {self.data_as_of.isoformat()}）</h2>",
            "<table><tr><th>项目</th><th>取值</th><th>说明</th></tr>",
            (
                f"<tr><td>期末净资产</td>"
                f"<td>{html_lib.escape(_money(self.nav.end_value, self.nav.currency))}</td>"
                f"<td>估值时点</td></tr>"
            ),
            (
                f"<tr><td>季初净资产</td>"
                f"<td>{html_lib.escape(_money(self.nav.start_value, self.nav.currency))}</td>"
                f"<td>净值序列</td></tr>"
            ),
            (
                f"<tr><td>季度收益（净值口径）</td><td>{_pct(self.nav.period_return, sign=True)}</td>"
                f"<td>无季初净值则不可用</td></tr>"
            ),
        ]
        if self.nav.window_start is not None and self.nav.window_end is not None:
            parts.append(
                f"<tr><td>绩效窗口</td><td>{self.nav.window_start.isoformat()} → "
                f"{self.nav.window_end.isoformat()}</td><td>组合 {_pct(self.nav.window_return, sign=True)} / "
                f"基准 {_pct(self.nav.benchmark_return, sign=True)} / 超额 "
                f"{_pct(self.nav.excess_return, sign=True)}（覆盖度 {_pct(self.nav.coverage)}）</td></tr>"
            )
        parts.append("</table>")
        if self.nav.note:
            parts.append(f'<p class="muted">{html_lib.escape(self.nav.note)}</p>')
        parts.append("<h2>二、归因（算术贡献，非 Brinson）</h2>")
        if self.attribution:
            parts.append("<table><tr><th>持仓/桶</th><th>权重</th><th>区间收益</th><th>贡献</th></tr>")
            for row in self.attribution:
                parts.append(
                    f"<tr><td>{html_lib.escape(row.label)}</td><td>{_pct(row.weight)}</td>"
                    f"<td>{_pct(row.return_value, sign=True)}</td>"
                    f"<td>{_pct(row.contribution, sign=True)}</td></tr>"
                )
            parts.append("</table><p class='muted'>贡献 = 权重 × 区间收益求和；不区分行业/风格/选股，不构成 alpha 证据。</p>")
        else:
            parts.append("<p>绩效复核不可用：没有归因数据，不估算。</p>")
        parts.append("<h2>三、决策记录</h2>")
        if self.decisions:
            parts.append("<table><tr><th>决策</th><th>状态</th><th>建议</th><th>预测/复盘</th></tr>")
            for decision in self.decisions:
                verdict = (
                    f"；复盘 {'、'.join(decision.outcome_verdicts)}" if decision.outcome_verdicts else ""
                )
                parts.append(
                    f"<tr><td>{html_lib.escape(decision.decision_id)} · "
                    f"{html_lib.escape(decision.title)}</td>"
                    f"<td>{html_lib.escape(decision.status)}</td>"
                    f"<td>{html_lib.escape(decision.recommendation)}{html_lib.escape(verdict)}</td>"
                    f"<td>{decision.forecasts} / {decision.outcomes}</td></tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p>无决策记录或 memory 快照不可用。</p>")
        parts.append("<h2>四、风险</h2>")
        if self.risks:
            parts.append("<table><tr><th>级别</th><th>检查项</th><th>说明</th><th>数据时点</th></tr>")
            for risk in self.risks:
                parts.append(
                    f"<tr><td>{html_lib.escape(risk.severity)}</td><td>{html_lib.escape(risk.code)}</td>"
                    f"<td>{html_lib.escape(risk.message)}</td><td>{risk.data_as_of.isoformat()}</td></tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p>风险检查不可用；不写「无风险」。</p>")
        parts.append("<h2>五、目标进度</h2>")
        if self.goals:
            parts.append("<table><tr><th>目标</th><th>进度</th><th>还差</th><th>目标日</th><th>计划</th></tr>")
            for goal in self.goals:
                on_track = "未评估" if goal.on_track is None else ("按计划" if goal.on_track else "落后于计划")
                parts.append(
                    f"<tr><td>{html_lib.escape(goal.name)}</td><td>{_pct(goal.progress)}</td>"
                    f"<td>{html_lib.escape(_money(goal.remaining, goal.currency))}</td>"
                    f"<td>{goal.target_date.isoformat()}</td><td>{on_track}</td></tr>"
                )
            parts.append("</table>")
        else:
            parts.append("<p>未提供目标快照。</p>")
        parts.append("<h2>六、预测台账（可评分、可复盘）</h2>")
        parts.append(_ledger_html(self.ledger))
        parts.append("<h2>七、事实清单（每个数字带来源与数据时点）</h2>")
        parts.append(_entries_html(self.facts))
        parts.append("<h2>八、推断清单（与事实分列，禁止当作事实引用）</h2>")
        parts.append(_entries_html(self.inferences))
        parts.append("<h2>数据来源</h2><ul>")
        for source in _sources(self):
            parts.append(f"<li>{html_lib.escape(source)}</li>")
        parts.append("</ul>")
        if self.notes:
            parts.append("<h2>备注</h2><ul>")
            for note in self.notes:
                parts.append(f"<li>{html_lib.escape(note)}</li>")
            parts.append("</ul>")
        parts.append(f"<h2>免责声明</h2><p>{html_lib.escape(self.disclaimer)}</p>")
        parts.append("</body></html>")
        return "\n".join(parts)


def _markdown_entries(entries: tuple[ReportEntry, ...]) -> list[str]:
    if not entries:
        return ["（无）"]
    lines = ["| 编号 | 内容 | 取值 | 来源 | 数据时点 |", "| --- | --- | --- | --- | --- |"]
    for item in entries:
        lines.append(
            f"| {_cell(item.entry_id)} | {_cell(item.label)} | {_cell(item.value)} | "
            f"{_cell(item.source)} | {item.data_as_of.isoformat()} |"
        )
    return lines


def _entries_html(entries: tuple[ReportEntry, ...]) -> str:
    if not entries:
        return "<p>（无）</p>"
    rows = ["<table><tr><th>编号</th><th>内容</th><th>取值</th><th>来源</th><th>数据时点</th></tr>"]
    for item in entries:
        rows.append(
            f"<tr><td>{html_lib.escape(item.entry_id)}</td><td>{html_lib.escape(item.label)}</td>"
            f"<td>{html_lib.escape(item.value)}</td><td>{html_lib.escape(item.source)}</td>"
            f"<td>{item.data_as_of.isoformat()}</td></tr>"
        )
    rows.append("</table>")
    return "\n".join(rows)


def _ledger_html(ledger: ForecastLedger) -> str:
    if not ledger.entries:
        return "<p>（暂无预测记录）</p>"
    summary = ledger.summary()
    rows = [
        "<table><tr><th>预测</th><th>决策</th><th>置信度</th><th>结果</th><th>误差</th><th>Brier</th><th>复盘</th></tr>"
    ]
    for item in ledger.entries:
        if item.status == ForecastStatus.HIT.value:
            result = "命中"
        elif item.status == ForecastStatus.MISS.value:
            result = "未中"
        elif item.status == ForecastStatus.VOID.value:
            result = "作废"
        else:
            result = "未结算"
        rows.append(
            f"<tr><td>{html_lib.escape(item.statement)}</td><td>{html_lib.escape(item.decision_id)}</td>"
            f"<td>{item.probability:.0%}</td><td>{result}</td>"
            f"<td>{'—' if item.error is None else f'{item.error:+.3f}'}</td>"
            f"<td>{'—' if item.brier is None else f'{item.brier:.3f}'}</td>"
            f"<td>{html_lib.escape(item.resolution or '未结算')}</td></tr>"
        )
    rows.append("</table>")
    brier = "—" if summary["brier_score"] is None else f"{summary['brier_score']:.3f}"
    hit = "—" if summary["hit_rate"] is None else f"{summary['hit_rate']:.1%}"
    rows.append(
        f"<p class='muted'>校准：已结算 {summary['scored']} 条，Brier {brier}，命中率 {hit}；"
        f"未结算 {summary['open']} 条。样本量小，评分只用于自我校验。</p>"
    )
    return "\n".join(rows)


def _sources(report: QuarterlyReport) -> tuple[str, ...]:
    seen: list[str] = []
    for item in report.facts + report.inferences:
        if item.source not in seen:
            seen.append(item.source)
    return tuple(seen)


# ---------------------------------------------------------------------------
# 构建入口
# ---------------------------------------------------------------------------


def build_quarterly_report(
    context: Any,
    *,
    quarter: Quarter | None = None,
    briefing: TodayBriefing | None = None,
    portfolio: PortfolioReview | None = None,
    memory: MemorySnapshot | None = None,
    nav_series: Sequence[NavPoint | tuple[date, float]] = (),
    generated_at: datetime | None = None,
) -> QuarterlyReport:
    """从 AdvisorContext + 可选快照构建季度报告。

    ``briefing``/``portfolio``/``memory`` 为 ``None`` 时对应章节写「不可用」，
    绝不用默认值填充收益、决策或预测。
    """

    data_as_of = _day(context.as_of, "context.as_of")
    quarter = quarter or Quarter.from_date(data_as_of)
    if data_as_of < quarter.start:
        raise ReportError(f"数据时点 {data_as_of} 早于 {quarter.code} 起点")
    nav_points = _normalize_nav(nav_series)
    if nav_points and nav_points[-1].day > data_as_of:
        raise ReportError("nav_series 含晚于数据时点的净值，拒绝未来数据")
    nav, nav_facts = _nav_facts(context, briefing, portfolio, nav_points, quarter, data_as_of)
    attribution, attribution_facts = _attribution(portfolio, data_as_of)
    decisions, decision_facts = _decisions(memory, data_as_of)
    risks, risk_facts = _risks(briefing, data_as_of)
    goals, goal_facts = _goals(briefing, data_as_of)
    ledger = ForecastLedger.from_memory(memory, data_as_of=data_as_of)
    facts = nav_facts + attribution_facts + decision_facts + risk_facts + goal_facts + _ledger_facts(ledger, data_as_of)
    inferences = _inferences(nav, attribution, ledger, goals, data_as_of)

    notes: list[str] = []
    if quarter.end > data_as_of:
        notes.append(f"{quarter.code} 尚未结束：报告只覆盖截至 {data_as_of.isoformat()} 的数据，不是完整季报。")
    if quarter.end < data_as_of:
        notes.append(f"报告在 {quarter.code} 结束后补出：数据时点 {data_as_of.isoformat()}。")
    if briefing is None:
        notes.append("未提供 Today 简报：风险与目标章节不可用。")
    if portfolio is None:
        notes.append("未提供 Portfolio 复核：归因与绩效窗口不可用。")
    if memory is None:
        notes.append("未加载 memory 快照：决策与预测台账为空。")
    if not nav_points:
        notes.append("未提供净值序列：季度收益不可用，只展示估值时点净资产。")

    return QuarterlyReport(
        schema_version=SCHEMA_VERSION,
        workspace=WORKSPACE,
        report_id=f"report-{quarter.code}",
        quarter=quarter,
        book_name=context.portfolio.book_name,
        base_currency=context.portfolio.base_currency,
        generated_at=generated_at or datetime.now(UTC),
        data_as_of=data_as_of,
        source=context.source or "advisor",
        nav=nav,
        attribution=attribution,
        decisions=decisions,
        risks=risks,
        goals=goals,
        facts=tuple(facts),
        inferences=inferences,
        ledger=ledger,
        nav_series=nav_points,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# 导出：HTML / PDF / PNG
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportExport:
    report_id: str
    data_as_of: date
    generated_at: datetime
    base_name: str
    files: dict[str, str]
    digests: dict[str, str]
    warnings: tuple[str, ...] = ()
    png_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "data_as_of": self.data_as_of.isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "base_name": self.base_name,
            "files": dict(self.files),
            "digests": dict(self.digests),
            "warnings": list(self.warnings),
            "png_error": self.png_error,
        }


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _chart_spec(report: QuarterlyReport) -> dict[str, Any] | None:
    title = f"{report.quarter.label} 净值（alpha 未证明）"
    in_quarter = [
        point for point in report.nav_series if report.quarter.start <= point.day <= report.quarter.end
    ]
    if in_quarter:
        rows = [{"trade_date": p.day.isoformat(), "nav": p.value} for p in in_quarter]
        return {
            "version": 1,
            "kind": "line",
            "title": title,
            "data": {
                "source": "inline",
                "rows": rows,
                "fields": ["trade_date", "nav"],
                "period": "day",
                "range": "3mo",
                "adj": "none",
                "time_semantics": "trade_date",
            },
            "encode": {"x": "trade_date", "y": "nav"},
            "transforms": [],
            "layers": [],
            "theme": "light",
            "annotations": [],
            "meta": {"data_as_of": report.data_as_of.isoformat(), "report_id": report.report_id},
        }
    if report.goals:
        rows = [{"goal": g.name, "progress": round(g.progress * 100, 2)} for g in report.goals]
        return {
            "version": 1,
            "kind": "bar",
            "title": f"{report.quarter.label} 目标进度（%）（alpha 未证明）",
            "data": {
                "source": "inline",
                "rows": rows,
                "fields": ["goal", "progress"],
                "period": "day",
                "range": "1y",
                "adj": "none",
                "time_semantics": "none",
            },
            "encode": {"x": "goal", "y": "progress"},
            "transforms": [],
            "layers": [],
            "theme": "light",
            "annotations": [],
            "meta": {"data_as_of": report.data_as_of.isoformat(), "report_id": report.report_id},
        }
    return None


def _render_png(report: QuarterlyReport, mode: str) -> tuple[bytes | None, str | None]:
    spec = _chart_spec(report)
    if spec is None:
        return None, "报告既无净值序列也无目标进度，没有可绘制的数据"
    from astock.agent import chart_render

    try:
        rendered = chart_render.render_figure(
            spec,
            data_as_of=report.data_as_of.isoformat(),
            export_png=True,
            png_mode=mode,
        )
    except Exception as exc:  # 渲染库异常统一转成报告导出错误
        if mode == "require":
            raise ReportExportError(f"PNG 导出失败（png_mode=require）：{exc}") from exc
        return None, f"{type(exc).__name__}: {exc}"
    if rendered.png_bytes:
        return bytes(rendered.png_bytes), None
    reasons = [w for w in rendered.warnings if "PNG" in w or "png" in w or "kaleido" in w.lower()]
    return None, "；".join(reasons) or "PNG 导出未返回字节"


def export_report(
    report: QuarterlyReport,
    out_dir: str | Path,
    *,
    formats: Sequence[str] = REPORT_FORMATS,
    png_mode: str = "auto",
    include_manifest: bool = True,
) -> ReportExport:
    """导出报告；文件名带数据时点，返回每个文件与摘要。"""

    formats_clean = tuple(dict.fromkeys(str(item).strip().lower() for item in formats if str(item).strip()))
    if not formats_clean:
        raise ReportExportError("至少选择一种导出格式")
    unknown = [item for item in formats_clean if item not in REPORT_FORMATS]
    if unknown:
        raise ReportExportError(f"未知导出格式：{unknown}")
    mode = str(png_mode).strip().lower()
    if mode not in PNG_MODES:
        raise ReportExportError(f"png_mode 必须是 {PNG_MODES} 之一")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if (
        _REPORT_ID_RE.fullmatch(report.report_id) is None
        or Path(report.report_id).name != report.report_id
    ):
        raise ReportExportError(f"report_id 非法，拒绝导出：{report.report_id!r}")
    base_name = f"{report.report_id}-asof-{report.data_as_of.isoformat()}"
    files: dict[str, str] = {}
    digests: dict[str, str] = {}
    warnings: list[str] = []
    png_error: str | None = None

    if "html" in formats_clean:
        path = out / f"{base_name}.html"
        digests["html"] = _write(path, report.to_html().encode("utf-8"))
        files["html"] = str(path)
    if "pdf" in formats_clean:
        path = out / f"{base_name}.pdf"
        digests["pdf"] = _write(path, _build_pdf(report))
        files["pdf"] = str(path)
    if "png" in formats_clean:
        if mode == "off":
            warnings.append("png_mode=off：按要求跳过 PNG 导出")
        else:
            data, reason = _render_png(report, mode)
            if data:
                path = out / f"{base_name}.png"
                digests["png"] = _write(path, data)
                files["png"] = str(path)
            elif mode == "require":
                raise ReportExportError(f"PNG 导出失败（png_mode=require）：{reason}")
            else:
                png_error = reason
                warnings.append(f"PNG 未生成：{reason}")
    if include_manifest:
        path = out / f"{base_name}.json"
        payload = report.to_dict()
        payload["export"] = {
            "files": {key: Path(value).name for key, value in files.items()},
            "digests": digests,
            "warnings": warnings,
            "png_error": png_error,
        }
        digests["json"] = _write(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
        )
        files["json"] = str(path)

    return ReportExport(
        report_id=report.report_id,
        data_as_of=report.data_as_of,
        generated_at=report.generated_at,
        base_name=base_name,
        files=files,
        digests=digests,
        warnings=tuple(warnings),
        png_error=png_error,
    )


# -- 手写 PDF（Type0 / STSong-Light / UniGB-UCS2-H；不依赖 reportlab） --------

_PDF_PAGE_W = 595
_PDF_PAGE_H = 842
_PDF_MARGIN = 40
_PDF_LEADING = 13.5
_PDF_TOP = 790
_PDF_BOTTOM = 52


def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def _wrap_pdf(text: str, limit: int = 58) -> list[str]:
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    for ch in text:
        if _display_width(current + ch) > limit:
            lines.append(current)
            current = ch
        else:
            current += ch
    if current:
        lines.append(current)
    return lines


def _pdf_hex(text: str) -> str:
    units = "".join(ch if ord(ch) <= 0xFFFF else "?" for ch in text)
    return "<" + units.encode("utf-16-be").hex().upper() + ">"


def _pdf_text(lines: Iterable[str], *, size: float, x: float, y: float, leading: float) -> bytes:
    out = [b"BT", f"/F1 {size:g} Tf".encode("ascii"), f"1 0 0 1 {x:g} {y:g} Tm".encode("ascii")]
    for index, line in enumerate(lines):
        if index:
            out.append(f"0 -{leading:g} Td".encode("ascii"))
        out.append(f"{_pdf_hex(line)} Tj".encode("ascii"))
    out.append(b"ET")
    return b"\n".join(out)


def _pdf_lines(report: QuarterlyReport) -> list[str]:
    text = report.to_markdown()
    lines: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"^#{1,6}\s*", "", raw)
        line = line.replace("**", "").replace("`", "")
        if line.startswith("- "):
            line = "· " + line[2:]
        if line.startswith("> "):
            line = "｜ " + line[2:]
        lines.append(line)
    return lines


def _build_pdf(report: QuarterlyReport) -> bytes:
    """最小 PDF：单字体、按行排版、页脚常驻数据时点与 alpha 声明。"""

    pages: list[list[str]] = []
    page: list[str] = []
    y: float = _PDF_TOP
    for line in _pdf_lines(report):
        for chunk in _wrap_pdf(line):
            if y < _PDF_BOTTOM:
                pages.append(page)
                page = []
                y = _PDF_TOP
            page.append(chunk)
            y -= _PDF_LEADING
    if page or not pages:
        pages.append(page)

    footer = f"{report.report_id} · 数据时点 {report.data_as_of.isoformat()} · alpha 未证明 · 不构成投资建议"
    content_streams: list[bytes] = []
    for lines in pages:
        body = _pdf_text(lines, size=10, x=_PDF_MARGIN, y=_PDF_TOP, leading=_PDF_LEADING)
        foot = _pdf_text([footer], size=7.5, x=_PDF_MARGIN, y=28, leading=10)
        content_streams.append(body + b"\n" + foot)

    font_obj = (
        b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
        b"/DescendantFonts [4 0 R] >>"
    )
    cid_obj = (
        b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> "
        b"/FontDescriptor 5 0 R /DW 1000 >>"
    )
    descriptor_obj = (
        b"<< /Type /FontDescriptor /FontName /STSong-Light /Flags 4 "
        b"/FontBBox [-25 -254 1000 880] /ItalicAngle 0 /Ascent 880 /Descent -120 "
        b"/CapHeight 880 /StemV 93 >>"
    )

    # 对象编号：1 Catalog / 2 Pages / 3 Font / 4 CIDFont / 5 Descriptor，
    # 之后每页一对：6+2i = 内容流，7+2i = 页对象。
    objects: list[bytes] = [b"", b"", font_obj, cid_obj, descriptor_obj]
    page_ids: list[int] = []
    for index, stream in enumerate(content_streams):
        content_id = 6 + 2 * index
        page_id = 7 + 2 * index
        page_ids.append(page_id)
        objects.append(
            b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream"
        )
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PDF_PAGE_W} {_PDF_PAGE_H}] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode("ascii")
        )
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xE2\xE3\xCF\xD3\n")
    offsets: list[int] = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


__all__ = [
    "ALPHA_STATEMENT",
    "DISCLAIMER",
    "FACT",
    "INFERENCE",
    "PNG_MODES",
    "REPORT_FORMATS",
    "AttributionRow",
    "DecisionSummary",
    "ForecastLedger",
    "GoalRow",
    "NavBlock",
    "NavPoint",
    "Quarter",
    "QuarterlyReport",
    "ReportEntry",
    "ReportError",
    "ReportExport",
    "ReportExportError",
    "RiskRow",
    "ScoredForecast",
    "build_quarterly_report",
    "export_report",
    "score_forecast",
    "score_forecasts",
]
