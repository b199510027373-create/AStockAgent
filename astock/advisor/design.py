"""ADR-020 视觉 token：暖米白 / 深墨 / 低饱和金的「私人银行研究台」。

唯一事实源：颜色、字体、字号、间距、圆角、动效都只在本文件定义；shell 与
app.py 只引用 CSS 变量（``var(--ad-...)``），不得再写十六进制色值。Light 与
Dark 两套 token 都必须齐全，Dark 变量只挂 Gradio 6 的 ``.dark`` 类
（``[data-theme="dark"]`` 保留为等价别名），不再用系统深色媒体查询单独切换——
两条 token 路径必须与 Gradio 组件主题同进同退。

对外入口：

- :data:`TOKENS`：两套主题的完整色板（键名与 ADR-020 一一对应）。
- :func:`advisor_css`：整站样式表（token + 组件基线）。
- :func:`advisor_theme`：Gradio 主题对象（字体/主色/圆角基线）。
- :func:`plotly_layout`：图表布局，禁用默认 Plotly 蓝。
- :func:`contrast_ratio`：可访问性自检，测试与截图走查共用。
"""

from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------------------
# 色板（ADR-020 §2.1，逐项锁定，测试会比对十六进制值）
# ---------------------------------------------------------------------------

TOKENS: Final[dict[str, dict[str, str]]] = {
    "light": {
        "bg.canvas": "#F4F0E8",
        "bg.surface": "#FBF8F2",
        "bg.elevated": "#FFFFFF",
        "text.primary": "#1A1A1A",
        "text.secondary": "#5C5850",
        "text.muted": "#6B665C",
        "border.hairline": "#DDD5C8",
        "accent": "#8A6A3B",
        "accent.strong": "#6F532D",
        "positive": "#2F6B4F",
        "negative": "#9B3A32",
        "warning": "#A8752A",
        "info": "#3E5C73",
    },
    "dark": {
        "bg.canvas": "#111315",
        "bg.surface": "#171A1D",
        "bg.elevated": "#1E2226",
        "text.primary": "#EDE8DD",
        "text.secondary": "#B8B2A6",
        "text.muted": "#9C968B",
        "border.hairline": "#2E3338",
        "accent": "#C6A15B",
        "accent.strong": "#D8B873",
        "positive": "#6FAF8B",
        "negative": "#D07A70",
        "warning": "#D1A25A",
        "info": "#7FA3BC",
    },
}

THEMES: Final[tuple[str, ...]] = ("light", "dark")

#: ADR-020 §2.2：serif 标题 + sans 正文 + mono 数字（等宽表格数字）。
FONT_SERIF: Final[str] = (
    '"Source Han Serif SC", "Noto Serif SC", "Songti SC", "STSong", "SimSun", serif'
)
FONT_SANS: Final[str] = (
    '"Source Han Sans SC", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", '
    '"Helvetica Neue", Arial, sans-serif'
)
FONT_MONO: Final[str] = (
    '"IBM Plex Mono", "JetBrains Mono", "Cascadia Mono", "Consolas", monospace'
)

#: 字号阶梯：12/13/15/17/20/26/34/44（ADR-020 §2.2，2026-12-10 按 Stripe
#: 金融级字阶收敛：正文 15、页面标题 34、区块标题 20，避免 12/13/14 挤在一起）。
FONT_SIZES: Final[dict[str, int]] = {
    "caption": 12,
    "small": 13,
    "body": 15,
    "lead": 17,
    "h3": 20,
    "h2": 26,
    "h1": 34,
    "display": 44,
}

#: 行高 1.5–1.7；标题压缩到 1.22，正文 1.65，长文 1.75。
LINE_HEIGHTS: Final[dict[str, float]] = {
    "tight": 1.22,
    "body": 1.65,
    "loose": 1.75,
}

#: 8pt 网格（保留 4 的半步，用于 hairline 内边距）。
SPACING: Final[dict[str, int]] = {
    "2xs": 4,
    "xs": 8,
    "sm": 16,
    "md": 24,
    "lg": 32,
    "xl": 40,
    "2xl": 48,
}

#: 卡片圆角 8–10；大圆角属于“消费级 App”，这里禁止。
RADII: Final[dict[str, int]] = {"card": 8, "control": 8, "pill": 10}

