# PR 评审：评审：事件分权重单点化与标注校准

> 自动生成于 2026-11-30T15:40:54.664Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-008`
- 计划项：`plan-20261103-010`
- 分支：`—` → `main`
- 轮次：第 2 轮（full）
- 结论：通过（approve）
- 开发会话：`session-a15ffb8b-c568-44af-b5f4-9ebd4030e4ad`
- 本轮问题：0（P0 0 / P1 0 / P2 0）
- 线程未闭环：P0 0 / P1 0 / P2 0

## 本轮结论

第 2 轮复核对象为修复提交 ffa2fca（基于第 1 轮 4ad80aa），重点核对 rev-20261130-008 的 4 条历史问题。四条均已关闭：

1) P1 iss-mx3anqcq-6ca2c7 已修：astock/scoring.py 新增 CALIBRATION_PRIOR_TYPE_WEIGHTS / RATING_WEIGHT / POLICY_BONUS 与 calibration_prior_params()，calibrate_event_weights 增加显式 prior 参数，网格 cfg 显式构造且不再调用 event_scoring_config()；grouped_holdout_event_config 每折传同一固定 prior。fold4 选出 1.2/1.2/0.4/0.8（≠全样本常量 1.2/0.8/0.4/0.6），测试与报告 §3.1 均有证据。
2) P2 iss-mx3antns-521b09 已修：EVENT_DEFAULT_TYPE_WEIGHT 恢复 0.7，event_scoring_params 写入 default_type_weight，报告 §1 表格与未知类型测试同步。
3) P2 iss-mx3aoe23-634d56 已修：calibrate_event_weights docstring、实现排序键、报告 §3 统一为“同分取离固定先验更近”。
4) P2 iss-mx3aom2p-ec08fd 已修：CALIBRATION_METHOD 改为 synthetic_labels_grid_search，新增 CALIBRATION_LABEL_PROTOCOL（annotators=1、无 Kappa、151/153 规则一致、c17/c36 人工覆盖、未与词典隔离），并写入 run.params 与报告 §2/§6；CSV 注释同步。

已核对：event_scoring_params() 仍输出完整权重快照与 calibration.prior/label_protocol/default_type_weight；scoring 不 import LLM；events.py 仍仅 re-export；1219 passed/3 skipped（not png）、324 passed/6 subtests、109 passed、ruff/mypy 全绿均由开发 handoff 提供，reviewer 未独立跑 pytest。无新增 P0/P1/P2 阻塞项。

结论 approve，openP0=0、openP1=0，评审层面完全解决。交付层面 ffa2fca 尚未合并、尚无 PR/远端 CI（handoff 记录 branch-ready）；该合并与 CI 由开发按流程完成，不影响本轮代码评审结论。残留风险（标签与打分词典同源、单标注者、无外部人工标注）已在报告 §6 和 run.params 中如实披露，属于后续独立标注工作，不是本次阻塞项。

## 本轮问题

本轮未记录问题。

## 变更文件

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
- `.tmp-plan-002-pr-body.md`
- `.tmp-plan-002-runid-tests.patch`
- `.tmp-pytest-full-closeout.txt`
- `.tmp-run-full-b17e24e.txt`
- `.tmp-run-full-closeout-2.txt`
- `.tmp-run-full-closeout-3.txt`
- `.tmp-run-full.txt`
- `.tmp-run-pit.txt`
- `.tmp-run-scheduler.txt`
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
- `tools/bench_compute_ic.py`
- `tools/check_thesis_sync.py`
- `tools/data_health.py`
- `warning: in the working copy of '.devloop/calendar/2026-11.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/calendar/2026-12.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261103-011.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261110-001.json', LF will be replaced by CRLF the next time Git touches it`

## 交给开发会话

1. 在分支 `当前分支` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
