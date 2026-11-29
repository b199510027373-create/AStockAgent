# 日线缓存与 compute_ic 性能观察（2026-11-30）

- 计划项：`plan-20261129-002`（P2，ms-quality）
- 范围：只做 profile，不改实现；文件范围 `astock/data.py`、`astock/factors.py`、`astock/recommend.py`、`tests/test_factors_panel.py`
- 环境：Windows / Python 3.13.5 / pandas 3.0.3 / numpy 2.2.6 / pyarrow 24.0.0；本机单用户，49 只 qfq 缓存，3 年窗口
- 样本时点：2026-11-30 01:00（周一盘前），最近已完成交易日 `2026-11-27`

## 0. 结论摘要

| 观察项 | 现状 | 阈值 | 结论 |
| --- | --- | --- | --- |
| 跨日首次扫描逐股 `load_daily` | 49 只约 **76s 投影**（单只 0.63–2.07s → 串行约 31–101s；点估计网络 66s + 本地 10s）；盘前无新 K 线仍全量补抓 | 用户可见 ≥5s/天，或 ≥20% 端到端 | **超过阈值，值得另开 P1 实现项** |
| `compute_ic` warm 6.48s | 6.48s 是 `neutralize=False` 口径；UI 默认 `neutralize=True` 为 **10.8–13.3s** | ≥5s 且可低风险降 30% | **超过阈值，值得另开实现项（优先 neutralize / 分位）** |
| 短缓存静默短历史（**当前** `run_factor_ic` 路径） | 3 只仅 6 行的缓存被当作 49 只完整历史返回；`min > start_eff` 无 `short_history` 诊断 | 当前路径正确性 | **P1，当前路径风险（不是迁移后才出现）；需补诊断 + 截断缓存回归测试** |
| `recommend.load_many` → `load_daily_panel` | warm 收益 −0.3~+0.9s（噪声内）；跨日首次反而 **约 3.8× 变慢**；有部分缓存/失败/进度条形状风险 | 收益 ≥1s 且无跨日回退 | **当前不值得做** |

一句话：跨日补抓、`compute_ic` 中性化/分位是真正的成本；短缓存是当前路径的正确性缺口；`load_many` 迁移在现状下收益不足且有回归风险。

## 1. 跨日首次扫描：逐股 `load_daily` 的成本与可跳过条件

### 1.1 现状判定链

- `scan_daily` 用 `end_eff = last_open_date(end)`（`astock/data.py:1368`），盘前会把“今天”当成有效结束日。
- `build_daily_dataset` 用 `last_bar < end_eff and not fresh_for_end` 把每只股票记为 `stale_end`（`astock/data.py:879`）。
- `_dataset_usable` 要求 `built_day == today`（`astock/data.py:1082`），且每只已收录股票的 `fetched_at == today`（`astock/data.py:1113`），再加文件签名 `mtime_ns/size` 一致。
- `load_daily` 的缓存命中要求 `fetched_at == today`，且 `cached.trade_date.max() >= end_eff`（`astock/data.py:830-836`）。
- 2026-11-30 01:00 时：`last_completed_trade_date()` = 2026-11-27，`last_open_date("20261130")` = 2026-11-30；49 只缓存最后一根都是 11-27，`fetched_at` 为 11-28。于是 **每只都被判 stale，即使缓存已含最近已完成 K 线，也会逐股走网络**。

两个门禁要同时改，缺一不可：

1. `end_eff` 应被“最近已完成交易日”夹住（盘前/周末/节假日）；
2. 新鲜度不应以“今天抓过”为准，而应以“缓存已覆盖最近已完成交易日 + 复权基准有效 + 文件签名未变”为准。

### 1.2 投影分解（49 只、3 年、临时缓存副本、网络 stub 0.05s/次）