MOTION: Final[dict[str, str]] = {"duration": "180ms", "easing": "cubic-bezier(0.2, 0, 0, 1)"}

#: 涨跌符号：色盲用户不依赖红绿（ADR-020 §2.5）。
DIRECTION_MARKS: Final[dict[str, str]] = {"up": "▲", "down": "▼", "flat": "◆"}

#: 旧蓝白工具的特征色/写法；shell 与 app.py 命中即视为回退。
FORBIDDEN_HINTS: Final[tuple[str, ...]] = (
    "#3b82f6",
    "#2563eb",
    "#1d4ed8",
    "linear-gradient",
    "backdrop-filter",
    "glassmorphism",
)


def css_var(token: str) -> str:
    """``bg.canvas`` -> ``--ad-bg-canvas``。"""
    return "--ad-" + token.replace(".", "-")


def token(name: str, theme: str = "light") -> str:
    """读取某个主题下的单个 token；未知主题/键直接抛错，避免静默回退。"""
    if theme not in TOKENS:
        raise KeyError(f"未知主题：{theme}")
    try:
        return TOKENS[theme][name]
    except KeyError as exc:  # pragma: no cover - 防御式，测试已覆盖正常路径
        raise KeyError(f"未知 token：{name}（主题 {theme}）") from exc


def validate_tokens() -> None:
    """两套主题必须键集合一致且都是 6 位十六进制。"""
    keys = set(TOKENS["light"])
    for theme in THEMES:
        if set(TOKENS[theme]) != keys:
            raise ValueError(f"{theme} 主题 token 键不一致：{set(TOKENS[theme]) ^ keys}")
        for name, value in TOKENS[theme].items():
            if len(value) != 7 or not value.startswith("#"):
                raise ValueError(f"{theme}.{name} 不是 6 位十六进制：{value}")
            int(value[1:], 16)


# ---------------------------------------------------------------------------
# 可访问性
# ---------------------------------------------------------------------------


