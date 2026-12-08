"""高净值证券资产模型（plan-20261207-002 / ADR-019）。

边界
----
* 只建模 Tushare 可估值的证券资产：A 股、ETF、公募基金、债券，以及 Tushare
  有行情的港股/美股等；私募、房产、保险、信托、托管资产不在本模型内。
* 账户、成员、持仓、现金流、目标只做“录入 + 估值 + 统一上下文”，
  不自动下单，不代客操作。
* 估值只接受 ``source="tushare"`` 的行情快照；缺少行情时直接报错，
  绝不以成本价或手工价兜底。demo 数据单独标记 ``source="demo"``，
  只有显式 ``allow_demo=True`` 才可估值，避免示例数据混入生产。

设计要点
--------
* 金额/数量使用 ``float``，入口处统一做有限值与正负校验；展示层负责格式化。
* 多币种只用于证券账户与现金余额；估值时按快照里的 Tushare 汇率折算到
  组合本位币。
* 每个对象都提供 ``to_dict`` / ``from_dict``，整本账可 JSON 往返，便于
  Today / Portfolio / Decision 共享同一份上下文。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
TUSHARE_SOURCE = "tushare"
DEMO_SOURCE = "demo"

_ENTITY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_TS_CODE = re.compile(r"^[0-9A-Za-z]+\.(SH|SZ|BJ|HK|US|OF)$")
_FX_PAIR = re.compile(r"^[A-Z]{3}/[A-Z]{3}$")


class AdvisorModelError(ValueError):
    """资产模型校验或估值失败。"""


class DuplicateEntityError(AdvisorModelError):
    """同一账本内出现重复主键。"""


class UnknownEntityError(AdvisorModelError):
    """引用了不存在的成员/账户/证券/目标。"""


class ValuationError(AdvisorModelError):
    """估值失败（非 Tushare 行情、缺行情、缺汇率、时点前视等）。"""


class NonTushareQuoteError(ValuationError):
    """生产估值收到非 Tushare 行情。"""


class MissingQuoteError(ValuationError):
    """持仓缺少 Tushare 行情。"""

    def __init__(self, ts_code: str, as_of: date) -> None:
        super().__init__(f"{as_of.isoformat()} 缺少 {ts_code} 的 Tushare 行情，拒绝用成本价兜底")
        self.ts_code = ts_code
        self.as_of = as_of


class MissingFxRateError(ValuationError):
    """多币种折算缺少汇率。"""

    def __init__(self, source_currency: str, target_currency: str) -> None:
        super().__init__(f"缺少 {source_currency}/{target_currency} 汇率，无法折算到组合本位币")
        self.source_currency = source_currency
        self.target_currency = target_currency


class MemberRole(StrEnum):
    PRINCIPAL = "principal"
    SPOUSE = "spouse"
    CHILD = "child"
    DEPENDENT = "dependent"
    OTHER = "other"


class AccountTag(StrEnum):
    CORE = "core"
    RETIREMENT = "retirement"
    EDUCATION = "education"
    LIQUIDITY = "liquidity"
    OPPORTUNISTIC = "opportunistic"
    RESTRICTED = "restricted"
    TAXABLE = "taxable"
    TAX_DEFERRED = "tax_deferred"


class AssetClass(StrEnum):
    EQUITY = "equity"
    FIXED_INCOME = "fixed_income"
    FUND = "fund"
    ETF = "etf"
    OTHER = "other"


class SaaBucket(StrEnum):
    EQUITY = "equity"
    FIXED_INCOME = "fixed_income"
    CASH = "cash"
    OTHER = "other"


BUCKET_ORDER = tuple(SaaBucket)


class CashflowKind(StrEnum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    DIVIDEND = "dividend"
    INTEREST = "interest"
    FEE = "fee"
    BUY = "buy"
    SELL = "sell"
    FX = "fx"
    OTHER = "other"


EXTERNAL_CASHFLOW_KINDS = frozenset({CashflowKind.DEPOSIT, CashflowKind.WITHDRAWAL})


class GoalType(StrEnum):
    RETIREMENT = "retirement"
    EDUCATION = "education"
    LIQUIDITY = "liquidity"
    LEGACY = "legacy"
    OTHER = "other"


def validate_currency(value: str) -> str:
    """规范化并校验 ISO 4217 三字母币种。"""
    if not isinstance(value, str):
        raise AdvisorModelError(f"币种必须是字符串：{value!r}")
    normalized = value.strip().upper()
    if not _CURRENCY.match(normalized):
        raise AdvisorModelError(f"币种必须是三字母代码：{value!r}")
    return normalized


def _id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ENTITY_ID.match(value.strip()):
        raise AdvisorModelError(f"{label} 不合法：{value!r}")
    return value.strip()


def _date(value: date, label: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise AdvisorModelError(f"{label} 必须是 date：{value!r}")
    return value


def _num(value: float, label: str, *, positive: bool = False, non_negative: bool = False) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(float(value)):
        raise AdvisorModelError(f"{label} 必须是有限数字：{value!r}")
    number = float(value)
    if positive and number <= 0:
        raise AdvisorModelError(f"{label} 必须大于 0：{value!r}")
    if non_negative and number < 0:
        raise AdvisorModelError(f"{label} 不能为负：{value!r}")
    return number


def _enum[E: StrEnum](value: Any, enum_type: type[E], label: str) -> E:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(str(item.value) for item in enum_type)
        raise AdvisorModelError(f"{label} 必须是 {allowed} 之一：{value!r}") from exc


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise AdvisorModelError(f"时间戳必须是 datetime：{value!r}")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def write_json_atomic(path: str | Path, payload: Mapping[str, Any]) -> Path:
    """原子写 JSON，避免半截文件被读取。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return target


