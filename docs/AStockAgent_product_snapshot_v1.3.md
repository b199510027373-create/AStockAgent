# AStockAgent 产品快照 v1.4（文件名沿用 v1.3，保持已有链接稳定）

> 更新：2026-12-01 20:01（台账、界面与截图均为 2026-12-01 时点）
> 定位：本地单用户 A 股研究台；不是投顾产品，不构成投资建议；alpha 尚未证明。
> 本文件只写“当前有什么、跑到什么状态”，不写架构决策和长期研究结论。
> 本文数字与 `deliverables/product_facts_20261201.json`、README、产品图文说明、面试教学文档一致。

## 1. 当前入口

- Web：`http://127.0.0.1:7861`
- 启动：`start_app.bat` / `python app.py`
- 调度：`start_scheduler.bat` / `python -m astock.jobs`
- 自动推荐：交易日 16:40，补偿窗口至 23:00；单实例锁 `data/recommendations/scheduler.lock`

## 2. 13 个 Tab

| Tab | 状态 | 说明 |
|---|---|---|
| 🔍 单股 | 可用 | 基础/全指标视图、AI 点评、新闻引用 |
| 📊 组合 | 可用 | 代码:权重、净值、相关性、波动率 |
| 📰 简报 | 可用 | 自选池每日简报 |
| 🎯 选股 | 可用 | RSI/MACD/CCI/ATR/VR 等条件过滤，导出 CSV |
| 📋 自选 | 可用 | 本地 stocks.csv |
| 💬 AI 对话 | 可用 | 公告/研报/新闻/政策检索 + 来源 |
| 📈 多周期 | 可用 | 日/周/月/季 + 1/5/15/30/60 分钟；qfq |
| 📰 每日推荐 | 可用 | 技术 + 事件 + LLM 归因；run_id/diagnostics |
| 📈 推荐跟踪 | 可用 | SQLite ledger 读取；T+1/5/20；NW/BH |
| 🧪 参数优化 | 可用 | MA 网格 + 连续持仓 WF |
| 📊 因子 IC | 可用 | 11 因子；PIT 指数池；中性化 |
| 🧪 策略实验室 | 可用 | MACD/RSI/MA；多标的连续 WF |
| 🧪 回测 | 可用 | A 股规则、成本、原始价/ST/IPO |

## 3. 当前数据与运行状态（2026-12-01 20:01）

- 股票池：`stocks.csv` 49 只。
- 最新推荐：`rec_20261201T164522_605abed8`，`data_as_of=2026-12-01`，`tradable_from=2026-12-02`，`generated_at=2026-12-01T16:45:22`，`source=live`，`status=success`。
  - Top5：中国平安 601318.SH 83.9 / 大全能源 688303.SH 80.6 / 长江电力 600900.SH 80.1 / 美的集团 000333.SZ 78.7 / 中芯国际 688981.SH 78.3（综合/技术/事件三列见推荐 JSON）。
- 推荐台账：SQLite `data/astock.db` —— **67 个批次**（live 32 / 技术分回填 35）、**16 个实盘交易日**、**323 条推荐**、**932 条证据**、**780 条跟踪记录**（已结算 T+1 245 / T+5 225 / T+20 190）。
- 推荐跟踪（界面实测）：
  - 51 个批次 / 255 条记录（实盘/实时 80 条，技术分回填 175 条）；有 T+1 前向数据 245 条。
  - 组合净值 49 个批次 / 61 个交易日（2026-08-31 → 2026-12-01），Top5 等权累计 **+8.27%**，沪深300 **-10.52%**，超额 **+18.79pp**；不计交易成本，**不是 alpha 证据**。
- 实盘样本复核（`docs/AStockAgent_live_sample_review.md`，as_of 2026-12-01）：
  - 实盘交易日 **15/20**，门槛未达，只出描述性快照，不更新研究结论。
  - T+1 已结算 13 日、Top2−其余 **+0.11pp**、NW p=**0.7897**（不显著）；T+5 +0.86pp、有效独立样本 <10，p 值隐藏；T+20 无已结算。
  - 每日推荐页横幅（T+5 实盘样本）：10 个交易日、独立窗口 ≈2、有效独立样本 2.0，p 值隐藏；与复核报告的差异来自“已结算 horizon 不同”。
- PIT：
  - `index_weight` 历史成分
  - `stock_basic(D)` 退市过滤
  - `bak_basic` 逐日行业（2016-11+）
  - SW2014 L1 历史成员（2016 年前，7,558 条）
- 测试：本地基线 1048 passed（2026-11-29，`.coveragerc`）；本地覆盖率 81.93% / CI Linux 81.90% / 门槛 80.56%。2026-12-01 全量回归：1262 passed + 3 skipped（`pytest tests -q -m "not png"`）。

## 4. 产物位置

```text
data/recommendations/   JSON/CSV、latest.json、调度日志
data/astock.db          SQLite ledger（运行时，不入库）
cache/                  日线/分钟/PIT 快照
deliverables/           产品图文说明/PDF/面试教学/真实截图/事实源
docs/                   产品快照/架构/研究/接口自查
```

真实截图索引：`deliverables/screenshots/`（01 首页、02 单股、03 选股、04/05/06 每日推荐与导出、07 多周期、08 跟踪），生成脚本 `deliverables/capture_screenshots.py`。

## 5. 当前限制

- **alpha 未证明**：实盘 15/20 个交易日；T+1 不显著，T+5/T+20 有效独立样本不足；跟踪超额是区间拼接，不含成本。
- 数据源仍是单一 Tushare 代理；无自动降级。
- SW2014→SW2021 行业边界未精确校准。
- 推荐 UI 的“生成”走实时流水线；历史读取按钮走 ledger，二者尚未完全统一。
- 事件分权重来自规则标签的网格搜索（`synthetic_labels_grid_search`，153 条 / 51 case），**不是独立人工标注**；只能当排序先验。
- 推荐详情页存在「20 日 +295.00%」的百分比重复放大显示缺陷（表格 +2.9% 正确），待修。
- LLM 只解释，不参与排序；没有 LLM 时走规则理由。

## 6. 验收口径

- 页面能打开，16:40 任务能成功/可重试，`latest.json` 合法。
- 推荐有 `run_id / data_as_of / tradable_from / diagnostics`。
- 跟踪优先读 ledger；T+5/T+20 不显示不可信 p。
- 回测涨跌停使用原始价；WF 跨窗口持仓连续。
- 对外材料只引用 `docs/thesis_product_fact_source_v1.json` 的 citable 条目；产品口径数字以 `deliverables/product_facts_20261201.json` 为准。
