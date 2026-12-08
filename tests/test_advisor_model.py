"""高净值证券资产模型与 IPS 用例（ADR-019 / plan-20261207-002）。

覆盖四条验收：
1. 账户/持仓/现金流可录入，且只从 Tushare 行情估值；
2. IPS 含目标/期限/回撤/流动性/限制，并可版本化；
3. SAA/TAA 与再平衡规则可保存、可解释；
4. 示例家族 demo 数据不依赖真实账户。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from astock.advisor.ips import (
    AllocationPolicy,
    InvestmentPolicyStatement,
    IpsBook,
    IpsObjective,
    IpsStatus,
    IpsVersionError,
    LiquidityNeed,
    PolicyBandError,
    PolicyError,
    RebalanceKind,
    RebalanceRule,
    Restriction,
    RestrictionKind,
    SaaPolicy,
    TaaTilt,
    build_advisor_context,
    build_portfolio_context,
    demo_advisor_context,
    demo_ips,
    demo_ips_book,
    demo_policy,
    evaluate_ips,
    propose_rebalance,
)
from astock.advisor.model import (
    Account,
    AccountTag,
    AdvisorModelError,
    AssetClass,
    CashBalance,
    Cashflow,
    CashflowKind,
    FamilyMember,
    Goal,
    GoalType,
    Holding,
    MarketSnapshot,
    MemberRole,
    MissingQuoteError,
    NonTushareQuoteError,
    Quote,
    SaaBucket,
    SecuritiesBook,
    SecurityInstrument,
    UnknownEntityError,
    ValuationError,
    demo_family,
    demo_market_snapshot,
)

AS_OF = date(2026, 12, 4)
TODAY = date(2026, 10, 1)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _book_and_snapshot() -> tuple[SecuritiesBook, MarketSnapshot]:
    book = SecuritiesBook("测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_member(FamilyMember("m2", "成员二", MemberRole.SPOUSE, 1982))
    book.add_account(
        Account(
            "acc-cny",
            "人民币账户",
            ("m1", "m2"),
            "CNY",
            frozenset({AccountTag.CORE, AccountTag.TAXABLE}),
        )
    )
    book.add_account(Account("acc-usd", "美元账户", ("m1",), "USD", frozenset({AccountTag.OPPORTUNISTIC})))
    book.add_instrument(
        SecurityInstrument("600000.SH", "示例银行", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, "示例银行", "银行")
    )
    book.add_instrument(
        SecurityInstrument("511010.SH", "国债ETF", AssetClass.ETF, "CNY", SaaBucket.FIXED_INCOME, "示例基金", "利率债")
    )
    book.add_instrument(
        SecurityInstrument("AAPL.US", "示例科技", AssetClass.EQUITY, "USD", SaaBucket.EQUITY, "示例科技", "科技")
    )
    book.add_holding(Holding("acc-cny", "600000.SH", 1000, 9_000, date(2024, 1, 2)))
    book.add_holding(Holding("acc-cny", "511010.SH", 100, 9_500, date(2023, 5, 6)))
    book.add_holding(Holding("acc-usd", "AAPL.US", 100, 8_000, date(2022, 8, 9)))
    book.add_cash_balance(CashBalance("acc-cny", "CNY", 5_000, "人民币现金"))
    book.add_cash_balance(CashBalance("acc-usd", "USD", 1_000, "美元现金"))
    book.add_cashflow(Cashflow("cf-1", "acc-cny", date(2026, 9, 1), CashflowKind.DEPOSIT, 1_000, "CNY"))
    book.add_cashflow(Cashflow("cf-2", "acc-cny", date(2026, 9, 2), CashflowKind.DIVIDEND, 2_000, "CNY", "600000.SH"))
    book.add_cashflow(Cashflow("cf-3", "acc-cny", date(2026, 9, 3), CashflowKind.WITHDRAWAL, 500, "CNY"))
    book.add_goal(Goal("goal-1", "教育金", GoalType.EDUCATION, 500_000, "CNY", date(2032, 9, 1), 1))
    snapshot = MarketSnapshot(
        AS_OF,
        {
            "600000.SH": Quote("600000.SH", 10.0, AS_OF, "tushare", "CNY"),
            "511010.SH": Quote("511010.SH", 100.0, AS_OF, "tushare", "CNY"),
            "AAPL.US": Quote("AAPL.US", 100.0, AS_OF, "tushare", "USD"),
        },
        {"USD/CNY": 7.0},
        "tushare",
    )
    return book, snapshot


def _ips(**overrides: object) -> InvestmentPolicyStatement:
    values: dict[str, object] = {
        "ips_id": "ips-1",
        "version": 1,
        "effective_date": date(2026, 1, 1),
        "base_currency": "CNY",
        "risk_capacity": 4,
        "risk_willingness": 3,
        "max_drawdown": 0.18,
        "target_return": 0.07,
        "horizon_years": 10.0,
        "objectives": (
            {
                "goal_id": "goal-1",
                "description": "退休",
                "target_amount": 10_000_000,
                "currency": "CNY",
                "target_date": date(2036, 12, 31),
                "priority": 1,
            },
        ),
        "liquidity_needs": ({"label": "一年支出", "amount": 300_000, "currency": "CNY", "within_days": 365},),
        "restrictions": (
            {
                "code": "max-single",
                "kind": RestrictionKind.MAX_SINGLE_SECURITY,
                "description": "单券不超过 40%",
                "limit": 0.4,
            },
        ),
        "status": IpsStatus.ACTIVE,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "created_by": "tester",
    }
    values.update(overrides)
    # 允许测试直接传 dataclass 对象，构造器本身只接受对应值对象/字典。
    objectives = values["objectives"]
    values["objectives"] = tuple(
        item if isinstance(item, IpsObjective) else IpsObjective.from_dict(item) for item in objectives
    )
    liquidity = values["liquidity_needs"]
    values["liquidity_needs"] = tuple(
        item if isinstance(item, LiquidityNeed) else LiquidityNeed.from_dict(item) for item in liquidity
    )
    restrictions = values["restrictions"]
    values["restrictions"] = tuple(
        item if isinstance(item, Restriction) else Restriction.from_dict(item) for item in restrictions
    )
    return InvestmentPolicyStatement(**values)  # type: ignore[arg-type]


def _saa(**overrides: object) -> SaaPolicy:
    values: dict[str, object] = {
        "version": 1,
        "effective_date": date(2026, 1, 1),
        "base_currency": "CNY",
        "targets": {
            SaaBucket.EQUITY: 0.5,
            SaaBucket.FIXED_INCOME: 0.3,
            SaaBucket.CASH: 0.2,
            SaaBucket.OTHER: 0.0,
        },
        "bands": {
            SaaBucket.EQUITY: (0.3, 0.7),
            SaaBucket.FIXED_INCOME: (0.1, 0.5),
            SaaBucket.CASH: (0.1, 0.3),
            SaaBucket.OTHER: (0.0, 0.05),
        },
    }
    values.update(overrides)
    return SaaPolicy(**values)  # type: ignore[arg-type]


def _rule(**overrides: object) -> RebalanceRule:
    values: dict[str, object] = {
        "rule_id": "rule-1",
        "kind": RebalanceKind.THRESHOLD,
        "threshold": 0.05,
        "min_trade_value": 10_000,
        "cost_bps": 5,
    }
    values.update(overrides)
    return RebalanceRule(**values)  # type: ignore[arg-type]


def _policy(*, taa: TaaTilt | None = None, rule: RebalanceRule | None = None) -> AllocationPolicy:
    return AllocationPolicy("policy-1", _saa(), rule or _rule(), taa=taa)


# ---------------------------------------------------------------------------
# 1. 资产模型与估值
# ---------------------------------------------------------------------------


def test_multi_currency_valuation_and_member_split() -> None:
    book, snapshot = _book_and_snapshot()
    report = book.valuate(snapshot)
    assert report.total_value == pytest.approx(102_000)
    assert report.invested_value == pytest.approx(90_000)
    assert report.cash_value == pytest.approx(12_000)
    assert report.by_currency == pytest.approx({"CNY": 25_000, "USD": 11_000})
    assert report.by_member == pytest.approx({"m1": 89_500, "m2": 12_500})
    assert report.bucket_weight(SaaBucket.EQUITY) == pytest.approx(80_000 / 102_000)
    assert report.bucket_weight(SaaBucket.FIXED_INCOME) == pytest.approx(10_000 / 102_000)
    assert report.bucket_weight(SaaBucket.CASH) == pytest.approx(12_000 / 102_000)
    assert report.positions[0].quote_source == "tushare"
    assert report.fx_rates["USD/CNY"] == pytest.approx(7.0)


def test_cashflow_external_amount_only_deposit_and_withdrawal() -> None:
    book, _ = _book_and_snapshot()
    flows = {item.cashflow_id: item for item in book.cashflows.values()}
    assert flows["cf-1"].is_external is True
    assert flows["cf-1"].external_amount == pytest.approx(1_000)
    assert flows["cf-2"].is_external is False
    assert flows["cf-2"].external_amount == 0.0
    assert flows["cf-3"].external_amount == pytest.approx(-500)


def test_valuation_requires_quote_for_every_holding() -> None:
    book, snapshot = _book_and_snapshot()
    quotes = {key: value for key, value in snapshot.quotes.items() if key != "511010.SH"}
    broken = MarketSnapshot(AS_OF, quotes, snapshot.fx_rates, snapshot.source)
    with pytest.raises(MissingQuoteError) as exc:
        book.valuate(broken)
    assert exc.value.ts_code == "511010.SH"


def test_valuation_rejects_non_tushare_and_demo_requires_flag() -> None:
    demo_book = demo_family()
    with pytest.raises(NonTushareQuoteError):
        demo_book.valuate(demo_market_snapshot())
    report = demo_book.valuate(demo_market_snapshot(), allow_demo=True)
    assert report.source == "demo"
    assert report.total_value > 0


def test_valuation_rejects_as_of_mismatch_and_future_quote() -> None:
    book, snapshot = _book_and_snapshot()
    with pytest.raises(ValuationError, match="不一致"):
        book.valuate(snapshot, as_of=date(2026, 12, 5))
    future = MarketSnapshot(
        AS_OF,
        {
            "600000.SH": Quote("600000.SH", 10.0, date(2026, 12, 5), "tushare", "CNY"),
            "511010.SH": Quote("511010.SH", 100.0, AS_OF, "tushare", "CNY"),
            "AAPL.US": Quote("AAPL.US", 100.0, AS_OF, "tushare", "USD"),
        },
        snapshot.fx_rates,
        "tushare",
    )
    with pytest.raises(ValuationError, match="晚于估值日"):
        book.valuate(future)


def test_book_json_roundtrip(tmp_path) -> None:
    book, snapshot = _book_and_snapshot()
    path = book.save_json(tmp_path / "book.json")
    loaded = SecuritiesBook.load_json(path)
    assert loaded.to_dict() == book.to_dict()
    assert loaded.valuate(snapshot).total_value == pytest.approx(102_000)


def test_book_validation_reports_unknown_member_and_account() -> None:
    book = SecuritiesBook("测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员", MemberRole.PRINCIPAL, 1980))
    book.add_account(Account("acc-1", "账户", ("m1",), "CNY", frozenset({AccountTag.CORE})))
    orphan = Account("acc-2", "孤儿账户", ("ghost",), "CNY", frozenset({AccountTag.CORE}))
    with pytest.raises(UnknownEntityError, match="不存在的成员"):
        book.add_account(orphan)
    book.accounts["acc-2"] = orphan  # 绕过写入口，验证 problems() 的只读体检
    book.add_instrument(
        SecurityInstrument("600000.SH", "示例银行", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY)
    )
    problems = book.problems()
    assert any("缺少成员" in item for item in problems)
    with pytest.raises(UnknownEntityError, match="账户不存在"):
        book.add_holding(Holding("missing", "600000.SH", 10, 100))
    with pytest.raises(AdvisorModelError):
        SecurityInstrument("600000.SH", "示例银行", AssetClass.EQUITY, "CNY", SaaBucket.FIXED_INCOME)


def test_duplicate_member_and_negative_holding_rejected() -> None:
    book = SecuritiesBook("测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员", MemberRole.PRINCIPAL, 1980))
    with pytest.raises(AdvisorModelError, match="成员已存在"):
        book.add_member(FamilyMember("m1", "重复", MemberRole.CHILD, 2010))
    with pytest.raises(AdvisorModelError, match="quantity"):
        Holding("m1", "600000.SH", 0, 100)


# ---------------------------------------------------------------------------
# 2. IPS 与版本化
# ---------------------------------------------------------------------------


def test_ips_explain_covers_required_sections() -> None:
    text = _ips().explain()
    for keyword in ("风险能力", "最大回撤", "目标", "流动性", "限制"):
        assert keyword in text


def test_ips_validation_rejects_missing_sections_and_bad_ranges() -> None:
    with pytest.raises(PolicyError, match="至少需要一个目标"):
        _ips(objectives=())
    with pytest.raises(PolicyError, match="至少需要一个流动性需求"):
        _ips(liquidity_needs=())
    with pytest.raises(PolicyError, match="至少需要一条限制"):
        _ips(restrictions=())
    with pytest.raises(PolicyError, match="risk_capacity"):
        _ips(risk_capacity=6)
    with pytest.raises(PolicyError, match="max_drawdown"):
        _ips(max_drawdown=0)


def test_ips_versioning_and_diff() -> None:
    book = IpsBook("ips-1")
    v1 = _ips(version=1, status=IpsStatus.ACTIVE)
    book.add(v1, activate=True)
    v2 = _ips(
        version=2,
        effective_date=date(2027, 1, 1),
        max_drawdown=0.15,
        status=IpsStatus.DRAFT,
        restrictions=(
            {
                "code": "max-single",
                "kind": RestrictionKind.MAX_SINGLE_ISSUER,
                "description": "单一发行人不超过 45%",
                "limit": 0.45,
            },
        ),
    )
    book.add(v2)
    assert book.current() is not None
    assert book.current().version == 1  # 新版本先草稿，不自动生效
    book.activate(2)
    assert book.current().version == 2
    assert book.get(1).status is IpsStatus.RETIRED
    assert [item.version for item in book.history()] == [1, 2]
    diff = book.diff(1, 2)
    assert any("最大回撤" in item for item in diff.changes)
    assert any("限制" in item for item in diff.changes)
    assert "v1 → v2" in diff.explain()


def test_ips_book_rejects_duplicate_and_backdated_versions() -> None:
    book = IpsBook("ips-1")
    book.add(_ips(version=1), activate=True)
    with pytest.raises(IpsVersionError, match="已存在"):
        book.add(_ips(version=1))
    with pytest.raises(IpsVersionError, match="早于"):
        book.add(_ips(version=2, effective_date=date(2025, 12, 31)))


def test_ips_book_json_roundtrip(tmp_path) -> None:
    book = IpsBook("ips-1")
    book.add(_ips(version=1), activate=True)
    path = book.save_json(tmp_path / "ips.json")
    loaded = IpsBook.load_json(path)
    assert loaded.current() is not None
    assert loaded.current().max_drawdown == pytest.approx(0.18)
    assert loaded.to_dict() == book.to_dict()


# ---------------------------------------------------------------------------
# 3. SAA / TAA / 再平衡
# ---------------------------------------------------------------------------


def test_saa_explain_and_effective_targets() -> None:
    policy = _policy()
    assert policy.effective_targets()[SaaBucket.EQUITY] == pytest.approx(0.5)
    assert "SAA v1" in policy.explain()


def test_saa_requires_all_buckets_and_valid_weights() -> None:
    with pytest.raises(PolicyError, match="缺少桶"):
        _saa(targets={SaaBucket.EQUITY: 0.6, SaaBucket.FIXED_INCOME: 0.4, SaaBucket.CASH: 0.0})
    with pytest.raises(PolicyError, match="合计必须为 1"):
        _saa(
            targets={
                SaaBucket.EQUITY: 0.5,
                SaaBucket.FIXED_INCOME: 0.3,
                SaaBucket.CASH: 0.1,
                SaaBucket.OTHER: 0.0,
            }
        )
    with pytest.raises(PolicyError, match="不在区间"):
        _saa(
            targets={
                SaaBucket.EQUITY: 0.8,
                SaaBucket.FIXED_INCOME: 0.1,
                SaaBucket.CASH: 0.1,
                SaaBucket.OTHER: 0.0,
            }
        )


def test_taa_applies_and_explains_tilts() -> None:
    taa = TaaTilt(
        as_of=date(2026, 1, 1),
        horizon="1-3 个月",
        confidence=3,
        tilts={
            SaaBucket.EQUITY: 0.05,
            SaaBucket.FIXED_INCOME: -0.05,
            SaaBucket.CASH: 0.0,
            SaaBucket.OTHER: 0.0,
        },
        rationale={SaaBucket.EQUITY: "估值偏低", SaaBucket.FIXED_INCOME: "久期风险"},
    )
    policy = _policy(taa=taa)
    assert policy.effective_targets()[SaaBucket.EQUITY] == pytest.approx(0.55)
    assert "估值偏低" in taa.explain(_saa())


def test_taa_requires_balanced_tilts_and_rationale() -> None:
    with pytest.raises(PolicyError, match="合计必须为 0"):
        TaaTilt(
            as_of=date(2026, 1, 1),
            horizon="1 个月",
            confidence=3,
            tilts={
                SaaBucket.EQUITY: 0.05,
                SaaBucket.FIXED_INCOME: 0.0,
                SaaBucket.CASH: 0.0,
                SaaBucket.OTHER: 0.0,
            },
            rationale={SaaBucket.EQUITY: "理由"},
        )
    with pytest.raises(PolicyError, match="缺少理由"):
        TaaTilt(
            as_of=date(2026, 1, 1),
            horizon="1 个月",
            confidence=3,
            tilts={
                SaaBucket.EQUITY: 0.05,
                SaaBucket.FIXED_INCOME: -0.05,
                SaaBucket.CASH: 0.0,
                SaaBucket.OTHER: 0.0,
            },
            rationale={SaaBucket.EQUITY: "只有一条理由"},
        )


def test_taa_band_breach_is_rejected() -> None:
    taa = TaaTilt(
        as_of=date(2026, 1, 1),
        horizon="1 个月",
        confidence=3,
        tilts={
            SaaBucket.EQUITY: 0.25,
            SaaBucket.FIXED_INCOME: -0.25,
            SaaBucket.CASH: 0.0,
            SaaBucket.OTHER: 0.0,
        },
        rationale={SaaBucket.EQUITY: "进攻", SaaBucket.FIXED_INCOME: "防守"},
    )
    with pytest.raises(PolicyBandError, match="突破 SAA 区间"):
        taa.apply(_saa())


def test_allocation_policy_json_roundtrip(tmp_path) -> None:
    path = _policy().save_json(tmp_path / "policy.json")
    loaded = AllocationPolicy.load_json(path)
    assert loaded.policy_id == "policy-1"
    assert loaded.effective_targets()[SaaBucket.CASH] == pytest.approx(0.2)
    assert "再平衡" in loaded.explain()
    assert json.dumps(loaded.to_dict(), ensure_ascii=False)


def test_rebalance_threshold_generates_trades() -> None:
    report = demo_advisor_context().portfolio.valuation
    proposal = propose_rebalance(report, _policy(), as_of=report.as_of)
    assert proposal.triggered is True
    assert proposal.trigger == "threshold"
    actions = {trade.bucket: trade.action for trade in proposal.trades}
    assert actions[SaaBucket.EQUITY] == "sell"
    assert actions[SaaBucket.FIXED_INCOME] == "buy"
    assert proposal.gross_trade_value > 0
    assert proposal.estimated_cost > 0
    assert "再平衡建议" in proposal.explain()


def test_rebalance_no_trigger_when_within_threshold() -> None:
    report = demo_advisor_context().portfolio.valuation
    policy = _policy(rule=_rule(threshold=0.5))
    proposal = propose_rebalance(report, policy, as_of=report.as_of)
    assert proposal.triggered is False
    assert proposal.trades == ()
    assert "未触发" in proposal.explain()


def test_rebalance_min_trade_skips_small_adjustments() -> None:
    report = demo_advisor_context().portfolio.valuation
    policy = _policy(rule=_rule(min_trade_value=100_000_000))
    proposal = propose_rebalance(report, policy, as_of=report.as_of)
    assert proposal.triggered is True
    assert proposal.trades == ()
    assert proposal.skipped


def test_rebalance_max_turnover_scales_trades() -> None:
    report = demo_advisor_context().portfolio.valuation
    policy = _policy(rule=_rule(max_turnover=0.01))
    proposal = propose_rebalance(report, policy, as_of=report.as_of)
    assert proposal.gross_trade_value / report.total_value == pytest.approx(0.01, abs=1e-6)
    assert any("最大换手" in item for item in proposal.skipped)


def test_rebalance_calendar_and_manual_force() -> None:
    report = demo_advisor_context().portfolio.valuation
    rule = _rule(kind=RebalanceKind.CALENDAR, calendar_months=(12,), day_of_month=1)
    calendar = propose_rebalance(report, _policy(rule=rule), as_of=date(2026, 12, 4))
    assert calendar.trigger == "calendar"
    repeated = propose_rebalance(
        report,
        _policy(rule=rule),
        as_of=date(2026, 12, 4),
        last_rebalanced=date(2026, 12, 1),
    )
    assert repeated.triggered is False
    manual = propose_rebalance(report, _policy(rule=_rule(threshold=0.9)), as_of=report.as_of, force=True)
    assert manual.trigger == "manual"
    assert json.dumps(manual.to_dict(), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 4. IPS 检查与统一上下文
# ---------------------------------------------------------------------------


def test_demo_context_passes_and_is_explainable() -> None:
    context = demo_advisor_context()
    assert context.ips_check.passed is True
    assert context.total_value > 0
    assert context.source == "demo"
    assert "IPS" in context.explain()
    assert json.dumps(context.to_dict(), ensure_ascii=False)


def test_drawdown_and_liquidity_breaches() -> None:
    report = demo_advisor_context().portfolio.valuation
    drawdown = evaluate_ips(report, demo_ips(), demo_policy(), drawdown=0.25)
    assert drawdown.passed is False
    assert any(item.code == "DRAWDOWN_BREACH" for item in drawdown.alerts)
    tight = replace(
        demo_ips(),
        liquidity_needs=(LiquidityNeed("大额支出", 10_000_000, "CNY", 30),),
    )
    shortfall = evaluate_ips(report, tight, demo_policy())
    assert any(item.code == "LIQUIDITY_SHORTFALL" for item in shortfall.alerts)
    assert shortfall.liquidity_coverage < 1


def test_single_security_and_excluded_industry_breaches() -> None:
    report = demo_advisor_context().portfolio.valuation
    tight = replace(
        demo_ips(),
        restrictions=(
            Restriction("single", RestrictionKind.MAX_SINGLE_SECURITY, "单券 1%", 0.01),
            Restriction("industry", RestrictionKind.EXCLUDE_INDUSTRY, "排除食品饮料", scope="食品饮料"),
        ),
    )
    check = evaluate_ips(report, tight)
    codes = {item.code for item in check.alerts}
    assert "MAX_SINGLE_SECURITY" in codes
    assert "EXCLUDED_INDUSTRY" in codes
    assert check.passed is False


def test_saa_band_warning_does_not_fail_ips() -> None:
    report = demo_advisor_context().portfolio.valuation
    policy = replace(
        demo_policy(),
        saa=replace(
            demo_policy().saa,
            bands={
                SaaBucket.EQUITY: (0.5, 0.7),
                SaaBucket.FIXED_INCOME: (0.2, 0.4),
                SaaBucket.CASH: (0.05, 0.10),
                SaaBucket.OTHER: (0.0, 0.05),
            },
        ),
    )
    check = evaluate_ips(report, demo_ips(), policy)
    assert any(item.code == "SAA_BAND" and item.severity == "warning" for item in check.alerts)
    assert check.passed is True


def test_build_advisor_context_requires_ips_and_demo_flag() -> None:
    with pytest.raises(PolicyError, match="IPS 账本为空"):
        build_advisor_context(demo_family(), demo_market_snapshot(), IpsBook("empty"), demo_policy(), allow_demo=True)
    with pytest.raises(NonTushareQuoteError):
        build_advisor_context(demo_family(), demo_market_snapshot(), demo_ips_book(), demo_policy())


# ---------------------------------------------------------------------------
# 5. 评审回归：跨账户聚合、草稿 IPS、前视、未实现限制
# ---------------------------------------------------------------------------


def _same_security_two_accounts() -> tuple[SecuritiesBook, MarketSnapshot]:
    book = SecuritiesBook("跨账户测试", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_instrument(
        SecurityInstrument("600000.SH", "示例银行", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, "示例银行", "银行")
    )
    for account_id in ("acc-a", "acc-b"):
        book.add_account(Account(account_id, account_id, ("m1",), "CNY", frozenset({AccountTag.CORE})))
        book.add_cash_balance(CashBalance(account_id, "CNY", 30_000, "现金"))
        book.add_holding(Holding(account_id, "600000.SH", 1_000, 10_000, date(2024, 1, 2)))
    snapshot = MarketSnapshot(
        AS_OF,
        {"600000.SH": Quote("600000.SH", 20.0, AS_OF, "tushare", "CNY")},
        {},
        "tushare",
    )
    return book, snapshot


def test_single_security_limit_aggregates_across_accounts() -> None:
    book, snapshot = _same_security_two_accounts()
    report = book.valuate(snapshot)
    assert report.total_value == pytest.approx(100_000)
    ips = replace(
        _ips(liquidity_needs=(LiquidityNeed("最低流动性", 1, "CNY", 30),)),
        restrictions=(Restriction("single", RestrictionKind.MAX_SINGLE_SECURITY, "单券 30%", 0.30),),
    )
    check = evaluate_ips(report, ips)
    assert any(item.code == "MAX_SINGLE_SECURITY" for item in check.alerts)
    assert check.passed is False


def test_draft_ips_is_not_treated_as_active_policy() -> None:
    book = IpsBook("ips-1")
    book.add(_ips(status=IpsStatus.DRAFT))
    assert book.current() is None
    with pytest.raises(PolicyError, match="生效版本"):
        build_advisor_context(demo_family(), demo_market_snapshot(), book, demo_policy(), allow_demo=True)
    book.activate(1)
    context = build_advisor_context(demo_family(), demo_market_snapshot(), book, demo_policy(), allow_demo=True)
    assert context.ips.status is IpsStatus.ACTIVE


def test_policy_effective_dates_reject_forward_looking_review() -> None:
    report = demo_advisor_context().portfolio.valuation
    future_saa = replace(
        demo_policy(),
        saa=replace(demo_policy().saa, effective_date=date(2027, 1, 1)),
        taa=None,
    )
    with pytest.raises(PolicyError, match="SAA 生效日"):
        evaluate_ips(report, demo_ips(), future_saa)
    with pytest.raises(PolicyError, match="SAA 生效日"):
        propose_rebalance(report, future_saa, as_of=report.as_of)
    with pytest.raises(PolicyError, match="SAA 生效日"):
        build_advisor_context(
            demo_family(), demo_market_snapshot(), demo_ips_book(), future_saa, allow_demo=True
        )

    future_taa = replace(
        demo_policy(),
        taa=replace(demo_policy().taa, as_of=date(2027, 1, 1)),
    )
    with pytest.raises(PolicyError, match="TAA 日期"):
        evaluate_ips(report, demo_ips(), future_taa)
    with pytest.raises(PolicyError, match="TAA 日期"):
        propose_rebalance(report, future_taa, as_of=report.as_of)


def test_exclusion_scope_and_unimplemented_restrictions_are_not_silent() -> None:
    with pytest.raises(PolicyError, match="排除范围"):
        Restriction("bad", RestrictionKind.EXCLUDE_SECURITY, "空排除", scope="")
    with pytest.raises(PolicyError, match="排除范围"):
        Restriction("bad", RestrictionKind.EXCLUDE_INDUSTRY, "空白排除", scope=" , ")

    book = SecuritiesBook("衍生品测试", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(Account("acc-a", "账户", ("m1",), "CNY", frozenset({AccountTag.CORE})))
    book.add_instrument(
        SecurityInstrument(
            "510050.SH",
            "示例期权",
            AssetClass.ETF,
            "CNY",
            SaaBucket.EQUITY,
            "示例发行人",
            "衍生品",
            is_derivative=True,
        )
    )
    book.add_holding(Holding("acc-a", "510050.SH", 1_000, 10_000, date(2024, 1, 2)))
    snapshot = MarketSnapshot(
        AS_OF,
        {"510050.SH": Quote("510050.SH", 10.0, AS_OF, "tushare", "CNY")},
        {},
        "tushare",
    )
    report = book.valuate(snapshot)
    no_leverage = replace(
        _ips(liquidity_needs=(LiquidityNeed("最低流动性", 1, "CNY", 30),)),
        restrictions=(Restriction("no-lev", RestrictionKind.NO_LEVERAGE, "不使用杠杆"),),
    )
    check = evaluate_ips(report, no_leverage)
    assert any(item.code == "NO_LEVERAGE" for item in check.alerts)
    assert check.passed is False

    other = replace(
        _ips(liquidity_needs=(LiquidityNeed("最低流动性", 1, "CNY", 30),)),
        restrictions=(Restriction("manual", RestrictionKind.OTHER, "待人工复核"),),
    )
    check = evaluate_ips(report, other)
    assert any(item.code == "UNSUPPORTED_RESTRICTION" for item in check.alerts)
    assert check.passed is False


# ---------------------------------------------------------------------------
# 6. 评审回归：目标资金来源、流动性分档、成员口径、包结构
# ---------------------------------------------------------------------------


def test_goal_without_funding_accounts_is_unallocated_not_total_value() -> None:
    book, snapshot = _book_and_snapshot()
    report = book.valuate(snapshot)
    context = build_portfolio_context(book, report)
    goal = context.goal("goal-1")
    assert goal is not None
    assert goal.funding == "unallocated"
    assert goal.funded_value == pytest.approx(0.0)
    assert goal.progress == pytest.approx(0.0)
    assert goal.remaining == pytest.approx(goal.target_amount)

    demo = demo_advisor_context().portfolio
    assert all(item.funding == "accounts" for item in demo.goals)
    assert sum(item.funded_value for item in demo.goals) <= demo.total_value + 1


def test_liquidity_is_evaluated_by_horizon() -> None:
    report = demo_advisor_context().portfolio.valuation
    tight = replace(
        demo_ips(),
        liquidity_needs=(
            LiquidityNeed("应急金", 100_000, "CNY", 30),
            LiquidityNeed("一年支出", 600_000, "CNY", 365),
        ),
    )
    check = evaluate_ips(report, tight, demo_policy())
    assert check.liquidity_by_horizon["30d"] > 1
    assert check.liquidity_by_horizon["365d"] < 1
    assert any("365 天" in item.message for item in check.alerts)
    assert check.passed is False
    assert "liquidity_by_horizon" in check.to_dict()


def test_member_ids_are_unique_and_member_basis_is_explicit() -> None:
    with pytest.raises(AdvisorModelError, match="不能重复"):
        Account("acc-bad", "重复成员", ("m1", "m1"), "CNY")
    book, snapshot = _book_and_snapshot()
    context = build_portfolio_context(book, book.valuate(snapshot))
    assert context.by_member_basis == "equal_split"
    assert sum(context.by_member.values()) == pytest.approx(context.total_value)
    assert context.to_dict()["by_member_basis"] == "equal_split"


def test_advisor_package_is_regular_package() -> None:
    from astock import advisor

    assert advisor.__file__ is not None
    assert advisor.__file__.endswith("__init__.py")
