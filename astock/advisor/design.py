"""Advisor UI 2.0「校准台」token：冷矿物纸 / 石墨墨 / 铜绿 / 封泥红。

2026-12-11 按 ``docs/advisor_ui_2_0_spec.md`` v2.0 换锚：暖纸 + 全局衬线 +
金色被判定为 AI 默认特征，改为冷矿物纸 + grotesk 标题 + 铜绿/封泥红；衬线只
保留给报告印张与图录版式，数字仍用 IBM Plex Mono。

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
        "bg.canvas": "#E9E7DF",
        "bg.surface": "#F3F1EA",
        "bg.elevated": "#FBFAF5",
        "text.primary": "#15181A",
        "text.secondary": "#565B58",
        "text.muted": "#64695F",
        "border.hairline": "#CFCDC2",
        "accent": "#2E6A5E",
        "accent.strong": "#245449",
        "positive": "#2F6B4F",
        "negative": "#B23A2E",
        "warning": "#8A6A2F",
        "info": "#565B58",
    },
    "dark": {
        "bg.canvas": "#0F1213",
        "bg.surface": "#171B1C",
        "bg.elevated": "#1D2223",
        "text.primary": "#E7E3D7",
        "text.secondary": "#A9AEA6",
        "text.muted": "#8B918A",
        "border.hairline": "#2B3031",
        "accent": "#7FB3A4",
        "accent.strong": "#A6CDBF",
        "positive": "#5FAF87",
        "negative": "#D9695A",
        "warning": "#D6A45B",
        "info": "#A9AEA6",
    },
}

THEMES: Final[tuple[str, ...]] = ("light", "dark")

#: UI 2.0：全局标题用 grotesk（Instrument Sans），衬线只给报告印张/图录版式。
FONT_DISPLAY: Final[str] = (
    '"Instrument Sans", "Source Han Sans SC", "Noto Sans SC", "PingFang SC", '
    '"Microsoft YaHei", "Helvetica Neue", Arial, sans-serif'
)
FONT_SERIF: Final[str] = (
    '"Instrument Serif", "Source Han Serif SC", "Noto Serif SC", "Songti SC", "STSong", "SimSun", serif'
)
FONT_SANS: Final[str] = (
    '"Instrument Sans", "Source Han Sans SC", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", '
    '"Helvetica Neue", Arial, sans-serif'
)
FONT_MONO: Final[str] = (
    '"IBM Plex Mono", "JetBrains Mono", "Cascadia Mono", "Consolas", monospace'
)

#: 字号阶梯：账簿 14/1.72、页面标题 40–44、图录标题 40–56；中文不小于 12。
FONT_SIZES: Final[dict[str, int]] = {
    "caption": 12,
    "small": 13,
    "body": 14,
    "lead": 16,
    "h3": 18,
    "h2": 20,
    "h1": 40,
    "display": 48,
}

#: 行高：标题 1.05，正文 1.72，长文 1.75。
LINE_HEIGHTS: Final[dict[str, float]] = {
    "tight": 1.05,
    "body": 1.72,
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

#: 结构面 0 圆角、控件 2px、状态点 999；UI 2.0 §4.4。
RADII: Final[dict[str, int]] = {"card": 0, "control": 2, "pill": 999}

MOTION: Final[dict[str, str]] = {"duration": "200ms", "easing": "cubic-bezier(0.2, 0, 0, 1)"}

#: 涨跌符号：色盲用户不依赖红绿（ADR-020 §2.5）。
DIRECTION_MARKS: Final[dict[str, str]] = {"up": "▲", "down": "▼", "flat": "◆"}

#: 旧蓝白工具的特征色/写法；shell 与 app.py 命中即视为回退。
#: 2026-12-10：玻璃拟态/Bento 是 ADR-020 的新基线，``backdrop-filter`` 与
#: 低对比渐变不再属于“旧工具特征”，只保留蓝白主色。
FORBIDDEN_HINTS: Final[tuple[str, ...]] = (
    "#3b82f6",
    "#2563eb",
    "#1d4ed8",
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
        # Gradio 6 把 .dark 挂在 <body>；:root:has(body.dark) 让 <html> 也拿到
        # 深色 token，避免 overscroll/画布边缘露出浅色（2026-12-10 截图走查）。
        selector = ':root:has(body.dark), .dark, [data-theme="dark"]'
    else:
        raise KeyError(f"未知主题：{theme}")
    lines = [f"{selector} {{"]
    for name, value in TOKENS[theme].items():
        lines.append(f"  {css_var(name)}: {value};")
    lines.extend(
        [
            f"  --ad-font-display: {FONT_DISPLAY};",
            f"  --ad-font-serif: {FONT_SERIF};",
            f"  --ad-font-sans: {FONT_SANS};",
            f"  --ad-font-mono: {FONT_MONO};",
            "  --ad-paper: var(--ad-bg-canvas);",
            "  --ad-surface: var(--ad-bg-surface);",
            "  --ad-ink: var(--ad-text-primary);",
            "  --ad-ink-2: var(--ad-text-secondary);",
            "  --ad-ink-3: var(--ad-text-muted);",
            "  --ad-rule: var(--ad-border-hairline);",
            "  --ad-verdigris: var(--ad-accent);",
            "  --ad-seal: var(--ad-negative);",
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
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  padding: 0 !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
}
.ad-tree .ad-rail-title, .ad-tree .ad-group-title { padding-left: 8px; }
#advisor-shell .ad-tree button,
#advisor-shell .ad-tree-link button,
#advisor-shell button.ad-tree-link {
  width: 100%; justify-content: flex-start; text-align: left;
  background: color-mix(in srgb, var(--ad-bg-elevated) 58%, transparent) !important;
  border: 1px solid var(--ad-hairline-soft) !important;
  color: var(--ad-text-secondary) !important;
  box-shadow: none !important;
  font-size: var(--ad-text-small) !important; padding: 7px 10px !important;
  border-radius: 10px !important;
  min-height: 34px !important; height: auto !important;
  margin-bottom: 5px;
  -webkit-backdrop-filter: blur(14px) saturate(1.06);
  backdrop-filter: blur(14px) saturate(1.06);
  transition: transform .18s ease, border-color .18s ease, background .18s ease;
}
#advisor-shell .ad-tree button:hover,
#advisor-shell .ad-tree-link button:hover,
#advisor-shell button.ad-tree-link:hover {
  color: var(--ad-accent-strong) !important;
  border-color: color-mix(in srgb, var(--ad-accent) 45%, var(--ad-hairline-soft)) !important;
  transform: translateX(3px);
}
.ad-rail-title { margin: 0 0 4px; padding: 0 4px; }
.ad-rail > .ad-rail-label { padding: 0 4px; margin-bottom: 10px; }
.ad-rail-item {
  padding: 11px 13px;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 12px;
  background: color-mix(in srgb, var(--ad-bg-elevated) 66%, transparent);
  -webkit-backdrop-filter: blur(16px) saturate(1.06);
  backdrop-filter: blur(16px) saturate(1.06);
  margin-bottom: 8px;
}
.ad-rail-item:last-child { border-bottom: 1px solid var(--ad-hairline-soft); }
.ad-tree-foot {
  margin-top: auto;
  padding: 14px;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 14px;
  background: color-mix(in srgb, var(--ad-bg-elevated) 62%, transparent);
  -webkit-backdrop-filter: blur(18px) saturate(1.08);
  backdrop-filter: blur(18px) saturate(1.08);
}
.ad-tree-foot-name { font-family: var(--ad-font-serif); font-size: 17px; color: var(--ad-text-primary); margin: 4px 0 4px; }
.ad-tree-foot-meta { font-size: 11px; line-height: 1.5; color: var(--ad-text-muted); }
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
.ad-tag { display: inline-block; border: 1px solid var(--ad-border-hairline); border-radius: var(--ad-radius-pill); padding: 1px 8px; font-size: var(--ad-text-caption); color: var(--ad-text-secondary); white-space: nowrap; }
.ad-tag-accent { border-color: var(--ad-accent); color: var(--ad-accent-strong); }
.ad-tag-positive { border-color: var(--ad-positive); color: var(--ad-positive); }
.ad-tag-negative { border-color: var(--ad-negative); color: var(--ad-negative); }

/* ---------- 画布 ---------- */
.ad-canvas { min-width: 0; }
#advisor-shell .ad-workspace { display: none; }
#advisor-shell .ad-workspace.ad-workspace-on { display: flex; }
/* 旧 Tab 不再铺成墙：收成一行可横向滚动的工具索引，仍可点、仍保留全部挂载。 */
#advisor-shell [role="tablist"] {
  flex-wrap: nowrap !important;
  overflow-x: auto !important;
  overflow-y: hidden !important;
  row-gap: 0 !important;
  padding-bottom: 2px !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  scrollbar-width: thin;
}
#advisor-shell [role="tab"] {
  flex: 0 0 auto !important;
  color: var(--ad-text-secondary) !important;
  font-size: 12px !important;
  padding: 8px 10px !important;
  border: 0 !important;
  background: transparent !important;
}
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


_BENTO_CSS: Final[str] = """
/* =====================================================================
   2026-12-10 Bento / Glass Shell
   - 视口锁高，正文只在 canvas 内滚动；树/证据栏 sticky。
   - Bento 卡片由 advisor_js 按 Markdown 的 h2/h3 分组包装。
   - 玻璃只做层次，不用高饱和蓝；背景光斑随滚动产生轻微视差。
   ===================================================================== */