| 阶段 | 实测/推算 | 说明 |
| --- | --- | --- |
| 全量 `build_daily_dataset`（全 stale） | **1.92s** | 49 只，rows 0，excluded 49，无写盘 |
| 49 次逐股缓存检查 + fetch + 写盘 | **约 4.1s** | 由 12.575s 总时长扣减后续阶段反推（stub 网络） |
| 补抓后重建 dataset | **2.25s** | 33,393 行；原 dataset 为 35,556 行，因 3 只缓存只剩 6 行 |
| dataset 扫描 | **0.87s**（threads）/ **13.2–16.7s**（serial + `ts_code` 过滤） | 串行 + 代码过滤是 pyarrow 的争用点 |
| groupby / enrich / 逐股 meta | **约 1.0s** | `load_daily_panel` 的后处理 |
| 本地小计 | **约 10.1s** | 不含网络 |
| 网络 49 × 1.35s（投影） | **约 66.2s** | 串行补抓；单只实测 0.63–2.07s，首只含 client 初始化 4.65s |
| 合计（点估计） | **约 76.3s** | 盘前首次扫描 |

**口径说明（重要）**：上表的本地阶段是实测；网络行**不是端到端实测**。跨日实验只跑了“网络 stub 0.05s/次”的 49 只流程，没有在真实网络下跑完整首扫。真实单只耗时实测为 0.63–2.07s，按 49 只串行折算区间为 **约 31–101s**；用 1.35s/只均值得到 66.2s，合计 76.3s 只是点估计。下文的阈值结论不依赖 76.3s 的精确值：即便按区间下限 31s，也远超 5s 用户可见阈值；`load_many` 的投影 19.9s 同样超阈值。

对照：`recommend.load_many` 4 线程补抓，49 次网络约 16.5s，加本地约 3.35s，合计 **约 19.9s**。也就是说，同样的“全量补抓”，串行 dataset 路径比 4 线程逐股路径慢约 3.8 倍。

### 1.3 可跳过条件（建议实现口径）

A. **结束日夹取**

```python
end_eff = last_open_date(end)
completed = last_completed_trade_date(now)
if end_eff is not None and completed is not None and end_eff > completed:
    end_eff = completed
```

只对“请求到今天/未来”生效；显式历史区间仍用 `last_open_date`。这样 11-30 01:00 会请求到 11-27，缓存直接覆盖。

B. **`load_daily` 缓存复用**

去掉 `fetched_today` 硬门禁，改为：

- `cached.trade_date.min() <= start_eff`；
- `cached.trade_date.max() >= end_eff`；
- `_cache_base_valid(meta, cached, adj, end_eff=end_eff)`；
- 文件签名不变（若已有签名机制）；
- **不要**使用 `fetched_at >= completed 收盘后`：当前 `meta["fetched_at"]` 只有 `%Y-%m-%d`（`astock/data.py:859`），按日期比较会退化为“今天 00:00 >= 今天 15:00”恒假，反而导致当天每次重抓。若将来要精确到时刻，新增 `fetched_at_ts` ISO 字段并做向后兼容，不要改现有字段语义。

C. **dataset 复用**

- 删除 `built_day == today`；
- 删除逐股 `fetched_at == today`；
- 用 `meta["end_eff"] == end_eff` **且** `meta["end"] >= end_eff` 判结束日：`meta["end"]` 是实际最后一根 bar（`astock/data.py:1044`），而 `_dataset_usable` 当前只比 `end_eff`（`astock/data.py:1085`）。只比 `end_eff` 时，15:05 构建（只到昨日、`end_eff` 已是今日）的 dataset 在 16:00 仍会被复用，`scan_daily` 会静默返回旧数据；
- 对 included 的每只记录校验 `record["last_bar"]`：若 `last_bar < end_eff` 且不是当日确认的停牌/已知缺口，则重建/补抓，不能把旧窗口当完整横截面；
- 每只文件签名一致 + known gaps 未变；
- 可选：`meta["built_at"] >= completed 收盘后`（`built_at` 是 ISO 时刻，`astock/data.py:1045`，可用于防止盘中构建的 dataset 在收盘后继续复用）。

