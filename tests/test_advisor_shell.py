"""ADR-019/020：Advisor Shell 导航、命令面板与视觉 token 的回归测试。

原则：只测纯函数与「可观察的装配结果」，不依赖网络/行情；Gradio 装配用最小
``Blocks`` 验证组件 id 与工作区可见性，避免截图前才发现壳层断链。
"""

from __future__ import annotations

import datetime
import re

import pytest

from astock.advisor import design
from astock.advisor.shell import (
    DISCLAIMER,
    LEGACY_TAB_LABELS,
    LEGACY_TABS,
    LEGACY_WORKSPACE,
    MODES,
    WORKSPACE_IDS,
    WORKSPACES,
    ContextState,
    advisor_js,
    build_command_catalog,
    context_bar_fields,
    evidence_items,
    get_workspace,
    handle_command,
    normalize_workspace,
    render_artifact_tray_html,
    render_colophon_html,
    render_context_bar_html,
    render_decision_phases_html,
    render_evidence_html,
    render_mobile_nav_html,
    render_research_shelf_html,
    resolve_legacy_tab,
    resolve_object_target,
    search_commands,
    state_for_workspace,
    workspace_html,
    workspace_plate,
    workspace_visibility,
)

HEX = re.compile(r"#[0-9a-fA-F]{6}")
BLUE_HINTS = ("#3b82f6", "#2563eb", "#1d4ed8", "#1f77b4", "#60a5fa")


# ---------------------------------------------------------------------------
# 工作区与旧路由兼容
# ---------------------------------------------------------------------------


def test_six_workspaces_with_unique_ids_and_titles():
    assert len(WORKSPACES) == 6
    assert len(set(WORKSPACE_IDS)) == 6
    assert WORKSPACE_IDS == ("today", "portfolio", "research", "decision", "memory", "reports")
    assert [ws.title for ws in WORKSPACES] == ["今日", "组合", "研究", "决策", "记忆", "报告"]


def test_each_workspace_declares_adr_mode():
    for workspace in WORKSPACES:
        assert workspace.mode in MODES
    assert get_workspace("decision").mode == "决策"
    assert get_workspace("memory").mode == "复盘"


def test_legacy_thirteen_tabs_all_preserved_under_research():
    assert len(LEGACY_TABS) == 13
    assert len(LEGACY_TAB_LABELS) == 13
    for label, key in LEGACY_TABS:
        assert normalize_workspace(label) == "research"
        if key not in WORKSPACE_IDS:
            assert normalize_workspace(key) == "research"
        assert resolve_legacy_tab(label) == (label, key)
        assert resolve_legacy_tab(key) == (label, key)


def test_unknown_route_falls_back_to_today_without_error():
    assert normalize_workspace("不存在的入口") == "today"
    assert normalize_workspace(None) == "today"
    assert resolve_legacy_tab("不存在的入口") is None


def test_workspace_visibility_is_exclusive():
    for workspace_id in WORKSPACE_IDS:
        visibility = workspace_visibility(workspace_id)
        assert sum(visibility.values()) == 1
        assert visibility[workspace_id] is True
    # 旧路由切过去也高亮研究区
    assert workspace_visibility("🔍 单股")["research"] is True


def test_legacy_redirect_switch_changes_real_navigation(monkeypatch):
    """ASTOCK_LEGACY_REDIRECT=0 必须真的改变工作区/命令跳转，而不只是模型层参数。"""
    monkeypatch.setenv("ASTOCK_LEGACY_REDIRECT", "0")
    assert normalize_workspace("回测") == LEGACY_WORKSPACE
    assert state_for_workspace("回测").workspace == LEGACY_WORKSPACE
    assert workspace_visibility("回测")[LEGACY_WORKSPACE] is True
    assert handle_command("回测")[0] == LEGACY_WORKSPACE
    assert handle_command("组合(研究)")[0] == LEGACY_WORKSPACE

    monkeypatch.delenv("ASTOCK_LEGACY_REDIRECT")
    assert normalize_workspace("回测") == "research"
    assert handle_command("回测")[0] == "research"
    assert handle_command("组合(研究)")[0] == "research"


