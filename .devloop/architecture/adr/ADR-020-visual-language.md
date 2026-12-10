# ADR-020：专业、私密、高端的视觉语言

- 状态：accepted
- 日期：2026-12-07（2026-12-10 修订：字阶/字体/文案交付感；2026-12-10 二次修订：Bento/玻璃/粘性/视差；2026-12-11 三次修订：Folio 落地与测试基线同步；2026-12-11 四次修订：**校准台 Calibration Desk 取代 Folio 视觉锚点**，见 §2.9）
- 决策人：产品负责人
- 关联：ADR-019、plan-20261207-001、plan-20261207-007

## 1. 背景

旧 UI 是蓝白 SaaS 风格，信息密度高但“工具感”强，缺少私密、稳重、可信的质感。目标用户是高净值个人/家族，视觉需要像私人银行/家族办公室的工作台，而不是量化工具或消费级理财 App。

## 2. 视觉方向

**“私人银行研究台”**：暖中性色为底，深墨色承载结构，低饱和金做强调；大量留白、细边框、清晰数字；克制、安静、昂贵感。

### 2.1 色彩 token

> 2026-12-11 校准台起，产品页以 §2.9 的冷纸/石墨/铜绿 token 为准；本节暖米白/深墨/金值仅保留给历史 Folio 页面与报告导出。

Light：

- `bg.canvas` #F4F0E8（暖米白，主背景）
- `bg.surface` #FBF8F2（卡片）
- `bg.elevated` #FFFFFF（浮层）
- `text.primary` #1A1A1A（墨黑）
- `text.secondary` #5C5850
- `text.muted` #6B665C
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
- `text.muted` #9C968B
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
- 禁止蓝白渐变、发光霓虹、消费级插画；玻璃拟态只用于 Bento/侧栏/顶栏的层级分隔，不做装饰性透明堆叠。

### 2.2 字体与排版

- 中文：产品工作台标题与正文统一用 `Source Han Sans SC` / `Noto Sans SC`；`Source Han Serif SC` 只保留给报告、导出文档与少量编辑性标题，不在 34px 产品页标题上使用 serif。（2026-12-11 Folio 起，产品页标题改用 Noto Serif/宋体，正文与数据仍为 sans/mono，见 §2.8；本节对其余排版仍有效。）
- 数字：`IBM Plex Mono` 或 `JetBrains Mono` 的 tabular figures；金额右对齐。
- 标题 sans、正文 sans、数字 mono；不用全大写英文装饰。
- 字号阶梯（2026-12-10 紧凑化）：12/13/14/16/18/22/30/38；行高 1.22（标题）/1.55（正文）/1.65（长文）。
- 字重：400 正文与页面标题、500 强调/卡片标题；不用 600/700 大面积。
- 字距：页面标题 -0.025em，区块标题 -0.015em，正文 0；不用全大写 letter-spacing 做装饰。
- 中文字号不得低于 12px；正文 14px；表格 12.5–13px；辅助说明 11–12px。

### 2.3 布局与密度

- 8pt 网格；卡片内边距 14–18；模块间距 10–14。
- 桌面优先 1440；最小 1280；移动端只做“看 + 确认”。
- 一屏一个主任务；信息分层：结论 → 证据 → 细节。
- 页面锁定单屏滚动：顶栏/侧栏粘性，主画布内部滚动；左栏/右栏不随页面滚走。（2026-12-11 Folio 起改为连续文档流：整页可滚，左目录滚动时粘性，右证据随文；见 §2.8。）
- 使用 12 列 Bento：KPI 5 卡、宽表 12 列、短卡 6 列；卡片玻璃、细边框、轻阴影。（2026-12-11 Folio 起由 §2.8 的连续账页取代：KPI 纵向 ledger，页面不再摆 Bento 卡。）
- 表格：无竖线、浅横线、数字右对齐；表头 12px muted。
- 卡片：1px hairline、圆角 12–16、玻璃 blur 16–20px；浮层才用重阴影。（Folio 正文卡降级为 hairline section，玻璃只留浮层。）

