# PR 评审：评审：跨日缓存新鲜度：end_eff 夹取与 dataset/load_daily 复用门禁

> 自动生成于 2026-11-30T00:54:13.403Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-005`
- 计划项：`plan-20261130-001`
- 分支：`—` → `main`
- 轮次：第 1 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-96db1cac-4a32-4c29-a7a3-908cdc7daa41`
- 本轮问题：3（P0 0 / P1 2 / P2 1）
- 线程未闭环：P0 0 / P1 2 / P2 1

## 本轮结论

第 1 轮全量评审完成（针对 de83a06 的 astock/data.py + 两个测试文件，并核对 ADR-008/ADR-011、计划验收和 ho-20261130-032）。结论：request_changes（openP0=0，openP1=2，openP2=1）。

必须由 plan-20261130-001 的开发者修复：
1) P1 正确性：`_end_confirmed`/`_fetched_after_settle` 在 16:40 落定后把“无当日 bar”永久当成停牌；若数据源 16:40 后才发布当日 K 线，缓存/数据集到次日盘前仍复用，不会补抓，违反验收 #3。请按 issue iss-mx2k1usq-c0169f 二选一：增加“落定后无 bar 的代码在下一交易日首次扫描复核一次/接入停牌日历”，或明确修改验收 #3 的 SLA 并写文档；同时补“17:00 无 bar、次日 08:00 到达”的回归测试。
2) P1 测试充分性：盘前测试把 `load_daily` 整体 patch 成 AssertionError，R2 的 load_daily 跨日复用没有直接测试；现有 load_daily 测试只用显式历史 end 且同一天。请按 iss-mx2k1xsx-9ef611 增加直接调用 `load_daily(start, end=今天)` 的盘前零网络测试，以及 base_factor 变化时必须重拉的断言。
3) P2 提示：验收 #1 的周末/节假日仍用周一 + patch `last_completed_trade_date` 代替真实日历；建议按 iss-mx2k20g0-ff9d56 参数化周六/周日/节假日，验证 `_effective_end` 落在最近交易日且零网络、零写盘。

验证与收口条件：开发者完成上述 P1（P2 可选但建议一并补）后，在最终提交上重跑 `tests/test_data_pit_events.py tests/test_data_time_semantics.py`、四文件相关全量测试以及 mypy/ruff，并把新命令/结果写入 links.test；随后进入下一轮复审。只有下一轮 openP0=0 且 openP1=0、verdict=approve 时，本计划才算完全解决。当前分支 HEAD 已前进到 e13c510（factors 性能改动，属于其他计划），不在本次 plan-20261130-001 的评审范围；本结论只针对 de83a06 的跨日缓存改动。GitHub 推送/PR/CI 因代理不可达暂缓，不作为本轮阻断项。

## 本轮问题

### P1 · 落定后无当日 bar 被永久视为停牌，收盘后迟到的 K 线不会补抓

- 位置：`astock/data.py:444-458, 941, 986-995, 1137, 1287, 1318`
- 状态：未闭环
- 置信度：0.72

**证据**

`_end_confirmed` 在 `last_bar < end_eff` 时只要求 `meta.end >= end_eff` 且 `_fetched_after_settle` 为真；`_fetched_after_settle` 对 `fetched_at_ts >= settle`（默认 16:40）直接返回 True。于是 17:00 抓取但数据源尚未发布当日 bar 的缓存会被判定为“当天就是没有 bar”，`build_daily_dataset` 以 `end_confirmed=True` 入集，`_dataset_usable` 第 1287/1318 行继续信任该标记；次日盘前 `end_eff` 仍是同一交易日，不会重拉，直到下一次 15:00 后 `end_eff` 前进才可能补抓。`tests/test_data_pit_events.py:910-921` 的 `test_stale_last_bar_from_fresh_cache_is_included` 甚至在 17:00 场景断言“不该联网重拉”，把该行为固定下来。若 Tushare 在 16:40 之后才发布当日日线，验收 #3“收盘后新 K 线出现时必须补抓”不成立，面板会缺当日 bar 一整天。

**建议**

请二选一并在代码/验收中明确：(a) 对“落定后仍无 bar”的代码在下一交易日首次扫描强制复核一次（仍保持同一天停牌不重复请求），或接入停牌/退市日历把 known gap 与迟到数据区分开，并新增“17:00 无 bar、次日 08:00 数据到达必须补抓”的回归测试；(b) 若产品接受 16:40 后到达的数据要等到下一交易日 15:00 后才入集，则修改验收 #3 的措辞并在文档写明该 SLA。当前实现不能直接声称满足 #3。

### P1 · load_daily 跨日复用没有直接回归测试，盘前测试把该路径整体 patch 掉了

- 位置：`tests/test_data_pit_events.py:87-105, 924-951`
- 状态：未闭环
- 置信度：0.85

