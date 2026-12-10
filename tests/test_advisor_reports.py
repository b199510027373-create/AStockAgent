"""Reports / 预测台账用例（ADR-019 / plan-20261207-006）。

覆盖四条验收：

1. 季报含净值 / 归因 / 决策 / 风险 / 目标；
2. 预测台账可评分、可复盘（预测 / 置信度 / 结果 / 误差 / Brier）；
3. 报告可导出 PDF / HTML / PNG，文件名与报告头带数据时点；
4. 报告不夸大收益，alpha 未证明常驻，事实与推断分列。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from astock.advisor.ips import AdvisorContext, build_advisor_context, demo_advisor_context, demo_ips_book, demo_policy
from astock.advisor.memory import (
    DecisionLogEntry,
    ForecastRecord,
    ForecastStatus,
    MemorySnapshot,
    OutcomeReview,
    OutcomeVerdict,
    forecast_calibration,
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
from astock.advisor.portfolio import MarketData, PriceSeries, SecurityProfile, build_portfolio_review
from astock.advisor.reports import (
    ALPHA_STATEMENT,
    ForecastLedger,
    NavPoint,
    Quarter,
    ReportEntry,
    ReportError,
    ReportExportError,
    ScoredForecast,
    build_quarterly_report,
    export_report,
    score_forecast,
    score_forecasts,
)
from astock.advisor.today import build_today

AS_OF = date(2026, 12, 4)
BENCHMARK = "000300.SH"
_BENCH_RETURNS = (0.004, -0.002, 0.006, -0.003, 0.001)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _price_frame(*, factor: float, start: float = 100.0, rows: int = 300, as_of: date = AS_OF) -> pd.DataFrame:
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


def _context(*, equity_value: float = 600_000.0, cash: float = 400_000.0) -> AdvisorContext:
    book = SecuritiesBook("报告测试家族", "CNY")
    book.add_member(FamilyMember("m1", "成员一", MemberRole.PRINCIPAL, 1980))
    book.add_account(
        Account("acc-main", "主账户", ("m1",), "CNY", frozenset({AccountTag.CORE, AccountTag.TAXABLE}))
    )
    for code, name in (("600000.SH", "示例银行"), ("600001.SH", "示例制造")):
        book.add_instrument(
            SecurityInstrument(code, name, AssetClass.EQUITY, "CNY", SaaBucket.EQUITY, f"{name}集团", "银行")
        )
        shares = equity_value / 2.0 / 10.0
        book.add_holding(Holding("acc-main", code, shares, shares * 9.0, date(2024, 1, 2)))
    book.add_cash_balance(CashBalance("acc-main", "CNY", cash, "现金"))
    quotes = {
        "600000.SH": Quote("600000.SH", 10.0, AS_OF, "tushare", "CNY"),
        "600001.SH": Quote("600001.SH", 10.0, AS_OF, "tushare", "CNY"),
    }
    snapshot = MarketSnapshot(AS_OF, quotes, {}, "tushare")
    return build_advisor_context(book, snapshot, demo_ips_book(), demo_policy())


def _market() -> MarketData:
    return MarketData(
        as_of=AS_OF,
        source="tushare",
        prices={
            "600000.SH": _series("600000.SH", factor=2.0),
            "600001.SH": _series("600001.SH", factor=2.0),
        },
        benchmark=PriceSeries(BENCHMARK, _price_frame(factor=1.0), source="tushare", as_of=AS_OF),
        profiles={
            "600000.SH": SecurityProfile("600000.SH", "银行", 50_000_000_000.0, 10.0, 1.0, "tushare", AS_OF),
            "600001.SH": SecurityProfile("600001.SH", "银行", 2_000_000_000_000.0, 20.0, 2.0, "tushare", AS_OF),
        },
    )


def _memory() -> MemorySnapshot:
    created = datetime(2026, 10, 2, tzinfo=UTC)
    hit = ForecastRecord(
        forecast_id="f-hit",
        decision_id="dec-1",
        statement="沪深300 四季度不会跌破 4,000 点",
        probability=0.7,
        due_date=date(2026, 11, 20),
        status=ForecastStatus.HIT,
        resolution="截止日 000300.SH 收 4,120 点，未跌破 4,000",
        resolved_at=datetime(2026, 11, 20, 15, 30, tzinfo=UTC),
        created_at=created,
    )
    miss = ForecastRecord(
        forecast_id="f-miss",
        decision_id="dec-1",
        statement="红利低波 11 月跑赢沪深300",
        probability=0.4,
        due_date=date(2026, 11, 25),
        status=ForecastStatus.MISS,
        resolution="11 月红利低波 −1.2%，沪深300 +1.5%，未跑赢",
        resolved_at=datetime(2026, 11, 25, 15, 30, tzinfo=UTC),
        created_at=created,
    )
    open_ = ForecastRecord(
        forecast_id="f-open",
        decision_id="dec-2",
        statement="明年一季度不追高久期",
        probability=0.55,
        due_date=date(2027, 1, 15),
        status=ForecastStatus.OPEN,
        created_at=datetime(2026, 11, 10, tzinfo=UTC),
    )
    outcome = OutcomeReview(
        outcome_id="out-1",
        decision_id="dec-1",
        as_of=date(2026, 11, 26),
        verdict=OutcomeVerdict.AS_EXPECTED,
        realized_return=0.031,
        benchmark_return=0.02,
        excess_return=0.011,
        attribution="权益仓位贡献为主，现金拖累 0.2pp",
        lessons="预测写清可证伪条件后，结算争议更少",
        created_at=datetime(2026, 11, 26, tzinfo=UTC),
    )
    decision_1 = DecisionLogEntry(
        decision_id="dec-1",
        title="四季度维持 60/40",
        question="是否提高权益仓位到 70%？",
        status="confirmed",
        as_of=date(2026, 10, 1),
        data_as_of="2026-09-30",
        horizon="3M",
        recommendation="维持 60/40，不追高",
        confirmed_by="家主",
        confirmed_at="2026-10-01T09:00:00+00:00",
        forecasts=(hit, miss),
        outcomes=(outcome,),
    )
    decision_2 = DecisionLogEntry(
        decision_id="dec-2",
        title="久期不追高",
        question="是否拉长债久期？",
        status="confirmed",
        as_of=date(2026, 11, 10),
        data_as_of="2026-11-09",
        horizon="6M",
        recommendation="维持 3 年久期",
        confirmed_by="家主",
        confirmed_at="2026-11-10T09:00:00+00:00",
        forecasts=(open_,),
    )
    forecasts = (hit, miss, open_)
    return MemorySnapshot(
        decisions=(decision_1, decision_2),
        outcomes=(outcome,),
        forecasts=forecasts,
        calibration=forecast_calibration(list(forecasts)),
    )


def _cross_decision_memory() -> MemorySnapshot:
    """两份决策各自使用同一个 forecast_id（ledger 的复合主键允许）。"""

    created = datetime(2026, 10, 2, tzinfo=UTC)
    hit_a = ForecastRecord(
        forecast_id="fc-1",
        decision_id="dec-a",
        statement="沪深300 四季度不会跌破 4,000 点",
        probability=0.7,
        due_date=date(2026, 11, 20),
        status=ForecastStatus.HIT,
        resolution="截止日 000300.SH 收 4,120 点，未跌破 4,000",
        resolved_at=datetime(2026, 11, 20, 15, 30, tzinfo=UTC),
        created_at=created,
    )
    hit_b = ForecastRecord(
        forecast_id="fc-1",
        decision_id="dec-b",
        statement="红利低波 11 月跑赢沪深300",
        probability=0.6,
        due_date=date(2026, 11, 25),
        status=ForecastStatus.HIT,
        resolution="11 月红利低波 +2.1%，沪深300 +1.5%，跑赢",
        resolved_at=datetime(2026, 11, 25, 15, 30, tzinfo=UTC),
        created_at=created,
    )
    decisions = tuple(
        DecisionLogEntry(
            decision_id=record.decision_id,
            title=f"{record.decision_id} 的决策",
            question="测试用决策",
            status="confirmed",
            as_of=date(2026, 10, 1),
            data_as_of="2026-09-30",
            horizon="3M",
            recommendation="测试建议",
            confirmed_by="家主",
            confirmed_at="2026-10-01T09:00:00+00:00",
            forecasts=(record,),
        )
        for record in (hit_a, hit_b)
    )
    forecasts = (hit_a, hit_b)
    return MemorySnapshot(
        decisions=decisions,
        outcomes=(),
        forecasts=forecasts,
        calibration=forecast_calibration(list(forecasts)),
    )


@pytest.fixture(scope="module")
def full_report():
    context = demo_advisor_context()
    portfolio = build_portfolio_review(_context(), _market(), coverage_floor=0.5)
    return build_quarterly_report(
        context,
        briefing=build_today(context),
        portfolio=portfolio,
        memory=_memory(),
        nav_series=((date(2026, 10, 9), 5_000_000.0), (date(2026, 12, 4), 5_500_000.0)),
        generated_at=datetime(2026, 12, 20, 9, 30, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# 季报：净值 / 归因 / 决策 / 风险 / 目标 + 事实与推断分列
# ---------------------------------------------------------------------------


def test_report_covers_required_sections_and_marks_data_as_of(full_report) -> None:
    report = full_report
    assert report.report_id == "report-2026Q4"
    assert report.data_as_of == AS_OF
    assert report.quarter.start == date(2026, 10, 1)
    assert report.quarter.end == date(2026, 12, 31)

    # 净值：季度收益只由观测净值计算
    assert report.nav.period_return == pytest.approx(0.1)
    assert report.nav.start_value == pytest.approx(5_000_000.0)
    assert report.nav.end_value == pytest.approx(5_500_000.0)
    assert report.nav.status == "ok"
    # 绩效窗口与季度区间分开标注
    assert report.nav.window_start is not None
    assert "不是季报区间" in report.nav.note

    # 归因 / 决策 / 风险 / 目标
    assert report.attribution
    assert all(row.data_as_of is not None for row in report.attribution)
    assert {row.decision_id for row in report.decisions} == {"dec-1", "dec-2"}
    assert report.decisions[0].outcome_verdicts == ("as_expected",)
    assert report.risks is not None
    assert {row.goal_id for row in report.goals} == {
        "demo-goal-liquidity",
        "demo-goal-retire",
        "demo-goal-edu",
    }

    # 每个事实都带来源与数据时点，且 alpha 不进入事实
    assert report.facts
    for item in report.facts:
        assert isinstance(item, ReportEntry)
        assert item.kind == "fact"
        assert item.data_as_of is not None
        assert item.source
        assert "alpha" not in item.label.lower()
        assert "alpha" not in item.value.lower()

    # 推断与事实分列，且明确拒绝 alpha 推断
    assert report.inferences
    assert all(item.kind == "inference" for item in report.inferences)
    assert any("不能推断 alpha" in item.value for item in report.inferences)
    assert ALPHA_STATEMENT not in {item.value for item in report.facts}


def test_nav_end_fact_source_follows_memory_nav_when_present(full_report) -> None:
    briefing_value = build_today(demo_advisor_context()).net_assets.value
    assert briefing_value != pytest.approx(5_500_000.0)

    nav_end = next(item for item in full_report.facts if item.entry_id == "nav-end")
    nav_start = next(item for item in full_report.facts if item.entry_id == "nav-start")
    assert full_report.nav.end_value == pytest.approx(5_500_000.0)
    assert full_report.nav.source == "memory:nav"
    assert nav_end.source == "memory:nav"
    assert nav_end.ref == "nav_series[1]"
    assert nav_start.ref == "nav_series[0]"
    assert nav_end.label == "期末净资产（季内最后净值点）"
    assert "不是估值时点值" in nav_end.note
    assert "2026-12-04" in nav_end.note


def test_nav_end_fact_source_is_today_when_no_nav_series() -> None:
    context = demo_advisor_context()
    report = build_quarterly_report(context, briefing=build_today(context))
    briefing_value = build_today(context).net_assets.value

    nav_end = next(item for item in report.facts if item.entry_id == "nav-end")
    assert report.nav.end_value == pytest.approx(briefing_value)
    assert report.nav.source == "today:net_assets"
    assert nav_end.source == "today:net_assets"
    assert nav_end.ref == "today.net_assets"
    assert nav_end.label == "期末净资产（估值时点）"
    assert "估值时点值" in nav_end.note


def test_cross_quarter_nav_refs_and_chart_use_in_quarter_points(tmp_path: Path) -> None:
    from astock.advisor.reports import _chart_spec

    context = demo_advisor_context()
    report = build_quarterly_report(
        context,
        quarter=Quarter(2026, 3),
        briefing=build_today(context),
        nav_series=(
            (date(2026, 6, 20), 4_800_000.0),
            (date(2026, 7, 10), 5_000_000.0),
            (date(2026, 9, 25), 5_400_000.0),
            (date(2026, 11, 30), 5_600_000.0),
        ),
        generated_at=datetime(2026, 12, 20, 9, 30, tzinfo=UTC),
    )
    assert report.quarter.code == "2026Q3"
    assert report.nav.source == "memory:nav"
    assert report.nav.start_value == pytest.approx(5_000_000.0)
    assert report.nav.end_value == pytest.approx(5_400_000.0)

    facts = {item.entry_id: item for item in report.facts}
    assert facts["nav-start"].ref == "nav_series[1]"
    assert facts["nav-end"].ref == "nav_series[2]"
    assert facts["nav-end"].label == "期末净资产（季内最后净值点）"
    assert "2026-09-25" in facts["nav-end"].note
    assert "不是估值时点值" in facts["nav-end"].note

    spec = _chart_spec(report)
    assert spec is not None
    assert spec["kind"] == "line"
    assert spec["title"] == f"{report.quarter.label} 净值（alpha 未证明）"
    assert "2026 年 Q3" in spec["title"]
    assert spec["data"]["range"] == "3mo"
    assert [row["trade_date"] for row in spec["data"]["rows"]] == ["2026-07-10", "2026-09-25"]
    assert spec["meta"]["data_as_of"] == AS_OF.isoformat()

    export = export_report(report, tmp_path, formats=("html",))
    html = Path(export.files["html"]).read_text(encoding="utf-8")
    assert "期末净资产（季内最后净值点）" in html
    assert "5,400,000" in html


def test_report_renders_required_sections_in_markdown_and_html(full_report) -> None:
    report = full_report
    markdown = report.to_markdown()
    for heading in ("一、净值与收益", "二、归因", "三、决策记录", "四、风险", "五、目标进度", "六、预测台账"):
        assert heading in markdown
    assert ALPHA_STATEMENT in markdown
    assert "数据时点 2026-12-04" in markdown
    assert "不能推断 alpha" in markdown

    html = report.to_html()
    assert "<html" in html
    assert ALPHA_STATEMENT in html
    assert 'meta name="data-as-of" content="2026-12-04"' in html
    assert "2026Q4" in html

    payload = json.loads(report.to_json())
    assert payload["workspace"] == "reports"
    assert payload["schema_version"] == 1
    assert payload["data_as_of"] == "2026-12-04"
    assert payload["ledger"]["summary"]["scored"] == 2
    assert payload["alpha_statement"] == ALPHA_STATEMENT


def test_report_without_sources_marks_unavailable_instead_of_inventing() -> None:
    report = build_quarterly_report(demo_advisor_context())
    assert report.nav.status == "unavailable"
    assert report.nav.period_return is None
    assert report.nav.end_value is None
    assert report.ledger.entries == ()
    assert report.decisions == ()
    assert report.goals == ()
    assert report.risks == ()

    markdown = report.to_markdown()
    assert "不可用" in markdown
    assert "不写「无风险」" in markdown
    assert ALPHA_STATEMENT in markdown
    assert "无法推断超额收益" in markdown
    assert "季度收益（净值口径）：不可用" in markdown
    assert "无风险" not in markdown.replace("不写「无风险」", "")
    assert any("尚未结束" in note for note in report.notes)


def test_report_rejects_future_data_and_quarter_mismatch() -> None:
    context = demo_advisor_context()
    with pytest.raises(ReportError, match="拒绝未来数据"):
        build_quarterly_report(context, nav_series=[(date(2026, 12, 5), 1.0)])

    with pytest.raises(ReportError, match="早于 2027Q1 起点"):
        build_quarterly_report(context, quarter=Quarter(2027, 1))

    with pytest.raises(ReportError):
        build_quarterly_report(context, nav_series=[(date(2026, 11, 1), 0.0)])


def test_quarter_boundaries() -> None:
    assert Quarter.from_date(date(2026, 10, 1)) == Quarter(2026, 4)
    assert Quarter(2026, 1).start == date(2026, 1, 1)
    assert Quarter(2026, 1).end == date(2026, 3, 31)
    assert Quarter(2026, 2).end == date(2026, 6, 30)
    assert Quarter(2026, 4).end == date(2026, 12, 31)
    assert Quarter(2026, 4).code == "2026Q4"
    assert Quarter(2026, 1).previous == Quarter(2025, 4)
    with pytest.raises(ReportError):
        Quarter(2026, 5)


# ---------------------------------------------------------------------------
# 预测台账：可评分、可复盘
# ---------------------------------------------------------------------------


def test_forecast_ledger_scores_orders_and_calibrates() -> None:
    snapshot = _memory()
    ledger = ForecastLedger.from_memory(snapshot, data_as_of=AS_OF)

    assert [item.forecast_id for item in ledger.entries] == ["f-hit", "f-miss", "f-open"]
    hit, miss, open_ = ledger.entries
    assert isinstance(hit, ScoredForecast)
    assert hit.outcome == 1
    assert hit.error == pytest.approx(-0.3)
    assert hit.brier == pytest.approx(0.09)
    assert hit.outcome_verdict == "as_expected"

    assert miss.outcome == 0
    assert miss.error == pytest.approx(0.4)
    assert miss.brier == pytest.approx(0.16)

    assert open_.outcome is None
    assert open_.error is None and open_.brier is None

    summary = ledger.summary()
    assert summary == {
        "total": 3,
        "scored": 2,
        "open": 1,
        "resolved": 2,
        "brier_score": pytest.approx(0.125),
        "hit_rate": pytest.approx(0.5),
    }

    review = ledger.review_markdown()
    assert "| 预测 | 决策 | 置信度 | 结果 | 误差 | Brier | 复盘 |" in review
    assert "命中" in review and "未中" in review and "未结算" in review
    assert "70%" in review
    assert "Brier 0.125" in review


def test_score_forecast_is_pure_and_rejects_foreign_types() -> None:
    hit = _memory().forecasts[0]
    scored = score_forecast(hit)
    assert scored.brier == pytest.approx(0.09)
    assert score_forecast(hit).to_dict() == scored.to_dict()
    with pytest.raises(ReportError, match="预测记录类型非法"):
        score_forecast("f-hit")  # type: ignore[arg-type]


def test_score_forecasts_uses_latest_verdict_per_decision() -> None:
    snapshot = _memory()
    older = replace(
        snapshot.outcomes[0],
        outcome_id="out-0",
        verdict=OutcomeVerdict.AGAINST,
        created_at=datetime(2026, 11, 21, tzinfo=UTC),
    )
    scored = score_forecasts(snapshot.forecasts, (older, snapshot.outcomes[0]))
    assert [item.forecast_id for item in scored] == ["f-hit", "f-miss", "f-open"]
    assert {item.outcome_verdict for item in scored[:2]} == {"as_expected"}


def test_ledger_without_memory_is_empty_not_invented() -> None:
    ledger = ForecastLedger.from_memory(None, data_as_of=AS_OF)
    assert ledger.entries == ()
    assert ledger.summary()["total"] == 0
    assert "暂无预测记录" in ledger.review_markdown()


def test_two_decisions_may_reuse_forecast_id(tmp_path: Path) -> None:
    snapshot = _cross_decision_memory()
    ledger = ForecastLedger.from_memory(snapshot, data_as_of=AS_OF)
    assert [(item.decision_id, item.forecast_id) for item in ledger.entries] == [
        ("dec-a", "fc-1"),
        ("dec-b", "fc-1"),
    ]

    report = build_quarterly_report(demo_advisor_context(), memory=snapshot)
    ledger_facts = [item for item in report.facts if item.entry_id.startswith("ledger-dec-")]
    assert [item.entry_id for item in ledger_facts] == ["ledger-dec-a-fc-1", "ledger-dec-b-fc-1"]
    assert [item.ref for item in ledger_facts] == ["dec-a", "dec-b"]

    export = export_report(report, tmp_path, formats=("html",))
    assert Path(export.files["html"]).is_file()
    manifest = json.loads(Path(export.files["json"]).read_text(encoding="utf-8"))
    assert manifest["data_as_of"] == AS_OF.isoformat()
    html = Path(export.files["html"]).read_text(encoding="utf-8")
    assert "预测 · 沪深300 四季度不会跌破 4,000 点" in html
    assert "预测 · 红利低波 11 月跑赢沪深300" in html


# ---------------------------------------------------------------------------
# 导出：HTML / PDF / PNG + 数据时点
# ---------------------------------------------------------------------------


def test_export_writes_html_pdf_png_and_manifest(full_report, monkeypatch, tmp_path: Path) -> None:
    from astock.agent import chart_render

    seen: list[dict[str, Any]] = []

    def fake_render(spec, *, data_as_of, export_png, png_mode):
        seen.append({"spec": spec, "data_as_of": data_as_of, "export_png": export_png, "png_mode": png_mode})
        return SimpleNamespace(png_bytes=b"\x89PNG\r\n\x1a\nreport", warnings=[])

    monkeypatch.setattr(chart_render, "render_figure", fake_render)
    export = export_report(full_report, tmp_path)

    assert set(export.files) == {"html", "pdf", "png", "json"}
    assert set(export.digests) == {"html", "pdf", "png", "json"}
    for key, path in export.files.items():
        assert Path(path).exists()
        assert Path(path).name == f"{export.base_name}.{key}"
        assert len(export.digests[key]) == 64
    assert export.base_name == "report-2026Q4-asof-2026-12-04"
    assert export.warnings == ()
    assert export.png_error is None

    # 图表走 chart_render，spec 带数据时点
    assert seen and seen[0]["data_as_of"] == "2026-12-04"
    assert seen[0]["export_png"] is True
    spec = seen[0]["spec"]
    assert spec["kind"] == "line"
    assert spec["meta"]["data_as_of"] == "2026-12-04"
    assert {row["trade_date"] for row in spec["data"]["rows"]} == {"2026-10-09", "2026-12-04"}

    html = Path(export.files["html"]).read_text(encoding="utf-8")
    assert ALPHA_STATEMENT in html
    assert "2026-12-04" in html

    manifest = json.loads(Path(export.files["json"]).read_text(encoding="utf-8"))
    assert manifest["data_as_of"] == "2026-12-04"
    assert manifest["export"]["files"] == {
        key: f"{export.base_name}.{key}" for key in ("html", "pdf", "png")
    }
    assert manifest["export"]["digests"]["pdf"] == export.digests["pdf"]


def test_pdf_text_contains_alpha_and_data_as_of(full_report, monkeypatch, tmp_path: Path) -> None:
    import pdfplumber

    from astock.agent import chart_render

    monkeypatch.setattr(
        chart_render,
        "render_figure",
        lambda *args, **kwargs: SimpleNamespace(png_bytes=b"png", warnings=[]),
    )
    export = export_report(full_report, tmp_path, formats=("pdf",))
    with pdfplumber.open(export.files["pdf"]) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)

    assert text.startswith("2026Q4") or "2026Q4" in text
    assert "alpha 未证明" in text
    assert "2026-12-04" in text
    assert "净值与收益" in text
    assert "预测台账" in text


def test_export_png_require_fails_without_drawable_data(monkeypatch, tmp_path: Path) -> None:
    from astock.agent import chart_render

    monkeypatch.setattr(
        chart_render,
        "render_figure",
        lambda *args, **kwargs: SimpleNamespace(png_bytes=b"png", warnings=[]),
    )
    bare = build_quarterly_report(demo_advisor_context())
    with pytest.raises(ReportExportError, match="png_mode=require"):
        export_report(bare, tmp_path, formats=("png",), png_mode="require")

    auto = export_report(bare, tmp_path, formats=("png",), png_mode="auto", include_manifest=False)
    assert auto.files == {}
    assert auto.png_error
    assert auto.warnings

    off = export_report(bare, tmp_path, formats=("png",), png_mode="off", include_manifest=False)
    assert off.files == {}
    assert "png_mode=off" in off.warnings[0]


def test_export_rejects_unknown_format_and_mode(full_report, tmp_path: Path) -> None:
    with pytest.raises(ReportExportError, match="未知导出格式"):
        export_report(full_report, tmp_path, formats=("docx",))
    with pytest.raises(ReportExportError, match="至少选择一种"):
        export_report(full_report, tmp_path, formats=())
    with pytest.raises(ReportExportError, match="png_mode"):
        export_report(full_report, tmp_path, formats=("html",), png_mode="maybe")


def test_export_records_png_failure_as_warning(monkeypatch, tmp_path: Path) -> None:
    from astock.agent import chart_render

    def boom(*args, **kwargs):
        raise RuntimeError("kaleido 未安装")

    monkeypatch.setattr(chart_render, "render_figure", boom)
    context = demo_advisor_context()
    report = build_quarterly_report(context, briefing=build_today(context))
    export = export_report(report, tmp_path, formats=("png",), include_manifest=False)
    assert export.files == {}
    assert "kaleido 未安装" in (export.png_error or "")
    assert export.warnings


@pytest.mark.png
def test_export_png_with_real_render(full_report, tmp_path: Path) -> None:
    export = export_report(full_report, tmp_path, formats=("png",))
    assert export.png_error is None
    data = Path(export.files["png"]).read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 1_000


@pytest.mark.png
def test_export_png_goals_bar_with_real_render(tmp_path: Path) -> None:
    from astock.advisor.reports import _chart_spec

    context = demo_advisor_context()
    report = build_quarterly_report(context, briefing=build_today(context))
    assert report.nav_series == ()
    assert report.goals

    spec = _chart_spec(report)
    assert spec is not None
    assert spec["kind"] == "bar"
    assert spec["encode"] == {"x": "goal", "y": "progress"}
    assert spec["data"]["fields"] == ["goal", "progress"]
    assert spec["data"]["time_semantics"] == "none"
    assert spec["meta"]["data_as_of"] == AS_OF.isoformat()

    export = export_report(report, tmp_path, formats=("png",), png_mode="require")
    assert export.png_error is None
    data = Path(export.files["png"]).read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 1_000

    manifest = json.loads(Path(export.files["json"]).read_text(encoding="utf-8"))
    assert manifest["data_as_of"] == AS_OF.isoformat()
    assert manifest["export"]["files"]["png"].endswith(".png")


# ---------------------------------------------------------------------------
# 报告不得夸大 / 不得篡改
# ---------------------------------------------------------------------------


def test_report_guards_alpha_statement_and_duplicate_entries(full_report) -> None:
    with pytest.raises(ReportError, match="alpha 未证明"):
        replace(full_report, alpha_statement="本组合持续跑赢基准")
    with pytest.raises(ReportError, match="entry_id 重复"):
        replace(full_report, facts=(*full_report.facts, full_report.facts[0]))
    fact_in_facts = ReportEntry("x-infer", "推断", "值", "inference", "src", AS_OF)
    with pytest.raises(ReportError, match="facts 只能包含事实条目"):
        replace(full_report, facts=(*full_report.facts, fact_in_facts))
    inference_in_inferences = ReportEntry("x-fact", "事实", "值", "fact", "src", AS_OF)
    with pytest.raises(ReportError, match="inferences 只能包含推断条目"):
        replace(full_report, inferences=(*full_report.inferences, inference_in_inferences))
    with pytest.raises(ReportError):
        replace(full_report, report_id="q4")


def test_report_id_must_match_quarter_pattern(full_report, tmp_path: Path) -> None:
    for bad in ("report-2026Q5", "report-2026Q41", "report-2026Q4-extra", "report-../../x"):
        with pytest.raises(ReportError, match="report-YYYYQn"):
            replace(full_report, report_id=bad)

    tampered = replace(full_report, report_id="report-2026Q4")
    object.__setattr__(tampered, "report_id", "report-../../x")
    with pytest.raises(ReportError, match="report_id 非法"):
        export_report(tampered, tmp_path, formats=("html",))
    assert not (tmp_path.parent.parent / "x-asof-2026-12-04.html").exists()
    assert not any(tmp_path.iterdir())


def test_report_entry_and_nav_point_validation() -> None:
    with pytest.raises(ReportError, match="未知条目类型"):
        ReportEntry("x", "标签", "值", "guess", "src", AS_OF)
    with pytest.raises(ReportError, match="不能为空"):
        ReportEntry("x", "标签", "", "fact", "src", AS_OF)
    with pytest.raises(ReportError, match="净值必须为正"):
        NavPoint(date(2026, 10, 1), 0.0)
    with pytest.raises(ReportError):
        NavPoint("2026-10-01", 1.0)  # type: ignore[arg-type]