def test_gradio_shell_mounts_legacy_workspace_only_in_rollback_mode(monkeypatch):
    gr = pytest.importorskip("gradio")
    from astock.advisor.shell import build_advisor_shell

    monkeypatch.setenv("ASTOCK_LEGACY_REDIRECT", "0")
    with gr.Blocks() as demo:
        shell = build_advisor_shell(
            research_builder=lambda: gr.Markdown("legacy tabs", elem_id="legacy-tabs"),
            objects=[("600519.SH", "贵州茅台")],
        )

    assert LEGACY_WORKSPACE in shell.workspace_columns
    object_command = next(command for command in shell.catalog if command.kind == "object")
    assert object_command.workspace == LEGACY_WORKSPACE
    assert shell.workspace_columns[LEGACY_WORKSPACE].elem_id == f"ad-workspace-{LEGACY_WORKSPACE}"
    assert any(value == LEGACY_WORKSPACE for _, value in shell.workspace_switch.choices)
    assert shell.research_banner.elem_id == "legacy-tabs"
    config = demo.get_config_file()
    elem_ids = {component.get("props", {}).get("elem_id") for component in config["components"]}
    assert "ad-workspace-legacy" in elem_ids
    assert "legacy-tabs" in elem_ids


# ---------------------------------------------------------------------------
# Context Bar
# ---------------------------------------------------------------------------


def test_context_bar_shows_object_passport_fields():
    state = ContextState(data_as_of="2026-12-08 15:00", view_time="2026-12-09 09:30")
    fields = {label: value for label, value, _ in context_bar_fields(state)}
    assert fields["对象"] == "组合 · 我的证券组合"
    assert fields["口径"] == "qfq · 收盘"
    assert "时间窗" not in fields
    assert fields["数据时点"] == "2026-12-08 15:00"
    assert fields["视图时点"] == "2026-12-09 09:30"
    assert fields["信任状态"] == "本地缓存 · alpha 未证明"
    assert fields["模式"] == "观察"

    memory = state_for_workspace("memory", data_as_of="2026-12-08")
    memory_fields = {label: value for label, value, _ in context_bar_fields(memory)}
    assert memory_fields["模式"] == "复盘"
    assert memory_fields["口径"] == "qfq · 收盘"
    assert "交易日" not in memory_fields["口径"]

    html = render_context_bar_html(state)
    assert 'data-workspace="today"' in html
    assert "2026-12-08 15:00" in html
    assert "ad-bar-meta" in html
    assert "本地缓存" in html
    assert "ad-bar-command" not in html


def test_switching_workspace_resets_mode_to_workspace_default():
    state = state_for_workspace("memory", data_as_of="2026-12-08", view_time="2026-12-09")
    assert state.mode == "复盘"
    assert state.workspace == "memory"
    assert state.data_as_of == "2026-12-08"


def test_mobile_nav_exposes_six_workspaces_and_current_state():
    html = render_mobile_nav_html("decision")
    assert html.count("data-ad-mobile-jump=") == 6
    assert 'data-ad-mobile-jump="decision" aria-current="page"' in html
    assert "ad-mobile-current-title" in html
    assert "决策" in html
    assert "兼容视图" not in html
    legacy = render_mobile_nav_html("today", legacy=True)
    assert legacy.count("data-ad-mobile-jump=") == 7
    assert 'data-ad-mobile-jump="legacy"' in legacy


def test_context_bar_escapes_untrusted_object_text():
    state = ContextState(obj="<script>alert(1)</script>")
    html = render_context_bar_html(state)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# ---------------------------------------------------------------------------
# 工作区画布 / 证据栏 / 作品栏
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workspace_id", WORKSPACE_IDS)
def test_each_workspace_renders_a_page_head(workspace_id):
    html = workspace_html(workspace_id)
    assert "ad-page-head" in html
    assert get_workspace(workspace_id).title in html


def test_research_workspace_states_product_boundary():
    html = workspace_html("research")
    assert "从标的、组合与信号" in html
    assert "证据与反证" in html
    assert "旧 13 Tab" not in html
    assert "旧入口不会失效" not in html
    # 工具架由 app.build_research_tabs 接在标的护照之后，不能重复塞进 intro。
    assert "TOOL SHELF" not in html