**证据**

验收 #1 的场景测试 `test_premarket_scan_reuses_completed_dataset_without_network_or_write` 把 `data.load_daily` 直接 patch 成 AssertionError（tests/test_data_pit_events.py:937），只验证了 dataset 复用路径；一旦 dataset 不可用，`load_daily` 自身的跨日缓存复用（data.py:908-945 的 end_eff 夹取、covers、_end_confirmed、_cache_base_valid、切片）没有任何新增测试覆盖。唯一直接测 load_daily 磁盘缓存的是 `test_load_daily_disk_cache_avoids_second_fetch`（tests/test_data_pit_events.py:87-105），但它用显式历史 end=2025-01-06 且同一天调用，既不走 `_effective_end` 的盘前夹取，也不验证“meta.end=昨日、请求 end=今日”的跨日复用。计划 R2 是本次核心改动，现有测试无法防止该路径回退。

**建议**

补一条直接针对 `data.load_daily` 的跨日回归：先 seed 到 2025-01-10 17:00，再 patch `_today=2025-01-13`、`_now=2025-01-13 01:00`、`last_completed_trade_date=2025-01-10`，把 `_fetch_daily`/`get_client` patch 成 AssertionError，调用 `data.load_daily(code, start="2025-01-02", end="2025-01-13")`，断言无网络、最大 trade_date=2025-01-10、缓存文件签名未变；再补一条 base_factor 被改写时同一调用必须重新拉取的断言。这样 R2 与验收 #1 才有直接证据。

### P2 · 周末/节假日首次扫描仍缺真实日历回归，现有测试用周一 + patch 替代

- 位置：`tests/test_data_pit_events.py:924-951`
- 状态：未闭环
- 置信度：0.7

**证据**

验收 #1 明确写了“盘前/周末/节假日”，但新增的盘前测试把 `_today` 固定在 2025-01-13（周一）并把 `last_completed_trade_date` 直接 patch 成 2025-01-10（tests/test_data_pit_events.py:934-936），没有让 `_effective_end` 走真实的周末/节假日日历分支；同测试只额外断言了 `_effective_end("2025-01-06")` 这个显式历史日期（第 943 行）。也就是说，`last_completed_trade_date` 在周六/周日/节假日上的返回值、以及 `_effective_end(end=今天)` 对非交易日的夹取，都没有在本次目标测试中验证。若该函数在节假日边界出错，盘前零网络会退化成全量补抓，而现有测试仍会通过。

**建议**

把盘前测试参数化或复制三份：`_today` 分别取周六（2025-01-11）、周日（2025-01-12）和春节/国庆节假日，使用真实交易日历或按日历返回 Friday 的 stub，调用 `scan_daily(start=..., end=今天)`，断言 `_effective_end` 落在最近交易日、`load_daily`/`build_daily_dataset`/`_fetch_daily` 均未调用、缓存与数据集签名不变。这样验收 #1 的三种时点各有直接证据。

## 变更文件