**15:05 → 16:00 回归场景**：15:05 构建时请求 `end_eff=11-30`，但当日 bar 尚未入库，`meta["end"]=11-27`；16:00 扫描仍请求 `end_eff=11-30`，此时 `meta["end"] < end_eff`，必须重建/补抓，不能直接 `_scan_dataset`。回归测试应断言 16:00 至少触发一次 `load_daily` 或数据集重建，并断言最终帧含 11-30 的 bar（若数据源已提供）。该测试归入“跨日 P1”实现项；本 profile 不改实现，因此只把场景和断言写进实现项的验收。

D. **已知缺口重试策略**

- `stale_end` 只在 `cached.max() < end_eff` 时重试；
- `unfetchable` 按天携带，避免停牌股每天被反复请求；
- 若某只缓存 `min > start_eff`（历史被截断），当前 dataset 会静默返回短历史。**这不是迁移后才出现**：`run_factor_ic` 在 `astock/factors.py:504` 已经走 `load_daily_panel`；`build_daily_dataset` 只按窗口切行，不校验 `window.min() <= start_eff`；`_dataset_usable` 也接受 `requested_start <= start_eff` 的短数据集。应新增 `short_history` 诊断（`min > start_eff` 时补抓或显式降级），并补一条截断缓存回归测试，断言不会静默返回短面板。owner：dataset/panel 功能负责人；建议单独 P1。

E. **复权基准**

`_cache_base_valid` 已校验 qfq base = `end_eff` 当天/之前最后一个 `adj_factor`，跨日复用不受未来复权因子影响；若担心数据源事后修订，可加“每日收盘后最多刷新一次”的 TTL，而不是每个进程都刷。

预期收益：

- 首次跨日扫描：**投影 76s → 约 4s**（build 1.9 + scan 0.9 + 后处理 1.0）；
- 同日再次扫描：**约 2s**（dataset 复用 + scan + 后处理）；
- `recommend` 路径：**20s → 约 3.4s**；
- 每天避免约 66s 网络与 49 次写盘。

风险与验证点：

- 盘前/盘后/周末/节假日四个时点各一条测试；
- 缓存 `fetched_at` 为昨天但覆盖 `end_eff` 时必须零网络；
- 收盘后出现新 K 线时必须补抓；
- 复权基准变化、文件签名变化、`refresh=True` 必须绕过复用；
- 停牌股只重试一次/天；
- 部分历史缓存（`min > start_eff`）不能静默当完整面板。

### 1.4 阈值结论

以“每天首次用户操作等待 ≥5s”或“占端到端 ≥20%”为阈值，**即使按投影区间下限约 31s 也明显超过**。建议另开 P1 实现项，不要在本 profile 项里改代码。

## 2. `compute_ic` warm 6.48s 的分解

### 2.1 先修正口径

6.48s 来自 `.tmp-tests/bench_stages.py`：`TODAY` 固定为 2026-11-27，`load_daily_panel` / `build_panel` / `compute_ic` 分别计时，且第 66 行调用的是 `run_factor_ic(..., neutralize=False)`。因此：

- 6.48s = **非中性化** `compute_ic`，6456 行面板；
- `run_factor_ic` 默认 `neutralize=True`（`astock/factors.py:440`），UI 默认也是中性化；
- 同一形状（6102 行 / 46 只 / 133 个调仓日 / 11 因子 / 1463 个“日期×因子”组合）本机实测：非中性化 5.9–8.4s，中性化 **10.8–13.3s**。6.48s 落在非中性化的噪声区间，不能代表默认路径。

端到端 warm 口径：

| 阶段 | 实测 warm |
| --- | --- |
| `load_daily_panel` | 2.21s（上次）/ 2.4–3.9s（本次，含并发干扰） |
| `build_panel` | 0.32s |
| `compute_ic`（`neutralize=False`） | 5.9–8.4s（6.48s 为同口径） |
| `compute_ic`（`neutralize=True`，默认） | **10.8–13.3s** |

### 2.2 非中性化分解（6102 行，8.4s 总时长）

用镜像内层循环（不 monkeypatch pandas）测得：