def test_decision_workspace_always_offers_do_nothing_option():
    html = workspace_html("decision")
    assert "什么都不做" in html
    assert "Red Team" in html
    assert "认错条件" in html


def test_workspace_html_resolves_legacy_alias_in_rollback_mode(monkeypatch):
    """回退模式下旧别名必须先 normalize 再查表，不能 KeyError（iss-mxgbhquj）。"""
    monkeypatch.setenv("ASTOCK_LEGACY_REDIRECT", "0")
    legacy_html = workspace_html(LEGACY_WORKSPACE)
    assert workspace_html("回测") == legacy_html
    assert workspace_html("组合(研究)") == legacy_html

    monkeypatch.delenv("ASTOCK_LEGACY_REDIRECT")
    assert workspace_html("回测") == workspace_html("research")
    assert workspace_html(LEGACY_WORKSPACE) == legacy_html


def test_evidence_rail_lists_source_caliber_and_counter_evidence():
    items = {label for label, _, _ in evidence_items("decision", ContextState(data_as_of="2026-12-08"))}
    assert {"数据来源", "数据时点", "口径", "反证", "置信度"} <= items
    html = render_evidence_html("decision")
    assert "Tushare" in html
    assert "证据栏" in html
    # 页边证据是账目，不是待办卡：不出现“待接入”这类实现语言/徽标。
    assert "待接入" not in html


# ---------------------------------------------------------------------------
# Folio 2.0 视觉规则（design._FOLIO_CSS 是唯一事实源）
# ---------------------------------------------------------------------------


def test_folio_metrics_are_ledger_rows_not_cards():
    html = workspace_html("today")
    assert 'class="ad-kpi-row"' in html
    assert 'ad-card ad-metric' not in html
    assert "ad-kpi-value" in html


def test_folio_css_has_no_uppercase_decorative_labels():
    css = design._FOLIO_CSS
    # 中文标签不做全大写/宽字距装饰；允许显式 text-transform: none。
    assert "text-transform: uppercase" not in css
    assert ".ad-kpi-label" in css


def test_folio_numbers_use_mono_and_rail_is_stacked_ledger():
    css = design._FOLIO_CSS
    kpi = css.split(".ad-kpi-value {", 1)[1].split("}", 1)[0]
    assert "var(--ad-font-mono)" in kpi
    assert "tabular-nums" in kpi
    rail = css.split("#advisor-shell .ad-rail .ad-bar-field {", 1)[1].split("}", 1)[0]
    assert "border-radius: 0 !important" in rail
    assert "background: transparent !important" in rail


def test_folio_forces_canvas_background_for_dark_theme():
    """Gradio 主题写死 light body 背景；.dark 下必须由壳层 token 接管。"""
    css = design._FOLIO_CSS
    assert "body:has(#advisor-shell)" in css
    assert "background: var(--ad-bg-canvas) !important" in css


def test_folio_legacy_topbar_tabs_are_offscreen():
    """一级导航只在左栏案卷目录；旧顶栏 Radio 保留语义但必须移出视口。"""
    css = design._FOLIO_CSS
    block = css.split("#ad-workspaces, #ad-modes {", 1)[1].split("}", 1)[0]
    assert "position: absolute !important" in block
    assert "left: -10000px !important" in block
    assert "opacity: 0 !important" in block


def test_folio_research_landing_drawer_is_not_a_white_card():
    """研究 landing 的标的抽屉并回纸面：无独立底色/圆角/外框。"""
    css = design._FOLIO_CSS
    block = css.split("#research-landing .ad-instrument-drawer,", 1)[1].split("}", 1)[0]
    assert "border: 0 !important" in block
    assert "border-radius: 0 !important" in block
    assert "background: transparent !important" in block
    assert "box-shadow: none !important" in block


def test_folio_research_capability_wall_is_a_single_index():
    """研究区只保留一条能力账目：旧 13 项两列索引隐藏，改由 TOOL SHELF 承担。"""
    css = design.advisor_css()
    assert "#research-landing .ad-research-nav { display: none !important; }" in css
    assert "#research-landing .ad-drawer-actions { display: none !important; }" in css
    assert ".ad-shelf-row" in css