def _channels(hex_color: str) -> tuple[float, float, float]:
    value = hex_color.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"无效颜色：{hex_color}")
    return tuple(int(value[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def relative_luminance(hex_color: str) -> float:
    """WCAG 2.x 相对亮度。"""
    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in _channels(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 对比度（1–21）。"""
    first = relative_luminance(foreground)
    second = relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def rgba(hex_color: str, alpha: float) -> str:
    """把 token 的十六进制色转成 Plotly 可用的 rgba()，避免图表里再写死颜色。"""
    red, green, blue = (round(channel * 255) for channel in _channels(hex_color))
    return f"rgba({red},{green},{blue},{alpha:g})"


# ---------------------------------------------------------------------------
# CSS
# ---------------------------------------------------------------------------


def css_variables(theme: str) -> str:
    """生成一个主题的 CSS 变量块。Light 挂 :root，Dark 挂 .dark/[data-theme]。"""
    validate_tokens()
    if theme == "light":
        selector = ":root"
    elif theme == "dark":
        selector = '.dark, [data-theme="dark"]'
    else:
        raise KeyError(f"未知主题：{theme}")
    lines = [f"{selector} {{"]
    for name, value in TOKENS[theme].items():
        lines.append(f"  {css_var(name)}: {value};")
    lines.extend(
        [
            f"  --ad-font-serif: {FONT_SERIF};",
            f"  --ad-font-sans: {FONT_SANS};",
            f"  --ad-font-mono: {FONT_MONO};",
            "}".rstrip(),
        ]
    )
    return "\n".join(lines)


def _scale_variables() -> str:
    """字号/行高/间距/圆角/动效变量（与主题无关）。"""
    lines = [":root {"]
    for name, px in FONT_SIZES.items():
        lines.append(f"  --ad-text-{name}: {px}px;")
    for name, value in LINE_HEIGHTS.items():
        lines.append(f"  --ad-leading-{name}: {value};")
    for name, px in SPACING.items():
        lines.append(f"  --ad-space-{name}: {px}px;")
    for name, px in RADII.items():
        lines.append(f"  --ad-radius-{name}: {px}px;")
    lines.append(f"  --ad-motion: {MOTION['duration']} {MOTION['easing']};")
    lines.append("}")
    return "\n".join(lines)


def _dark_media_block() -> str:
    """已停用：系统深色媒体查询与 Gradio 的 ``.dark`` 类可能不同步。

    保留占位以说明取舍：Dark 完全交给 Gradio 6 的 ``.dark`` 类，壳层 token
    与组件主题由同一机制切换。若未来要支持"显式 Light"，应在 advisor_js 中
    写 ``document.documentElement.dataset.theme`` 后再启用媒体查询。
    """
    return ""


_COMPONENT_CSS: Final[str] = """
/* ---------- 基础 ---------- */
html, body, .gradio-container {
  background: var(--ad-bg-canvas) !important;
  color: var(--ad-text-primary) !important;
  font-family: var(--ad-font-sans) !important;
  font-size: var(--ad-text-body);
  line-height: var(--ad-leading-body);
}
.gradio-container { max-width: 1680px !important; margin: 0 auto !important; padding: 0 var(--ad-space-md) var(--ad-space-xl) !important; }
body, .gradio-container, .prose, p, li { color: var(--ad-text-secondary); }
h1, h2, h3, h4 {
  font-family: var(--ad-font-sans); color: var(--ad-text-primary);
  font-weight: 500; letter-spacing: -0.015em;
}
h1 { font-size: var(--ad-text-h1); line-height: var(--ad-leading-tight); font-weight: 400; letter-spacing: -0.025em; }
h2 { font-size: var(--ad-text-h2); line-height: var(--ad-leading-tight); font-weight: 400; letter-spacing: -0.02em; }
h3 { font-size: var(--ad-text-h3); }
.ad-serif { font-family: var(--ad-font-serif); }
code, pre, .ad-mono, .ad-num { font-family: var(--ad-font-mono); font-variant-numeric: tabular-nums; }
a { color: var(--ad-accent-strong); text-decoration-color: var(--ad-border-hairline); }
hr { border: 0; border-top: 1px solid var(--ad-border-hairline); }
:focus-visible { outline: 2px solid var(--ad-accent); outline-offset: 2px; }

/* ---------- 壳层 ---------- */
#advisor-shell { padding-top: var(--ad-space-xs); }
.ad-context-bar {
  align-items: center; gap: var(--ad-space-md);
  border-bottom: 1px solid var(--ad-border-hairline);
  padding: var(--ad-space-sm) 0 var(--ad-space-sm);
  background: transparent;
}
.ad-brand { display: flex; gap: 12px; align-items: center; min-width: 200px; }
.ad-brand > span:last-child { display: flex; flex-direction: column; gap: 2px; }
.ad-brand-mark {
  width: 34px; height: 34px; border: 1px solid var(--ad-accent);
  color: var(--ad-accent-strong); border-radius: 6px;
  display: inline-flex; align-items: center; justify-content: center;
  font-family: var(--ad-font-serif); font-size: 18px;
}
.ad-brand-name { font-family: var(--ad-font-serif); font-size: var(--ad-text-lead); color: var(--ad-text-primary); line-height: 1.2; }
.ad-brand-sub { font-size: var(--ad-text-caption); color: var(--ad-text-muted); }
.ad-bar-meta { display: flex; flex-wrap: wrap; gap: var(--ad-space-md); }
.ad-bar-field { display: flex; flex-direction: column; gap: 2px; }
.ad-kicker { font-size: var(--ad-text-caption); color: var(--ad-text-muted); letter-spacing: 0.08em; }
.ad-bar-value { font-size: var(--ad-text-small); color: var(--ad-text-primary); }
.ad-bar-value.ad-mono { font-size: var(--ad-text-small); }
.ad-disclaimer { font-size: var(--ad-text-caption); color: var(--ad-text-muted); border-top: 1px solid var(--ad-border-hairline); padding-top: var(--ad-space-sm); margin-top: var(--ad-space-md); }

/* ---------- 工作区切换（Context Bar 内） ---------- */
#ad-workspaces .wrap, #ad-workspaces { gap: 2px; }
#ad-workspaces label {
  border: 1px solid transparent; border-radius: var(--ad-radius-control);
  padding: 6px 12px; color: var(--ad-text-secondary);
  font-size: var(--ad-text-small); background: transparent;
  transition: color var(--ad-motion), border-color var(--ad-motion), background var(--ad-motion);
}
#ad-workspaces label:hover { color: var(--ad-text-primary); border-color: var(--ad-border-hairline); }
#ad-workspaces label:has(input:checked),
#ad-workspaces label.selected {
  color: var(--ad-accent-strong); border-color: var(--ad-accent);
  background: var(--ad-bg-surface);
}
#ad-modes .wrap { flex-wrap: nowrap; }
#ad-modes label { font-size: var(--ad-text-caption); color: var(--ad-text-muted); padding: 2px 6px; }
#ad-modes label:has(input:checked), #ad-modes label.selected { color: var(--ad-accent-strong); }

/* ---------- 命令面板 ---------- */
#ad-command-input textarea, #ad-command-input input {
  background: var(--ad-bg-surface) !important; color: var(--ad-text-primary) !important;
  border: 1px solid var(--ad-border-hairline) !important; border-radius: var(--ad-radius-control) !important;
  font-family: var(--ad-font-sans) !important; font-size: var(--ad-text-small) !important;
}
#ad-command-input textarea::placeholder, #ad-command-input input::placeholder { color: var(--ad-text-muted) !important; }
.ad-command-result { border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-card); background: var(--ad-bg-surface); padding: 10px 14px; font-size: var(--ad-text-small); }
.ad-command-hit { display: flex; justify-content: space-between; gap: 12px; padding: 4px 0; border-bottom: 1px solid var(--ad-border-hairline); }
.ad-command-hit:last-child { border-bottom: 0; }
.ad-command-kind { color: var(--ad-text-muted); font-size: var(--ad-text-caption); }
/* 命令结果提示：整宽细条，命中前不占位（Gradio 会给空 HTML 块留卡片外壳，这里显式收掉）。 */
#advisor-shell .ad-command-hint { padding: 0; background: transparent; border: 0; box-shadow: none; }
#advisor-shell .ad-command-hint:empty { display: none; }
#advisor-shell .ad-command-hint .ad-command-result { padding: 8px 14px; }

