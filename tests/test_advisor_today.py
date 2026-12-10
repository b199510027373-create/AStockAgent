"""Today / Portfolio 驾驶舱用例（ADR-019 / plan-20261207-003）。

覆盖四条验收：
1. Today 一屏给出净资产、目标完成度、风险与今日最多 3 件事；
2. Portfolio 给出配置、风险 X 光、压力测试、绩效归因与再平衡观察；
3. 每个数字带 ``data_as_of`` 与来源，并可下钻到证据；
4. 只接受 Tushare 行情，拒绝未来数据；不渲染旧 13 Tab 入口。
"""

from __future__ import annotations

import ast
import json
import math
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import gradio as gr
import pandas as pd
import pytest

from astock.advisor.ips import (
    AdvisorContext,
    IpsBook,
    Restriction,
    RestrictionKind,
    build_advisor_context,
    demo_advisor_context,
    demo_ips,
    demo_ips_book,
    demo_policy,
)
from astock.advisor.model import (
    Account,
    AccountTag,
    AssetClass,
    CashBalance,
    CashValue,
    FamilyMember,
    Goal,
    GoalType,
    Holding,
    MarketSnapshot,
    MemberRole,
    Quote,
    SaaBucket,
    SecuritiesBook,
    SecurityInstrument,
)
from astock.advisor.portfolio import (
    MarketData,
    MarketDataError,
    NonTushareDataError,
    PriceSeries,
    SecurityProfile,
    build_portfolio_review,
)
from astock.advisor.shell import build_advisor_shell
from astock.advisor.today import MAX_ACTIONS, TodayBriefing, build_today

AS_OF = date(2026, 12, 4)
BENCHMARK = "000300.SH"
_BENCH_RETURNS = (0.004, -0.002, 0.006, -0.003, 0.001)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _sourced(evidence: tuple[Any, ...]) -> None:
    assert evidence, "每个可下钻数字都必须带证据"
    for item in evidence:
        assert item.source
        assert item.data_as_of is not None
        assert item.ref


def _price_frame(
    *,
    factor: float,
    start: float = 100.0,
    rows: int = 300,
    as_of: date = AS_OF,
) -> pd.DataFrame:
    """构造 300 个交易日的几何价格；factor=2 表示资产日收益恰为基准 2 倍。"""

    dates = [as_of - timedelta(days=rows - 1 - index) for index in range(rows)]
    closes: list[float] = []
    price = start
    for index in range(rows):
        if index:
            price *= 1.0 + factor * _BENCH_RETURNS[(index - 1) % len(_BENCH_RETURNS)]
        closes.append(price)
    return pd.DataFrame({"trade_date": dates, "close": closes})


def _series(ts_code: str, *, factor: float, as_of: date = AS_OF) -> PriceSeries:
    return PriceSeries(ts_code, _price_frame(factor=factor, as_of=as_of), source="tushare", as_of=as_of)


