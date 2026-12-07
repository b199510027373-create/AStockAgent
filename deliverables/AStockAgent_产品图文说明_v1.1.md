# AStockAgent 产品图文说明 v1.3

> 版本：v1.3（2026-12-02，文件名沿用 v1.1） · 对应产品快照：[docs/AStockAgent_product_snapshot_v1.3.md](../docs/AStockAgent_product_snapshot_v1.3.md)
> 数字源：[deliverables/product_facts_20261201.json](product_facts_20261201.json)（2026-12-01 20:01 采集）
> 截图：全部来自 2026-12-01 真实运行界面（Edge + CDP，1680×1050 / 宽屏 2200×1100），非原型图、非合成图；PDF 同名 v1.3，每个功能一张整幅截图。
> 性质：研究工具说明，不构成投资建议。**alpha 尚未证明。**

---

## 0. 一页速览

| 维度 | 2026-12-07 实测 |
| --- | --- |
| 入口 | `http://127.0.0.1:7861`，13 个 Tab，本地单用户 |
| 股票池 | `stocks.csv` 49 只 |
| 推荐台账 | 83 个批次 / 408 条推荐 / 1070 条证据 / 855 条跟踪记录（SQLite） |
| 最新批次 | `rec_20261207T164511_1f0fe7af`，数据截止 2026-12-07，可成交 2026-12-08 |
| 实盘样本 | 20/20 个交易日（T+1 门槛已达标，T+1 仍不显著） |
| 跟踪净值 | 52 批 / 65 个交易日，Top5 +8.33% vs 沪深300 -12.45%，超额 +20.78pp（非 alpha 证据） |
| 统计判读 | T+1 18 日结算：Top2−其余 +0.23pp，NW p=0.5301（不显著）；T+5 独立 2.8 / T+20 独立 1.0，p 隐藏 |

一句话：它把「看单股 → 选股 → 每日推荐 → 跟踪 → 导出」做成可复现的研究流程；AI 只做归因和文本解释，不改变量化排序，也不替用户下结论。

---

## 1. 定位与用户

**给谁用**

- 想每天快速过一遍自选池、又不想在 Excel/终端之间来回切的研究者；
- 需要「推荐 + 证据 + 可追溯 run_id」而不是一句「买入」的量化初学者；
- 面试/答辩场景，需要展示工程闭环（数据 → 打分 → 台账 → 统计 → 边界）的候选人。

**解决什么**

- 把行情、公告、研报、新闻、政策统一到一次推荐里，并保留证据链；
- 用 SQLite 台账固定 `run_id / data_as_of / tradable_from`，让「哪天推荐的、按哪天数据、什么时候能买」可回溯；
- 用 T+1/5/20 跟踪与显著性检验，明确告诉用户「现在还不能下结论」。

**不做什么**

- 不接入券商、不自动下单、不做资金分配建议；
- 不承诺 alpha，不把回测/跟踪的区间收益包装成「策略有效」；
- 不做多用户、不做云端多租户；`.env` 与本地 `data/` 不入库。

---

## 2. 产品结构

13 个 Tab 按使用频率分四组：

| 分组 | Tab | 作用 |
| --- | --- | --- |
| 看 | 🔍 单股、📊 组合、📰 简报、📈 多周期 | 单股体检、组合净值/相关性、自选简报、日/周/月/季与分钟 K 线 |
| 选 | 🎯 选股、📋 自选 | 多条件过滤 49 只自选池，导出 CSV；维护 stocks.csv |
| 推 | 📰 每日推荐、📈 推荐跟踪 | 技术 65% + 事件 35% 生成 Top5；T+1/5/20 结算与显著性 |
| 研 | 🧪 参数优化、📊 因子 IC、🧪 策略实验室、🧪 回测 | MA 网格 + 连续持仓 WF、11 因子 RankIC、多标的 WF、A 股规则回测 |

![逻辑架构](architecture.png)

分层要点（详见 ADR-002/003/009/010）：

