from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from astock import ledger
from astock.advisor.decision import (
    BRIEF_SECTIONS,
    BriefValidationError,
    ConfirmationRequired,
    CostEstimate,
    DecisionBrief,
    DecisionError,
    DecisionOption,
    DecisionRecord,
    DecisionStateError,
    DecisionStatus,
    EvidenceKind,
    EvidenceRef,
    FitStatus,
    Forecast,
    IpsFit,
    OptionAction,
    RedTeam,
    Scenario,
    allocation_fit,
    combine_fits,
    confirm_decision,
    cost_fit,
    restrictions_fit,
)
from astock.advisor.ips import SaaBucket, demo_ips, demo_policy
from astock.advisor.memory import (
    ForecastStatus,
    MemoryError,
    OutcomeVerdict,
    memory_markdown,
    memory_snapshot,
    record_outcome,
    resolve_forecast,
)
from astock.advisor.shell import (
    confirm_brief_text,
    decision_sample_json,
    preview_decision_brief,
)


@pytest.fixture
def ledger_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "ledger.db"
    monkeypatch.setattr(ledger, "DB_PATH", db)
    return db


def _evidence(evidence_id: str = "ev-1", kind: EvidenceKind = EvidenceKind.FACT) -> EvidenceRef:
    return EvidenceRef(
        evidence_id=evidence_id,
        title="示例证据",
        kind=kind,
        source="fixture",
        as_of="2026-12-08",
        note="测试用",
    )


def _option(
    option_id: str = "buy",
    *,
    action: OptionAction = OptionAction.BUY,
    cost: CostEstimate | None = None,
    evidence: tuple[EvidenceRef, ...] | None = None,
) -> DecisionOption:
    if cost is None:
        cost = (
            CostEstimate(opportunity_bps=20)
            if action is OptionAction.DO_NOTHING
            else CostEstimate(fee_bps=8, tax_bps=5, slippage_bps=3, impact_bps=4, absolute_amount=12_000)
        )
    return DecisionOption(
        option_id=option_id,
        title=f"方案 {option_id}",
        action=action,
        summary="测试方案",
        evidence=evidence or (_evidence(),),
        scenarios=(
            Scenario("bull", "上行", 0.6, "盈利超预期", 0.08),
            Scenario("bear", "下行", 0.4, "需求走弱", -0.03),
        ),
        cost=cost,
        ips_fit=IpsFit(FitStatus.PASS, "在配置区间内", ("权益目标 63%，方案 63%",)),
        pros=("上行参与",),
        cons=("可能回撤",),
    )


def _forecast(forecast_id: str = "fc-1", probability: float = 0.7) -> Forecast:
    return Forecast(
        forecast_id=forecast_id,
        statement="未来 12 个月 CPI 低于 3%",
        probability=probability,
        due_date=date(2027, 1, 8),
        resolution_criteria="以统计局公布的 12 个月均值为准",
    )


def _brief(
    *,
    decision_id: str = "dec-20261209-001",
    options: tuple[DecisionOption, ...] | None = None,
    recommendation_id: str = "buy",
    forecasts: tuple[Forecast, ...] | None = None,
    disconfirming_conditions: tuple[str, ...] = ("若 CPI 高于 4%，则本判断失效",),
    red_team: RedTeam | None = None,
    no_auto_trade: bool = True,
    status: DecisionStatus = DecisionStatus.DRAFT,
) -> DecisionBrief:
    return DecisionBrief(
        decision_id=decision_id,
        title="是否加仓权益",
        question="在 IPS 上限内是否把权益从 60% 提到 63%？",
        as_of=date(2026, 12, 9),
        data_as_of="2026-12-09 15:00",
        horizon="6-12 个月",
        options=options
        or (
            _option("none", action=OptionAction.DO_NOTHING, cost=CostEstimate(opportunity_bps=20)),
            _option("buy"),
            _option("hold", action=OptionAction.HOLD),
        ),
        recommendation_id=recommendation_id,
        recommendation_rationale="估值中性、IPS 有空间，小幅加仓优于观望。",
        disconfirming_conditions=disconfirming_conditions,
        red_team=red_team
        or RedTeam(
            strongest_objection="估值并不便宜，加仓可能买在短期高点。",
            failure_modes=("盈利下修", "流动性收紧"),
            hidden_assumptions=("盈利增速维持",),
            contrary_evidence=(_evidence("ev-counter", EvidenceKind.COUNTER),),
        ),
        forecasts=forecasts or (_forecast("fc-1", 0.7), _forecast("fc-2", 0.4)),
        status=status,
        created_at=datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
        created_by="tester",
        no_auto_trade=no_auto_trade,
    )


