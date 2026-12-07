# PR 评审：评审：最新改动后的 5 个实盘交易日复验（空值修复 + 数据缓存 + 证据链）

> 自动生成于 2026-12-07T14:28:33.295Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261207-001`
- 计划项：`plan-20261201-001`
- 分支：`chore/plan-20261201-001-5d-reaccept` → `main`
- 轮次：第 1 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-5b012c6f-1d59-4092-b253-be82e6fc0183`
- 本轮问题：5（P0 0 / P1 2 / P2 3）
- 线程未闭环：P0 0 / P1 2 / P2 3

## 本轮结论

第 1 轮全量评审（7 个文件，branch chore/plan-20261201-001-5d-reaccept vs main）完成，结论 request_changes：openP0=0，openP1=2，openP2=3。

已验证通过：AC1 连续 5 个交易日 close job 全部 success（12-01/12-02/12-03/12-04/12-07，12-02 在 22:45 补偿成功）；AC3 `--report 5` 输出 5/5、all_success=true；AC4 12-02 的 12 次失败逐条可查且未超出 16:40–23:00 补偿窗口；62 条心跳全部 ok=true；全日志无 EventFrame/空 code 命中；research 126 passed、full 1265 passed/3 skipped、mypy 47 files、ruff、compileall 均通过。`use_cases.py` 的 no_alpha 分支已补“实盘交易日 N/gate”前缀，当前 20/20 快照与 §1.1/marker 一致。

未解决 P1（合并 #77 前必须处理）：
1) iss-mxdd7lc3-c0d797 — AC2 未真正满足。12-04 attempts=2，但首败在创建 run 前中断，日志无输出、无 run_id；验收文档 §9:156 仍标 ✅，与计划“失败可定位到 run_id”冲突。修复：补齐 Task Scheduler/日志中的首败时间、exit code、stderr；或把 AC2 改为“部分通过”并创建带 owner/date 的后续计划项，在 astock/scheduler.py 创建 run 前增加 attempt-start/failure 日志与对应回归测试。条件满足后才可关闭。
2) iss-mxdd7nyl-723687 — 达标后 auto_review 每个收盘批次重写 docs/AStockAgent_live_sample_review.md，而 docs/AStockAgent_research_conclusions_v1.3.md §1.1 是静态快照；12-08 结算推进后 LiveSampleReviewSyncTests 必红（验收文档 §10.5 已承认）。修复：让 auto_review 用同一 ResearchReview 同步生成 §1.1 marker/表格，或改测试为只校验自动生成字段并增加“§1.1 落后于报告”的显式 stale 检查；补一个 live_days=21 的次日模拟测试。不能只删/弱化 parity 断言。

未解决 P2（同批修复或明确跟进）：
3) iss-mxdd7qaf-1ddc69 — research_conclusions §1.1:62 “正式结论见 §4”指向同文档 §4“口径限制”，应改为指向 `AStockAgent_live_sample_review.md` §4。
4) iss-mxdd7sfs-158293 — 验收文档 §8:141 把新增 `实盘交易日 2/2` fixture 断言写成“20/20 进度”断言；20/20 实际由既有 LiveSampleReviewSyncTests:2923 覆盖，需改写措辞。
5) iss-mxdd7uj9-525af1 — significant 分支新增的 `实盘交易日 N/gate` 前缀无单测断言；在 test_significant_result_must_discuss_independence 增加 `实盘交易日 30/20` 断言。

完全解决判定：上述 5 条全部关闭（或 P2 明确转入带 owner/date 的后续计划且不影响本次验收），合并前重跑 `pytest tests/test_research_semantics.py -q`、全量 pytest、mypy、ruff，并完成 live_days=21 的次日 auto_review 同步验证；AC2 必须附首败证据或明确标为部分通过并登记跟进项。满足后由开发提交第 2 轮评审，方可 approve。

## 本轮问题

### P1 · 达标后 auto_review 每日重写报告，§1.1 静态快照必然漂移，次日测试必红

- 位置：`astock/use_cases.py:1236-1253`
- 状态：未闭环
- 置信度：0.9

**证据**

astock/scheduler.py:608-615 calls use_cases.auto_review() after every successful close, and auto_review (astock/use_cases.py:1236-1253) rewrites docs/AStockAgent_live_sample_review.md whenever the full text changes (e.g. T+1 settlement advances). But docs/AStockAgent_research_conclusions_v1.3.md §1.1 is a static 20/20 snapshot. The acceptance doc admits this at line 166: after the next trading day the report moves while §1.1 does not, so LiveSampleReviewSyncTests (tests/test_research_semantics.py:2787-2954, especially the marker/§1.1 parity at 2923) will fail on 12-08. The current green state is only a one-day snapshot, not a stable acceptance state; relaxing the test would remove the only guard.

**建议**

Before merge #77, make the post-gate output a single source of truth: either (a) have auto_review also rewrite the §1.1 marker/table from the same ResearchReview (a generated block or explicit refresh step) so the report and ¥1.1 move together, or (b) change LiveSampleReviewSyncTests to compare only auto-generated fields and add a separate stale-conclusion check that fails with a clear message when §1.1 lags the report. Add a regression test that simulates the next close with live_days=21 (report newer than §1.1) and asserts the chosen behavior. Do not simply delete/soften the parity assertion without a replacement stale check.

