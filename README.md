# AStockAgent

A 股研究助手（本地优先）：Gradio + Tushare + SQLite 台账。把「看单股 → 选股 → 每日推荐 → 跟踪 → 导出」串成可复现的研究流程，AI 只做归因和文本解释，不改变量化排序。

> 仅供学习研究，不构成任何投资建议。**alpha 尚未证明**，详见下方「能力边界」。

![每日推荐（真实界面，数据截止 2026-12-01）](deliverables/screenshots/04_recommendation_header.png)

## GitHub 仓库描述（About，可直接粘贴）

> 本地优先的 A 股研究助手：单股/组合体检、策略选股、多周期 K 线、每日推荐（技术 65% + 事件 35%，DeepSeek 只做归因）、T+1/5/20 跟踪与显著性检验。SQLite 台账已积累 83 个批次 / 408 条推荐 / 1070 条证据 / 855 条跟踪记录（2026-12-07）；实盘样本 20/20 个交易日，T+1 仍不显著，alpha 尚未证明。仅供研究，不构成投资建议。

建议 topics：`a-share` `quant` `gradio` `tushare` `research` `backtesting` `sqlite` `llm`

## 三个工作流（2026-12-07 实测）

1. **启动**：`start_app.bat`（或 `python app.py`）→ http://127.0.0.1:7861 ，13 个 Tab；交易日 16:40 调度器自动生成推荐（`ASTOCK_AUTO_RECOMMEND=0` 可关）。
2. **选股 → 推荐**：「🎯 选股」按均线/RSI/MACD/量能过滤自选池（49 只）并导出 CSV；「📰 每日推荐」生成 5 只候选，附技术分/事件分/理由/催化/风险/证据链，结果落 `data/recommendations/*.csv|json`，可下载 CSV/JSON、看单条详情、导出单批简报。
3. **跟踪 → 图表 → 导出**：「📈 推荐跟踪」按 `tradable_from` 开盘等权买入 Top5、T+1/5/20 结算，输出净值 vs 沪深300 与显著性；「📈 多周期」看日/周/月/季与分钟 K 线；报告与证据均可从界面导出。

最新一批：`rec_20261207T164511_1f0fe7af`，`data_as_of=2026-12-07`，`tradable_from=2026-12-08`，Top5 为五粮液 88.7 / 美的集团 82.9 / 中国平安 80.3 / 中芯国际 79.8 / 格力电器 79.4。

## 界面截图（真实运行，非示意图）

| 截图 | 说明 |
| --- | --- |
| [01_home.png](deliverables/screenshots/01_home.png) | 13 个 Tab 的入口（1680×1050） |
| [02_single_stock.png](deliverables/screenshots/02_single_stock.png) | 单股体检：AI 技术面摘要 + K 线，数据截至 2026-12-01 |
| [03_screening_conditions.png](deliverables/screenshots/03_screening_conditions.png) | 选股条件：8 类过滤（MA/EMA/RSI/MACD/OBV/CCI/VR/PSY）可组合 |
| [03_screening.png](deliverables/screenshots/03_screening.png) | 选股结果 49 行，可下载 CSV |
| [04_recommendation_header.png](deliverables/screenshots/04_recommendation_header.png) | 每日推荐抬头：数据截止/可成交日/生成时间 |
| [04_recommendation.png](deliverables/screenshots/04_recommendation.png) | Top5 + 组合层约束（波动率目标/单票上限/触发说明） |
| [05_recommendation_evidence.png](deliverables/screenshots/05_recommendation_evidence.png) | 证据链（公告/研报/新闻/政策） |
| [06_export.png](deliverables/screenshots/06_export.png) | CSV/JSON 下载与单批简报导出 |
| [07_multiperiod.png](deliverables/screenshots/07_multiperiod.png) | 多周期 K 线（3 年、前复权、725 根日线） |
| [07_multiperiod_header.png](deliverables/screenshots/07_multiperiod_header.png) | 多周期抬头：股票切换与周期按钮（日/周/月/季/分钟） |
| [08_tracking.png](deliverables/screenshots/08_tracking.png) | 推荐跟踪：52 批 / 65 交易日，Top5 累计 +8.33% vs 沪深300 -12.45%（+20.78pp，区间拼接，非 alpha 证据） |
| [09_portfolio.png](deliverables/screenshots/09_portfolio.png) | 组合分析：3 只持仓健康度 6.0/10，集中度 40%/前两大 75%，AI 列 5 条风险 |
| [10_briefing.png](deliverables/screenshots/10_briefing.png) | 简报：49 只技术面速览表 + 横向对比 + 数据事实小结 |
| [11_watchlist.png](deliverables/screenshots/11_watchlist.png) | 自选池：49 只代码，增删回写 `stocks.csv` |
| [12_ai_chat.png](deliverables/screenshots/12_ai_chat.png) | AI 对话：函数调用 trace（kline/indicator）+ K 线 + 结论 |
| [13_optimize.png](deliverables/screenshots/13_optimize.png) | 参数寻优：MA 参数网格与样本内最优提示 |
| [14_factor_ic.png](deliverables/screenshots/14_factor_ic.png) | 因子 IC：批量中性化后的 IC 序列与分位 |
| [15_strategy_lab.png](deliverables/screenshots/15_strategy_lab.png) | 策略实验室：规则组合回测与结果对比 |
| [16_backtest.png](deliverables/screenshots/16_backtest.png) | 回测：600519.SH MA5/20 三年 23 笔，累计 -24.85%、回撤 -36.01%、Alpha -12.08% |
| [17_live_tracking_20d.png](deliverables/screenshots/17_live_tracking_20d.png) | 20 日实盘复盘：52 批 / 65 日，Top5 +8.33% vs 沪深300 -12.45%，超额 +20.78pp（区间拼接，非 alpha） |
| [18_live_significance.png](deliverables/screenshots/18_live_significance.png) | 平均超额与显著性：T+1 Top2 +0.33% vs 其余 +0.07%（NW p=0.2756 / BH p=0.5604，不显著） |
| [19_live_records.png](deliverables/screenshots/19_live_records.png) | 逐条记录：推荐日 × 5 只候选的 run_id / 来源 / 排名 / T+1 收益，可逐行回溯 |
| [20_latest_recommendation.png](deliverables/screenshots/20_latest_recommendation.png) | 最新一批（2026-12-07）：五粮液 88.7 / 美的 82.9 / 平安 80.3 / 中芯 79.8 / 格力 79.4 |
| [21_latest_evidence.png](deliverables/screenshots/21_latest_evidence.png) | 最新一批证据链：公告/研报/新闻/政策带日期与来源，CSV 1.5 KB / JSON 69.9 KB |
| [22_research_chart_light.png](deliverables/screenshots/22_research_chart_light.png) | 研究区单股图表（Light）：背景/网格/刻度/图例/数据色统一走 `design.plotly_layout` + `design.plotly_colorway`（ADR-020） |
| [23_research_chart_dark.png](deliverables/screenshots/23_research_chart_dark.png) | 研究区单股图表（Dark）：图表背景 `#171A1D` 与壳层一致，无白底；K 线实体改用 Dark token（`#6FAF8B`/`#D07A70`，对比度 ≥3:1） |