| 阶段 | 耗时 | 占比 |
| --- | --- | --- |
| `dropna(subset=[factor,"fwd"])` | 1.91s | 23% |
| `pd.qcut(rank, 5)` | 1.99s | 24% |
| `_rank_ic`（含内部 dropna/rank/corr） | 1.62s | 19% |
| 分位桶 `groupby(buckets)["fwd"].mean()` | 1.54s | 18% |
| `panel.groupby("date")` | 0.15s | 2% |
| 残差（统计量、BH、分位表、coverage） | 约 1.1s | 13% |

按 6.48s 等比折算：dropna ≈1.48s、qcut ≈1.54s、rank_ic ≈1.26s、桶均值 ≈1.19s、groupby ≈0.11s、残差 ≈0.85s。

结论：**非中性化时，“dropna + qcut + 分位桶”合计约 65%，比 IC 计算本身更贵**。

### 2.3 中性化分解（默认路径）

| 阶段 | 耗时 | 占比（循环内） |
| --- | --- | --- |
| `_neutralize`（行业哑变量 + log size + lstsq） | **6.22s** | **48%** |
| `dropna` | 1.92s | 15% |
| `_rank_ic` | 1.65s | 13% |
| `qcut` | 1.63s | 12% |
| 分位桶均值 | 1.46s | 11% |
| `groupby("date")` | 0.14s | 1% |

原因：`_neutralize` 对每个“日期×因子”都重新构建设计矩阵并 `np.linalg.lstsq`，同一日期的行业/规模设计被重复拟合 11 次（133 个日期 × 11 因子 = 1463 次）。分位表本身是次要输出，却同样付出了 1463 次 `qcut` + 小 `groupby`。

### 2.4 可优化点与预期

1. **按 `(date, row-mask)` 分组批量中性化**：同一日期内，按每个因子 `dropna(subset=[factor,"fwd"])` 后的行掩码签名分组；同一掩码的因子共享一次设计矩阵、多列 RHS 一次 `lstsq`。**不能**把 11 个因子统一成一个共同样本：`compute_ic` 在 `astock/factors.py:282-289` 逐因子 dropna，`_neutralize` 在 `astock/factors.py:211-224` 用各因子自己的行集建行业哑变量 + log size 并拟合；共用设计矩阵会改变样本、系数、残差，IC/分位/t/p 不再 1e-9 等价。预期省 3–4s（低于原估 4–5s）。实现项必须新增一个“不同因子缺失模式不同”的面板等价测试：逐日期/逐因子记录参与行掩码，并与当前实现的 IC、分位均值、t/p 做 1e-9 对照。
2. **分位用 numpy**：`rank` 后 `np.quantile`/`np.bincount` 直接算 5 桶均值，绕开 `pd.qcut` + 小 `groupby`；预期省 1.5–2.5s。
3. **一次 groupby + 预计算掩码**：11 次 `groupby("date")` 合成一次，dropna 结果复用；预期省约 1s。复用掩码时仍要保留“每因子独立行集”的语义。
4. **分位表降级/采样**：若只用于展示，可只算 Q1/Q5 或按需计算；不影响 IC 主表。

目标：默认 `neutralize=True` 从 11–13s 降到 **约 5.5–7s**（中性化 3–4s + 分位/单次 groupby 2–3s）。若还要稳定低于 5s，需要进一步减少逐日期 Python 循环，或把分位表改为按需计算；实现项应把 5.5–7s 作为第一阶段目标。需要数值等价测试（IC、分位均值、t/p 值在 1e-9 内一致），并保留 `neutralize=False` 快路径。

如果实现选择“共同样本”口径，则必须明确接受样本变化，并在实现项给出修改前后的 IC、分位、t/p 对照和差异解释；不能只写“1e-9 等价”却换了样本。

### 2.5 阈值结论

6.48s（非中性化）和 11–13s（默认）都超过“单阶段 ≥5s 或 ≥20% 端到端”的阈值。建议另开实现项，按“中性化批处理”和“分位 numpy 化”拆成两个小项，避免一次改太多。

## 3. `recommend.load_many` 迁移 `load_daily_panel`