- **UI 只做装配**：Gradio 不直接拼 payload、不自己算统计；
- **用例层统一返回** `RunResult(run_id, status, payload, diagnostics)`，生成与历史读取共用一条路径；
- **SQLite 是事实源**：`runs / items / evidence / jobs / tracking`，JSON 归档仍保留但不再作为 UI 主读源；
- **统计单点**：Newey-West、Student-t、有效独立样本、BH 全部走 `astock/stats.py`；
- **LLM 只解释**：DeepSeek 不参与排序、不改 confidence，没有 LLM 时走规则理由。

---

## 3. 三个工作流（可照着做）

### 工作流 A：启动与日常

1. 双击 `start_app.bat`，或 `.venv\Scripts\python.exe app.py`；
2. 浏览器打开 `http://127.0.0.1:7861`，看到 13 个 Tab（截图 01）；
3. 需要自动推荐时，保持应用运行（交易日 16:40 触发），或单独运行 `start_scheduler.bat`；
4. 首次运行会为 49 只股票拉 3 年日线（约 30–60 秒），之后走 `cache/` parquet。

![首页 13 个 Tab](screenshots/01_home.png)

### 工作流 B：选股 → 每日推荐

1. 「🎯 选股」勾选条件（MA5>MA20、RSI 30–70、MACD positive、VR 40–150 等），点「🚀 筛选」；
2. 结果表 49 行，含收盘/MA5/RSI/MACD/CCI/VR/PSY，可「📥 下载CSV」；
3. 切到「📰 每日推荐」，点「加载最近一次（SQLite）」（或「生成今日推荐」）；
4. 顶部横幅先给样本状态：`T+5 实盘样本 10 个交易日 · 独立窗口≈2 · 有效独立样本 2.0 · p 隐藏`；
5. 抬头核对 `数据截止 2026-12-01 / 可成交起点 2026-12-02 / 生成时间 16:46`；
6. 5 只候选各带技术面、逻辑、催化、风险；展开「证据链」看公告/研报/新闻/政策原文链接；
7. 下载 CSV/JSON，或「查看推荐详情 / 批次复盘 / 导出单批简报」。

![选股条件](screenshots/03_screening_conditions.png)

![选股结果（49 行）](screenshots/03_screening.png)

![每日推荐抬头：数据时点](screenshots/04_recommendation_header.png)

![每日推荐 Top5](screenshots/04_recommendation.png)

![证据链](screenshots/05_recommendation_evidence.png)

### 工作流 C：图表、跟踪与导出

1. 「📈 多周期」输入 `600519.SH`，选「近3年 / 单图叠加 / 日线」，勾 MA5/20/60/120；
2. 状态行核对 `725 根日线 / 前复权 / 2023-12-04 ~ 2026-12-01`，再点「生成图表」；
3. 「📈 推荐跟踪」点「刷新跟踪」，首屏读组合净值：52 批 / 65 个交易日，Top5 +8.33% vs 沪深300 -12.45%，超额 +20.78pp；
4. 同一页折叠区可看平均超额表与逐条记录；注意页内提示「批次不足 20 个时只是跟踪记录，不构成 alpha 证据」；
5. 导出：推荐页「下载结果（CSV / JSON）」得到 `recommend_20261201_164606_605abed8.csv`（1.6 KB）与 `.json`（70.4 KB）；「导出单批简报」生成单批 Markdown。

![多周期 K 线](screenshots/07_multiperiod.png)

![推荐跟踪净值](screenshots/08_tracking.png)

![CSV / JSON 导出](screenshots/06_export.png)

---

## 4. 功能效果：13 个 Tab 的真实输出

> 每张图都来自 2026-12-01 本机运行的同一套界面；「这次实际结果」列是点击后真实产生的数字，不是示意图。
> 研究型三个 Tab 若长时间不刷新页面会复用旧会话的进度条，重开页面即可回填；下表三张图均为重载后同一界面实跑的结果。

