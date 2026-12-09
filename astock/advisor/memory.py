"""决策记忆：决策日志、结果复盘与预测台账（plan-20261207-005 / ADR-019）。

Memory 不是第二个数据库，而是 ledger 上的只读视图：

* 用户确认 Decision Brief 后，brief、方案与预测由 :func:`astock.advisor.decision.confirm_decision`
  写入 ledger；
* 本模块负责追加“结果复盘”（:func:`record_outcome`）与“预测结算”（:func:`resolve_forecast`），
  并把决策日志 / 结果 / 预测台账聚合成 :class:`MemorySnapshot`；
* 预测校准使用 Brier score 与命中率，只统计已结算且未作废的预测。

这里同样没有下单接口；所有记录都是事后审计，不触发任何交易。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from math import isfinite
from typing import Any

from astock import ledger


class MemoryError(ValueError):
    """决策记忆写入或查询不合法。"""


class OutcomeVerdict(StrEnum):
    AS_EXPECTED = "as_expected"
    MIXED = "mixed"
    AGAINST = "against"


class ForecastStatus(StrEnum):
    OPEN = "open"
    HIT = "hit"
    MISS = "miss"
    VOID = "void"


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoryError(f"{label} 不能为空")
    return value.strip()


def _num(value: Any, label: str, *, low: float = -1.0) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)):
        raise MemoryError(f"{label} 必须是有限数字：{value!r}")
    number = float(value)
    if number < low:
        raise MemoryError(f"{label} 不能小于 {low}：{value!r}")
    return number


def _probability(value: Any, label: str) -> float:
    number = _num(value, label, low=0.0)
    if number > 1.0:
        raise MemoryError(f"{label} 不能大于 1：{value!r}")
    return number


def _day(value: Any, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise MemoryError(f"{label} 必须是 date：{value!r}")
    return value


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise MemoryError(f"时间戳必须是 datetime：{value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise MemoryError("时间戳必须带时区")
    return value.astimezone(UTC)


def _enum[E: StrEnum](value: Any, enum_type: type[E], label: str) -> E:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(str(item.value) for item in enum_type)
        raise MemoryError(f"{label} 必须是 {allowed} 之一：{value!r}") from exc


def _pct(value: float) -> str:
    return f"{value:.2%}"


@dataclass(frozen=True)
class OutcomeReview:
    """一次事后复盘：结果、归因与教训。"""

    outcome_id: str
    decision_id: str
    as_of: date
    verdict: OutcomeVerdict
    realized_return: float
    benchmark_return: float
    excess_return: float
    attribution: str
    lessons: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "outcome_id", _text(self.outcome_id, "outcome_id"))
        object.__setattr__(self, "decision_id", _text(self.decision_id, "decision_id"))
        object.__setattr__(self, "as_of", _day(self.as_of, "复盘日期"))
        object.__setattr__(self, "verdict", _enum(self.verdict, OutcomeVerdict, "复盘结论"))
        realized = _num(self.realized_return, "实现收益")
        benchmark = _num(self.benchmark_return, "基准收益")
        excess = _num(self.excess_return, "超额收益")
        if abs((realized - benchmark) - excess) > 1e-9:
            raise MemoryError("超额收益必须等于实现收益减基准收益")
        object.__setattr__(self, "realized_return", realized)
        object.__setattr__(self, "benchmark_return", benchmark)
        object.__setattr__(self, "excess_return", excess)
        object.__setattr__(self, "attribution", _text(self.attribution, "归因"))
        object.__setattr__(self, "lessons", _text(self.lessons, "教训"))
        object.__setattr__(self, "created_at", _utc(self.created_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome_id": self.outcome_id,
            "decision_id": self.decision_id,
            "as_of": self.as_of.isoformat(),
            "verdict": self.verdict.value,
            "realized_return": self.realized_return,
            "benchmark_return": self.benchmark_return,
            "excess_return": self.excess_return,
            "attribution": self.attribution,
            "lessons": self.lessons,
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> OutcomeReview:
        return cls(
            outcome_id=str(row["outcome_id"]),
            decision_id=str(row["decision_id"]),
            as_of=date.fromisoformat(str(row["as_of"])),
            verdict=row["verdict"],
            realized_return=row["realized_return"],
            benchmark_return=row["benchmark_return"],
            excess_return=row["excess_return"],
            attribution=str(row["attribution"]),
            lessons=str(row["lessons"]),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )


@dataclass(frozen=True)
class ForecastRecord:
    """预测台账中的一条记录。"""

    forecast_id: str
    decision_id: str
    statement: str
    probability: float
    due_date: date
    status: ForecastStatus
    resolution: str = ""
    resolved_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "forecast_id", _text(self.forecast_id, "forecast_id"))
        object.__setattr__(self, "decision_id", _text(self.decision_id, "decision_id"))
        object.__setattr__(self, "statement", _text(self.statement, "预测陈述"))
        object.__setattr__(self, "probability", _probability(self.probability, "预测概率"))
        object.__setattr__(self, "due_date", _day(self.due_date, "预测截止日"))
        object.__setattr__(self, "status", _enum(self.status, ForecastStatus, "预测状态"))
        object.__setattr__(self, "resolution", str(self.resolution or "").strip())
        resolved_at = None if self.resolved_at is None else _utc(self.resolved_at)
        object.__setattr__(self, "resolved_at", resolved_at)
        object.__setattr__(self, "created_at", _utc(self.created_at))
        if self.status is ForecastStatus.OPEN and resolved_at is not None:
            raise MemoryError("未结算预测不能有 resolved_at")
        if self.status in {ForecastStatus.HIT, ForecastStatus.MISS} and not self.resolution:
            raise MemoryError("命中/未中预测必须写结算依据")

    def to_dict(self) -> dict[str, Any]:
        return {
            "forecast_id": self.forecast_id,
            "decision_id": self.decision_id,
            "statement": self.statement,
            "probability": self.probability,
            "due_date": self.due_date.isoformat(),
            "status": self.status.value,
            "resolution": self.resolution,
            "resolved_at": None if self.resolved_at is None else self.resolved_at.isoformat(),
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> ForecastRecord:
        resolved = row.get("resolved_at")
        return cls(
            forecast_id=str(row["forecast_id"]),
            decision_id=str(row["decision_id"]),
            statement=str(row["statement"]),
            probability=row["probability"],
            due_date=date.fromisoformat(str(row["due_date"])),
            status=row["status"],
            resolution=str(row.get("resolution", "")),
            resolved_at=None if resolved is None else datetime.fromisoformat(str(resolved)),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )


@dataclass(frozen=True)
class DecisionLogEntry:
    """决策日志的一行，带方案与关联记录摘要。"""

    decision_id: str
    title: str
    question: str
    status: str
    as_of: date
    data_as_of: str
    horizon: str
    recommendation: str
    confirmed_by: str
    confirmed_at: str
    options: tuple[dict[str, Any], ...] = ()
    forecasts: tuple[ForecastRecord, ...] = ()
    outcomes: tuple[OutcomeReview, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "title": self.title,
            "question": self.question,
            "status": self.status,
            "as_of": self.as_of.isoformat(),
            "data_as_of": self.data_as_of,
            "horizon": self.horizon,
            "recommendation": self.recommendation,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
            "options": list(self.options),
            "forecasts": [item.to_dict() for item in self.forecasts],
            "outcomes": [item.to_dict() for item in self.outcomes],
        }


@dataclass(frozen=True)
class Calibration:
    """预测校准；Brier score 越低越好，仅统计已结算且未作废的预测。"""

    resolved: int
    hits: int
    misses: int
    voids: int
    open: int
    brier_score: float | None
    hit_rate: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolved": self.resolved,
            "hits": self.hits,
            "misses": self.misses,
            "voids": self.voids,
            "open": self.open,
            "brier_score": self.brier_score,
            "hit_rate": self.hit_rate,
        }


@dataclass(frozen=True)
class MemorySnapshot:
    """Memory 工作区的只读快照。"""

    decisions: tuple[DecisionLogEntry, ...]
    outcomes: tuple[OutcomeReview, ...]
    forecasts: tuple[ForecastRecord, ...]
    calibration: Calibration
    generated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def lessons(self) -> tuple[str, ...]:
        return tuple(item.lessons for item in self.outcomes if item.lessons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at.isoformat(),
            "decisions": [item.to_dict() for item in self.decisions],
            "outcomes": [item.to_dict() for item in self.outcomes],
            "forecasts": [item.to_dict() for item in self.forecasts],
            "calibration": self.calibration.to_dict(),
            "lessons": list(self.lessons),
        }

    def to_markdown(self) -> str:
        lines = [
            "# Decision Memory",
            "> 只读视图：内容来自 SQLite ledger；系统不自动下单，决策权归用户。",
            "",
            "## 1. 决策日志",
        ]
        if self.decisions:
            lines.append("| 决策 | 日期 | 状态 | 建议 | 确认人 | 方案 | 预测 | 复盘 |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
            for decision in self.decisions:
                lines.append(
                    f"| {decision.title}（`{decision.decision_id}`） | {decision.as_of.isoformat()} | "
                    f"{decision.status} | {decision.recommendation} | {decision.confirmed_by or '—'} | "
                    f"{len(decision.options)} | {len(decision.forecasts)} | {len(decision.outcomes)} |"
                )
        else:
            lines.append("（暂无决策）")

        lines.extend(["", "## 2. 结果复盘"])
        if self.outcomes:
            for review in self.outcomes:
                lines.append(
                    f"### {review.decision_id} · {review.as_of.isoformat()} · {review.verdict.value}"
                )
                lines.append(
                    f"- 实现收益 {_pct(review.realized_return)}，基准 {_pct(review.benchmark_return)}，"
                    f"超额 {_pct(review.excess_return)}"
                )
                lines.append(f"- 归因：{review.attribution}")
                lines.append(f"- 教训：{review.lessons}")
        else:
            lines.append("（暂无复盘）")

        lines.extend(["", "## 3. 预测台账"])
        if self.forecasts:
            lines.append("| 预测 | 决策 | 概率 | 截止 | 状态 | 结算 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for forecast in self.forecasts:
                lines.append(
                    f"| {forecast.statement}（`{forecast.forecast_id}`） | {forecast.decision_id} | "
                    f"{_pct(forecast.probability)} | {forecast.due_date.isoformat()} | "
                    f"{forecast.status.value} | {forecast.resolution or '—'} |"
                )
        else:
            lines.append("（暂无预测）")

        cal = self.calibration
        lines.extend(["", "## 4. 校准"])
        lines.append(
            f"- 已结算 {cal.resolved}（命中 {cal.hits} / 未中 {cal.misses} / 作废 {cal.voids}），"
            f"未结算 {cal.open}"
        )
        lines.append(
            "- 命中率：" + ("—" if cal.hit_rate is None else _pct(cal.hit_rate))
        )
        lines.append(
            "- Brier score："
            + ("—" if cal.brier_score is None else f"{cal.brier_score:.4f}（越低越好）")
        )

        lines.extend(["", "## 5. 经验教训"])
        if self.lessons:
            lines.extend(f"- {item}" for item in self.lessons)
        else:
            lines.append("（暂无）")
        return "\n".join(lines)


def forecast_calibration(records: list[ForecastRecord]) -> Calibration:
    """计算命中率与 Brier score；作废与未结算预测不进入分数。"""
    hits = sum(1 for item in records if item.status is ForecastStatus.HIT)
    misses = sum(1 for item in records if item.status is ForecastStatus.MISS)
    voids = sum(1 for item in records if item.status is ForecastStatus.VOID)
    open_count = sum(1 for item in records if item.status is ForecastStatus.OPEN)
    resolved = hits + misses
    brier = None
    if resolved:
        total = 0.0
        for item in records:
            if item.status is ForecastStatus.HIT:
                total += (item.probability - 1.0) ** 2
            elif item.status is ForecastStatus.MISS:
                total += item.probability**2
        brier = total / resolved
    hit_rate = None if not resolved else hits / resolved
    return Calibration(
        resolved=resolved,
        hits=hits,
        misses=misses,
        voids=voids,
        open=open_count,
        brier_score=brier,
        hit_rate=hit_rate,
    )


def record_outcome(
    decision_id: str,
    *,
    as_of: date,
    verdict: OutcomeVerdict | str,
    realized_return: float,
    benchmark_return: float,
    attribution: str,
    lessons: str,
    outcome_id: str | None = None,
    today: date | None = None,
) -> OutcomeReview:
    """为已确认决策追加一次结果复盘，并返回可回读的记录。"""
    detail = ledger.get_decision(decision_id)
    if detail is None:
        raise MemoryError(f"决策不存在：{decision_id!r}")
    if detail["status"] != "confirmed":
        raise MemoryError("只有已确认的决策可以做结果复盘")
    review_day = _day(as_of, "复盘日期")
    decision_day = date.fromisoformat(str(detail["as_of"]))
    if review_day < decision_day:
        raise MemoryError("复盘日期不能早于决策日")
    if review_day > (today or date.today()):
        raise MemoryError("复盘日期不能晚于今天")
    verdict_enum = _enum(verdict, OutcomeVerdict, "复盘结论")
    realized = _num(realized_return, "实现收益")
    benchmark = _num(benchmark_return, "基准收益")
    stamp = datetime.now(UTC)
    payload = {
        "decision_id": decision_id,
        "as_of": review_day.isoformat(),
        "verdict": verdict_enum.value,
        "realized_return": realized,
        "benchmark_return": benchmark,
        "excess_return": realized - benchmark,
        "attribution": _text(attribution, "归因"),
        "lessons": _text(lessons, "教训"),
        "created_at": stamp.isoformat(),
    }
    if outcome_id:
        payload["outcome_id"] = _text(outcome_id, "outcome_id")
    saved_id = ledger.save_decision_outcome(payload, today=today)
    return OutcomeReview.from_row({**payload, "outcome_id": saved_id})


def resolve_forecast(
    forecast_id: str,
    *,
    decision_id: str,
    status: ForecastStatus | str,
    resolution: str,
    resolved_at: datetime | None = None,
) -> ForecastRecord:
    """结算一条预测：hit / miss / void；已结算的不能重复结算。"""
    row = ledger.get_decision_forecast(forecast_id, decision_id=decision_id)
    if row is None:
        raise MemoryError(f"预测不存在：{decision_id}/{forecast_id}")
    if row["status"] != ForecastStatus.OPEN.value:
        raise MemoryError(f"预测已结算：{decision_id}/{forecast_id}")
    status_enum = _enum(status, ForecastStatus, "预测结算状态")
    if status_enum is ForecastStatus.OPEN:
        raise MemoryError("结算状态不能是 open")
    text = _text(resolution, "结算依据")
    stamp = _utc(resolved_at or datetime.now(UTC))
    ledger.resolve_decision_forecast(
        forecast_id,
        decision_id=decision_id,
        status=status_enum.value,
        resolution=text,
        resolved_at=stamp.isoformat(),
    )
    return ForecastRecord.from_row(
        {**row, "status": status_enum.value, "resolution": text, "resolved_at": stamp.isoformat()}
    )


def decision_log(limit: int = 50) -> tuple[DecisionLogEntry, ...]:
    """只读决策日志（含方案与关联预测/复盘）。"""
    return memory_snapshot(limit=limit).decisions


def outcome_reviews(limit: int = 200) -> tuple[OutcomeReview, ...]:
    return tuple(OutcomeReview.from_row(row) for row in ledger.list_decision_outcomes(limit=limit))


def forecast_ledger(limit: int = 500) -> tuple[ForecastRecord, ...]:
    return tuple(
        ForecastRecord.from_row(row) for row in ledger.list_decision_forecasts(limit=limit)
    )


def memory_snapshot(limit: int = 50) -> MemorySnapshot:
    """聚合决策日志、结果复盘与预测台账；空库返回空视图而不是报错。"""
    summaries = ledger.list_decisions(limit=limit)
    forecast_rows = ledger.list_decision_forecasts(limit=None)
    outcome_rows = ledger.list_decision_outcomes(limit=None)
    forecasts = [ForecastRecord.from_row(row) for row in forecast_rows]
    outcomes = [OutcomeReview.from_row(row) for row in outcome_rows]
    by_decision_forecasts: dict[str, list[ForecastRecord]] = {}
    for forecast in forecasts:
        by_decision_forecasts.setdefault(forecast.decision_id, []).append(forecast)
    by_decision_outcomes: dict[str, list[OutcomeReview]] = {}
    for review in outcomes:
        by_decision_outcomes.setdefault(review.decision_id, []).append(review)
    decisions = tuple(
        DecisionLogEntry(
            decision_id=str(row["decision_id"]),
            title=str(row["title"]),
            question=str(row["question"]),
            status=str(row["status"]),
            as_of=date.fromisoformat(str(row["as_of"])),
            data_as_of=str(row["data_as_of"]),
            horizon=str(row["horizon"]),
            recommendation=str(row["recommendation"]),
            confirmed_by=str(row["confirmed_by"] or ""),
            confirmed_at=str(row["confirmed_at"] or ""),
            options=tuple(row.get("options", ())),
            forecasts=tuple(by_decision_forecasts.get(str(row["decision_id"]), ())),
            outcomes=tuple(by_decision_outcomes.get(str(row["decision_id"]), ())),
        )
        for row in summaries
    )
    return MemorySnapshot(
        decisions=decisions,
        outcomes=tuple(outcomes),
        forecasts=tuple(forecasts),
        calibration=forecast_calibration(forecasts),
    )


def memory_markdown(snapshot: MemorySnapshot | None = None) -> str:
    return (snapshot or memory_snapshot()).to_markdown()