主题切换（Dark→Light 或反向）后，已渲染图表会显示「主题已切换，请重新运行图表」提示：点击「体检」时只清除单股图的提示，点击「统计图表」时只清除组合三图的提示，对应图表按新主题 token 重绘；**切换工作区不会重绘图表，提示保留**。页面以目标主题加载时图表直接使用目标 token（ADR-020 §2.5、评审 iss-mxgbe8su / iss-mxgcl3ep / iss-mxgeivm7）。

命令面板「跳转对象」同样复用 `#ad-theme-probe` 主题探针（`_open_command_object(query, theme)` → `single(target, "basic", theme)`），Dark 壳层下跳转生成的 K 线走 Dark token；该路径由 `tests/test_research_charts_theme.py::test_command_panel_path_carries_theme` 覆盖（评审 iss-mxgbdz92）。

复现方式：`python deliverables/capture_screenshots.py --only home,single,screen,recommend,multiperiod,tracking,portfolio,briefing,watchlist,aichat,backtest,live_case,latest`（Edge + CDP，见脚本头部说明）。主题走查另行执行 `python deliverables/capture_research_chart_theme.py`（需要无头 Edge 调试端口 9228 与本地 7865 服务，见脚本头部说明）。

## 能力边界（先读再判断）

- **alpha 未证明**：实盘样本已达 20/20 个交易日门槛，但 T+1 Top2−其余仅 +0.23pp、NW p=0.5301，仍不显著；T+5/T+20 有效独立样本 <10，p 值隐藏。跟踪页的 +20.78pp 超额来自 52 个批次的区间拼接，**不计交易成本，也不是样本外 alpha**。
- **事件分是排序先验，不是有效性证明**：权重来自规则标签的网格搜索（`synthetic_labels_grid_search`），不是独立人工标注；校准集 153 条、51 个 case 的同口径指标只描述该集合。
- **股票池只有 49 只**（`stocks.csv`），结论不外推到全 A；PIT 指数池仅用于因子研究。
- **数据源单一**：Tushare 代理（日线/公告/研报/新闻/政策/分钟），无备用源；代理故障时页面显示失败/降级，不会伪装成成功。
- **已知缺口**：SW2014→SW2021 行业切换未校准；事件分「同行业最多 2 只」是硬约束；跟踪净值不含成本与隔夜跳空；推荐详情页存在「20 日 +295.00%」的百分比重复放大显示缺陷（表格口径 +2.9% 正确），待修。
- 回测/参数寻优/策略实验室的样本内最优都不等于未来收益，详见「回测口径与限制」。

## 文档

- 产品图文说明（PDF v1.3，每个功能一张整幅真实截图）：[deliverables/AStockAgent_产品图文说明_v1.3.pdf](deliverables/AStockAgent_产品图文说明_v1.3.pdf) · [Markdown 源](deliverables/AStockAgent_产品图文说明_v1.1.md)
- 面试/教学文档：[deliverables/AStockAgent_面试教学文档_v1.0.md](deliverables/AStockAgent_面试教学文档_v1.0.md)
- 产品快照：[docs/AStockAgent_product_snapshot_v1.3.md](docs/AStockAgent_product_snapshot_v1.3.md)
- 架构说明：[docs/AStockAgent_architecture_v1.3.md](docs/AStockAgent_architecture_v1.3.md)
- 研究结论：[docs/AStockAgent_research_conclusions_v1.3.md](docs/AStockAgent_research_conclusions_v1.3.md)
- 论文/产品事实源：[docs/thesis_product_fact_source_v1.json](docs/thesis_product_fact_source_v1.json)（论文口径） · [deliverables/product_facts_20261207.json](deliverables/product_facts_20261207.json)（产品口径，2026-12-07）
- PNG 导出运维：[docs/AStockAgent_png_export_ops.md](docs/AStockAgent_png_export_ops.md)
- 仓库单一真源：[docs/AStockAgent_repo_source_of_truth.md](docs/AStockAgent_repo_source_of_truth.md)