:root {
  --ad-glass: color-mix(in srgb, var(--ad-bg-surface) 72%, transparent);
  --ad-glass-strong: color-mix(in srgb, var(--ad-bg-elevated) 84%, transparent);
  --ad-hairline-soft: color-mix(in srgb, var(--ad-border-hairline) 68%, transparent);
  --ad-shadow-soft: 0 22px 60px rgba(26, 26, 26, 0.07), 0 2px 8px rgba(26, 26, 26, 0.04);
  --ad-glow-gold: color-mix(in srgb, var(--ad-accent) 16%, transparent);
}
.dark, [data-theme="dark"] {
  --ad-shadow-soft: 0 24px 70px rgba(0, 0, 0, 0.38), 0 2px 8px rgba(0, 0, 0, 0.22);
  --ad-glow-gold: color-mix(in srgb, var(--ad-accent) 22%, transparent);
}
body:has(#advisor-shell) { overflow: hidden !important; }
body:has(#advisor-shell) .gradio-container {
  max-width: none !important;
  height: 100vh !important;
  padding: 0 22px !important;
  overflow: hidden !important;
}
#advisor-shell {
  position: relative;
  height: 100vh;
  min-height: 640px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 10px 0 8px;
  overflow: hidden;
}
#advisor-shell::before {
  content: "";
  position: fixed;
  inset: -18% -10% auto -10%;
  height: 72vh;
  pointer-events: none;
  z-index: 0;
  background:
    radial-gradient(42% 56% at 14% 18%, var(--ad-glow-gold), transparent 68%),
    radial-gradient(36% 44% at 84% 8%, color-mix(in srgb, var(--ad-info) 10%, transparent), transparent 70%),
    radial-gradient(46% 52% at 58% 88%, color-mix(in srgb, var(--ad-bg-elevated) 60%, transparent), transparent 72%);
  filter: blur(28px);
  opacity: .9;
  transform: translate3d(0, var(--ad-parallax, 0px), 0);
  animation: ad-breathe 18s ease-in-out infinite alternate;
}
#advisor-shell > * { position: relative; z-index: 1; }
@keyframes ad-breathe {
  from { opacity: .72; transform: translate3d(0, 0, 0) scale(1); }
  to { opacity: 1; transform: translate3d(0, 14px, 0) scale(1.025); }
}
.ad-context-bar {
  position: sticky;
  top: 0;
  z-index: 60;
  flex: 0 0 auto;
  align-items: center;
  gap: 14px;
  margin: 2px 0 0;
  padding: 10px 16px;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 16px;
  background: var(--ad-glass);
  -webkit-backdrop-filter: blur(26px) saturate(1.18);
  backdrop-filter: blur(26px) saturate(1.18);
  box-shadow: var(--ad-shadow-soft);
}
.ad-brand-mark {
  width: 38px; height: 38px; border-radius: 12px;
  background: linear-gradient(145deg, var(--ad-bg-elevated), color-mix(in srgb, var(--ad-accent) 12%, var(--ad-bg-surface)));
  box-shadow: inset 0 1px 0 color-mix(in srgb, #fff 72%, transparent);
}
#ad-command-input input, #ad-command-input textarea {
  min-height: 38px;
  background: color-mix(in srgb, var(--ad-bg-elevated) 62%, transparent) !important;
  -webkit-backdrop-filter: blur(18px);
  backdrop-filter: blur(18px);
}
#ad-command-input:focus-within {
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ad-accent) 18%, transparent);
  border-radius: 12px;
}
.ad-body {
  flex: 1 1 auto;
  min-height: 0;
  height: calc(100vh - 176px);
  align-items: stretch;
  gap: 16px;
}
.ad-tree, .ad-rail {
  position: sticky;
  top: 0;
  align-self: stretch;
  max-height: 100%;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 16px;
  background: var(--ad-glass);
  -webkit-backdrop-filter: blur(22px) saturate(1.12);
  backdrop-filter: blur(22px) saturate(1.12);
  box-shadow: var(--ad-shadow-soft);
  padding: 16px 14px;
}
.ad-canvas {
  position: relative;
  display: block;
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  padding: 2px 18px 64px;
  border-radius: 16px;
}
.ad-canvas::-webkit-scrollbar { width: 10px; }
.ad-canvas::-webkit-scrollbar-thumb {
  background: color-mix(in srgb, var(--ad-text-muted) 32%, transparent);
  border-radius: 999px;
  border: 3px solid transparent;
  background-clip: padding-box;
}
.ad-canvas::-webkit-scrollbar-track { background: transparent; }
.ad-scroll-progress {
  position: sticky;
  top: 0;
  z-index: 20;
  height: 2px;
  margin: -2px 0 14px;
  background: transparent;
  pointer-events: none;
}
.ad-scroll-progress > i {
  display: block;
  width: 0;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--ad-accent), color-mix(in srgb, var(--ad-accent) 22%, transparent));
  transition: width .08s linear;
}
.ad-canvas.is-scrolling .ad-workspace-md { filter: saturate(1.03); }
#advisor-shell .ad-workspace.ad-workspace-on { display: flex; flex-direction: column; width: 100%; min-height: 100%; }
.ad-page-head { margin-top: 6px; }
.ad-page-title { font-size: clamp(30px, 2.3vw, 34px); }
.ad-page-sub { max-width: 74ch; }

/* Bento：Markdown 的 h2/h3 分组由 JS 包成 section.ad-bento-card。 */
.ad-workspace-md { max-width: none; width: 100%; }
.ad-bento, .ad-workspace-md.ad-bento {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 14px;
  align-items: start;
}
.ad-bento-card {
  grid-column: span 6;
  min-width: 0;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 14px;
  background: var(--ad-glass);
  -webkit-backdrop-filter: blur(18px) saturate(1.08);
  backdrop-filter: blur(18px) saturate(1.08);
  box-shadow: var(--ad-shadow-soft);
  padding: 16px 18px 14px;
  transition: transform .22s ease, box-shadow .22s ease, border-color .22s ease;
}
.ad-bento-card[data-span="12"] { grid-column: span 12; }
.ad-bento-card[data-span="4"] { grid-column: span 4; }
.ad-bento-card[data-span="8"] { grid-column: span 8; }
.ad-bento-card:hover { transform: translateY(-2px); border-color: color-mix(in srgb, var(--ad-accent) 38%, var(--ad-hairline-soft)); }
.ad-bento-card > :first-child { margin-top: 0 !important; }
.ad-bento-card > h2, .ad-bento-card > h3 {
  font-size: var(--ad-text-h3) !important;
  font-weight: 500 !important;
  letter-spacing: -0.015em;
  margin-bottom: 8px !important;
}
.ad-bento-card > p, .ad-bento-card > ul, .ad-bento-card > ol { margin-top: 6px !important; }
.ad-bento-card table { margin-top: 8px; width: 100%; table-layout: fixed; }
.ad-bento-card table th, .ad-bento-card table td { word-break: break-word; }
/* 顶栏压成一条：品牌 / 工作区 / 模式 / 命令，不再折成四行。 */
.ad-context-bar {
  flex-wrap: nowrap !important;
  align-items: center !important;
  gap: 12px !important;
  padding: 10px 14px !important;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 16px;
  background: var(--ad-glass-strong);
  -webkit-backdrop-filter: blur(26px) saturate(1.14);
  backdrop-filter: blur(26px) saturate(1.14);
  box-shadow: var(--ad-shadow-soft);
}
.ad-context-bar > div { min-width: 0 !important; }
.ad-context-bar > div:first-child { flex: 0 0 360px !important; display: flex !important; flex-direction: row !important; align-items: center !important; gap: 14px !important; }
.ad-brand { min-width: 148px !important; gap: 8px !important; }
.ad-brand-mark { width: 30px !important; height: 30px !important; font-size: 16px !important; }
.ad-brand-sub { display: none !important; }
.ad-bar-meta { flex-wrap: nowrap !important; gap: 14px !important; }
.ad-bar-field { min-width: auto !important; }
#ad-workspaces { flex: 1 1 500px !important; min-width: 0 !important; overflow: visible !important; }
#ad-workspaces .wrap { flex-wrap: nowrap !important; gap: 0 !important; overflow: visible !important; }
#ad-workspaces label { padding: 4px 7px !important; font-size: 12px !important; white-space: nowrap; }
#ad-modes { display: none !important; }
.ad-bar-meta .ad-bar-field:nth-child(n+4) { display: none !important; }
#ad-command-input { flex: 1 1 190px !important; min-width: 150px !important; }
.ad-brand-name { font-size: 16px !important; }
.ad-brand-sub { font-size: 11px !important; }
.ad-bar-meta { gap: 12px !important; }
.ad-bar-value { font-size: 12px !important; }
.ad-bento-card--hero {
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--ad-bg-elevated) 90%, transparent), var(--ad-glass-strong)),
    var(--ad-glass-strong);
}
/* KPI：Today 一屏概览不铺大表，改成 5 个可扫读的玻璃指标卡。 */
.ad-kpi-row {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}
.ad-kpi {
  min-width: 0;
  border: 1px solid var(--ad-hairline-soft);
  border-radius: 12px;
  padding: 12px 13px 11px;
  background: color-mix(in srgb, var(--ad-bg-elevated) 72%, transparent);
  -webkit-backdrop-filter: blur(14px) saturate(1.06);
  backdrop-filter: blur(14px) saturate(1.06);
}
.ad-kpi-label { font-size: var(--ad-text-caption); color: var(--ad-text-muted); letter-spacing: .04em; }
.ad-kpi-value { font-family: var(--ad-font-mono); font-size: clamp(15px, 1.1vw, 18px); line-height: 1.2; letter-spacing: -0.03em; color: var(--ad-text-primary); margin: 7px 0 4px; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ad-kpi-meta { font-family: var(--ad-font-mono); font-size: 11px; color: var(--ad-text-muted); }
.ad-kpi-note { font-size: 12px; line-height: 1.4; color: var(--ad-text-secondary); margin-top: 6px; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.ad-kpi--warning { border-color: color-mix(in srgb, var(--ad-warning) 42%, var(--ad-hairline-soft)); }
.ad-kpi--risk .ad-kpi-value {
  font-family: var(--ad-font-sans); font-size: 13px; line-height: 1.45;
  letter-spacing: 0; white-space: normal; overflow: visible;
}
@media (max-width: 1100px) { .ad-kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); } }

