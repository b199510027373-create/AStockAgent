# PR 评审：评审：跨日缓存新鲜度：end_eff 夹取与 dataset/load_daily 复用门禁

> 自动生成于 2026-11-30T01:39:59.802Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-005`
- 计划项：`plan-20261130-001`
- 分支：`—` → `main`
- 轮次：第 2 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-96db1cac-4a32-4c29-a7a3-908cdc7daa41`
- 本轮问题：1（P0 0 / P1 1 / P2 0）
- 线程未闭环：P0 0 / P1 3 / P2 1

## 本轮结论

第 2 轮评审结论：request_changes。上轮 3 个问题已按 aa0a7b5 的实现与新增测试核对为已修复：iss-mx2k1usq-c0169f（晚到 K 线次日复核）由 `_end_confirmed` 的 `end_checked_on` 与 `test_late_bar_after_settle_is_refetched_next_day_once`（tests/test_data_pit_events.py:1115-1164）覆盖；iss-mx2k1xsx-9ef611（load_daily 跨日复用）由 `test_load_daily_reuses_across_day_when_cache_covers_completed_end` 与 base_factor 变更用例（:1205-1249）覆盖；iss-mx2k20g0-ff9d56（周末/节假日）由 `test_weekend_scan_reuses_friday_dataset`、`test_holiday_scan_reuses_previous_trading_day_dataset`（:1251-1300）覆盖。开发声称 149 passed/4 subtests、194 passed/20 subtests、mypy/ruff 全绿；测试执行归开发，本轮只审充分性，未独立执行。

本轮新增 1 个 P1（iss-mx2lom0b-76a7a8）：停牌股在周末/节假日仍按自然日逐日复核并联网。`_end_confirmed` 第 596/604 行拿 `end_checked_on`/confirmation day 与 `_today()` 比较；休市日 `_today()` 前进但最近开市日未变，导致周五 17:00 已确认无 bar 的停牌股在周六、周日、每个节假日各触发一次 `_fetch_daily`，违反验收 #1（周末/节假日零网络、零写盘）和 #4（known gap 不重复请求）；现有 weekend/holiday 测试只含活跃股，未覆盖停牌路径。修复方式：复核边界改用 `last_open_date(_today())`（或仅在 `_today()` 为开市日时复核），第 596 行改为 `checked >= recheck_day`、第 604 行改为 `confirmed >= recheck_day`，并在 weekend/holiday 用例加入“周五 17:00 已确认无 bar”的停牌股，断言零 load/零 fetch/签名与 `end_checked_on` 不变；再补节后首个交易日复核一次、同日第二次不请求。

收口条件：由 plan-20261130-001 开发者在下一提交修复上述 P1，重跑目标两文件、四文件相关全量测试、mypy/ruff，并更新 links.test 的命令与结果；下一轮复审 openP0=0 且 openP1=0、verdict=approve 才算完全解决。GitHub 推送/PR/CI 仍受代理不可达影响，不作为本轮阻断项。

## 本轮问题

### P1 · 停牌股在周末/节假日仍按日历日逐日复核并联网，违反零网络与 known gap 不重复请求

- 位置：`astock/data.py:596-604, 1251-1300`
- 状态：未闭环
- 置信度：0.86

**证据**

`_end_confirmed` 的“下一交易日复核”实际按自然日判断：第 596 行只认 `end_checked_on == _today()`，第 604 行要求 `_confirmation_day(meta) >= _today()`。对停牌股（last_bar < end_eff，周五 17:00 已确认无 bar），周六/周日/节假日时 `_today()` 是休市日，而 confirmation_day/end_checked_on 仍是周五，因此 `_end_confirmed` 返回 False。`_dataset_usable`（约 :1481）随即把该数据集判为不可用，`scan_daily` 重建后把 stale_end 代码列入 missing（:1800），`load_daily` 因 `cache_ok` 为 False 且 stale_no_bar 为 True 触发 `_fetch_daily`。结果是停牌股在周六、周日以及每个节假日各联网一次并写 `end_checked_on`，而验收 #1 要求“周末/节假日首次扫描零网络、零写盘”，验收 #4 要求“停牌等 known gap 不重复请求”。新增的 `test_weekend_scan_reuses_friday_dataset`（tests/test_data_pit_events.py:1251-1273）和 `test_holiday_scan_reuses_previous_trading_day_dataset`（:1275-1300）只用有 bar 的活跃股，未覆盖该路径，所以测试全绿也发现不了。周五 17:00 的缓存若在周六被复核，还会把 `end_checked_on` 写成周六；周日、节假日继续失效，形成逐日请求。

