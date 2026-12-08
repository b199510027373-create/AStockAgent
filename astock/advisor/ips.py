"""IPS、SAA/TAA 与再平衡规则（plan-20261207-002 / ADR-019）。

本模块把“家族愿意/能够承担什么风险”变成可版本化、可解释、可执行的契约：

* :class:`InvestmentPolicyStatement`：目标、期限、回撤、流动性、限制、
  风险能力/意愿；通过 :class:`IpsBook` 版本化，旧版本只读保留。
* :class:`SaaPolicy` / :class:`TaaTilt`：战略配置与战术偏离；TAA 必须给出
  理由，且默认不得突破 SAA 区间。
* :class:`RebalanceRule`：阈值/日历/混合规则，输出逐桶可解释的交易建议。
* :func:`build_advisor_context`：把资产模型、IPS、SAA/TAA、再平衡和约束检查
  合成 Today / Portfolio / Decision 共用的只读上下文。

所有金额建议都以组合本位币计；不自动下单、不写交易指令。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Any

from astock.advisor.model import (
    BUCKET_ORDER,
    AdvisorModelError,
    PortfolioContext,
    SaaBucket,
    SecuritiesBook,
    ValuationReport,
    build_portfolio_context,
    convert_currency,
    read_json,
    validate_currency,
    write_json_atomic,
)

SCHEMA_VERSION = 1
TOL = 1e-6


class PolicyError(AdvisorModelError):
    """IPS / 配置 / 再平衡规则不合法。"""


class IpsVersionError(PolicyError):
    """IPS 版本号、生效日或激活状态冲突。"""


class PolicyBandError(PolicyError):
    """TAA 或当前配置突破 SAA 区间。"""


class IpsStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class RestrictionKind(StrEnum):
    MAX_SINGLE_SECURITY = "max_single_security"
    MAX_SINGLE_ISSUER = "max_single_issuer"
    EXCLUDE_SECURITY = "exclude_security"
    EXCLUDE_INDUSTRY = "exclude_industry"
    NO_LEVERAGE = "no_leverage"
    NO_DERIVATIVES = "no_derivatives"
    OTHER = "other"


class RebalanceKind(StrEnum):
    THRESHOLD = "threshold"
    CALENDAR = "calendar"
    HYBRID = "hybrid"


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PolicyError(f"{label} 不能为空")
    return value.strip()


def _num(value: Any, label: str, *, low: float | None = None, high: float | None = None, positive: bool = False) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)):
        raise PolicyError(f"{label} 必须是有限数字：{value!r}")
    number = float(value)
    if positive and number <= 0:
        raise PolicyError(f"{label} 必须大于 0：{value!r}")
    if low is not None and number < low:
        raise PolicyError(f"{label} 不能小于 {low}：{value!r}")
    if high is not None and number > high:
        raise PolicyError(f"{label} 不能大于 {high}：{value!r}")
    return number


def _date(value: date, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise PolicyError(f"{label} 必须是 date：{value!r}")
    return value


def _enum[E: StrEnum](value: Any, enum_type: type[E], label: str) -> E:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(str(item.value) for item in enum_type)
        raise PolicyError(f"{label} 必须是 {allowed} 之一：{value!r}") from exc


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise PolicyError(f"时间戳必须是 datetime：{value!r}")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _pct(value: float) -> str:
    return f"{value:.2%}"


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


@dataclass(frozen=True)
class LiquidityNeed:
    label: str
    amount: float
    currency: str
    within_days: int
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "label", _text(self.label, "流动性需求 label"))
        object.__setattr__(self, "amount", _num(self.amount, "流动性金额", positive=True))
        object.__setattr__(self, "currency", validate_currency(self.currency))
        if not isinstance(self.within_days, int) or isinstance(self.within_days, bool) or self.within_days <= 0:
            raise PolicyError(f"within_days 必须是正整数：{self.within_days!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "amount": self.amount,
            "currency": self.currency,
            "within_days": self.within_days,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> LiquidityNeed:
        return cls(
            label=str(payload["label"]),
            amount=payload["amount"],
            currency=str(payload["currency"]),
            within_days=int(payload["within_days"]),
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class IpsObjective:
    goal_id: str
    description: str
    target_amount: float
    currency: str
    target_date: date
    priority: int = 3

    def __post_init__(self) -> None:
        object.__setattr__(self, "goal_id", _text(self.goal_id, "目标 goal_id"))
        object.__setattr__(self, "description", _text(self.description, "目标 description"))
        object.__setattr__(self, "target_amount", _num(self.target_amount, "目标金额", positive=True))
        object.__setattr__(self, "currency", validate_currency(self.currency))
        object.__setattr__(self, "target_date", _date(self.target_date, "目标日期"))
        if not isinstance(self.priority, int) or isinstance(self.priority, bool) or not 1 <= self.priority <= 5:
            raise PolicyError(f"目标优先级必须是 1-5：{self.priority!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "description": self.description,
            "target_amount": self.target_amount,
            "currency": self.currency,
            "target_date": self.target_date.isoformat(),
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> IpsObjective:
        return cls(
            goal_id=str(payload["goal_id"]),
            description=str(payload["description"]),
            target_amount=payload["target_amount"],
            currency=str(payload["currency"]),
            target_date=date.fromisoformat(str(payload["target_date"])),
            priority=int(payload.get("priority", 3)),
        )


@dataclass(frozen=True)
class Restriction:
    code: str
    kind: RestrictionKind
    description: str
    limit: float | None = None
    scope: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", _text(self.code, "限制 code"))
        object.__setattr__(self, "kind", _enum(self.kind, RestrictionKind, "限制 kind"))
        object.__setattr__(self, "description", _text(self.description, "限制 description"))
        if self.kind in {RestrictionKind.MAX_SINGLE_SECURITY, RestrictionKind.MAX_SINGLE_ISSUER}:
            if self.limit is None:
                raise PolicyError(f"{self.code} 缺 limit")
            object.__setattr__(self, "limit", _num(self.limit, "限制 limit", low=0.0, high=1.0))
        elif self.limit is not None:
            raise PolicyError(f"{self.code} 的 kind 不接受 limit")
        if self.kind in {RestrictionKind.EXCLUDE_SECURITY, RestrictionKind.EXCLUDE_INDUSTRY}:
            if not isinstance(self.scope, str) or not self.scope.strip():
                raise PolicyError(f"{self.code} 排除范围不能为空")
            items = [item.strip() for item in self.scope.split(",") if item.strip()]
            if not items:
                raise PolicyError(f"{self.code} 排除范围不能为空")
            object.__setattr__(self, "scope", ", ".join(items))

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "kind": self.kind.value,
            "description": self.description,
            "limit": self.limit,
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Restriction:
        return cls(
            code=str(payload["code"]),
            kind=payload["kind"],
            description=str(payload["description"]),
            limit=payload.get("limit"),
            scope=payload.get("scope"),
        )


@dataclass(frozen=True)
class InvestmentPolicyStatement:
    ips_id: str
    version: int
    effective_date: date
    base_currency: str
    risk_capacity: int
    risk_willingness: int
    max_drawdown: float
    target_return: float
    horizon_years: float
    objectives: tuple[IpsObjective, ...]
    liquidity_needs: tuple[LiquidityNeed, ...]
    restrictions: tuple[Restriction, ...]
    status: IpsStatus = IpsStatus.DRAFT
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    created_by: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "ips_id", _text(self.ips_id, "ips_id"))
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise PolicyError(f"IPS version 必须是正整数：{self.version!r}")
        object.__setattr__(self, "effective_date", _date(self.effective_date, "effective_date"))
        object.__setattr__(self, "base_currency", validate_currency(self.base_currency))
        for label, value in (("risk_capacity", self.risk_capacity), ("risk_willingness", self.risk_willingness)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 5:
                raise PolicyError(f"{label} 必须是 1-5 的整数：{value!r}")
        object.__setattr__(self, "max_drawdown", _num(self.max_drawdown, "max_drawdown", low=0.0, high=1.0))
        if self.max_drawdown <= 0:
            raise PolicyError("max_drawdown 必须大于 0")
        object.__setattr__(self, "target_return", _num(self.target_return, "target_return", low=0.0, high=0.5))
        object.__setattr__(self, "horizon_years", _num(self.horizon_years, "horizon_years", positive=True))
        objectives = tuple(self.objectives)
        if not objectives:
            raise PolicyError("IPS 至少需要一个目标")
        if len({item.goal_id for item in objectives}) != len(objectives):
            raise PolicyError("IPS 目标 goal_id 不能重复")
        object.__setattr__(self, "objectives", objectives)
        liquidity = tuple(self.liquidity_needs)
        if not liquidity:
            raise PolicyError("IPS 至少需要一个流动性需求")
        object.__setattr__(self, "liquidity_needs", liquidity)
        restrictions = tuple(self.restrictions)
        if not restrictions:
            raise PolicyError("IPS 至少需要一条限制")
        if len({item.code for item in restrictions}) != len(restrictions):
            raise PolicyError("IPS 限制 code 不能重复")
        object.__setattr__(self, "restrictions", restrictions)
        object.__setattr__(self, "status", _enum(self.status, IpsStatus, "IPS status"))
        object.__setattr__(self, "created_at", _utc(self.created_at))

    @property
    def risk_score(self) -> float:
        return (self.risk_capacity + self.risk_willingness) / 2

    @property
    def risk_label(self) -> str:
        if self.risk_score <= 2:
            return "稳健"
        if self.risk_score <= 3.5:
            return "平衡"
        return "进取"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "ips_id": self.ips_id,
            "version": self.version,
            "effective_date": self.effective_date.isoformat(),
            "base_currency": self.base_currency,
            "risk_capacity": self.risk_capacity,
            "risk_willingness": self.risk_willingness,
            "max_drawdown": self.max_drawdown,
            "target_return": self.target_return,
            "horizon_years": self.horizon_years,
            "objectives": [item.to_dict() for item in self.objectives],
            "liquidity_needs": [item.to_dict() for item in self.liquidity_needs],
            "restrictions": [item.to_dict() for item in self.restrictions],
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "created_by": self.created_by,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> InvestmentPolicyStatement:
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise PolicyError(f"IPS schema_version 必须是 {SCHEMA_VERSION}：{payload.get('schema_version')!r}")
        return cls(
            ips_id=str(payload["ips_id"]),
            version=int(payload["version"]),
            effective_date=date.fromisoformat(str(payload["effective_date"])),
            base_currency=str(payload["base_currency"]),
            risk_capacity=int(payload["risk_capacity"]),
            risk_willingness=int(payload["risk_willingness"]),
            max_drawdown=payload["max_drawdown"],
            target_return=payload["target_return"],
            horizon_years=payload["horizon_years"],
            objectives=tuple(IpsObjective.from_dict(item) for item in payload.get("objectives", [])),
            liquidity_needs=tuple(LiquidityNeed.from_dict(item) for item in payload.get("liquidity_needs", [])),
            restrictions=tuple(Restriction.from_dict(item) for item in payload.get("restrictions", [])),
            status=payload.get("status", IpsStatus.DRAFT.value),
            created_at=datetime.fromisoformat(str(payload.get("created_at", datetime.now(UTC).isoformat()))),
            created_by=str(payload.get("created_by", "")),
            notes=str(payload.get("notes", "")),
        )

    def explain(self) -> str:
        objectives = "；".join(
            f"{item.description}（{item.target_amount:,.0f} {item.currency}，{item.target_date.isoformat()}）"
            for item in self.objectives
        )
        liquidity = "；".join(
            f"{item.label} {item.amount:,.0f} {item.currency} / {item.within_days} 天内"
            for item in self.liquidity_needs
        )
        restrictions = "；".join(item.description for item in self.restrictions)
        lines = [
            f"IPS {self.ips_id} v{self.version}（生效 {self.effective_date.isoformat()}，{self.status.value}）",
            (
                f"风险能力 {self.risk_capacity}/5、意愿 {self.risk_willingness}/5（{self.risk_label}）；"
                f"目标年化 {_pct(self.target_return)}，期限 {self.horizon_years:g} 年，"
                f"最大回撤 {_pct(self.max_drawdown)}。"
            ),
            f"目标：{objectives}",
            f"流动性：{liquidity}",
            f"限制：{restrictions}",
        ]
        if self.notes:
            lines.append(f"备注：{self.notes}")
        return "\n".join(lines)


@dataclass(frozen=True)
class IpsDiff:
    from_version: int
    to_version: int
    changes: tuple[str, ...]

    def explain(self) -> str:
        if not self.changes:
            return f"IPS v{self.from_version} → v{self.to_version} 无字段变化"
        return f"IPS v{self.from_version} → v{self.to_version}：" + "；".join(self.changes)

    def to_dict(self) -> dict[str, Any]:
        return {"from_version": self.from_version, "to_version": self.to_version, "changes": list(self.changes)}


@dataclass
class IpsBook:
    """同一份 IPS 的版本链；旧版本保留，只有一份 active。"""

    ips_id: str
    versions: dict[int, InvestmentPolicyStatement] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.ips_id = _text(self.ips_id, "ips_id")

    def add(self, ips: InvestmentPolicyStatement, *, activate: bool = False) -> InvestmentPolicyStatement:
        if ips.ips_id != self.ips_id:
            raise IpsVersionError(f"IPS id 不匹配：{ips.ips_id} != {self.ips_id}")
        if ips.version in self.versions:
            raise IpsVersionError(f"IPS 版本已存在：v{ips.version}")
        if self.versions:
            latest = self.versions[max(self.versions)]
            if ips.effective_date < latest.effective_date:
                raise IpsVersionError(
                    f"IPS v{ips.version} 生效日 {ips.effective_date} 早于 v{latest.version} {latest.effective_date}"
                )
        if activate or ips.status is IpsStatus.ACTIVE:
            for version, item in list(self.versions.items()):
                if item.status is IpsStatus.ACTIVE:
                    self.versions[version] = replace(item, status=IpsStatus.RETIRED)
            ips = replace(ips, status=IpsStatus.ACTIVE)
        self.versions[ips.version] = ips
        return ips

    def get(self, version: int) -> InvestmentPolicyStatement:
        try:
            return self.versions[version]
        except KeyError as exc:
            raise IpsVersionError(f"IPS 版本不存在：v{version}") from exc

    def activate(self, version: int) -> InvestmentPolicyStatement:
        self.get(version)
        for number, item in list(self.versions.items()):
            self.versions[number] = replace(item, status=IpsStatus.ACTIVE if number == version else IpsStatus.RETIRED)
        return self.versions[version]

    def current(self) -> InvestmentPolicyStatement | None:
        """返回唯一生效版本；没有 active 时返回 None，绝不把草稿当生效政策。"""
        active = [item for item in self.versions.values() if item.status is IpsStatus.ACTIVE]
        if len(active) > 1:
            raise IpsVersionError("IPS 存在多个 active 版本")
        return active[0] if active else None

    def history(self) -> tuple[InvestmentPolicyStatement, ...]:
        return tuple(self.versions[number] for number in sorted(self.versions))

    def diff(self, from_version: int, to_version: int) -> IpsDiff:
        old = self.get(from_version)
        new = self.get(to_version)
        changes: list[str] = []
        fields = (
            ("effective_date", "生效日", _fmt),
            ("base_currency", "本位币", _fmt),
            ("risk_capacity", "风险能力", _fmt),
            ("risk_willingness", "风险意愿", _fmt),
            ("max_drawdown", "最大回撤", _pct),
            ("target_return", "目标年化", _pct),
            ("horizon_years", "期限（年）", _fmt),
            ("status", "状态", lambda value: value.value),
        )
        for name, label, formatter in fields:
            before, after = getattr(old, name), getattr(new, name)
            if before != after:
                changes.append(f"{label} {formatter(before)} → {formatter(after)}")
        for label, key, old_items, new_items in (
            ("目标", "goal_id", old.objectives, new.objectives),
            ("流动性需求", "label", old.liquidity_needs, new.liquidity_needs),
            ("限制", "code", old.restrictions, new.restrictions),
        ):
            old_map = {getattr(item, key): item for item in old_items}
            new_map = {getattr(item, key): item for item in new_items}
            for item_key in sorted(set(old_map) | set(new_map)):
                if old_map.get(item_key) == new_map.get(item_key):
                    continue
                if item_key not in old_map:
                    changes.append(f"新增{label} {item_key}")
                elif item_key not in new_map:
                    changes.append(f"移除{label} {item_key}")
                else:
                    changes.append(f"修改{label} {item_key}")
        return IpsDiff(from_version, to_version, tuple(changes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "ips_id": self.ips_id,
            "versions": [self.versions[number].to_dict() for number in sorted(self.versions)],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> IpsBook:
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise PolicyError(f"IPS book schema_version 必须是 {SCHEMA_VERSION}：{payload.get('schema_version')!r}")
        book = cls(ips_id=str(payload["ips_id"]))
        for item in payload.get("versions", []):
            book.add(InvestmentPolicyStatement.from_dict(item))
        return book

    def save_json(self, path: str | Path) -> Path:
        return write_json_atomic(path, self.to_dict())

    @classmethod
    def load_json(cls, path: str | Path) -> IpsBook:
        return cls.from_dict(read_json(path))


@dataclass(frozen=True)
class SaaPolicy:
    """战略资产配置：目标权重 + 允许区间，必须覆盖四个桶。"""

    version: int
    effective_date: date
    base_currency: str
    targets: Mapping[SaaBucket, float]
    bands: Mapping[SaaBucket, tuple[float, float]]
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise PolicyError(f"SAA version 必须是正整数：{self.version!r}")
        object.__setattr__(self, "effective_date", _date(self.effective_date, "SAA effective_date"))
        object.__setattr__(self, "base_currency", validate_currency(self.base_currency))
        targets = {
            _enum(key, SaaBucket, "SAA 桶"): _num(value, f"SAA 目标 {key}", low=0.0, high=1.0)
            for key, value in dict(self.targets).items()
        }
        bands = {
            _enum(key, SaaBucket, "SAA 桶"): (
                _num(pair[0], f"SAA 下限 {key}", low=0.0, high=1.0),
                _num(pair[1], f"SAA 上限 {key}", low=0.0, high=1.0),
            )
            for key, pair in dict(self.bands).items()
        }
        missing = [bucket.value for bucket in BUCKET_ORDER if bucket not in targets]
        if missing:
            raise PolicyError(f"SAA 缺少桶：{missing}")
        missing = [bucket.value for bucket in BUCKET_ORDER if bucket not in bands]
        if missing:
            raise PolicyError(f"SAA 缺少区间：{missing}")
        total = sum(targets.values())
        if abs(total - 1.0) > TOL:
            raise PolicyError(f"SAA 目标权重合计必须为 1：{total:.6f}")
        for bucket, target in targets.items():
            low, high = bands[bucket]
            if low > high:
                raise PolicyError(f"SAA {bucket.value} 区间下限高于上限：{low} > {high}")
            if not low - TOL <= target <= high + TOL:
                raise PolicyError(f"SAA {bucket.value} 目标 {target} 不在区间 [{low}, {high}]")
        object.__setattr__(self, "targets", targets)
        object.__setattr__(self, "bands", bands)

    def explain(self) -> str:
        parts = []
        for bucket in BUCKET_ORDER:
            low, high = self.bands[bucket]
            parts.append(f"{bucket.value} {_pct(self.targets[bucket])}（{_pct(low)}–{_pct(high)}）")
        return f"SAA v{self.version} 自 {self.effective_date.isoformat()}：" + "；".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "effective_date": self.effective_date.isoformat(),
            "base_currency": self.base_currency,
            "targets": {bucket.value: value for bucket, value in self.targets.items()},
            "bands": {bucket.value: list(value) for bucket, value in self.bands.items()},
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SaaPolicy:
        return cls(
            version=int(payload["version"]),
            effective_date=date.fromisoformat(str(payload["effective_date"])),
            base_currency=str(payload["base_currency"]),
            targets=dict(payload["targets"].items()),
            bands={key: (value[0], value[1]) for key, value in payload["bands"].items()},
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class TaaTilt:
    """战术偏离：相对 SAA 的权重加减，必须给出逐桶理由。"""

    as_of: date
    horizon: str
    confidence: int
    tilts: Mapping[SaaBucket, float]
    rationale: Mapping[SaaBucket, str]
    author: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", _date(self.as_of, "TAA as_of"))
        object.__setattr__(self, "horizon", _text(self.horizon, "TAA horizon"))
        if not isinstance(self.confidence, int) or isinstance(self.confidence, bool) or not 1 <= self.confidence <= 5:
            raise PolicyError(f"TAA confidence 必须是 1-5：{self.confidence!r}")
        tilts = {
            _enum(key, SaaBucket, "TAA 桶"): _num(value, f"TAA 偏离 {key}", low=-1.0, high=1.0)
            for key, value in dict(self.tilts).items()
        }
        missing = [bucket.value for bucket in BUCKET_ORDER if bucket not in tilts]
        if missing:
            raise PolicyError(f"TAA 缺少桶（可用 0 表示不偏离）：{missing}")
        total = sum(tilts.values())
        if abs(total) > TOL:
            raise PolicyError(f"TAA 偏离合计必须为 0：{total:.6f}")
        rationale = {
            _enum(key, SaaBucket, "TAA 理由桶"): _text(value, f"TAA 理由 {key}")
            for key, value in dict(self.rationale).items()
        }
        for bucket in BUCKET_ORDER:
            if abs(tilts[bucket]) > TOL and bucket not in rationale:
                raise PolicyError(f"TAA {bucket.value} 有偏离但缺少理由")
        object.__setattr__(self, "tilts", tilts)
        object.__setattr__(self, "rationale", rationale)

    def apply(self, saa: SaaPolicy, *, enforce_bands: bool = True) -> Mapping[SaaBucket, float]:
        effective = {bucket: saa.targets[bucket] + self.tilts[bucket] for bucket in BUCKET_ORDER}
        for bucket, weight in effective.items():
            if weight < -TOL or weight > 1 + TOL:
                raise PolicyBandError(f"TAA 后 {bucket.value} 权重越界：{weight:.6f}")
        if abs(sum(effective.values()) - 1.0) > TOL:
            raise PolicyBandError(f"TAA 后权重合计不为 1：{sum(effective.values()):.6f}")
        if enforce_bands:
            breaches = []
            for bucket in BUCKET_ORDER:
                low, high = saa.bands[bucket]
                if not low - TOL <= effective[bucket] <= high + TOL:
                    breaches.append(f"{bucket.value}={effective[bucket]:.2%}（区间 {low:.2%}–{high:.2%}）")
            if breaches:
                raise PolicyBandError("TAA 突破 SAA 区间：" + "；".join(breaches))
        return effective

    def explain(self, saa: SaaPolicy | None = None) -> str:
        parts = [
            f"{bucket.value} {self.tilts[bucket]:+.2%}：{self.rationale[bucket]}"
            for bucket in BUCKET_ORDER
            if abs(self.tilts[bucket]) > TOL
        ]
        if saa is not None:
            effective = self.apply(saa, enforce_bands=False)
            parts.append("生效权重 " + "，".join(f"{bucket.value} {_pct(effective[bucket])}" for bucket in BUCKET_ORDER))
        return f"TAA {self.as_of.isoformat()}（{self.horizon}，置信 {self.confidence}/5）：" + "；".join(parts)


@dataclass(frozen=True)
class RebalanceRule:
    rule_id: str
    kind: RebalanceKind
    threshold: float = 0.05
    calendar_months: tuple[int, ...] = (3, 6, 9, 12)
    day_of_month: int = 15
    min_trade_value: float = 10_000.0
    cost_bps: float = 5.0
    max_turnover: float | None = None
    tax_aware: bool = True
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "rule_id", _text(self.rule_id, "再平衡 rule_id"))
        object.__setattr__(self, "kind", _enum(self.kind, RebalanceKind, "再平衡 kind"))
        object.__setattr__(self, "threshold", _num(self.threshold, "threshold", low=0.0, high=1.0))
        months = tuple(dict.fromkeys(int(month) for month in self.calendar_months))
        if not months or any(month < 1 or month > 12 for month in months):
            raise PolicyError(f"calendar_months 必须是 1-12：{self.calendar_months!r}")
        object.__setattr__(self, "calendar_months", tuple(sorted(months)))
        if not isinstance(self.day_of_month, int) or isinstance(self.day_of_month, bool) or not 1 <= self.day_of_month <= 28:
            raise PolicyError(f"day_of_month 必须在 1-28：{self.day_of_month!r}")
        object.__setattr__(self, "min_trade_value", _num(self.min_trade_value, "min_trade_value", low=0.0))
        object.__setattr__(self, "cost_bps", _num(self.cost_bps, "cost_bps", low=0.0))
        if self.max_turnover is not None:
            object.__setattr__(self, "max_turnover", _num(self.max_turnover, "max_turnover", low=0.0, high=1.0))

    def is_due(self, as_of: date, last_rebalanced: date | None = None) -> bool:
        if self.kind not in {RebalanceKind.CALENDAR, RebalanceKind.HYBRID}:
            return False
        if as_of.month not in self.calendar_months:
            return False
        if last_rebalanced is not None and (last_rebalanced.year, last_rebalanced.month) == (as_of.year, as_of.month):
            return False
        return as_of.day >= self.day_of_month

    def explain(self) -> str:
        if self.kind is RebalanceKind.THRESHOLD:
            timing = f"任一桶偏离目标 ≥ {_pct(self.threshold)} 时触发"
        elif self.kind is RebalanceKind.CALENDAR:
            timing = f"每年 {','.join(str(month) for month in self.calendar_months)} 月 {self.day_of_month} 日后触发"
        else:
            timing = (
                f"每年 {','.join(str(month) for month in self.calendar_months)} 月 {self.day_of_month} 日后，"
                f"或任一桶偏离 ≥ {_pct(self.threshold)} 时触发"
            )
        extra = [f"单笔下限 {self.min_trade_value:,.0f}", f"成本 {self.cost_bps:g} bps"]
        if self.max_turnover is not None:
            extra.append(f"最大换手 {_pct(self.max_turnover)}")
        if self.tax_aware:
            extra.append("税优账户优先")
        return f"再平衡 {self.rule_id}：{timing}；" + "；".join(extra)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "kind": self.kind.value,
            "threshold": self.threshold,
            "calendar_months": list(self.calendar_months),
            "day_of_month": self.day_of_month,
            "min_trade_value": self.min_trade_value,
            "cost_bps": self.cost_bps,
            "max_turnover": self.max_turnover,
            "tax_aware": self.tax_aware,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> RebalanceRule:
        return cls(
            rule_id=str(payload["rule_id"]),
            kind=payload["kind"],
            threshold=payload.get("threshold", 0.05),
            calendar_months=tuple(payload.get("calendar_months", (3, 6, 9, 12))),
            day_of_month=int(payload.get("day_of_month", 15)),
            min_trade_value=payload.get("min_trade_value", 10_000.0),
            cost_bps=payload.get("cost_bps", 5.0),
            max_turnover=payload.get("max_turnover"),
            tax_aware=bool(payload.get("tax_aware", True)),
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class AllocationPolicy:
    """SAA + 可选 TAA + 再平衡规则的完整配置，可 JSON 保存与解释。"""

    policy_id: str
    saa: SaaPolicy
    rebalance: RebalanceRule
    taa: TaaTilt | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "policy_id", _text(self.policy_id, "policy_id"))
        if self.taa is not None and self.taa.as_of < self.saa.effective_date:
            raise PolicyError("TAA 日期不能早于 SAA 生效日")
        object.__setattr__(self, "created_at", _utc(self.created_at))

    def effective_targets(self, *, enforce_bands: bool = True) -> Mapping[SaaBucket, float]:
        if self.taa is None:
            return {bucket: self.saa.targets[bucket] for bucket in BUCKET_ORDER}
        return self.taa.apply(self.saa, enforce_bands=enforce_bands)

    def explain(self) -> str:
        lines = [f"配置 {self.policy_id}", self.saa.explain()]
        if self.taa is not None:
            lines.append(self.taa.explain(self.saa))
        lines.append(self.rebalance.explain())
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "policy_id": self.policy_id,
            "saa": self.saa.to_dict(),
            "taa": (
                None
                if self.taa is None
                else {
                    "as_of": self.taa.as_of.isoformat(),
                    "horizon": self.taa.horizon,
                    "confidence": self.taa.confidence,
                    "tilts": {bucket.value: value for bucket, value in self.taa.tilts.items()},
                    "rationale": {bucket.value: value for bucket, value in self.taa.rationale.items()},
                    "author": self.taa.author,
                    "notes": self.taa.notes,
                }
            ),
            "rebalance": self.rebalance.to_dict(),
            "created_at": self.created_at.isoformat(),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> AllocationPolicy:
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise PolicyError(f"配置 schema_version 必须是 {SCHEMA_VERSION}：{payload.get('schema_version')!r}")
        raw_taa = payload.get("taa")
        taa = None
        if raw_taa is not None:
            taa = TaaTilt(
                as_of=date.fromisoformat(str(raw_taa["as_of"])),
                horizon=str(raw_taa["horizon"]),
                confidence=int(raw_taa["confidence"]),
                tilts=dict(raw_taa["tilts"]),
                rationale=dict(raw_taa["rationale"]),
                author=str(raw_taa.get("author", "")),
                notes=str(raw_taa.get("notes", "")),
            )
        return cls(
            policy_id=str(payload["policy_id"]),
            saa=SaaPolicy.from_dict(payload["saa"]),
            taa=taa,
            rebalance=RebalanceRule.from_dict(payload["rebalance"]),
            created_at=datetime.fromisoformat(str(payload.get("created_at", datetime.now(UTC).isoformat()))),
            notes=str(payload.get("notes", "")),
        )

    def save_json(self, path: str | Path) -> Path:
        return write_json_atomic(path, self.to_dict())

    @classmethod
    def load_json(cls, path: str | Path) -> AllocationPolicy:
        return cls.from_dict(read_json(path))


def _validate_policy_as_of(policy: AllocationPolicy, as_of: date, label: str = "估值日") -> None:
    """禁止用估值日之后才生效的 SAA/TAA 做历史复盘。"""
    if policy.saa.effective_date > as_of:
        raise PolicyError(f"SAA 生效日 {policy.saa.effective_date} 晚于{label} {as_of}，拒绝前视")
    if policy.taa is not None and policy.taa.as_of > as_of:
        raise PolicyError(f"TAA 日期 {policy.taa.as_of} 晚于{label} {as_of}，拒绝前视")


@dataclass(frozen=True)
class RebalanceTrade:
    bucket: SaaBucket
    current_weight: float
    target_weight: float
    current_value: float
    target_value: float
    trade_value: float
    action: str
    reason: str

    @property
    def signed_value(self) -> float:
        return self.trade_value if self.action == "buy" else -self.trade_value

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket.value,
            "current_weight": self.current_weight,
            "target_weight": self.target_weight,
            "current_value": self.current_value,
            "target_value": self.target_value,
            "trade_value": self.trade_value,
            "signed_value": self.signed_value,
            "action": self.action,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RebalanceProposal:
    as_of: date
    total_value: float
    trigger: str | None
    trigger_detail: str
    current_weights: Mapping[SaaBucket, float]
    target_weights: Mapping[SaaBucket, float]
    trades: tuple[RebalanceTrade, ...]
    skipped: tuple[str, ...]
    estimated_cost: float
    gross_trade_value: float

    @property
    def triggered(self) -> bool:
        return self.trigger is not None

    def explain(self) -> str:
        if self.trigger is None:
            return f"{self.as_of.isoformat()} 未触发再平衡：{self.trigger_detail}"
        if not self.trades:
            return f"{self.as_of.isoformat()} 触发再平衡（{self.trigger_detail}），但无满足最小交易额的调整"
        lines = [f"{self.as_of.isoformat()} 再平衡建议（{self.trigger_detail}）："]
        for trade in self.trades:
            lines.append(
                f"- {trade.bucket.value} {trade.action} {trade.trade_value:,.0f}"
                f"（{trade.current_weight:.2%} → {trade.target_weight:.2%}）：{trade.reason}"
            )
        lines.append(f"合计换手 {self.gross_trade_value:,.0f}，估算成本 {self.estimated_cost:,.0f}")
        if self.skipped:
            lines.append("未调整：" + "；".join(self.skipped))
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "total_value": self.total_value,
            "trigger": self.trigger,
            "trigger_detail": self.trigger_detail,
            "current_weights": {bucket.value: value for bucket, value in self.current_weights.items()},
            "target_weights": {bucket.value: value for bucket, value in self.target_weights.items()},
            "trades": [item.to_dict() for item in self.trades],
            "skipped": list(self.skipped),
            "estimated_cost": self.estimated_cost,
            "gross_trade_value": self.gross_trade_value,
        }


def propose_rebalance(
    report: ValuationReport,
    policy: AllocationPolicy,
    *,
    as_of: date | None = None,
    last_rebalanced: date | None = None,
    force: bool = False,
) -> RebalanceProposal:
    """按规则生成逐桶建议；只产出建议，不写交易。"""
    proposal_date = _date(as_of, "as_of") if as_of is not None else report.as_of
    _validate_policy_as_of(policy, min(report.as_of, proposal_date))
    current_weights = {bucket: report.bucket_weight(bucket) for bucket in BUCKET_ORDER}
    target_weights = dict(policy.effective_targets())
    rule = policy.rebalance
    total = report.total_value
    trigger: str | None = None
    detail = ""

    if force:
        trigger, detail = "manual", "人工强制再平衡"
    elif rule.kind in {RebalanceKind.CALENDAR, RebalanceKind.HYBRID} and rule.is_due(proposal_date, last_rebalanced):
        trigger, detail = "calendar", f"日历规则（{proposal_date.isoformat()}）"
    elif rule.kind in {RebalanceKind.THRESHOLD, RebalanceKind.HYBRID}:
        deviation = max((abs(current_weights[bucket] - target_weights[bucket]) for bucket in BUCKET_ORDER), default=0.0)
        if deviation >= rule.threshold:
            trigger, detail = "threshold", f"最大偏离 {deviation:.2%} ≥ 阈值 {rule.threshold:.2%}"
        else:
            detail = f"最大偏离 {deviation:.2%} < 阈值 {rule.threshold:.2%}"
    else:
        detail = "未到日历再平衡日"

    if trigger is None or total <= 0:
        return RebalanceProposal(
            as_of=proposal_date,
            total_value=total,
            trigger=trigger,
            trigger_detail=detail,
            current_weights=current_weights,
            target_weights=target_weights,
            trades=(),
            skipped=(),
            estimated_cost=0.0,
            gross_trade_value=0.0,
        )

    trades: list[RebalanceTrade] = []
    skipped: list[str] = []
    for bucket in BUCKET_ORDER:
        current_value = current_weights[bucket] * total
        target_value = target_weights[bucket] * total
        delta = target_value - current_value
        if abs(delta) < TOL:
            continue
        if not force and abs(delta) < rule.min_trade_value:
            skipped.append(f"{bucket.value} 需调整 {delta:+,.0f}，低于单笔下限 {rule.min_trade_value:,.0f}")
            continue
        action = "buy" if delta > 0 else "sell"
        reason = (
            f"低配 {target_weights[bucket] - current_weights[bucket]:+.2%}"
            if delta > 0
            else f"超配 {current_weights[bucket] - target_weights[bucket]:+.2%}"
        )
        trades.append(
            RebalanceTrade(
                bucket=bucket,
                current_weight=current_weights[bucket],
                target_weight=target_weights[bucket],
                current_value=current_value,
                target_value=target_value,
                trade_value=abs(delta),
                action=action,
                reason=reason,
            )
        )

    gross = sum(item.trade_value for item in trades)
    if rule.max_turnover is not None and total > 0 and gross / total > rule.max_turnover:
        scale = (rule.max_turnover * total) / gross
        trades = [replace(item, trade_value=item.trade_value * scale) for item in trades]
        skipped.append(f"受最大换手 {rule.max_turnover:.2%} 约束，交易额按 {scale:.2%} 缩减")
        gross = sum(item.trade_value for item in trades)

    return RebalanceProposal(
        as_of=proposal_date,
        total_value=total,
        trigger=trigger,
        trigger_detail=detail,
        current_weights=current_weights,
        target_weights=target_weights,
        trades=tuple(trades),
        skipped=tuple(skipped),
        estimated_cost=gross * rule.cost_bps / 10_000.0,
        gross_trade_value=gross,
    )


@dataclass(frozen=True)
class IpsAlert:
    code: str
    severity: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "message": self.message}


@dataclass(frozen=True)
class IpsCheck:
    as_of: date
    passed: bool
    alerts: tuple[IpsAlert, ...]
    liquidity_needs_total: float
    liquidity_coverage: float
    liquidity_by_horizon: Mapping[str, float] = field(default_factory=dict)

    def explain(self) -> str:
        if not self.alerts:
            return f"{self.as_of.isoformat()} IPS 检查通过；流动性覆盖 {self.liquidity_coverage:.2f}x"
        lines = [f"{self.as_of.isoformat()} IPS 检查：{'通过' if self.passed else '未通过'}"]
        lines.extend(f"- [{item.severity}] {item.message}" for item in self.alerts)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "passed": self.passed,
            "alerts": [item.to_dict() for item in self.alerts],
            "liquidity_needs_total": self.liquidity_needs_total,
            "liquidity_coverage": self.liquidity_coverage,
            "liquidity_by_horizon": dict(sorted(self.liquidity_by_horizon.items())),
        }


def evaluate_ips(
    report: ValuationReport,
    ips: InvestmentPolicyStatement,
    policy: AllocationPolicy | None = None,
    *,
    drawdown: float | None = None,
) -> IpsCheck:
    """检查回撤、流动性、单券/单发行人、排除项与 SAA 区间。"""
    if policy is not None:
        _validate_policy_as_of(policy, report.as_of)
    alerts: list[IpsAlert] = []
    total = report.total_value
    needs_total = sum(
        convert_currency(item.amount, item.currency, report.base_currency, report.fx_rates)
        for item in ips.liquidity_needs
    )
    coverage = report.cash_value / needs_total if needs_total > 0 else 1.0
    liquidity_by_horizon: dict[str, float] = {}
    if ips.liquidity_needs:
        for horizon in sorted({item.within_days for item in ips.liquidity_needs}):
            horizon_need = sum(
                convert_currency(item.amount, item.currency, report.base_currency, report.fx_rates)
                for item in ips.liquidity_needs
                if item.within_days <= horizon
            )
            horizon_coverage = report.cash_value / horizon_need if horizon_need > 0 else 1.0
            liquidity_by_horizon[f"{horizon}d"] = horizon_coverage
            if report.cash_value < horizon_need:
                alerts.append(
                    IpsAlert(
                        "LIQUIDITY_SHORTFALL",
                        "breach",
                        f"现金 {report.cash_value:,.0f} 低于 {horizon} 天累计流动性需求 "
                        f"{horizon_need:,.0f}（覆盖 {horizon_coverage:.2f}x）",
                    )
                )
    if drawdown is not None:
        magnitude = abs(float(drawdown))
        if magnitude > ips.max_drawdown:
            alerts.append(
                IpsAlert("DRAWDOWN_BREACH", "breach", f"当前回撤 {magnitude:.2%} 超过 IPS 上限 {ips.max_drawdown:.2%}")
            )

    for restriction in ips.restrictions:
        if restriction.kind is RestrictionKind.MAX_SINGLE_SECURITY:
            limit = restriction.limit or 0.0
            security_values: dict[str, float] = {}
            for position in report.positions:
                security_values[position.ts_code] = security_values.get(position.ts_code, 0.0) + position.base_value
            for ts_code, value in sorted(security_values.items()):
                weight = value / total if total > 0 else 0.0
                if weight > limit + TOL:
                    alerts.append(
                        IpsAlert(
                            "MAX_SINGLE_SECURITY",
                            "breach",
                            f"{ts_code} 跨账户合计权重 {weight:.2%} 超过单券上限 {limit:.2%}",
                        )
                    )
        elif restriction.kind is RestrictionKind.MAX_SINGLE_ISSUER:
            limit = restriction.limit or 0.0
            issuer_values: dict[str, float] = {}
            for position in report.positions:
                issuer = position.issuer or position.ts_code
                issuer_values[issuer] = issuer_values.get(issuer, 0.0) + position.base_value
            for issuer, value in sorted(issuer_values.items()):
                weight = value / total if total > 0 else 0.0
                if weight > limit + TOL:
                    alerts.append(
                        IpsAlert(
                            "MAX_SINGLE_ISSUER",
                            "breach",
                            f"发行人 {issuer} 权重 {weight:.2%} 超过上限 {limit:.2%}",
                        )
                    )
        elif restriction.kind is RestrictionKind.EXCLUDE_SECURITY:
            excluded = {item.strip().upper() for item in (restriction.scope or "").split(",") if item.strip()}
            for position in report.positions:
                if position.ts_code.upper() in excluded:
                    alerts.append(IpsAlert("EXCLUDED_SECURITY", "breach", f"持有 IPS 排除证券 {position.ts_code}"))
        elif restriction.kind is RestrictionKind.EXCLUDE_INDUSTRY:
            excluded = {item.strip() for item in (restriction.scope or "").split(",") if item.strip()}
            for position in report.positions:
                if position.industry and position.industry in excluded:
                    alerts.append(
                        IpsAlert(
                            "EXCLUDED_INDUSTRY",
                            "breach",
                            f"{position.ts_code} 属于 IPS 排除行业 {position.industry}",
                        )
                    )
        elif restriction.kind is RestrictionKind.NO_DERIVATIVES:
            for position in report.positions:
                if position.is_derivative:
                    alerts.append(IpsAlert("NO_DERIVATIVES", "breach", f"持有 IPS 禁止的衍生品 {position.ts_code}"))
        elif restriction.kind is RestrictionKind.NO_LEVERAGE:
            for position in report.positions:
                if position.is_derivative:
                    alerts.append(
                        IpsAlert("NO_LEVERAGE", "breach", f"持有杠杆/衍生品 {position.ts_code}，违反不杠杆限制")
                    )
        elif restriction.kind is RestrictionKind.OTHER:
            alerts.append(
                IpsAlert(
                    "UNSUPPORTED_RESTRICTION",
                    "unsupported",
                    f"限制 {restriction.code} 为 other，系统无法自动验证，需人工复核",
                )
            )
        else:  # pragma: no cover - 新增 RestrictionKind 时必须显式实现
            alerts.append(
                IpsAlert(
                    "UNSUPPORTED_RESTRICTION",
                    "unsupported",
                    f"限制 {restriction.code} 的类型 {restriction.kind.value} 暂无自动检查",
                )
            )

    if policy is not None:
        for bucket in BUCKET_ORDER:
            low, high = policy.saa.bands[bucket]
            weight = report.bucket_weight(bucket)
            if weight < low - TOL or weight > high + TOL:
                alerts.append(
                    IpsAlert(
                        "SAA_BAND",
                        "warning",
                        f"{bucket.value} 当前 {weight:.2%} 偏离 SAA 区间 {low:.2%}–{high:.2%}",
                    )
                )
    passed = not any(item.severity in {"breach", "unsupported"} for item in alerts)
    return IpsCheck(
        as_of=report.as_of,
        passed=passed,
        alerts=tuple(alerts),
        liquidity_needs_total=needs_total,
        liquidity_coverage=coverage,
        liquidity_by_horizon=liquidity_by_horizon,
    )


@dataclass(frozen=True)
class AdvisorContext:
    """Today / Portfolio / Decision 的统一只读上下文。"""

    portfolio: PortfolioContext
    ips: InvestmentPolicyStatement
    policy: AllocationPolicy
    rebalance: RebalanceProposal
    ips_check: IpsCheck

    @property
    def as_of(self) -> date:
        return self.portfolio.as_of

    @property
    def total_value(self) -> float:
        return self.portfolio.total_value

    @property
    def base_currency(self) -> str:
        return self.portfolio.base_currency

    @property
    def source(self) -> str:
        return self.portfolio.source

    def explain(self) -> str:
        return "\n\n".join(
            (
                (
                    f"{self.portfolio.book_name}｜{self.as_of.isoformat()}｜总资产 "
                    f"{self.total_value:,.0f} {self.base_currency}（行情来源 {self.source}）"
                ),
                self.ips.explain(),
                self.policy.explain(),
                self.ips_check.explain(),
                self.rebalance.explain(),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "portfolio": self.portfolio.to_dict(),
            "ips": {
                "ips_id": self.ips.ips_id,
                "version": self.ips.version,
                "status": self.ips.status.value,
                "effective_date": self.ips.effective_date.isoformat(),
                "risk_label": self.ips.risk_label,
                "risk_capacity": self.ips.risk_capacity,
                "risk_willingness": self.ips.risk_willingness,
                "max_drawdown": self.ips.max_drawdown,
                "target_return": self.ips.target_return,
                "horizon_years": self.ips.horizon_years,
            },
            "policy": {
                "policy_id": self.policy.policy_id,
                "effective_targets": {
                    bucket.value: value for bucket, value in self.policy.effective_targets().items()
                },
                "explanation": self.policy.explain(),
            },
            "rebalance": self.rebalance.to_dict(),
            "ips_check": self.ips_check.to_dict(),
        }


def build_advisor_context(
    book: SecuritiesBook,
    snapshot: Any,
    ips_book: IpsBook,
    policy: AllocationPolicy,
    *,
    as_of: date | None = None,
    allow_demo: bool = False,
    last_rebalanced: date | None = None,
    drawdown: float | None = None,
) -> AdvisorContext:
    """资产模型 + IPS + SAA/TAA + 再平衡 + 约束检查的统一入口。"""
    report = book.valuate(snapshot, as_of=as_of, allow_demo=allow_demo)
    ips = ips_book.current()
    if ips is None:
        raise PolicyError("IPS 账本为空或没有生效版本，请先 activate IPS 版本")
    if ips.status is not IpsStatus.ACTIVE:
        raise PolicyError(f"IPS v{ips.version} 不是 ACTIVE 状态，不能用于合规检查")
    _validate_policy_as_of(policy, report.as_of)
    portfolio = build_portfolio_context(book, report)
    rebalance = propose_rebalance(report, policy, as_of=report.as_of, last_rebalanced=last_rebalanced)
    check = evaluate_ips(report, ips, policy, drawdown=drawdown)
    return AdvisorContext(portfolio=portfolio, ips=ips, policy=policy, rebalance=rebalance, ips_check=check)


# ---------------------------------------------------------------------------
# 示例家族 IPS / 配置：与 model.demo_family() 的目标 ID 对齐。
# ---------------------------------------------------------------------------
_DEMO_CREATED_AT = datetime(2026, 12, 1, tzinfo=UTC)


def demo_ips(*, version: int = 1, status: IpsStatus = IpsStatus.ACTIVE) -> InvestmentPolicyStatement:
    return InvestmentPolicyStatement(
        ips_id="demo-ips",
        version=version,
        effective_date=date(2026, 12, 1),
        base_currency="CNY",
        risk_capacity=4,
        risk_willingness=3,
        max_drawdown=0.18,
        target_return=0.07,
        horizon_years=12.0,
        objectives=(
            IpsObjective("demo-goal-retire", "退休储备", 20_000_000, "CNY", date(2038, 12, 31), 1),
            IpsObjective("demo-goal-edu", "子女教育", 3_000_000, "CNY", date(2032, 9, 1), 2),
            IpsObjective("demo-goal-liquidity", "家庭流动性", 2_000_000, "CNY", date(2027, 12, 31), 1),
        ),
        liquidity_needs=(
            LiquidityNeed("一年内家庭支出", 400_000, "CNY", 365),
            LiquidityNeed("应急备用金", 100_000, "CNY", 30),
        ),
        restrictions=(
            Restriction("single-security", RestrictionKind.MAX_SINGLE_SECURITY, "单只证券不超过 30%", 0.30),
            Restriction("single-issuer", RestrictionKind.MAX_SINGLE_ISSUER, "单一发行人不超过 35%", 0.35),
            Restriction("no-private", RestrictionKind.EXCLUDE_SECURITY, "不持有示例排除证券", scope="000002.SZ"),
            Restriction("no-gaming", RestrictionKind.EXCLUDE_INDUSTRY, "不持有博彩行业", scope="博彩"),
            Restriction("no-leverage", RestrictionKind.NO_LEVERAGE, "不使用杠杆"),
            Restriction("no-derivatives", RestrictionKind.NO_DERIVATIVES, "不持有衍生品"),
        ),
        status=status,
        created_at=_DEMO_CREATED_AT,
        created_by="demo",
        notes="示例 IPS，仅用于演示，不构成投资建议。",
    )


def demo_ips_book() -> IpsBook:
    book = IpsBook("demo-ips")
    book.add(demo_ips(), activate=True)
    return book


def demo_policy() -> AllocationPolicy:
    return AllocationPolicy(
        policy_id="demo-policy",
        saa=SaaPolicy(
            version=1,
            effective_date=date(2026, 12, 1),
            base_currency="CNY",
            targets={
                SaaBucket.EQUITY: 0.60,
                SaaBucket.FIXED_INCOME: 0.30,
                SaaBucket.CASH: 0.10,
                SaaBucket.OTHER: 0.00,
            },
            bands={
                SaaBucket.EQUITY: (0.50, 0.70),
                SaaBucket.FIXED_INCOME: (0.20, 0.40),
                SaaBucket.CASH: (0.05, 0.15),
                SaaBucket.OTHER: (0.00, 0.05),
            },
            notes="示例 SAA。",
        ),
        taa=TaaTilt(
            as_of=date(2026, 12, 1),
            horizon="1-3 个月",
            confidence=3,
            tilts={
                SaaBucket.EQUITY: 0.03,
                SaaBucket.FIXED_INCOME: -0.03,
                SaaBucket.CASH: 0.0,
                SaaBucket.OTHER: 0.0,
            },
            rationale={SaaBucket.EQUITY: "估值与流动性环境偏中性，小幅超配", SaaBucket.FIXED_INCOME: "久期风险上升，小幅低配"},
            author="demo",
        ),
        rebalance=RebalanceRule(
            rule_id="demo-rebalance",
            kind=RebalanceKind.HYBRID,
            threshold=0.05,
            calendar_months=(3, 6, 9, 12),
            day_of_month=15,
            min_trade_value=50_000,
            cost_bps=8,
            max_turnover=0.20,
        ),
        created_at=_DEMO_CREATED_AT,
    )


def demo_advisor_context() -> AdvisorContext:
    """示例家族的完整上下文；仅用于演示与测试。"""
    from astock.advisor.model import demo_family, demo_market_snapshot

    return build_advisor_context(
        demo_family(),
        demo_market_snapshot(),
        demo_ips_book(),
        demo_policy(),
        allow_demo=True,
    )
