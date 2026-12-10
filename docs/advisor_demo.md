# 示例家族 Demo 与视觉可访问性 QA

> 任务：`plan-20261207-007` · 里程碑 `ms-advisor` · 架构依据 `ADR-020`
>
> 本文同时承担三件事：**可复现的端到端 demo 说明**、**六工作区视觉/可访问性走查记录**、**90 秒演示脚本**。
> 所有截图都不是手绘稿，而是由 `tests/test_advisor_demo.py::capture_demo_screenshots` 启动真实 Gradio Advisor Shell、用 headless Chrome/Edge 逐页拍摄得到。

---

## 0. 结论速览

| 验收项 | 结论 | 证据 |
| --- | --- | --- |
| 示例家族 demo 走通 Today→Research→Decision→Memory→Report | ✅ 通过 | 离线链路测试 16 项；截图 01–13；决策真实写入临时 ledger |
| Light/Dark 截图走查 | ✅ 通过（5 条观察项已修 4 条，1 条书面接受） | 12 张桌面截图（6 工作区 × 2 主题）+ 移动端 1 张 390×844 视口图 |
| 移动端确认流 | ✅ 可用 | `13-mobile-decision-confirm.png`：390×844 视口，确认人必填，确认后状态含「已确认并写入 ledger」 |
| 字体回退 | ✅ 通过 | token 栈：思源宋体/宋体 → Noto Serif CJK → Songti SC → SimSun；无 display 字体依赖 |
| 对比度 | ✅ 通过（AA） | 正文/次级/弱化/强调全部 ≥ 4.5:1；warning 3.78:1 仅用于大号标签（AA 大字 3:1） |
| 键盘 | ✅ 通过（DOM 实测） | capture 中 19 次 Tab 到达 `#ad-decision-confirm`；无正向 tabindex；焦点环 solid 3px；支持 `prefers-reduced-motion` |
| 色盲 | ✅ 通过（文字冗余） | 状态均带文字（「偏离/在轨」「已确认」），数字带正负号；未仅靠红绿区分 |
| 出版级截图 + 90 秒脚本 | ✅ 产出 | `docs/advisor-demo/` 13 张 PNG + `manifest.json`（含 keyboard 审计）；脚本见第 6 节 |

**一句话**：链路、主题、移动确认、对比度与键盘均可用；5 条走查观察项中 5.1–5.4 已修复，5.5 的重复脚注已修、空图表按「未运行体检」占位书面接受，不影响功能验收。

---

## 1. 示例家族（虚构）

| 项目 | 值 |
| --- | --- |
| 家庭 | 陈先生家庭（虚构，仅用于演示） |
| 风险画像 | 稳健偏平衡；IPS 目标收益 7.00%，最大回撤 12% |
| 净资产 | ¥5,689,000 |
| 证券市值 | ¥5,101,500（6 只证券，占净资产 89.67%） |
| 现金 | ¥587,500（3 个现金账户，折算 CNY） |
| 目标 | 家庭流动性、退休储备、子女教育 |
| 数据时点 | 2026-12-04（demo 快照，不接实时行情） |
| 视图时点 | 01/07 为构建期固定值 2026-12-10 18:30；02–06、08–12 在切换工作区后按运行时刷新，13 为确认时运行时值，逐图记录见 `manifest.json` |

示例 brief 的 `decision_id` 固定为 `dec-demo-20261210`，确认人固定为「示例家族·陈先生」，便于截图与脚本逐字对齐。所有数字来自 `astock.advisor.ips.demo_advisor_context()` 与 `astock.advisor.demo_market_snapshot()`，不依赖网络。

---

## 2. 运行与重拍

### 2.1 只跑离线验收（不启动浏览器）

```powershell
$env:PYTHONPATH=(Get-Location).Path
.venv\Scripts\python.exe -m pytest tests/test_advisor_demo.py -q -m "not ui"
```

### 2.2 重拍全部截图（需要本机 Chrome 或 Edge）