/* ---------- 三栏 ---------- */
.ad-body { align-items: flex-start; gap: var(--ad-space-md); }
.ad-tree, .ad-rail {
  border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-card);
  background: var(--ad-bg-surface); padding: var(--ad-space-sm);
}
.ad-group-title { font-size: var(--ad-text-caption); color: var(--ad-text-muted); letter-spacing: 0.08em; margin: var(--ad-space-sm) 0 var(--ad-space-2xs); }
#advisor-shell .ad-tree button,
#advisor-shell .ad-tree-link button,
#advisor-shell button.ad-tree-link {
  width: 100%; justify-content: flex-start; text-align: left;
  background: transparent !important; border: 1px solid transparent !important;
  color: var(--ad-text-secondary) !important; box-shadow: none !important;
  font-size: var(--ad-text-small) !important; padding: 6px 8px !important;
  border-radius: var(--ad-radius-control) !important;
  min-height: 32px !important; height: auto !important;
}
#advisor-shell .ad-tree button:hover,
#advisor-shell .ad-tree-link button:hover,
#advisor-shell button.ad-tree-link:hover { color: var(--ad-accent-strong) !important; border-color: var(--ad-border-hairline) !important; }
.ad-rail-title { font-family: var(--ad-font-sans); font-size: var(--ad-text-lead); font-weight: 500; letter-spacing: -0.01em; margin-bottom: var(--ad-space-xs); }
.ad-rail-item { padding: 10px 0; border-bottom: 1px solid var(--ad-border-hairline); }
.ad-rail-item:last-child { border-bottom: 0; }
.ad-rail-label { font-size: var(--ad-text-caption); color: var(--ad-text-muted); }
.ad-rail-value { font-size: var(--ad-text-small); color: var(--ad-text-primary); }
.ad-tag { display: inline-block; border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-pill); padding: 1px 8px; font-size: var(--ad-text-caption); color: var(--ad-text-secondary); }
.ad-tag-accent { border-color: var(--ad-accent); color: var(--ad-accent-strong); }
.ad-tag-positive { border-color: var(--ad-positive); color: var(--ad-positive); }
.ad-tag-negative { border-color: var(--ad-negative); color: var(--ad-negative); }