### 2.4 组件

- `ContextBar`、`ContextTree`、`EvidenceRail`、`ArtifactTray`、`CommandPalette`。
- `BentoCard`/`GlassPanel`：12 列网格、玻璃底、细边框；不同内容用 4/6/8/12 列，不把表格硬塞进 6 列。
- `DecisionCard`：结论、置信度、证据、反证、成本、认错条件。
- `MetricTile`：数字 + 口径 + 数据时点。
- `ResearchCard`：假设、样本、结果、反证、代码版本。
- 状态色只用于状态，不用于装饰。

### 2.5 文案与交付感

- 所有用户可见文案按“交付成品”写，不出现开发/迁移/内部状态语言：不写“旧 13 Tab 保留在此”“入口已装配”“待接入”“兼容模式已开启”这类实现说明。
- 旧入口如必须保留，用产品语言“兼容视图”并给一行用户理由；不把“我们没删代码”当卖点。
- 不用“研究入口已就绪”这类自证卡片；首屏用真实对象、真实数据时点与可用能力，不用占位卡证明功能存在。
- 空状态写“下一步能做什么”，不写“功能已完成/已注册”。
- 中英混排只保留用户会用的英文术语（Tushare、IPS、SAA/TAA、PDF），不写内部缩写。

### 2.6 设计参照

- 主参照 **Stripe**：金融级字阶、轻字重、负字距、清晰主次；只借排版纪律，不复制其蓝紫色。
- 辅助参照 **Ferrari**：画廊式留白、编辑感、少而重的标题；只借克制与节奏，不做汽车红。
- 结构参照用户提供的 Hanson 风格金融 dashboard 视频（`5947319e...mp4`）：左侧窄导航、顶部搜索、KPI 行 + 图表 + watchlist + news 的 Bento；只借布局与信息层级，不复制蓝紫深色，仍用暖米白/深墨/金。
- 不照搬任何模板的色板；色彩仍以 2.1 的暖米白/深墨/金为准。

### 2.7 动效与可访问性

- 动效 150–240ms，ease-out；只用于层级变化/确认，不做循环动画。
- 允许克制的粘性、视差与背景光晕：视差幅度 ≤ 14px，尊重 `prefers-reduced-motion`。
- 对比度：正文 ≥ 4.5:1；大字 ≥ 3:1；玻璃卡上的文字不得低于 4.5:1。
- 键盘可达；焦点环用 accent；不依赖颜色 alone。
- 色盲：涨跌同时用符号/文字（▲/▼ 或 +/-），不只靠红绿。
- Light/Dark 全页面走查；打印/PDF 用 Light。

### 2.8 2026-12-11 Folio 版式（视觉锚点由 §2.9 取代，左目录/连续文档/右证据/底抽屉结构保留）

