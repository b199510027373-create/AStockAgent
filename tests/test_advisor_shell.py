"""ADR-019/020：Advisor Shell 导航、命令面板与视觉 token 的回归测试。

原则：只测纯函数与「可观察的装配结果」，不依赖网络/行情；Gradio 装配用最小
``Blocks`` 验证组件 id 与工作区可见性，避免截图前才发现壳层断链。
"""

from __future__ import annotations

import re

import pytest

from astock.advisor import design
from astock.advisor.shell import (
    DISCLAIMER,
    LEGACY_TAB_LABELS,
    LEGACY_TABS,
    MODES,
    WORKSPACE_IDS,
    WORKSPACES,
    ContextState,
    build_command_catalog,
    context_bar_fields,
    evidence_items,
    get_workspace,
    handle_command,
    normalize_workspace,
    render_artifact_tray_html,
    render_context_bar_html,
    render_evidence_html,
    resolve_legacy_tab,
    search_commands,
    state_for_workspace,
    workspace_html,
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


# ---------------------------------------------------------------------------
# Context Bar
# ---------------------------------------------------------------------------


def test_context_bar_shows_object_window_and_data_as_of():
    state = ContextState(data_as_of="2026-12-08 15:00", view_time="2026-12-09 09:30")
    fields = {label: value for label, value, _ in context_bar_fields(state)}
    assert fields["对象"] == "组合 · 我的证券组合"
    assert fields["时间窗"] == "近 20 个交易日"
    assert fields["数据时点"] == "2026-12-08 15:00"
    assert fields["视图时点"] == "2026-12-09 09:30"

    html = render_context_bar_html(state)
    assert 'data-workspace="today"' in html
    assert "2026-12-08 15:00" in html
    assert "ad-bar-meta" in html


def test_switching_workspace_resets_mode_to_workspace_default():
    state = state_for_workspace("memory", data_as_of="2026-12-08", view_time="2026-12-09")
    assert state.mode == "复盘"
    assert state.workspace == "memory"
    assert state.data_as_of == "2026-12-08"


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


def test_research_workspace_explicitly_preserves_legacy_tabs():
    html = workspace_html("research")
    assert "旧 13 Tab" in html or "13 Tab" in html
    assert "旧入口不会失效" in html


def test_decision_workspace_always_offers_do_nothing_option():
    html = workspace_html("decision")
    assert "什么都不做" in html
    assert "Red Team" in html
    assert "认错条件" in html


def test_evidence_rail_lists_source_caliber_and_counter_evidence():
    items = {label for label, _, _ in evidence_items("decision", ContextState(data_as_of="2026-12-08"))}
    assert {"数据来源", "数据时点", "口径", "反证", "置信度"} <= items
    html = render_evidence_html("decision")
    assert "Tushare" in html
    assert "证据栏" in html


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
    workspace, html = handle_command("决策")
    assert workspace == "decision"
    assert "工作区" in html
    assert "ad-command-hit" in html


def test_command_palette_jumps_to_object():
    catalog = build_command_catalog(objects=[("600519.SH", "贵州茅台")])
    workspace, html = handle_command("600519", catalog)
    assert workspace == "research"
    assert "600519.SH" in html


def test_command_palette_jumps_to_recent_decisions():
    workspace, html = handle_command("最近决策")
    assert workspace == "memory"
    assert "决策" in html


def test_empty_command_palette_does_not_navigate():
    workspace, html = handle_command("   ")
    assert workspace is None
    assert "输入对象代码" in html


def test_unknown_command_keeps_current_workspace():
    workspace, html = handle_command("zzz-不存在")
    assert workspace is None
    assert "未找到匹配项" in html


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
    assert "--ad-bg-canvas: #F4F0E8" in css  # 暖米白
    assert "--ad-bg-canvas: #111315" in css  # 深墨
    assert ".dark" in css and '[data-theme="dark"]' in css
    assert "prefers-color-scheme: dark" in css
    lowered = css.lower()
    for hint in design.FORBIDDEN_HINTS + BLUE_HINTS:
        assert hint not in lowered, f"样式表仍含旧蓝白特征：{hint}"


def test_text_contrast_meets_wcag_in_both_themes():
    for theme in design.THEMES:
        tokens = design.TOKENS[theme]
        assert design.contrast_ratio(tokens["text.primary"], tokens["bg.canvas"]) >= 7.0
        assert design.contrast_ratio(tokens["text.secondary"], tokens["bg.canvas"]) >= 4.5
        assert design.contrast_ratio(tokens["accent.strong"], tokens["bg.canvas"]) >= 4.5
        assert design.contrast_ratio(tokens["text.muted"], tokens["bg.canvas"]) >= 3.0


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
