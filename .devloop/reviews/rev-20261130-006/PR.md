# PR 评审：评审：compute_ic 批量中性化与分位/单次 groupby 优化

> 自动生成于 2026-11-30T03:17:39.730Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-006`
- 计划项：`plan-20261130-003`
- 分支：`feat/plan-20261128-005-agent-experience` → `main`
- 轮次：第 1 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-c6a885d9-e811-4225-9f2b-35dcd552bc93`
- 本轮问题：4（P0 0 / P1 2 / P2 2）
- 线程未闭环：P0 0 / P1 2 / P2 2

## 本轮结论

第 1 轮 full 评审 plan-20261130-003 / rev-20261130-006（base main，HEAD 53b6069，任务提交 a8f89bd）。

代码层面：逐项核对 astock/factors.py 的 compute_ic 重写与 main 旧实现（_legacy_cells/_legacy_neutralize 为逐行 oracle）的语义——样本掩码（factor/fwd 双 notna，<10 跳过，<20 不中性化）、设计矩阵（const + 排序后 drop-first 行业哑变量 + log 市值中位数填充）、多 RHS lstsq 分列解、rank/qcut 边界（include_lowest/right + searchsorted side="left"）、bincount 桶均值、分位聚合与排序——未发现正确性分叉；P0 无。性能目标 0.767s/0.657s 相比 profile 的 10.8–13.3s 达成，但证据可复现性不足。

未通过项（openP1=2、openP2=2，verdict=request_changes）：
- P1 iss-mx2p6dkl-b1454c：分位均值只用 round 到 0.01% 的表值比 1e-9（tests/test_factors_panel.py:543-562），未证明验收 #2 的原始均值 1e-9 等价。由 developer 在 tests/test_factors_panel.py 增加原始分位均值对照（复用 _legacy_cells 的逐日 q Series 或暴露纯函数）后关闭。
- P1 iss-mx2p6dm1-0f1374：全量测试证据为 2 failed + 1 deselected（且 deselect 了质量门禁用例），与验收 #5「全绿」不符；当前 HEAD 无复跑记录。由 developer 在最终提交上不带 --deselect 重跑 pytest tests 并回填 links.test/handoff；若仍有失败须在 base d88b1ef 复现证明既有问题并显式记录豁免，0 failed（或已豁免）后关闭。
- P2 iss-mx2p6ilr-d80a09：neutralize=False 仍无条件构建 industry_codes/log_size（astock/factors.py:352-359），建议移入 neutralize 分支并补一条快路径数值。
- P2 iss-mx2p6inp-827a62：性能命令引用的 .bench_tmp_quick.py 不在仓库，12.569→0.767 不可复现；建议提交基准脚本或标注不可复现。

完全解决判定：以上两条 P1 均修复/证据补齐（openP1=0），P2 酌情处理，且目标 12 passed、相关 90 passed、最终提交全量 0 failed、ruff/mypy 全绿复跑记录入 links.test 后，本轮可判 approve。修复责任在 developer（plan-20261130-003 作者），复审由下一轮 reviewer 按 diff 范围核对。

## 本轮问题

### P1 · 全量测试证据与验收 #5「全绿」不符：记录为 2 failed + 1 deselected，且当前 HEAD 没有复跑证据

- 位置：`docs/AStockAgent_development_status_2026-11-08.md:142-145`
- 状态：未闭环
- 置信度：0.8

**证据**

planItem.links.test 记录的全量命令是 `pytest tests -q --deselect tests/test_ci_quality_gates.py::test_mypy_exclude_matches_frozen_ui_whitelist`，结果为 2 failed, 1205 passed, 3 skipped, 1 deselected；两个失败是 test_ci_quality_gates 的 docs baseline（46 vs 45）与 frozen whitelist 计数。验收 #5 要求「目标测试 + 相关全量测试 + mypy/ruff 全绿」，而交付证据本身是红的，并且通过 deselect 掉一个质量门禁测试来得到「接近绿」的结果。当前 HEAD 53b6069 上 docs/.coveragerc 已对齐（13773/2489=81.93%、13773/2493=81.90%、47 files），mypy 白名单非 UI 模块数 46 与 EXPECTED_CHECKED_MODULES 一致，说明这两个失败很可能已在 6b9dc0e/d0b38b8 修掉，但仓库内没有 53b6069 的全量运行记录（.tmp-run-full*.txt 均为 956/961 passed 的过期日志），无法复核「全绿」。

**建议**