### P1 · AC2 未真正满足：12-04 首败无 run_id/日志，验收表却标 ✅

- 位置：`docs/AStockAgent_scheduler_5d_acceptance_2026-12-07.md:68,127-128,156`
- 状态：未闭环
- 置信度：0.92

**证据**

§9 line 156 marks “每天 attempts/heartbeat 记录完整，失败可定位到 run_id” as ✅（12-04 首败见 §7.2 缺口），while §7.2 lines 127-128 admit: “jobs 表记录 attempts=2，但日志只有一次 close job start（16:45:01），runs 表只有一条成功 run，首败没有留下任何输出或 run_id”“首败原因不可考”。Line 68 repeats that the first attempt was interrupted before run creation. The only 12-04 run_id in §3 is the successful rec_20261204T164521_95a1ca14, which cannot identify or explain the failed attempt. This directly contradicts the plan acceptance criterion “失败可定位到 run_id”; the success evidence cannot compensate for a failed attempt with no trace.

**建议**

Do not mark AC2 ✅ or the overall conclusion 通过 for this criterion. Either (a) recover the first-failure evidence from Windows Task Scheduler history / scheduler_task.log (attempt timestamp, exit code, stderr) and attach it, or (b) change AC2 to 部分通过 and create a follow-up plan item with owner/date to add attempt-start/failure logging in astock/scheduler.py before run creation: log attempt number, job key, timestamp, exception/stderr and exit code; add a regression test that raises before _insert_run and asserts the log contains the attempt trace. Close AC2 only when the trace exists or the plan explicitly records the criterion as partial with a tracked remediation.

### P2 · 结论页 §1.1 的“正式结论见 §4”指向同文档“口径限制”，不是报告 §4

- 位置：`docs/AStockAgent_research_conclusions_v1.3.md:62`
- 状态：未闭环
- 置信度：0.95

**证据**

docs/AStockAgent_research_conclusions_v1.3.md:62 says “样本达标后的描述性观察（正式结论见 §4 与完整报告）”. In the same document §4 is “## 4. 口径限制” (line 93), not the conclusion state; the formal §4 the text means is in docs/AStockAgent_live_sample_review.md. A reader following the pointer lands on limitations, not on the conclusion; this is a concrete broken cross-reference in the newly refreshed §1.1.

**建议**

Change the parenthetical to “正式结论见 `AStockAgent_live_sample_review.md` §4 与完整报告” (or “见完整报告 §4”), and keep the local §4 reference only for 口径限制. Re-run the docs sync test after the edit.

### P2 · 验收文档 §8 把新增 2/2 fixture 断言写成 20/20 进度断言

- 位置：`docs/AStockAgent_scheduler_5d_acceptance_2026-12-07.md:141`
- 状态：未闭环
- 置信度：0.95

**证据**

docs/AStockAgent_scheduler_5d_acceptance_2026-12-07.md:141 says the research test run includes “本轮新增‘达标分支结论行带 20/20 进度’断言”. The newly added assertion in this diff is tests/test_research_semantics.py:2737 `self.assertIn("实盘交易日 2/2", reached)`, using the gate=2 fixture at 2731-2735. The 20/20 check is enforced by the pre-existing LiveSampleReviewSyncTests marker/§1.1 parity at tests/test_research_semantics.py:2923, not by the new test. The sentence therefore misattributes what the new test proves and overstates the added coverage.

**建议**

Rewrite line 141 to name both checks accurately: “新增 `实盘交易日 2/2` fixture 断言；20/20 与 §1.1 一致性由 `LiveSampleReviewSyncTests` 的 marker/表格校验覆盖”. If the intent is to claim 20/20 coverage, cite the sync test line/name explicitly and keep the 2/2 unit test separate.

### P2 · significant 分支新增的“实盘交易日 N/gate”前缀没有单测断言

- 位置：`tests/test_research_semantics.py:2574-2577`
- 状态：未闭环
- 置信度：0.85

**证据**

The change adds the `实盘交易日 {live_days}/{gate}` prefix to the significant branch at astock/use_cases.py:1005, but tests/test_research_semantics.py:2562-2577 (`test_significant_result_must_discuss_independence`) only asserts “多重检验与样本独立性”, “显著 horizon：T+1, T+5” and “有效独立样本”. It executes the branch but never asserts the new prefix, so deleting or corrupting that prefix would leave the test green. The no_alpha branch is covered by the 2/2 fixture and the docs sync test, but the significant branch's new text has no assertion.

**建议**

In the same test, add `self.assertIn("实盘交易日 30/20", text)` (the fixture uses live_days=30, gate=20) and, if desired, `self.assertNotIn("复核门槛未达", text)`. Run `pytest tests/test_research_semantics.py -q` to confirm. This closes the branch-coverage gap without changing production behavior.

## 变更文件

- `astock/use_cases.py`
- `docs/AStockAgent_live_sample_review.md`
- `docs/AStockAgent_research_conclusions_v1.3.md`
- `docs/AStockAgent_scheduler_5d_acceptance_2026-12-07.md`
- `docs/AStockAgent_scheduler_5d_heartbeat_2026-12-07.json`
- `docs/AStockAgent_scheduler_5d_report_2026-12-07.json`
- `tests/test_research_semantics.py`

## 交给开发会话

1. 在分支 `chore/plan-20261201-001-5d-reaccept` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