/* 顶栏/树/按钮：更克制的 hover 与焦点，不再“铺一排默认按钮”。 */
#ad-workspaces label {
  border-radius: 999px !important;
  padding: 5px 11px !important;
  letter-spacing: .01em;
}
#ad-workspaces label:has(input:checked) {
  background: linear-gradient(145deg, var(--ad-bg-elevated), color-mix(in srgb, var(--ad-accent) 12%, var(--ad-bg-surface))) !important;
  box-shadow: 0 4px 14px color-mix(in srgb, var(--ad-accent) 14%, transparent);
}
#advisor-shell button {
  transition: transform .18s ease, background .18s ease, border-color .18s ease, box-shadow .18s ease;
}
#advisor-shell button:hover { transform: translateY(-1px); }
#advisor-shell button.primary, #advisor-shell .ad-primary {
  background: linear-gradient(145deg, var(--ad-accent), var(--ad-accent-strong)) !important;
  box-shadow: 0 8px 22px color-mix(in srgb, var(--ad-accent) 24%, transparent);
}
.ad-tree-link button, button.ad-tree-link { border-radius: 10px !important; }
.ad-tree-link button:hover, button.ad-tree-link:hover {
  background: color-mix(in srgb, var(--ad-bg-elevated) 52%, transparent) !important;
}
.ad-rail-item { padding: 9px 0; }
.ad-tag { border-radius: 999px; }
.ad-instrument-drawer {
  background: var(--ad-glass-strong);
  -webkit-backdrop-filter: blur(18px) saturate(1.08);
  backdrop-filter: blur(18px) saturate(1.08);
  border-color: var(--ad-hairline-soft);
  box-shadow: var(--ad-shadow-soft);
}
.ad-drawer-action { border-radius: 10px; }
.ad-drawer-action:hover {
  transform: translateY(-1px);
  background: color-mix(in srgb, var(--ad-bg-elevated) 58%, transparent);
}
#ad-artifact-tray {
  flex: 0 0 auto;
  border-color: var(--ad-hairline-soft);
  background: var(--ad-glass);
  -webkit-backdrop-filter: blur(20px);
  backdrop-filter: blur(20px);
  box-shadow: var(--ad-shadow-soft);
}
.ad-disclaimer { flex: 0 0 auto; padding-top: 6px; margin-top: 2px; }
#advisor-shell .ad-disclaimer {
  flex: 0 0 auto !important;
  margin: 0 !important;
  padding: 4px 0 0 !important;
  border-top: 0 !important;
  font-size: 10.5px !important;
  line-height: 1.5 !important;
}

@media (max-width: 1280px) {
  .ad-body { height: calc(100vh - 184px); gap: 12px; }
  .ad-bento-card { grid-column: span 12; }
}
@media (max-width: 980px) {
  body:has(#advisor-shell) { overflow: auto !important; }
  #advisor-shell { height: auto; min-height: 100vh; overflow: visible; }
  .ad-body { height: auto; flex-direction: column; }
  .ad-tree, .ad-rail { position: relative; max-height: none; }
  .ad-canvas { overflow: visible; height: auto; }
}
@media (prefers-reduced-motion: reduce) {
  #advisor-shell::before { animation: none !important; }
  .ad-bento-card, #advisor-shell button { transition: none !important; }
}
"""


_FOLIO_CSS: Final[str] = """
/* ==========================================================================
   Folio：私人办公室案卷。推翻「顶栏 Tab + 三张玻璃卡」的工具逻辑：
   左侧是案卷目录，中间是连续文档，右侧是页边证据，底部是作品抽屉。
   颜色仍是暖米白 / 深墨 / 低饱和金；不用卡片堆叠，不靠玻璃反光。
   ========================================================================== */
#advisor-shell { padding: 12px 22px 0 !important; background: var(--ad-bg-canvas) !important; }
#advisor-shell::before {
  opacity: .55 !important;
  background:
    radial-gradient(70% 50% at 88% 0%, color-mix(in srgb, var(--ad-accent) 7%, transparent), transparent 70%),
    radial-gradient(50% 40% at 0% 100%, color-mix(in srgb, var(--ad-info) 4%, transparent), transparent 70%) !important;
  filter: none !important;
}
.ad-context-bar {
  position: relative !important;
  z-index: 2 !important;
  display: flex !important;
  align-items: flex-end !important;
  gap: 20px !important;
  padding: 0 0 10px !important;
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
}
#advisor-shell .ad-context-bar,
#advisor-shell .ad-context-bar.block,
#advisor-shell .ad-context-bar > .block,
#advisor-shell .ad-context-bar > div {
  background: transparent !important;
  border: 0 !important;
  border-radius: 0 !important;
  box-shadow: none !important;
}
/* 目录已经承担一级导航；顶栏不再铺一排工作区按钮。 */
#ad-workspaces, #ad-modes {
  position: absolute !important;
  left: -10000px !important;
  width: 1px !important;
  height: 1px !important;
  overflow: hidden !important;
  opacity: 0 !important;
}
.ad-brand { min-width: 0 !important; gap: 10px !important; }
.ad-brand-mark {
  width: 30px !important; height: 30px !important;
  border: 1px solid var(--ad-accent) !important;
  border-radius: 1px !important;
  background: transparent !important;
  box-shadow: none !important;
  font-family: var(--ad-font-serif) !important;
  font-size: 17px !important;
}
.ad-brand-name { font-family: var(--ad-font-serif) !important; font-size: 21px !important; letter-spacing: -.02em; }
.ad-brand-sub { font-size: 11px !important; letter-spacing: .04em; }
.ad-bar-meta { flex: 1 1 auto !important; gap: 20px !important; flex-wrap: wrap !important; }
.ad-bar-field { padding-right: 18px; border-right: 1px solid var(--ad-border-hairline); }
.ad-bar-field:last-child { border-right: 0; padding-right: 0; }
/* 页眉小标用中文，不做全大写英文装饰（ADR-020 §2.2 / frontend-design）。 */
.ad-bar-field .ad-kicker {
  font-size: 11px !important;
  letter-spacing: .02em !important;
  text-transform: none !important;
  color: var(--ad-text-muted) !important;
}
.ad-bar-value { font-size: 13px !important; font-family: var(--ad-font-sans) !important; }
#ad-command-input { flex: 0 1 260px !important; min-width: 190px !important; margin-left: auto !important; }
#ad-command-input input, #ad-command-input textarea {
  min-height: 30px !important;
  padding: 3px 0 !important;
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  font-size: 12px !important;
}
#ad-command-input input:focus, #ad-command-input textarea:focus {
  border-bottom-color: var(--ad-accent) !important;
  box-shadow: none !important;
}
.ad-command-hint { display: none !important; }
.ad-body {
  display: grid !important;
  flex: 1 1 auto !important;
  grid-template-columns: 164px minmax(0, 1fr) 216px !important;
  gap: 0 !important;
  height: auto !important;
  flex: 1 1 auto !important;
  min-height: 0 !important;
  border-top: 0 !important;
}
.ad-tree, .ad-rail {
  position: relative !important;
  top: auto !important;
  align-self: stretch !important;
  max-height: none !important;
  overflow-y: auto !important;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
  flex-wrap: nowrap !important;
}
.ad-tree {
  padding: 18px 12px 12px 0 !important;
  border-right: 1px solid var(--ad-border-hairline) !important;
  overflow-x: hidden !important;
  overflow-y: auto !important;
}
.ad-rail { padding: 18px 0 12px 18px !important; border-left: 1px solid var(--ad-border-hairline) !important; }
/* 页边证据是一列账目，不是第二排小卡：无底色、无圆角，只用 hairline 分行。 */
.ad-rail .ad-rail-item {
  padding: 12px 0 13px !important;
  margin: 0 !important;
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
}
.ad-rail .ad-rail-item:last-child { border-bottom: 0 !important; }
.ad-rail .ad-rail-value { line-height: 1.65 !important; }
.ad-tree .ad-rail-title, .ad-rail .ad-rail-title {
  font-family: var(--ad-font-sans) !important;
  font-size: 11px !important;
  font-weight: 600 !important;
  letter-spacing: .02em !important;
  text-transform: none !important;
  color: var(--ad-text-secondary) !important;
  padding: 0 0 10px !important;
}
.ad-rail > .ad-rail-label {
  font-size: 11px !important;
  line-height: 1.55 !important;
  letter-spacing: 0 !important;
  color: var(--ad-text-muted) !important;
  max-width: 30ch;
  padding-bottom: 8px !important;
}
.ad-tree .ad-group-title {
  display: none !important;
  padding: 8px 0 2px !important;
  font-size: 11px !important;
  letter-spacing: .02em !important;
  color: var(--ad-text-muted) !important;
}
#advisor-shell .ad-tree button,
#advisor-shell .ad-tree-link button,
#advisor-shell button.ad-tree-link {
  display: block !important;
  width: 100% !important;
  max-width: 100% !important;
  box-sizing: border-box !important;
  margin: 3px 0 !important;
  padding: 9px 11px !important;
  border: 1px solid transparent !important;
  border-left: 2px solid transparent !important;
  border-radius: 6px !important;
  background: transparent !important;
  box-shadow: none !important;
  text-align: left !important;
  font-family: var(--ad-font-sans) !important;
  font-size: 13px !important;
  line-height: 1.45 !important;
  color: var(--ad-text-secondary) !important;
  transition: color var(--ad-motion), background-color var(--ad-motion),
    border-color var(--ad-motion) !important;
}
#advisor-shell .ad-tree button:hover,
#advisor-shell .ad-tree-link button:hover,
#advisor-shell button.ad-tree-link:hover {
  color: var(--ad-accent-strong) !important;
  border: 0 !important;
  border-left: 2px solid var(--ad-accent) !important;
  border-radius: 0 4px 4px 0 !important;
  background: color-mix(in srgb, var(--ad-accent) 4%, transparent) !important;
}
#advisor-shell .ad-tree button.is-active,
#advisor-shell .ad-tree-link button.is-active,
#advisor-shell button.ad-tree-link.is-active {
  color: var(--ad-accent-strong) !important;
  border: 0 !important;
  border-left: 2px solid var(--ad-accent) !important;
  border-radius: 0 4px 4px 0 !important;
  font-weight: 500 !important;
  background: color-mix(in srgb, var(--ad-accent) 6%, transparent) !important;
}
.ad-tree-foot { display: none !important; }
.ad-canvas {
  height: 100% !important;
  min-height: 0 !important;
  overflow-y: auto !important;
  padding: 22px 36px 56px !important;
  border: 0 !important;
  border-right: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  scrollbar-gutter: stable;
}
.ad-scroll-progress { display: none !important; }
.ad-workspace-md { max-width: 72ch !important; }
.ad-workspace-md p, .ad-workspace-md li { max-width: 72ch; }
.ad-page-head { margin: 0 0 24px !important; padding-bottom: 20px; border-bottom: 1px solid var(--ad-border-hairline); }
.ad-page-title {
  font-family: var(--ad-font-serif) !important;
  font-size: clamp(32px, 2.7vw, 42px) !important;
  font-weight: 500 !important;
  line-height: 1.08 !important;
  letter-spacing: -.035em !important;
}
.ad-page-sub { max-width: 62ch !important; margin-top: 10px !important; font-size: 15px !important; line-height: 1.7 !important; }
.ad-workspace-md h1, .ad-workspace-md h2 {
  font-family: var(--ad-font-serif) !important;
  font-weight: 500 !important;
  letter-spacing: -.025em !important;
  font-size: 24px !important;
  line-height: 1.28 !important;
  margin: 30px 0 10px !important;
}
.ad-workspace-md h2 { font-size: 19px !important; }
/* 章节小标是页边批注的语气：中文、正常大小写、无英文大写装饰。 */
.ad-workspace-md h3, .ad-section-title {
  font-family: var(--ad-font-sans) !important;
  font-weight: 600 !important;
  font-size: 13px !important;
  letter-spacing: .01em !important;
  text-transform: none !important;
  color: var(--ad-text-secondary) !important;
  margin: 22px 0 6px !important;
}
.ad-workspace-md h4 { font-family: var(--ad-font-sans) !important; font-size: 15px !important; font-weight: 600 !important; }
.ad-workspace-md p, .ad-workspace-md li { font-size: 14px !important; line-height: 1.72 !important; }
.ad-workspace-md > section { margin-bottom: 26px !important; }
/* 卡片在 Folio 里降级为 hairline section：不再有盒子、圆角、阴影。 */
#advisor-shell .ad-card {
  padding: 18px 0 22px !important;
  border: 0 !important;
  border-top: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
