"""Decision Room：把研究结论变成可由用户确认、可复盘、不可自动执行的决策。

本模块只产出 Decision Brief 与确认记录，没有任何下单/交易接口：

* 3–5 个方案，且必须包含一个“什么都不做”；
* 每个方案带证据、情景概率、IPS 适配与成本；
* Red Team 必须给出最强反对、失败模式、隐藏假设与反证；
* 建议必须配“认错条件”和可复核的预测台账；
* 只有用户显式确认（``confirm=True`` + ``confirmed_by``）才写 ledger，
  系统永不自动下单，``DecisionRecord.executed`` 恒为 False。

Memory 视图由 :mod:`astock.advisor.memory` 读取同一份 ledger。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from math import isfinite
from typing import Any

from astock import ledger
from astock.advisor.ips import (
    AllocationPolicy,
    InvestmentPolicyStatement,
    PolicyError,
    RestrictionKind,
    SaaBucket,
)
from astock.advisor.model import validate_currency

SCHEMA_VERSION = 1
MIN_OPTIONS = 3
MAX_OPTIONS = 5
TOL = 1e-6

#: Decision Brief 的固定章节；UI 与测试都以它为唯一结构来源。
BRIEF_SECTIONS: tuple[tuple[str, str], ...] = (
    ("question", "问题与约束"),
    ("options", "方案（含什么都不做）"),
    ("red_team", "Red Team"),
    ("recommendation", "建议"),
    ("disconfirming", "认错条件"),
    ("forecasts", "预测台账"),
    ("confirmation", "确认区（决策权归用户）"),
)


class DecisionError(ValueError):
    """Decision Brief 或确认流程不合法。"""


class BriefValidationError(DecisionError):
    """Decision Brief 结构不完整或自相矛盾。"""


class ConfirmationRequired(DecisionError):
    """没有用户显式确认就尝试写 ledger。"""


class DecisionStateError(DecisionError):
    """决策状态不允许当前操作。"""


class DecisionStatus(StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class FitStatus(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class EvidenceKind(StrEnum):
    FACT = "fact"
    ESTIMATE = "estimate"
    ASSUMPTION = "assumption"
    COUNTER = "counter"


class OptionAction(StrEnum):
    DO_NOTHING = "do_nothing"
    BUY = "buy"
    SELL = "sell"
    HOLD = "hold"
    REBALANCE = "rebalance"
    HEDGE = "hedge"
    OTHER = "other"


_FIT_ORDER = {FitStatus.PASS: 0, FitStatus.WARN: 1, FitStatus.FAIL: 2}


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BriefValidationError(f"{label} 不能为空")
    return value.strip()


def _num(
    value: Any,
    label: str,
    *,
    low: float | None = None,
    high: float | None = None,
    positive: bool = False,
) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)):
        raise BriefValidationError(f"{label} 必须是有限数字：{value!r}")
    number = float(value)
    if positive and number <= 0:
        raise BriefValidationError(f"{label} 必须大于 0：{value!r}")
    if low is not None and number < low - TOL:
        raise BriefValidationError(f"{label} 不能小于 {low}：{value!r}")
    if high is not None and number > high + TOL:
        raise BriefValidationError(f"{label} 不能大于 {high}：{value!r}")
    return number


def _probability(value: Any, label: str) -> float:
    return _num(value, label, low=0.0, high=1.0)


def _day(value: Any, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise BriefValidationError(f"{label} 必须是 date：{value!r}")
    return value


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise BriefValidationError(f"时间戳必须是 datetime：{value!r}")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso_text(value: Any, label: str) -> str:
    text = _text(value, label)
    try:
        datetime.fromisoformat(text)
    except ValueError as exc:
        raise BriefValidationError(f"{label} 必须是 ISO 时间：{text!r}") from exc
    return text


def _enum[E: StrEnum](value: Any, enum_type: type[E], label: str) -> E:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(str(item.value) for item in enum_type)
        raise BriefValidationError(f"{label} 必须是 {allowed} 之一：{value!r}") from exc


def _pct(value: float) -> str:
    return f"{value:.1%}"


def _bps(value: float) -> str:
    return f"{value:g} bps"


@dataclass(frozen=True)
class EvidenceRef:
    """一条可追溯证据；``kind=counter`` 表示反证。"""

    evidence_id: str
    title: str
    kind: EvidenceKind
    source: str
    as_of: str
    url: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_id", _text(self.evidence_id, "evidence_id"))
        object.__setattr__(self, "title", _text(self.title, "证据标题"))
        object.__setattr__(self, "kind", _enum(self.kind, EvidenceKind, "证据 kind"))
        object.__setattr__(self, "source", _text(self.source, "证据来源"))
        object.__setattr__(self, "as_of", _iso_text(self.as_of, "证据 as_of"))
        object.__setattr__(self, "url", str(self.url or "").strip())
        object.__setattr__(self, "note", str(self.note or "").strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "title": self.title,
            "kind": self.kind.value,
            "source": self.source,
            "as_of": self.as_of,
            "url": self.url,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> EvidenceRef:
        return cls(
            evidence_id=str(payload["evidence_id"]),
            title=str(payload["title"]),
            kind=payload["kind"],
            source=str(payload["source"]),
            as_of=str(payload["as_of"]),
            url=str(payload.get("url", "")),
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class Scenario:
    """方案下的一个情景：概率 × 描述 × 预期收益。"""

    scenario_id: str
    name: str
    probability: float
    description: str
    expected_return: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenario_id", _text(self.scenario_id, "scenario_id"))
        object.__setattr__(self, "name", _text(self.name, "情景名称"))
        object.__setattr__(self, "probability", _probability(self.probability, "情景概率"))
        object.__setattr__(self, "description", _text(self.description, "情景描述"))
        object.__setattr__(
            self,
            "expected_return",
            _num(self.expected_return, "情景预期收益", low=-1.0),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "name": self.name,
            "probability": self.probability,
            "description": self.description,
            "expected_return": self.expected_return,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Scenario:
        return cls(
            scenario_id=str(payload["scenario_id"]),
            name=str(payload["name"]),
            probability=payload["probability"],
            description=str(payload["description"]),
            expected_return=payload["expected_return"],
        )


@dataclass(frozen=True)
class CostEstimate:
    """方案成本，统一以 bps 表达，另给本币绝对金额。"""

    fee_bps: float = 0.0
    tax_bps: float = 0.0
    slippage_bps: float = 0.0
    impact_bps: float = 0.0
    opportunity_bps: float = 0.0
    absolute_amount: float = 0.0
    currency: str = "CNY"
    note: str = ""

    def __post_init__(self) -> None:
        for label in ("fee_bps", "tax_bps", "slippage_bps", "impact_bps", "opportunity_bps"):
            object.__setattr__(self, label, _num(getattr(self, label), label, low=0.0))
        object.__setattr__(
            self,
            "absolute_amount",
            _num(self.absolute_amount, "成本绝对金额", low=0.0),
        )
        object.__setattr__(self, "currency", validate_currency(self.currency))
        object.__setattr__(self, "note", str(self.note or "").strip())

    @property
    def transaction_bps(self) -> float:
        return self.fee_bps + self.tax_bps + self.slippage_bps + self.impact_bps

    @property
    def total_bps(self) -> float:
        return self.transaction_bps + self.opportunity_bps

    def explain(self) -> str:
        parts = [
            f"佣金 {_bps(self.fee_bps)}",
            f"税 {_bps(self.tax_bps)}",
            f"滑点 {_bps(self.slippage_bps)}",
            f"冲击 {_bps(self.impact_bps)}",
            f"机会成本 {_bps(self.opportunity_bps)}",
        ]
        return f"合计 {_bps(self.total_bps)}（" + "，".join(parts) + f"），金额 {self.absolute_amount:,.2f} {self.currency}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fee_bps": self.fee_bps,
            "tax_bps": self.tax_bps,
            "slippage_bps": self.slippage_bps,
            "impact_bps": self.impact_bps,
            "opportunity_bps": self.opportunity_bps,
            "total_bps": self.total_bps,
            "absolute_amount": self.absolute_amount,
            "currency": self.currency,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> CostEstimate:
        return cls(
            fee_bps=payload.get("fee_bps", 0.0),
            tax_bps=payload.get("tax_bps", 0.0),
            slippage_bps=payload.get("slippage_bps", 0.0),
            impact_bps=payload.get("impact_bps", 0.0),
            opportunity_bps=payload.get("opportunity_bps", 0.0),
            absolute_amount=payload.get("absolute_amount", 0.0),
            currency=str(payload.get("currency", "CNY")),
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class IpsFit:
    """方案与 IPS/成本纪律的适配结论。"""

    status: FitStatus
    summary: str
    checks: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", _enum(self.status, FitStatus, "IPS 适配状态"))
        object.__setattr__(self, "summary", _text(self.summary, "IPS 适配摘要"))
        checks = tuple(_text(item, "IPS 适配检查项") for item in self.checks)
        if not checks:
            raise BriefValidationError("IPS 适配至少需要一条检查项")
        object.__setattr__(self, "checks", checks)

    def explain(self) -> str:
        return f"{self.status.value}：{self.summary}（" + "；".join(self.checks) + "）"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "summary": self.summary,
            "checks": list(self.checks),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> IpsFit:
        return cls(
            status=payload["status"],
            summary=str(payload["summary"]),
            checks=tuple(str(item) for item in payload.get("checks", [])),
        )


@dataclass(frozen=True)
class RedTeam:
    """决策的反方审查；没有反证就不允许进入确认区。"""

    strongest_objection: str
    failure_modes: tuple[str, ...]
    hidden_assumptions: tuple[str, ...]
    contrary_evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "strongest_objection",
            _text(self.strongest_objection, "最强反对意见"),
        )
        failure_modes = tuple(_text(item, "失败模式") for item in self.failure_modes)
        if not failure_modes:
            raise BriefValidationError("Red Team 至少需要一条失败模式")
        object.__setattr__(self, "failure_modes", failure_modes)
        assumptions = tuple(_text(item, "隐藏假设") for item in self.hidden_assumptions)
        if not assumptions:
            raise BriefValidationError("Red Team 至少需要一条隐藏假设")
        object.__setattr__(self, "hidden_assumptions", assumptions)
        contrary = tuple(self.contrary_evidence)
        if not contrary:
            raise BriefValidationError("Red Team 至少需要一条反证")
        if any(item.kind is not EvidenceKind.COUNTER for item in contrary):
            raise BriefValidationError("Red Team 反证必须使用 kind=counter 的证据")
        object.__setattr__(self, "contrary_evidence", contrary)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strongest_objection": self.strongest_objection,
            "failure_modes": list(self.failure_modes),
            "hidden_assumptions": list(self.hidden_assumptions),
            "contrary_evidence": [item.to_dict() for item in self.contrary_evidence],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> RedTeam:
        return cls(
            strongest_objection=str(payload["strongest_objection"]),
            failure_modes=tuple(str(item) for item in payload.get("failure_modes", [])),
            hidden_assumptions=tuple(str(item) for item in payload.get("hidden_assumptions", [])),
            contrary_evidence=tuple(
                EvidenceRef.from_dict(item) for item in payload.get("contrary_evidence", [])
            ),
        )


@dataclass(frozen=True)
class DecisionOption:
    """一个候选方案；``action=do_nothing`` 的那一个必须存在。"""

    option_id: str
    title: str
    action: OptionAction
    summary: str
    evidence: tuple[EvidenceRef, ...]
    scenarios: tuple[Scenario, ...]
    cost: CostEstimate
    ips_fit: IpsFit
    pros: tuple[str, ...]
    cons: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "option_id", _text(self.option_id, "option_id"))
        object.__setattr__(self, "title", _text(self.title, "方案标题"))
        object.__setattr__(self, "action", _enum(self.action, OptionAction, "方案动作"))
        object.__setattr__(self, "summary", _text(self.summary, "方案摘要"))
        evidence = tuple(self.evidence)
        if not evidence:
            raise BriefValidationError(f"方案 {self.option_id} 至少需要一条证据")
        if len({item.evidence_id for item in evidence}) != len(evidence):
            raise BriefValidationError(f"方案 {self.option_id} 的证据 id 不能重复")
        object.__setattr__(self, "evidence", evidence)
        scenarios = tuple(self.scenarios)
        if not scenarios:
            raise BriefValidationError(f"方案 {self.option_id} 至少需要一个情景")
        if len({item.scenario_id for item in scenarios}) != len(scenarios):
            raise BriefValidationError(f"方案 {self.option_id} 的情景 id 不能重复")
        total = sum(item.probability for item in scenarios)
        if abs(total - 1.0) > TOL:
            raise BriefValidationError(
                f"方案 {self.option_id} 的情景概率合计必须为 1：{total:.6f}"
            )
        object.__setattr__(self, "scenarios", scenarios)
        if not isinstance(self.cost, CostEstimate):
            raise BriefValidationError("成本必须是 CostEstimate")
        if not isinstance(self.ips_fit, IpsFit):
            raise BriefValidationError("IPS 适配必须是 IpsFit")
        if self.action is OptionAction.DO_NOTHING and self.cost.transaction_bps > TOL:
            raise BriefValidationError("什么都不做方案不得包含交易成本（只允许机会成本）")
        pros = tuple(_text(item, "方案优势") for item in self.pros)
        cons = tuple(_text(item, "方案劣势") for item in self.cons)
        if not pros or not cons:
            raise BriefValidationError(f"方案 {self.option_id} 必须同时给出优势与劣势")
        object.__setattr__(self, "pros", pros)
        object.__setattr__(self, "cons", cons)

    @property
    def is_do_nothing(self) -> bool:
        return self.action is OptionAction.DO_NOTHING

    @property
    def expected_return(self) -> float:
        """概率加权的情景收益，仅用于横向比较，不是收益承诺。"""
        return sum(item.probability * item.expected_return for item in self.scenarios)

    def scenario_probabilities(self) -> dict[str, float]:
        return {item.scenario_id: item.probability for item in self.scenarios}

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_id": self.option_id,
            "title": self.title,
            "action": self.action.value,
            "summary": self.summary,
            "evidence": [item.to_dict() for item in self.evidence],
            "scenarios": [item.to_dict() for item in self.scenarios],
            "cost": self.cost.to_dict(),
            "ips_fit": self.ips_fit.to_dict(),
            "pros": list(self.pros),
            "cons": list(self.cons),
            "expected_return": self.expected_return,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> DecisionOption:
        return cls(
            option_id=str(payload["option_id"]),
            title=str(payload["title"]),
            action=payload["action"],
            summary=str(payload["summary"]),
            evidence=tuple(EvidenceRef.from_dict(item) for item in payload.get("evidence", [])),
            scenarios=tuple(Scenario.from_dict(item) for item in payload.get("scenarios", [])),
            cost=CostEstimate.from_dict(payload.get("cost", {})),
            ips_fit=IpsFit.from_dict(payload["ips_fit"]),
            pros=tuple(str(item) for item in payload.get("pros", [])),
            cons=tuple(str(item) for item in payload.get("cons", [])),
        )


@dataclass(frozen=True)
class Forecast:
    """可复核的预测，确认后进入 Memory 的预测台账。"""

    forecast_id: str
    statement: str
    probability: float
    due_date: date
    resolution_criteria: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "forecast_id", _text(self.forecast_id, "forecast_id"))
        object.__setattr__(self, "statement", _text(self.statement, "预测陈述"))
        object.__setattr__(self, "probability", _probability(self.probability, "预测概率"))
        object.__setattr__(self, "due_date", _day(self.due_date, "预测截止日"))
        object.__setattr__(
            self,
            "resolution_criteria",
            _text(self.resolution_criteria, "预测结算标准"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "forecast_id": self.forecast_id,
            "statement": self.statement,
            "probability": self.probability,
            "due_date": self.due_date.isoformat(),
            "resolution_criteria": self.resolution_criteria,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Forecast:
        return cls(
            forecast_id=str(payload["forecast_id"]),
            statement=str(payload["statement"]),
            probability=payload["probability"],
            due_date=date.fromisoformat(str(payload["due_date"])),
            resolution_criteria=str(payload["resolution_criteria"]),
        )


@dataclass(frozen=True)
class DecisionBrief:
    """固定结构的决策简报；构造即校验，非法结构不能进入确认区。"""

    decision_id: str
    title: str
    question: str
    as_of: date
    data_as_of: str
    horizon: str
    options: tuple[DecisionOption, ...]
    recommendation_id: str
    recommendation_rationale: str
    disconfirming_conditions: tuple[str, ...]
    red_team: RedTeam
    forecasts: tuple[Forecast, ...]
    status: DecisionStatus = DecisionStatus.DRAFT
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    created_by: str = ""
    source_refs: tuple[str, ...] = ()
    no_auto_trade: bool = True
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "decision_id", _text(self.decision_id, "decision_id"))
        object.__setattr__(self, "title", _text(self.title, "决策标题"))
        object.__setattr__(self, "question", _text(self.question, "决策问题"))
        object.__setattr__(self, "as_of", _day(self.as_of, "决策日 as_of"))
        object.__setattr__(self, "data_as_of", _iso_text(self.data_as_of, "data_as_of"))
        object.__setattr__(self, "horizon", _text(self.horizon, "决策期限"))
        if self.schema_version != SCHEMA_VERSION:
            raise BriefValidationError(
                f"Decision Brief schema_version 必须是 {SCHEMA_VERSION}：{self.schema_version!r}"
            )
        options = tuple(self.options)
        if not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
            raise BriefValidationError(
                f"Decision Brief 必须有 {MIN_OPTIONS}–{MAX_OPTIONS} 个方案，当前 {len(options)} 个"
            )
        if len({item.option_id for item in options}) != len(options):
            raise BriefValidationError("方案 option_id 不能重复")
        do_nothing = [item for item in options if item.is_do_nothing]
        if len(do_nothing) != 1:
            raise BriefValidationError("必须且只能有一个“什么都不做”方案")
        object.__setattr__(self, "options", options)
        object.__setattr__(self, "recommendation_id", _text(self.recommendation_id, "建议方案 id"))
        if self.recommendation_id not in {item.option_id for item in options}:
            raise BriefValidationError("建议方案 id 不在候选方案中")
        object.__setattr__(
            self,
            "recommendation_rationale",
            _text(self.recommendation_rationale, "建议理由"),
        )
        if not isinstance(self.red_team, RedTeam):
            raise BriefValidationError("缺少 Red Team")
        conditions = tuple(_text(item, "认错条件") for item in self.disconfirming_conditions)
        if not conditions:
            raise BriefValidationError("至少需要一条认错条件")
        object.__setattr__(self, "disconfirming_conditions", conditions)
        forecasts = tuple(self.forecasts)
        if not forecasts:
            raise BriefValidationError("至少需要一条可复核预测以形成预测台账")
        if len({item.forecast_id for item in forecasts}) != len(forecasts):
            raise BriefValidationError("预测 forecast_id 不能重复")
        object.__setattr__(self, "forecasts", forecasts)
        object.__setattr__(self, "status", _enum(self.status, DecisionStatus, "决策状态"))
        object.__setattr__(self, "created_at", _utc(self.created_at))
        object.__setattr__(self, "created_by", str(self.created_by or "").strip())
        object.__setattr__(self, "source_refs", tuple(str(item) for item in self.source_refs))
        if self.no_auto_trade is not True:
            raise BriefValidationError("禁止自动下单：no_auto_trade 必须为 True")

    def option(self, option_id: str) -> DecisionOption:
        for item in self.options:
            if item.option_id == option_id:
                return item
        raise DecisionError(f"未知方案：{option_id!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "decision_id": self.decision_id,
            "title": self.title,
            "question": self.question,
            "as_of": self.as_of.isoformat(),
            "data_as_of": self.data_as_of,
            "horizon": self.horizon,
            "options": [item.to_dict() for item in self.options],
            "recommendation_id": self.recommendation_id,
            "recommendation_rationale": self.recommendation_rationale,
            "disconfirming_conditions": list(self.disconfirming_conditions),
            "red_team": self.red_team.to_dict(),
            "forecasts": [item.to_dict() for item in self.forecasts],
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "created_by": self.created_by,
            "source_refs": list(self.source_refs),
            "no_auto_trade": self.no_auto_trade,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> DecisionBrief:
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise BriefValidationError(
                f"Decision Brief schema_version 必须是 {SCHEMA_VERSION}：{payload.get('schema_version')!r}"
            )
        return cls(
            decision_id=str(payload["decision_id"]),
            title=str(payload["title"]),
            question=str(payload["question"]),
            as_of=date.fromisoformat(str(payload["as_of"])),
            data_as_of=str(payload["data_as_of"]),
            horizon=str(payload["horizon"]),
            options=tuple(DecisionOption.from_dict(item) for item in payload.get("options", [])),
            recommendation_id=str(payload["recommendation_id"]),
            recommendation_rationale=str(payload["recommendation_rationale"]),
            disconfirming_conditions=tuple(
                str(item) for item in payload.get("disconfirming_conditions", [])
            ),
            red_team=RedTeam.from_dict(payload["red_team"]),
            forecasts=tuple(Forecast.from_dict(item) for item in payload.get("forecasts", [])),
            status=payload.get("status", DecisionStatus.DRAFT.value),
            created_at=datetime.fromisoformat(str(payload.get("created_at", datetime.now(UTC).isoformat()))),
            created_by=str(payload.get("created_by", "")),
            source_refs=tuple(str(item) for item in payload.get("source_refs", [])),
            no_auto_trade=payload.get("no_auto_trade", True),
        )

    def to_markdown(self) -> str:
        """按 :data:`BRIEF_SECTIONS` 输出固定结构的 Decision Brief。"""
        meta = (
            f"- 决策 ID：`{self.decision_id}`\n"
            f"- 决策日：{self.as_of.isoformat()}（数据截止 {self.data_as_of}）\n"
            f"- 期限：{self.horizon}\n"
            f"- 状态：{self.status.value}\n"
            f"- 决策权：用户；系统不自动下单"
        )
        lines = [f"# Decision Brief — {self.title}", meta]

        titles = dict(BRIEF_SECTIONS)
        lines.extend(["", f"## {titles['question']}", f"**{self.question}**"])
        if self.source_refs:
            lines.append("来源：" + "；".join(f"`{item}`" for item in self.source_refs))

        lines.extend(["", f"## {titles['options']}"])
        for index, option in enumerate(self.options, start=1):
            lines.append(f"### 方案 {index} · {option.title}（`{option.option_id}`）")
            lines.append(f"- 动作：{option.action.value}")
            lines.append(f"- 摘要：{option.summary}")
            lines.append("- 证据：")
            for ev in option.evidence:
                suffix = f"（{ev.url}）" if ev.url else ""
                lines.append(f"  - [{ev.kind.value}] {ev.title} — {ev.source}，{ev.as_of}{suffix}")
            lines.append("- 情景概率：")
            for scenario in option.scenarios:
                lines.append(
                    f"  - {scenario.name} {_pct(scenario.probability)}："
                    f"{scenario.description}（预期收益 {_pct(scenario.expected_return)}）"
                )
            lines.append(f"- IPS 适配：{option.ips_fit.explain()}")
            lines.append(f"- 成本：{option.cost.explain()}")
            lines.append(f"- 优势：{'；'.join(option.pros)}")
            lines.append(f"- 劣势：{'；'.join(option.cons)}")

        lines.extend(["", f"## {titles['red_team']}"])
        lines.append(f"- 最强反对：{self.red_team.strongest_objection}")
        lines.append("- 失败模式：" + "；".join(self.red_team.failure_modes))
        lines.append("- 隐藏假设：" + "；".join(self.red_team.hidden_assumptions))
        lines.append("- 反证：")
        for ev in self.red_team.contrary_evidence:
            lines.append(f"  - {ev.title} — {ev.source}，{ev.as_of}")

        recommended = self.option(self.recommendation_id)
        lines.extend(
            [
                "",
                f"## {titles['recommendation']}",
                f"**建议：{recommended.title}（`{recommended.option_id}`）**",
                "",
                self.recommendation_rationale,
            ]
        )

        lines.extend(["", f"## {titles['disconfirming']}"])
        for condition in self.disconfirming_conditions:
            lines.append(f"- {condition}")

        lines.extend(["", f"## {titles['forecasts']}"])
        for item in self.forecasts:
            lines.append(
                f"- `{item.forecast_id}` {item.statement} — 概率 {_pct(item.probability)}，"
                f"截止 {item.due_date.isoformat()}；结算标准：{item.resolution_criteria}"
            )

        lines.extend(
            [
                "",
                f"## {titles['confirmation']}",
                "确认前状态为 draft，不产生任何交易。",
                (
                    "只有用户显式确认（confirm=True 且给出 confirmed_by）后，"
                    "Decision Brief 与预测台账才写入 ledger；系统不自动下单。"
                ),
            ]
        )
        return "\n".join(lines)


@dataclass(frozen=True)
class DecisionRecord:
    """一次用户确认的不可变记录；``executed`` 恒为 False。"""

    decision_id: str
    title: str
    status: DecisionStatus
    confirmed_by: str
    confirmed_at: datetime
    forecast_ids: tuple[str, ...] = ()
    executed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "decision_id", _text(self.decision_id, "decision_id"))
        object.__setattr__(self, "title", _text(self.title, "决策标题"))
        object.__setattr__(self, "status", _enum(self.status, DecisionStatus, "决策状态"))
        if self.status is not DecisionStatus.CONFIRMED:
            raise DecisionStateError("DecisionRecord 只能记录已确认决策")
        object.__setattr__(self, "confirmed_by", _text(self.confirmed_by, "confirmed_by"))
        object.__setattr__(self, "confirmed_at", _utc(self.confirmed_at))
        object.__setattr__(self, "forecast_ids", tuple(str(item) for item in self.forecast_ids))
        if self.executed:
            raise DecisionError("系统不得执行交易：executed 必须为 False")

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "title": self.title,
            "status": self.status.value,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at.isoformat(),
            "forecast_ids": list(self.forecast_ids),
            "executed": self.executed,
        }


def confirm_decision(
    brief: DecisionBrief,
    *,
    confirmed_by: str,
    confirm: bool = False,
    confirmed_at: datetime | None = None,
) -> DecisionRecord:
    """用户显式确认后写 ledger；不产生任何交易指令。

    ``confirm`` 必须是显式 ``True``——缺省值就是拒绝，避免“保存即确认”。
    """
    if confirm is not True:
        raise ConfirmationRequired("必须由用户显式确认：confirm=True")
    if not isinstance(brief, DecisionBrief):
        raise BriefValidationError("confirm_decision 只接受 DecisionBrief")
    if brief.status is not DecisionStatus.DRAFT:
        raise DecisionStateError(f"只有 draft 决策可以确认，当前 {brief.status.value}")
    actor = _text(confirmed_by, "confirmed_by")
    stamp = _utc(confirmed_at or datetime.now(UTC))
    payload = brief.to_dict()
    payload["status"] = DecisionStatus.CONFIRMED.value
    payload["confirmed_by"] = actor
    payload["confirmed_at"] = stamp.isoformat()
    try:
        ledger.save_decision(payload, confirmed_by=actor, confirmed_at=stamp.isoformat())
    except ValueError as exc:
        raise DecisionStateError(str(exc)) from exc
    return DecisionRecord(
        decision_id=brief.decision_id,
        title=brief.title,
        status=DecisionStatus.CONFIRMED,
        confirmed_by=actor,
        confirmed_at=stamp,
        forecast_ids=tuple(item.forecast_id for item in brief.forecasts),
    )


def _worst_fit(fits: Iterable[IpsFit]) -> FitStatus:
    status = FitStatus.PASS
    for item in fits:
        if _FIT_ORDER[item.status] > _FIT_ORDER[status]:
            status = item.status
    return status


def allocation_fit(
    policy: AllocationPolicy,
    bucket: SaaBucket,
    target_weight: float,
    *,
    as_of: date,
) -> IpsFit:
    """把方案的桶权重与 IPS 的 SAA 目标/区间比对。"""
    bucket = _enum(bucket, SaaBucket, "SAA 桶")
    weight = _num(target_weight, "方案桶权重", low=0.0, high=1.0)
    as_of = _day(as_of, "估值日 as_of")
    if policy.saa.effective_date > as_of:
        raise DecisionError(
            f"SAA 生效日 {policy.saa.effective_date} 晚于估值日 {as_of}，拒绝前视"
        )
    if policy.taa is not None and policy.taa.as_of > as_of:
        raise DecisionError(f"TAA 日期 {policy.taa.as_of} 晚于估值日 {as_of}，拒绝前视")
    try:
        targets = policy.effective_targets()
    except PolicyError as exc:
        raise DecisionError(str(exc)) from exc
    target = targets[bucket]
    low, high = policy.saa.bands[bucket]
    checks = [
        f"{bucket.value} 目标 {_pct(target)}，允许区间 {_pct(low)}–{_pct(high)}，方案 {_pct(weight)}"
    ]
    if weight < low - TOL or weight > high + TOL:
        checks.append("方案权重超出 SAA 允许区间")
        return IpsFit(FitStatus.FAIL, "违反 IPS 配置区间", tuple(checks))
    if abs(weight - target) > (high - low) / 2:
        checks.append("方案权重虽在区间内，但偏离 SAA 目标超过半个区间宽度")
        return IpsFit(FitStatus.WARN, "偏离 SAA 目标", tuple(checks))
    checks.append("方案权重在 SAA 目标附近")
    return IpsFit(FitStatus.PASS, "符合 IPS 配置区间", tuple(checks))


def restrictions_fit(
    ips: InvestmentPolicyStatement,
    *,
    security_weight: float | None = None,
    issuer_weight: float | None = None,
    security_code: str = "",
    industry: str = "",
    uses_leverage: bool = False,
    uses_derivatives: bool = False,
) -> IpsFit:
    """逐条检查 IPS 限制；无法自动校验的 OTHER 类限制给 WARN。"""
    checks: list[str] = []
    fits: list[IpsFit] = []
    weight = None if security_weight is None else _num(security_weight, "单一证券权重", low=0.0, high=1.0)
    issuer = None if issuer_weight is None else _num(issuer_weight, "单一发行人权重", low=0.0, high=1.0)
    code = str(security_code or "").strip()
    industry_name = str(industry or "").strip()
    for restriction in ips.restrictions:
        if restriction.kind is RestrictionKind.MAX_SINGLE_SECURITY:
            if weight is None:
                checks.append(f"{restriction.code}：未提供单一证券权重，无法校验")
                fits.append(IpsFit(FitStatus.WARN, "缺少单一证券权重", (checks[-1],)))
            elif weight > (restriction.limit or 0.0) + TOL:
                checks.append(
                    f"{restriction.code}：{_pct(weight)} 超过上限 {_pct(restriction.limit or 0.0)}"
                )
                fits.append(IpsFit(FitStatus.FAIL, "单一证券超限", (checks[-1],)))
            else:
                checks.append(
                    f"{restriction.code}：{_pct(weight)} ≤ {_pct(restriction.limit or 0.0)}"
                )
        elif restriction.kind is RestrictionKind.MAX_SINGLE_ISSUER:
            exposure = issuer if issuer is not None else weight
            if exposure is None:
                checks.append(f"{restriction.code}：未提供发行人敞口，无法校验")
                fits.append(IpsFit(FitStatus.WARN, "缺少发行人敞口", (checks[-1],)))
            elif exposure > (restriction.limit or 0.0) + TOL:
                checks.append(
                    f"{restriction.code}：发行人敞口 {_pct(exposure)} 超过上限 "
                    f"{_pct(restriction.limit or 0.0)}"
                )
                fits.append(IpsFit(FitStatus.FAIL, "单一发行人超限", (checks[-1],)))
            else:
                note = "（以单一证券权重估算）" if issuer is None else ""
                checks.append(
                    f"{restriction.code}：发行人敞口 {_pct(exposure)} ≤ "
                    f"{_pct(restriction.limit or 0.0)}{note}"
                )
        elif restriction.kind is RestrictionKind.EXCLUDE_SECURITY:
            scope = {item.strip() for item in (restriction.scope or "").split(",") if item.strip()}
            if code and code in scope:
                checks.append(f"{restriction.code}：{code} 属于排除证券")
                fits.append(IpsFit(FitStatus.FAIL, "触及排除证券", (checks[-1],)))
            else:
                checks.append(f"{restriction.code}：未触及排除证券")
        elif restriction.kind is RestrictionKind.EXCLUDE_INDUSTRY:
            scope = {item.strip() for item in (restriction.scope or "").split(",") if item.strip()}
            if industry_name and industry_name in scope:
                checks.append(f"{restriction.code}：{industry_name} 属于排除行业")
                fits.append(IpsFit(FitStatus.FAIL, "触及排除行业", (checks[-1],)))
            else:
                checks.append(f"{restriction.code}：未触及排除行业")
        elif restriction.kind is RestrictionKind.NO_LEVERAGE:
            if uses_leverage:
                checks.append(f"{restriction.code}：方案使用杠杆")
                fits.append(IpsFit(FitStatus.FAIL, "违反禁止杠杆", (checks[-1],)))
            else:
                checks.append(f"{restriction.code}：未使用杠杆")
        elif restriction.kind is RestrictionKind.NO_DERIVATIVES:
            if uses_derivatives:
                checks.append(f"{restriction.code}：方案使用衍生品")
                fits.append(IpsFit(FitStatus.FAIL, "违反禁止衍生品", (checks[-1],)))
            else:
                checks.append(f"{restriction.code}：未使用衍生品")
        else:
            checks.append(f"{restriction.code}：{restriction.description}（需人工复核）")
            fits.append(IpsFit(FitStatus.WARN, "限制需人工复核", (checks[-1],)))
    if not checks:
        raise DecisionError("IPS 没有可检查的限制")
    status = _worst_fit(fits) if fits else FitStatus.PASS
    summary = {
        FitStatus.PASS: "未触发 IPS 限制",
        FitStatus.WARN: "存在需人工复核的 IPS 限制",
        FitStatus.FAIL: "触发 IPS 限制",
    }[status]
    return IpsFit(status, summary, tuple(checks))


def cost_fit(
    cost: CostEstimate,
    *,
    expected_edge_bps: float,
    max_cost_ratio: float = 0.5,
) -> IpsFit:
    """成本必须显著低于预期边际；成本 ≥ 边际直接 FAIL。"""
    edge = _num(expected_edge_bps, "预期边际 bps", positive=True)
    ratio = _num(max_cost_ratio, "成本/边际上限比例", low=0.0, high=1.0)
    total = cost.total_bps
    checks = [f"成本 {_bps(total)} vs 预期边际 {_bps(edge)}"]
    if total >= edge:
        checks.append("成本不低于预期边际，交易不具经济性")
        return IpsFit(FitStatus.FAIL, "成本吞噬边际", tuple(checks))
    if total > edge * ratio:
        checks.append(f"成本超过边际的 {_pct(ratio)}，安全垫偏薄")
        return IpsFit(FitStatus.WARN, "成本偏高", tuple(checks))
    checks.append(f"成本低于边际的 {_pct(ratio)}")
    return IpsFit(FitStatus.PASS, "成本可接受", tuple(checks))


def combine_fits(*fits: IpsFit, summary: str = "") -> IpsFit:
    """把配置、限制、成本等多个适配结论合成一个最差状态。"""
    items = tuple(fits)
    if not items:
        raise DecisionError("至少需要一个 IPS 适配结论")
    status = _worst_fit(items)
    checks = tuple(
        f"[{item.status.value}] {item.summary}：{'；'.join(item.checks)}" for item in items
    )
    text = summary or {
        FitStatus.PASS: "全部适配检查通过",
        FitStatus.WARN: "存在需要复核的适配项",
        FitStatus.FAIL: "存在不适配项",
    }[status]
    return IpsFit(status, text, checks)
