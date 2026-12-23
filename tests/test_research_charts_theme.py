"""研究区图表主题回归（ADR-020 / plan-20261209-001）。

验收点：
- 单股 ``_plot`` / ``_plot_full`` 与组合 ``p_charts`` 的布局只来自
  ``design.plotly_layout``，不再出现 ``plotly_white``、``lightblue`` 与旧蓝白色。
- Plotly SVG 的背景/文字/网格在 Dark 下由 ``design.advisor_css`` 的桥接规则
  跟随 CSS 变量（Dark 无白底）。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from astock.advisor import design

ROOT = Path(__file__).resolve().parents[1]
APP_SOURCE = (ROOT / "app.py").read_text(encoding="utf-8")

#: 旧研究区图表用过的硬编码色（验收：这些不能出现在 app.py 的图表代码里）。
LEGACY_CHART_COLORS = (
    "#FF8C00",
    "#2E8B57",
    "#8B008B",
    "#1565C0",
    "#C62828",
    "#EF5350",
    "#26A69A",
    "#FFA726",
    "#66BB6A",
    "#00ACC1",
    "#795548",
    "#424242",
    "lightblue",
    "plotly_white",
)


@pytest.fixture(scope="module")
def app_module():
    pytest.importorskip("gradio")
    import app as module

    return module


@pytest.fixture(scope="module")
def ohlcv() -> pd.DataFrame:
    days = pd.bdate_range("2026-09-01", periods=40)
    base = pd.Series(range(40), dtype=float) + 100.0
    df = pd.DataFrame(
        {
            "trade_date": days,
            "open": base,
            "high": base + 2,
            "low": base - 2,
            "close": base + 0.5,
            "vol": 1000.0 + base * 10,
            "ma5": base - 0.5,
            "ma20": base - 1.0,
            "ma60": base - 2.0,
            "upper_band": base + 4,
            "lower_band": base - 4,
            "vol_ma20": 1500.0 + base,
            "ema12": base - 0.3,
            "ema26": base - 0.6,
            "obv": base * 100,
            "macd": (base - 100.0) / 10.0 - 1.0,
            "macd_sig": (base - 100.0) / 12.0 - 1.0,
            "k": 50.0 + (base - 100.0),
            "d": 48.0 + (base - 100.0),
            "j": 52.0 + (base - 100.0),
            "cci": (base - 100.0) * 2,
            "psy": 50.0 + (base - 100.0) / 2,
            "vr": 80.0 + (base - 100.0),
            "atr": 1.0 + (base - 100.0) / 10.0,
        }
    )
    return df


def _all_colors(fig) -> set[str]:
    """收集图里所有 line/marker 颜色，用于断言没有旧色板。"""
    colors: set[str] = set()
    for trace in fig.data:
        line = getattr(trace, "line", None)
        color = getattr(line, "color", None) if line is not None else None
        if isinstance(color, str):
            colors.add(color)
        marker = getattr(trace, "marker", None)
        if marker is not None:
            if isinstance(marker.color, str):
                colors.add(marker.color)
            elif marker.color is not None:
                colors.update(str(item) for item in marker.color)
        for attr in ("increasing", "decreasing"):
            direction = getattr(trace, attr, None)
            value = getattr(getattr(direction, "line", None), "color", None)
            if isinstance(value, str):
                colors.add(value)
    return colors


def _blend(hex_color: str, alpha: float, bg_hex: str) -> str:
    """把 rgba(hex, alpha) 合成到背景 hex 上，用于计算文字对比度。"""
    fg = [int(hex_color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    bg = [int(bg_hex.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)]
    rgb = [round(alpha * f + (1 - alpha) * b) for f, b in zip(fg, bg)]
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def test_app_py_has_no_legacy_chart_palette():
    """验收 1：图表代码不再写死旧蓝白/旧色板与 plotly_white 模板。"""
    for legacy in LEGACY_CHART_COLORS:
        assert legacy not in APP_SOURCE, f"app.py 仍含旧图表色板：{legacy}"


def test_plot_uses_design_layout_and_token_colors(app_module, ohlcv):
    fig = app_module._plot(ohlcv, "600519.SH")
    layout = fig.layout

    assert layout.paper_bgcolor == "rgba(0,0,0,0)"
    assert layout.plot_bgcolor == "rgba(0,0,0,0)"
    assert "plotly_white" not in fig.to_json()
    # 坐标轴样式必须应用到所有子图（_apply_chart_layout 的 update_xaxes/update_yaxes）
    hairline = design.TOKENS["light"]["border.hairline"]
    assert layout.xaxis.gridcolor == hairline
    assert layout.xaxis2.gridcolor == hairline
    assert layout.yaxis2.gridcolor == hairline

    light = design.TOKENS["light"]
    palette = design.plotly_colorway("light")
    line_colors = {
        trace.name: trace.line.color
        for trace in fig.data
        if getattr(trace, "line", None) is not None
        and getattr(trace.line, "color", None) is not None
    }
    assert line_colors["MA5"] == palette[0]
    assert line_colors["MA20"] == palette[1]
    assert line_colors["MA60"] == palette[4]

    candle = next(trace for trace in fig.data if getattr(trace, "type", "") == "candlestick")
    assert candle.increasing.line.color == light["positive"]
    assert candle.decreasing.line.color == light["negative"]
    assert candle.increasing.fillcolor == design.rgba(light["positive"], 0.55)

    vol = next(trace for trace in fig.data if getattr(trace, "type", "") == "bar")
    assert set(vol.marker.color) <= {light["positive"], light["negative"]}


def test_plot_dark_theme_uses_dark_tokens_and_meets_graphics_contrast(app_module, ohlcv):
    """Dark 模式数据色必须跟着主题走，而不是只改背景（ADR-020 §2.5 图形 ≥3:1）。"""
    dark = design.TOKENS["dark"]
    fig = app_module._plot(ohlcv, "600519.SH", "dark")

    candle = next(trace for trace in fig.data if getattr(trace, "type", "") == "candlestick")
    assert candle.increasing.line.color == dark["positive"]
    assert candle.decreasing.line.color == dark["negative"]
    assert candle.increasing.fillcolor == design.rgba(dark["positive"], 0.55)

    vol = next(trace for trace in fig.data if getattr(trace, "type", "") == "bar")
    assert set(vol.marker.color) <= {dark["positive"], dark["negative"]}

    # 图形色（描边）在 Dark surface 上 ≥3:1，热力图文字在端点上 ≥4.5:1。
    for name in ("positive", "negative"):
        assert design.contrast_ratio(dark[name], dark["bg.surface"]) >= 3.0, name
        blended = _blend(dark[name], 0.55, dark["bg.surface"])
        assert design.contrast_ratio(dark["text.primary"], blended) >= 4.5, name

    blank = app_module._blank_figure("无数据", "dark")
    assert blank.layout.title.font.color == dark["text.primary"]


def test_plot_full_stays_on_design_colorway(app_module, ohlcv):
    fig = app_module._plot_full(ohlcv, "600519.SH")
    assert "plotly_white" not in fig.to_json()
    assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
    assert fig.layout.plot_bgcolor == "rgba(0,0,0,0)"
    assert tuple(fig.layout.colorway) == design.plotly_colorway("light")

    light = design.TOKENS["light"]
    palette = design.plotly_colorway("light")
    band = design.rgba(light["text.muted"], 0.55)
    allowed = set(palette) | {light["accent.strong"], band, light["positive"], light["negative"]}
    colors = _all_colors(fig)
    assert colors, "全指标图没有任何颜色，断言会失去意义"
    assert colors <= allowed, f"出现未托管的图表颜色：{colors - allowed}"


def test_p_charts_empty_state_uses_design_layout(app_module):
    figures = app_module.p_charts({})
    assert len(figures) == 3
    for fig in figures:
        assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
        assert fig.layout.plot_bgcolor == "rgba(0,0,0,0)"
        assert fig.layout.title.text == "无数据"


def test_p_charts_dark_theme_uses_dark_tokens(app_module):
    """组合三图在 Dark 下也必须走 dark 色序/端点，而不是 Light token 写死。"""
    index = pd.bdate_range("2026-09-01", periods=30)
    rets = {
        "600519.SH": pd.Series([0.01, -0.005, 0.02] * 10, index=index),
        "000001.SZ": pd.Series([0.0, 0.004, -0.01] * 10, index=index),
        "300750.SZ": pd.Series([-0.01, 0.006, 0.015] * 10, index=index),
    }
    dark = design.TOKENS["dark"]
    palette = design.plotly_colorway("dark")
    f1, f2, f3 = app_module.p_charts(rets, "dark")

    assert [trace.line.color for trace in f1.data] == list(palette[:3])
    scale = f2.layout.coloraxis.colorscale
    assert scale[0][1] == design.rgba(dark["negative"], 0.55)
    assert scale[-1][1] == design.rgba(dark["positive"], 0.55)
    assert f2.layout.title.font.color == dark["text.primary"]
    assert f3.data[0].marker.color == palette[0]
    for name in ("positive", "negative"):
        blended = _blend(dark[name], 0.55, dark["bg.surface"])
        assert design.contrast_ratio(dark["text.primary"], blended) >= 4.5, name


def test_theme_probe_wired_into_chart_callbacks(app_module):
    """主题探针必须是真实的回调输入，Dark 切换才能进到数据色。"""
    from astock.advisor.shell import advisor_js

    assert 'elem_id="ad-theme-probe"' in APP_SOURCE
    # 第 4 个参数 session_id 用于会话级凭证（ADR-0021），不影响主题探针接线
    assert 'def single(ts_code, view_mode="basic", theme="light", session_id="")' in APP_SOURCE
    assert "[c, view_mode, theme_probe, session_state]" in APP_SOURCE
    assert "[portfolio_in, theme_probe, session_state]" in APP_SOURCE
    assert 'elem_classes=["ad-chart", "ad-chart-single"]' in APP_SOURCE
    assert 'elem_classes=["ad-chart", "ad-chart-stats"]' in APP_SOURCE
    js = advisor_js()
    assert "#ad-theme-probe textarea" in js
    assert "MutationObserver" in js


def test_all_single_call_sites_pass_theme():
    """结构断言：app.py 里每个 ``single(...)`` 调用都必须显式传主题。

    评审 iss-mxgbdz92 的漏点就是命令面板只传了两参，文本包含断言防不住；
    这里用 AST 逐个调用点检查，避免再漏第四个入口。
    """
    tree = ast.parse(APP_SOURCE)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "single"
    ]
    assert len(calls) >= 2, "应至少有单股按钮与命令面板两处 single() 调用"
    for call in calls:
        has_theme = len(call.args) >= 3 or any(kw.arg == "theme" for kw in call.keywords)
        assert has_theme, f"single() 调用缺少主题参数（app.py:{call.lineno}）"


def test_command_panel_path_carries_theme(app_module, monkeypatch, ohlcv):
    """命令面板「跳转对象」必须复用主题探针（评审 iss-mxgbdz92）。"""
    captured: dict[str, str] = {}

    def fake_single(code, mode="basic", theme="light", session_id=""):
        captured.update(code=code, mode=mode, theme=theme, session_id=session_id)
        return "md", app_module._plot(ohlcv, code, theme), "pattern"

    monkeypatch.setattr(app_module, "single", fake_single)
    monkeypatch.setattr(app_module, "resolve_object_target", lambda query, catalog: "600519.SH")
    monkeypatch.setitem(app_module._SHELL, "shell", SimpleNamespace(catalog=[]))
    monkeypatch.setitem(app_module._RESEARCH_SINGLE, "md", object())

    _, plot, _ = app_module._open_command_object("茅台", "dark", "sid-a")
    assert captured == {
        "code": "600519.SH",
        "mode": "basic",
        "theme": "dark",
        "session_id": "sid-a",
    }
    dark = design.TOKENS["dark"]
    assert plot.data[0].increasing.line.color == dark["positive"]
    assert plot.data[0].decreasing.line.color == dark["negative"]
    assert plot.data[0].increasing.line.color != design.TOKENS["light"]["positive"]


def test_theme_switch_shows_stale_hint():
    """切换主题后已渲染图表不重绘：容器提示重跑，而不是静默保留旧数据色。

    评审 iss-mxgbe8su 的处理口径：.ad-chart-stale 提示 + 用户重跑图表；
    清除路径必须绑真实渲染元素（体检/统计图表按钮），且只清被重绘的图表
    （评审 iss-mxgcl3ep / iss-mxgeivm7：切工作区不重绘，不清提示）。
    CSS 提示文案由 design.advisor_css 提供，JS 由 shell.advisor_js 挂载/清除。
    """
    from astock.advisor.shell import advisor_js

    js = advisor_js()
    assert "ad-chart-stale" in js
    assert "clearChartsStale" in js
    assert re.search(r"#ad-run-single[^}]*\.ad-chart-single", js), "体检只清单股提示"
    assert re.search(r"#ad-run-stats[^}]*\.ad-chart-stats", js), "统计图表只清组合提示"
    assert "#ad-workspaces label" not in js, "切工作区不重绘图表，不应清除提示"
    assert "#ad-workspaces button" not in js, "Radio 无 button 元素，该选择器永不命中"
    assert re.search(r"const clearChartsStale = \(scope\)", js), "按图表范围清除"
    css = design.advisor_css()
    assert ".ad-chart.ad-chart-stale::after" in css
    assert "主题已切换，请重新运行图表" in css
    # 提示层只能用 CSS 变量（不能把 Light/Dark 的 K 线色写死进 CSS 兜底）
    stale = css.split(".ad-chart.ad-chart-stale::after", 1)[1].split("}", 1)[0]
    assert "var(--ad-" in stale
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", stale)


def test_stale_hint_clear_targets_render_controls(app_module):
    """stale 清除选择器必须命中 app 中真实存在的控件与图表（评审 iss-mxgcl3ep / iss-mxgeivm7）。"""
    import gradio as gr

    ids = {
        block.elem_id
        for block in app_module.app.blocks.values()
        if isinstance(block, gr.Button) and block.elem_id
    }
    assert {"ad-run-single", "ad-run-stats"} <= ids
    chart_classes = {
        tuple(block.elem_classes)
        for block in app_module.app.blocks.values()
        if isinstance(block, gr.Plot)
    }
    assert ("ad-chart", "ad-chart-single") in chart_classes
    assert ("ad-chart", "ad-chart-stats") in chart_classes
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "切换工作区不会重绘图表，提示保留" in readme, "README 口径需与清除范围一致"


def test_p_charts_nav_heatmap_vol_use_tokens(app_module):
    index = pd.bdate_range("2026-09-01", periods=30)
    rets = {
        "600519.SH": pd.Series([0.01, -0.005, 0.02] * 10, index=index),
        "000001.SZ": pd.Series([0.0, 0.004, -0.01] * 10, index=index),
        "300750.SZ": pd.Series([-0.01, 0.006, 0.015] * 10, index=index),
    }
    f1, f2, f3 = app_module.p_charts(rets)
    palette = design.plotly_colorway("light")
    light = design.TOKENS["light"]

    assert [trace.line.color for trace in f1.data] == list(palette[:3])
    assert "plotly_white" not in f1.to_json()

    heatmap = f2.data[0]
    assert heatmap.type == "heatmap"
    scale = f2.layout.coloraxis.colorscale
    assert scale[0][1] == design.rgba(light["negative"], 0.55)
    assert scale[-1][1] == design.rgba(light["positive"], 0.55)
    # 格底降到 0.55 透明度后，格内文字（text.primary）对端点合成色 ≥4.5:1
    for name in ("positive", "negative"):
        blended = _blend(light[name], 0.55, light["bg.surface"])
        assert design.contrast_ratio(light["text.primary"], blended) >= 4.5, name
    assert "plotly_white" not in f2.to_json()

    assert f3.data[0].marker.color == palette[0]
    assert "plotly_white" not in f3.to_json()
    for fig in (f1, f2, f3):
        assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
        assert fig.layout.plot_bgcolor == "rgba(0,0,0,0)"


def test_chart_helpers_read_layout_and_colorway_from_design(app_module, monkeypatch, ohlcv):
    """接入点：改 design.plotly_layout / plotly_colorway 必须直接反映到研究区图表。"""
    sentinel_layout = design.plotly_layout("light")
    sentinel_layout["paper_bgcolor"] = "rgba(1,2,3,0.5)"
    monkeypatch.setattr(app_module, "plotly_layout", lambda theme="light": sentinel_layout)
    monkeypatch.setattr(
        app_module, "plotly_colorway", lambda theme="light": ("#010101", "#020202", "#030303", "#040404", "#050505", "#060606")
    )

    fig = app_module._plot(ohlcv, "600519.SH")
    assert fig.layout.paper_bgcolor == "rgba(1,2,3,0.5)"
    assert fig.data[1].line.color == "#010101"
    assert fig.data[2].line.color == "#020202"


def test_advisor_css_bridges_plotly_background_into_dark():
    css = design.advisor_css()
    bridge = css.split("Plotly 图表主题桥接", 1)[1].split("响应式：桌面优先", 1)[0]

    assert ".ad-chart .js-plotly-plot .plotly .bg" in bridge
    # 桥接必须限定在研究区 .ad-chart 内，不能全局改写其它仍用各自 template 的图表
    bare = [
        line.strip()
        for line in bridge.splitlines()
        if ".js-plotly-plot" in line and ".ad-chart" not in line
    ]
    assert not bare, f"存在未限定作用域的 Plotly 桥接规则：{bare}"
    assert "var(--ad-bg-surface)" in bridge
    assert "var(--ad-text-primary)" in bridge
    assert "var(--ad-border-hairline)" in bridge
    assert ".hovertext" in bridge
    # 桥接段全部用 CSS 变量，不能再写死 hex（服务端只输出 Light token）
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", bridge), "Plotly 桥接样式不应写死十六进制色"


def test_rgba_helper_builds_plotly_alpha_colors():
    assert design.rgba("#8A6A3B", 0.1) == "rgba(138,106,59,0.1)"
    assert design.rgba("#111315", 0.55) == "rgba(17,19,21,0.55)"