**建议**

把复核边界从自然日改为“最近开市日”：在 `_end_confirmed` 中计算 `recheck_day = last_open_date(_today())`（或仅在 `_today()` 本身为开市日时才允许复核），第 596 行改为 `checked.normalize() >= recheck_day.normalize()`，第 604 行改为 `confirmed.normalize() >= recheck_day.normalize()`；这样周六/周日/节假日沿用周五的确认，下一开市日（周一或节后首个交易日）才复核一次。补回归：在 weekend/holiday 测试的股票池中加入一只“周五 17:00 已确认无 bar”的停牌股，断言 `load_daily`/`_fetch_daily`/`build_daily_dataset` 均不被调用、缓存签名和 `end_checked_on` 不变；再补“节后首个交易日复核一次、同日第二次扫描不再请求”的用例。完成后在最终提交重跑目标测试、四文件相关全量测试、mypy/ruff，并更新 links.test。当前 `_end_confirmed` docstring（:585-587）说“下一交易日首次扫描”但实现是自然日，也需要同步修正。

## 历史未闭环问题

- P1 · 落定后无当日 bar 被永久视为停牌，收盘后迟到的 K 线不会补抓 · `astock/data.py:444-458, 941, 986-995, 1137, 1287, 1318`（第 1 轮）
- P1 · load_daily 跨日复用没有直接回归测试，盘前测试把该路径整体 patch 掉了 · `tests/test_data_pit_events.py:87-105, 924-951`（第 1 轮）
- P2 · 周末/节假日首次扫描仍缺真实日历回归，现有测试用周一 + patch 替代 · `tests/test_data_pit_events.py:924-951`（第 1 轮）

## 变更文件

- `.bench_tmp_quick.py`
- `.bench_tmp_script.py`
- `.coveragerc`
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
- `.wt-check-003/`
- `Del.bat`
- `README.md`
- `__probe.txt`
- `__probe2.txt`
- `__w.tmp`
- `astock/agent/chat.py`
- `astock/agent/tools/market_tools.py`
- `astock/agent_chat_ui.py`
- `astock/data.py`
- `astock/events.py`
- `astock/factor_ui.py`
- `astock/factors.py`
- `astock/jobs.py`
- `astock/ledger.py`
- `astock/recommend.py`
- `astock/recommend_ui.py`
- `astock/scheduler.py`
- `astock/scoring.py`
- `astock/thesis_sync.py`
- `astock/tushare_client.py`
- `astock/use_cases.py`
- `docs/AStockAgent_CI_work_calendar.md`
- `docs/AStockAgent_architecture_v1.3.md`
- `docs/AStockAgent_development_status_2026-11-08.md`
- `docs/AStockAgent_live_sample_review.md`
- `docs/AStockAgent_product_snapshot_v1.3.md`
- `docs/AStockAgent_research_conclusions_v1.3.md`
- `docs/AStockAgent_scheduler_5d_acceptance_2026-11-27.md`
- `docs/AStockAgent_thesis_product_handoff_v1.md`
- `docs/calibration/event_labels_v1.csv`
- `docs/calibration/ranking_comparison_v1.json`
- `docs/reports/daily_cache_compute_ic_profile_20261130.md`
- `docs/reports/event_scoring_calibration_20261128.md`
- `docs/thesis_product_fact_source_v1.json`
- `font_test.docx`
- `tests/test_agent_chat.py`
- `tests/test_agent_runtime.py`
- `tests/test_ci_quality_gates.py`
- `tests/test_contracts.py`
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
- `tools/__init__.py`
- `tools/apply_thesis_plan_links.py`
- `tools/check_thesis_sync.py`
- `tools/data_health.py`

## 交给开发会话

1. 在分支 `当前分支` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