### 3.1 warm 收益

临时缓存副本、49 只、3 年、网络关闭、`ASTOCK_SCAN_USE_THREADS=threads`（后台有 pytest 并发，绝对值有 ±20% 干扰）：

| 路径 | 第 1 次 | 第 2 次 | 第 3 次 |
| --- | --- | --- | --- |
| `load_daily_panel` | 16.58s（冷） | 3.40s | 3.88s |
| `load_many`（4 线程） | 3.49s | 3.29s | 3.56s |

- 49 只中有 3 只（000001.SZ、600036.SH、600519.SH）缓存只剩 6 行（11-20 起），`load_many` 因 `covers` 不满足而失败/重抓，只返回 46 只；`load_daily_panel` 返回 49 只（这 3 只是 6 行短历史）。这暴露的是**当前路径**的短缓存风险：`run_factor_ic` 已经调用 `load_daily_panel`（`astock/factors.py:504`），不是迁移后才出现；迁移只会让 `recommend` 也暴露在同一风险下。
- 对共同 46 只：**0 个 DataFrame 差异、0 个 attrs 差异**；列数 42、列顺序、dtype（`trade_date` 为 `datetime64[us]`、`close/vol` 为 `float64`）、`RangeIndex` 均一致；attrs 的键和值一致（`adj=qfq`、`adj_base=2026-11-27`、`adj_source=daily`，`base_factor` 随代码不同）。
- 唯一差异是 dict 顺序：`load_many` 按完成顺序，`load_daily_panel` 按首日出现顺序。`recommend` 后续按分数排序，`backfill` 只用 `next(iter(...))` 取日期，顺序不具语义。

结论：**warm 收益约 −0.3~+0.9s，落在测量噪声内；冷启动 `load_daily_panel` 反而慢约 13s**（首次建 dataset + 扫描）。

### 3.2 输出形状与失败语义风险

1. **部分/短缓存（当前路径 P1，不是迁移专属）**：`load_daily_panel` 信任 dataset 中已有的行，不检查每只 `cached.min() <= start_eff`；`load_many` 会因 `covers` 不满足而重抓完整窗口。迁移后，缓存被截断的股票会静默返回短历史（本次 3 只只剩 6 行），可能导致技术分/滚动指标缺失或被丢弃。更严重的是，`run_factor_ic` 已经在 `astock/factors.py:504` 走 `load_daily_panel`，所以**当前 IC 结果就可能在缓存被截断时静默丢历史**；这是 dataset/panel 当前路径的正确性风险，owner 为 dataset/panel 功能负责人。应新增 `short_history` 诊断（`window.min() > start_eff` 时补抓或显式降级），并补一条截断缓存回归测试，断言不会静默返回短面板；在该诊断落地前，不应把 `recommend` 的取数切到 panel。
2. **全失败时的异常类型**：`scan_daily` 在无 frame 且有 diagnostics 时抛 `TushareError("扫描日线失败：...")`（`astock/data.py:1444-1446`）；`load_many` 则返回 `{}` 并把错误放进 `diagnostics`，调用方 `recommend.py:1901` 再抛 `ValueError`。错误类型和文案都会变，UI/测试可能依赖。
3. **diagnostics 形状**：两者逐股错误都是 `{"code","error"}`，但 panel 还可能带 dataset/不可抓取诊断；`_panel_coverage` 的映射逻辑与 `load_many` 不完全一样。
4. **进度条倒退**：`load_daily_panel` 先 `progress(0.05)` 再 `progress(0.6)`；`recommend` 给 `load_many` 预留 0.05–0.30，下一步从 0.36 开始，迁移后进度会从 0.6 跳回 0.36。**高概率 UI 回归**。
5. **空结果语义**：`load_many` 只有非空 frame 才入 `out`；panel 的 key 也只来自有行的股票，但短历史股票会以 6 行进入，空/短边界不同。
6. **窗口参数**：两者 `years` 都是 `today - 365*years`；panel 内部用 `_today()`，many 用 `pd.Timestamp.today()`，生产等价；panel 的 `end` 还会被 `last_open_date` 夹取。
7. **异常传播**：`_load_one` 对 `ContractError` 重新抛出，其他异常转 diagnostics；panel 路径没有等价的逐股 `ContractError` 语义。契约错误可能从“单只失败”变成“整体失败”。