```powershell
$env:PYTHONPATH=(Get-Location).Path
$env:ADVISOR_DEMO_CAPTURE='1'
.venv\Scripts\python.exe -m pytest tests/test_advisor_demo.py -q -m ui --timeout=600
```

重拍会：

1. 在系统临时目录建 `ledger.db` 与浏览器 profile（不碰用户真实数据，结束后 `rmtree` 并恢复 `DB_PATH`/`ASTOCK_DB_PATH`）；
2. 预置 `dec-demo-20261209` 一条历史决策，保证 Memory/Report 首屏非空；
3. 启动 `app.build_advisor_shell(...)` + headless 浏览器；
4. 按「Light 5 页（今日/组合/研究/决策/报告）→ 移动端 390×844 确认 → Memory 刷新 → Dark 6 页」顺序截图；
5. 在临时目录写 `manifest.json`（文件名、工作区、主题、尺寸、`full_page`、`view_time`、字节数、生成时间、keyboard 审计、memory 内容断言），成功后一次性替换 `docs/advisor-demo/`，失败保留旧图。

> 「视图时点」不是全站单值：01/07 保持构建期固定值 `2026-12-10 18:30` 便于对照；切换过工作区的 02–06/08–12 与移动图 13 会按运行时刷新（这是常驻进程避免停在启动时刻的既定行为）。`manifest.json` 每条截图都记录实际 `view_time`，对外引用以该字段为准；`data_as_of` 固定为 2026-12-04。移动图是 390×844 视口图（`full_page: false`），不是整页长图。

### 2.3 手工演示

```powershell
.venv\Scripts\python.exe -c "import app; app.main()"
```

进入 **Advisor** 后按 `今日 → 研究 → 决策 → 记忆 → 报告` 顺序走即可。决策页必须填写「确认人」再点「确认并写入 Ledger」；系统只记账，不会下单。

---

## 3. 端到端链路

| 步骤 | 页面 | 截图（Light / Dark） | 演示要点 |
| --- | --- | --- | --- |
| 1 | 今日 | [01](advisor-demo/01-today-light.png) / [07](advisor-demo/07-today-dark.png) | 一屏总览、目标缺口、今日 3 件事、证据索引 |
| 2 | 研究 | [03](advisor-demo/03-research-light.png) / [09](advisor-demo/09-research-dark.png) | 13 项研究能力入口；结论只留在研究区，不自动进决策 |
| 3 | 决策 | [04](advisor-demo/04-decision-light.png) / [10](advisor-demo/10-decision-dark.png) | Brief JSON → 预览 → 填确认人 → 写 Ledger；`executed=False` |
| 4 | 记忆 | [05](advisor-demo/05-memory-light.png) / [11](advisor-demo/11-memory-dark.png) | 读到刚写入的 `dec-demo-20261210`，确认人/时间/结果可追溯 |
| 5 | 报告 | [06](advisor-demo/06-reports-light.png) / [12](advisor-demo/12-reports-dark.png) | 季报引用同一份 briefing/portfolio/memory |

补充两张组合页：[02 组合 Light](advisor-demo/02-portfolio-light.png) · [08 组合 Dark](advisor-demo/08-portfolio-dark.png)。移动端：[13 确认流](advisor-demo/13-mobile-decision-confirm.png)。

### 3.1 今日

![今日驾驶舱 · Light](advisor-demo/01-today-light.png)

- 顶部对象/时间窗/数据时点/视图时点四件套固定可见，避免「这张图是什么时候的」。
- 目标缺口表同时给「进度、缺口、剩余年数、所需年化、状态」，状态用文字而非只靠颜色。
- 「今日 3 件事」每条都有 **为什么 / 下一步 / 入口 / 证据**，可直接跳决策。

### 3.2 研究

![研究工作区 · Light](advisor-demo/03-research-light.png)

- 13 项能力全部保留在 Research，研究结论不直接生成 Decision。
- 页面明确写「尚未运行具体研究时不做任何判断」，避免把入口当结论。

