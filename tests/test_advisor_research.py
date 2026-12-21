"""Research 工作区模型层测试：能力注册、抽屉/卡片、视角与旧路由回退。"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from astock.advisor import research
from astock.advisor.research import (
    CAPABILITIES,
    LEGACY_WORKSPACE,
    RESEARCH_LENSES,
    Capability,
    InstrumentDrawer,
    ResearchBoard,
    ResearchCard,
    build_research_entry,
    capability_entry_exists,
    current_code_version,
    drawer_entries,
    grouped_capabilities,
    legacy_redirect_enabled,
    missing_capability_entries,
    open_lens,
    render_instrument_drawer_html,
    render_research_landing_html,
    render_research_nav_html,
    resolve_capability,
    resolve_legacy_route,
    resolve_legacy_tab,
    resolve_lens,
    resolve_route,
)
from astock.advisor.shell import LEGACY_TABS, WORKSPACE_IDS, WORKSPACES


def _research_title() -> str:
    return next(item.title for item in WORKSPACES if item.id == "research")


def _drawer(**overrides: object) -> InstrumentDrawer:
    values: dict[str, object] = {
        "code": "600519",
        "name": "贵州茅台",
        "kind": "股票",
        "data_as_of": "2026-12-08 15:00",
    }
    values.update(overrides)
    return InstrumentDrawer(**values)  # type: ignore[arg-type]


def _card(**overrides: object) -> ResearchCard:
    values: dict[str, object] = {
        "title": "茅台 60 日动量转强",
        "conclusion": "动量与资金流同步改善，但估值分位仍高。",
        "instrument": "600519",
        "data_as_of": "2026-12-08 15:00",
        "params": {"window": 60, "lookback": "3y"},
        "evidence": ("20 日超额收益 +4.2%", "北向连续 3 日净流入"),
        "counter_evidence": ("估值处于近 3 年 82% 分位", "行业景气度仍在回落"),
        "code_version": "astock-test",
        "created_at": "2026-12-09 09:00",
    }
    values.update(overrides)
    return ResearchCard(**values)  # type: ignore[arg-type]


def test_capability_registry_mirrors_all_legacy_tabs() -> None:
    assert len(CAPABILITIES) == 13
    assert [item.key for item in CAPABILITIES] == [key for _, key in LEGACY_TABS]
    assert [item.legacy_label for item in CAPABILITIES] == [label for label, _ in LEGACY_TABS]
    assert [item.label for item in CAPABILITIES] == [label.split(" ", 1)[1] for label, _ in LEGACY_TABS]
    assert len({item.key for item in CAPABILITIES}) == 13
    assert len({item.label for item in CAPABILITIES}) == 13


def test_capability_groups_cover_every_capability_once() -> None:
    grouped = grouped_capabilities()
    assert [key for key, _, _ in grouped] == [
        "instrument",
        "discovery",
        "signals",
        "validation",
        "assistant",
    ]
    flattened = [item.key for _, _, items in grouped for item in items]
    assert len(flattened) == 13
    assert set(flattened) == {item.key for item in CAPABILITIES}


def test_all_entry_points_are_reachable_without_importing_gradio() -> None:
    assert missing_capability_entries() == ()
    for capability in CAPABILITIES:
        assert capability_entry_exists(capability), capability.entry


def _research_builder_surface() -> tuple[set[str], set[str]]:
    """解析 app.build_research_tabs，收集二级 Tab 标签与实际调用名。"""
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="app.py")
    builder = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "build_research_tabs"
    )
    labels: set[str] = set()
    calls: set[str] = set()
    for node in ast.walk(builder):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            calls.add(func.attr)
            if (
                func.attr == "Tab"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                labels.add(node.args[0].value)
        elif isinstance(func, ast.Name):
            calls.add(func.id)
    return labels, calls


def test_research_builder_mounts_all_13_capabilities() -> None:
    labels, calls = _research_builder_surface()
    for capability in CAPABILITIES:
        builder_name = capability.entry.rsplit(":", 1)[1]
        assert capability.legacy_label in labels or builder_name in calls, capability.key
    # 单股/组合/简报/选股/自选/AI对话以内联 Tab 承载；第 7 个是单用户私密版的
    # 「设置（BYOK）」（ADR-0021），它不承载分析能力，只放会话级凭证。
    assert len(labels) == 7
    assert "⚙ 设置" in labels
    assert {
        "build_agent_chat_tab",
        "build_multiperiod_tab",
        "build_recommend_tab",
        "build_track_tab",
        "build_optimize_tab",
        "build_factor_tab",
        "build_strategy_lab_tab",
        "build_backtest_tab",
    } <= calls


def test_capability_entry_audit_detects_missing_function() -> None:
    missing = Capability(
        key="missing",
        label="缺失",
        group="instrument",
        summary="",
        entry="app:definitely_not_a_real_builder",
        legacy_label="缺失",
    )
    assert capability_entry_exists(missing) is False


def test_capability_rejects_unknown_group_and_bad_entry() -> None:
    with pytest.raises(ValueError, match="分组"):
        Capability(
            key="x",
            label="X",
            group="unknown",
            summary="",
            entry="app:single",
            legacy_label="X",
        )
    with pytest.raises(ValueError, match="module:attr"):
        Capability(
            key="x",
            label="X",
            group="instrument",
            summary="",
            entry="not-a-callable",
            legacy_label="X",
        )


def test_resolve_capability_accepts_key_label_legacy_and_compact_forms() -> None:
    for capability in CAPABILITIES:
        for alias in (
            capability.key,
            capability.label,
            capability.legacy_label,
            capability.label.replace(" ", ""),
            capability.legacy_label.replace(" ", ""),
        ):
            assert resolve_capability(alias) is capability
    with pytest.raises(ValueError, match="未知研究能力"):
        resolve_capability("不存在的 Tab")


def test_build_entry_passes_instrument_context_only_where_supported() -> None:
    drawer = _drawer()
    single = build_research_entry("单股", instrument=drawer)
    assert single.target == "app:single"
    assert single.params["code"] == "600519"
    assert single.params["instrument_name"] == "贵州茅台"

    backtest = build_research_entry("回测", instrument=drawer)
    assert backtest.target == "astock.backtest_ui:build_backtest_tab"
    assert "code" not in backtest.params
    assert backtest.params["instrument"] == "600519"


def test_build_entry_keeps_explicit_params_override() -> None:
    entry = build_research_entry(
        "multiperiod",
        instrument=_drawer(),
        params={"window": 120, "code": "000001"},
    )
    assert entry.params["window"] == 120
    assert entry.params["code"] == "000001"
    assert entry.as_dict()["tool"] == "multiperiod"


def test_all_five_research_lenses_point_at_real_capabilities() -> None:
    assert {lens.key for lens in RESEARCH_LENSES} == {
        "factor",
        "ic",
        "backtest",
        "strategy",
        "events",
    }
    for lens in RESEARCH_LENSES:
        assert lens.capability in {item.key for item in CAPABILITIES}
        assert resolve_lens(lens.title).key == lens.key


def test_open_lens_applies_defaults_and_params() -> None:
    ic = open_lens("IC / 显著性")
    assert ic.capability.key == "factor_ic"
    assert ic.lens is not None
    assert ic.params["lens"] == "ic"

    custom = open_lens("factor", params={"lens": "custom", "horizon": 20})
    assert custom.params == {"lens": "custom", "horizon": 20}


def test_open_lens_rejects_unknown_view() -> None:
    with pytest.raises(ValueError, match="未知研究视角"):
        open_lens("sentiment")


def test_instrument_drawer_exposes_all_13_capabilities() -> None:
    drawer = _drawer()
    assert drawer.title == "贵州茅台 600519"
    assert drawer.has_data is True
    assert len(drawer.capabilities) == 13
    entries = drawer_entries(drawer)
    assert len(entries) == 13
    assert [entry.capability.key for entry in entries] == [item.key for item in CAPABILITIES]
    assert all(entry.instrument is drawer for entry in entries)
    assert entries[0].params["code"] == "600519"
    assert "code" not in entries[9].params  # backtest 不接受单标的代码


def test_instrument_drawer_deduplicates_and_rejects_bad_capabilities() -> None:
    drawer = _drawer(capabilities=("single", "单股", "backtest", "backtest"))
    assert drawer.capabilities == ("single", "backtest")
    with pytest.raises(ValueError, match="未知研究能力"):
        _drawer(capabilities=("single", "ghost"))
    with pytest.raises(ValueError, match="至少需要一个"):
        _drawer(capabilities=())
    with pytest.raises(ValueError, match="标的代码"):
        _drawer(code="  ")


def test_drawer_html_escapes_and_contains_all_entries() -> None:
    drawer = _drawer(
        code='600519"><script>alert(1)</script>',
        name="<b>茅台</b>",
        data_as_of="2026-12-08",
    )
    markup = render_instrument_drawer_html(drawer)
    assert "ad-instrument-drawer" in markup
    assert "&lt;script&gt;" in markup
    assert "<script>" not in markup
    assert "&lt;b&gt;茅台&lt;/b&gt;" in markup
    assert markup.count('data-research-tool="') == 13
    assert "2026-12-08" in markup
    assert "研究结论仅用于研究" in markup


def test_drawer_html_marks_missing_data_as_pending() -> None:
    markup = render_instrument_drawer_html(_drawer(data_as_of="—"))
    assert "待取数" in markup
    assert "数据时点 —" not in markup


def test_research_card_rejects_missing_provenance() -> None:
    cases: list[tuple[str, dict[str, Any]]] = [
        ("title", {"title": ""}),
        ("conclusion", {"conclusion": "—"}),
        ("data_as_of", {"data_as_of": "未知"}),
        ("params", {"params": {}}),
        ("evidence", {"evidence": ()}),
        ("counter_evidence", {"counter_evidence": ()}),
        ("code_version", {"code_version": ""}),
        ("created_at", {"created_at": ""}),
        ("evidence", {"evidence": ("",)}),
    ]
    for label, overrides in cases:
        with pytest.raises(ValueError):
            _card(**overrides)
        assert label  # 让失败信息保留场景名
    with pytest.raises(TypeError, match="列表"):
        _card(counter_evidence="只有一条字符串")


def test_research_card_renders_evidence_counter_params_and_versions() -> None:
    card = _card()
    markup = card.render_html()
    assert card.decision_status == "research_only"
    for text in (
        "茅台 60 日动量转强",
        "20 日超额收益 +4.2%",
        "估值处于近 3 年 82% 分位",
        "window",
        "60",
        "2026-12-08 15:00",
        "astock-test",
        "研究结论仅用于研究",
    ):
        assert text in markup
    assert 'data-research-only="true"' in markup


def test_research_card_escapes_untrusted_text() -> None:
    card = _card(
        title="<img src=x onerror=alert(1)>",
        conclusion="<script>alert(2)</script>",
        evidence=("<b>证据</b>",),
    )
    markup = card.render_html()
    assert "&lt;img" in markup
    assert "&lt;script&gt;" in markup
    assert "&lt;b&gt;证据&lt;/b&gt;" in markup
    assert "<script>" not in markup
    assert "<img" not in markup


def test_decision_candidate_is_explicitly_non_writing() -> None:
    payload = _card().decision_candidate_payload()
    assert payload["research_only"] is True
    assert payload["requires_user_confirmation"] is True
    assert payload["writes_ledger"] is False
    assert payload["kind"] == "research_candidate"
    assert payload["counter_evidence"]


def test_research_board_is_latest_first_and_filters_by_instrument() -> None:
    board = (
        ResearchBoard()
        .add(_card(title="旧卡", created_at="2026-12-08 09:00"))
        .add(_card(title="新卡", instrument="000001", created_at="2026-12-09 09:00"))
    )
    assert [card.title for card in board.cards] == ["新卡", "旧卡"]
    assert board.latest() is board.cards[0]
    assert [card.title for card in board.for_instrument("000001")] == ["新卡"]
    assert board.for_instrument("600519")[0].title == "旧卡"
    assert "暂无研究卡片" in ResearchBoard().render_html()
    assert "新卡" in board.render_html()


def test_landing_composes_drawer_nav_and_cards() -> None:
    markup = render_research_landing_html(drawer=_drawer(), cards=(_card(),))
    assert "ad-research-landing" in markup
    assert "ad-instrument-drawer" in markup
    assert "ad-research-nav" in markup
    assert "ad-research-card" in markup
    assert markup.count("data-research-tool=") >= 26
    assert "研究结论仅用于研究" in markup
    empty = render_research_landing_html()
    assert "ad-instrument-drawer" not in empty
    assert "ad-research-nav" in empty


def test_nav_lists_exactly_13_capabilities() -> None:
    markup = render_research_nav_html()
    assert markup.count('data-research-tool="') == 13
    for capability in CAPABILITIES:
        assert f'data-research-tool="{capability.key}"' in markup


def test_code_version_prefers_git_commit_and_can_be_overridden(monkeypatch) -> None:
    monkeypatch.setattr(research, "_CODE_VERSION_CACHE", None)
    monkeypatch.setattr(research, "_git_code_version", lambda: "abc1234")
    assert current_code_version({}) == "abc1234"
    assert current_code_version({"ASTOCK_CODE_VERSION": "v9.9.9"}) == "v9.9.9"
    assert research.CODE_VERSION_ENV == "ASTOCK_CODE_VERSION"


def test_code_version_falls_back_to_package_version_without_git(monkeypatch) -> None:
    monkeypatch.setattr(research, "_CODE_VERSION_CACHE", None)
    monkeypatch.setattr(research, "_git_code_version", lambda: None)
    assert current_code_version({}) == f"astock-{research.__version__}"


@pytest.mark.parametrize("alias", [label for label, _ in LEGACY_TABS])
def test_every_legacy_label_redirects_to_research(alias: str) -> None:
    key = next(key for label, key in LEGACY_TABS if label == alias)
    decision = resolve_route(alias, environ={})
    assert decision.workspace == "research"
    assert decision.workspace_title == _research_title()
    assert decision.tab == key
    assert decision.legacy is True
    assert decision.redirected is True
    assert decision.fallback is False


def test_every_legacy_route_form_resolves() -> None:
    for label, key in LEGACY_TABS:
        clean = label.split(" ", 1)[1]
        assert resolve_legacy_tab(label) == (label, key)
        assert resolve_legacy_tab(clean) == (label, key)
        assert resolve_legacy_tab(key) == (label, key)
        assert resolve_legacy_tab(label.replace(" ", "")) == (label, key)
        assert resolve_legacy_route(key, environ={}).tab == key
        if key in WORKSPACE_IDS:
            # 新工作区 id 优先；旧 Tab 用 tab: 前缀显式区分。
            assert resolve_route(key, environ={}).workspace == key
            assert resolve_route(f"tab:{key}", environ={}).tab == key
        else:
            assert resolve_route(key, environ={}).tab == key


def test_legacy_route_helper_wins_over_colliding_workspace_names() -> None:
    decision = resolve_legacy_route("组合", environ={})
    assert decision.workspace == "research"
    assert decision.tab == "portfolio"
    assert decision.redirected is True

    rollback = resolve_legacy_route("组合", redirect_legacy=False)
    assert rollback.workspace == LEGACY_WORKSPACE
    assert rollback.tab == "portfolio"


def test_explicit_tab_prefix_supports_rollback() -> None:
    decision = resolve_route("tab:组合", redirect_legacy=False)
    assert decision.workspace == LEGACY_WORKSPACE
    assert decision.tab == "portfolio"
    assert decision.legacy is True
    assert resolve_route("tab:不存在", environ={}).workspace == "today"


def test_legacy_routes_can_roll_back_via_argument_or_env() -> None:
    by_arg = resolve_route("backtest", redirect_legacy=False)
    assert by_arg.workspace == LEGACY_WORKSPACE
    assert by_arg.tab == "backtest"
    assert by_arg.redirected is False
    assert by_arg.legacy is True
    assert by_arg.workspace_title == "兼容视图"

    by_env = resolve_route("回测", environ={"ASTOCK_LEGACY_REDIRECT": "0"})
    assert by_env.workspace == LEGACY_WORKSPACE
    assert by_env.tab == "backtest"
    assert by_env.redirected is False


@pytest.mark.parametrize("value", ["0", "false", "OFF", "no"])
def test_legacy_redirect_switch_accepts_false_values(value: str) -> None:
    assert legacy_redirect_enabled({"ASTOCK_LEGACY_REDIRECT": value}) is False
    assert resolve_route("single", environ={"ASTOCK_LEGACY_REDIRECT": value}).workspace == (LEGACY_WORKSPACE)


@pytest.mark.parametrize("value", ["1", "true", "on", "yes", ""])
def test_legacy_redirect_switch_defaults_to_redirect(value: str) -> None:
    assert legacy_redirect_enabled({"ASTOCK_LEGACY_REDIRECT": value}) is True


def test_legacy_workspace_alias_redirects_without_tab() -> None:
    for value in ("旧版", "legacy", "LEGACY-MODE"):
        decision = resolve_route(value, environ={})
        assert decision.workspace == "research"
        assert decision.tab is None
        assert decision.legacy is True
        assert decision.redirected is True


def test_current_workspaces_and_titles_are_not_legacy() -> None:
    for workspace in WORKSPACES:
        for value in (workspace.id, workspace.title):
            decision = resolve_route(value, environ={})
            assert decision.workspace == workspace.id
            assert decision.legacy is False
            assert decision.redirected is False
    assert resolve_route("研究", environ={}).workspace == "research"


def test_empty_and_unknown_routes_fall_back_to_today() -> None:
    for value in ("", "   ", "not-a-route"):
        decision = resolve_route(value, environ={})
        assert decision.workspace == "today"
        assert decision.tab is None
        assert decision.fallback is True
        assert decision.legacy is False


def test_route_decision_serializes_reason_and_title() -> None:
    payload = resolve_route("回测", environ={}).as_dict()
    assert payload["workspace"] == "research"
    assert payload["workspace_title"] == _research_title()
    assert payload["tab"] == "backtest"
    assert payload["redirected"] is True
    assert "Research" in payload["reason"]


def test_legacy_tab_aliases_are_single_sourced() -> None:
    from astock.advisor.shell import resolve_legacy_tab as shell_resolve_legacy_tab

    for label, key in LEGACY_TABS:
        clean = label.split(" ", 1)[1]
        for alias in (label, clean, key, label.replace(" ", ""), clean.replace(" ", "")):
            assert resolve_legacy_tab(alias) == shell_resolve_legacy_tab(alias) == (label, key)
    assert resolve_legacy_tab("组合(研究)") == ("📊 组合", "portfolio")
    assert resolve_legacy_tab("组合（研究）") == ("📊 组合", "portfolio")
    assert resolve_route("组合(研究)", environ={}).tab == "portfolio"


def test_app_mounts_research_landing_before_legacy_tabs() -> None:
    """首屏必须真实装配抽屉与能力导航，且不出现“入口已装配”式自证卡片。"""
    import app as app_module

    markup = app_module._RESEARCH_LANDING["html"]
    assert "ad-research-landing" in markup
    assert "ad-instrument-drawer" in markup
    assert "ad-research-card" not in markup
    assert "研究结论" in markup
    assert markup.count('data-research-tool="') >= 26
    config = app_module.app.get_config_file()
    elem_ids = {component.get("props", {}).get("elem_id") for component in config["components"]}
    assert "research-landing" in elem_ids