def _confirmed() -> DecisionBrief:
    return _brief()


# --- Decision Brief 结构 ---------------------------------------------------


def test_brief_markdown_has_fixed_sections_and_do_nothing() -> None:
    brief = _brief()
    markdown = brief.to_markdown()
    for _, title in BRIEF_SECTIONS:
        assert f"## {title}" in markdown
    assert "什么都不做" in markdown
    assert "认错条件" in markdown
    assert "系统不自动下单" in markdown
    assert "## 确认区" in markdown
    assert brief.option("none").is_do_nothing
    assert brief.to_dict()["no_auto_trade"] is True


def test_brief_roundtrip_is_lossless() -> None:
    brief = _brief()
    restored = DecisionBrief.from_dict(brief.to_dict())
    assert restored.to_dict() == brief.to_dict()


def test_option_count_must_be_between_three_and_five() -> None:
    two = (_option("none", action=OptionAction.DO_NOTHING), _option("buy"))
    with pytest.raises(BriefValidationError, match="3–5"):
        _brief(options=two)

    five = (
        _option("none", action=OptionAction.DO_NOTHING, cost=CostEstimate(opportunity_bps=20)),
        _option("buy"),
        _option("hold", action=OptionAction.HOLD),
        _option("hedge", action=OptionAction.HEDGE),
        _option("sell", action=OptionAction.SELL),
    )
    assert len(_brief(options=five).options) == 5

    six = (*five, _option("rebalance", action=OptionAction.REBALANCE))
    with pytest.raises(BriefValidationError, match="3–5"):
        _brief(options=six)


def test_exactly_one_do_nothing_option_required() -> None:
    no_do_nothing = (_option("buy"), _option("hold", action=OptionAction.HOLD), _option("sell", action=OptionAction.SELL))
    with pytest.raises(BriefValidationError, match="什么都不做"):
        _brief(options=no_do_nothing)

    two_do_nothing = (
        _option("none", action=OptionAction.DO_NOTHING),
        _option("none2", action=OptionAction.DO_NOTHING),
        _option("buy"),
    )
    with pytest.raises(BriefValidationError, match="什么都不做"):
        _brief(options=two_do_nothing)


def test_duplicate_option_ids_rejected() -> None:
    options = (
        _option("none", action=OptionAction.DO_NOTHING),
        _option("buy"),
        _option("buy"),
    )
    with pytest.raises(BriefValidationError, match="option_id"):
        _brief(options=options)


def test_scenario_probabilities_must_sum_to_one() -> None:
    option = _option()
    with pytest.raises(BriefValidationError, match="概率"):
        DecisionOption(
            option_id="bad",
            title="概率不闭合",
            action=OptionAction.BUY,
            summary="测试",
            evidence=option.evidence,
            scenarios=(Scenario("a", "A", 0.7, "x", 0.1), Scenario("b", "B", 0.7, "y", -0.1)),
            cost=option.cost,
            ips_fit=option.ips_fit,
            pros=("p",),
            cons=("c",),
        )