def test_folio_tables_are_fixed_and_never_overlap():
    """组合/记忆的 8–9 列表格在小宽度下不得让区间串到下一列。"""
    css = design._FOLIO_CSS
    table = css.split("#advisor-shell table {", 1)[1].split("}", 1)[0]
    assert "table-layout: fixed !important" in table
    cell = css.split("#advisor-shell .ad-workspace-md td,", 1)[1].split("}", 1)[0]
    assert "white-space: normal !important" in cell
    assert "overflow-wrap: anywhere !important" in cell


def test_folio_mobile_confirmation_flow_does_not_widen_viewport():
    """390px 下 CodeMirror/Row 不允许把整页撑宽，确认区只在壳内滚动。"""
    css = design._FOLIO_CSS
    mobile = css.rsplit("@media (max-width: 760px)", 1)[1]
    assert "#advisor-shell { overflow-x: hidden !important; }" in mobile
    assert "#advisor-shell .cm-scroller { overflow-x: auto !important; }" in mobile
    assert "flex-wrap: wrap !important" in mobile


def test_decision_focus_keeps_page_title_in_view():
    """Brief focus 不能让画布跳到输入框，切工作区后页题必须留在视口。"""
    js = advisor_js()
    assert "#ad-decision-brief, #ad-decision-confirmed-by" in js
    assert "canvas.scrollTop = top" in js


def test_workspace_numbers_are_tagged_for_ledger_alignment():
    """纯数字单元格右对齐/等宽/不拆行；中文与日期保持自然换行。"""
    js = advisor_js()
    assert "const markNumbers" in js
    assert "td.classList.add('ad-num')" in js
    css = design._FOLIO_CSS
    num = css.split("#advisor-shell td.ad-num, #advisor-shell th.ad-num {", 1)[1].split("}", 1)[0]
    assert "text-align: right !important" in num
    assert "white-space: nowrap !important" in num


def test_folio_heading_hierarchy_is_not_flat():
    css = design._FOLIO_CSS
    assert ".ad-workspace-md h2 { font-size: 19px !important; }" in css


def test_folio_kpi_values_never_truncate_at_narrow_widths():
    css = design._FOLIO_CSS
    kpi = css.split(".ad-kpi-value {", 1)[1].split("}", 1)[0]
    assert "white-space: normal" in kpi
    assert "overflow: visible" in kpi
    assert "text-overflow: clip" in kpi
    assert "@media (max-width: 1280px)" in css
    assert "@media (max-width: 1100px)" in css


def test_folio_has_one_entrance_motion_and_respects_reduced_motion():
    css = design._FOLIO_CSS
    assert "@keyframes ad-page-enter" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none !important" in reduced


def test_artifact_tray_has_five_groups():
    html = render_artifact_tray_html()
    for group in ("图表", "表格", "导出", "历史版本", "引用"):
        assert group in html


def test_disclaimer_is_explicit():
    assert "非投资建议" in DISCLAIMER
    assert "不自动下单" in DISCLAIMER


# ---------------------------------------------------------------------------
# 命令面板
# ---------------------------------------------------------------------------


def test_command_catalog_contains_workspaces_objects_decisions_and_recent():
    catalog = build_command_catalog(
        objects=[("600519.SH", "贵州茅台")],
        decisions=[("2026-12-01 减仓 A 股", "结果：跑赢基准 0.8%")],
    )
    ids = {command.id for command in catalog}
    assert {"ws:today", "ws:decision", "obj:600519.SH", "decision:recent"} <= ids
    assert any(command.id.startswith("decision:2026-12-01") for command in catalog)


def test_command_palette_jumps_to_workspace():
    workspace, target, html = handle_command("决策")
    assert workspace == "decision"
    assert target is None
    assert "工作区" in html
    assert "ad-command-hit" in html


def test_command_palette_jumps_to_object():
    catalog = build_command_catalog(objects=[("600519.SH", "贵州茅台")])
    workspace, target, html = handle_command("600519", catalog)
    assert workspace == "research"
    assert target == "600519.SH"
    assert "600519.SH" in html


def test_command_palette_jumps_to_recent_decisions():
    workspace, target, html = handle_command("最近决策")
    assert workspace == "memory"
    assert target is None
    assert "决策" in html


