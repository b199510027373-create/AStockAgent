# ADR-020：专业、私密、高端的视觉语言

- 状态：accepted
- 日期：2026-12-07
- 决策人：产品负责人
- 关联：ADR-019、plan-20261207-001、plan-20261207-007

## 1. 背景

旧 UI 是蓝白 SaaS 风格，信息密度高但“工具感”强，缺少私密、稳重、可信的质感。目标用户是高净值个人/家族，视觉需要像私人银行/家族办公室的工作台，而不是量化工具或消费级理财 App。

## 2. 视觉方向

**“私人银行研究台”**：暖中性色为底，深墨色承载结构，低饱和金做强调；大量留白、细边框、清晰数字；克制、安静、昂贵感。

### 2.1 色彩 token

Light：

- `bg.canvas` #F4F0E8（暖米白，主背景）
- `bg.surface` #FBF8F2（卡片）
- `bg.elevated` #FFFFFF（浮层）
- `text.primary` #1A1A1A（墨黑）
- `text.secondary` #5C5850
- `text.muted` #8A857A
- `border.hairline` #DDD5C8
- `accent` #8A6A3B（低饱和金）
- `accent.strong` #6F532D
- `positive` #2F6B4F（深绿）
- `negative` #9B3A32（砖红）
- `warning` #A8752A（琥珀）
- `info` #3E5C73（墨蓝，仅信息）

Dark：

- `bg.canvas` #111315
- `bg.surface` #171A1D
- `bg.elevated` #1E2226
- `text.primary` #EDE8DD
- `text.secondary` #B8B2A6
- `text.muted` #7F7A70
- `border.hairline` #2E3338
- `accent` #C6A15B
- `accent.strong` #D8B873
- `positive` #6FAF8B
- `negative` #D07A70
- `warning` #D1A25A
- `info` #7FA3BC

规则：

- 金色只用于“当前选择、关键结论、确认按钮”，不大面积铺。
- 涨跌用深绿/砖红，不用荧光红绿。
- 图表背景透明或 surface；网格线 hairline；不用默认 Plotly 蓝。
- 禁止蓝白渐变、发光霓虹、玻璃拟态、圆角过大、emoji 图标。

### 2.2 字体与排版

- 中文：`Source Han Serif SC` / `Noto Serif SC` 作标题；`Source Han Sans SC` / `Noto Sans SC` 作正文。
- 数字：`IBM Plex Mono` 或 `JetBrains Mono` 的 tabular figures；金额右对齐。
- 标题 serif，正文 sans；数字 mono；不用全大写英文装饰。
- 字号阶梯：12/13/14/16/20/24/32/40；行高 1.5–1.7。
- 字重：400 正文、500 强调、600 标题；避免 700 大面积。

### 2.3 布局与密度

- 8pt 网格；卡片内边距 20–24；模块间距 24–32。
- 桌面优先 1440；最小 1280；移动端只做“看 + 确认”。
- 一屏一个主任务；信息分层：结论 → 证据 → 细节。
- 表格：无竖线、浅横线、数字右对齐；表头 12px muted。
- 卡片：1px hairline、圆角 8–10、无重阴影；浮层才用轻阴影。

### 2.4 组件

- `ContextBar`、`ContextTree`、`EvidenceRail`、`ArtifactTray`、`CommandPalette`。
- `DecisionCard`：结论、置信度、证据、反证、成本、认错条件。
- `MetricTile`：数字 + 口径 + 数据时点。
- `ResearchCard`：假设、样本、结果、反证、代码版本。
- 状态色只用于状态，不用于装饰。

### 2.5 动效与可访问性

- 动效 150–220ms，ease-out；只用于层级变化/确认，不做循环动画。
- 对比度：正文 ≥ 4.5:1；大字 ≥ 3:1。
- 键盘可达；焦点环用 accent；不依赖颜色 alone。
- 色盲：涨跌同时用符号/文字（▲/▼ 或 +/-），不只靠红绿。
- Light/Dark 全页面走查；打印/PDF 用 Light。

## 3. 后果

- 正面：专业、私密、高端来自“结构 + 克制 + 证据”，不是金色装饰。
- 代价：需要重做 token/组件/截图；旧蓝白页面逐步迁移。
- 风险：金色过度会显俗；serif 过多会难读；必须遵守“少即是多”。
- 验收：Light/Dark token 全落地、无硬编码蓝白、截图走查通过、对比度/键盘/色盲检查通过。

## 4. 非目标

- 不做“黑金暴发户”风、不做玻璃拟态、不做霓虹赛博、不做消费级插画。
- 不以装饰牺牲信息密度与可读性。