/* ---------- 画布 ---------- */
.ad-canvas { min-width: 0; }
#advisor-shell .ad-workspace { display: none; }
#advisor-shell .ad-workspace.ad-workspace-on { display: flex; }
#advisor-shell [role="tablist"] { flex-wrap: wrap !important; overflow: visible !important; row-gap: 4px; }
#advisor-shell [role="tab"] { color: var(--ad-text-secondary) !important; font-size: var(--ad-text-small) !important; }
#advisor-shell [role="tab"][aria-selected="true"] { color: var(--ad-accent-strong) !important; }
#advisor-shell [role="tab"][aria-selected="true"]::after,
#advisor-shell .tab-nav button[aria-selected="true"] { background: var(--ad-accent) !important; border-color: var(--ad-accent) !important; }
#advisor-shell .tabs > .tab-nav, #advisor-shell .tab-nav { border-bottom-color: var(--ad-border-hairline) !important; }
.ad-page-head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--ad-space-md); margin: var(--ad-space-xs) 0 var(--ad-space-md); }
.ad-page-title { font-family: var(--ad-font-sans); font-size: var(--ad-text-h1); font-weight: 400; letter-spacing: -0.025em; line-height: var(--ad-leading-tight); color: var(--ad-text-primary); }
.ad-page-sub { font-size: var(--ad-text-body); color: var(--ad-text-secondary); line-height: var(--ad-leading-body); max-width: 68ch; margin-top: 6px; }
.ad-grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--ad-space-sm); }
.ad-grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--ad-space-sm); }
.ad-card { border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-card); background: var(--ad-bg-surface); padding: var(--ad-space-md); }
.ad-card-title { font-family: var(--ad-font-sans); font-size: var(--ad-text-lead); font-weight: 500; letter-spacing: -0.01em; color: var(--ad-text-primary); margin-bottom: var(--ad-space-2xs); }
.ad-card-note { font-size: var(--ad-text-body); line-height: var(--ad-leading-body); color: var(--ad-text-secondary); max-width: 72ch; }
.ad-mt { margin-top: var(--ad-space-md); }
.ad-metric { min-height: 118px; }
.ad-metric-label { font-size: var(--ad-text-caption); color: var(--ad-text-muted); }
.ad-metric-value { font-family: var(--ad-font-mono); font-size: var(--ad-text-h1); font-variant-numeric: tabular-nums; color: var(--ad-text-primary); line-height: 1.2; }
.ad-metric-caption { font-size: var(--ad-text-caption); color: var(--ad-text-muted); }
.ad-empty { border: 1px dashed var(--ad-border-hairline); border-radius: var(--ad-radius-card); padding: var(--ad-space-lg); text-align: center; color: var(--ad-text-muted); font-size: var(--ad-text-small); background: transparent; }
.ad-list { margin: 0; padding-left: 18px; }
.ad-list li { margin: 4px 0; }

/* ---------- Markdown / 工作区正文 ---------- */
.ad-workspace-md { max-width: 76ch; }
.ad-workspace-md h1, .ad-workspace-md h2 {
  font-family: var(--ad-font-sans); font-weight: 400; letter-spacing: -0.02em;
  font-size: var(--ad-text-h2); line-height: var(--ad-leading-tight);
  margin: 0 0 var(--ad-space-xs);
}
.ad-workspace-md h3 { font-size: var(--ad-text-h3); font-weight: 500; margin: var(--ad-space-md) 0 var(--ad-space-2xs); }
.ad-workspace-md h4 { font-size: var(--ad-text-lead); font-weight: 500; margin: var(--ad-space-sm) 0 var(--ad-space-2xs); }
.ad-workspace-md p, .ad-workspace-md li { font-size: var(--ad-text-body); line-height: var(--ad-leading-body); color: var(--ad-text-secondary); }
.ad-workspace-md ul, .ad-workspace-md ol { padding-left: 20px; }
.ad-workspace-md > section { margin-bottom: var(--ad-space-lg); }