def test_empty_command_palette_does_not_navigate():
    workspace, target, html = handle_command("   ")
    assert workspace is None
    assert target is None
    assert "输入对象代码" in html


def test_unknown_command_keeps_current_workspace():
    workspace, target, html = handle_command("zzz-不存在")
    assert workspace is None
    assert target is None
    assert "未找到匹配项" in html


def test_resolve_object_target_only_consumes_object_hits():
    catalog = build_command_catalog(objects=[("600519.SH", "贵州茅台")])
    assert resolve_object_target("600519.SH", catalog) == "600519.SH"
    assert resolve_object_target("决策", catalog) is None
    assert resolve_object_target("zzz", catalog) is None


def test_legacy_mode_object_commands_target_legacy_workspace():
    """回退模式输入代码必须落到旧版 Tab 所在工作区，不能停在只有提示的 Research（iss-mxgbhtuj）。"""
    catalog = build_command_catalog(
        objects=[("600519.SH", "贵州茅台")],
        legacy_mode=True,
    )
    workspace, target, _html = handle_command("600519", catalog)
    assert workspace == LEGACY_WORKSPACE
    assert target == "600519.SH"

    default_catalog = build_command_catalog(objects=[("600519.SH", "贵州茅台")])
    assert handle_command("600519", default_catalog)[0] == "research"


def test_search_prefers_exact_label_and_is_stable():
    hits = search_commands("组合")
    assert hits[0].id == "ws:portfolio"
    assert search_commands("组合")[0].id == "ws:portfolio"
    assert search_commands("") != []


# ---------------------------------------------------------------------------
# 视觉 token（ADR-020）
# ---------------------------------------------------------------------------


def test_light_and_dark_tokens_share_keys_and_are_valid_hex():
    design.validate_tokens()
    assert set(design.TOKENS["light"]) == set(design.TOKENS["dark"])
    for theme in design.THEMES:
        for value in design.TOKENS[theme].values():
            assert HEX.fullmatch(value), value


def test_css_contains_both_theme_variables_and_no_blue_white_tool_hex():
    css = design.advisor_css()
    assert "--ad-bg-canvas: #E9E7DF" in css  # 冷矿物纸
    assert "--ad-bg-canvas: #0F1213" in css  # 石墨夜
    assert "--ad-accent: #2E6A5E" in css  # 铜绿
    assert ".dark" in css and '[data-theme="dark"]' in css
    # Dark 只跟 Gradio 的 .dark 类切换：不得再用系统深色媒体查询单独换 token
    assert "prefers-color-scheme: dark" not in css
    lowered = css.lower()
    for hint in design.FORBIDDEN_HINTS + BLUE_HINTS:
        assert hint not in lowered, f"样式表仍含旧蓝白特征：{hint}"


# ---------------------------------------------------------------------------
# Calibration Desk v2（docs/advisor_ui_2_0_spec.md）
# ---------------------------------------------------------------------------


def test_calibration_desk_uses_cool_paper_grotesk_and_no_global_gold():
    css = design.advisor_css()
    assert "#E9E7DF" in css
    assert "#2E6A5E" in css
    assert "#B23A2E" in css
    assert "--ad-font-display:" in css
    # 全局标题回到 sans；衬线只允许在报告印张与图录版式里出现（≤2 组规则）。
    assert design._CALIBRATION_CSS.count("font-family: var(--ad-font-serif)") <= 2
    assert "#c6a15b" not in css.lower()


def test_plate_numbers_are_sequential_and_legacy_has_none():
    assert [workspace_plate(ws) for ws in WORKSPACE_IDS] == [
        f"PLATE {i:02d}/06" for i in range(1, 7)
    ]
    assert workspace_plate(LEGACY_WORKSPACE) == "PLATE —/06"


def test_page_head_renders_plate_and_workspace_title():
    html = workspace_html("research")
    assert 'class="ad-plate-no"' in html
    assert "PLATE 03/06" in html
    assert "研究" in html