#advisor-shell .ad-card .ad-card-title {
  font-family: var(--ad-font-sans) !important;
  font-size: 13px !important;
  font-weight: 600 !important;
  letter-spacing: .01em !important;
  color: var(--ad-text-secondary) !important;
  margin: 0 0 8px !important;
}
#advisor-shell .ad-empty {
  padding: 10px 0 !important;
  border: 0 !important;
  border-radius: 0 !important;
  text-align: left !important;
  background: transparent !important;
  color: var(--ad-text-muted) !important;
}
.ad-workspace.ad-workspace-on { animation: ad-page-enter 220ms cubic-bezier(0.2, 0, 0, 1) both; }
@keyframes ad-page-enter {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: translateY(0); }
}
.ad-bento, .ad-workspace-md.ad-bento { gap: 0 28px !important; }
.ad-bento-card, .ad-bento-card--hero {
  grid-column: span 6;
  padding: 16px 0 18px !important;
  border: 0 !important;
  border-top: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
}
.ad-bento-card:hover { transform: none !important; border-color: var(--ad-border-hairline) !important; }
.ad-bento-card[data-span="12"] { grid-column: span 12; }
.ad-bento-card:first-child { border-top: 0 !important; padding-top: 4px !important; }
.ad-bento-card > h2, .ad-bento-card > h3 { margin-top: 0 !important; }
.ad-kpi-row {
  display: block !important;
  border-top: 1px solid var(--ad-border-hairline) !important;
  border-bottom: 0 !important;
}
.ad-kpi {
  display: grid !important;
  grid-template-columns: 132px minmax(0, 1fr) !important;
  column-gap: 18px !important;
  align-items: baseline !important;
  padding: 11px 0 10px !important;
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
}
.ad-kpi-label {
  grid-column: 1 !important;
  grid-row: 1 !important;
  padding-top: 5px;
  font-family: var(--ad-font-sans) !important;
  font-size: 11px !important;
  letter-spacing: .01em !important;
  text-transform: none !important;
  color: var(--ad-text-muted) !important;
}
.ad-kpi-value {
  grid-column: 2 !important;
  grid-row: 1 !important;
  font-family: var(--ad-font-mono) !important;
  font-size: clamp(20px, 1.7vw, 26px) !important;
  font-weight: 400 !important;
  letter-spacing: -.02em !important;
  line-height: 1.18 !important;
  font-variant-numeric: tabular-nums !important;
  white-space: normal !important;
  overflow: visible !important;
  text-overflow: clip !important;
}
.ad-kpi-meta {
  grid-column: 1 !important;
  grid-row: 2 !important;
  font-family: var(--ad-font-mono) !important;
  font-size: 10.5px !important;
  letter-spacing: 0 !important;
  color: var(--ad-text-muted) !important;
}
.ad-kpi-note {
  grid-column: 2 !important;
  grid-row: 2 !important;
  margin-top: 2px !important;
  font-size: 12px !important;
  line-height: 1.55 !important;
  color: var(--ad-text-secondary) !important;
}
.ad-kpi--risk .ad-kpi-value {
  font-family: var(--ad-font-sans) !important;
  font-size: 13px !important;
  line-height: 1.45 !important;
  letter-spacing: 0 !important;
  white-space: normal !important;
  overflow: visible !important;
}
.ad-research-landing { border: 0 !important; border-radius: 0 !important; background: transparent !important; padding: 0 0 4px !important; }
/* 研究 landing 的标的抽屉并回连续纸面：只有一条收束发丝线，没有独立白卡/圆角。 */
#research-landing .ad-instrument-drawer,
.ad-instrument-drawer {
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  padding: 14px 0 20px !important;
  margin: 0 0 22px !important;
}
/* v2.0：研究首屏只留标的护照与研究报告，能力导航由下方 TOOL SHELF 承担。 */
#research-landing .ad-research-nav { display: none !important; }
#advisor-shell #research-shelf { margin-top: 0 !important; }
#advisor-shell #research-landing { margin-bottom: 0 !important; }
#advisor-shell .ad-shelf.ad-mt { margin-top: 0 !important; }
#advisor-shell .ad-shelf-row { padding: 4px 0 !important; }
#advisor-shell .ad-shelf-row p { line-height: 1.35 !important; }
#advisor-shell .ad-shelf-head { margin-bottom: 4px !important; }
#research-landing .ad-drawer-action {
  border-radius: 0 !important;
  background: transparent !important;
}
#research-landing .ad-drawer-action:hover {
  border-color: transparent !important;
  background: transparent !important;
  text-decoration: underline;
  text-underline-offset: 3px;
  text-decoration-color: var(--ad-accent);
}
/* 抽屉不再重复一遍 13 项能力墙；能力索引只保留下方按工作流分组的两列账目。 */
#research-landing .ad-drawer-actions { display: none !important; }
.ad-drawer-actions { border-top: 1px solid var(--ad-border-hairline); margin-top: 14px; padding-top: 14px; }
.ad-research-boundary { border-top: 0 !important; color: var(--ad-text-muted) !important; }
/* 研究能力索引：两列账目，不做 13 个等权按钮墙。 */
#research-landing .ad-research-nav {
  display: none !important;
  grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
  gap: 0 36px !important;
  margin: 2px 0 20px !important;
}
#research-landing .ad-research-group { padding: 0 0 14px !important; border: 0 !important; }
#research-landing .ad-research-group h3 {
  font-family: var(--ad-font-sans) !important;
  font-size: 10.5px !important;
  font-weight: 600 !important;
  letter-spacing: .06em !important;
  color: var(--ad-text-muted) !important;
  margin: 0 0 6px !important;
}
#research-landing .ad-research-links { display: grid !important; grid-template-columns: 1fr !important; gap: 0 !important; }
#research-landing .ad-research-link {
  display: grid !important;
  grid-template-columns: 86px minmax(0, 1fr) !important;
  gap: 10px !important;
  align-items: baseline !important;
  padding: 7px 0 !important;
  border: 0 !important;
  border-bottom: 1px solid color-mix(in srgb, var(--ad-border-hairline) 70%, transparent) !important;
  background: transparent !important;
  text-decoration: none !important;
}
#research-landing .ad-research-link-label { font-size: 12px !important; font-weight: 500 !important; color: var(--ad-text-primary) !important; }
#research-landing .ad-research-link-hint { font-size: 11px !important; line-height: 1.45 !important; color: var(--ad-text-muted) !important; }
#research-landing .ad-research-link:hover .ad-research-link-label { color: var(--ad-accent-strong) !important; }
#ad-artifact-tray {
  border: 0 !important;
  border-top: 1px solid var(--ad-border-hairline) !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  margin-top: 10px !important;
}
#ad-artifact-tray .label-wrap {
  font-family: var(--ad-font-sans) !important;
  font-size: 11px !important;
  letter-spacing: .02em !important;
  text-transform: none !important;
  color: var(--ad-text-muted) !important;
}
.ad-tray-item { border-top: 0 !important; padding-top: 0 !important; }
#advisor-shell .ad-rail .ad-kicker {
  font-size: 10.5px !important;
  letter-spacing: .02em !important;
  text-transform: none !important;
  color: var(--ad-text-muted) !important;
}
#advisor-shell .ad-rail .ad-bar-value, #advisor-shell .ad-rail .ad-bar-field .ad-bar-value { font-size: 13px !important; }
#advisor-shell .ad-rail .ad-bar-field {
  padding: 12px 0 !important;
  margin: 0 !important;
  border: 0 !important;
  border-bottom: 1px solid color-mix(in srgb, var(--ad-border-hairline) 72%, transparent) !important;
  border-radius: 0 !important;
  background: transparent !important;
}
#advisor-shell .ad-rail .ad-bar-field:last-child { border-bottom: 0 !important; }
#advisor-shell .ad-rail .ad-bar-field .ad-bar-value { line-height: 1.6 !important; }
/* Gradio 主题的 light body 背景不会跟随 .dark class；这里用壳层 token 强制同步，
   否则 flattenChrome 把 #advisor-shell 置透明后会露出白底（2026-12-10 截图走查）。 */