在最终提交（53b6069 或后续）上不带 --deselect 重跑 `pytest tests -q`，把命令与完整结果（failed/passed/skipped 数）写进 planItem.links.test 与 handoff；若 test_ci_quality_gates 仍有失败，需在 base 提交 d88b1ef 上复现并证明是既有问题，同时在计划项里显式记录豁免/另立计划项，而不是 deselect 掉门禁测试。只有该记录为 0 failed（或经明确豁免）时才算满足验收 #5。

### P1 · 分位均值未按验收要求的 1e-9 与旧实现比对，只用 round 后的表格值（分辨率 1e-4）

- 位置：`tests/test_factors_panel.py:543-562`
- 状态：未闭环
- 置信度：0.85

**证据**

test_compute_ic_matches_legacy_per_factor_implementation 对 Q1..Q5 与 Q5-Q1% 的断言是 `assert _close(round(float(means[q]), ...) * 100, 2), round(float(legacy_means[q]) * 100, 2)`（543-562 行），即先把分位均值四舍五入到 0.01% 再比 1e-9。分位表的显示分辨率是 1e-4（0.01%），因此原始均值相差 1e-4 量级也能通过；验收 #2 要求的「分位均值（Q1–Q5、Q5-Q1）1e-9 等价」在当前测试里没有被证明。IC 序列本身有 atol=1e-9 的原始值比对，但分位均值没有对应的原始值通道。t/p 同样只比 round 后的表值（对 1e-9 而言过宽，虽然可由 IC 序列的精确相等间接支撑）。

**建议**

在 oracle（_legacy_cells）里保留每个 (因子,日期) 的原始 q Series/均值向量，并直接与被测实现的原始分位均值比较，atol=1e-9、rtol=0：可以新增一个测试专用的小函数（例如在 factors.py 暴露 `_daily_quantile_means(values, fwd, neutralize, industry, size)` 或让 `_ic_and_quantile_means`/`_neutralize_matrix` 的返回保持原始精度），用同一 _mixed_missing_panel 逐日逐因子构造 legacy 的 rank→qcut→groupby 均值并与新实现结果比对；表格 round 后的断言保留作为展示层校验。修完后把该用例名补进 planItem.links.test 的目标测试列表。

### P2 · 性能验收引用的 .bench_tmp_quick.py 不在仓库，前后数值不可复现

- 位置：`.bench_tmp_script.py:56-63`
- 状态：未闭环
- 置信度：0.7

**证据**

planItem.links.test 记录的性能命令是 `python .bench_tmp_quick.py`（min of 3），但仓库里没有该文件；未跟踪的 .bench_tmp_script.py 用的是 `repeat: int = 2`（56-63 行），且其面板/挖空参数与记录一致但脚本本身未入库。也就是说 12.569s→0.767s / 8.517s→0.657s 这组验收 #3 的前后数值无法从仓库按记录的命令复现，只能依赖开发会话里的临时文件。

**建议**

把基准脚本提交到仓库（例如 tools/bench_compute_ic.py，写死 seed 20261130 的面板构造、repeat=3、before/after 两种实现或至少记录 oracle 版本），在 links.test 里改成可复现的仓库内命令；若不想入库，则在验收记录里明确标注「数值来自会话临时脚本、不可复现」，并给出脚本内容摘要，避免后续评审把 0.767s 当成可复核证据。

### P2 · neutralize=False 快路径仍无条件构建行业编码与 log 市值数组

- 位置：`astock/factors.py:352-359`
- 状态：未闭环
- 置信度：0.75

**证据**

compute_ic 在进入逐日循环前无条件执行 `industry_codes, _ = pd.factorize(panel.set_index("code").reindex(codes)["industry"], sort=True)` 与 `size = pd.to_numeric(...)`、`np.log(np.clip(size_arr, 1, None))`（astock/factors.py:352-359），而这两个数组只在 `if neutralize:` 分支（363-365 行）传给 _neutralize_matrix。neutralize=False 的路径因此仍要构造一次全 panel 的行业编码和市值数组（49 代码×133 日期约 6.5k 行，成本不大但纯属浪费），与验收 #4「neutralize=False 快路径保留」的意图不完全一致。

**建议**

把 industry_codes 与 log_size 的构造移进 `if neutralize:` 分支（或在 350 行前先判断 neutralize 再构建），neutralize=False 时直接跳过；移动后重跑 tests/test_factors_panel.py 确认 12 passed，并在性能证据里补一条 neutralize=False 的新数值（当前 0.657s）。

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
- `tools/check_thesis_sync.py`
- `tools/data_health.py`

## 交给开发会话

1. 在分支 `feat/plan-20261128-005-agent-experience` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