/* ---------- Research 首屏 ---------- */
.ad-research-landing { border-top: 1px solid var(--ad-border-hairline); padding-top: var(--ad-space-md); margin-top: var(--ad-space-xs); }
.ad-research-landing-head { margin-bottom: var(--ad-space-md); }
.ad-research-landing-head p { max-width: 72ch; }
.ad-kicker { font-size: var(--ad-text-caption); color: var(--ad-text-muted); letter-spacing: 0.12em; text-transform: uppercase; }
.ad-section-title { font-family: var(--ad-font-sans); font-size: var(--ad-text-h3); font-weight: 500; letter-spacing: -0.01em; margin: 0 0 var(--ad-space-2xs); color: var(--ad-text-primary); }
.ad-research-boundary { font-size: var(--ad-text-small); color: var(--ad-text-muted); border-top: 1px solid var(--ad-border-hairline); padding-top: var(--ad-space-sm); margin-top: var(--ad-space-md); }
.ad-instrument-drawer {
  border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-card);
  background: var(--ad-bg-surface); padding: var(--ad-space-md) var(--ad-space-lg);
  margin: 0 0 var(--ad-space-lg);
}
.ad-drawer-head { display: flex; align-items: baseline; gap: var(--ad-space-sm); }
.ad-drawer-title { font-family: var(--ad-font-sans); font-size: var(--ad-text-h3); font-weight: 500; letter-spacing: -0.01em; color: var(--ad-text-primary); }
.ad-drawer-code { font-family: var(--ad-font-mono); font-size: var(--ad-text-small); color: var(--ad-text-muted); }
.ad-drawer-meta { font-size: var(--ad-text-small); color: var(--ad-text-muted); margin: var(--ad-space-2xs) 0 var(--ad-space-md); }
.ad-drawer-actions { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--ad-space-2xs); }
.ad-drawer-action {
  display: flex; flex-direction: column; gap: 2px; padding: 8px 10px;
  border: 1px solid transparent; border-radius: 6px; text-decoration: none;
}
.ad-drawer-action:hover { border-color: var(--ad-border-hairline); background: var(--ad-bg-elevated); }
.ad-drawer-action-label { font-size: var(--ad-text-small); font-weight: 500; color: var(--ad-text-primary); }
.ad-drawer-action-hint { font-size: var(--ad-text-caption); color: var(--ad-text-muted); line-height: 1.45; }
.ad-drawer-note { font-size: var(--ad-text-caption); color: var(--ad-text-muted); margin: var(--ad-space-sm) 0 0; }

/* ---------- 表格 / 表单 / 按钮 ---------- */
table { width: 100%; border-collapse: collapse; font-size: var(--ad-text-small); }
thead th { text-align: left; font-weight: 500; font-size: var(--ad-text-caption); color: var(--ad-text-muted); border-bottom: 1px solid var(--ad-border-hairline); padding: 8px 10px; }
tbody td { border-bottom: 1px solid var(--ad-border-hairline); padding: 8px 10px; color: var(--ad-text-secondary); }
/* 第 4 列是来源/日期/金额等短值；禁止断词，避免 demo 被拆成 dem o。 */
tbody td:nth-child(4) { white-space: nowrap; }
tbody tr:last-child td { border-bottom: 0; }
td.ad-num, th.ad-num { text-align: right; font-family: var(--ad-font-mono); font-variant-numeric: tabular-nums; }
input, textarea, select { border-radius: var(--ad-radius-control) !important; }
button.primary, .ad-primary {
  background: var(--ad-accent) !important; border: 1px solid var(--ad-accent) !important;
  color: var(--ad-bg-surface) !important; font-weight: 500 !important;
}
button.primary:hover { background: var(--ad-accent-strong) !important; border-color: var(--ad-accent-strong) !important; }
button.secondary { background: transparent !important; border: 1px solid var(--ad-border-hairline) !important; color: var(--ad-text-primary) !important; }

/* ---------- 底部 Artifact Tray ---------- */
#ad-artifact-tray { border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-card); background: var(--ad-bg-surface); margin-top: var(--ad-space-md); }
#ad-artifact-tray .label-wrap { font-family: var(--ad-font-serif); color: var(--ad-text-primary); }
.ad-tray-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: var(--ad-space-sm); }
.ad-tray-item { border-top: 1px solid var(--ad-border-hairline); padding-top: var(--ad-space-xs); }
.ad-tray-item .ad-kicker { letter-spacing: 0.06em; }

/* ---------- Plotly 图表主题桥接（仅研究区 .ad-chart） ----------
   研究区图表由服务端按「当前主题」生成：advisor_js 把 Gradio 的 .dark 类
   同步到隐藏的 #ad-theme-probe，single()/p_charts() 据此选择 Light/Dark token，
   数据色（K 线/成交量/均线/热力图）随之切换，而不是只改壳层。
   下面这层只接管研究区图表的背景/文字/网格/悬停框/工具栏（CSS 变量跟随
   Gradio 主题），选择器一律带 .ad-chart 前缀，避免改写其它区域仍按各自
   template 渲染的 Plotly 图。 */