def test_option_requires_evidence_pros_and_cons() -> None:
    with pytest.raises(BriefValidationError, match="证据"):
        DecisionOption(
            option_id="x",
            title="x",
            action=OptionAction.BUY,
            summary="x",
            evidence=(),
            scenarios=(Scenario("a", "A", 1.0, "x", 0.0),),
            cost=CostEstimate(),
            ips_fit=IpsFit(FitStatus.PASS, "ok", ("check",)),
            pros=("p",),
            cons=("c",),
        )
    with pytest.raises(BriefValidationError, match="优势与劣势"):
        DecisionOption(
            option_id="x",
            title="x",
            action=OptionAction.BUY,
            summary="x",
            evidence=(_evidence(),),
            scenarios=(Scenario("a", "A", 1.0, "x", 0.0),),
            cost=CostEstimate(),
            ips_fit=IpsFit(FitStatus.PASS, "ok", ("check",)),
            pros=(),
            cons=("c",),
        )
    with pytest.raises(BriefValidationError, match="优势与劣势"):
        DecisionOption(
            option_id="x",
            title="x",
            action=OptionAction.BUY,
            summary="x",
            evidence=(_evidence(),),
            scenarios=(Scenario("a", "A", 1.0, "x", 0.0),),
            cost=CostEstimate(),
            ips_fit=IpsFit(FitStatus.PASS, "ok", ("check",)),
            pros=("p",),
            cons=(),
        )


def test_do_nothing_must_not_carry_transaction_cost() -> None:
    with pytest.raises(BriefValidationError, match="交易成本"):
        _option("none", action=OptionAction.DO_NOTHING, cost=CostEstimate(fee_bps=5))


def test_red_team_requires_counter_evidence() -> None:
    with pytest.raises(BriefValidationError, match="反证"):
        RedTeam(
            strongest_objection="反对",
            failure_modes=("f",),
            hidden_assumptions=("a",),
            contrary_evidence=(),
        )
    with pytest.raises(BriefValidationError, match="反证"):
        RedTeam(
            strongest_objection="反对",
            failure_modes=("f",),
            hidden_assumptions=("a",),
            contrary_evidence=(_evidence("ev-fact", EvidenceKind.FACT),),
        )


def test_brief_requires_disconfirming_conditions() -> None:
    with pytest.raises(BriefValidationError, match="认错条件"):
        _brief(disconfirming_conditions=())


def test_recommendation_must_reference_an_option() -> None:
    with pytest.raises(BriefValidationError, match="建议方案"):
        _brief(recommendation_id="missing")


def test_forecast_requires_criteria_and_valid_probability() -> None:
    with pytest.raises(BriefValidationError, match="结算标准"):
        Forecast("fc", "陈述", 0.5, date(2027, 1, 8), "")
    with pytest.raises(BriefValidationError, match="概率"):
        Forecast("fc", "陈述", 1.5, date(2027, 1, 8), "标准")
    with pytest.raises(BriefValidationError, match="forecast_id"):
        _brief(forecasts=(_forecast("fc", 0.5), _forecast("fc", 0.4)))


def test_no_auto_trade_cannot_be_disabled() -> None:
    with pytest.raises(BriefValidationError, match="自动下单"):
        _brief(no_auto_trade=False)


def test_decision_record_cannot_be_executed() -> None:
    with pytest.raises(DecisionError, match="执行"):
        DecisionRecord(
            decision_id="dec-1",
            title="x",
            status=DecisionStatus.CONFIRMED,
            confirmed_by="user",
            confirmed_at=datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
            forecast_ids=("fc-1",),
            executed=True,
        )


# --- 确认与 ledger 写入 ----------------------------------------------------


def test_confirm_requires_explicit_user_action(ledger_db: Path) -> None:
    with pytest.raises(ConfirmationRequired):
        confirm_decision(_brief(), confirmed_by="user")
    with pytest.raises(BriefValidationError, match="confirmed_by"):
        confirm_decision(_brief(), confirmed_by="  ", confirm=True)
    assert ledger.get_decision("dec-20261209-001") is None