- 新方向叫 **Folio（私人办公室案卷）**：左侧是案卷目录，中间是连续文档，右侧是页边证据，底部是作品抽屉；不再用顶部工作区 Tab，不再用一排独立玻璃卡。
- 工作区切换从顶栏移入左栏；顶栏只保留对象、数据时点、视图时点与命令面板；不向客户展示“时间窗”这类内部筛选参数。旧 Tab 路由继续保留，但用户可见入口只在左栏。
- 标题用 Noto Serif/宋体，正文/数据用 sans/mono；字号仍服从 2.4 的 12/13/14/16/18/22/30/38，标题可到 44px。
- 左侧目录是连续案卷索引，不是卡片墙：默认项无独立底色、无圆角卡片，仅当前项显示为轻卡片（细边框、6–8px 圆角、浅底 + 金色左脊）；禁止横向滚动；右侧证据项加 12–14px 内边距与行高，文字不贴框。正文卡片降级为 hairline section：去掉 16px 圆角、阴影与独立底色；KPI 改为纵向 ledger，数值右对齐；右侧证据栏改为窄栏 stacked ledger，不再堆卡。
- 演示模式：设置 `ASTOCK_ADVISOR_DEMO=1` 时，应用显式使用 `demo_advisor_context()` 的“示例家族”虚构资产，Today/Portfolio 显示演示提示；不配置账本时仍显示接入说明，不用 demo 冒充真实持仓。
- 色彩不变：暖米白纸、深墨字、低饱和金只做强调；不引入 Hanson 参考视频的蓝紫深色，只借其左侧窄导航、顶部搜索、KPI/图表/新闻层级。
- 参考：`ui-ux-pro-max` 的 Editorial/Financial Dashboard 规则、`frontend-design` 的“一个系统、每屏一个 section”约束、`taste-skill` 的 anti-slop 原则；结构参考用户视频 `5947319e...mp4`，不照搬色板。
- 验收：旧顶栏 Tab 不可见；左栏/中栏/右栏在 1440/1280/1024 不重叠；KPI 数值不截断；左侧目录无横向滚动、证据栏文字不贴框；研究页不再出现“13 个入口”自证卡；`ASTOCK_ADVISOR_DEMO=1` 可复现示例家族；截图走查通过；回归基线为 `tests/test_advisor_shell.py` + `tests/test_advisor_today.py` + `tests/test_advisor_research.py` = **153 passed**（2026-12-11 Calibration 后：64 + 32 + 57；`133` 是新增用例前的旧基线，`147` 是 Folio 基线，均不再作为验收数字）。

### 2.9 2026-12-11 校准台 Calibration Desk（取代 Folio 视觉锚点）

- 来源：`docs/advisor_ui_2_0_spec.md` v2.0（2026-12-11 通过）。Folio 的**结构**保留（左侧案卷目录 / 中间连续文档 / 右侧页边证据 / 底部作品抽屉、旧路由只从左栏进入），只替换视觉锚点：从“暖米白 + 深墨 + 金 + 衬线”的私人银行拟态，改为“冷纸 + 石墨 + 铜绿 + 测量标记”的校准台。
- **token（两套，全部以 CSS 变量在 `astock/advisor/design.py` 的 `_CALIBRATION_CSS` 落地，core 旧 token 名保留别名）**：
  - Light：`--ad-paper` #E9E7DF、`--ad-surface` #F3F1EA、`--ad-ink` #15181A、`--ad-ink-2` #565B58、`--ad-ink-3` #6B706B、`--ad-rule` #CFCDC2、`--ad-rule-strong` #A9A79B、`--ad-verdigris` #2E6A5E（对比 5.2:1）、`--ad-verdigris-deep` #245449、`--ad-seal` #B23A2E、`--ad-positive` #2F6B4F、`--ad-negative` #A8432F、`--ad-warning` #8A6A2F。
  - Dark：`--ad-paper` #0F1213、`--ad-surface` #171B1C、`--ad-ink` #E7E3D7、`--ad-ink-2` #A9AEA6、`--ad-ink-3` #8B918A、`--ad-rule` #2B3031、`--ad-rule-strong` #3D4344、`--ad-verdigris` #7FB3A4、`--ad-seal` #D9695A、`--ad-positive` #5FAF87、`--ad-negative` #D07A5F、`--ad-warning` #D6A45B。
