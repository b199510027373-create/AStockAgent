# PR 评审：评审：短缓存静默短历史：short_history 诊断与截断缓存回归

> 自动生成于 2026-11-30T12:06:17.365Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-004`
- 计划项：`plan-20261130-002`
- 分支：`feat/plan-20261128-005-agent-experience` → `main`
- 轮次：第 2 轮（full_recheck）
- 结论：需要修改（request_changes）
- 开发会话：`session-9c804ea6-118c-44b0-b7ce-23923f587013`
- 本轮问题：1（P0 0 / P1 0 / P2 1）
- 线程未闭环：P0 0 / P1 1 / P2 3

## 本轮结论

【第 2 轮复核结论：代码通过，台账未闭环】复核基线 6d34dca（PR #65，head c84211f，CI run 46409264632 test/png 全绿；本地 astock/ 无未提交改动，工作区仅 .devloop 记录）。

逐条核对 3 条旧 issue：
1) P1 iss-mx2jsima-b76087（tests/test_data_pit_events.py:750-766,1492-1574）已修复：新增 mark_cache_start_verified 与 test_verified_short_history_is_degraded_not_refetched（:2030-2053），覆盖 build summary record short_history=True/cache_start=20250107/requested_start=20250102/gap_days=3、不入 skipped、load_daily_panel 返回 3 行短窗口、coverage short_history status=degraded、dropped_codes=0、无 daily 补抓；对应 astock/data.py:1498-1513 与 :1195-1205。数据侧无新缺陷。
2) P2 iss-mx2jsinq-2a7786（astock/data.py:1686-1699,1454-1458）已修复：补抓后重建改为 try/except + resolved 集合，重建失败写 diagnostics（code=""），_finalize_scan 过滤 resolved 与 _short_history_applies；test_resolved_short_history_survives_dataset_rebuild_failure（:2056-2082）断言 000001.SZ 返回完整 6 行、attrs 无 short_history、diagnostics 含「数据集重建失败」。
3) P2 iss-mx2jsip4-d82183（astock/data.py:1099-1103,1028-1041）已修复：_unfetchable_record 复制 cache_start/requested_start/gap_days，_short_history_records 把带上下文的 unfetchable 归为 dropped；test_short_history_failure_context_survives_second_scan（:2084-2124）连续两次 load_daily_panel 均保留 cache_start/requested_start 与「连接超时」原因。
4) 上一轮 OBS 已修：新增 _short_history_applies，_finalize_scan 按当前 start_eff 过滤；test_later_request_window_drops_stale_short_history（:2126-2138）覆盖窗口变晚场景。

新发现 1 条 P2（不阻断）：iss-mx3825yj-1d3238 —— fc244bb 的 test_run_factor_ic_keeps_short_history_in_coverage 在 rebase 中丢失，当前 tests/test_factors_panel.py 无 short_history/短历史 断言；astock/factors.py:534-546 的「短历史」行与 :642-647 的 coverage.update 保留 short_history 无回归保护。A3 的 build+load_daily_panel 路径已由 7 个数据测试覆盖，故记 P2；建议从 fc244bb 取回该用例或补 truncate_cache→run_factor_ic 端到端，跑 test_factors_panel.py 并更新证据。

验收对照：A1 用例 1/2；A2 用例 3/6（补抓成功/失败显式降级）；A3 用例 1/3/4/6（build + load_daily_panel）；A4 207 passed / ruff / mypy / CI 三次全绿。A1-A4 满足，无新 P0/P1。

未闭环项（request_changes 的唯一原因）：3 条旧 issue 在台账仍为 open、feedback=null。评审侧没有关闭入口（rev-20261130-006 第 2 轮先例）；请开发在 6d34dca 上为每条 issue 回填 feedback：option=fixed、verdict=good、effective=true，comment 引用 6d34dca 与对应用例名，并把 status 改为 fixed；新 P2 若采纳同样回填。回填后请让我开 targeted 轮做台账复核并 approve（已修复路径无需再改代码；若采纳 P2，恢复测试后重跑 207 并让 PR #65 新 head 的 CI 全绿）。

残留观察（不记 issue）：重建失败诊断用 code=""，_panel_coverage 的 errors 只收 code 为真的项，因此只进 diagnostics 列表、不进 coverage/覆盖度表；若要求 UI 可见需另开计划。factors 的 80 行截断会把 degraded 短历史剔出面板但 coverage status 仍为 degraded，丢弃明细已可见，不构成错误。

完全解决判定：3 条旧 issue feedback=fixed + 新 P2 处理（恢复测试或明确接受）+ targeted 轮 approve；CI 以 PR #65 最新 head 全绿为准。当前 PR 未合并，分支 feat/plan-20261128-005-agent-experience。

## 本轮问题

### P2 · run_factor_ic 的 short_history 透传与覆盖度「短历史」行在 rebase 后失去测试

- 位置：`tests/test_factors_panel.py:264-280`
- 状态：未闭环
- 置信度：0.9

**证据**

当前 tests/test_factors_panel.py 全文没有 short_history / 短历史 断言；coverage_frames 只在 :264、:280 被调用（test_compute_ic_reports_coverage_summary_and_per_factor_columns / thin cross section），未注入 short_history。fc244bb 的 tests/test_factors_panel.py 确有 test_run_factor_ic_keeps_short_history_in_coverage（断言 result.coverage["short_history"] 保留、compute_ic 捕获一致、coverage_frames 出现「短历史」行且含 code/cache_start），rebase 到 6d34dca 时该文件被 main 版本整体覆盖，用例丢失；astock/factors.py:534-546 的覆盖度「短历史」行、:642-647 的 coverage.update（不覆盖 short_history）因此没有回归保护，交付的 207 passed 不含该断言。A3 的 build+load_daily_panel 路径已由 7 个数据测试覆盖，故本条按 P2 提示、不阻断。

**建议**

从 fc244bb 取回 test_run_factor_ic_keeps_short_history_in_coverage（fake load_daily_panel 往 coverage 注入 short_history、fake compute_ic 捕获 coverage，断言 result.coverage["short_history"] == [short]、coverage_frames 的「短历史」行含 code 与 cache_start），或补一个 truncate_cache → 真实 load_daily_panel → run_factor_ic 的端到端断言；跑 `pytest tests/test_factors_panel.py -q` 并把结果写回 planItem.links.test / handoff。修复后 CI 需在 PR #65 新 head 重跑。

## 历史未闭环问题

- P1 · 已核实的短历史（新股/停牌）degraded 入集分支没有任何回归测试 · `tests/test_data_pit_events.py:750-766, 1492-1574`（第 1 轮）
- P2 · 补抓成功但数据集重建失败时，旧 meta 会把已解决代码重新标成 short_history pending · `astock/data.py:1686-1699, 1454-1458`（第 1 轮）
- P2 · 短历史补抓失败后，下一次 load_daily_panel 丢失 cache_start/requested_start，coverage 退化为普通缺数据 · `astock/data.py:1099-1103, 1028-1041`（第 1 轮）

## 变更文件

- `.coveragerc`
- `README.md`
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
- `tools/__init__.py`
- `tools/apply_thesis_plan_links.py`
- `tools/bench_compute_ic.py`
- `tools/check_thesis_sync.py`
- `tools/data_health.py`

## 交给开发会话

1. 在分支 `feat/plan-20261128-005-agent-experience` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