html, body, body .gradio-container, body gradio-app {
  background: var(--ad-bg-canvas) !important;
  background-image: none !important;
  color: var(--ad-text-primary);
}
body:has(#advisor-shell) { background: var(--ad-bg-canvas) !important; }
body .gradio-container {
  background: var(--ad-bg-canvas) !important;
  box-shadow: none !important;
}
#advisor-shell {
  background: var(--ad-bg-canvas) !important;
  background-image: none !important;
  padding-bottom: 16px !important;
}
#advisor-shell > *,
#advisor-shell > * > * {
  background-color: transparent !important;
  background-image: none !important;
}
#advisor-shell .ad-command,
#advisor-shell .ad-command input,
#advisor-shell .ad-command button {
  background: var(--ad-surface-muted) !important;
}
#advisor-shell .ad-context-bar .block,
#advisor-shell .ad-context-bar .form,
#advisor-shell .ad-context-bar .wrap,
#advisor-shell > .block:first-child > .block,
#research-landing .block {
  background-color: transparent !important;
  background-image: none !important;
  box-shadow: none !important;
  border-color: transparent !important;
}
#advisor-shell > .block:first-child,
#advisor-shell > .block:first-child > .block,
#advisor-shell .ad-context-bar,
#research-landing,
#research-landing > .block,
#research-landing .block {
  background: var(--ad-bg-canvas) !important;
  border: 0 !important;
  border-radius: 0 !important;
  box-shadow: none !important;
  -webkit-backdrop-filter: none !important;
  backdrop-filter: none !important;
}
#advisor-shell button { border-radius: 2px !important; box-shadow: none !important; }
#advisor-shell button.primary, #advisor-shell .ad-btn-primary {
  background: var(--ad-text-primary) !important;
  border-color: var(--ad-text-primary) !important;
  color: var(--ad-bg-surface) !important;
}
#advisor-shell button.primary:hover, #advisor-shell .ad-btn-primary:hover { background: var(--ad-accent-strong) !important; border-color: var(--ad-accent-strong) !important; }
#advisor-shell .ad-tabs, #advisor-shell .tab-nav { border-color: var(--ad-border-hairline) !important; }
/* 研究/报告表格：无竖线、发丝横线、数字右对齐等宽。 */
#advisor-shell table {
  width: 100% !important;
  table-layout: fixed !important;
  border-collapse: collapse !important;
  font-size: 12px !important;
}
#advisor-shell .ad-workspace-md td,
#advisor-shell .ad-workspace-md th {
  padding: 8px 3px !important;
  white-space: normal !important;
  overflow-wrap: anywhere !important;
  word-break: normal !important;
  line-height: 1.45 !important;
  vertical-align: top !important;
}
#advisor-shell thead th {
  padding: 8px 8px !important;
  border: 0 !important;
  border-bottom: 1px solid var(--ad-border-hairline) !important;
  background: transparent !important;
  color: var(--ad-text-muted) !important;
  font-family: var(--ad-font-sans) !important;
  font-size: 11px !important;
  font-weight: 500 !important;
  letter-spacing: .01em !important;
  text-align: left !important;
}
#advisor-shell tbody td {
  padding: 9px 8px !important;
  border: 0 !important;
  border-bottom: 1px solid color-mix(in srgb, var(--ad-border-hairline) 70%, transparent) !important;
  background: transparent !important;
  color: var(--ad-text-secondary) !important;
  font-size: 13px !important;
}
#advisor-shell tbody tr:last-child td { border-bottom: 0 !important; }
#advisor-shell td.ad-num, #advisor-shell th.ad-num {
  text-align: right !important;
  white-space: nowrap !important;
  font-family: var(--ad-font-mono) !important;
  font-size: 9.5px !important;
  letter-spacing: -.02em !important;
  font-variant-numeric: tabular-nums !important;
}
#advisor-shell td.ad-date {
  white-space: nowrap !important;
  font-family: var(--ad-font-mono) !important;
  font-size: 10.5px !important;
  color: var(--ad-text-secondary) !important;
  font-variant-numeric: tabular-nums !important;
}
/* 引用：正文里的链接用金色下划线，不用按钮化。 */
.ad-workspace-md a, #advisor-shell .ad-canvas a {
  color: var(--ad-accent-strong) !important;
  text-decoration: underline !important;
  text-decoration-thickness: 1px !important;
  text-underline-offset: 3px !important;
  text-decoration-color: color-mix(in srgb, var(--ad-accent) 55%, transparent) !important;
}
.ad-workspace-md a:hover, #advisor-shell .ad-canvas a:hover { text-decoration-color: var(--ad-accent) !important; }
/* 底部作品栏比正文更安静：一条线 + 小字。 */
#ad-artifact-tray { margin-top: 18px !important; }
#ad-artifact-tray .label-wrap { padding: 10px 0 !important; }
.ad-tray-grid { gap: 18px !important; }
.ad-tray-item .ad-kicker { color: var(--ad-text-muted) !important; }
#advisor-shell .ad-rail { scrollbar-width: thin; }
@media (max-width: 1280px) {
  .ad-body { grid-template-columns: 150px minmax(0, 1fr) 200px !important; }
  .ad-canvas { padding: 20px 28px 48px !important; }
}
@media (max-width: 1100px) {
  .ad-body { grid-template-columns: 150px minmax(0, 1fr) !important; }
  .ad-rail { display: none !important; }
}
@media (max-width: 760px) {
  html:has(#advisor-shell), body:has(#advisor-shell) {
    height: auto !important;
    overflow: visible !important;
    /* 表格数字对齐会改变行高；禁用滚动锚定，避免截屏/确认时视口被拉走。 */
    overflow-anchor: none !important;
  }
  body:has(#advisor-shell) .gradio-container,
  body:has(#advisor-shell) .gradio-container .main {
    height: auto !important;
    min-height: 100vh !important;
    overflow: visible !important;
  }
  #ad-decision-status {
    height: auto !important;
    max-height: none !important;
    overflow: visible !important;
  }
  #advisor-shell { padding: 10px 12px 0 !important; }
  .ad-context-bar { flex-wrap: wrap; gap: 10px !important; }
  /* 只收类型栏/模式；信任状态（第 5 项）必须留在移动端。 */
  .ad-bar-field:nth-child(4), .ad-bar-field:nth-child(6) { display: none !important; }
  #ad-command-input { flex-basis: 100% !important; }
  .ad-body { display: block !important; height: auto !important; }
  .ad-tree { border-right: 0 !important; border-bottom: 1px solid var(--ad-border-hairline); padding-right: 0 !important; }
  .ad-canvas { border-right: 0 !important; padding: 16px 0 40px !important; overflow: visible !important; height: auto !important; }
  .ad-page-title { font-size: 30px !important; }
  .ad-kpi { grid-template-columns: 96px minmax(0, 1fr) !important; column-gap: 12px !important; }
  .ad-kpi-value { font-size: 20px !important; }
}
@media (prefers-reduced-motion: reduce) {
  .ad-workspace.ad-workspace-on { animation: none !important; }
}
/* 移动端最后一道覆盖：Gradio 的 100vh 容器是固定高度的独立滚动盒，
   body 的 auto 不足以让它长高；容器链的改写在 advisor_js 里运行时注入
   （Gradio 会在应用 CSS 之后再补自己的容器样式，静态规则压不住）。 */