| # | Tab | 真实截图 | 这次实际结果 |
| --- | --- | --- | --- |
| 1 | 单股 | [02_single_stock.png](screenshots/02_single_stock.png) | 截至 2026-12-01 收盘 1481.06，MA5/20/60 = 1472.6/1452.3/1352.4，RSI 62.1；AI 只陈述事实 |
| 2 | 组合 | [09_portfolio.png](screenshots/09_portfolio.png) | 3 只持仓健康度 6.0/10，集中度 40%、前两大 75%，AI 给 5 条风险与结论建议表 |
| 3 | 简报 | [10_briefing.png](screenshots/10_briefing.png) | 49 只技术面速览表（收盘/MA/RSI/状态）+ 横向对比 + 数据事实小结 |
| 4 | 选股 | [03_screening_conditions.png](screenshots/03_screening_conditions.png) · [03_screening.png](screenshots/03_screening.png) | 8 类条件可组合；默认条件返回 49 行，可下载 CSV |
| 5 | 自选 | [11_watchlist.png](screenshots/11_watchlist.png) | 49 只代码即选股/简报/推荐的默认池，增删回写 `stocks.csv` |
| 6 | AI 对话 | [12_ai_chat.png](screenshots/12_ai_chat.png) | 函数调用 trace（kline/indicator）+ K 线图 + 结论；图表可导出 HTML/PNG |
| 7 | 多周期 | [07_multiperiod.png](screenshots/07_multiperiod.png) | 600519.SH 近 3 年 725 根日线叠加 MA5/20/60/120，状态行标注前复权与区间 |
| 8 | 每日推荐 | [04_recommendation_header.png](screenshots/04_recommendation_header.png) · [04_recommendation.png](screenshots/04_recommendation.png) | 数据截止 2026-12-01 / 可成交 2026-12-02 / 生成 16:46；Top5 + 组合层约束 |
| 9 | 推荐跟踪 | [08_tracking.png](screenshots/08_tracking.png) | 52 批 / 65 个交易日，Top5 累计 +8.33% vs 沪深300 -12.45%，超额 +20.78pp（区间拼接，非 alpha） |
| 10 | 参数优化 | [13_optimize.png](screenshots/13_optimize.png) | 3 年 6 组网格 + 5 窗口 WF：全样本最优 fast=3/slow=10（夏普 -0.06），样本外累计 -6.74%、超额 -11.23% |
| 11 | 因子 IC | [14_factor_ic.png](screenshots/14_factor_ic.png) | 49 只自选池 / 1 年 / T+5：1760 行、缺失率 0.0%、36 个 IC 日；11 因子 BH 后均不显著（Amihud p=0.1615，BH 0.7213） |
| 12 | 策略实验室 | [15_strategy_lab.png](screenshots/15_strategy_lab.png) | 3 只标的 MACD 多标的 WF（各 5 窗口）：等权样本外 -1.65%，沪深300 +8.35%，超额 -10.00% |
| 13 | 回测 | [16_backtest.png](screenshots/16_backtest.png) | 600519.SH MA5/20 三年 725 根日线、23 笔交易，累计 -24.85%、回撤 -36.01%、Alpha -12.08% |

## 5. 架构图

![AStockAgent 逻辑架构](architecture.png)

- **用户层**：Gradio Web UI，13 个 Tab；
- **应用编排层**：行情/图表、推荐编排、跟踪/研究、回测/优化、AI 对话；
- **领域能力层**：data/indicators、events、recommend、track、research、universe；
- **基础设施层**：TushareClient（`trust_env=False` 绕系统代理）、Parquet 缓存、LLM Client、配置与状态（`data/recommendations/`、`scheduler_state`）；
- **外部服务**：Tushare 代理（daily/stk_mins/anns_d/report_rc/research_report/npr/news/major_news）、DeepSeek API（只解释）。

数据方向：外部服务 → 基础设施 → 领域能力 → 应用编排 → UI；推荐结果落 `data/recommendations/`，供跟踪与 AI 对话复用。

---

## 6. 能力边界（必须与结论一起读）

### 6.1 alpha 未证明

- 实盘样本 **20/20** 个交易日，**T+1 门槛已达标**；达标只代表「可以开始检验」，不代表有效。
- T+1：18 个已结算交易日，Top2−其余 **+0.23pp**，Newey-West p=**0.5301**，不显著。
- T+5：14 日结算，−0.15pp，有效独立样本 2.8，p 隐藏；T+20：3 日结算，+0.39pp，有效独立样本 1.0，p 隐藏。
- 跟踪页 +20.78pp 是 **52 个批次的区间拼接**，不计交易成本、不含隔夜跳空，不能当作样本外 alpha。
- 论文侧：`docs/thesis_product_fact_source_v1.json` 的 gate-thesis-005/006 未关闭；缩减版 v3 五层 IC 为正但不显著（IC t 0.22–0.52），对外材料只能标「工作稿」，只引用 citable 条目。

