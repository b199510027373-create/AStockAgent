"""Today / Portfolio 驾驶舱用例（ADR-019 / plan-20261207-003）。

覆盖四条验收：
1. Today 一屏给出净资产、目标完成度、风险与今日最多 3 件事；
2. Portfolio 给出配置、风险 X 光、压力测试、绩效归因与再平衡观察；
3. 每个数字带 ``data_as_of`` 与来源，并可下钻到证据；
4. 只接受 Tushare 行情，拒绝未来数据；不渲染旧 13 Tab 入口。
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from typing import Any

import pandas as pd
import pytest

from astock.advisor.ips import (
    AdvisorContext,
    build_advisor_context,
    demo_advisor_context,
    demo_ips_book,
    demo_policy,
)
from astock.advisor.model import (
    Account,
    AccountTag,
    AssetClass,
    CashBalance,
    FamilyMember,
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


def _price_frame(*, factor: float, start: float = 100.0, rows: int = 300) -> pd.DataFrame:
    """构造 300 个交易日的几何价格；factor=2 表示资产日收益恰为基准 2 倍。"""

    dates = [AS_OF - timedelta(days=rows - 1 - index) for index in range(rows)]
    closes: list[float] = []
    price = start
    for index in range(rows):
        if index:
            price *= 1.0 + factor * _BENCH_RETURNS[(index - 1) % len(_BENCH_RETURNS)]
        closes.append(price)
    return pd.DataFrame({"trade_date": dates, "close": closes})


def _series(ts_code: str, *, factor: float) -> PriceSeries:
    return PriceSeries(ts_code, _price_frame(factor=factor), source="tushare", as_of=AS_OF)


def _context(
    *,
    equity_value: float = 600_000.0,
    cash: float = 400_000.0,
    stale_days: int = 0,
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
    for code, name in (("600000.SH", "示例银行"), ("600001.SH", "示例制造")):
        book.add_instrument(
            SecurityInstrument(code, name, AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, f"{name}集团", "银行")
        )
        shares = equity_value / 2 / 10.0
        book.add_holding(Holding("acc-main", code, shares, shares * 9.0, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", cash, "现金"))

    quote_date = AS_OF - timedelta(days=stale_days)
    snapshot = MarketSnapshot(
        AS_OF,
        {
            "600000.SH": Quote("600000.SH", 10.0, quote_date, "tushare", "CNY"),
            "600001.SH": Quote("600001.SH", 10.0, quote_date, "tushare", "CNY"),
        },
        {},
        "tushare",
    )
    return build_advisor_context(book, snapshot, demo_ips_book(), demo_policy())


def _market(*, source: str = "tushare", as_of: date = AS_OF) -> MarketData:
    asset_a = _series("600000.SH", factor=2.0)
    asset_b = _series("600001.SH", factor=2.0)
    benchmark = PriceSeries(BENCHMARK, _price_frame(factor=1.0), source="tushare", as_of=AS_OF)
    profiles = {
        "600000.SH": SecurityProfile("600000.SH", "银行", 50_000_000_000.0, 10.0, 1.0, "tushare", AS_OF),
        "600001.SH": SecurityProfile("600001.SH", "银行", 2_000_000_000_000.0, 20.0, 2.0, "tushare", AS_OF),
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
    review = build_portfolio_review(context, market)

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
    review = build_portfolio_review(_context(), _market())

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
    review = build_portfolio_review(_context(), _market())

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
    review = build_portfolio_review(_context(), _market())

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