.ad-chart .js-plotly-plot .plotly .bg,
.ad-chart .js-plotly-plot .plotly .plotbg { fill: var(--ad-bg-surface) !important; }
.ad-chart .js-plotly-plot .plotly .gtitle { fill: var(--ad-text-primary) !important; }
.ad-chart .js-plotly-plot .plotly .xtitle,
.ad-chart .js-plotly-plot .plotly .ytitle { fill: var(--ad-text-muted) !important; }
.ad-chart .js-plotly-plot .plotly .xtick text,
.ad-chart .js-plotly-plot .plotly .ytick text,
.ad-chart .js-plotly-plot .plotly .colorbar .ytick text { fill: var(--ad-text-muted) !important; }
.ad-chart .js-plotly-plot .plotly .legendtext { fill: var(--ad-text-secondary) !important; }
/* 热力图格底已降到 0.55 透明度（p_charts），Light/Dark 下 text.primary 对端点
   合成色的对比度 ≥4.5:1；这条规则让格内数字跟随主题而不是钉死某一色。 */
.ad-chart .js-plotly-plot .plotly .heatmaplayer text { fill: var(--ad-text-primary) !important; }
.ad-chart .js-plotly-plot .plotly .gridlayer .grid,
.ad-chart .js-plotly-plot .plotly .zerolinelayer .zeroline,
.ad-chart .js-plotly-plot .plotly .axis .domain,
.ad-chart .js-plotly-plot .plotly .axis .tick line { stroke: var(--ad-border-hairline) !important; }
.ad-chart .js-plotly-plot .plotly .hoverlayer .hovertext path {
  fill: var(--ad-bg-elevated) !important;
  stroke: var(--ad-border-hairline) !important;
}
.ad-chart .js-plotly-plot .plotly .hoverlayer .hovertext text { fill: var(--ad-text-primary) !important; }
.ad-chart .js-plotly-plot .plotly .rangeslider-bg {
  fill: var(--ad-bg-surface) !important;
  stroke: var(--ad-border-hairline) !important;
}
.ad-chart .js-plotly-plot .plotly .rangeslider-mask-min,
.ad-chart .js-plotly-plot .plotly .rangeslider-mask-max { fill: var(--ad-bg-surface) !important; opacity: 0.35 !important; }
.ad-chart .js-plotly-plot .plotly .modebar-btn path { fill: var(--ad-text-muted) !important; }
/* 主题探针：隐藏的输入组件，只负责把 Gradio 的 .dark 类带进回调参数。 */
.ad-theme-probe { display: none !important; }
/* 主题切换提示：已渲染图表不会自动重绘，syncTheme 给容器加 .ad-chart-stale，
   用户重跑体检/统计图表后移除（评审 iss-mxgbe8su；ADR-020 §2.5）。 */
.ad-chart { position: relative; }
.ad-chart.ad-chart-stale::after {
  content: "主题已切换，请重新运行图表";
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 6;
  padding: 2px 8px;
  border: 1px solid var(--ad-border-hairline);
  border-radius: 6px;
  background: var(--ad-bg-elevated);
  color: var(--ad-text-secondary);
  font-size: 12px;
  pointer-events: none;
}

/* ---------- 响应式：桌面优先 1440，最小 1280 ---------- */
@media (max-width: 1280px) {
  .ad-grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .ad-tray-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 900px) {
  .ad-grid-3, .ad-grid-2, .ad-tray-grid { grid-template-columns: 1fr; }
}
@media (max-width: 720px) {
  /* 移动端把 9 项上下文树让给正文；工作区/模式单选仍可切换。 */
  .ad-tree { display: none !important; }
}

/* ---------- 动效与减少动效 ---------- */
* { scroll-behavior: smooth; }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation: none !important; transition: none !important; }
}

