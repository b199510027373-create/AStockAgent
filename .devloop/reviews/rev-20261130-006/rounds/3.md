# PR 评审：评审：compute_ic 批量中性化与分位/单次 groupby 优化

> 自动生成于 2026-11-30T12:12:45.411Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-006`
- 计划项：`plan-20261130-003`
- 分支：`feat/plan-20261128-005-agent-experience` → `main`
- 轮次：第 3 轮（targeted）
- 结论：通过（approve）
- 开发会话：`session-c6a885d9-e811-4225-9f2b-35dcd552bc93`
- 本轮问题：0（P0 0 / P1 0 / P2 0）
- 线程未闭环：P0 0 / P1 0 / P2 0

## 本轮结论

第 3 轮 targeted 复核（合并后，base 86cdb7c）：approve，plan-20261130-003 判定完全解决。

一、台账与交付
6 条 issue 全部 status=fixed、feedback.option=fixed（4 条第 1 轮 + 2 条第 2 轮），openP0=0/openP1=0/openP2=0；planItem 已 done，links.commit=7395310、PR #65、merge 86cdb7c、CI success（main push run 46414543288，Compile / Lint+type-check / pytest coverage gate 80.56% / agent eval 全绿，见 ho-20261130-046）。合并提交 86cdb7c 的文件统计含 astock/factors.py +234、tests/test_factors_panel.py +302、tools/bench_compute_ic.py +224，与 7395310 的任务改动一致。

二、两条 P1 复核
1) iss-mx2p6dkl-b1454c（原始分位均值 1e-9）：tests/test_factors_panel.py:621-660 直接调用 F._daily_ic_quantiles 取原始精度，640 行 IC 序列 atol=1e-9、656 行空桶位置对齐、658-660 行逐日逐桶均值 atol=1e-9；实现侧 astock/factors.py:300-340 不做表格取整。已闭环。
2) iss-mx2p6dm1-0f1374（全量全绿）：.tmp-run-full-b17e24e.txt:36 为 `1214 passed, 3 skipped, 3 warnings, 52 subtests passed in 235.26s`，无 --deselect、无 failed；b17e24e 含 7395310；main CI 46414543288 全绿。已闭环。

三、两条 P2 复核
3) iss-mx2p6ilr-d80a09（快路径）：astock/factors.py:316-321 的 industry_codes/log_size 构造已移入 if neutralize；tests/test_factors_panel.py:663-676 以 monkeypatch 断言 neutralize=False 时 _neutralize_matrix 零调用。已闭环。
4) iss-mx2p6inp-827a62（基准可复现）：tools/bench_compute_ic.py 已入库（确定性面板 133 日×49 代码×11 因子、seed 20261130、旧实现参照 + 1e-9 自检），命令 `python tools/bench_compute_ic.py --repeat 3 --legacy-repeat 1` 四组合 ALL EQUIVALENT，complete/mixed neutralize=True 0.440s/0.595s，远低于 5.5–7s 目标。已闭环。

四、验收对照
#1 按行掩码分组、不同缺失模式不共用样本（astock/factors.py:256-297，mask.tobytes 分组；test_compute_ic_does_not_share_samples_between_missing_patterns 以 1e-12 验证）；
#2 IC、分位均值（Q1–Q5、Q5-Q1）原始精度 1e-9 + 表值对照双层覆盖；
#3 性能命令与前后数值均入库可复现；
#4 输出列与顺序不变，neutralize=False 快路径保留；
#5 目标 15 passed、相关 93 passed、全量 1214 passed/0 failed、ruff/mypy 47 files、main CI 全绿。
无 openP0/openP1，满足完全解决条件。

五、残留观察（P2 提示级，不阻断、不新增 issue）
两条第 2 轮 P2 在台账标 fixed，但 7395310/当前 HEAD 中 astock/factors.py:311 仍写「11 个因子共用同一份日期分组与缺失掩码」，tests/test_factors_panel.py:642-649 仍由测试用 IC 重算 t/p（未调用 compute_ic 的 t/p）。属注释措辞与测试声明范围问题，不影响正确性、验收与合并；建议后续触碰 factors.py 时顺手改成「每个因子按自身掩码独立中性化」并抽 _ic_stats 共用，无需为此外开评审轮。

六、结论
plan-20261130-003 已完全解决：P0/P1 全部闭环，代码合并入 main（86cdb7c），CI 全绿，证据链完整。developer 无需再改代码；剩余仅为可选的 P2 文案清理。

## 本轮问题

本轮未记录问题。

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