@media (max-width: 760px) {
  /* 390px 确认流：Gradio 的 CodeMirror/Row 会撑出视口，页面被横向裁切。
     宽度锁在壳内，代码编辑器自己横向滚动，不把整页顶宽。 */
  #advisor-shell { overflow-x: hidden !important; }
  #advisor-shell,
  #advisor-shell .ad-canvas,
  #advisor-shell .ad-workspace,
  #advisor-shell .ad-workspace-md,
  #advisor-shell .ad-workspace-md > * { max-width: 100% !important; min-width: 0 !important; }
  #advisor-shell .cm-editor,
  #advisor-shell .cm-scroller { max-width: 100% !important; }
  #advisor-shell .cm-scroller { overflow-x: auto !important; }
  #advisor-shell .row, #advisor-shell .form { flex-wrap: wrap !important; }
  #advisor-shell textarea { max-width: 100% !important; }
}
"""


_CALIBRATION_CSS: Final[str] = """
/* =====================================================================
   2026-12-11 UI 2.0「校准台」：冷矿物纸 / 铜绿 / 封泥红 / 0 圆角
   - 覆盖 Folio 的暖纸、全局衬线与金色；衬线只留给报告印张。
   - 书脊编号、对象护照、版号、版权页由 shell.py 输出，这里只做版式。
   ===================================================================== */
:root {
  --ad-rule-strong: color-mix(in srgb, var(--ad-border-hairline) 62%, var(--ad-text-primary));
  --ad-font-display: var(--ad-font-sans);
}
body:has(#advisor-shell),
body:has(#advisor-shell) .gradio-container,
#advisor-shell {
  background: var(--ad-paper) !important;
  color: var(--ad-ink) !important;
}
#advisor-shell {
  font-family: var(--ad-font-sans) !important;
  font-size: 14px !important;
  line-height: 1.72 !important;
}
#advisor-shell::before { display: none !important; }
#advisor-shell .ad-context-bar {
  background: var(--ad-paper) !important;
  border-bottom: 1px solid var(--ad-rule) !important;
  box-shadow: none !important;
  border-radius: 0 !important;
  backdrop-filter: none !important;
}
#advisor-shell .ad-brand-mark {
  border-radius: 0 !important;
  border: 1px solid var(--ad-verdigris) !important;
  color: var(--ad-verdigris) !important;
  font-family: var(--ad-font-display) !important;
  background: transparent !important;
}
#advisor-shell .ad-brand-name {
  font-family: var(--ad-font-display) !important;
  font-weight: 500 !important;
  letter-spacing: -0.02em !important;
  font-size: 20px !important;
  color: var(--ad-ink) !important;
}
#advisor-shell .ad-brand-sub { color: var(--ad-ink-3) !important; letter-spacing: 0 !important; }
#advisor-shell .ad-kicker {
  font-family: var(--ad-font-sans) !important;
  font-size: 11.5px !important;
  letter-spacing: 0 !important;
  text-transform: none !important;
  color: var(--ad-ink-3) !important;
}
#advisor-shell .ad-bar-value { color: var(--ad-ink) !important; font-size: 13px !important; }
#advisor-shell .ad-bar-field { border-left: 1px solid var(--ad-rule) !important; padding-left: 12px !important; }
#advisor-shell .ad-context-bar > div:first-child { flex: 0 0 150px !important; }
#advisor-shell .ad-bar-meta .ad-bar-field:nth-child(n+4) { display: flex !important; }
#advisor-shell .ad-bar-meta { flex-wrap: nowrap !important; gap: 4px !important; }
#advisor-shell .ad-bar-field:nth-child(5) { max-width: 120px !important; }
#advisor-shell .ad-bar-field:nth-child(5) .ad-bar-value { white-space: normal !important; line-height: 1.3; }
#advisor-shell .ad-bar-field { flex: 0 0 auto !important; min-width: 68px !important; }
#advisor-shell .ad-bar-field .ad-kicker,
#advisor-shell .ad-bar-field .ad-bar-value { white-space: nowrap !important; }
#advisor-shell .ad-bar-field:first-child { min-width: 110px !important; }
#advisor-shell #ad-command-input { flex: 0 0 170px !important; min-width: 150px !important; }
#advisor-shell .ad-bar-command { display: none !important; }
@media (max-width: 1180px) {
  #advisor-shell .ad-bar-meta .ad-bar-field:nth-child(2),
  #advisor-shell .ad-bar-meta .ad-bar-field:nth-child(5) { display: none !important; }
  #advisor-shell .ad-context-bar > div:first-child { flex-basis: 170px !important; }
}

/* 版号：唯一允许 mono 做标签的地方 */
#advisor-shell .ad-plate-no {
  font-family: var(--ad-font-mono) !important;
  font-size: 11px !important;
  letter-spacing: 0.08em !important;
  color: var(--ad-ink-3) !important;
  margin-bottom: 10px !important;
}

/* 全局标题回到 grotesk；衬线只出现在报告/图录（.ad-report, .ad-plate） */
#advisor-shell .ad-page-title,
#advisor-shell .ad-workspace-md h1,
#advisor-shell .ad-workspace-md h2,
#advisor-shell .ad-workspace-md h3,
#advisor-shell .ad-workspace-md h4,
#advisor-shell .ad-section-title,
#advisor-shell .ad-card-title,
#advisor-shell .ad-rail-title,
#advisor-shell .ad-research-landing h1,
#advisor-shell .ad-research-landing h2 {
  font-family: var(--ad-font-display) !important;
  font-weight: 500 !important;
  letter-spacing: -0.02em !important;
}
#advisor-shell .ad-page-title { font-size: clamp(32px, 3.2vw, 44px) !important; line-height: 1.02 !important; }
#advisor-shell .ad-workspace-md h1 { font-size: clamp(30px, 2.8vw, 40px) !important; line-height: 1.05 !important; }
#advisor-shell .ad-workspace-md h2 { font-size: 20px !important; line-height: 1.2 !important; }
#advisor-shell .ad-workspace-md h3 { font-size: 18px !important; }
#advisor-shell .ad-page-sub { color: var(--ad-ink-2) !important; font-size: 14px !important; line-height: 1.72 !important; }
#advisor-shell .ad-workspace-md p,
#advisor-shell .ad-workspace-md li { color: var(--ad-ink-2) !important; line-height: 1.72 !important; }
#advisor-shell .ad-workspace-md h1,
#advisor-shell .ad-workspace-md h2,
#advisor-shell .ad-workspace-md h3,
#advisor-shell .ad-workspace-md h4 { color: var(--ad-ink) !important; }