/* ---------- 打印/PDF 固定 Light ---------- */
@media print {
  :root, .dark, [data-theme="dark"] { --ad-bg-canvas: #F4F0E8; --ad-bg-surface: #FBF8F2; --ad-bg-elevated: #FFFFFF;
    --ad-text-primary: #1A1A1A; --ad-text-secondary: #5C5850; --ad-text-muted: #6B665C; --ad-border-hairline: #DDD5C8;
    --ad-accent: #8A6A3B; --ad-accent-strong: #6F532D; }
  #ad-command-input, #ad-workspaces, #ad-modes { display: none !important; }
}
"""


def advisor_css() -> str:
    """完整样式表：Light/Dark token + 组件基线。"""
    return "\n".join(
        [
            css_variables("light"),
            css_variables("dark"),
            _dark_media_block(),
            _scale_variables(),
            _COMPONENT_CSS.strip(),
            "",
        ]
    )


def advisor_theme():  # type: ignore[no-untyped-def]
    """Gradio 侧的最小主题：字体、主色与圆角基线；颜色细节交给 CSS 变量。"""
    import gradio as gr

    return gr.themes.Base(
        primary_hue=gr.themes.colors.amber,
        neutral_hue=gr.themes.colors.stone,
        radius_size=gr.themes.sizes.radius_sm,
        font=[FONT_SANS],
        font_mono=[FONT_MONO],
    ).set(
        body_background_fill=TOKENS["light"]["bg.canvas"],
        body_text_color=TOKENS["light"]["text.primary"],
        background_fill_primary=TOKENS["light"]["bg.canvas"],
        background_fill_secondary=TOKENS["light"]["bg.surface"],
        border_color_primary=TOKENS["light"]["border.hairline"],
        button_primary_background_fill=TOKENS["light"]["accent"],
        button_primary_background_fill_hover=TOKENS["light"]["accent.strong"],
        button_primary_text_color=TOKENS["light"]["bg.elevated"],
        button_secondary_background_fill="transparent",
        button_secondary_text_color=TOKENS["light"]["text.primary"],
        button_secondary_border_color=TOKENS["light"]["border.hairline"],
    )


def plotly_layout(theme: str = "light") -> dict[str, object]:
    """图表统一布局：透明底、hairline 网格、低饱和色序，不用 Plotly 默认蓝。"""
    tokens = TOKENS[theme]
    return {
        "template": "none",
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "rgba(0,0,0,0)",
        "font": {
            "family": FONT_SANS,
            "size": FONT_SIZES["small"],
            "color": tokens["text.secondary"],
        },
        "title": {"font": {"family": FONT_SERIF, "size": FONT_SIZES["h3"], "color": tokens["text.primary"]}},
        "colorway": [
            tokens["accent"],
            tokens["info"],
            tokens["positive"],
            tokens["negative"],
            tokens["warning"],
            tokens["text.muted"],
        ],
        "xaxis": {
            "gridcolor": tokens["border.hairline"],
            "zerolinecolor": tokens["border.hairline"],
            "linecolor": tokens["border.hairline"],
            "tickfont": {"color": tokens["text.muted"], "size": FONT_SIZES["caption"]},
        },
        "yaxis": {
            "gridcolor": tokens["border.hairline"],
            "zerolinecolor": tokens["border.hairline"],
            "linecolor": tokens["border.hairline"],
            "tickfont": {"color": tokens["text.muted"], "size": FONT_SIZES["caption"]},
        },
        "legend": {"font": {"color": tokens["text.secondary"]}, "bgcolor": "rgba(0,0,0,0)"},
        "hoverlabel": {
            "bgcolor": tokens["bg.elevated"],
            "bordercolor": tokens["border.hairline"],
            "font": {"color": tokens["text.primary"], "family": FONT_SANS},
        },
        "margin": {"l": 48, "r": 24, "t": 48, "b": 40},
    }


def plotly_colorway(theme: str = "light") -> tuple[str, ...]:
    """供已有图表逐步迁移时读取，避免新图再写死蓝色。"""
    layout = plotly_layout(theme)
    colorway = layout["colorway"]
    assert isinstance(colorway, list)
    return tuple(colorway)


__all__ = [
    "DIRECTION_MARKS",
    "FONT_MONO",
    "FONT_SANS",
    "FONT_SERIF",
    "FONT_SIZES",
    "FORBIDDEN_HINTS",
    "LINE_HEIGHTS",
    "MOTION",
    "RADII",
    "SPACING",
    "THEMES",
    "TOKENS",
    "advisor_css",
    "advisor_theme",
    "contrast_ratio",
    "css_var",
    "css_variables",
    "plotly_colorway",
    "plotly_layout",
    "relative_luminance",
    "rgba",
    "token",
    "validate_tokens",
]