### 3.3 跨日首次调用的回归

网络 stub 每次 0.05s、49 只、`_today=2026-11-30`、请求到 11-30：

| 路径 | stub 实测 | 扣掉 stub 后本地 | 按真实 1.35s/只投影 |
| --- | --- | --- | --- |
| `load_daily_panel` | 12.575s | 10.1s | **约 76.3s** |
| `load_many` | 3.963s | 3.35s | **约 19.9s** |

原因是 `scan_daily` 的补抓循环是**串行**（`astock/data.py:1418-1433`），而 `load_many` 是 4 线程。按投影，迁移会把跨日首次从约 20s 拉到约 76s（按单只 0.63–2.07s 的区间约 41–112s vs 11–29s），**约 3.8 倍回退**；即使只看下限也仍是回退。

### 3.4 阈值结论

迁移的收益条件应是“warm ≥1s 且跨日不回退、形状无风险”。当前：

- warm 收益 −0.3~+0.9s，不达 1s；
- 跨日 3.8× 回退；
- 部分缓存、全失败异常、进度条三类形状风险未解决。

**当前不值得做**。若先完成第 1 节的跨日复用（dataset 可直接复用、补抓保持串行），panel 跨日可降到约 4s，此时可再评估；但“短缓存静默返回短历史”必须先加校验，否则不建议把 `recommend` 的取数切过去。

## 4. 阈值与后续建议

本报告采用的判定口径：

- **P1（值得做）**：用户可见等待 ≥5s/天，或占端到端 ≥20%，且预期降幅 ≥30%，风险中低；
- **P2（可排期）**：1–5s 或 10–20%，收益明确但可延后；
- **暂不做**：收益 <1s，或引入跨日/形状回退。

| 项 | 判定 | 建议 |
| --- | --- | --- |
| 跨日首次扫描逐股补抓 | **P1** | `plan-20261130-001`：夹取 `end_eff` + 重定义 `load_daily`/dataset 新鲜度（含 `meta["end"] >= end_eff`）；补抓保持串行，并行化不在本项范围；投影 76s→4s；附 15:05→16:00 回归测试 |
| 短缓存静默短历史（当前路径） | **P1** | `plan-20261130-002`：owner dataset/panel；加 `short_history` 诊断（`window.min() > start_eff` 时补抓/降级）+ 截断缓存回归测试；不依赖 `load_many` 迁移 |
| `compute_ic` 默认中性化 | **P1** | `plan-20261130-003`：按 `(date, row-mask)` 分组批量中性化；中性化省 3–4s；附缺失模式不同的等价测试 |
| `compute_ic` 分位/dropna | **P2（并入 003）** | 已并入 `plan-20261130-003`：numpy 分位 + 单次 groupby（保留逐因子掩码语义），省 2–3s；与中性化合计目标 **11–13s→5.5–7s** |
| `recommend.load_many` 迁移 | **不做** | 收益不足且有跨日/形状风险；等 `plan-20261130-001` 完成、短缓存校验补齐后再评估 |

本项只产出报告和后续实现项，不改实现。三项 P1 的回归测试已写入对应实现项的验收（`plan-20261130-001/002/003`），不在本 profile 中写“先失败”的测试。

## 5. 复现与测量口径