def test_research_shelf_has_four_groups_and_thirteen_tool_names():
    html = render_research_shelf_html()
    for group in ("标的", "组合", "信号", "验证"):
        assert group in html
    for tool in (
        "单股", "多周期", "自选", "组合", "简报", "选股", "每日推荐",
        "推荐跟踪", "回测", "参数优化", "因子 IC", "策略实验室", "AI 对话",
    ):
        assert tool in html
    assert "4 组 · 13 项能力" in html
    assert "行情与筛选" not in html


def test_decision_phases_are_four_steps_with_sign_not_auto_order():
    html = render_decision_phases_html()
    for phase in ("Frame", "Contest", "Red Team", "Sign"):
        assert phase in html
    assert "不自动下单" in html


def test_colophon_lists_source_version_sync_and_honesty():
    html = render_colophon_html(ContextState(data_as_of="2026-12-10", view_time="2026-12-11 09:00"))
    for text in ("数据源", "研究版本", "同步", "alpha 未证明", "不构成投资建议", "不自动下单"):
        assert text in html
    assert "2026-12-11 09:00" in html


def test_text_contrast_meets_wcag_in_both_themes():
    for theme in design.THEMES:
        tokens = design.TOKENS[theme]
        assert design.contrast_ratio(tokens["text.primary"], tokens["bg.canvas"]) >= 7.0
        assert design.contrast_ratio(tokens["text.secondary"], tokens["bg.canvas"]) >= 4.5
        assert design.contrast_ratio(tokens["accent.strong"], tokens["bg.canvas"]) >= 4.5
        # muted 用于 12px 正文级标签，对 canvas 与 surface 都必须达到 AA 4.5:1
        assert design.contrast_ratio(tokens["text.muted"], tokens["bg.canvas"]) >= 4.5
        assert design.contrast_ratio(tokens["text.muted"], tokens["bg.surface"]) >= 4.5


def test_plotly_layout_avoids_default_blue_and_uses_tokens():
    layout = design.plotly_layout("dark")
    assert layout["paper_bgcolor"] == "rgba(0,0,0,0)"
    assert "#1f77b4" not in design.plotly_colorway("dark")
    assert design.plotly_colorway("light")[0] == design.TOKENS["light"]["accent"]


def test_unknown_theme_or_token_raises_instead_of_silent_fallback():
    with pytest.raises(KeyError):
        design.token("bg.canvas", "sepia")
    with pytest.raises(KeyError):
        design.token("bg.unknown", "light")


# ---------------------------------------------------------------------------
# Gradio 装配（最小 Blocks，不触网）
# ---------------------------------------------------------------------------


def test_gradio_shell_wires_six_workspaces_into_one_exclusive_view():
    gr = pytest.importorskip("gradio")
    from astock.advisor.shell import advisor_js, build_advisor_shell

    with gr.Blocks() as demo:
        shell = build_advisor_shell(
            research_builder=lambda: None,
            data_as_of="2026-12-08 15:00",
            view_time="2026-12-09 09:30",
        )

    assert shell.workspace_switch.value == "today"
    assert set(shell.workspace_columns) == set(WORKSPACE_IDS)
    # 六块画布常驻挂载，只由 CSS 类控制可见性：恰好一个 ad-workspace-on
    active = [
        workspace_id
        for workspace_id, column in shell.workspace_columns.items()
        if "ad-workspace-on" in column.elem_classes
    ]
    assert active == ["today"]
    assert all("ad-workspace" in column.elem_classes for column in shell.workspace_columns.values())
    assert shell.command_box.elem_id == "ad-command-input"
    assert shell.evidence_html.elem_id == "ad-evidence"
    script = advisor_js()
    assert "ctrlKey" in script
    assert "ad-workspace-on" in script
    # 可见性同步是事件驱动的：不允许再出现 250ms setInterval 轮询兜底。
    assert "setInterval" not in script
    assert "MutationObserver" in script
    assert "#ad-context-meta" in script
    # checked/aria-checked 是 property，程序化回填不会产生 attribute mutation；
    # 写进 attributeFilter 只会制造「已监视单选回填」的错觉。
    assert "attributeFilter: ['checked'" not in script
    # 组件树里 6 个工作区列 + 证据栏 + 上下文栏都存在
    config = demo.get_config_file()
    elem_ids = {
        component.get("props", {}).get("elem_id")
        for component in config["components"]
    }
    assert {"ad-context-meta", "ad-evidence", "ad-artifact-tray", "ad-command-input"} <= elem_ids
    assert {f"ad-workspace-{workspace_id}" for workspace_id in WORKSPACE_IDS} <= elem_ids