- `.bench-tmp/oracle_old.pkl`
- `.bench-tmp/panel_complete.pkl`
- `.bench-tmp/panel_mixed.pkl`
- `.bench_tmp_bench.py`
- `.bench_tmp_debug.py`
- `.bench_tmp_probe2.py`
- `.bench_tmp_script.py`
- `.bench_tmp_verify.py`
- `.probe-root.txt`
- `.thesis_compose_out/config.yaml`
- `.thesis_compose_out/decay.csv`
- `.thesis_compose_out/frequency.csv`
- `.thesis_compose_out/meta.json`
- `.thesis_compose_out/metrics.csv`
- `.thesis_compose_out/predictions.parquet`
- `.thesis_compose_out/random_labels.csv`
- `.thesis_compose_out/summary.csv`
- `.thesis_compose_out_cfgtest/config.yaml`
- `.thesis_compose_out_cfgtest/decay.csv`
- `.thesis_compose_out_cfgtest/features.parquet`
- `.thesis_compose_out_cfgtest/frequency.csv`
- `.thesis_compose_out_cfgtest/meta.json`
- `.thesis_compose_out_cfgtest/metrics.csv`
- `.thesis_compose_out_cfgtest/predictions.parquet`
- `.thesis_compose_out_cfgtest/random_labels.csv`
- `.thesis_compose_out_cfgtest/summary.csv`
- `.thesis_compose_out_final/config.yaml`
- `.thesis_compose_out_final/decay.csv`
- `.thesis_compose_out_final/features.parquet`
- `.thesis_compose_out_final/frequency.csv`
- `.thesis_compose_out_final/meta.json`
- `.thesis_compose_out_final/metrics.csv`
- `.thesis_compose_out_final/predictions.parquet`
- `.thesis_compose_out_final/random_labels.csv`
- `.thesis_compose_out_final/summary.csv`
- `.thesis_compose_out_seed1/config.yaml`
- `.thesis_compose_out_seed1/decay.csv`
- `.thesis_compose_out_seed1/frequency.csv`
- `.thesis_compose_out_seed1/meta.json`
- `.thesis_compose_out_seed1/metrics.csv`
- `.thesis_compose_out_seed1/predictions.parquet`
- `.thesis_compose_out_seed1/random_labels.csv`
- `.thesis_compose_out_seed1/summary.csv`
- `.thesis_compose_out_v2/config.yaml`
- `.thesis_compose_out_v2/decay.csv`
- `.thesis_compose_out_v2/exposure.csv`
- `.thesis_compose_out_v2/factor_directions.csv`
- `.thesis_compose_out_v2/features_v2.parquet`
- `.thesis_compose_out_v2/frequency.csv`
- `.thesis_compose_out_v2/meta.json`
- `.thesis_compose_out_v2/metrics.csv`
- `.thesis_compose_out_v2/predictions.parquet`
- `.thesis_compose_out_v2/random_labels.csv`
- `.thesis_compose_out_v2/random_summary.csv`
- `.thesis_compose_out_v2/robust_metrics.csv`
- `.thesis_compose_out_v2/summary.csv`
- `.thesis_compose_out_v2/synthetic_replay.csv`
- `.thesis_plan_patch/calendar/2026-11.json`
- `.thesis_plan_patch/plan/items/plan-20261123-003.json`
- `.thesis_plan_patch/plan/items/plan-20261123-004.json`
- `.thesis_plan_patch/plan/items/plan-20261124-001.json`
- `.thesis_plan_patch/reviews/rev-20261123-001/thread.json`
- `.thesis_plan_patch/reviews/rev-20261124-001/thread.json`
- `.tmp-pytest-full-closeout.txt`
- `.tmp-run-full-closeout-2.txt`
- `.tmp-run-full-closeout-3.txt`
- `.tmp-run-full.txt`
- `.tmp-run-pit.txt`
- `.tmp-run-scheduler.txt`
- `Del.bat`
- `__probe.txt`
- `__probe2.txt`
- `__w.tmp`
- `astock/agent/chat.py`
- `astock/agent_chat_ui.py`
- `astock/data.py`
- `astock/events.py`
- `astock/factor_ui.py`
- `astock/factors.py`
- `astock/ledger.py`
- `astock/recommend.py`
- `astock/recommend_ui.py`
- `astock/scoring.py`
- `astock/thesis_sync.py`
- `docs/AStockAgent_CI_work_calendar.md`
- `docs/AStockAgent_architecture_v1.3.md`
- `docs/AStockAgent_development_status_2026-11-08.md`
- `docs/AStockAgent_scheduler_5d_acceptance_2026-11-27.md`
- `docs/AStockAgent_thesis_product_handoff_v1.md`
- `docs/calibration/event_labels_v1.csv`
- `docs/reports/daily_cache_compute_ic_profile_20261130.md`
- `docs/reports/event_scoring_calibration_20261128.md`
- `docs/thesis_product_fact_source_v1.json`
- `font_test.docx`
- `tests/test_agent_chat.py`
- `tests/test_ci_quality_gates.py`
- `tests/test_data_adj_caliber.py`
- `tests/test_data_pit_events.py`
- `tests/test_data_time_semantics.py`
- `tests/test_factors_panel.py`
- `tests/test_research_semantics.py`
- `tests/test_thesis_sync.py`
- `thesis_compose_src/M1_合成诊断缩小版交付说明_v2.md`
- `thesis_compose_src/README.md`
- `thesis_compose_src/compose/__init__.py`
- `thesis_compose_src/compose/__main__.py`
- `thesis_compose_src/compose/accounting.py`
- `thesis_compose_src/compose/backtest.py`
- `thesis_compose_src/compose/cli.py`
- `thesis_compose_src/compose/cost.py`
- `thesis_compose_src/compose/features.py`
- `thesis_compose_src/compose/models.py`
- `thesis_compose_src/compose/synthetic.py`
- `thesis_compose_src/compose/types.py`
- `thesis_compose_src/finalize_v2.py`
- `thesis_compose_src/requirements.txt`
- `thesis_compose_src/tests/test_compose.py`
- `tmpjoiw_ii_`
- `tmpzpp6mnqi`
- `tools/apply_thesis_plan_links.py`
- `tools/check_thesis_sync.py`
- `warning: in the working copy of '.devloop/calendar/2026-11.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/calendar/2026-12.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/calendar/2027-01.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261103-014.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/worklog/2026-11.jsonl', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of 'astock/recommend.py', LF will be replaced by CRLF the next time Git touches it`

## 交给开发会话

1. 在分支 `当前分支` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