## v1.1 代码加固（2026-11-02）

按代码/架构评审的 P0 清单修复：

- **调度幂等**：任务键改为 `(last_completed_trade_date, slot)`，盘前运行不再吃掉 16:40 收盘槽；SQLite `jobs` 表记录 `pending/running/success/stale/failed` 与 `attempts`，`scheduler_state.json` 仅作只读迁移源。
- **墙钟调度**：循环每次用 `datetime.now()` 重算剩余时间，机器休眠后不会按旧倒计时漂移；16:40–23:00 补偿窗口。
- **单实例锁**：`data/recommendations/scheduler.lock`；独立入口 `python -m astock.jobs`。
- **`as_of` 拆分**：`data_as_of`（数据截止）与 `tradable_from`（可成交起点，下一开市日；若已开盘则顺延）；证据 `pub_time <= generated_at`。
- **合法 JSON**：递归清洗 NaN/Inf/NaT，`json.dumps(allow_nan=False)`；新增 `run_id`、`schema_version`、`params`、`diagnostics`。
- **失败可诊断**：`load_many` 回传失败代码/原因；推荐状态显示失败/剔除数量；`diagnostics.failed_codes` 落盘。
- **缓存**：Parquet/meta 原子写（唯一临时文件）、日历加载锁、读侧容错、内存缓存上限。
- **统计**：Newey-West `lag=horizon-1`、Student-t p 值、有效独立样本 <10 隐藏 p、BH 多重检验；跟踪改为 `tradable_from` 开盘入场。
- **口径**：遗留 Tab 统一 `astock.indicators.add_all` + qfq；ST 5% 涨跌停；Beta ddof 统一；`load_many(years=...)`；PIT union 按出现频次取前 400；`parse_universe` 支持别名。
- **台账**：新增 SQLite `data/astock.db`，推荐/证据双写，调度任务以 `jobs` 表为准；`python -m astock.ledger stats` 可查。
- **PIT 指数池**：新增 `astock/pit.py`，用 `index_weight` 历史成分 + `stock_basic(D)` 退市过滤 + `bak_basic` 历史行业；因子 IC 支持 PIT沪深300/中证500/中证1000。

测试从 18 个增加到 1048 个（2026-11-29 实测：1048 passed + 3 skipped，`pytest tests -q -m "not png"`）。

文档分工：

- 产品快照：[docs/AStockAgent_product_snapshot_v1.3.md](docs/AStockAgent_product_snapshot_v1.3.md)
- 架构说明：[docs/AStockAgent_architecture_v1.3.md](docs/AStockAgent_architecture_v1.3.md)
- 研究结论：[docs/AStockAgent_research_conclusions_v1.3.md](docs/AStockAgent_research_conclusions_v1.3.md)
- PNG 导出运维（Chrome / 中文字体 / 版本升级）：[docs/AStockAgent_png_export_ops.md](docs/AStockAgent_png_export_ops.md)
- 仓库单一真源与根目录校验：[docs/AStockAgent_repo_source_of_truth.md](docs/AStockAgent_repo_source_of_truth.md)


## 功能

- **单股体检**：基础 K 线、全指标视图、AI 技术面点评
- **组合体检**：权重配置、净值曲线、相关性热力图、年化波动率
- **策略选股**：基于自选池的多条件过滤，导出 CSV
- **多周期 K 线**（新）
  - 单图叠加：日线 K 线 + MA5/20/60/120/250 + 周线 MA20 + 月线 MA12 + 布林带
  - 四宫格：日 / 周 / 月 / 季线并排，各自带均线与成交量；可只勾选 2 个做对比
  - 区间对比：近 1 月 / 3 月 / 6 月 / 1 年 / 3 年归一化到同一张图，按区间进度对齐
  - **分钟周期**：1 / 5 / 15 / 30 / 60 分钟；当日用 `rt_min`，近 5/20/60 日走 `stk_mins` 并补当日实时
- **每日推荐**（新）
  - 技术面 65%：趋势、动量、RSI、MACD、量能、ATR/回撤，并混入横截面排名
  - 事件面 35%：公告、研报评级、新闻快讯、政策库；同行业最多 2 只，避免推荐过于集中
  - DeepSeek 只做归因/风险表述，不改变量化排序；输出 CSV/JSON 与证据链
- **策略回测**（新）
  - 策略模板：MA 双均线、MACD、RSI 反转、布林突破、买入持有
  - A 股规则：T+1、一字涨停不买 / 一字跌停不卖、100 股整数倍
  - 成本：佣金万 2.5（最低 5 元）、印花税卖出万 5、滑点单边万 5
  - 指标：累计/年化收益、最大回撤、夏普、卡玛、胜率、盈亏比、换手/仓位暴露、Beta/Alpha/信息比率、相对沪深 300 超额
  - 图表：K 线买卖点、策略净值 vs 沪深 300、回撤曲线；交易明细表
