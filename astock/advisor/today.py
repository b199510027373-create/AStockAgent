"""Today 工作区（ADR-019 / plan-20261207-003）。

一屏回答四个问题：

1. 我的证券资产怎么样？（净资产 / 投入 / 现金）
2. 目标还差多少？（目标完成度 / 所需年化）
3. 风险在哪？（IPS 越界 / 集中度 / 行情时点）
4. 今天要决策什么？（按严重度取前 3 件事）

设计约束：

- 所有数字都带 ``data_as_of`` 与 ``source``，并通过 ``Evidence`` 下钻到
  具体持仓、告警或再平衡建议；
- Today 只读，不产生交易建议，不自动下单；
- 不依赖 UI 层（ARCH-02），可被 shell / API / 报告复用。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from astock.advisor.ips import AdvisorContext, RestrictionKind
from astock.advisor.model import (
    GoalProgress,
    MissingFxRateError,
    PositionValue,
    convert_currency,
)

SCHEMA_VERSION = 1
WORKSPACE = "today"
MAX_ACTIONS = 3
DEFAULT_STALE_AFTER_DAYS = 3

DISCLAIMER = (
    "本页仅为资产分析与风险提示，不构成投资建议；历史数据不代表未来表现，"
    "行情可能延迟，交易决策与后果由用户自行承担。"
)

MetricStatus = Literal["ok", "warning", "stale", "unavailable", "assumption"]
ActionSeverity = Literal["critical", "high", "medium", "low"]
RiskLevel = Literal["high", "medium", "low"]

_METRIC_STATUSES = frozenset({"ok", "warning", "stale", "unavailable", "assumption"})
_SEVERITIES = frozenset({"critical", "high", "medium", "low"})
_SEVERITY_ORDER: Mapping[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_CURRENCY_SYMBOLS: Mapping[str, str] = {"CNY": "¥", "USD": "$", "HKD": "HK$", "EUR": "€", "JPY": "¥"}


def _text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} 不能为空")
    return value.strip()


def _money(value: float, currency: str) -> str:
    symbol = _CURRENCY_SYMBOLS.get(currency, f"{currency} ")
    sign = "-" if value < 0 else ""
    return f"{sign}{symbol}{abs(value):,.0f}"


def _pct(value: float, digits: int = 2) -> str:
    return f"{value * 100:.{digits}f}%"


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _cell(value: str) -> str:
    return value.replace("|", "/").replace("\n", " ")


@dataclass(frozen=True)
class Evidence:
    """一个可下钻的数字来源；报告里的每个数字都应能追到这里。"""

    evidence_id: str
    label: str
    value: str
    source: str
    data_as_of: date | None = None
    detail: str = ""
    ref: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_id", _text(self.evidence_id, "evidence_id"))
        object.__setattr__(self, "label", _text(self.label, "label"))
        object.__setattr__(self, "value", _text(self.value, "value"))
        object.__setattr__(self, "source", _text(self.source, "source"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "label": self.label,
            "value": self.value,
            "source": self.source,
            "data_as_of": _iso(self.data_as_of),
            "detail": self.detail,
            "ref": self.ref,
        }


@dataclass(frozen=True)
class Metric:
    """带时点、来源与证据的数字；不可得时显式标记而不是填 0。"""

    metric_id: str
    label: str
    value: float | None
    display: str
    unit: str
    status: MetricStatus
    data_as_of: date | None
    source: str
    evidence: tuple[Evidence, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "metric_id", _text(self.metric_id, "metric_id"))
        object.__setattr__(self, "label", _text(self.label, "label"))
        object.__setattr__(self, "display", _text(self.display, "display"))
        object.__setattr__(self, "unit", _text(self.unit, "unit"))
        if self.status not in _METRIC_STATUSES:
            raise ValueError(f"未知 metric status：{self.status!r}")
        object.__setattr__(self, "source", _text(self.source, "source"))
        object.__setattr__(self, "evidence", tuple(self.evidence))

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric_id": self.metric_id,
            "label": self.label,
            "value": self.value,
            "display": self.display,
            "unit": self.unit,
            "status": self.status,
            "data_as_of": _iso(self.data_as_of),
            "source": self.source,
            "evidence": [item.to_dict() for item in self.evidence],
            "note": self.note,
        }


@dataclass(frozen=True)
class RiskItem:
    """风险 X 光的最小单元：越界、提示或数据不可用。"""

    code: str
    severity: str
    message: str
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", _text(self.code, "code"))
        object.__setattr__(self, "message", _text(self.message, "message"))
        if self.severity not in {"breach", "warning", "unsupported", "info"}:
            raise ValueError(f"未知风险级别：{self.severity!r}")
        object.__setattr__(self, "evidence", tuple(self.evidence))

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class GoalSnapshot:
    goal_id: str
    name: str
    currency: str
    target_amount: float
    funded_value: float
    remaining: float
    progress: float
    target_date: date
    years_left: float
    required_return: float | None
    on_track: bool | None
    funding: str
    evidence: tuple[Evidence, ...] = ()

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
            "years_left": self.years_left,
            "required_return": self.required_return,
            "on_track": self.on_track,
            "funding": self.funding,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class ActionItem:
    """今日待决策事项；最多展示 MAX_ACTIONS 条，按严重度排序。"""

    action_id: str
    title: str
    why: str
    severity: ActionSeverity
    workspace: str
    suggested_next: str
    evidence: tuple[Evidence, ...] = ()
    priority: int = 3

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_id", _text(self.action_id, "action_id"))
        object.__setattr__(self, "title", _text(self.title, "title"))
        object.__setattr__(self, "why", _text(self.why, "why"))
        object.__setattr__(self, "workspace", _text(self.workspace, "workspace"))
        object.__setattr__(self, "suggested_next", _text(self.suggested_next, "suggested_next"))
        if self.severity not in _SEVERITIES:
            raise ValueError(f"未知 action severity：{self.severity!r}")
        object.__setattr__(self, "evidence", tuple(self.evidence))

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "title": self.title,
            "why": self.why,
            "severity": self.severity,
            "workspace": self.workspace,
            "suggested_next": self.suggested_next,
            "priority": self.priority,
            "evidence": [item.to_dict() for item in self.evidence],
        }


@dataclass(frozen=True)
class TodayBriefing:
    schema_version: int
    workspace: str
    book_name: str
    as_of: date
    source: str
    base_currency: str
    net_assets: Metric
    invested: Metric
    cash: Metric
    goal_completion: Metric
    risk: Metric
    risk_level: RiskLevel
    goals: tuple[GoalSnapshot, ...]
    risk_items: tuple[RiskItem, ...]
    actions: tuple[ActionItem, ...]
    stale_positions: tuple[str, ...]
    disclaimer: str = DISCLAIMER

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"schema_version 必须为 {SCHEMA_VERSION}")
        if self.workspace != WORKSPACE:
            raise ValueError(f"workspace 必须为 {WORKSPACE!r}")
        if self.risk_level not in {"high", "medium", "low"}:
            raise ValueError(f"未知 risk_level：{self.risk_level!r}")
        object.__setattr__(self, "goals", tuple(self.goals))
        object.__setattr__(self, "risk_items", tuple(self.risk_items))
        object.__setattr__(self, "actions", tuple(self.actions))
        object.__setattr__(self, "stale_positions", tuple(self.stale_positions))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workspace": self.workspace,
            "book_name": self.book_name,
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "base_currency": self.base_currency,
            "net_assets": self.net_assets.to_dict(),
            "invested": self.invested.to_dict(),
            "cash": self.cash.to_dict(),
            "goal_completion": self.goal_completion.to_dict(),
            "risk": self.risk.to_dict(),
            "risk_level": self.risk_level,
            "goals": [item.to_dict() for item in self.goals],
            "risk_items": [item.to_dict() for item in self.risk_items],
            "actions": [item.to_dict() for item in self.actions],
            "stale_positions": list(self.stale_positions),
            "disclaimer": self.disclaimer,
        }

    def to_markdown(self) -> str:
        """渲染为可审计的一屏摘要（数字均带时点/来源）。"""

        lines: list[str] = [
            f"# 今日驾驶舱 · {self.book_name}",
            "",
            f"- 数据时点：{self.as_of.isoformat()}",
            f"- 数据来源：{self.source}",
            f"- 基准币种：{self.base_currency}",
            "",
            "## 一屏概览",
            "",
            '<div class="ad-kpi-row">',
        ]
        for metric in (self.net_assets, self.invested, self.cash, self.goal_completion, self.risk):
            as_of = metric.data_as_of.isoformat() if metric.data_as_of else "—"
            risk_class = " ad-kpi--risk" if metric.metric_id == "risk" else ""
            lines.append(
                f'<div class="ad-kpi ad-kpi--{_cell(metric.status)}{risk_class}">'
                f'<div class="ad-kpi-label">{_cell(metric.label)}</div>'
                f'<div class="ad-kpi-value">{_cell(metric.display)}</div>'
                f'<div class="ad-kpi-meta">{as_of} · {_cell(metric.source)}</div>'
                f'<div class="ad-kpi-note">{_cell(metric.note) or "—"}</div>'
                "</div>"
            )
        lines.extend(["</div>"])

        lines.extend(["", "## 目标还差多少", ""])
        if self.goals:
            lines.extend(
                [
                    "| 目标 | 进度 | 已备资金 | 目标金额 | 缺口 | 剩余年数 | 所需年化 | 状态 |",
                    "| --- | --- | --- | --- | --- | --- | --- | --- |",
                ]
            )
            for goal in self.goals:
                status = "待评估" if goal.on_track is None else ("在轨" if goal.on_track else "偏离")
                required = "—" if goal.required_return is None else _pct(goal.required_return)
                lines.append(
                    f"| {goal.name} | {_pct(goal.progress)} | "
                    f"{_money(goal.funded_value, goal.currency)} | "
                    f"{_money(goal.target_amount, goal.currency)} | "
                    f"{_money(goal.remaining, goal.currency)} | {goal.years_left:.1f} | "
                    f"{required} | {status} |"
                )
        else:
            lines.append("暂无目标。可在 Portfolio 中录入目标与资金来源。")

        lines.extend(["", "## 风险在哪", ""])
        if self.risk_items:
            for item in self.risk_items:
                lines.append(f"- **{item.code}**（{item.severity}）：{item.message}")
        else:
            lines.append("- 当前 IPS 检查未发现越界或提示。")

        lines.extend(["", f"## 今日 {MAX_ACTIONS} 件事", ""])
        if not self.actions:
            lines.append("- 暂无待决策事项。")
        for index, action in enumerate(self.actions, start=1):
            lines.extend(
                [
                    f"### {index}. {action.title}",
                    "",
                    f"- 为什么：{action.why}",
                    f"- 下一步：{action.suggested_next}",
                    f"- 入口：{action.workspace}",
                    f"- 证据：{', '.join(item.evidence_id for item in action.evidence) or '—'}",
                    "",
                ]
            )

        lines.extend(["", "## 证据索引", "", "| 证据 | 数值 | 数据时点 | 来源 | 明细 |", "| --- | --- | --- | --- | --- |"])
        seen: set[str] = set()
        for evidence in _all_evidence(self):
            if evidence.evidence_id in seen:
                continue
            seen.add(evidence.evidence_id)
            lines.append(
                f"| {evidence.evidence_id} | {_cell(evidence.value)} | "
                f"{evidence.data_as_of.isoformat() if evidence.data_as_of else '—'} | "
                f"{evidence.source} | {_cell(evidence.detail or evidence.ref) or '—'} |"
            )
        lines.extend(["", f"> {self.disclaimer}", ""])
        return "\n".join(lines)


def _all_evidence(briefing: TodayBriefing) -> Iterable[Evidence]:
    for metric in (
        briefing.net_assets,
        briefing.invested,
        briefing.cash,
        briefing.goal_completion,
        briefing.risk,
    ):
        yield from metric.evidence
    for goal in briefing.goals:
        yield from goal.evidence
    for risk_item in briefing.risk_items:
        yield from risk_item.evidence
    for action in briefing.actions:
        yield from action.evidence


def _position_evidence(position: PositionValue) -> Evidence:
    return Evidence(
        evidence_id=f"position:{position.ts_code}",
        label=position.name,
        value=f"{_money(position.base_value, position.currency)} · 权重 {_pct(position.weight)}",
        source=position.quote_source,
        data_as_of=position.quote_as_of,
        detail=(
            f"{position.account_id} 持有 {position.quantity:g} 股/份，"
            f"价格 {position.price:g}，行情延迟 {position.quote_age_days} 天"
        ),
        ref=f"portfolio:position/{position.ts_code}",
    )


def _cash_evidence(
    account_id: str,
    currency: str,
    amount: float,
    base_value: float | None,
    as_of: date,
    source: str,
) -> Evidence:
    base_text = f"折算基准币 {base_value:,.2f}" if base_value is not None else "缺少汇率，未能折算"
    return Evidence(
        evidence_id=f"cash:{account_id}:{currency}",
        label=f"现金 · {account_id}",
        value=_money(amount, currency),
        source=source,
        data_as_of=as_of,
        detail=base_text,
        ref=f"portfolio:cash/{account_id}/{currency}",
    )


def _goal_evidence(goal: GoalProgress, as_of: date, source: str) -> Evidence:
    return Evidence(
        evidence_id=f"goal:{goal.goal_id}",
        label=f"目标 · {goal.name}",
        value=f"{_money(goal.funded_value, goal.currency)} / {_money(goal.target_amount, goal.currency)}",
        source=source,
        data_as_of=as_of,
        detail=f"目标日期 {goal.target_date.isoformat()}，进度 {_pct(goal.progress)}，funding={goal.funding}",
        ref=f"portfolio:goal/{goal.goal_id}",
    )


def _goal_snapshots(context: AdvisorContext, status: MetricStatus) -> tuple[tuple[GoalSnapshot, ...], Metric]:
    goals = context.portfolio.goals
    base = context.portfolio.base_currency
    fx = context.portfolio.valuation.fx_rates
    snapshots: list[GoalSnapshot] = []
    target_base = 0.0
    funded_base = 0.0
    eligible = [goal for goal in goals if goal.funding != "unallocated"]
    convertible = 0
    notes: list[str] = []
    for goal in goals:
        is_eligible = goal.funding != "unallocated"
        try:
            target_value = convert_currency(goal.target_amount, goal.currency, base, fx)
            funded_value = convert_currency(goal.funded_value, goal.currency, base, fx)
        except MissingFxRateError:
            if is_eligible:
                notes.append(f"{goal.name} 缺少 {goal.currency}/{base} 汇率，未计入汇总")
            target_value = 0.0
            funded_value = 0.0
        else:
            if is_eligible:
                convertible += 1
                target_base += target_value
                funded_base += funded_value
        days = (goal.target_date - context.as_of).days
        years = max(days / 365.25, 0.0)
        required: float | None
        on_track: bool | None
        if goal.funded_value >= goal.target_amount:
            required = 0.0
            on_track = True
        elif days <= 0:
            required = None
            on_track = False
        elif goal.funded_value <= 0:
            required = None
            on_track = None
        elif years < 1.0 / 12.0:
            # 不足一个月时年化所需收益没有稳定含义，避免 1/years 指数爆炸。
            required = None
            on_track = False
        else:
            try:
                required = (goal.target_amount / goal.funded_value) ** (1.0 / years) - 1.0
            except OverflowError:
                required = None
                on_track = False
            else:
                on_track = required <= context.ips.target_return + 1e-9
        snapshots.append(
            GoalSnapshot(
                goal_id=goal.goal_id,
                name=goal.name,
                currency=goal.currency,
                target_amount=goal.target_amount,
                funded_value=goal.funded_value,
                remaining=goal.remaining,
                progress=goal.progress,
                target_date=goal.target_date,
                years_left=round(years, 3),
                required_return=required,
                on_track=on_track,
                funding=goal.funding,
                evidence=(_goal_evidence(goal, context.as_of, context.source),),
            )
        )

    if not goals or not eligible:
        metric = Metric(
            metric_id="goal_completion",
            label="目标完成度",
            value=None,
            display="—",
            unit="ratio",
            status="unavailable",
            data_as_of=context.as_of,
            source=context.source,
            note="没有已绑定资金来源的目标；请先在 Portfolio 中为目标分配账户",
        )
    elif convertible == 0:
        metric = Metric(
            metric_id="goal_completion",
            label="目标完成度",
            value=None,
            display="—",
            unit="ratio",
            status="unavailable",
            data_as_of=context.as_of,
            source=context.source,
            note="缺少汇率，无法汇总目标",
            evidence=tuple(
                _goal_evidence(goal, context.as_of, context.source) for goal in goals
            ),
        )
    else:
        progress = funded_base / target_base if target_base > 0 else 0.0
        note = f"{convertible}/{len(eligible)} 个已绑定目标按各自资金来源汇总"
        if len(eligible) < len(goals):
            note += f"；{len(goals) - len(eligible)} 个未分配资金来源的目标未计入"
        if notes:
            note += "；" + "；".join(notes)
        metric = Metric(
            metric_id="goal_completion",
            label="目标完成度",
            value=progress,
            display=_pct(progress),
            unit="ratio",
            status=status,
            data_as_of=context.as_of,
            source=context.source,
            evidence=tuple(_goal_evidence(goal, context.as_of, context.source) for goal in goals),
            note=note,
        )
    return tuple(snapshots), metric


def _restriction_limit(context: AdvisorContext, kind: RestrictionKind, fallback: float) -> float:
    """从生效 IPS 取集中度上限；没有配置时退回展示用提示线。"""

    for restriction in context.ips.restrictions:
        if restriction.kind is kind and restriction.limit is not None:
            return restriction.limit
    return fallback


def _concentration_risk(context: AdvisorContext) -> tuple[RiskItem, ...]:
    positions = context.portfolio.valuation.positions
    if not positions:
        return ()
    by_code: dict[str, dict[str, Any]] = {}
    for position in positions:
        entry = by_code.setdefault(
            position.ts_code,
            {"position": position, "base_value": 0.0, "weight": 0.0, "quantity": 0.0, "age": 0},
        )
        entry["base_value"] += position.base_value
        entry["weight"] += position.weight
        entry["quantity"] += position.quantity
        entry["age"] = max(entry["age"], position.quote_age_days)
    top_entry = max(by_code.values(), key=lambda item: item["base_value"])
    top_position: PositionValue = top_entry["position"]
    top_weight: float = top_entry["weight"]
    items: list[RiskItem] = []
    single_limit = _restriction_limit(context, RestrictionKind.MAX_SINGLE_SECURITY, 0.30)
    issuer_limit = _restriction_limit(context, RestrictionKind.MAX_SINGLE_ISSUER, 0.35)
    has_single_alert = any(alert.code == "MAX_SINGLE_SECURITY" for alert in context.ips_check.alerts)
    if not has_single_alert and top_weight >= single_limit:
        items.append(
            RiskItem(
                code="CONCENTRATION",
                severity="warning",
                message=f"最大单一持仓 {top_position.name} 占 {_pct(top_weight)}，超过单券上限 {_pct(single_limit)}",
                evidence=(
                    Evidence(
                        evidence_id=f"position:{top_position.ts_code}",
                        label=top_position.name,
                        value=f"{_money(top_entry['base_value'], context.base_currency)} · 权重 {_pct(top_weight)}",
                        source=top_position.quote_source,
                        data_as_of=top_position.quote_as_of,
                        detail=f"合计 {top_entry['quantity']:g} 股/份；最旧行情延迟 {top_entry['age']} 天",
                        ref=f"portfolio:position/{top_position.ts_code}",
                    ),
                ),
            )
        )
    issuer_values: dict[str, float] = {}
    for position in positions:
        key = position.issuer or position.ts_code
        issuer_values[key] = issuer_values.get(key, 0.0) + position.base_value
    if issuer_values:
        issuer, value = max(issuer_values.items(), key=lambda pair: pair[1])
        issuer_weight = value / context.total_value if context.total_value > 0 else 0.0
        has_issuer_alert = any(alert.code == "MAX_SINGLE_ISSUER" for alert in context.ips_check.alerts)
        if not has_issuer_alert and issuer_weight >= issuer_limit:
            items.append(
                RiskItem(
                    code="ISSUER_CONCENTRATION",
                    severity="warning",
                    message=f"最大单一发行人 {issuer} 占 {_pct(issuer_weight)}，超过单一发行人上限 {_pct(issuer_limit)}",
                    evidence=(
                        Evidence(
                            evidence_id=f"issuer:{issuer}",
                            label=f"发行人 · {issuer}",
                            value=f"{issuer_weight:.2%}",
                            source=context.source,
                            data_as_of=context.as_of,
                            detail="按持仓 base_value 汇总",
                            ref=f"portfolio:issuer/{issuer}",
                        ),
                    ),
                )
            )
    return tuple(items)


def _risk_items(context: AdvisorContext) -> tuple[RiskItem, ...]:
    items: list[RiskItem] = []
    for alert in context.ips_check.alerts:
        items.append(
            RiskItem(
                code=alert.code,
                severity=alert.severity,
                message=alert.message,
                evidence=(
                    Evidence(
                        evidence_id=f"ips:{alert.code}",
                        label=f"IPS 检查 · {alert.code}",
                        value=alert.message,
                        source="ips",
                        data_as_of=context.ips_check.as_of,
                        detail=f"severity={alert.severity}",
                        ref=f"portfolio:ips/{alert.code}",
                    ),
                ),
            )
        )
    items.extend(_concentration_risk(context))
    return tuple(items)


def _risk_metric(context: AdvisorContext, items: tuple[RiskItem, ...]) -> tuple[Metric, RiskLevel]:
    breaches = [item for item in items if item.severity == "breach"]
    unsupported = [item for item in items if item.severity == "unsupported"]
    warnings = [item for item in items if item.severity == "warning"]
    level: RiskLevel
    if breaches or unsupported:
        level = "high"
    elif warnings:
        level = "medium"
    else:
        level = "low"
    level_label = {"high": "高", "medium": "中", "low": "低"}[level]
    check = context.ips_check
    display = (
        f"{level_label} · {len(breaches)} 项越界 / "
        f"{len(unsupported)} 项待复核 / {len(warnings)} 项提示"
    )
    evidence = tuple(
        Evidence(
            evidence_id=f"ips:{item.code}",
            label=f"IPS 检查 · {item.code}",
            value=item.message,
            source="ips",
            data_as_of=check.as_of,
            detail=f"severity={item.severity}",
            ref=f"portfolio:ips/{item.code}",
        )
        for item in items
    )
    metric = Metric(
        metric_id="risk",
        label="风险",
        value=float(len(breaches)),
        display=display,
        unit="alerts",
        status="warning" if level != "low" else "ok",
        data_as_of=check.as_of,
        source="ips",
        evidence=evidence,
        note=(
            f"流动性覆盖率 {check.liquidity_coverage:.2f}x；IPS 有效版本检查日期 {check.as_of.isoformat()}"
            + (f"；{len(unsupported)} 项检查因画像缺失无法判定" if unsupported else "")
        ),
    )
    return metric, level


def _actions(
    context: AdvisorContext,
    goals: tuple[GoalSnapshot, ...],
    stale: tuple[PositionValue, ...],
    risk_items: tuple[RiskItem, ...],
) -> tuple[ActionItem, ...]:
    candidates: list[ActionItem] = []
    breaches = [item for item in risk_items if item.severity == "breach"]
    unsupported = [item for item in risk_items if item.severity == "unsupported"]
    if breaches:
        candidates.append(
            ActionItem(
                action_id="fix-ips-breaches",
                title=f"修复 {len(breaches)} 项 IPS 越界",
                why="；".join(item.message for item in breaches),
                severity="critical",
                workspace="portfolio",
                suggested_next="在 Portfolio 查看越界项与再平衡清单，确认后再决定是否交易",
                evidence=tuple(evidence for item in breaches for evidence in item.evidence),
                priority=0,
            )
        )
    if unsupported:
        candidates.append(
            ActionItem(
                action_id="review-ips-unsupported",
                title=f"复核 {len(unsupported)} 项无法判定的 IPS 检查",
                why="；".join(item.message for item in unsupported),
                severity="high",
                workspace="portfolio",
                suggested_next="补全发行人/行业/资产分类画像，或人工确认该项限制是否适用并记录结论",
                evidence=tuple(evidence for item in unsupported for evidence in item.evidence),
                priority=1,
            )
        )
    if stale:
        oldest = max(stale, key=lambda item: item.quote_age_days)
        candidates.append(
            ActionItem(
                action_id="refresh-quotes",
                title=f"刷新 {len(stale)} 只证券的行情",
                why=(
                    f"最新行情延迟超过阈值：{oldest.name} 已延迟 {oldest.quote_age_days} 天，"
                    "当前净资产与风险判断可能失真"
                ),
                severity="high",
                workspace="portfolio",
                suggested_next="确认 Tushare 行情同步状态后重跑估值与 IPS 检查",
                evidence=tuple(_position_evidence(item) for item in stale),
                priority=1,
            )
        )
    proposal = context.rebalance
    if proposal.triggered and proposal.trades:
        candidates.append(
            ActionItem(
                action_id="review-rebalance",
                title="复核再平衡清单",
                why=(
                    f"{proposal.trigger_detail}；建议 {len(proposal.trades)} 笔交易，"
                    f"预计成本 {proposal.estimated_cost:,.2f}"
                ),
                severity="high",
                workspace="portfolio",
                suggested_next="逐笔核对再平衡建议、税费与最小交易额，再决定执行范围",
                evidence=tuple(
                    Evidence(
                        evidence_id=f"rebalance:{trade.bucket.value}",
                        label=f"再平衡 · {trade.bucket.value}",
                        value=f"{trade.action} {trade.trade_value:,.2f}",
                        source="ips",
                        data_as_of=proposal.as_of,
                        detail=trade.reason,
                        ref=f"portfolio:rebalance/{trade.bucket.value}",
                    )
                    for trade in proposal.trades
                ),
                priority=2,
            )
        )
    elif proposal.triggered:
        candidates.append(
            ActionItem(
                action_id="review-rebalance-skipped",
                title="再平衡已触发但无交易",
                why=f"{proposal.trigger_detail}；所有建议低于最小交易额或换手上限",
                severity="low",
                workspace="portfolio",
                suggested_next="复核规则参数；若偏离持续扩大，再评估是否放宽最小交易额",
                evidence=(
                    Evidence(
                        evidence_id="rebalance:proposal",
                        label="再平衡建议",
                        value="0 笔",
                        source="ips",
                        data_as_of=proposal.as_of,
                        detail=proposal.explain()[:500],
                        ref="portfolio:rebalance",
                    ),
                ),
                priority=6,
            )
        )
    off_track = [goal for goal in goals if goal.on_track is False]
    if off_track:
        worst = max(off_track, key=lambda goal: goal.required_return or 0.0)
        if worst.required_return is None and worst.target_date <= context.as_of:
            why = f"目标「{worst.name}」已到期但仍有 {_money(worst.remaining, worst.currency)} 缺口"
        elif worst.required_return is None:
            why = (
                f"目标「{worst.name}」距目标日期不足 1 个月，仍有 "
                f"{_money(worst.remaining, worst.currency)} 缺口，无法用年化收益衡量"
            )
        else:
            why = (
                f"目标「{worst.name}」需要年化 {_pct(worst.required_return)}，"
                f"高于 IPS 目标收益 {_pct(context.ips.target_return)}"
            )
        candidates.append(
            ActionItem(
                action_id=f"goal-off-track:{worst.goal_id}",
                title=f"复核目标「{worst.name}」的资金安排",
                why=why,
                severity="medium",
                workspace="decision",
                suggested_next="评估追加资金、延长期限或下调目标金额，并把选择写回 IPS",
                evidence=worst.evidence,
                priority=3,
            )
        )
    warnings = [item for item in risk_items if item.severity == "warning"]
    if warnings and not breaches and not unsupported:
        candidates.append(
            ActionItem(
                action_id="review-ips-warnings",
                title=f"处理 {len(warnings)} 项风险提示",
                why="；".join(item.message for item in warnings),
                severity="medium",
                workspace="portfolio",
                suggested_next="在 Portfolio 风险 X 光中确认是否需要调整配置",
                evidence=tuple(evidence for item in warnings for evidence in item.evidence),
                priority=4,
            )
        )
    if not candidates:
        candidates.append(
            ActionItem(
                action_id="no-action",
                title="今日无必须操作",
                why="IPS 未越界、无待复核项、再平衡未触发、行情时点正常、目标均在轨",
                severity="low",
                workspace="today",
                suggested_next="维持现状；如下单前仍应复核最新行情与 IPS",
                evidence=(),
                priority=9,
            )
        )
    candidates.sort(key=lambda item: (_SEVERITY_ORDER[item.severity], item.priority))
    return tuple(candidates[:MAX_ACTIONS])


def build_today(context: AdvisorContext, *, stale_after_days: int = DEFAULT_STALE_AFTER_DAYS) -> TodayBriefing:
    """由 AdvisorContext 构建 Today 一屏摘要（纯函数，不读写外部状态）。"""

    if stale_after_days < 0:
        raise ValueError("stale_after_days 不能为负")
    report = context.portfolio.valuation
    positions = report.positions
    base = context.portfolio.base_currency
    stale = tuple(position for position in positions if position.quote_age_days > stale_after_days)
    quote_status: MetricStatus = "stale" if stale else "ok"
    max_age = max((position.quote_age_days for position in positions), default=0)
    valuation_note = f"按 {report.source} 收盘价估值"
    if max_age > 0:
        valuation_note += f"；最旧行情延迟 {max_age} 天（阈值 {stale_after_days} 天）"
        if not stale:
            valuation_note += "，仍在可接受范围"

    cash_evidence: list[Evidence] = []
    cash_missing_fx = 0
    for item in report.cash:
        try:
            converted = convert_currency(item.amount, item.currency, base, report.fx_rates)
        except MissingFxRateError:
            converted = None
            cash_missing_fx += 1
        cash_evidence.append(
            _cash_evidence(item.account_id, item.currency, item.amount, converted, report.as_of, report.source)
        )

    net_assets = Metric(
        metric_id="net_assets",
        label="净资产",
        value=report.total_value,
        display=_money(report.total_value, base),
        unit="currency",
        status=quote_status,
        data_as_of=report.as_of,
        source=report.source,
        evidence=tuple(_position_evidence(position) for position in positions),
        note=valuation_note,
    )
    invested_share = report.invested_value / report.total_value if report.total_value else 0.0
    invested = Metric(
        metric_id="invested",
        label="证券市值",
        value=report.invested_value,
        display=_money(report.invested_value, base),
        unit="currency",
        status=quote_status,
        data_as_of=report.as_of,
        source=report.source,
        evidence=tuple(_position_evidence(position) for position in positions),
        note=f"{len(positions)} 只证券，占净资产 {_pct(invested_share)}",
    )
    cash = Metric(
        metric_id="cash",
        label="现金",
        value=report.cash_value,
        display=_money(report.cash_value, base),
        unit="currency",
        status="unavailable" if cash_missing_fx else quote_status,
        data_as_of=report.as_of,
        source=report.source,
        evidence=tuple(cash_evidence),
        note=(
            f"{len(report.cash)} 个现金账户，折算为 {base}"
            + (f"；{cash_missing_fx} 个账户缺少汇率，未计入" if cash_missing_fx else "")
        ),
    )

    goals, goal_completion = _goal_snapshots(context, quote_status)
    risk_items = _risk_items(context)
    risk, risk_level = _risk_metric(context, risk_items)
    actions = _actions(context, goals, stale, risk_items)

    return TodayBriefing(
        schema_version=SCHEMA_VERSION,
        workspace=WORKSPACE,
        book_name=context.portfolio.book_name,
        as_of=report.as_of,
        source=report.source,
        base_currency=base,
        net_assets=net_assets,
        invested=invested,
        cash=cash,
        goal_completion=goal_completion,
        risk=risk,
        risk_level=risk_level,
        goals=goals,
        risk_items=risk_items,
        actions=actions,
        stale_positions=tuple(position.ts_code for position in stale),
    )


__all__ = [
    "DEFAULT_STALE_AFTER_DAYS",
    "DISCLAIMER",
    "MAX_ACTIONS",
    "WORKSPACE",
    "ActionItem",
    "Evidence",
    "GoalSnapshot",
    "Metric",
    "RiskItem",
    "TodayBriefing",
    "build_today",
]