### 3.3 决策

![决策室 · Light](advisor-demo/04-decision-light.png)

- Brief 是结构化 JSON，可编辑；「预览 Brief」先看人话，再确认。
- 确认人必填；未确认前状态明确写「尚未确认。确认前请核对证据、概率、成本与认错条件。」
- 确认动作只写 ledger 与 memory，`executed=False`，页面与文案都不承诺下单。

### 3.4 记忆

![记忆 · Light](advisor-demo/05-memory-light.png)

- 同时展示「系统整理的事实」与「决策账本」；刚确认的 `dec-demo-20261210` 出现在账本里。
- 记忆可手动刷新，刷新只重读 ledger，不修改历史。

### 3.5 报告

![报告 · Light](advisor-demo/06-reports-light.png)

- 季报复用同一份 briefing/portfolio/memory，避免「截图一套、报告另一套」。
- 报告开头即标注数据时点、来源与「非投资建议」。

---

## 4. 视觉与可访问性走查

### 4.1 Light / Dark

- 两套主题使用同一组语义 token（surface / text / accent / positive / negative / warning / info），不是简单反色。
- 桌面 1440×1000 下 6 个工作区均无横向滚动；表格在窄屏内换行而非溢出。
- Dark 下边框、表头、代码块、证据栏均保持层级；没有出现「黑底黑字」或纯白卡片突兀跳色。
- 主题切换入口在页头，刷新后保持（localStorage）。

| Light | Dark |
| --- | --- |
| ![今日 Light](advisor-demo/01-today-light.png) | ![今日 Dark](advisor-demo/07-today-dark.png) |

### 4.2 字体回退

- 宋体栈：`"Source Han Serif SC", "Noto Serif SC", "Songti SC", "STSong", "SimSun", serif`。
- 无 display 字体阻塞；系统缺字体时回退到本机宋体，版式不塌。
- 数字/代码使用等宽栈，`decision_id`、金额、日期不会因比例字体错位。
- 测试 `test_design_tokens_cover_light_dark_and_font_fallbacks` 锁定三类字体栈必须存在。

### 4.3 对比度（WCAG 2.1 AA）

对 surface 背景实测（脚本 `contrast_ratio`，与 `test_contrast_pairs_pass_wcag_aa` 同源）：

| Token | Light | Dark | 用途 | 判定 |
| --- | ---: | ---: | --- | --- |
| `text_primary` | 16.42 | 14.30 | 正文/标题 | AA / AAA |
| `text_secondary` | 6.68 | 8.28 | 次级说明 | AA |
| `text_muted` | 5.38 | 5.95 | 时间戳/脚注 | AA |
| `accent` | 4.71 | 7.20 | 链接/选中 | AA |
| `positive` | 5.94 | 6.81 | 正向 | AA |
| `negative` | 6.51 | 5.57 | 风险 | AA |
| `warning` | 3.78 | 7.51 | 仅大号标签/徽标 | AA 大字（3:1） |
| `info` | 6.64 | 6.55 | 提示 | AA |

> 说明：Light 的 `warning` 3.78:1 不满足普通正文 4.5:1，因此只允许用于 ≥18.66px 粗体或 ≥24px 的标签；普通正文如需警示，使用 `negative` 或加粗放大。该约束已写入测试注释，后续改色需同步改测试。

### 4.4 键盘

- 所有交互元素都是原生 `button` / `input[type=radio]` / `textarea`，Tab 顺序跟随 DOM，无 `tabindex` 正向劫持。
- `:focus-visible` 统一实线焦点环；capture 实测确认按钮聚焦时 `outline: solid 3px`，鼠标点击不显示、键盘操作显示。
- 决策确认是「填确认人 → 点按钮」两步，Tab 可完整到达；capture 的 `manifest.keyboard` 记录 19 步、`confirm_reachable=true`、`positive_tabindex=[]`。
- `prefers-reduced-motion: reduce` 下关闭过渡动画。
- 未做 NVDA/VoiceOver 逐控件朗读实测；本轮只做 DOM/Tab/焦点与对比度实测，完整读屏与 WCAG 全量审计的范围限制见 5.5 末段。