def test_gradio_shell_keeps_research_banner_after_later_workspaces():
    """research 不是最后一个工作区：后面几个区不能把 research_banner 覆盖成 None。"""
    gr = pytest.importorskip("gradio")
    from astock.advisor.shell import build_advisor_shell

    with gr.Blocks() as demo:
        shell = build_advisor_shell(
            research_builder=lambda: gr.Markdown("banner", elem_id="alpha-banner"),
        )

    config = demo.get_config_file()
    elem_ids = {
        component.get("props", {}).get("elem_id")
        for component in config["components"]
    }
    assert "alpha-banner" in elem_ids
    assert shell.research_banner.elem_id == "alpha-banner"


def _command_submit_fn(demo):
    """取出 command_box.submit 注册的 BlockFunction（回调级测试用）。"""
    for block_fn in demo.fns.values():
        if getattr(block_fn.fn, "__name__", "") == "_on_command_submit":
            return block_fn
    raise AssertionError("command_box.submit 未注册 _on_command_submit")


def test_command_submit_callback_returns_one_value_per_output():
    """空查询/未命中走失败分支：必须按 command_outputs 数量返回，不能少一项。"""
    gr = pytest.importorskip("gradio")
    from astock.advisor.shell import build_advisor_shell

    with gr.Blocks() as demo:
        shell = build_advisor_shell(research_builder=lambda: None)

    block_fn = _command_submit_fn(demo)
    assert len(block_fn.outputs) == 6
    for query in ("", "   ", "zzz-不存在"):
        values = block_fn.fn(query)
        assert len(values) == 6, f"{query!r} 返回 {len(values)} 项"
        assert isinstance(values[-1], str) and "ad-command-result" in values[-1]

    hit = block_fn.fn("决策")
    assert len(hit) == 6
    assert hit[-1].find("决策") >= 0
    assert shell.workspace_switch.value == "today"  # 纯回调调用不改组件默认值


def test_open_command_object_prefills_target_and_runs_lookup(monkeypatch):
    """对象命令拆成两个回调：预填只改代码框，体检结果单独返回（iss-mxf558u7）。"""
    import types

    pytest.importorskip("gradio")
    import app as app_module

    calls: list[tuple[str, str, str, str]] = []

    def fake_single(code, view_mode="basic", theme="light", session_id=""):
        calls.append((code, view_mode, theme, session_id))
        return "md", "plot", "pattern"

    monkeypatch.setattr(app_module, "single", fake_single)
    monkeypatch.setattr(app_module, "_RESEARCH_SINGLE", {"code": object(), "md": object(), "plot": object(), "pattern": object()})
    monkeypatch.setattr(
        app_module,
        "_SHELL",
        {"shell": types.SimpleNamespace(catalog=build_command_catalog(objects=[("600519.SH", "贵州茅台")]))},
    )

    prefill = app_module._prefill_command_object("600519.SH")
    assert prefill["value"] == "600519.SH"
    assert calls == [], "预填不得触发取数/LLM"

    result = app_module._open_command_object("600519.SH", "light", "sid-a")
    assert len(result) == 3
    assert tuple(result) == ("md", "plot", "pattern")
    assert calls == [("600519.SH", "basic", "light", "sid-a")]

    # 显式传 dark 时主题必须透传给 single()（评审 iss-mxgbdz92）
    app_module._open_command_object("600519.SH", "dark", "sid-b")
    assert calls[-1] == ("600519.SH", "basic", "dark", "sid-b")

    noop = app_module._open_command_object("决策")
    assert len(noop) == 3
    assert all(item.get("__type__") == "update" for item in noop)
    assert app_module._prefill_command_object("决策").get("__type__") == "update"
    assert len(calls) == 2