### 6.2 最新交易日案例（2026-12-07）

只保留最新一个交易日，用来走通「数据 → 打分 → 推荐 → 证据 → 导出」；历史区间的统计见 6.1。

| 字段 | 值 |
| --- | --- |
| 数据截止 | 2026-12-07 收盘 |
| 可成交起点 | 2026-12-08 开盘 |
| 生成时间 / 来源 | 2026-12-07 16:46 / live |
| run_id | 
ec_20261207T164511_1f0fe7af |
| 候选池 / 输出 | 49 只自选池 → 15 只候选 → Top5 |
| 导出 | CSV 1.5 KB / JSON 69.9 KB，均带 run_id |

| 排名 | 代码 | 名称 | 行业 | 综合 | 技术 | 事件 | 20 日 | RSI |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 000858.SZ | 五粮液 | 白酒 | 88.7 | 98.7 | 70.1 | +2.8% | 67.1 |
| 2 | 000333.SZ | 美的集团 | 家用电器 | 82.9 | 92.5 | 65.1 | +5.5% | 62.9 |
| 3 | 601318.SH | 中国平安 | 保险 | 80.3 | 96.9 | 50.0 | +1.8% | 57.5 |
| 4 | 688981.SH | 中芯国际 | 半导体 | 79.8 | 89.4 | 62.0 | +16.7% | 57.4 |
| 5 | 000651.SZ | 格力电器 | 家用电器 | 79.4 | 85.6 | 67.9 | +4.9% | 63.6 |

![最新一批实盘](screenshots/20_latest_recommendation.png)

*图 10 2026-12-07 推荐：抬头（数据截止 / 可成交 / 生成时间）+ Top5 技术面、逻辑、催化、风险 + 组合层约束。*

![最新一批证据链](screenshots/21_latest_evidence.png)

*图 11 同一批次证据链：5 只候选 3–9 条公告/研报/新闻/政策，带日期与来源；底部为 CSV / JSON 导出。*

**读法**：综合 = 0.65×技术 + 0.35×事件；技术分由绝对规则分与候选池排名混合（0.45/0.55）。五粮液技术分 98.7 但事件分仅 70.1，中芯国际 20 日 +16.7% 属高波动区间——差异直接体现在「风险」字段。

### 6.3 数据与口径

- 数据源：单一 Tushare 代理（日线/分钟/公告/研报/新闻/政策/指数/日历），无备用源；失败会显示 failed/degraded，不伪装成功。
- 复权：日线默认前复权（qfq），跟踪按 qfq 收盘计价，批次间按「收盘 → 开盘」拼接。
- 股票池：49 只自选池；PIT 指数池仅用于因子 IC 研究，不外推到全 A。
- 行业：2021-12-13 前 SW2014 L1、之后 SW2021 L1，跨版本边界未精确校准。

### 6.4 已知缺口与缺陷

- 事件分权重来自规则标签的网格搜索（`synthetic_labels_grid_search`，153 条 / 51 case），**不是独立人工标注**；只能当排序先验，不能当有效性证明。
- 「同行业最多 2 只」是硬约束，会改变纯分数排序。
- 推荐详情页存在「20 日 +295.00%」的百分比重复放大显示缺陷（同页表格 +2.9% 正确），已记录待修。
- 推荐页「生成」走实时流水线、「历史读取」走 ledger，两条路径尚未完全统一。
- 调度器内嵌数据健康夜间任务尚未合入，当前用系统计划任务（`tools/data_health`）。

---

## 7. 路线图

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| 已完成 | 台账/契约/调度幂等/推荐跟踪净值/无 alpha 横幅/板块规则/事件分校准 | 2026-11 |
| 本阶段 | 产品图文说明、PDF、面试教学、GitHub 文案；真实截图与可复现自测 | 2026-12-01 |
| 下一步 | GitHub 密钥/历史清理（plan-20261201-002）；实盘样本达到 20 个交易日后的复核；推荐详情百分比修复；生成/历史读取统一 | 待排期 |
| 之后 | 数据健康夜间任务内嵌调度（plan-20261128-004，目标 2026-12-15）；因子池扩展前先修 PIT/统计 | 计划中 |