def test_confirm_writes_ledger_and_memory(ledger_db: Path) -> None:
    brief = _confirmed()
    record = confirm_decision(
        brief,
        confirmed_by="user",
        confirm=True,
        confirmed_at=datetime(2026, 12, 9, 16, 0, tzinfo=UTC),
    )
    assert record.executed is False
    assert record.status is DecisionStatus.CONFIRMED
    assert record.forecast_ids == ("fc-1", "fc-2")

    detail = ledger.get_decision(brief.decision_id)
    assert detail is not None
    assert detail["status"] == "confirmed"
    assert detail["confirmed_by"] == "user"
    assert detail["brief"]["status"] == "confirmed"
    assert detail["brief"]["no_auto_trade"] is True
    assert len(detail["options"]) == 3
    assert {row["option_id"] for row in detail["options"]} == {"none", "buy", "hold"}
    assert all(row["status"] == "open" for row in detail["forecasts"])
    assert [event["event_type"] for event in detail["events"]] == ["confirmed"]

    snapshot = memory_snapshot()
    assert len(snapshot.decisions) == 1
    assert snapshot.decisions[0].recommendation == "buy"
    assert snapshot.decisions[0].confirmed_by == "user"
    assert snapshot.calibration.open == 2
    assert snapshot.calibration.resolved == 0
    markdown = snapshot.to_markdown()
    assert "## 1. 决策日志" in markdown
    assert "未来 12 个月 CPI 低于 3%" in markdown
    assert "## 3. 预测台账" in markdown

    with sqlite3.connect(ledger_db) as conn:
        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "decisions" in tables
        assert not any("order" in name or "trade" in name for name in tables)