### 4.5 色盲

- 不用红/绿单独承载语义：风险写「低/中/高」，目标写「偏离/在轨」，决策写「已确认/尚未确认」。
- 数字带 `+/-` 与千分位，涨跌不依赖颜色。
- 设计 token 已预留 `DIRECTION_MARKS = {up: "▲", down: "▼", flat: "◆"}`，但当前渲染尚未接入；接入前以文字与符号数字作为冗余。
- 灰度打印/色盲模拟下，表头、分隔线、状态文字仍可区分。

### 4.6 移动端确认流（390×844 视口）

![移动端确认流](advisor-demo/13-mobile-decision-confirm.png)

- 页头对象/时间窗、工作区单选、模式单选纵向堆叠，无横向滚动。
- `max-width: 720px` 时隐藏 9 项上下文树，确认卡直接进入首屏；工作区/模式单选仍可切换。
- 决策卡在窄屏改为单列：Brief → 加载示例 → 预览 → 确认按钮 → 确认人。
- 确认后状态逐字显示 `dec-demo-20261210`、确认人、`executed=False`，并提示「系统只记录决策，不自动下单」。
- 证据栏移动到决策卡之后，不再与正文抢宽度；截图为视口图，状态与焦点环同屏可见。

---

## 5. 走查观察项处置（评审 rev-20261210-005）

| # | 观察 | 处置 | 证据 |
| --- | --- | --- | --- |
| 5.1 | 上下文树分组名与工作区同名：`研究/研究`、`报告/报告` | ✅ 已修：分组名改「研究工作台 / 决策与记忆 / 报告与复盘」 | `astock/advisor/shell.py::_TREE_GROUPS`；[01](advisor-demo/01-today-light.png) |
| 5.2 | 表格「来源」列偏窄，`demo` 被拆成 `dem o` | ✅ 已修：第 4 列短值 `white-space: nowrap` | `astock/advisor/design.py`；[01](advisor-demo/01-today-light.png) |
| 5.3 | 证据栏固定写「Tushare（唯一数据源）」，demo 下易误读 | ✅ 已修：`source` 动态渲染，demo 显示「本地示例快照（demo，非实时）」 | `astock/advisor/shell.py::ContextState.source`；[01](advisor-demo/01-today-light.png) |
| 5.4 | 移动端上下文树占约 900px，决策卡被推到第二屏 | ✅ 已修：`max-width: 720px` 隐藏上下文树 | `astock/advisor/design.py`；[13](advisor-demo/13-mobile-decision-confirm.png) |
| 5.5 | 研究页免责声明重复两次；图表区无数据时空白 | ✅ 脚注已去重；⬜ 空图表接受为「未运行体检」占位 | `astock/advisor/research.py`；[03](advisor-demo/03-research-light.png) |

**5.5 空图表书面接受**：研究页首屏在未点「体检」时不伪造图表，保留空白图表容器作为操作提示；发布接受，负责人鱼鱼（开发 Agent），日期 2026-12-10，后续 UI polish 再补「运行体检后生成」占位文案。接受理由：补占位不改变研究结论，当前优先保证「未运行不判断」的诚实边界。

**范围限制（读屏/完整 WCAG）**：本轮键盘证据来自 headless Chrome 的 DOM Tab 序列（`manifest.keyboard`）与焦点环样式实测；未做 NVDA/VoiceOver 逐控件朗读、屏幕阅读器语义树、200% 缩放/重排、完整 WCAG 2.2 AA 全量审计。上述为后续独立可访问性审计项，不在本 demo 的发布声明内。

以上处置均不改变链路与确认行为；P1 键盘/确认人/数据出处问题已在同轮修复。

---

## 6. 90 秒演示脚本

> 语速按每分钟约 260 字设计；括号内是操作，正文是旁白。建议 1440×1000 录屏，Light 主题，提前打开「今日」。