/* 结构面 0 圆角；只有决策卡/报告印张保留 1px 容器 */
#advisor-shell .ad-card,
#advisor-shell .ad-bento-card,
#advisor-shell .ad-research-card,
#advisor-shell .ad-instrument-drawer,
#advisor-shell .ad-drawer,
#advisor-shell #ad-artifact-tray,
#advisor-shell .ad-artifact-tray {
  border-radius: 0 !important;
  box-shadow: none !important;
  background: transparent !important;
}
#advisor-shell .ad-card { border: 0 !important; border-top: 1px solid var(--ad-rule) !important; padding: 14px 0 !important; }
#advisor-shell .ad-card-title { font-size: 16px !important; margin-bottom: 4px !important; }
#advisor-shell .ad-tag {
  border-radius: 2px !important;
  background: transparent !important;
  border: 1px solid var(--ad-rule-strong) !important;
  color: var(--ad-ink-2) !important;
  font-size: 11.5px !important;
  letter-spacing: 0 !important;
}
#advisor-shell .ad-tag-accent { color: var(--ad-verdigris) !important; border-color: var(--ad-verdigris) !important; }

/* 书脊：编号 + 名称，当前项 2px 铜绿左线 + 6% 底，不做整框 */
#advisor-shell .ad-tree { border-right: 1px solid var(--ad-rule) !important; padding-right: 12px !important; }
#advisor-shell .ad-tree .ad-rail-title,
#advisor-shell .ad-tree .ad-group-title { color: var(--ad-ink-3) !important; font-family: var(--ad-font-sans) !important; }
#advisor-shell .ad-tree button.ad-tree-link,
#advisor-shell .ad-tree-link button {
  border: 0 !important;
  border-left: 2px solid transparent !important;
  border-radius: 0 !important;
  background: transparent !important;
  color: var(--ad-ink-2) !important;
  box-shadow: none !important;
  min-height: 44px !important;
  padding: 8px 10px !important;
  text-align: left !important;
  font-family: var(--ad-font-mono) !important;
  font-size: 12px !important;
  letter-spacing: 0.02em !important;
}
#advisor-shell .ad-tree button.ad-tree-link:hover,
#advisor-shell .ad-tree-link button:hover {
  border-left-color: var(--ad-rule-strong) !important;
  background: color-mix(in srgb, var(--ad-ink) 3%, transparent) !important;
  color: var(--ad-ink) !important;
}
#advisor-shell .ad-tree button.ad-tree-link.is-active,
#advisor-shell .ad-tree-link button.is-active,
#advisor-shell .ad-tree button.ad-tree-link[aria-pressed="true"] {
  border-left-color: var(--ad-verdigris) !important;
  background: color-mix(in srgb, var(--ad-verdigris) 6%, transparent) !important;
  color: var(--ad-verdigris) !important;
}
#advisor-shell .ad-tree-foot-name { font-family: var(--ad-font-display) !important; font-size: 16px !important; }

/* 账簿行：数字右对齐、hairline、无卡片 */
#advisor-shell .ad-kpi { border-bottom: 1px solid var(--ad-rule) !important; padding: 14px 0 !important; }
#advisor-shell .ad-kpi-label { font-size: 12px !important; color: var(--ad-ink-2) !important; }
#advisor-shell .ad-kpi-value {
  font-family: var(--ad-font-mono) !important;
  font-size: clamp(22px, 2.2vw, 30px) !important;
  line-height: 1.1 !important;
  color: var(--ad-ink) !important;
  letter-spacing: -0.02em !important;
}
#advisor-shell .ad-kpi-meta, #advisor-shell .ad-kpi-note { font-size: 11.5px !important; color: var(--ad-ink-3) !important; }

/* 表格：无竖线、表头细线、数字 tabular */
#advisor-shell table { border-collapse: collapse !important; border: 0 !important; }
#advisor-shell table th,
#advisor-shell table td {
  border-left: 0 !important;
  border-right: 0 !important;
  border-top: 0 !important;
  padding: 10px 12px !important;
  font-size: 13px !important;
}
#advisor-shell table th {
  border-bottom: 1px solid var(--ad-rule-strong) !important;
  color: var(--ad-ink-3) !important;
  font-weight: 500 !important;
  font-size: 11.5px !important;
  letter-spacing: 0 !important;
}
#advisor-shell table td { border-bottom: 1px solid var(--ad-rule) !important; color: var(--ad-ink) !important; }
#advisor-shell table tr:hover td { background: color-mix(in srgb, var(--ad-ink) 2%, transparent) !important; }
#advisor-shell td.ad-num, #advisor-shell th.ad-num { font-family: var(--ad-font-mono) !important; }

/* 控件：2px 圆角，墨底纸字；hover 铜绿 */
#advisor-shell button.primary,
#advisor-shell .ad-btn-primary {
  border-radius: 2px !important;
  background: var(--ad-ink) !important;
  border: 1px solid var(--ad-ink) !important;
  color: var(--ad-paper) !important;
  font-family: var(--ad-font-sans) !important;
  font-weight: 500 !important;
  min-height: 36px !important;
}
#advisor-shell button.primary:hover,
#advisor-shell .ad-btn-primary:hover { background: var(--ad-verdigris) !important; border-color: var(--ad-verdigris) !important; }
#advisor-shell button.secondary { border-radius: 2px !important; border-color: var(--ad-rule-strong) !important; background: transparent !important; color: var(--ad-ink) !important; }
#advisor-shell a { color: var(--ad-verdigris) !important; text-decoration-color: var(--ad-rule) !important; }
#advisor-shell :focus-visible { outline: 2px solid var(--ad-verdigris) !important; outline-offset: 2px !important; }

/* 研究工具架：4 组行，替代 13 卡 */
#advisor-shell .ad-shelf { border-top: 1px solid var(--ad-rule-strong) !important; margin-top: 18px !important; }
#advisor-shell .ad-shelf-head {
  display: flex !important; justify-content: space-between !important; gap: 12px !important;
  padding: 8px 0 !important; border-bottom: 1px solid var(--ad-rule) !important;
  font-family: var(--ad-font-mono) !important; font-size: 11px !important;
  letter-spacing: 0.06em !important; color: var(--ad-ink-3) !important;
}
#advisor-shell .ad-shelf-row {
  display: grid !important; grid-template-columns: 34px 96px minmax(0, 34%) minmax(0, 1fr) !important;
  gap: 2px 14px !important; align-items: baseline !important;
  padding: 4px 0 !important; border-bottom: 1px solid var(--ad-rule) !important;
}
#advisor-shell .ad-shelf-no { color: var(--ad-verdigris) !important; font-size: 12px !important; }
#advisor-shell .ad-shelf-name { font-family: var(--ad-font-display) !important; font-size: 17px !important; color: var(--ad-ink) !important; }
#advisor-shell .ad-shelf-tools { font-size: 13px !important; color: var(--ad-ink-2) !important; }
#advisor-shell .ad-shelf-note { font-size: 12px !important; color: var(--ad-ink-3) !important; line-height: 1.55 !important; }

/* 决策三拍：一条横向 ledger，不做流程卡 */
#advisor-shell .ad-phases {
  display: grid !important; grid-template-columns: repeat(4, minmax(0, 1fr)) !important;
  border-top: 1px solid var(--ad-rule-strong) !important;
  border-bottom: 1px solid var(--ad-rule) !important;
  margin: 18px 0 8px !important;
}
#advisor-shell .ad-phase {
  padding: 12px 14px 14px 0 !important; border-right: 1px solid var(--ad-rule) !important;
}
#advisor-shell .ad-phase:last-child { border-right: 0 !important; }
#advisor-shell .ad-phase-no { display: block !important; font-size: 11px !important; color: var(--ad-verdigris) !important; }
#advisor-shell .ad-phase-name { display: block !important; font-family: var(--ad-font-display) !important; font-size: 15px !important; color: var(--ad-ink) !important; margin: 2px 0 4px !important; }
#advisor-shell .ad-phase-note { display: block !important; font-size: 11.5px !important; line-height: 1.55 !important; color: var(--ad-ink-3) !important; }

/* 章节 ledger：编号 + 标题 + hairline，无卡片 */
#advisor-shell .ad-section { border-bottom: 1px solid var(--ad-rule) !important; padding: 18px 0 20px !important; }
#advisor-shell .ad-section-head { display: flex !important; gap: 12px !important; align-items: baseline !important; margin-bottom: 8px !important; }
#advisor-shell .ad-section-no { font-size: 11px !important; color: var(--ad-verdigris) !important; }
#advisor-shell .ad-section-title { font-family: var(--ad-font-display) !important; font-size: 20px !important; color: var(--ad-ink) !important; letter-spacing: -0.01em !important; }
#advisor-shell h2.ad-section-title { font-size: 20px !important; margin: 20px 0 6px !important; color: var(--ad-ink) !important; }

/* 研究旧 13 卡只留目标护照，不再重复能力墙 */
#research-landing .ad-capability-grid { display: none !important; }
#research-landing .ad-research-card { border: 0 !important; background: transparent !important; box-shadow: none !important; padding: 0 !important; }
#research-landing .ad-drawer-actions { display: none !important; }
#advisor-shell .ad-colophon {
  display: flex !important;
  flex-wrap: wrap !important;
  gap: 4px 10px !important;
  align-items: baseline !important;
  border-top: 1px solid var(--ad-rule) !important;
  margin-top: 16px !important;
  padding-top: 8px !important;
  font-size: 11px !important;
  line-height: 1.55 !important;
  color: var(--ad-ink-3) !important;
  font-family: var(--ad-font-sans) !important;
}
#advisor-shell .ad-colophon .ad-colophon-source { color: var(--ad-ink-2) !important; }
#advisor-shell .ad-disclaimer { display: none !important; }