- 临时脚本（未提交，位于 `.tmp/`）：`perf_compare.py`（两条取数路径的耗时与形状 diff）、`perf_loop.py`（镜像 `compute_ic` 内层循环的分阶段计时）、`perf_cross.py`（跨日首次扫描，网络 stub）、`perf_ic_stages.py`（monkeypatch 计时，仅作交叉验证，数值受 pandas 包装开销影响，未采用）。
- 跨日实验使用缓存副本，`D._today` 固定为 2026-11-30，`_fetch_daily` 替换为“读缓存 + 0.05s sleep”，避免真实网络与写坏真实缓存。
- `load_daily_panel` / `load_many` 对比使用 `.tmp/perf-20261130` 副本，`fetched_at` 固定 2026-11-27，`last_open_date` 夹到 11-27，网络关闭。
- 测量期间后台有其他 `pytest tests -q` 进程，wall time 有 ±20% 干扰；关键结论（串行 vs 4 线程、qcut/neutralize 占比）在多次运行中方向一致。
- 真实缓存 49 只、原 dataset 35,556 行；副本因 3 只短缓存为 33,393 行，行数差异不影响阶段占比结论。

## 6. 测试、类型检查与阻塞

本次修订**未改实现、未改测试**（本项是 profile），因此没有新增行为测试；评审要求的三个回归测试已写入对应实现项的验收，不在本项写“先失败”的测试。

### 6.1 本次重跑结果

| 命令 | 结果 |
| --- | --- |
| `pytest tests/test_data_pit_events.py -q -k load_daily_panel` | 2 passed, 56 deselected, 2 subtests passed（0.66s，早先运行） |
| `pytest tests/test_data_time_semantics.py -q` | 33 passed（3.61s，早先运行） |
| `pytest tests/test_data_pit_events.py tests/test_data_time_semantics.py -q` | **91 passed, 2 subtests passed（11.92s）** |
| `pytest tests/test_factors_panel.py -q` | **7 passed**（18.62s，2026-11-30 02:45 依赖修复后重跑） |
| `pytest tests/test_contracts.py -q -k load_many` | **1 passed, 41 deselected**（3.12s） |
| `mypy astock/data.py astock/factors.py astock/recommend.py` | **Success: no issues found in 3 source files** |
| `ruff check astock/data.py astock/factors.py astock/recommend.py` | All checks passed |

### 6.2 评审要求的回归测试（已归入实现项）

1. **15:05 → 16:00 dataset 复用**（`plan-20261130-001`）：构造 `built_day=今天`、`end_eff=11-30`、`meta["end"]=11-27`、文件签名有效的 dataset；在 16:00 调 `scan_daily`/`_dataset_usable`，断言 `_dataset_usable` 为 False，且扫描触发 `load_daily`/重建，最终帧含 11-30 的 bar（数据源已提供时）。这直接锁住 §1.3 C 的 `meta["end"] >= end_eff`。
2. **缺失模式不同的中性化等价**（`plan-20261130-003`）：构造两个因子在不同日期/行上缺失的面板，记录每个 `(date, factor)` 的参与行掩码；批量实现必须按 `(date, row-mask)` 分组，断言 IC、分位均值、t/p 与当前逐因子实现 1e-9 一致。若选择共同样本，则改为记录修改前后对照并明确接受样本变化。
3. **截断缓存 `short_history`**（`plan-20261130-002`）：构造某只缓存 `min > start_eff` 的数据集，断言 `scan_daily`/`load_daily_panel` 产生 `short_history` 诊断并补抓或显式降级，而不是静默返回短面板。

### 6.3 阻塞说明（已解除）

工作区里 `astock/recommend.py` 曾从 `astock/ledger.py` 导入 `make_evidence_id` / `normalize_pub_time`，而当时 `ledger.py` 还没有这两个符号，导致 `astock.factors` 无法导入、目标测试无法收集。2026-11-30 02:45 复查时 `astock/ledger.py` 已提供 `normalize_pub_time`（line 23）和 `make_evidence_id`（line 45），目标测试 **7 passed**、`test_contracts -k load_many` **1 passed**、mypy **Success**，阻塞解除；本 profile 未修改这两个文件。

## 7. 验收对照