def test_confirm_is_immutable(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(DecisionStateError):
        confirm_decision(brief, confirmed_by="user", confirm=True)


def test_ledger_rejects_execution_payload(ledger_db: Path) -> None:
    brief = _brief()
    payload = brief.to_dict()
    payload["status"] = "confirmed"
    payload["orders"] = []
    with pytest.raises(ValueError, match="下单"):
        ledger.save_decision(payload, confirmed_by="user")

    payload.pop("orders")
    payload["no_auto_trade"] = False
    with pytest.raises(ValueError, match="no_auto_trade"):
        ledger.save_decision(payload, confirmed_by="user")


# --- 结果复盘 --------------------------------------------------------------


def test_outcome_requires_confirmed_decision(ledger_db: Path) -> None:
    ledger.save_decision(_brief().to_dict())
    with pytest.raises(MemoryError, match="已确认"):
        record_outcome(
            _brief().decision_id,
            as_of=date(2027, 1, 9),
            today=date(2027, 1, 10),
            verdict=OutcomeVerdict.MIXED,
            realized_return=0.05,
            benchmark_return=0.02,
            attribution="选股贡献",
            lessons="仓位偏轻",
        )


def test_outcome_date_cannot_precede_decision(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(MemoryError, match="早于决策日"):
        record_outcome(
            brief.decision_id,
            as_of=date(2026, 12, 8),
            verdict=OutcomeVerdict.MIXED,
            realized_return=0.05,
            benchmark_return=0.02,
            attribution="选股贡献",
            lessons="仓位偏轻",
        )


def test_record_outcome_updates_memory(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    review = record_outcome(
        brief.decision_id,
        as_of=date(2027, 1, 9),
        today=date(2027, 1, 10),
        verdict=OutcomeVerdict.MIXED,
        realized_return=0.05,
        benchmark_return=0.02,
        attribution="行业配置贡献 2%，选股拖累 1%",
        lessons="加仓节奏偏快",
    )
    assert review.excess_return == pytest.approx(0.03)
    assert review.verdict is OutcomeVerdict.MIXED

    snapshot = memory_snapshot()
    assert len(snapshot.outcomes) == 1
    assert snapshot.decisions[0].outcomes[0].lessons == "加仓节奏偏快"
    assert snapshot.lessons == ("加仓节奏偏快",)
    assert "加仓节奏偏快" in snapshot.to_markdown()
    detail = ledger.get_decision(brief.decision_id)
    assert detail is not None
    assert [event["event_type"] for event in detail["events"]] == ["confirmed", "outcome_recorded"]


# --- 预测台账 --------------------------------------------------------------


def test_resolve_forecast_updates_ledger_and_calibration(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    hit = resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.HIT, resolution="实际 2.6%")
    miss = resolve_forecast("fc-2", decision_id=brief.decision_id, status=ForecastStatus.MISS, resolution="实际 4.1%")
    assert hit.status is ForecastStatus.HIT
    assert miss.status is ForecastStatus.MISS

    snapshot = memory_snapshot()
    by_id = {item.forecast_id: item for item in snapshot.forecasts}
    assert by_id["fc-1"].status is ForecastStatus.HIT
    assert by_id["fc-2"].resolution == "实际 4.1%"
    calibration = snapshot.calibration
    assert (calibration.resolved, calibration.hits, calibration.misses) == (2, 1, 1)
    assert calibration.hit_rate == pytest.approx(0.5)
    assert calibration.brier_score == pytest.approx(0.125)
    assert "命中率：50.00%" in snapshot.to_markdown()


def test_void_forecast_excluded_from_brier(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.VOID, resolution="数据源停更")
    calibration = memory_snapshot().calibration
    assert calibration.voids == 1
    assert calibration.resolved == 0
    assert calibration.brier_score is None
    assert calibration.hit_rate is None


def test_forecast_cannot_be_resolved_twice(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.HIT, resolution="命中")
    with pytest.raises(MemoryError, match="已结算"):
        resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.MISS, resolution="改口")


def test_forecast_requires_resolution_text(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(MemoryError, match="结算依据"):
        resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.HIT, resolution="  ")


def test_calibration_on_empty_ledger(ledger_db: Path) -> None:
    snapshot = memory_snapshot()
    assert snapshot.decisions == ()
    assert snapshot.calibration.resolved == 0
    markdown = memory_markdown()
    assert "（暂无决策）" in markdown
    assert "Brier score：—" in markdown


# --- IPS / 成本适配 --------------------------------------------------------


def test_allocation_fit_pass_warn_fail() -> None:
    policy = demo_policy()
    as_of = date(2026, 12, 9)
    assert allocation_fit(policy, SaaBucket.FIXED_INCOME, 0.27, as_of=as_of).status is FitStatus.PASS
    assert allocation_fit(policy, SaaBucket.FIXED_INCOME, 0.39, as_of=as_of).status is FitStatus.WARN
    assert allocation_fit(policy, SaaBucket.FIXED_INCOME, 0.45, as_of=as_of).status is FitStatus.FAIL
    with pytest.raises(DecisionError, match="前视"):
        allocation_fit(policy, SaaBucket.FIXED_INCOME, 0.30, as_of=date(2026, 11, 30))


def test_restrictions_fit_checks_ips() -> None:
    ips = demo_ips()
    assert restrictions_fit(ips, security_weight=0.20).status is FitStatus.PASS
    assert restrictions_fit(ips, security_weight=0.35).status is FitStatus.FAIL
    assert restrictions_fit(ips, security_code="000002.SZ").status is FitStatus.FAIL
    assert restrictions_fit(ips, industry="博彩").status is FitStatus.FAIL
    assert restrictions_fit(ips, uses_leverage=True).status is FitStatus.FAIL
    assert restrictions_fit(ips, uses_derivatives=True).status is FitStatus.FAIL


def test_cost_fit_compares_cost_to_edge() -> None:
    assert cost_fit(CostEstimate(fee_bps=10), expected_edge_bps=100).status is FitStatus.PASS
    assert cost_fit(CostEstimate(fee_bps=60), expected_edge_bps=100).status is FitStatus.WARN
    assert cost_fit(CostEstimate(fee_bps=120), expected_edge_bps=100).status is FitStatus.FAIL


def test_combine_fits_uses_worst_status() -> None:
    pass_fit = IpsFit(FitStatus.PASS, "ok", ("check",))
    warn_fit = IpsFit(FitStatus.WARN, "warn", ("check",))
    fail_fit = IpsFit(FitStatus.FAIL, "fail", ("check",))
    assert combine_fits(pass_fit, warn_fit).status is FitStatus.WARN
    assert combine_fits(warn_fit, fail_fit).status is FitStatus.FAIL


def test_decision_stats_counts_records(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    resolve_forecast("fc-1", decision_id=brief.decision_id, status=ForecastStatus.HIT, resolution="命中")
    record_outcome(
        brief.decision_id,
        as_of=date(2027, 1, 9),
        today=date(2027, 1, 10),
        verdict=OutcomeVerdict.AS_EXPECTED,
        realized_return=0.06,
        benchmark_return=0.02,
        attribution="配置贡献",
        lessons="继续按计划",
    )
    stats = ledger.decision_stats()
    assert stats["decisions"] == 1
    assert stats["by_status"] == {"confirmed": 1}
    assert stats["options"] == 3
    assert stats["outcomes"] == 1
    assert stats["forecasts"] == 2
    assert stats["forecasts_open"] == 1
    assert stats["events"] == 3


# --- 复审回归：复合预测键 / 时间戳 / 复盘一致性 -----------------------------


def test_forecast_ids_are_scoped_per_decision(ledger_db: Path) -> None:
    first = _brief(decision_id="dec-20261209-a")
    second = _brief(decision_id="dec-20261209-b")
    confirm_decision(first, confirmed_by="user", confirm=True)
    confirm_decision(second, confirmed_by="user", confirm=True)

    resolve_forecast(
        "fc-1",
        decision_id=first.decision_id,
        status=ForecastStatus.HIT,
        resolution="A 决策命中",
    )
    resolve_forecast(
        "fc-1",
        decision_id=second.decision_id,
        status=ForecastStatus.MISS,
        resolution="B 决策未命中",
    )

    snapshot = memory_snapshot()
    by_key = {(item.decision_id, item.forecast_id): item for item in snapshot.forecasts}
    assert by_key[(first.decision_id, "fc-1")].status is ForecastStatus.HIT
    assert by_key[(second.decision_id, "fc-1")].status is ForecastStatus.MISS


def test_resolve_forecast_requires_decision_when_ambiguous(ledger_db: Path) -> None:
    first = _brief(decision_id="dec-20261209-a")
    second = _brief(decision_id="dec-20261209-b")
    confirm_decision(first, confirmed_by="user", confirm=True)
    confirm_decision(second, confirmed_by="user", confirm=True)
    with pytest.raises(ValueError, match="指定 decision_id"):
        ledger.get_decision_forecast("fc-1")


def test_decision_timestamps_default_to_utc_and_reject_naive(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    detail = ledger.get_decision(brief.decision_id)
    assert detail is not None
    assert detail["confirmed_at"].endswith("+00:00")
    assert detail["events"][0]["created_at"].endswith("+00:00")

    with pytest.raises(ValueError, match="带时区"):
        ledger.save_decision(_brief(decision_id="dec-naive").to_dict(), confirmed_at=datetime(2026, 12, 9, 16, 0))
    assert ledger.get_decision("dec-naive") is None


def test_migration_rebuilds_legacy_forecast_primary_key(ledger_db: Path) -> None:
    with sqlite3.connect(ledger_db) as conn:
        conn.execute("DROP TABLE IF EXISTS decision_forecasts")
        conn.execute(
            """
            CREATE TABLE decision_forecasts (
                forecast_id TEXT PRIMARY KEY,
                decision_id TEXT NOT NULL,
                statement TEXT NOT NULL,
                probability REAL NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                resolution TEXT,
                resolved_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO decision_forecasts VALUES (?,?,?,?,?,?,?,?,?)",
            ("fc-1", "dec-old", "旧预测", 0.6, "2027-01-01", "open", None, None, "2026-12-09T00:00:00+00:00"),
        )

    with ledger.transaction():
        pass  # 连接时触发 _migrate

    with sqlite3.connect(ledger_db) as conn:
        columns = list(conn.execute("PRAGMA table_info(decision_forecasts)"))
        primary_key = [row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5]]
        rows = list(conn.execute("SELECT decision_id, forecast_id FROM decision_forecasts"))
    assert primary_key == ["decision_id", "forecast_id"]
    assert rows == [("dec-old", "fc-1")]
    backup = ledger_db.with_name(ledger_db.name + ".pre-forecast-migration.bak")
    assert backup.exists()


def test_migration_rolls_back_when_rebuild_fails(ledger_db: Path) -> None:
    with sqlite3.connect(ledger_db) as conn:
        conn.execute("DROP TABLE IF EXISTS decision_forecasts")
        conn.execute(
            """
            CREATE TABLE decision_forecasts (
                forecast_id TEXT PRIMARY KEY,
                decision_id TEXT NOT NULL,
                statement TEXT,
                probability REAL NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                resolution TEXT,
                resolved_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO decision_forecasts VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "fc-1",
                "dec-old",
                None,
                0.6,
                "2027-01-01",
                "open",
                None,
                None,
                "2026-12-09T00:00:00+00:00",
            ),
        )

    with pytest.raises(sqlite3.IntegrityError), ledger.transaction():
        pass

    with sqlite3.connect(ledger_db) as conn:
        columns = list(conn.execute("PRAGMA table_info(decision_forecasts)"))
        primary_key = [row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5]]
        rows = list(
            conn.execute(
                "SELECT decision_id, forecast_id, statement FROM decision_forecasts"
            )
        )
        legacy = list(
            conn.execute("SELECT name FROM sqlite_master WHERE name='decision_forecasts_v1'")
        )
    assert primary_key == ["forecast_id"]
    assert rows == [("dec-old", "fc-1", None)]
    assert legacy == []


def test_migration_recovers_legacy_table_from_interrupted_rename(ledger_db: Path) -> None:
    with ledger.transaction():
        pass
    with sqlite3.connect(ledger_db) as conn:
        conn.execute("ALTER TABLE decision_forecasts RENAME TO decision_forecasts_v1")
        conn.execute(
            """
            CREATE TABLE decision_forecasts (
                forecast_id TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                statement TEXT NOT NULL,
                probability REAL NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                resolution TEXT,
                resolved_at TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (decision_id, forecast_id)
            )
            """
        )
        conn.execute(
            "INSERT INTO decision_forecasts_v1 VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "fc-1",
                "dec-old",
                "旧预测",
                0.6,
                "2027-01-01",
                "open",
                None,
                None,
                "2026-12-09T00:00:00+00:00",
            ),
        )

    with pytest.warns(RuntimeWarning, match="恢复 1 条预测"), ledger.transaction():
        pass

    with sqlite3.connect(ledger_db) as conn:
        rows = list(conn.execute("SELECT decision_id, forecast_id FROM decision_forecasts"))
        legacy = list(
            conn.execute("SELECT name FROM sqlite_master WHERE name='decision_forecasts_v1'")
        )
        indexes = list(
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name='idx_decision_forecasts_decision'"
            )
        )
    assert rows == [("dec-old", "fc-1")]
    assert legacy == []
    assert indexes == [("idx_decision_forecasts_decision",)]


def test_migration_refuses_conflicting_legacy_merge(ledger_db: Path) -> None:
    with ledger.transaction():
        pass
    with sqlite3.connect(ledger_db) as conn:
        conn.execute("ALTER TABLE decision_forecasts RENAME TO decision_forecasts_v1")
        conn.execute(
            """
            CREATE TABLE decision_forecasts (
                forecast_id TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                statement TEXT NOT NULL,
                probability REAL NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                resolution TEXT,
                resolved_at TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (decision_id, forecast_id)
            )
            """
        )
        conn.execute(
            "INSERT INTO decision_forecasts_v1 VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "fc-1",
                "dec-old",
                "旧预测",
                0.6,
                "2027-01-01",
                "open",
                None,
                None,
                "2026-12-09T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO decision_forecasts VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "fc-1",
                "dec-old",
                "新预测",
                0.6,
                "2027-01-01",
                "open",
                None,
                None,
                "2026-12-09T00:00:00+00:00",
            ),
        )

    with pytest.raises(RuntimeError, match="内容不一致"), ledger.transaction():
        pass

    with sqlite3.connect(ledger_db) as conn:
        legacy_rows = list(conn.execute("SELECT statement FROM decision_forecasts_v1"))
        current_rows = list(conn.execute("SELECT statement FROM decision_forecasts"))
    assert legacy_rows == [("旧预测",)]
    assert current_rows == [("新预测",)]