def read_json(path: str | Path) -> dict[str, Any]:
    """读取 JSON 对象；格式错误统一转成模型错误。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise AdvisorModelError(f"无法读取 {path}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise AdvisorModelError(f"{path} 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise AdvisorModelError(f"{path} 顶层必须是 JSON 对象")
    return payload


def convert_currency(value: float, source: str, target: str, fx_rates: Mapping[str, float]) -> float:
    """按快照汇率折算；缺汇率直接报错，不做静默近似。"""
    if source == target:
        return value
    direct = f"{source}/{target}"
    inverse = f"{target}/{source}"
    rate = fx_rates.get(direct)
    if rate is None:
        inverse_rate = fx_rates.get(inverse)
        if inverse_rate is None or inverse_rate <= 0:
            raise MissingFxRateError(source, target)
        rate = 1.0 / inverse_rate
    return value * rate


@dataclass(frozen=True)
class FamilyMember:
    member_id: str
    display_name: str
    role: MemberRole = MemberRole.OTHER
    birth_year: int | None = None
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "member_id", _id(self.member_id, "member_id"))
        if not self.display_name or not self.display_name.strip():
            raise AdvisorModelError("成员 display_name 不能为空")
        object.__setattr__(self, "role", _enum(self.role, MemberRole, "role"))
        if self.birth_year is not None and not 1900 <= int(self.birth_year) <= 2100:
            raise AdvisorModelError(f"birth_year 不合法：{self.birth_year!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "display_name": self.display_name,
            "role": self.role.value,
            "birth_year": self.birth_year,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> FamilyMember:
        return cls(
            member_id=str(payload["member_id"]),
            display_name=str(payload["display_name"]),
            role=payload.get("role", MemberRole.OTHER.value),
            birth_year=payload.get("birth_year"),
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class Account:
    account_id: str
    name: str
    member_ids: tuple[str, ...]
    currency: str
    tags: frozenset[AccountTag] = frozenset()
    institution: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "account_id", _id(self.account_id, "account_id"))
        if not self.name or not self.name.strip():
            raise AdvisorModelError("账户 name 不能为空")
        members = tuple(str(item) for item in self.member_ids)
        if not members:
            raise AdvisorModelError("账户至少需要一个成员")
        if len(set(members)) != len(members):
            raise AdvisorModelError(f"账户 member_ids 不能重复：{members!r}")
        for member_id in members:
            _id(member_id, "member_id")
        object.__setattr__(self, "member_ids", members)
        object.__setattr__(self, "currency", validate_currency(self.currency))
        tags = frozenset(_enum(item, AccountTag, "tag") for item in self.tags)
        object.__setattr__(self, "tags", tags)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "name": self.name,
            "member_ids": list(self.member_ids),
            "currency": self.currency,
            "tags": sorted(tag.value for tag in self.tags),
            "institution": self.institution,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Account:
        return cls(
            account_id=str(payload["account_id"]),
            name=str(payload["name"]),
            member_ids=tuple(str(item) for item in payload.get("member_ids", [])),
            currency=str(payload["currency"]),
            tags=frozenset(_enum(item, AccountTag, "tag") for item in payload.get("tags", [])),
            institution=str(payload.get("institution", "")),
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class SecurityInstrument:
    """Tushare 可估值的证券；不是私募/房产/保险/信托载体。"""

    ts_code: str
    name: str
    asset_class: AssetClass
    currency: str
    saa_bucket: SaaBucket
    issuer: str = ""
    industry: str = ""
    valuation: str = "close"
    is_derivative: bool = False
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.ts_code, str) or not _TS_CODE.match(self.ts_code.strip()):
            raise AdvisorModelError(f"ts_code 必须是 Tushare 证券代码（如 600519.SH）：{self.ts_code!r}")
        object.__setattr__(self, "ts_code", self.ts_code.strip().upper())
        if not self.name or not self.name.strip():
            raise AdvisorModelError("证券 name 不能为空")
        asset_class = _enum(self.asset_class, AssetClass, "asset_class")
        object.__setattr__(self, "asset_class", asset_class)
        object.__setattr__(self, "currency", validate_currency(self.currency))
        bucket = _enum(self.saa_bucket, SaaBucket, "saa_bucket")
        if asset_class is AssetClass.EQUITY and bucket is not SaaBucket.EQUITY:
            raise AdvisorModelError("股票资产的 SAA 桶必须是 equity")
        if asset_class is AssetClass.FIXED_INCOME and bucket is not SaaBucket.FIXED_INCOME:
            raise AdvisorModelError("固收资产的 SAA 桶必须是 fixed_income")
        if bucket is SaaBucket.CASH:
            raise AdvisorModelError("现金不是证券，请使用 CashBalance")
        object.__setattr__(self, "saa_bucket", bucket)
        if self.valuation not in {"close", "nav"}:
            raise AdvisorModelError(f"valuation 只能是 close/nav：{self.valuation!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_code": self.ts_code,
            "name": self.name,
            "asset_class": self.asset_class.value,
            "currency": self.currency,
            "saa_bucket": self.saa_bucket.value,
            "issuer": self.issuer,
            "industry": self.industry,
            "valuation": self.valuation,
            "is_derivative": self.is_derivative,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SecurityInstrument:
        return cls(
            ts_code=str(payload["ts_code"]),
            name=str(payload["name"]),
            asset_class=payload["asset_class"],
            currency=str(payload["currency"]),
            saa_bucket=payload["saa_bucket"],
            issuer=str(payload.get("issuer", "")),
            industry=str(payload.get("industry", "")),
            valuation=str(payload.get("valuation", "close")),
            is_derivative=bool(payload.get("is_derivative", False)),
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class Holding:
    account_id: str
    ts_code: str
    quantity: float
    cost_basis: float
    acquisition_date: date | None = None
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "account_id", _id(self.account_id, "account_id"))
        if not isinstance(self.ts_code, str) or not _TS_CODE.match(self.ts_code.strip()):
            raise AdvisorModelError(f"ts_code 不合法：{self.ts_code!r}")
        object.__setattr__(self, "ts_code", self.ts_code.strip().upper())
        object.__setattr__(self, "quantity", _num(self.quantity, "quantity", positive=True))
        object.__setattr__(self, "cost_basis", _num(self.cost_basis, "cost_basis", non_negative=True))
        if self.acquisition_date is not None:
            _date(self.acquisition_date, "acquisition_date")

    @property
    def average_cost(self) -> float:
        return self.cost_basis / self.quantity

    def market_value(self, price: float) -> float:
        return self.quantity * _num(price, "price", positive=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "ts_code": self.ts_code,
            "quantity": self.quantity,
            "cost_basis": self.cost_basis,
            "acquisition_date": self.acquisition_date.isoformat() if self.acquisition_date else None,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Holding:
        raw_date = payload.get("acquisition_date")
        return cls(
            account_id=str(payload["account_id"]),
            ts_code=str(payload["ts_code"]),
            quantity=payload["quantity"],
            cost_basis=payload["cost_basis"],
            acquisition_date=date.fromisoformat(raw_date) if raw_date else None,
            notes=str(payload.get("notes", "")),
        )


@dataclass(frozen=True)
class Cashflow:
    cashflow_id: str
    account_id: str
    flow_date: date
    kind: CashflowKind
    amount: float
    currency: str
    ts_code: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "cashflow_id", _id(self.cashflow_id, "cashflow_id"))
        object.__setattr__(self, "account_id", _id(self.account_id, "account_id"))
        object.__setattr__(self, "flow_date", _date(self.flow_date, "flow_date"))
        object.__setattr__(self, "kind", _enum(self.kind, CashflowKind, "kind"))
        object.__setattr__(self, "amount", _num(self.amount, "amount", positive=True))
        object.__setattr__(self, "currency", validate_currency(self.currency))
        if self.ts_code is not None:
            if not _TS_CODE.match(self.ts_code.strip()):
                raise AdvisorModelError(f"ts_code 不合法：{self.ts_code!r}")
            object.__setattr__(self, "ts_code", self.ts_code.strip().upper())
        if self.kind in {CashflowKind.BUY, CashflowKind.SELL} and not self.ts_code:
            raise AdvisorModelError("买卖现金流必须带 ts_code")

    @property
    def is_external(self) -> bool:
        """只有存取款属于外部现金流；分红/利息是投资收益，买卖是内部换手。"""
        return self.kind in EXTERNAL_CASHFLOW_KINDS

    @property
    def external_amount(self) -> float:
        if self.kind is CashflowKind.WITHDRAWAL:
            return -self.amount
        if self.kind is CashflowKind.DEPOSIT:
            return self.amount
        return 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "cashflow_id": self.cashflow_id,
            "account_id": self.account_id,
            "flow_date": self.flow_date.isoformat(),
            "kind": self.kind.value,
            "amount": self.amount,
            "currency": self.currency,
            "ts_code": self.ts_code,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Cashflow:
        return cls(
            cashflow_id=str(payload["cashflow_id"]),
            account_id=str(payload["account_id"]),
            flow_date=date.fromisoformat(str(payload["flow_date"])),
            kind=payload["kind"],
            amount=payload["amount"],
            currency=str(payload["currency"]),
            ts_code=payload.get("ts_code"),
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class CashBalance:
    account_id: str
    currency: str
    amount: float
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "account_id", _id(self.account_id, "account_id"))
        object.__setattr__(self, "currency", validate_currency(self.currency))
        object.__setattr__(self, "amount", _num(self.amount, "amount", non_negative=True))

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "currency": self.currency,
            "amount": self.amount,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> CashBalance:
        return cls(
            account_id=str(payload["account_id"]),
            currency=str(payload["currency"]),
            amount=payload["amount"],
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class Goal:
    goal_id: str
    name: str
    goal_type: GoalType
    target_amount: float
    currency: str
    target_date: date
    priority: int = 3
    funding_account_ids: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "goal_id", _id(self.goal_id, "goal_id"))
        if not self.name or not self.name.strip():
            raise AdvisorModelError("目标 name 不能为空")
        object.__setattr__(self, "goal_type", _enum(self.goal_type, GoalType, "goal_type"))
        object.__setattr__(self, "target_amount", _num(self.target_amount, "target_amount", positive=True))
        object.__setattr__(self, "currency", validate_currency(self.currency))
        object.__setattr__(self, "target_date", _date(self.target_date, "target_date"))
        if not 1 <= int(self.priority) <= 5:
            raise AdvisorModelError(f"priority 必须在 1-5：{self.priority!r}")
        accounts = tuple(dict.fromkeys(str(item) for item in self.funding_account_ids))
        for account_id in accounts:
            _id(account_id, "funding_account_id")
        object.__setattr__(self, "funding_account_ids", accounts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "name": self.name,
            "goal_type": self.goal_type.value,
            "target_amount": self.target_amount,
            "currency": self.currency,
            "target_date": self.target_date.isoformat(),
            "priority": self.priority,
            "funding_account_ids": list(self.funding_account_ids),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Goal:
        return cls(
            goal_id=str(payload["goal_id"]),
            name=str(payload["name"]),
            goal_type=payload["goal_type"],
            target_amount=payload["target_amount"],
            currency=str(payload["currency"]),
            target_date=date.fromisoformat(str(payload["target_date"])),
            priority=int(payload.get("priority", 3)),
            funding_account_ids=tuple(str(item) for item in payload.get("funding_account_ids", [])),
            notes=str(payload.get("notes", "")),
        )


@dataclass
class SecuritiesBook:
    """家族证券资产账本：成员、账户、证券、持仓、现金、现金流、目标。"""

    name: str = "家族证券资产"
    base_currency: str = "CNY"
    members: dict[str, FamilyMember] = field(default_factory=dict)
    accounts: dict[str, Account] = field(default_factory=dict)
    instruments: dict[str, SecurityInstrument] = field(default_factory=dict)
    holdings: dict[tuple[str, str], Holding] = field(default_factory=dict)
    cashflows: dict[str, Cashflow] = field(default_factory=dict)
    cash_balances: dict[tuple[str, str], CashBalance] = field(default_factory=dict)
    goals: dict[str, Goal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise AdvisorModelError("账本 name 不能为空")
        self.base_currency = validate_currency(self.base_currency)

    def add_member(self, member: FamilyMember) -> FamilyMember:
        if member.member_id in self.members:
            raise DuplicateEntityError(f"成员已存在：{member.member_id}")
        self.members[member.member_id] = member
        return member

    def add_account(self, account: Account) -> Account:
        if account.account_id in self.accounts:
            raise DuplicateEntityError(f"账户已存在：{account.account_id}")
        missing = [member_id for member_id in account.member_ids if member_id not in self.members]
        if missing:
            raise UnknownEntityError(f"账户 {account.account_id} 引用了不存在的成员：{missing}")
        self.accounts[account.account_id] = account
        return account

    def add_instrument(self, instrument: SecurityInstrument) -> SecurityInstrument:
        if instrument.ts_code in self.instruments:
            raise DuplicateEntityError(f"证券已存在：{instrument.ts_code}")
        self.instruments[instrument.ts_code] = instrument
        return instrument

    def _account(self, account_id: str) -> Account:
        try:
            return self.accounts[account_id]
        except KeyError as exc:
            raise UnknownEntityError(f"账户不存在：{account_id}") from exc

    def _instrument(self, ts_code: str) -> SecurityInstrument:
        try:
            return self.instruments[ts_code]
        except KeyError as exc:
            raise UnknownEntityError(f"证券不存在：{ts_code}") from exc

    def add_holding(self, holding: Holding) -> Holding:
        self._account(holding.account_id)
        self._instrument(holding.ts_code)
        key = (holding.account_id, holding.ts_code)
        if key in self.holdings:
            raise DuplicateEntityError(f"持仓已存在：{key}")
        self.holdings[key] = holding
        return holding

    def upsert_holding(self, holding: Holding) -> Holding:
        """录入加仓：数量相加、成本相加；用于券商对账单整体导入。"""
        self._account(holding.account_id)
        self._instrument(holding.ts_code)
        key = (holding.account_id, holding.ts_code)
        existing = self.holdings.get(key)
        if existing is None:
            self.holdings[key] = holding
            return holding
        merged = replace(
            holding,
            quantity=existing.quantity + holding.quantity,
            cost_basis=existing.cost_basis + holding.cost_basis,
            acquisition_date=existing.acquisition_date or holding.acquisition_date,
        )
        self.holdings[key] = merged
        return merged

    def add_cashflow(self, cashflow: Cashflow) -> Cashflow:
        self._account(cashflow.account_id)
        if cashflow.cashflow_id in self.cashflows:
            raise DuplicateEntityError(f"现金流已存在：{cashflow.cashflow_id}")
        if cashflow.ts_code is not None:
            self._instrument(cashflow.ts_code)
        self.cashflows[cashflow.cashflow_id] = cashflow
        return cashflow

    def add_cash_balance(self, balance: CashBalance) -> CashBalance:
        self._account(balance.account_id)
        key = (balance.account_id, balance.currency)
        if key in self.cash_balances:
            raise DuplicateEntityError(f"现金余额已存在：{key}")
        self.cash_balances[key] = balance
        return balance

    def add_goal(self, goal: Goal) -> Goal:
        if goal.goal_id in self.goals:
            raise DuplicateEntityError(f"目标已存在：{goal.goal_id}")
        missing = [account_id for account_id in goal.funding_account_ids if account_id not in self.accounts]
        if missing:
            raise UnknownEntityError(f"目标 {goal.goal_id} 引用了不存在的账户：{missing}")
        self.goals[goal.goal_id] = goal
        return goal

    def problems(self) -> tuple[str, ...]:
        errors: list[str] = []
        for account in self.accounts.values():
            missing = [member_id for member_id in account.member_ids if member_id not in self.members]
            if missing:
                errors.append(f"账户 {account.account_id} 缺少成员 {missing}")
        for holding in self.holdings.values():
            if holding.account_id not in self.accounts:
                errors.append(f"持仓 {holding.account_id}/{holding.ts_code} 缺少账户")
            if holding.ts_code not in self.instruments:
                errors.append(f"持仓 {holding.account_id}/{holding.ts_code} 缺少证券")
        for cashflow in self.cashflows.values():
            if cashflow.account_id not in self.accounts:
                errors.append(f"现金流 {cashflow.cashflow_id} 缺少账户")
            if cashflow.ts_code and cashflow.ts_code not in self.instruments:
                errors.append(f"现金流 {cashflow.cashflow_id} 缺少证券 {cashflow.ts_code}")
        for balance in self.cash_balances.values():
            if balance.account_id not in self.accounts:
                errors.append(f"现金余额 {balance.account_id}/{balance.currency} 缺少账户")
        for goal in self.goals.values():
            missing = [account_id for account_id in goal.funding_account_ids if account_id not in self.accounts]
            if missing:
                errors.append(f"目标 {goal.goal_id} 缺少账户 {missing}")
        return tuple(errors)

    def validate(self) -> None:
        errors = self.problems()
        if errors:
            raise AdvisorModelError("账本校验失败：" + "；".join(errors))

    def valuate(
        self,
        snapshot: MarketSnapshot,
        *,
        as_of: date | None = None,
        allow_demo: bool = False,
    ) -> ValuationReport:
        return _valuate(self, snapshot, as_of=as_of, allow_demo=allow_demo)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "base_currency": self.base_currency,
            "members": [self.members[key].to_dict() for key in sorted(self.members)],
            "accounts": [self.accounts[key].to_dict() for key in sorted(self.accounts)],
            "instruments": [self.instruments[key].to_dict() for key in sorted(self.instruments)],
            "holdings": [self.holdings[key].to_dict() for key in sorted(self.holdings)],
            "cashflows": [self.cashflows[key].to_dict() for key in sorted(self.cashflows)],
            "cash_balances": [self.cash_balances[key].to_dict() for key in sorted(self.cash_balances)],
            "goals": [self.goals[key].to_dict() for key in sorted(self.goals)],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SecuritiesBook:
        version = payload.get("schema_version")
        if version != SCHEMA_VERSION:
            raise AdvisorModelError(f"schema_version 必须是 {SCHEMA_VERSION}：{version!r}")
        book = cls(
            name=str(payload.get("name", "家族证券资产")),
            base_currency=str(payload.get("base_currency", "CNY")),
        )
        for item in payload.get("members", []):
            book.add_member(FamilyMember.from_dict(item))
        for item in payload.get("accounts", []):
            book.add_account(Account.from_dict(item))
        for item in payload.get("instruments", []):
            book.add_instrument(SecurityInstrument.from_dict(item))
        for item in payload.get("holdings", []):
            book.add_holding(Holding.from_dict(item))
        for item in payload.get("cashflows", []):
            book.add_cashflow(Cashflow.from_dict(item))
        for item in payload.get("cash_balances", []):
            book.add_cash_balance(CashBalance.from_dict(item))
        for item in payload.get("goals", []):
            book.add_goal(Goal.from_dict(item))
        book.validate()
        return book

    def save_json(self, path: str | Path) -> Path:
        return write_json_atomic(path, self.to_dict())

    @classmethod
    def load_json(cls, path: str | Path) -> SecuritiesBook:
        return cls.from_dict(read_json(path))


@dataclass(frozen=True)
class Quote:
    """Tushare 行情快照中的单只证券价格；source 必须与快照一致。"""

    ts_code: str
    price: float
    as_of: date
    source: str = TUSHARE_SOURCE
    currency: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ts_code, str) or not _TS_CODE.match(self.ts_code.strip()):
            raise AdvisorModelError(f"行情 ts_code 不合法：{self.ts_code!r}")
        object.__setattr__(self, "ts_code", self.ts_code.strip().upper())
        object.__setattr__(self, "price", _num(self.price, "price", positive=True))
        object.__setattr__(self, "as_of", _date(self.as_of, "quote.as_of"))
        if not isinstance(self.source, str) or not self.source.strip():
            raise AdvisorModelError("行情 source 不能为空")
        object.__setattr__(self, "source", self.source.strip().lower())
        if self.currency is not None:
            object.__setattr__(self, "currency", validate_currency(self.currency))

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts_code": self.ts_code,
            "price": self.price,
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class MarketSnapshot:
    """某个交易日的 Tushare 行情与汇率快照。"""

    as_of: date
    quotes: Mapping[str, Quote]
    fx_rates: Mapping[str, float] = field(default_factory=dict)
    source: str = TUSHARE_SOURCE

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", _date(self.as_of, "snapshot.as_of"))
        if not isinstance(self.source, str) or not self.source.strip():
            raise AdvisorModelError("快照 source 不能为空")
        source = self.source.strip().lower()
        object.__setattr__(self, "source", source)
        quotes: dict[str, Quote] = {}
        for key, quote in dict(self.quotes).items():
            if not isinstance(quote, Quote):
                raise AdvisorModelError(f"行情 {key} 必须是 Quote")
            if key.upper() != quote.ts_code:
                raise AdvisorModelError(f"行情键 {key} 与 ts_code {quote.ts_code} 不一致")
            if quote.source != source:
                raise AdvisorModelError(f"行情 {quote.ts_code} 来源 {quote.source} 与快照来源 {source} 不一致")
            quotes[quote.ts_code] = quote
        object.__setattr__(self, "quotes", quotes)
        rates: dict[str, float] = {}
        for key, value in dict(self.fx_rates).items():
            pair = str(key).strip().upper()
            if not _FX_PAIR.match(pair):
                raise AdvisorModelError(f"汇率键必须是 FROM/TO：{key!r}")
            rates[pair] = _num(value, f"汇率 {pair}", positive=True)
        object.__setattr__(self, "fx_rates", rates)

    def quote_for(self, ts_code: str) -> Quote | None:
        return self.quotes.get(ts_code.upper())

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "source": self.source,
            "quotes": [self.quotes[key].to_dict() for key in sorted(self.quotes)],
            "fx_rates": dict(sorted(self.fx_rates.items())),
        }


@dataclass(frozen=True)
class PositionValue:
    account_id: str
    ts_code: str
    name: str
    bucket: SaaBucket
    currency: str
    quantity: float
    price: float
    market_value: float
    base_value: float
    weight: float
    quote_as_of: date
    quote_age_days: int
    quote_source: str
    issuer: str = ""
    industry: str = ""
    is_derivative: bool = False

    @property
    def is_stale(self) -> bool:
        return self.quote_age_days > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "ts_code": self.ts_code,
            "name": self.name,
            "bucket": self.bucket.value,
            "currency": self.currency,
            "quantity": self.quantity,
            "price": self.price,
            "market_value": self.market_value,
            "base_value": self.base_value,
            "weight": self.weight,
            "quote_as_of": self.quote_as_of.isoformat(),
            "quote_age_days": self.quote_age_days,
            "quote_source": self.quote_source,
            "issuer": self.issuer,
            "industry": self.industry,
            "is_derivative": self.is_derivative,
        }


@dataclass(frozen=True)
class CashValue:
    account_id: str
    currency: str
    amount: float
    base_value: float
    weight: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "currency": self.currency,
            "amount": self.amount,
            "base_value": self.base_value,
            "weight": self.weight,
        }


@dataclass(frozen=True)
class ValuationReport:
    name: str
    as_of: date
    base_currency: str
    source: str
    total_value: float
    invested_value: float
    cash_value: float
    positions: tuple[PositionValue, ...]
    cash: tuple[CashValue, ...]
    by_account: Mapping[str, float]
    by_currency: Mapping[str, float]
    by_bucket: Mapping[SaaBucket, float]
    by_member: Mapping[str, float]
    fx_rates: Mapping[str, float]

    @property
    def weights(self) -> Mapping[SaaBucket, float]:
        if self.total_value <= 0:
            return dict.fromkeys(BUCKET_ORDER, 0.0)
        return {bucket: self.by_bucket.get(bucket, 0.0) / self.total_value for bucket in BUCKET_ORDER}

    def bucket_weight(self, bucket: SaaBucket) -> float:
        return self.weights.get(bucket, 0.0)

    def position_for(self, ts_code: str) -> PositionValue | None:
        code = ts_code.upper()
        return next((item for item in self.positions if item.ts_code == code), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "as_of": self.as_of.isoformat(),
            "base_currency": self.base_currency,
            "source": self.source,
            "total_value": self.total_value,
            "invested_value": self.invested_value,
            "cash_value": self.cash_value,
            "positions": [item.to_dict() for item in self.positions],
            "cash": [item.to_dict() for item in self.cash],
            "by_account": dict(sorted(self.by_account.items())),
            "by_currency": dict(sorted(self.by_currency.items())),
            "by_bucket": {bucket.value: value for bucket, value in self.by_bucket.items()},
            "by_member": dict(sorted(self.by_member.items())),
            "weights": {bucket.value: value for bucket, value in self.weights.items()},
        }


def _valuate(
    book: SecuritiesBook,
    snapshot: MarketSnapshot,
    *,
    as_of: date | None,
    allow_demo: bool,
) -> ValuationReport:
    book.validate()
    allowed = {TUSHARE_SOURCE, DEMO_SOURCE} if allow_demo else {TUSHARE_SOURCE}
    if snapshot.source not in allowed:
        raise NonTushareQuoteError(
            f"估值只接受 Tushare 行情，当前快照来源为 {snapshot.source!r}"
            + ("（demo 快照必须显式 allow_demo=True）" if not allow_demo else "")
        )
    valuation_date = _date(as_of or snapshot.as_of, "as_of")
    if valuation_date != snapshot.as_of:
        raise ValuationError(f"估值时点 {valuation_date} 与行情快照 {snapshot.as_of} 不一致，请先刷新行情")

    fx_rates = snapshot.fx_rates
    positions: list[PositionValue] = []
    cash_values: list[CashValue] = []
    by_account: dict[str, float] = dict.fromkeys(book.accounts, 0.0)
    by_currency: dict[str, float] = {}
    by_bucket: dict[SaaBucket, float] = dict.fromkeys(BUCKET_ORDER, 0.0)
    by_member: dict[str, float] = dict.fromkeys(book.members, 0.0)
    invested_value = 0.0

    for key in sorted(book.holdings):
        holding = book.holdings[key]
        instrument = book.instruments[holding.ts_code]
        quote = snapshot.quote_for(holding.ts_code)
        if quote is None:
            raise MissingQuoteError(holding.ts_code, valuation_date)
        if quote.currency is not None and quote.currency != instrument.currency:
            raise ValuationError(
                f"{holding.ts_code} 行情币种 {quote.currency} 与证券币种 {instrument.currency} 不一致"
            )
        if quote.as_of > valuation_date:
            raise ValuationError(f"{holding.ts_code} 行情日期 {quote.as_of} 晚于估值日 {valuation_date}，拒绝前视")
        market_value = holding.market_value(quote.price)
        base_value = convert_currency(market_value, instrument.currency, book.base_currency, fx_rates)
        invested_value += base_value
        by_account[holding.account_id] = by_account.get(holding.account_id, 0.0) + base_value
        by_currency[instrument.currency] = by_currency.get(instrument.currency, 0.0) + market_value
        by_bucket[instrument.saa_bucket] = by_bucket.get(instrument.saa_bucket, 0.0) + base_value
        positions.append(
            PositionValue(
                account_id=holding.account_id,
                ts_code=holding.ts_code,
                name=instrument.name,
                bucket=instrument.saa_bucket,
                currency=instrument.currency,
                quantity=holding.quantity,
                price=quote.price,
                market_value=market_value,
                base_value=base_value,
                weight=0.0,
                quote_as_of=quote.as_of,
                quote_age_days=(valuation_date - quote.as_of).days,
                quote_source=quote.source,
                issuer=instrument.issuer,
                industry=instrument.industry,
                is_derivative=instrument.is_derivative,
            )
        )

    cash_value = 0.0
    for key in sorted(book.cash_balances):
        balance = book.cash_balances[key]
        base_value = convert_currency(balance.amount, balance.currency, book.base_currency, fx_rates)
        cash_value += base_value
        by_account[balance.account_id] = by_account.get(balance.account_id, 0.0) + base_value
        by_currency[balance.currency] = by_currency.get(balance.currency, 0.0) + balance.amount
        by_bucket[SaaBucket.CASH] = by_bucket.get(SaaBucket.CASH, 0.0) + base_value
        cash_values.append(
            CashValue(
                account_id=balance.account_id,
                currency=balance.currency,
                amount=balance.amount,
                base_value=base_value,
                weight=0.0,
            )
        )

    total_value = invested_value + cash_value
    for account_id, value in by_account.items():
        account = book.accounts.get(account_id)
        if account is None:
            continue
        share = value / len(account.member_ids)
        for member_id in account.member_ids:
            by_member[member_id] = by_member.get(member_id, 0.0) + share

    def weight(value: float) -> float:
        return value / total_value if total_value > 0 else 0.0

    positions = [replace(item, weight=weight(item.base_value)) for item in positions]
    cash_values = [replace(item, weight=weight(item.base_value)) for item in cash_values]
    return ValuationReport(
        name=book.name,
        as_of=valuation_date,
        base_currency=book.base_currency,
        source=snapshot.source,
        total_value=total_value,
        invested_value=invested_value,
        cash_value=cash_value,
        positions=tuple(positions),
        cash=tuple(cash_values),
        by_account=by_account,
        by_currency=by_currency,
        by_bucket=by_bucket,
        by_member=by_member,
        fx_rates=dict(fx_rates),
    )


@dataclass(frozen=True)
class GoalProgress:
    goal_id: str
    name: str
    goal_type: GoalType
    target_amount: float
    currency: str
    target_date: date
    priority: int
    funded_value: float
    progress: float
    remaining: float
    funding: str = "accounts"

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "name": self.name,
            "goal_type": self.goal_type.value,
            "target_amount": self.target_amount,
            "currency": self.currency,
            "target_date": self.target_date.isoformat(),
            "priority": self.priority,
            "funded_value": self.funded_value,
            "progress": self.progress,
            "remaining": self.remaining,
            "funding": self.funding,
        }


@dataclass(frozen=True)
class PortfolioContext:
    """Today / Portfolio / Decision 共用的只读组合上下文（不含 IPS 判断）。"""

    book_name: str
    as_of: date
    base_currency: str
    source: str
    total_value: float
    invested_value: float
    cash_value: float
    by_bucket: Mapping[SaaBucket, float]
    weights: Mapping[SaaBucket, float]
    by_account: Mapping[str, float]
    by_currency: Mapping[str, float]
    by_member: Mapping[str, float]
    by_member_basis: str
    goals: tuple[GoalProgress, ...]
    valuation: ValuationReport

    def goal(self, goal_id: str) -> GoalProgress | None:
        return next((item for item in self.goals if item.goal_id == goal_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_name": self.book_name,
            "as_of": self.as_of.isoformat(),
            "base_currency": self.base_currency,
            "source": self.source,
            "total_value": self.total_value,
            "invested_value": self.invested_value,
            "cash_value": self.cash_value,
            "by_bucket": {bucket.value: value for bucket, value in self.by_bucket.items()},
            "weights": {bucket.value: value for bucket, value in self.weights.items()},
            "by_account": dict(sorted(self.by_account.items())),
            "by_currency": dict(sorted(self.by_currency.items())),
            "by_member": dict(sorted(self.by_member.items())),
            "by_member_basis": self.by_member_basis,
            "goals": [item.to_dict() for item in self.goals],
        }


def build_portfolio_context(book: SecuritiesBook, report: ValuationReport) -> PortfolioContext:
    """把估值结果与目标进度合并成统一组合上下文。

    未绑定 ``funding_account_ids`` 的目标不再默认拿全组合市值：同一笔钱不能同时
    计入多个目标。此类目标标记为 ``funding="unallocated"``，金额按 0 计，等待用户
    明确资金来源。``by_member`` 采用账户成员等分口径，并通过
    ``by_member_basis="equal_split"`` 显式声明，避免成员出资比例被误读。
    """
    goals: list[GoalProgress] = []
    for goal in sorted(book.goals.values(), key=lambda item: (item.priority, item.target_date, item.goal_id)):
        if goal.funding_account_ids:
            funded_base = sum(report.by_account.get(account_id, 0.0) for account_id in goal.funding_account_ids)
            funding = "accounts"
        else:
            funded_base = 0.0
            funding = "unallocated"
        funded_value = convert_currency(funded_base, book.base_currency, goal.currency, report.fx_rates)
        goals.append(
            GoalProgress(
                goal_id=goal.goal_id,
                name=goal.name,
                goal_type=goal.goal_type,
                target_amount=goal.target_amount,
                currency=goal.currency,
                target_date=goal.target_date,
                priority=goal.priority,
                funded_value=funded_value,
                progress=funded_value / goal.target_amount,
                remaining=max(goal.target_amount - funded_value, 0.0),
                funding=funding,
            )
        )
    return PortfolioContext(
        book_name=book.name,
        as_of=report.as_of,
        base_currency=book.base_currency,
        source=report.source,
        total_value=report.total_value,
        invested_value=report.invested_value,
        cash_value=report.cash_value,
        by_bucket=report.by_bucket,
        weights=report.weights,
        by_account=report.by_account,
        by_currency=report.by_currency,
        by_member=report.by_member,
        by_member_basis="equal_split",
        goals=tuple(goals),
        valuation=report,
    )


# ---------------------------------------------------------------------------
# 示例家族：全部为虚构账户与持仓，不读取环境变量、不联网、不依赖真实账户。
# ---------------------------------------------------------------------------
DEMO_AS_OF = date(2026, 12, 4)


def demo_family() -> SecuritiesBook:
    """返回可重复构建的示例家族账本（无真实账户、无网络依赖）。"""
    book = SecuritiesBook(name="示例家族（虚构）", base_currency="CNY")
    book.add_member(FamilyMember("demo-m1", "陈先生", MemberRole.PRINCIPAL, 1978))
    book.add_member(FamilyMember("demo-m2", "林女士", MemberRole.SPOUSE, 1980))
    book.add_member(FamilyMember("demo-m3", "陈同学", MemberRole.CHILD, 2012))

    book.add_account(
        Account(
            "demo-acc-core",
            "核心人民币账户",
            ("demo-m1", "demo-m2"),
            "CNY",
            frozenset({AccountTag.CORE, AccountTag.TAXABLE}),
            "示例券商",
        )
    )
    book.add_account(
        Account(
            "demo-acc-growth",
            "美元成长账户",
            ("demo-m1",),
            "USD",
            frozenset({AccountTag.OPPORTUNISTIC}),
            "示例国际券商",
        )
    )
    book.add_account(
        Account(
            "demo-acc-reserve",
            "港币流动性账户",
            ("demo-m2",),
            "HKD",
            frozenset({AccountTag.LIQUIDITY}),
            "示例香港券商",
        )
    )

    instruments = (
        SecurityInstrument("600519.SH", "示例白酒龙头", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, "示例酒业", "食品饮料"),
        SecurityInstrument("510300.SH", "沪深300ETF", AssetClass.ETF, "CNY", SaaBucket.EQUITY, "示例华泰", "宽基"),
        SecurityInstrument("159915.SZ", "创业板ETF", AssetClass.ETF, "CNY", SaaBucket.EQUITY, "示例易方达", "宽基"),
        SecurityInstrument("AAPL.US", "示例美股科技", AssetClass.EQUITY, "USD", SaaBucket.EQUITY, "示例科技", "科技"),
        SecurityInstrument("00700.HK", "示例港股互联网", AssetClass.EQUITY, "HKD", SaaBucket.EQUITY, "示例互联网", "互联网"),
        SecurityInstrument("511010.SH", "国债ETF", AssetClass.ETF, "CNY", SaaBucket.FIXED_INCOME, "示例国泰", "利率债"),
    )
    for instrument in instruments:
        book.add_instrument(instrument)

    book.add_holding(Holding("demo-acc-core", "600519.SH", 1000, 900_000, date(2022, 6, 15)))
    book.add_holding(Holding("demo-acc-core", "510300.SH", 200_000, 720_000, date(2023, 3, 10)))
    book.add_holding(Holding("demo-acc-core", "159915.SZ", 100_000, 210_000, date(2024, 1, 8)))
    book.add_holding(Holding("demo-acc-core", "511010.SH", 15_000, 1_480_000, date(2021, 9, 1)))
    book.add_holding(Holding("demo-acc-growth", "AAPL.US", 500, 70_000, date(2023, 8, 21)))
    book.add_holding(Holding("demo-acc-reserve", "00700.HK", 1000, 300_000, date(2022, 11, 2)))

    book.add_cash_balance(CashBalance("demo-acc-core", "CNY", 400_000, "日常备用"))
    book.add_cash_balance(CashBalance("demo-acc-growth", "USD", 20_000, "美元备用"))
    book.add_cash_balance(CashBalance("demo-acc-reserve", "HKD", 50_000, "港币备用"))

    book.add_cashflow(
        Cashflow("demo-cf-1", "demo-acc-core", date(2026, 11, 20), CashflowKind.DEPOSIT, 200_000, "CNY")
    )
    book.add_cashflow(
        Cashflow("demo-cf-2", "demo-acc-core", date(2026, 11, 28), CashflowKind.DIVIDEND, 18_000, "CNY", "600519.SH")
    )
    book.add_cashflow(Cashflow("demo-cf-3", "demo-acc-growth", date(2026, 12, 1), CashflowKind.FEE, 25, "USD"))

    book.add_goal(
        Goal(
            "demo-goal-retire",
            "退休储备",
            GoalType.RETIREMENT,
            20_000_000,
            "CNY",
            date(2038, 12, 31),
            1,
            funding_account_ids=("demo-acc-growth",),
        )
    )
    book.add_goal(
        Goal(
            "demo-goal-edu",
            "子女教育",
            GoalType.EDUCATION,
            3_000_000,
            "CNY",
            date(2032, 9, 1),
            2,
            funding_account_ids=("demo-acc-core",),
        )
    )
    book.add_goal(
        Goal(
            "demo-goal-liquidity",
            "家庭流动性",
            GoalType.LIQUIDITY,
            2_000_000,
            "CNY",
            date(2027, 12, 31),
            1,
            funding_account_ids=("demo-acc-reserve",),
        )
    )
    book.validate()
    return book


def demo_market_snapshot() -> MarketSnapshot:
    """示例行情：source=demo，只用于演示，必须 allow_demo=True 才能估值。"""
    quotes = {
        "600519.SH": Quote("600519.SH", 1_500.0, DEMO_AS_OF, DEMO_SOURCE, "CNY"),
        "510300.SH": Quote("510300.SH", 4.0, DEMO_AS_OF, DEMO_SOURCE, "CNY"),
        "159915.SZ": Quote("159915.SZ", 2.2, DEMO_AS_OF, DEMO_SOURCE, "CNY"),
        "511010.SH": Quote("511010.SH", 100.5, DEMO_AS_OF, DEMO_SOURCE, "CNY"),
        "AAPL.US": Quote("AAPL.US", 200.0, DEMO_AS_OF, DEMO_SOURCE, "USD"),
        "00700.HK": Quote("00700.HK", 400.0, DEMO_AS_OF, DEMO_SOURCE, "HKD"),
    }
    return MarketSnapshot(DEMO_AS_OF, quotes, {"USD/CNY": 7.10, "HKD/CNY": 0.91}, DEMO_SOURCE)


def demo_context() -> PortfolioContext:
    """示例组合上下文；仅供 UI/测试演示，production 请用真实 Tushare 快照。"""
    book = demo_family()
    return build_portfolio_context(book, book.valuate(demo_market_snapshot(), allow_demo=True))