| 时间 | 画面/操作 | 旁白 |
| --- | --- | --- |
| 0:00–0:08 | 停在「今日」顶部 | 这是一个虚构的「示例家族」：净资产 569 万，目标是流动性、退休和子女教育。今天，我们只做一件事——把一次投资决策走完。 |
| 0:08–0:20 | 指向一屏总览与目标缺口 | 首页先回答「现在怎么样」：证券 510 万、现金 58.7 万，流动性目标还差 159 万，所需年化 338%，明显偏离。 |
| 0:20–0:30 | 滚到「今日 3 件事」 | 系统不给买卖建议，只给三件可执行的事。第一件：复核流动性目标的资金安排，入口直接跳到决策。 |
| 0:30–0:42 | 切「研究」 | 研究区保留 13 项能力：标的、组合、简报、选股、自选、AI 对话、多周期……研究结论只留在研究区，不会自动变成决策。 |
| 0:42–0:58 | 切「决策」，展示 Brief → 预览 | 决策室把问题写成结构化 Brief：选项、证据、概率、成本、认错条件。先预览人话，再决定要不要确认。 |
| 0:58–1:08 | 填确认人「示例家族·陈先生」，点「确认并写入 Ledger」 | 确认人必填。点击后只写账本和记忆，`executed` 永远是 false——系统不下单。 |
| 1:08–1:18 | 切「记忆」，指向 `dec-demo-20261210` | 记忆里立刻出现这条决策：谁确认的、什么时候、结果是什么。历史可追溯，但不能改写。 |
| 1:18–1:27 | 切「报告」 | 季报复用同一份今日、组合和记忆，不需要二次录入；数据时点、来源、非投资建议都在页面上。 |
| 1:27–1:30 | 回到「今日」 | 从今天到研究、决策、记忆、报告，一条闭环。它不替你赚钱，只帮我把决策做得更有据可查。 |

**录制提示**

- 0:42 之前不要打开 JSON 全文，避免画面文字过密；只展示标题、选项和「预览 Brief」按钮。
- 移动端补镜（可选，5 秒）：390×844 下重复「填确认人 → 确认 → 已确认」。
- 结尾字幕固定：「示例数据，非投资建议；历史数据不代表未来表现。」

---

## 7. 证据与复现

| 证据 | 位置 |
| --- | --- |
| 离线行为测试（16 项） | `tests/test_advisor_demo.py` |
| 截图捕获测试（1 项，`-m ui`） | `tests/test_advisor_demo.py::test_capture_advisor_demo_screenshots` |
| 截图与清单 | `docs/advisor-demo/01-*.png` … `13-*.png`、`manifest.json` |
| 键盘审计 | `manifest.json` → `keyboard`（19 步、无正向 tabindex、solid 3px 焦点环） |
| 视觉 token / 对比度实现 | `astock/advisor/design.py` |
| 工作区与确认写账本 | `astock/advisor/shell.py`、`astock/advisor/decision.py` |
| 研究区脚注去重 | `astock/advisor/research.py` |

**最近一次实测（2026-12-10）**

```text
pytest tests/test_advisor_demo.py -q -m "not ui"          → 16 passed, 1 deselected in 2.07s
pytest tests/test_advisor_demo.py -q -m ui --timeout=600  → 1 passed in 54.46s
pytest tests -k advisor -q -m "not ui"                    → 257 passed, 1374 deselected in 69.28s
mypy tests/test_advisor_demo.py --config-file mypy.ini    → Success: no issues found
ruff check astock/advisor/{shell,design,research}.py tests/test_advisor_demo.py → All checks passed
```

---

## 8. 声明

- 「示例家族」为虚构人物与虚构持仓，仅用于产品演示与面试材料。
- 所有数据为本地示例快照，不构成投资建议，不代表真实收益。
- 决策确认只写本地 ledger，不连接券商、不自动下单、不托管资金。
- 截图可对外使用；引用时请保留页脚免责声明与数据时点。