def test_outcome_rejects_inconsistent_excess_return(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(ValueError, match="excess_return"):
        ledger.save_decision_outcome(
            {
                "decision_id": brief.decision_id,
                "as_of": "2026-12-09",
                "verdict": "as_expected",
                "realized_return": 0.10,
                "benchmark_return": 0.05,
                "excess_return": 0.50,
                "attribution": "配置贡献",
                "lessons": "继续按计划",
            }
        )
    assert ledger.list_decision_outcomes() == []


def test_ledger_outcome_rejects_future_as_of(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(ValueError, match="晚于今天"):
        ledger.save_decision_outcome(
            {
                "decision_id": brief.decision_id,
                "as_of": "2027-01-09",
                "verdict": "mixed",
                "realized_return": 0.04,
                "benchmark_return": 0.02,
                "attribution": "测试",
                "lessons": "测试",
            },
            today=date(2026, 12, 10),
        )
    assert ledger.list_decision_outcomes() == []


def test_ledger_outcome_rejects_malformed_as_of(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        ledger.save_decision_outcome(
            {
                "decision_id": brief.decision_id,
                "as_of": "2026/12/09",
                "verdict": "mixed",
                "realized_return": 0.04,
                "benchmark_return": 0.02,
                "attribution": "测试",
                "lessons": "测试",
            }
        )
    assert ledger.list_decision_outcomes() == []


def test_calibration_counts_more_than_one_thousand_forecasts(ledger_db: Path) -> None:
    forecasts = tuple(_forecast(f"fc-{index:04d}", 0.5) for index in range(1001))
    brief = _brief(forecasts=forecasts)
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with sqlite3.connect(ledger_db) as conn:
        conn.execute(
            "UPDATE decision_forecasts SET status='hit', resolution='全量校准测试', "
            "resolved_at='2026-12-10T00:00:00+00:00' WHERE decision_id=?",
            (brief.decision_id,),
        )
    calibration = memory_snapshot().calibration
    assert calibration.resolved == 1001
    assert calibration.hits == 1001


def test_outcome_cannot_be_dated_in_future(ledger_db: Path) -> None:
    brief = _brief()
    confirm_decision(brief, confirmed_by="user", confirm=True)
    with pytest.raises(MemoryError, match="晚于今天"):
        record_outcome(
            brief.decision_id,
            as_of=date(2027, 1, 9),
            today=date(2026, 12, 10),
            verdict=OutcomeVerdict.MIXED,
            realized_return=0.05,
            benchmark_return=0.02,
            attribution="选股贡献",
            lessons="仓位偏轻",
        )
    assert ledger.list_decision_outcomes() == []


# --- 复审回归：Decision / Memory 工作台 UI ----------------------------------


def test_shell_decision_confirm_writes_ledger_and_memory(ledger_db: Path) -> None:
    text = decision_sample_json(decision_id="dec-ui-test", as_of=date(2026, 12, 9))
    assert "do_nothing" in text
    assert "认错条件" in preview_decision_brief(text)

    status, memory_text = confirm_brief_text(text, "user")
    assert "已确认" in status
    assert "dec-ui-test" in preview_decision_brief(text)
    assert "## 1. 决策日志" in memory_text
    assert "dec-ui-test" in memory_text

    detail = ledger.get_decision("dec-ui-test")
    assert detail is not None
    assert detail["status"] == "confirmed"
    assert detail["brief"]["no_auto_trade"] is True
    assert ledger.decision_stats()["by_status"] == {"confirmed": 1}


def test_shell_rejects_invalid_brief_without_writing(ledger_db: Path) -> None:
    status, memory_text = confirm_brief_text("{bad json", "user")
    assert "确认失败" in status
    assert "（暂无决策）" in memory_text
    assert ledger.decision_stats()["decisions"] == 0