- **AI 对话 / 每日简报**：上下文接入自选股、组合数据；AI 对话还会按问题检索公告/研报/新闻/政策并附来源

## 快速开始

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# 编辑 .env，填写 TUSHARE_TOKEN、TUSHARE_API_URL、DEEPSEEK_API_KEY
python app.py
```

或双击 `start_app.bat`，启动后访问 http://127.0.0.1:7861 。

## 配置

`.env`（已在 `.gitignore` 中）：

```dotenv
TUSHARE_TOKEN=your_tushare_token
TUSHARE_API_URL=http://your-tushare-proxy:8020
DEEPSEEK_API_KEY=your_deepseek_api_key
DEEPSEEK_BASE=https://api.deepseek.com
```

- `astock.config` 启动时自动加载 `.env`。
- **不要提交 `.env`**；如果 token 曾经出现在公开仓库，请立即在数据商后台重置。
- 旧版 `ts_init.py` 里的硬编码 token 已移除；兼容入口改为读环境变量。

## 网络与数据源

- Windows 上 Clash 等系统代理会拦截 `127.0.0.1` 和 Tushare 请求，表现为 **502**。
  - `astock.tushare_client` 使用 `requests.Session(trust_env=False)` 绕过系统代理。
  - `app.py` 启动时设置 `NO_PROXY=127.0.0.1,localhost,::1`，避免 Gradio 启动自检 502。
- 日线、复权因子、周/月线、指数、交易日历已验证可用。
- **分钟线**：当日 `rt_min`，历史 `stk_mins`（1/5/15/30/60 分钟），已开通；历史分钟按 10–80 天分块拉取，避免单次行数上限；默认按日复权因子做**前复权**。
- **事件数据**：`anns_d` 公告、`report_rc` 研报评级、`research_report` 研报正文标题、`npr` 政策库、`news` 快讯（新浪/同花顺/东财）、`major_news` 长篇新闻。
- `rt_min` / `stk_mins` 原始 `vol` 单位是股、`amount` 是元；已统一转成手 / 千元，和日线口径一致。
- 行情缓存位于 `cache/`（parquet），事件缓存 5–10 分钟，已在 `.gitignore` 中。

## 多周期 K 线的口径

- 日线默认**前复权**（qfq）；周/月/季线由日线重采样，`W-FRI` / `ME` / `QE`。
- 分钟线：当日走 `rt_min`；近 5/20/60 日走 `stk_mins`，再补当日 `rt_min`；按每日 `adj_factor` 以最新因子为基准做**前复权**，和历史日线价格可对齐。
- 分钟横轴用 `trade_time`，午休和隔夜用 `rangebreaks` 隐藏；多日图按 `%m-%d %H:%M` 显示。
- 周期标签取该周期内**最后一个实际交易日**，不会出现 10-31 这种未来日期。
- K 线图用 `rangebreaks` 去掉周末和节假日，长历史不会出现大片空白。
- 均线在对应周期上计算；周线 MA20 / 月线 MA12 映射回日线时用 `ffill`，不会提前看到未来值。

## 每日推荐口径

- 股票池取 `stocks.csv`，或在页面输入逗号分隔的代码/名称；默认最多 60 只。
- **技术分**：MA20/60/120、MACD、RSI、量比、20/60 日动量、ATR 与回撤；再混入横截面排名，避免绝对分在 100 附近饱和。
- **事件分**：近 30 天公告、7 天研报评级/研报标题、3 天新闻、7 天政策；按关键词情感、评级方向、公告正负事件聚合为 0–100。
- **综合分 = 0.65 × 技术分 + 0.35 × 事件分**；同行业最多输出 2 只。
- **顶部实时检验横幅**：推荐页顶部灰底横幅直接聚合 SQLite `tracking` 表的实盘记录（仅 `source=live`，T+5 超额 vs 沪深300），实时显示「实盘样本 N 个交易日 · 独立窗口≈K · 有效独立样本」；有效独立样本 ≥10 且 p 可算时才展示 `Top2−其余 p`。样本不足时只写「样本不足，不显示显著性」，任何情况下都不在页面上编造显著性结论。页面每次打开/刷新都会重新聚合；每日 16:40 调度任务成功后会自动结算 T+5（无需手工打开「推荐跟踪」页）；若 tracking 落后于最新推荐日，横幅会写明「跟踪数据截至 X、N 个推荐日尚无 T+5 结果」。数据库读取失败显示「统计读取失败」，不会伪装成样本不足。
- 数据截止时间写在页面状态里；`data_as_of` 取有效日线的最新收盘，`tradable_from` 是下一开市日（若生成时已开盘则再顺延），证据必须早于 `generated_at`。
- DeepSeek 仅根据给定证据写「逻辑/催化/风险」，不改排序；没有证据时会明确说资料不足。
- 结果保存到 `data/recommendations/*.csv|json`（含 `run_id` / `data_as_of` / `tradable_from` / `diagnostics`），同时原子更新 `latest.json` 供 AI 对话引用。
- 首次运行需要为股票池拉 3 年日线（50 只约 30–60 秒），之后走 parquet 缓存会快很多。
- **自动任务**：应用运行时每个交易日 **16:40** 自动生成一次（`ASTOCK_AUTO_RECOMMEND=0` 关闭，`ASTOCK_RECOMMEND_TIME` 改时间）；也可单独运行 `start_scheduler.bat`（`python -m astock.jobs`），或用 Windows 任务计划调用 `python -m astock.jobs --once --slot close`。日志在 `data/recommendations/scheduler.log`。调度器有单实例锁；盘前/收盘任务键不同。
- **日线缓存自愈**：当天抓取失败的代码分瞬时（超时/限流/5xx/网络）与永久（无行情/退市/无权限）两类；瞬时失败按 `ASTOCK_UNFETCHABLE_TTL_SECONDS` 在 TTL 后重试（默认 1800 秒，`0`=每次扫描都重试），永久失败当天不再请求。数据集扫描默认串行（727 个分区文件下 pyarrow 多线程争用，实测 34s → 1.7s）；`ASTOCK_SCAN_USE_THREADS=threads` 切 pyarrow 多线程，`auto`/`serial` 均保持串行。因子页的覆盖度摘要会显示被丢弃代码的真实原因，无需回查 `dataset_status()`。

> 这是量化初筛 + 文本证据的工具，不是投资建议；不要用单一分数直接下单。

## 推荐跟踪

- 「📈 推荐跟踪」Tab 读取 `data/recommendations/recommend_*.json`，优先使用带 `data_as_of` / `tradable_from` 的新格式；旧文件回退到 `as_of` 的下一开市日。
- 从 `tradable_from` **开盘**买入，计算持有到 **T+1 / T+5 / T+20** 收盘的收益，并减去同期沪深300 收益得到超额；入场日无 bar 则返回空，不静默后移。
- 按 `Top2`、`其余`、`综合分≥75`、`综合分<75`、`全部` 分组统计：平均超额、胜率、有效样本数。
- 显著性在**日期层面**：先按推荐日求组合/分组的平均超额，再对日期序列做 t 检验、Newey-West（`lag=horizon-1`）、block bootstrap 与 **BH 多重检验**；`Top2 - 其余` 同样按日期差序列检验。
- 明示「独立窗口(约)」和「有效独立样本」：有效独立样本 <10 时隐藏 p 值（当前 T+5/T+20 就是这种情况），不把重叠窗口包装成显著。
- 样本逐日积累；至少 20 个实盘批次后再看显著性。
- 「回填近30个交易日（仅技术分）」会用历史日线回填 30 个技术分批次（事件分固定 50），用于在等不到 20 个自然日时先检验技术分排序；回填不等于完整推荐。
- 跟踪只做研究，不构成投资建议；如果推荐生成后发生停牌/退市/复权因子变化，前向收益可能缺失。
- 注意：多批次、多周期的前向收益存在重叠，t/p 值会偏乐观；正式判断要结合批次独立性/市场环境。

## AI 对话的新闻数据源

- 从问题中识别股票代码/名称（如「茅台」「600519.SH」），检索：
  - 近 30 天公告（`anns_d`）
  - 近 7 天研报评级与研报标题（`report_rc` / `research_report`）
  - 近 3 天新闻快讯（`news`）
  - 近 7 天长篇新闻与政策（`major_news` / `npr`）
- 命中的证据以 `[1] [2]` 注入 system prompt，回答末尾自动附「数据来源」；模型被要求资料不足时不要编造。
- 同一轮对话如果提到多只股票，会分别检索；未提股票时返回市场要闻与政策。

## 回测口径与限制

- 信号在 **t 日收盘**生成，**t+1 日开盘**成交，避免未来函数。
- T+1：当日买入不能当日卖出。
- 一字涨停不能买、一字跌停不能卖；停牌不交易（见下方「停牌与虚假成交」）。
- 满仓、long-only；按 100 股整数倍；初始资金默认 50 万（高价股一手可能超过 10 万）。
- 指标包含未平仓浮盈亏；交易明细只列已平仓交易。
- 基准为沪深 300（`000300.SH`）。
- **回测结果不等于未来收益**；参数寻优容易过拟合，建议看样本外区间与参数平原，而不是单一最优值。

### 涨跌幅规则（按板块）

| 板块 | 代码特征 | 涨跌幅 | 说明 |
| --- | --- | --- | --- |
| 主板 | 60/00/001/002 等 | 10% | ST 另有 5% |
| 创业板 | 300/301 | 20% | 2020-08-24 前上市/交易按 10% |
| 科创板 | 688/689 | 20% | — |
| 北交所 | 43/83/87/92 或 `.BJ` | 30% | 88 开头是同花顺行业指数，不按股票处理 |
| ST / *ST | 名称含 ST | 5% | 全局 5%，不区分板块 |

- 一字板判定用**原始价**（`raw_pre_close`/`raw_high`/`raw_low`），限价按 `round(pre_close × (1±pct), 2)` 计算；原始价缺失时回退到复权列，可能低估/高估限价。
- ST 一律按 5%：创业板/科创板 ST 现实是 20%，这里取更严格的一侧（宁可少成交，不虚增高收益），因此这两个板块的 ST 回测可能偏保守。

### IPO 与上市初期

- 无涨跌幅窗口：**科创板/创业板上市前 5 个交易日**、**北交所上市首日**、**2023-04-10 起主板注册制新股前 5 个交易日**，回测按「无涨跌幅」处理，一字板也能成交。
- 旧规则：2023-04-10 前主板、2020-08-24 前创业板，上市首日按 44%/36%，次日起常规限价。
- 该窗口依赖 `stock_basic.list_date` 与日线**从上市日起完整覆盖**；数据缺失或从上市日之后开始时，不假设新股无涨跌幅，退回常规限价（偏保守，不会产生虚假成交）。
- 「上市后第 N 个交易日」按**工作日**计数（含节假日、停牌期），不是 bar 序号：停牌缺口不会把已恢复常规限价的 bar 错放进无涨跌幅窗口；节假日被计入只会让窗口更早结束（更保守）。
- 上市日之前的 bar 一律不成交（防止数据拼接把老 bar 当成新股首日）。

### 停牌与虚假成交

- 日线成交量为 0（或无成交额）视为停牌，当日不买不卖；停牌日**没有 bar** 时同样不会凭空补一根。
- 复牌日按当日开盘价成交；停牌期间错过的信号不会追溯补单（实盘里挂单可能跨停牌日保留，回测不模拟）。
- 无涨跌幅窗口（IPO 前 N 日）内，若单日振幅 `high/low - 1 ≥ 30%`，视为**可能触发盘中临停**，当日不成交（保守近似）。振幅 <30% 的盘中临停、以及常规限价日的临停仍无法从日线还原，回测可能当作可成交——这是相对实盘偏乐观的地方。

### 回测与实盘的已知差异

- 无盘口/委托队列：回测只按开盘价 ± 滑点成交，不考虑涨跌停封单量、排队和部分成交。
- 涨跌停价用四舍五入近似，未按交易所「最小价格变动单位 + 板块规则」逐步复算；低价股可能有 1 分钱误差。
- 北交所/科创板盘中的临时停牌、盘中 30%/60% 临停不建模（日线不可见）；无涨跌幅窗口内仅用「振幅 ≥30%」做保守近似。
- ST 判定使用 `stock_basic` 的**当前名称**，不是按交易日取的历史名称：历史上曾 ST、现已摘帽（或反之）的时段可能判错；且 ST 不区分板块（见上）。
- 回测取名称/上市日走 `events.security_meta()`，数据源 `stock_basic_all`（在市 L + 退市 D + 暂停上市 P）：退市股历史里的 ST 段与次新段同样生效。推荐/选股仍只用 `stock_basic`（仅 L），不会把退市股带进股票池；D/P 查询失败时退回仅 L，这些代码按板块基准限价（保守，但可能偏乐观）。
- 基础信息的新鲜度按天校验：离线时只有**当天**写出的缓存文件允许静默回退，更旧的文件缓存显式报错；进程内缓存（`_BASIC`/`_BASIC_ALL`）也带写出日期，长驻进程跨天后会重新读盘/回源，不会静默复用过期股票池。
- 参数优化 / 策略实验室与单票回测共用同一套规则（同一 `name` / `list_date`）；离线拿不到基础信息时退回常规限价。
- 退市整理期、风险警示板的其他差异未覆盖。
- 新股无涨跌幅窗口依赖上市日数据完整性；数据源头（Tushare）停牌/更名/上市日缺失时按保守规则处理。
- 除权除息用后复权价计算收益，但一字板判定用原始价；两者在长周期、多次除权时可能不同步。
- 回测不含冲击成本、资金规模约束与融资融券，实盘大额交易会偏离开盘价。

## 参数优化与 Walk-forward

- 「🧪 参数优化」Tab 对 MA 的 `fast × slow` 做网格，指标可选夏普/年化；输出参数热力图与全样本前 5 组。
- 与单票回测同口径：同样传入 `name` / `list_date`，ST 5%、IPO 无涨跌幅窗口、停牌与临停近似都生效；不会出现「单票回测买不到、优化里却买得到」的偏差。
- Walk-forward：滚动训练窗口（默认 1.5 年）选最优参数，下一个测试窗口（默认 3 个月）做样本外验证，滚动前进。
- 跨窗口**连续持仓**：现金、持股、成本价、T+1 状态和最后信号延续到下一个测试窗口；窗口边界不强制平仓。
- 输出每个窗口的最优参数、测试收益/夏普/回撤/超额，以及连续拼接后的样本外净值 vs 沪深300。
- **全样本最优只是 in-sample 参考**；判断策略要看 walk-forward 样本外与参数平原，而不是单个最高分。

## 策略实验室（MACD/RSI/多标的）

- 「🧪 策略实验室」支持 MA双均线、MACD、RSI反转 的固定参数网格。
- 与单票回测同口径：逐只传入 `name` / `list_date`（ST 5%、IPO 窗口、停牌规则一致）。
- 每只股票独立做 walk-forward，选择训练窗口最优参数，在下一个测试窗口做样本外；持仓跨窗口连续，再把各标的样本外收益**等权拼接**成组合。
- 输出分标的样本外指标、每个窗口的最优参数/测试收益/超额，以及等权组合净值 vs 沪深300。
- 最多 10 只股票；MACD 27 组、RSI 27 组、MA 12 组参数，首次运行约 20 秒。
- 这只是研究工具，不代表实盘可复制。

## 多因子 IC

- 「📊 因子 IC」Tab 在股票池横截面上计算 RankIC：20/60 日动量、5 日反转、20 日波动、量比、成交额比、Amihud 非流动性、MA20 乖离、RSI14、MACD 柱、ATR 占比。
- 指标：IC 均值、IC 标准差、ICIR、IC>0 占比、t 值、p 值、有效日数；另给 Q1–Q5 分层平均收益、Q5-Q1 与单调性。
- 不使用未来数据：因子取当日及以前数据，前向收益从当日收盘往后 T+5/T+20。
- 股票池支持：自选池、按最新总市值排序的前 100 / 前 300、**动态前 100/300（PIT）**、**PIT 沪深300/中证500/中证1000**（`index_weight` 历史成分 + 退市过滤 + 历史行业）；也可手填代码。
- 默认做**行业 + 市值中性化**：每日横截面对行业哑变量 + log(总市值) 回归，取残差；PIT 指数模式用历史成分/历史行业/历史市值，动态市值模式仍只含当前上市公司。
- 行业版本：**2021-12-13 之前用 SW2014 L1，之后用 SW2021 L1**（`index_classify` + `index_member` 历史成员）；`bak_basic` 只补历史名称/ST，缺失时用 `stock_basic` 行业兜底。
- 日期少时 IC 噪声大；扩到前 100 后约 12k 行、130+ 个 IC 日，PIT 指数模式约 2.4k 行/18 个 IC 日（1 年），结论仍只作研究。

## 项目结构

```text
app.py                 Gradio 入口（原有 Tab + 新 Tab）
astock/
  config.py            .env / 路径 / 常量
  tushare_client.py    无系统代理的 Tushare HTTP 客户端（重试、权限提示）
  data.py              日线/分钟/复权/缓存/交易日历/重采样
  indicators.py        向量化指标（MA/EMA/RSI/MACD/BOLL/KDJ/ATR/OBV/CCI/VR/PSY）
  charts.py            日线/分钟 K 线、区间对比
  ui.py                「📈 多周期」Tab
  backtest.py          回测引擎、策略信号、指标/基准
  backtest_chart.py    回测图与指标表
  backtest_ui.py       「🧪 回测」Tab
  events.py            公告/研报/新闻/政策/股票基础信息
  recommend.py         技术分 + 事件分 + 每日推荐流水线
  recommend_ui.py      「📰 每日推荐」Tab
  track.py             T+1/T+5/T+20 跟踪、分组超额与显著性检验
  track_ui.py          「📈 推荐跟踪」Tab
  backfill.py          历史技术分回填（事件分固定 50）
  optimize.py          MA 参数网格、walk-forward、样本外净值
  optimize_ui.py       「🧪 参数优化」Tab
  strategy_lab.py      MACD/RSI/MA 网格 + 多标的 walk-forward
  strategy_ui.py       「🧪 策略实验室」Tab
  factors.py           多因子面板、RankIC、行业/市值中性化、分层收益
  factor_ui.py         「📊 因子 IC」Tab
  universe.py          市值前 N / PIT 动态市值股票池、市值快照
  pit.py               PIT 指数成分/退市/历史行业快照
  ledger.py            SQLite runs/items/evidence/jobs/tracking
  stats.py             NW / Student-t / 有效独立样本 / BH
  scheduler.py         交易日 16:40 自动推荐（单实例锁、幂等任务）
  jobs.py              独立调度进程 / --once 任务入口
  llm.py               DeepSeek 客户端（直连/代理自动切换）
start_scheduler.bat    单独启动自动推荐调度器
tests/
  test_quant.py        T+1、涨跌停、成本、重采样、指标边界、分钟复权、前向收益
  test_recommend.py    技术分、事件情感、别名、行业分散、JSON 解析
  test_optimize.py     参数网格、walk-forward、策略实验室、显著性、因子 IC
  test_hardening.py    调度幂等、严格 JSON、ST、行业上限、NW/BH、t 分布、ledger、PIT 映射
```

## 测试

```powershell
python -m pytest tests -q -m "not png"
```

当前覆盖：信号次日成交、资金不足一手、一字涨停不可买、T+1、成本侵蚀、平价数据指标无 `inf`、周线聚合、分钟前复权、前向收益；技术分、事件情感、别名、行业分散、LLM JSON 解析；参数网格、walk-forward、连续持仓、策略实验室、显著性、因子 IC；调度幂等、严格 JSON、ST 5%、行业上限、NW/BH、t 分布、SQLite ledger、PIT 快照；产品图文/PDF/面试文档与事实源一致性。共 1262 个通过 + 3 个跳过（2026-12-01 实测，`pytest tests -q -m "not png"`）。

### Advisor Shell 对象跳转 e2e（真实输入事件）

对象跳转的回归证据不依赖人工点击：`tools/e2e_object_jump.py` 通过 Chrome DevTools Protocol
发送真实鼠标点击、`Input.insertText` 与 Enter 按键，断言命令面板回车后「研究」工作区激活、
单股代码框预填目标代码，并把截图与运行清单写入 `deliverables/screenshots/advisor-shell/`。

前置条件：应用已启动；headless Chrome 已开 CDP；`websockets` 随 requirements 安装。

```powershell
# 终端 1：启动应用（7861 起找空闲端口，看控制台确认实际端口）
.venv\Scripts\python.exe app.py

# 终端 2：启动 headless Chrome（9222 为 CDP 端口）
& "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe" `
    --headless=new --remote-debugging-port=9222 `
    --user-data-dir="$PWD\.tmp\chrome-e2e" --no-first-run --disable-gpu about:blank

# 终端 3：执行断言（自动探测 7861–7870；也可 --app-url 指定）
.venv\Scripts\python.exe tools\e2e_object_jump.py
```

退出码：0 通过、1 脚本异常、2 前置条件不满足、3 断言失败。通过后
`e2e-object-jump.png` 与 `e2e-object-jump.json` 会刷新，`tests/test_e2e_object_jump.py`
同时校验这两份证据仍在仓库内，避免回归证据退回临时目录。失败分支用未知对象自检（期望
退出码 3，并在 `.tmp/e2e-object-jump-failure.png` 留诊断图）：

```powershell
.venv\Scripts\python.exe tools\e2e_object_jump.py --object 000000.SZ
```

断言读取稳定的 `#ad-research-single-code textarea`（不依赖研究区首个可见 textarea 的 DOM
顺序），并额外要求命令面板提示包含「在研究区打开该对象」。截图前会按页面实际高度撑高视口
（1600×`scrollHeight`，限制在 1450–3200），resize 后重新读取 DOM 快照并复核命令框与代码框的
`rect` 都完整落在视口内；读不到高度或复核不通过按断言失败（退出码 3），不会静默回退旧视口。
`tests/test_e2e_object_jump.py` 还会解析归档 PNG 的 IHDR，与清单里的 `viewport` 交叉校验。
该脚本同时纳入 CI 的 `ruff`/`mypy` 门禁。

## 已知待办

- 用回填批次先看技术分，再等实盘批次积累 20+ 天，比较“技术分回填”和“完整推荐（技术+事件）”的差异。
- PIT 动态市值模式仍只含当前上市公司；要完全消除幸存者偏差，请使用 PIT 指数模式（`index_weight` + 退市过滤）。
- 因子池继续扩到前 300/全市场，增加质量、估值、资金流因子；PIT/统计修好前不继续扩因子。
- 策略实验室扩到布林/多策略组合，做交易成本敏感性、参数平原稳定性与多市场环境分层；当前 WF 是独立窗口重开仓，需注明。
- 组合页把「算收益」与「调 LLM」拆开，避免重复调用 API；自动任务挂 Windows 任务计划并加失败告警。

## 数据健康夜间任务（plan-20261128-004）

手动查看各源新鲜度、缺口、降级与 API 熔断状态：

```powershell
python -m tools.data_health panel
python -m tools.data_health panel --json
```

夜间完整性校验（行情/公告/研报/日历 + 抽查 + 备份）：

```powershell
python -m tools.data_health check --probe --backup --keep 3
```

当前未内置到 `astock/scheduler.py`，生产机用系统计划任务在交易日 20:00 调用。Linux crontab：

```cron
0 20 * * 1-5 cd /path/to/AStockAgent && .venv/bin/python -m tools.data_health check --probe --backup --keep 3 >> cache/data_health.log 2>&1
```

Windows 任务计划程序（管理员 PowerShell，把 `<repo>` 换成你的实际仓库路径，例如 `D:\code\AStockAgent`）：

```powershell
schtasks /Create /SC DAILY /ST 20:00 /TN "AStockAgentDataHealth" /TR "cmd /c cd /d <repo> && .venv\Scripts\python.exe -m tools.data_health check --probe --backup --keep 3 >> cache\data_health.log 2>&1" /F
```

调度器内嵌为独立后续项：owner 为下一维护会话，目标日期 2026-12-15；在完成前以上述系统计划任务为准。

## 安全与密钥

- 仓库内**不含任何真实 key/token**：`TUSHARE_TOKEN`、`DEEPSEEK_API_KEY` 只从环境变量读取（见 `astock/config.py`），`.env` 已被 `.gitignore` 排除，`env.env` 只保留占位符。
- 发布前门禁：`python tools/check_public_release.py` 扫描所有被跟踪文件里的 key/token/私钥/个人绝对路径，CI 每次 push 与 PR 都会跑，有命中即失败。
- 路径脱敏：`python tools/sanitize_local_paths.py --check` 检查文档与配置中是否残留本机绝对路径；`--apply` 改写为 `<repo>` / `<home>` / `<private>` 占位符。
- 历史清理：`python tools/clean_git_history.py --verify` 列出 git 历史里的敏感路径（浏览器配置、`.log`、`.tmp`、`.env` 等），`--apply` 用 `git filter-branch` 重写并先做 `git bundle` 备份；发布后不再回写历史，详见 [发布检查清单](docs/AStockAgent_public_release_checklist.md)。
- 如果你在自己的机器上运行：复制 `.env.example` 为 `.env` 并填入自己的 Tushare token 与 DeepSeek key，**不要提交**。

## 许可证

[MIT](LICENSE) © 2026 AStockAgent contributors。第三方数据（Tushare、DeepSeek）遵循其各自的服务条款。

## 免责声明

本项目仅用于技术学习与研究，所有输出均不构成投资建议。股市有风险，投资需谨慎。