- **字体**：页面标题、章节标题、正文、标签统一无衬线 `Instrument Sans` + `Noto Sans SC` / `Source Han Sans SC` fallback；报告印张与图录版式用 `Instrument Serif` + `Noto Serif SC`；数字、编号、时间、金额、ID、版号用 `IBM Plex Mono` / `JetBrains Mono`，tabular；**衬线不得出现在产品页标题与导航**。字阶：页面标题 `clamp(2.5rem, 3.2vw, 3.25rem)` / 1.02，报告标题 40–56 / 1.05，章节 20 / 1.2，正文 14 / 1.72，页边注 11.5 / 1.55，数字 13–32 / 1.1；正文行宽 ≤78 字符；中文 ≥12px；标题负字距 -0.02em。
- **形状**：结构面 `border-radius: 0`；仅状态 pill 与浮层可用小圆角；禁止玻璃、blur、渐变、阴影堆叠、彩色左脊、装饰性英文大写。用“发丝线、编号、测量标记”建立层级。
- **顶栏护照**：高度 56px，不再放工作区 Tab；对象 / 口径 / 数据时点 / 视图时点 / 信任状态（`本地缓存 · alpha 未证明`）/ 模式（`观察`）六字段，mono 11px 标签 + 13px 值；“⌘K / Ctrl K”命令入口；不出现“工作区”管理菜单。
- **左栏案卷目录**：88px（1280 为 72、1024 为 64），`案卷 / CASE SPINE` + `01 今日`…`06 报告`；当前项 2px 铜绿左脊 + 6% 铜绿底 + 编号变铜绿，无整框无阴影；其余项裸排；键盘 `1–6` 可达；不横向滚动。
- **文档页**：`PLATE 01/06 · 今日` 页眉（mono 11、muted）；标题 40–44px 无衬线 -0.02em；正文最大 720px；区块 01/02/03 编号 + 1px 顶线；KPI 为纵向 ledger，标签 12 / 数字 32 mono 右对齐 / 口径 11.5 行，发丝分隔；1440/1280/1024 不截断。证据栏 260px（1280 为 220）。
- **组件**：Decision 四拍（Frame → Contest → Red Team → Sign）、Research 工具架（标的 3 / 组合 2 / 信号 3 / 验证 5 = 4 组 13 能力）、右侧证据窄栏（260px，标签 11.5px ink-3、值 13px ink）、报告印张（Instrument Serif 正文）、Artifact Tray 底部抽屉、页脚 colophon（数据源 / 代码版本 / 最后同步 / alpha 未证明 / 不构成建议 / 不自动下单）。
- **文案**：领域术语可用（信号、反证、拥挤度、归因、净值、IPS、SAA/TAA、Ledger），不写“AI 已就绪 / 已接入 / 升级完成 / 工作区”等实现自证词；空状态写下一步能做什么。
- **验收（S1–S14）**：S1 旧顶栏 Tab 不可见，工作区切换只在左栏；S2 无白卡/玻璃/圆角/渐变；S3 1440/1280/1024 的 KPI 不截断、左中右不重叠；S4 Light/Dark 全量走查；S5 顶栏护照六字段；S6 标题无衬线、数字 mono；S7 正文最大 780px；S8 13 张 demo 重拍；S9 报告/导出是唯一衬线场景；S10 键盘可达；S11 对比度达标；S12 文案无实现自证；S13 `ASTOCK_ADVISOR_DEMO=1` 可复现；S14 回归基线 `tests/test_advisor_shell.py` + `tests/test_advisor_today.py` + `tests/test_advisor_research.py` = **153 passed**（2026-12-11 Calibration；64 + 32 + 57）。
- **迁移（P0–P5）**：P0 token/字体落 `design.py`；P1 shell 骨架（顶栏/目录/文档/证据/抽屉）；P2 六个工作区页；P3 13 张截图；P4 测试/ADR；P5 重复规则与非目标清理；`docs/advisor_ui_2_0_spec.md` 是唯一验收口径，2.1–2.8 与冲突处按 §2.9 执行。

## 3. 后果

- 正面：专业、私密、高端来自“结构 + 克制 + 证据”，不是金色装饰。
- 代价：需要重做 token/组件/截图；旧蓝白页面逐步迁移。
- 风险：金色过度会显俗；sans 轻字重过多会失去层级；必须靠字号/字距/留白建立层级，不能靠加粗。
- 验收：Light/Dark token 全落地、无硬编码蓝白；字号只用 12/13/14/16/18/22/30/38；Folio 左目录/中文档/右证据/底抽屉落地，玻璃只保留在浮层；左目录粘性、长文按文档流滚动；用户可见文案无迁移/内部状态语言；截图走查通过；对比度/键盘/色盲检查通过。

## 4. 非目标

- 不做“黑金暴发户”风、不做霓虹赛博、不做消费级插画、不做装饰性堆叠玻璃。
- 不以装饰牺牲信息密度与可读性；玻璃只做层级，不做主角。