| 验收标准 | 对应内容 |
| --- | --- |
| 跨日首次扫描逐股 `load_daily` 的耗时分解与可跳过条件 | 第 1 节：76.3s 投影分解（网络 66.2s / 本地 10.1s，区间 31–101s）；A–E 可跳过条件；`meta["end"]` 门禁与 15:05→16:00 回归场景；预期 76s→4s |
| `compute_ic` warm 6.48s 的面板/IC/分位分解 | 第 2 节：口径修正（非中性化）；面板 2.4–3.9s、build_panel 0.32s、IC/分位/中性化逐阶段占比；默认 10.8–13.3s |
| `recommend.load_many` 迁移 `load_daily_panel` 的收益与输出形状风险评估 | 第 3 节：warm −0.3~+0.9s、跨日约 3.8× 回退、短缓存（当前路径 P1）/异常/进度条/顺序风险 |
| 给出是否值得做的阈值结论；不先改实现 | 第 4 节：P1 三项（跨日、短缓存、中性化）已新开 `plan-20261130-001/002/003`，P2 一项并入 003，迁移不做；本项未改 `astock/*.py` 与测试 |

## 8. 评审修订记录（rev-20261130-001）

| 评审项 | 处置 |
| --- | --- |
| P1 `iss-mx2465or-f4ac45`：dataset 复用只比 `end_eff` | 报告已修订：§1.3 C 加入 `meta["end"] >= end_eff` 与逐只 `last_bar` 校验，并写明 15:05→16:00 场景；实现与回归测试由 `plan-20261130-001` 承接（§6.2）。本 profile 不改实现，故该 P1 的实现部分不在本项关闭。 |
| P1 `iss-mx246zo7-404045`：共同设计矩阵改变逐因子样本 | 报告已修订：§2.4 改为按 `(date, row-mask)` 分组批处理，明确禁止共同样本；补充“缺失模式不同”的 1e-9 等价测试要求；实现与测试由 `plan-20261130-003` 承接。 |
| P1 `iss-mx2471ht-3de8af`：目标测试无法收集 | **已解除**：2026-11-30 02:45 复查 `astock/ledger.py` 已提供 `make_evidence_id`/`normalize_pub_time`；`tests/test_factors_panel.py` 7 passed、`tests/test_contracts.py -k load_many` 1 passed、mypy Success、ruff All checks passed。 |
| P2 `iss-mx24734w-81485f`：76s 被写成实测 | §1.2 标题/表头改为“投影分解”，补 0.63–2.07s → 31–101s 区间与“未跑真实网络端到端”的口径说明；§3.3 表头改为“stub 实测”。 |
| P2 `iss-mx2474f9-83dad7`：`fetched_at >= completed+15h` 与 date-only meta 不兼容 | 已删除该条件；明确 `meta["fetched_at"]` 只有日期（`astock/data.py:859`），要按时刻判断需新增 `fetched_at_ts` ISO 字段并向后兼容。 |
| P2 `iss-mx247aql-2db7ae`：短缓存风险被误写成迁移后 | §0/§1.3 D/§3.1/§3.2/§4 均改为“当前路径 P1”：`run_factor_ic` 已在 `astock/factors.py:504` 走 panel；需 `short_history` 诊断 + 截断缓存回归测试，owner 为 dataset/panel。 |
| P1 `iss-mx24scpw-132008`：plan-003 验收 9–10s 与报告目标不一致 | plan-003 验收改为“中性化 + 分位/单次 groupby 合计 5.5–7s”，P2 优化并入 003；§4 表同步为 5.5–7s，消除“9–10 省 3–4s”算术矛盾。 |
| P2 `iss-mx24sekg-a7eda6`：handoff 轮次/计数与逐条状态矛盾 | 新 update handoff 使用 roundNo=3、openP1=1，并逐条使用 `fixed`/`blocked`；说明账本 3 条 vs 实质 1 条。 |
| P2 `iss-mx24sg8a-2113b0`：plan-001 写并行补抓但无验收 | 从 plan-001 范围移除“补抓并行化”，明确补抓保持串行；报告 §3.4/§4 同步删除并行补抓表述。 |
| P2 `iss-mx24shwb-4b36ea`：002/003 目标测试前置未入 deps | plan-20261130-002/003 的 deps 增加 `plan-20261128-002`，保留本 profile 依赖。 |