/* 栅格：1440 书脊 88 / 正文 720 / 证据 260；1280 72/流式/220；1024 64/流式 */
#advisor-shell .ad-context-bar { min-height: 56px !important; }
#advisor-shell .ad-body {
  grid-template-columns: 88px minmax(0, 720px) 260px !important;
  justify-content: center !important;
}
@media (max-width: 1180px) {
  #advisor-shell .ad-body { grid-template-columns: 72px minmax(0, 1fr) 220px !important; }
}
/* 1024–1100 证据栏不消失：折到正文下方的横向证据账页，来源/时点/反证仍可读。 */
@media (max-width: 1100px) {
  #advisor-shell .ad-body {
    grid-template-columns: 64px minmax(0, 1fr) !important;
    height: auto !important;
    overflow: visible !important;
  }
  #advisor-shell .ad-canvas {
    height: auto !important;
    overflow: visible !important;
  }
  #advisor-shell .ad-rail {
    display: flex !important;
    grid-column: 1 / -1 !important;
    flex-wrap: wrap !important;
    align-content: flex-start;
    gap: 0 28px !important;
    max-height: none !important;
    overflow: visible !important;
    padding: 16px 0 8px !important;
    border-top: 1px solid var(--ad-rule) !important;
    border-left: 0 !important;
  }
  #advisor-shell .ad-rail .ad-rail-title,
  #advisor-shell .ad-rail > .ad-rail-label { flex: 1 1 100%; }
  #advisor-shell .ad-rail .ad-rail-item {
    flex: 1 1 200px;
    min-width: 0;
    border-bottom: 1px solid var(--ad-rule) !important;
  }
}

/* 平板/移动索引：≤1023 出现可见触发器；≤767 固定底部操作条。
   ≤767 时 advisor_js 把 .ad-mobile-shell 挂到 body，避开 Gradio 的
   transform/contain 祖先，position:fixed 才真正相对视口。 */
.ad-mobile-shell,
.ad-mobile-shell-block { display: none !important; }
@media (max-width: 1023px) {
  .ad-mobile-shell-block { display: block !important; margin: 0 0 10px !important; }
  .ad-mobile-shell { display: block !important; }
  .ad-mobile-nav {
    display: flex !important;
    align-items: stretch;
    gap: 8px;
    border-bottom: 1px solid var(--ad-rule);
    padding: 4px 0 8px;
  }
  .ad-mobile-current,
  .ad-mobile-index {
    min-height: 44px !important;
    border: 1px solid var(--ad-rule) !important;
    border-radius: 2px !important;
    background: transparent !important;
    box-shadow: none !important;
    color: var(--ad-ink-1) !important;
    font-family: var(--ad-font-sans) !important;
    font-size: 12px !important;
    text-align: left;
    padding: 6px 12px !important;
  }
  .ad-mobile-current { flex: 1 1 auto; display: flex; flex-direction: column; justify-content: center; }
  .ad-mobile-current-title { font-family: var(--ad-font-display) !important; font-size: 17px !important; }
  .ad-mobile-index { flex: 0 0 auto; color: var(--ad-ink-3) !important; }
  .ad-mobile-drawer {
    position: fixed;
    left: 50%;
    bottom: 24px;
    transform: translateX(-50%);
    z-index: 90;
    width: min(92vw, 420px);
    max-height: 70vh;
    overflow: auto;
    background: var(--ad-bg-surface) !important;
    border: 1px solid var(--ad-rule) !important;
    box-shadow: 0 18px 48px rgba(0, 0, 0, 0.16);
    padding: 10px 14px 14px;
  }
  .ad-mobile-drawer-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: 4px 0 10px; border-bottom: 1px solid var(--ad-rule);
    font-family: var(--ad-font-mono); font-size: 10.5px; letter-spacing: 0.06em;
    color: var(--ad-ink-3);
  }
  .ad-mobile-drawer-head button {
    min-height: 36px !important; border: 0 !important; background: transparent !important;
    color: var(--ad-ink-2) !important; font-size: 12px !important;
  }
  .ad-mobile-drawer ul { list-style: none; margin: 6px 0 0; padding: 0; }
  .ad-mobile-drawer li button {
    display: flex; align-items: center; gap: 12px;
    width: 100%; min-height: 44px !important;
    border: 0 !important; border-bottom: 1px solid var(--ad-rule) !important;
    border-radius: 0 !important; background: transparent !important;
    color: var(--ad-ink-1) !important; font-family: var(--ad-font-sans) !important;
    font-size: 14px !important; text-align: left; padding: 8px 2px !important;
  }
  .ad-mobile-drawer li button[aria-current="page"] {
    color: var(--ad-accent-strong) !important;
    border-left: 2px solid var(--ad-accent) !important;
    padding-left: 10px !important;
  }
}
@media (max-width: 767px) {
  #advisor-shell .ad-tree { display: none !important; }
  /* 文内索引条：顶栏下方始终可见，不覆盖确认表单，也不依赖 fixed 定位。 */
  .ad-mobile-shell-block { display: block !important; margin: 0 0 12px !important; }
  .ad-mobile-nav { border-bottom: 0; padding: 0; }
  .ad-mobile-current,
  .ad-mobile-index { background: var(--ad-bg-surface) !important; }
  .ad-mobile-drawer {
    position: static;
    width: auto;
    max-height: none;
    margin-top: 6px;
    box-shadow: none;
    transform: none;
  }
}
#advisor-shell #ad-workspace-reports .ad-workspace-md h1,
#advisor-shell #ad-workspace-reports .ad-workspace-md h2,
#advisor-shell #ad-workspace-reports .ad-workspace-md h3 {
  font-family: var(--ad-font-serif) !important;
  font-weight: 400 !important;
  letter-spacing: -0.01em !important;
}
#advisor-shell #ad-workspace-reports .ad-workspace-md p,
#advisor-shell #ad-workspace-reports .ad-workspace-md li {
  font-family: var(--ad-font-serif) !important;
}

/* 移动端：底部操作条与 44px 触控 */
@media (max-width: 767px) {
  #advisor-shell .ad-phases { grid-template-columns: 1fr 1fr !important; }
  #advisor-shell .ad-phase { border-right: 1px solid var(--ad-rule) !important; }
  #advisor-shell .ad-phase:nth-child(2n) { border-right: 0 !important; }
  #advisor-shell .ad-phase:nth-child(n+3) { border-top: 1px solid var(--ad-rule) !important; }
  #advisor-shell .ad-shelf-row { grid-template-columns: 28px 1fr !important; }
  #advisor-shell .ad-shelf-tools, #advisor-shell .ad-shelf-note { grid-column: 2 !important; }
  #advisor-shell .ad-context-bar { flex-direction: column !important; align-items: stretch !important; gap: 10px !important; }
  #advisor-shell .ad-context-bar > div:first-child { flex: none !important; }
  #advisor-shell .ad-bar-meta { flex-wrap: wrap !important; gap: 10px 16px !important; }
  #advisor-shell .ad-bar-field { flex: 1 1 40% !important; min-width: 0 !important; border-left: 0 !important; padding-left: 0 !important; }
  #advisor-shell .ad-bar-field:nth-child(4), #advisor-shell .ad-bar-field:nth-child(6) { display: none !important; }
  /* 1180px 规则曾把第 5 项（信任状态）一起隐藏；移动端必须保留 alpha 披露。 */
  #advisor-shell .ad-bar-meta .ad-bar-field:nth-child(5) { display: flex !important; }
  #advisor-shell .ad-bar-command { display: none !important; }
  #advisor-shell button,
  #advisor-shell .ad-tree button.ad-tree-link,
  #advisor-shell input,
  #advisor-shell textarea { min-height: 44px !important; }
  #advisor-shell .ad-context-bar { position: sticky !important; top: 0 !important; z-index: 60 !important; }
  #advisor-shell .ad-colophon { font-size: 10.5px !important; }
}
@media (prefers-reduced-motion: reduce) {
  #advisor-shell *, #advisor-shell *::before, #advisor-shell *::after {
    animation: none !important; transition: none !important; scroll-behavior: auto !important;
  }
}
"""


def advisor_css() -> str:
    """完整样式表：Light/Dark token + 组件基线 + Folio 版式。"""
    return "\n".join(
        [
            css_variables("light"),
            css_variables("dark"),
            _dark_media_block(),
            _scale_variables(),
            _COMPONENT_CSS.strip(),
            _BENTO_CSS.strip(),
            _FOLIO_CSS.strip(),
            _CALIBRATION_CSS.strip(),
            "",
        ]
    )


def advisor_theme():  # type: ignore[no-untyped-def]
    """Gradio 侧的最小主题：字体、主色与 0 圆角基线；颜色细节交给 CSS 变量。"""
    import gradio as gr

    return gr.themes.Base(
        primary_hue=gr.themes.colors.teal,
        neutral_hue=gr.themes.colors.slate,
        radius_size=gr.themes.sizes.radius_none,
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
        "title": {"font": {"family": FONT_DISPLAY, "size": FONT_SIZES["h3"], "color": tokens["text.primary"]}},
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