def test_app_registers_prefill_and_lookup_on_command_submit():
    """对象跳转必须是两条独立 submit 监听：预填→代码框，体检→md/plot/pattern（iss-mxf6bh5i）。"""
    pytest.importorskip("gradio")
    import app as app_module

    assert app_module._RESEARCH_SINGLE, "单股面板未装配，命令面板对象跳转会静默失效"
    shell = app_module._SHELL["shell"]
    listeners = [
        fn
        for fn in app_module.app.fns.values()
        if getattr(fn.fn, "__name__", "") in {"_prefill_command_object", "_open_command_object"}
    ]
    assert len(listeners) == 2, "command_box.submit 必须各挂一条预填与体检监听"

    prefill = next(fn for fn in listeners if fn.fn.__name__ == "_prefill_command_object")
    lookup = next(fn for fn in listeners if fn.fn.__name__ == "_open_command_object")

    assert list(prefill.inputs) == [shell.command_box]
    assert list(prefill.outputs) == [app_module._RESEARCH_SINGLE["code"]]
    assert "submit" in {trigger for _block_id, trigger in prefill.targets}

    assert list(lookup.inputs) == [
        shell.command_box,
        app_module._RESEARCH_SINGLE["theme_probe"],
        app_module._SETTINGS["session"],
    ]
    assert list(lookup.outputs) == [app_module._RESEARCH_SINGLE[key] for key in ("md", "plot", "pattern")]
    assert "submit" in {trigger for _block_id, trigger in lookup.targets}


def test_callbacks_refresh_view_time_instead_of_build_time():
    """构建期 view_time 只用于首屏；切换工作区/命令跳转必须回填当前时刻（iss-mxf558st）。"""
    gr = pytest.importorskip("gradio")
    from astock.advisor.shell import build_advisor_shell

    stale = "2026-01-01 03:00"
    with gr.Blocks() as demo:
        build_advisor_shell(research_builder=lambda: None, view_time=stale)

    today = datetime.datetime.now().strftime("%Y-%m-%d")
    fns = {getattr(fn.fn, "__name__", ""): fn for fn in demo.fns.values()}

    context_html = fns["_on_workspace"].fn("decision")[0]
    assert stale not in context_html
    assert today in context_html

    command_html = fns["_on_command_submit"].fn("决策")[1]
    assert stale not in command_html
    assert today in command_html

    mode_html = fns["_on_mode"].fn("分析", "decision")
    assert stale not in mode_html
    assert today in mode_html


def test_data_as_of_label_prefers_trade_date_then_falls_back_to_mtime(tmp_path, monkeypatch):
    pd = pytest.importorskip("pandas")
    import astock.config

    cache = tmp_path / "cache"
    daily = cache / "daily"
    daily.mkdir(parents=True)
    monkeypatch.setattr(astock.config, "CACHE_DIR", str(cache))

    import app as app_module

    assert app_module._data_as_of_label() == "—（无本地缓存）"

    frame = pd.DataFrame({"trade_date": ["2026-12-03", "2026-12-05"], "close": [1.0, 2.0]})
    frame.to_parquet(daily / "600519.SH.parquet", index=False)
    assert "2026-12-05" in app_module._data_as_of_label()

    legacy = pd.DataFrame({"close": [1.0]})
    legacy.to_parquet(daily / "000001.SZ.parquet", index=False)
    (daily / "000001.SZ.parquet").touch()
    # 全部文件都没有 trade_date 列时退回写入时间
    monkeypatch.setattr(app_module.pd, "read_parquet", lambda *a, **k: legacy)
    assert "本地缓存写入" in app_module._data_as_of_label()


def test_context_bar_refreshes_view_time_on_page_load(monkeypatch):
    """常驻进程的视图时点不能停在启动时刻：load 回调每次重新渲染。"""
    pytest.importorskip("gradio")
    import types

    import app as app_module

    base = ContextState(
        workspace="today",
        mode="观察",
        obj="组合",
        obj_kind="组合",
        window="近 20 个交易日",
        data_as_of="—",
        view_time="2026-12-09 03:00",
    )
    monkeypatch.setattr(app_module, "_SHELL", {"shell": types.SimpleNamespace(base_state=base)})
    monkeypatch.setattr(app_module, "_data_as_of_label", lambda: "2026-12-05 · 本地缓存（交易日）")
    html = app_module._refresh_context_bar()
    assert "2026-12-05" in html
    assert "2026-12-09 03:00" not in html