def _context(
    *,
    equity_value: float = 600_000.0,
    cash: float = 400_000.0,
    stale_days: int = 0,
    single: bool = False,
    fi_value: float = 0.0,
    goals: tuple[Goal, ...] = (),
    ips_book: IpsBook | None = None,
) -> AdvisorContext:
    """两只权益各 30% + 现金 40%；权益日收益为基准 2 倍，便于精确断言 beta。"""

    book = SecuritiesBook("驾驶舱测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(
        Account(
            "acc-main",
            "主账户",
            ("m1",),
            "CNY",
            frozenset({AccountTag.CORE, AccountTag.TAXABLE}),
        )
    )
    instruments = (("600000.SH", "示例银行"), ("600001.SH", "示例制造"))
    count = 1 if single else 2
    for code, name in instruments[:count]:
        book.add_instrument(
            SecurityInstrument(code, name, AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, f"{name}集团", "银行")
        )
        shares = equity_value / count / 10.0
        book.add_holding(Holding("acc-main", code, shares, shares * 9.0, date(2024, 1, 2)))
    if fi_value:
        book.add_instrument(
            SecurityInstrument(
                "019547.SH", "示例国债", AssetClass.FIXED_INCOME, "CNY", SaaBucket.FIXED_INCOME, "财政部", "国债"
            )
        )
        book.add_holding(Holding("acc-main", "019547.SH", fi_value / 100.0, fi_value, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", cash, "现金"))
    for goal in goals:
        book.add_goal(goal)

    quote_date = AS_OF - timedelta(days=stale_days)
    quotes = {
        "600000.SH": Quote("600000.SH", 10.0, quote_date, "tushare", "CNY"),
        "600001.SH": Quote("600001.SH", 10.0, quote_date, "tushare", "CNY"),
    }
    if fi_value:
        quotes["019547.SH"] = Quote("019547.SH", 100.0, quote_date, "tushare", "CNY")
    snapshot = MarketSnapshot(AS_OF, quotes, {}, "tushare")
    return build_advisor_context(book, snapshot, ips_book or demo_ips_book(), demo_policy())


def _market(
    *,
    source: str = "tushare",
    as_of: date = AS_OF,
    benchmark_code: str = BENCHMARK,
    with_benchmark: bool = True,
) -> MarketData:
    asset_a = _series("600000.SH", factor=2.0, as_of=as_of)
    asset_b = _series("600001.SH", factor=2.0, as_of=as_of)
    benchmark = (
        PriceSeries(benchmark_code, _price_frame(factor=1.0, as_of=as_of), source="tushare", as_of=as_of)
        if with_benchmark
        else None
    )
    profiles = {
        "600000.SH": SecurityProfile("600000.SH", "银行", 50_000_000_000.0, 10.0, 1.0, "tushare", as_of),
        "600001.SH": SecurityProfile("600001.SH", "银行", 2_000_000_000_000.0, 20.0, 2.0, "tushare", as_of),
    }
    return MarketData(
        as_of=as_of,
        source=source,
        prices={"600000.SH": asset_a, "600001.SH": asset_b},
        benchmark=benchmark,
        profiles=profiles,
    )


# ---------------------------------------------------------------------------
# Today
# ---------------------------------------------------------------------------


def test_today_demo_shows_net_assets_goals_risk_and_actions() -> None:
    context = demo_advisor_context()
    briefing = build_today(context)

    assert isinstance(briefing, TodayBriefing)
    assert briefing.as_of == AS_OF
    assert briefing.source == "demo"
    assert briefing.net_assets.value == pytest.approx(5_689_000.0)
    assert briefing.net_assets.display == "¥5,689,000"
    assert briefing.goal_completion.value == pytest.approx(5_689_000.0 / 25_000_000.0)
    assert briefing.goal_completion.display == "22.76%"
    assert briefing.risk_level == "low"
    assert len(briefing.actions) <= MAX_ACTIONS
    assert len({action.action_id for action in briefing.actions}) == len(briefing.actions)

    for metric in (
        briefing.net_assets,
        briefing.invested,
        briefing.cash,
        briefing.goal_completion,
        briefing.risk,
    ):
        assert metric.data_as_of is not None
        assert metric.source
        assert metric.display

    for goal in briefing.goals:
        _sourced(goal.evidence)
    assert {goal.goal_id for goal in briefing.goals} == {
        "demo-goal-liquidity",
        "demo-goal-retire",
        "demo-goal-edu",
    }


def test_today_markdown_is_auditable_and_json_serializable() -> None:
    briefing = build_today(demo_advisor_context())
    markdown = briefing.to_markdown()

    for heading in ("一屏概览", "目标还差多少", "风险在哪", "今日 3 件事", "证据索引"):
        assert heading in markdown
    assert "数据时点" in markdown
    assert "来源" in markdown
    assert "13 Tab" not in markdown
    assert "Tab" not in markdown

    payload = briefing.to_dict()
    assert json.loads(json.dumps(payload, ensure_ascii=False))["workspace"] == "today"
    assert len(payload["actions"]) <= MAX_ACTIONS


def test_today_stale_quotes_surface_action_and_risk() -> None:
    context = _context(stale_days=10)
    briefing = build_today(context)

    assert briefing.net_assets.status == "stale"
    assert briefing.stale_positions == ("600000.SH", "600001.SH")
    assert any(action.action_id == "refresh-quotes" for action in briefing.actions)
    assert briefing.risk_level == "high"
    assert len(briefing.actions) == MAX_ACTIONS
    assert briefing.actions[0].severity == "critical"


def test_today_without_goals_marks_completion_unavailable() -> None:
    context = _context()
    briefing = build_today(context)

    assert briefing.goal_completion.status == "unavailable"
    assert briefing.goal_completion.value is None
    assert briefing.goal_completion.display == "—"
    assert briefing.goal_completion.data_as_of is not None


def test_today_rejects_negative_staleness_threshold() -> None:
    with pytest.raises(ValueError):
        build_today(demo_advisor_context(), stale_after_days=-1)


# ---------------------------------------------------------------------------
# Portfolio
# ---------------------------------------------------------------------------


def test_portfolio_without_market_keeps_config_and_marks_unknowns() -> None:
    context = demo_advisor_context()
    review = build_portfolio_review(context)

    assert review.workspace == "portfolio"
    assert review.market_source is None
    assert [row.label for row in review.allocation.rows] == ["权益", "固收", "现金", "其他"]
    assert sum(row.target_weight for row in review.allocation.rows) == pytest.approx(1.0)
    assert sum(row.current_weight for row in review.allocation.rows) == pytest.approx(1.0)
    for row in review.allocation.rows:
        _sourced(row.evidence)
    assert review.risk.beta.status == "unavailable"
    assert review.risk.volatility.status == "unavailable"
    assert review.performance.portfolio_return.status == "unavailable"
    assert review.performance.portfolio_return.value is None
    assert review.rebalance.triggered is False
    assert review.rebalance.rows
    assert "13 Tab" not in review.to_markdown()


def test_portfolio_beta_volatility_stress_and_performance() -> None:
    context = _context()
    market = _market()
    review = build_portfolio_review(context, market, coverage_floor=0.5)

    assert review.market_source == "tushare"
    assert review.market_as_of == AS_OF
    assert review.risk.coverage == pytest.approx(0.6)
    assert review.risk.beta.status == "ok"
    assert review.risk.beta.value == pytest.approx(1.2, rel=1e-9)
    assert review.risk.volatility.status == "ok"

    asset_returns = (
        _series("600000.SH", factor=2.0).frame.tail(253).set_index("trade_date")["close"].pct_change().dropna()
    )
    expected_vol = 0.6 * float(asset_returns.std(ddof=1) * math.sqrt(252))
    assert review.risk.volatility.value == pytest.approx(expected_vol, rel=1e-6)

    stress = {item.scenario_id: item for item in review.stress}
    assert stress["equity_down_20"].impact == pytest.approx(-240_000.0)
    assert stress["equity_down_20"].impact_pct == pytest.approx(-0.24)
    assert stress["equity_down_20"].status == "ok"
    assert stress["rates_up_100bp"].impact == pytest.approx(0.0)
    assert stress["stagflation"].impact == pytest.approx(-180_000.0)
    for item in review.stress:
        assert item.assumptions
        _sourced(item.evidence)

    performance = review.performance
    assert performance.method == "current_holdings_proxy"
    assert performance.portfolio_return.status == "ok"
    assert performance.coverage == pytest.approx(0.6)
    assert len(performance.contributions) == 2
    assert len(performance.by_bucket) == 1
    frame = _series("600000.SH", factor=2.0).frame.tail(253)
    expected_asset_return = float(frame.iloc[-1]["close"] / frame.iloc[0]["close"] - 1.0)
    for contribution in performance.contributions:
        assert contribution.weight == pytest.approx(0.3)
        assert contribution.return_value == pytest.approx(expected_asset_return)
        _sourced(contribution.evidence)
    assert performance.portfolio_return.value == pytest.approx(0.6 * expected_asset_return)
    assert performance.benchmark_return.status == "ok"
    assert performance.excess_return.value == pytest.approx(
        performance.portfolio_return.value - performance.benchmark_return.value
    )


def test_portfolio_factor_and_market_cap_exposures() -> None:
    review = build_portfolio_review(_context(), _market(), coverage_floor=0.5)

    factors = {factor.factor_id: factor for factor in review.risk.factors}
    assert factors["size"].status == "ok"
    assert factors["value"].status == "ok"
    assert factors["size"].display
    assert factors["value"].display
    for factor in review.risk.factors:
        assert factor.data_as_of is not None
        assert factor.source
        _sourced(factor.evidence)

    caps = {row.label: row for row in review.risk.market_caps}
    assert caps["中盘 (200-1000亿)"].weight == pytest.approx(0.3)
    assert caps["超大盘 (≥5000亿)"].weight == pytest.approx(0.3)
    industries = {row.label: row for row in review.risk.industries}
    assert industries["银行"].weight == pytest.approx(0.6)
    assert industries["现金"].weight == pytest.approx(0.4)


def test_portfolio_rebalance_is_observation_only() -> None:
    review = build_portfolio_review(_context(), _market(), coverage_floor=0.5)

    assert review.rebalance.triggered is True
    assert review.rebalance.trigger is not None
    assert review.rebalance.rows
    assert review.rebalance.estimated_cost >= 0
    assert any(row.action in {"buy", "sell"} for row in review.rebalance.rows)
    assert not hasattr(review.rebalance, "orders")
    assert "再平衡" in review.to_markdown()


def test_portfolio_rejects_non_tushare_market_unless_demo_allowed() -> None:
    context = demo_advisor_context()
    market = _market(source="demo")

    with pytest.raises(NonTushareDataError):
        build_portfolio_review(context, market)
    review = build_portfolio_review(context, market, allow_demo=True)
    assert review.market_source == "demo"


def test_portfolio_rejects_future_market_data() -> None:
    context = demo_advisor_context()
    future = _market(as_of=AS_OF + timedelta(days=1))

    with pytest.raises(MarketDataError):
        build_portfolio_review(context, future)
    with pytest.raises(MarketDataError):
        PriceSeries(
            "600000.SH",
            _price_frame(factor=1.0),
            source="tushare",
            as_of=AS_OF - timedelta(days=1),
        )


def test_portfolio_evidence_and_sources_are_complete() -> None:
    review = build_portfolio_review(_context(), _market(), coverage_floor=0.5)

    for row in review.allocation.rows:
        _sourced(row.evidence)
    for row in review.allocation.by_account:
        _sourced(row.evidence)
    for metric in (*review.risk.concentration, review.risk.beta, review.risk.volatility):
        assert metric.data_as_of is not None
        assert metric.source
    for item in review.stress:
        _sourced(item.evidence)
    for contribution in review.performance.contributions:
        _sourced(contribution.evidence)
    for row in review.rebalance.rows:
        _sourced(row.evidence)

    markdown = review.to_markdown()
    assert "证据索引" in markdown
    assert "数据时点" in markdown
    assert "来源" in markdown
    assert "13 Tab" not in markdown
    payload = review.to_dict()
    assert json.loads(json.dumps(payload, ensure_ascii=False))["workspace"] == "portfolio"


def test_today_goal_completion_excludes_unallocated_goals_from_denominator() -> None:
    bound = Goal(
        "g-bound",
        "已绑定目标",
        GoalType.RETIREMENT,
        2_000_000.0,
        "CNY",
        AS_OF + timedelta(days=365),
        funding_account_ids=("acc-main",),
    )
    unallocated = Goal(
        "g-unallocated",
        "未分配目标",
        GoalType.LIQUIDITY,
        1_000_000.0,
        "CNY",
        AS_OF + timedelta(days=180),
    )
    briefing = build_today(_context(goals=(bound, unallocated)))

    # 绑定账户市值 100 万 / 已绑定目标 200 万 = 50%；未分配的 100 万目标不得进分母。
    assert briefing.goal_completion.value == pytest.approx(0.5)
    assert briefing.goal_completion.display == "50.00%"
    assert "1 个未分配资金来源的目标未计入" in briefing.goal_completion.note
    funding = {goal.goal_id: goal.funding for goal in briefing.goals}
    assert funding["g-unallocated"] == "unallocated"


def test_today_goal_due_within_a_month_does_not_overflow() -> None:
    goal = Goal(
        "g-soon",
        "下月到期",
        GoalType.LIQUIDITY,
        10_000_000.0,
        "CNY",
        AS_OF + timedelta(days=5),
        funding_account_ids=("acc-main",),
    )
    briefing = build_today(_context(goals=(goal,)))
    snapshot = briefing.goals[0]

    assert snapshot.years_left == pytest.approx(0.014)
    assert snapshot.required_return is None
    assert snapshot.on_track is False
    assert any(action.action_id == "goal-off-track:g-soon" for action in briefing.actions)
    why = next(action.why for action in briefing.actions if action.action_id == "goal-off-track:g-soon")
    assert "不足 1 个月" in why


@pytest.mark.parametrize(("stale_days", "expected"), [(2, "ok"), (3, "ok"), (4, "stale")])
def test_today_stale_boundary_matches_quote_age_threshold(stale_days: int, expected: str) -> None:
    briefing = build_today(_context(stale_days=stale_days), stale_after_days=3)

    assert briefing.net_assets.status == expected
    assert briefing.cash.status == expected
    assert briefing.stale_positions == (() if stale_days <= 3 else ("600000.SH", "600001.SH"))


def test_today_missing_fx_degrades_cash_but_keeps_net_assets_available() -> None:
    context = _context()
    valuation = context.portfolio.valuation
    cash = (
        *valuation.cash,
        CashValue(account_id="acc-main", currency="USD", amount=1_000.0, base_value=7_000.0, weight=0.0),
    )
    valuation = replace(valuation, cash=cash, fx_rates={})
    context = replace(context, portfolio=replace(context.portfolio, valuation=valuation))

    briefing = build_today(context)

    assert briefing.cash.status == "unavailable"
    assert "1 个账户缺少汇率" in briefing.cash.note
    assert briefing.net_assets.status == "ok"
    assert briefing.net_assets.value == pytest.approx(context.portfolio.valuation.total_value)


def test_today_unsupported_restrictions_are_reviewed_not_called_breaches() -> None:
    ips = demo_ips()
    restrictions = (
        *ips.restrictions,
        Restriction("r-other", RestrictionKind.OTHER, "其他限制需人工复核"),
    )
    book = IpsBook(ips.ips_id)
    book.add(replace(ips, restrictions=restrictions), activate=True)
    briefing = build_today(_context(equity_value=450_000.0, cash=550_000.0, ips_book=book))

    assert briefing.risk_level == "high"
    assert "0 项越界" in briefing.risk.display
    assert "1 项待复核" in briefing.risk.display
    assert any(item.severity == "unsupported" for item in briefing.risk_items)
    action_ids = {action.action_id for action in briefing.actions}
    assert "review-ips-unsupported" in action_ids
    assert "fix-ips-breaches" not in action_ids


def test_today_concentration_uses_ips_configured_limit() -> None:
    ips = demo_ips()
    restrictions = tuple(
        replace(item, limit=0.20) if item.kind is RestrictionKind.MAX_SINGLE_SECURITY else item
        for item in ips.restrictions
    )
    book = IpsBook(ips.ips_id)
    book.add(replace(ips, restrictions=restrictions), activate=True)
    context = _context(ips_book=book)
    # 本用例只验证集中度提示读取 IPS 限额，不重复验证 IPS 越界告警。
    context = replace(context, ips_check=replace(context.ips_check, alerts=()))
    briefing = build_today(context)

    concentration = next(item for item in briefing.risk_items if item.code == "CONCENTRATION")
    assert "上限 20.00%" in concentration.message


def test_portfolio_volatility_for_single_holding_uses_its_own_series() -> None:
    context = _context(single=True)
    review = build_portfolio_review(context, _market(), coverage_floor=0.5)
    asset_returns = (
        _series("600000.SH", factor=2.0).frame.tail(253).set_index("trade_date")["close"].pct_change().dropna()
    )
    expected_vol = 0.6 * float(asset_returns.std(ddof=1) * math.sqrt(252))

    assert review.risk.vol_coverage == pytest.approx(0.6)
    assert review.risk.volatility.status == "ok"
    assert review.risk.volatility.value == pytest.approx(expected_vol, rel=1e-6)
    assert "下限" in review.risk.volatility.note


def test_portfolio_default_coverage_floor_is_eighty_percent() -> None:
    context = _context(equity_value=600_000.0, cash=400_000.0)
    review = build_portfolio_review(context, _market())

    assert review.risk.vol_coverage == pytest.approx(0.6)
    assert review.risk.volatility.status == "unavailable"
    assert "80.00%" in review.risk.volatility.note
    assert review.performance.portfolio_return.status == "unavailable"
    assert review.performance.portfolio_return.display == "—"


def test_portfolio_missing_benchmark_does_not_zero_whole_coverage() -> None:
    review = build_portfolio_review(_context(), _market(with_benchmark=False), coverage_floor=0.5)

    assert review.risk.beta_coverage == 0.0
    assert review.risk.vol_coverage == pytest.approx(0.6)
    assert review.risk.coverage == pytest.approx(0.6)
    assert review.risk.beta.status == "unavailable"
    assert "缺少基准" in review.risk.beta.note
    assert any("缺少基准" in note for note in review.risk.notes)


def test_portfolio_benchmark_staleness_is_explicit_with_its_own_code() -> None:
    market = _market(as_of=AS_OF - timedelta(days=2), benchmark_code="000905.SH")
    review = build_portfolio_review(_context(), market, coverage_floor=0.5)

    assert review.performance.benchmark_return.status == "stale"
    assert review.performance.benchmark_return.source == "tushare"
    assert "000905.SH" in review.performance.benchmark_return.note
    assert "过期" in review.performance.benchmark_return.note
    assert review.performance.excess_return.status == "stale"


def test_portfolio_benchmark_staleness_uses_benchmark_as_of_not_market_as_of() -> None:
    market = _market()
    benchmark = _series(BENCHMARK, factor=1.0, as_of=AS_OF - timedelta(days=1))
    market = replace(market, benchmark=benchmark)

    review = build_portfolio_review(_context(), market, coverage_floor=0.5)

    assert review.performance.benchmark_return.status == "stale"
    assert review.performance.benchmark_return.data_as_of == AS_OF - timedelta(days=1)
    assert "过期" in review.performance.benchmark_return.note


def test_portfolio_rate_shock_uses_configured_duration() -> None:
    context = _context(fi_value=100_000.0, cash=300_000.0)
    review = build_portfolio_review(context, _market(), rate_duration=5.0, coverage_floor=0.5)
    stress = {item.scenario_id: item for item in review.stress}

    assert stress["rates_up_100bp"].impact == pytest.approx(-5_000.0)
    assert stress["rates_up_100bp"].status == "assumption"
    assert any("久期 5.0" in line for line in stress["rates_up_100bp"].assumptions)


def test_app_tushare_adapter_builds_auditable_context(monkeypatch: pytest.MonkeyPatch) -> None:
    import app as app_module

    book = SecuritiesBook("适配器测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(
        Account("acc-main", "主账户", ("m1",), "CNY", frozenset({AccountTag.CORE, AccountTag.TAXABLE}))
    )
    book.add_instrument(
        SecurityInstrument("600000.SH", "示例银行", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, "示例集团", "银行")
    )
    book.add_holding(Holding("acc-main", "600000.SH", 1_000, 9_000, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", 100_000, "现金"))

    frame = _price_frame(factor=1.0)
    monkeypatch.setattr(app_module, "_load_daily", lambda code, **kwargs: frame.copy())

    context, market = app_module._build_advisor_context_from_tushare(book, demo_ips_book(), demo_policy())

    assert context.portfolio.valuation.as_of == AS_OF
    assert context.portfolio.valuation.total_value > 100_000
    assert market.source == "tushare"
    assert market.benchmark is not None
    assert market.benchmark.ts_code == BENCHMARK
    assert set(market.prices) == {"600000.SH"}
    assert market.prices["600000.SH"].source == "tushare"
    assert market.benchmark.source == "tushare"


def test_app_adapter_degrades_single_missing_quote_instead_of_failing_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app as app_module
    monkeypatch.delenv("ASTOCK_ADVISOR_DEMO", raising=False)

    book = SecuritiesBook("适配器降级家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(
        Account("acc-main", "主账户", ("m1",), "CNY", frozenset({AccountTag.CORE, AccountTag.TAXABLE}))
    )
    for code, name, currency in (
        ("600000.SH", "示例银行", "CNY"),
        ("600001.SH", "缺行情制造", "CNY"),
        ("600002.SH", "美元资产", "USD"),
    ):
        book.add_instrument(
            SecurityInstrument(code, name, AssetClass.EQUITY, currency, SaaBucket.EQUITY, "示例集团", "银行")
        )
        book.add_holding(Holding("acc-main", code, 1_000, 9_000, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", 100_000, "现金"))

    frame = _price_frame(factor=1.0)
    monkeypatch.setattr(
        app_module,
        "_load_daily",
        lambda code, **kwargs: frame.copy() if code == "600000.SH" else frame.iloc[0:0].copy(),
    )

    context, market = app_module._build_advisor_context_from_tushare(book, demo_ips_book(), demo_policy())

    assert set(market.prices) == {"600000.SH"}
    assert any("600001.SH" in note and "未计入" in note for note in market.notes)
    assert any("600002.SH" in note and "缺少汇率" in note for note in market.notes)
    assert {position.ts_code for position in context.portfolio.valuation.positions} == {"600000.SH"}
    assert context.portfolio.total_value > 100_000

    monkeypatch.setenv("ASTOCK_ADVISOR_BOOK", "book.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_IPS", "ips.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_POLICY", "policy.json")
    monkeypatch.setattr(app_module.SecuritiesBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.IpsBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.AllocationPolicy, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module, "_build_advisor_context_from_tushare", lambda *args: (context, market))

    rendered = app_module._advisor_workspace_markdown()
    assert "数据降级" in rendered["today"]
    assert "600001.SH" in rendered["today"]
    assert "净资产" in rendered["today"]


def test_shell_renders_workspace_markdown_and_falls_back_to_static_html() -> None:
    with gr.Blocks() as wired:
        build_advisor_shell(
            research_builder=lambda: None,
            workspace_markdown={"today": "# 今日动态", "portfolio": "## 配置动态"},
        )
    props = {
        component["props"].get("elem_id"): component["props"]
        for component in wired.get_config_file()["components"]
        if component["props"].get("elem_id")
    }
    assert props["ad-workspace-md-today"]["value"] == "# 今日动态"
    assert props["ad-workspace-md-portfolio"]["value"] == "## 配置动态"

    with gr.Blocks() as fallback:
        build_advisor_shell(research_builder=lambda: None, workspace_markdown={})
    fallback_props = {
        component["props"].get("elem_id"): component["props"]
        for component in fallback.get_config_file()["components"]
        if component["props"].get("elem_id")
    }
    assert "ad-workspace-md-today" not in fallback_props
    assert "ad-workspace-md-portfolio" not in fallback_props
    values = " ".join(
        str(component["props"].get("value", ""))
        for component in fallback.get_config_file()["components"]
        if component.get("type") == "html"
    )
    assert "导入账本后自动计算" in values
    assert "导入持仓后，集中度" in values


def test_app_wires_computed_workspaces_into_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    import app as app_module

    monkeypatch.delenv("ASTOCK_ADVISOR_DEMO", raising=False)
    monkeypatch.delenv("ASTOCK_ADVISOR_BOOK", raising=False)
    monkeypatch.delenv("ASTOCK_ADVISOR_IPS", raising=False)
    monkeypatch.delenv("ASTOCK_ADVISOR_POLICY", raising=False)
    fallback = app_module._advisor_workspace_markdown()
    assert "接入资产账本" in fallback["today"]
    assert "接入资产账本" in fallback["portfolio"]

    monkeypatch.setenv("ASTOCK_ADVISOR_BOOK", "book.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_IPS", "ips.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_POLICY", "policy.json")
    context = demo_advisor_context()
    monkeypatch.setattr(app_module.SecuritiesBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.IpsBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.AllocationPolicy, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module, "_build_advisor_context_from_tushare", lambda *args: (context, _market()))

    rendered = app_module._advisor_workspace_markdown()
    assert "一屏概览" in rendered["today"]
    assert "数据时点" in rendered["today"]
    assert "配置" in rendered["portfolio"]
    assert "再平衡" in rendered["portfolio"]


def test_app_module_passes_workspace_markdown_into_shell() -> None:
    tree = ast.parse(Path("app.py").read_text(encoding="utf-8"))
    blocks = [
        node
        for node in tree.body
        if isinstance(node, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and getattr(item.context_expr.func, "attr", None) == "Blocks"
            for item in node.items
        )
    ]
    assert len(blocks) == 1
    calls = [
        node
        for node in ast.walk(blocks[0])
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "build_advisor_shell"
    ]
    assert len(calls) == 1
    keyword = next(keyword for keyword in calls[0].keywords if keyword.arg == "workspace_markdown")
    assert isinstance(keyword.value, ast.Call)
    assert getattr(keyword.value.func, "id", None) == "_advisor_workspace_markdown"
    assert keyword.value.args == []
    assert keyword.value.keywords == []


def test_app_adapter_cash_only_book_renders_instead_of_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import app as app_module
    monkeypatch.delenv("ASTOCK_ADVISOR_DEMO", raising=False)

    book = SecuritiesBook("现金-only 家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(
        Account("acc-main", "主账户", ("m1",), "CNY", frozenset({AccountTag.CORE, AccountTag.TAXABLE}))
    )
    book.add_instrument(
        SecurityInstrument("600001.SH", "缺行情制造", AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, "示例集团", "银行")
    )
    book.add_holding(Holding("acc-main", "600001.SH", 1_000, 9_000, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", 100_000, "现金"))

    monkeypatch.setattr(app_module, "_load_daily", lambda code, **kwargs: pd.DataFrame())

    context, market = app_module._build_advisor_context_from_tushare(book, demo_ips_book(), demo_policy())

    assert market.prices == {}
    assert any("600001.SH" in note and "没有 Tushare 行情" in note for note in market.notes)
    assert any("仅展示现金" in note for note in market.notes)
    assert context.portfolio.valuation.positions == ()
    assert context.portfolio.valuation.total_value == pytest.approx(100_000)

    monkeypatch.setenv("ASTOCK_ADVISOR_BOOK", "book.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_IPS", "ips.json")
    monkeypatch.setenv("ASTOCK_ADVISOR_POLICY", "policy.json")
    monkeypatch.setattr(app_module.SecuritiesBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.IpsBook, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module.AllocationPolicy, "load_json", staticmethod(lambda path: object()))
    monkeypatch.setattr(app_module, "_build_advisor_context_from_tushare", lambda *args: (context, market))

    rendered = app_module._advisor_workspace_markdown()
    assert "数据降级" in rendered["today"]
    assert "600001.SH" in rendered["today"]
    assert "净资产" in rendered["today"]
    assert "取数失败" not in rendered["today"]