---

## 8. 可复现自测（2026-12-07 实测）

> 环境：Windows 10/11，Python 3.13.5（`.venv`），Edge；`.env` 已配置 Tushare/DeepSeek。命令均在仓库根目录执行。

**T1 启动**

```powershell
.venv\Scripts\python.exe app.py
# 另开终端
(Invoke-WebRequest http://127.0.0.1:7861 -UseBasicParsing).StatusCode   # 期望 200
```

预期：页面标题「AStockAgent 智能投顾（全功能·全指标·真实请求）」，13 个 Tab。

**T2 选股**

1. 点「🎯 选股」→「🚀 筛选」；
2. 预期结果表 49 行数据（默认勾选条件下），首行 `600519.SH 1481.06 1472.6 62.1 ...`；
3. 点「📥 下载CSV」，浏览器应下载约 2.4 KB 的 `filtered_stocks.csv`。

**T3 推荐**

1. 点「📰 每日推荐」→「加载最近一次（SQLite）」；
2. 预期抬头：`每日推荐 · 2026-12-07`、`数据截止 2026-12-07 收盘`、`可成交起点 2026-12-08 开盘`、`run_id rec_20261207T164511_1f0fe7af`；
3. 预期 Top5：五粮液 88.7 / 美的集团 82.9 / 中国平安 80.3 / 中芯国际 79.8 / 格力电器 79.4；
4. 展开「证据链」，每只股票 4–6 条，带日期与来源（公告/研报/新闻/政策）。

**T4 图表**

1. 点「📈 多周期」，输入 `600519.SH`，选「近3年」「单图叠加」「日线」，勾 MA5/20/60/120；
2. 预期状态行：`725 根日线 / 周线 155 根 / 月线 37 根 / 季线 13 根 · 前复权 · 2023-12-04 ~ 2026-12-07`；
3. 点「生成图表」，出现 K 线 + 均线 + 成交量。

**T5 导出**

1. 推荐页「下载结果（CSV / JSON）」应出现 `recommend_20261207_164619_1f0fe7af.csv` 与 `.json`；
2. 落盘校验：

```powershell
Get-ChildItem data\recommendations\recommend_20261207_164619_1f0fe7af.* | Select-Object Name,Length
# 期望 csv ≈ 1.6 KB，json ≈ 70 KB
```

3. 点「导出单批简报」，应生成该批次的 Markdown 简报。

**T6 事实源与截图回归**

```powershell
.venv\Scripts\python.exe deliverables\collect_facts.py      # 重新采集数字
.venv\Scripts\python.exe deliverables\check_doc_consistency.py  # 校验 README/快照/说明/面试/PDF 数字一致
.venv\Scripts\python.exe deliverables\capture_screenshots.py --only home,single,screen,recommend,multiperiod,tracking --fresh
```

预期：consistency 检查输出 `OK`；截图覆盖 01/02/03/04/05/06/07/08。

---

## 9. 数字口径

- **综合分** = 0.65 × 技术分 + 0.35 × 事件分；技术分含绝对规则分与横截面排名混合（0.45/0.55），事件分为公告/研报/新闻/政策的加权情绪；
- **批次**：一次推荐生成写一条 `runs`（`run_id`、`data_as_of`、`tradable_from`、`generated_at`、`source`、`diagnostics`），条目写 `items`，证据写 `evidence`；
- **跟踪**：从 `tradable_from` 开盘等权买入 Top5，持有到下一批次入场日开盘换仓；T+N 收益按 qfq 收盘；超额 = 个股 − 沪深300；
- **显著性**：日期层面先算组合/分组平均超额，再做 Newey-West（lag=horizon−1）+ Student-t，BH 校正；有效独立样本 = 已结算交易日 / horizon，<10 隐藏 p；
- **产品口径 vs 论文口径**：产品数字（批次/记录/跟踪）只描述本仓库运行状态，不能当论文证据；论文只引用 `docs/thesis_product_fact_source_v1.json` 的 citable 条目。

---

## 10. 免责声明

本项目仅用于技术学习与研究，所有输出均不构成投资建议。股市有风险，投资需谨慎。
