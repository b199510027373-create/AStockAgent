# AStockAgent 连续 5 个实盘交易日验收复盘（2026-12-01 ～ 2026-12-07）

> 计划项：`plan-20261201-001`（最新改动后的 5 个实盘交易日复验：空值修复 + 数据缓存 + 证据链）
> 验收执行时间：2026-12-07 21:19:03（Asia/Shanghai）
> 代码基线：main @ `5fe6534`（12-05，仅文档改动）；运行时代码自 12-01 01:58 起未再变化
> 结论：**通过**（5/5 success，`--report 5` exit 0，心跳无告警，无 EventFrame 空 code 失败）

## 1. 窗口与口径

本轮重新起算的窗口是 **2026-12-01、12-02、12-03、12-04、12-07**（12-05/06 为周末，无 close job；jobs 表亦无对应行，已核对）。

选择依据：

- 研报空 `ts_code` 修复（`442fbb9`，PR #43）与“契约错误不被降级吞掉”（`e74b994`，PR #73）分别于 12-01 前合入 main；数据缓存/重试/新鲜度（`afde087`、`86cdb7c`、`cb41a0f`）与 run_id 证据链回归（`2a4ce72`）亦在 12-01 00:00 前合入。
- 本轮首个 close job 于 2026-12-01 16:45 运行，因此 5 个交易日全部跑在修复后的代码上。
- 按任务约定，11/16–11/20 失败样本与 11/23–11/27 旧窗口不计入本轮。

## 2. 验收命令与原始快照

```
python -m astock.jobs --report 5
-> exit 0
-> 2026-12-07 21:19:03，all_success=true，passed=5/5
```

完整输出已冻结为文件（每 30 分钟计划任务会重写 `acceptance_5d.json`/`.ok`，mtime 不能当稳定锚点，故以手工快照哈希为准）：

| 快照 | 文件 | SHA256 |
| --- | --- | --- |
| 报告 | [docs/AStockAgent_scheduler_5d_report_2026-12-07.json](AStockAgent_scheduler_5d_report_2026-12-07.json) | `dfef27fa89190bc08a50971ea1f4ac7f7ab93a0c6e18b2ea2fac0a07de4c6fca` |
| 心跳 | [docs/AStockAgent_scheduler_5d_heartbeat_2026-12-07.json](AStockAgent_scheduler_5d_heartbeat_2026-12-07.json) | `a6e6cd7b2e15da10166fe5eb4dc1bf76fdb8d1c455a0928b4d9356a0c16e443e` |

报告 JSON（节选，完整见快照文件）：

```json
{
  "days": 5, "requested": 5, "all_success": true, "passed": 5,
  "rows": [
    {"trade_date": "2026-12-01", "status": "success", "attempts": 1,  "late_by_min": 5.4,   "as_of": "2026-12-01", "finished_at": "2026-12-01T16:46:06"},
    {"trade_date": "2026-12-02", "status": "success", "attempts": 13, "late_by_min": 365.1, "as_of": "2026-12-02", "finished_at": "2026-12-02T22:45:48"},
    {"trade_date": "2026-12-03", "status": "success", "attempts": 1,  "late_by_min": 5.2,   "as_of": "2026-12-03", "finished_at": "2026-12-03T16:45:54"},
    {"trade_date": "2026-12-04", "status": "success", "attempts": 2,  "late_by_min": 5.4,   "as_of": "2026-12-04", "finished_at": "2026-12-04T16:46:07"},
    {"trade_date": "2026-12-07", "status": "success", "attempts": 1,  "late_by_min": 5.2,   "as_of": "2026-12-07", "finished_at": "2026-12-07T16:46:19"}
  ],
  "generated_at": "2026-12-07T21:19:03"
}
```

```
python -m astock.jobs --heartbeat
-> exit 0
-> ok=true, initialized=true, reference_trade_date=2026-12-07, streak=0, missed_days=[], alerted=false
```

## 3. 逐日 close job 台账（jobs 表 + run_id）

| 日期 | job_key | status | attempts | started_at | finished_at | late_by_min | as_of | run_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-01 | 2026-12-01:close | success | 1 | 16:45:22 | 16:46:06 | 5.4 | 2026-12-01 | `rec_20261201T164522_605abed8` |
| 2026-12-02 | 2026-12-02:close | success | 13 | 22:45:07 | 22:45:48 | 365.1 | 2026-12-02 | `rec_20261202T224507_48d0f1ae` |
| 2026-12-03 | 2026-12-03:close | success | 1 | 16:45:13 | 16:45:54 | 5.2 | 2026-12-03 | `rec_20261203T164513_7e6cdea5` |
| 2026-12-04 | 2026-12-04:close | success | 2 | 16:45:21 | 16:46:07 | 5.4 | 2026-12-04 | `rec_20261204T164521_95a1ca14` |
| 2026-12-07 | 2026-12-07:close | success | 1 | 16:45:11 | 16:46:19 | 5.2 | 2026-12-07 | `rec_20261207T164511_1f0fe7af` |

说明：

- 5 个交易日全部 `status=success`、`error=None`；`late_by_min` 均远小于补偿窗口 16:40–23:00。
- 12-04 的 `attempts=2`：日志仅记录 16:45:01 一次 `close job start`，runs 表也只有一条 12-04 run；首次尝试在创建 run 之前中断（未落任何输出），因此无法从 run_id 追溯首败，见 §7 剩余风险。
- 12-02 的 13 次尝试均可在日志中逐条定位（见 §7）。

## 4. 证据链核对（runs / items / evidence）

5 个成功 run 均为 `schema_version=2`、`source=live`、`status=success`，`data_as_of` 等于对应交易日：

| 交易日期 | run_id | data_as_of | tradable_from | generated_at | items | evidence | pub_time > generated_at |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-01 | `rec_20261201T164522_605abed8` | 2026-12-01 | 2026-12-02 | 16:45:22 | 5 | 28 | 0 |
| 2026-12-02 | `rec_20261202T224507_48d0f1ae` | 2026-12-02 | 2026-12-03 | 22:45:07 | 5 | 31 | 0 |
| 2026-12-03 | `rec_20261203T164513_7e6cdea5` | 2026-12-03 | 2026-12-04 | 16:45:13 | 5 | 28 | 0 |
| 2026-12-04 | `rec_20261204T164521_95a1ca14` | 2026-12-04 | 2026-12-07 | 16:45:21 | 5 | 26 | 0 |
| 2026-12-07 | `rec_20261207T164511_1f0fe7af` | 2026-12-07 | 2026-12-08 | 16:45:11 | 5 | 27 | 0 |

- 每日 5 条 items、26–31 条 evidence，`evidence.pub_time` 均不晚于 `runs.generated_at`（future_ev=0），没有“用未来信息”的泄漏。
- 12-04 的 `tradable_from=2026-12-07` 正确跨过周末；其余依次为下一交易日，交易日历来自 `cache/trade_cal.parquet`。

## 5. 数据缓存与新鲜度核对（runs.diagnostics）

5 个 run 的 `diagnostics_json` 中降级/陈旧字段全部干净：

| 字段 | 12-01 | 12-02 | 12-03 | 12-04 | 12-07 |
| --- | --- | --- | --- | --- | --- |
| degraded_codes / stale_codes / failed_codes | [] | [] | [] | [] | [] |
| market_degraded / stale_data / accepted_degraded_stale | false | false | false | false | false |
| stale_guard | enforced | enforced | enforced | enforced | enforced |
| evidence_dropped / industry_relaxed | 0 / false | 0 / false | 0 / false | 0 / false | 0 / false |

缓存行为旁证：

- `cache/tushare_health.json`（12-07 16:46:18 写入）显示当日 `daily` 49/49 成功、0 失败、0 连续失败、熔断未打开；12-02 的 provider 故障在恢复后由缓存/重试链路正常取到当日行情。
- `cache/` 跨日持久：1878 个文件、约 43 MB，`daily/*_v3.parquet` 在 12-07 16:45:20 更新，`events/freshness.json` 当日 16:46:07 写入，说明缓存没有再出现“跨日漏掉迟到 K 线”的问题（对应 `afde087` 修复）。
- 缓存目录中 10-26 起的历史文件仍在，未出现被 12-01 后改动清空/失效的迹象。

## 6. 心跳核对

- 计划任务每 30 分钟执行 `maintenance`，窗口内共 **62** 条心跳记录，全部 `ok=true`、`initialized=true`、`alerted=false`：
  - 12-01：13 条，streak=0
  - 12-02：13 条，streak ∈ {0,1}（首次成功前 missed_days 只含 12-02，streak=1，未到阈值 2，不告警；22:45 成功后归零）
  - 12-03：13 条，streak=0
  - 12-04：13 条，streak=0
  - 12-07：10 条（16:45–21:15），streak=0
- `data/recommendations/scheduler_alerts.jsonl` 最后一条仍为 **2026-11-19 17:23:18**（streak=9，旧窗口），本轮窗口未追加任何告警。
- 日志中唯一一次 `heartbeat_failed` 出现在 **2026-11-25 16:45:19**（Tushare token 过期，旧窗口，早于本轮起算点），与本轮无关。
- `scheduler_state.json` 仍停留在 `last_run_date=2026-11-06`，仅作为迁移源只读保留，权威状态在 jobs 表（符合 ADR-004）。

## 7. 窗口内异常与处置

### 7.1 2026-12-02 Tushare `daily` 返回 HTML（本窗口唯一异常）

- 现象：16:45–22:15 共 **12 次**失败，日志（`data/recommendations/scheduler_task.log`，行 5388/5878/…/10778）均为
  `Tushare 告警[api_failure] daily 调用失败：daily: 重试 3 次仍失败：daily: 返回不是 JSON: <!doctype html>`。
- 性质：Tushare 服务端维护/风控返回 HTML 页面，属外部 provider 故障，**不是 EventFrame 空 code**，也不是本地缓存/契约问题。
- 调度行为：每次失败后 `--report 5` 均 exit=2（窗口 4/5），计划任务不写 `acceptance_5d.ok`，未误报通过。
- 恢复：22:45:01 第 13 次尝试成功（`rec_20261202T224507_48d0f1ae`，attempts=13），22:45:59 `--report 5` exit=0 并 `ACCEPTANCE PASS`。补偿窗口（16:40–23:00）内自愈，按验收口径无需重新起算。

### 7.2 2026-12-04 `attempts=2` 的追溯缺口

- jobs 表记录 `attempts=2`，但日志只有一次 `close job start`（16:45:01），runs 表只有一条成功 run，首败没有留下任何输出或 run_id。
- 影响：不违反“5 日全 success”，但“失败可定位到 run_id”在该日仅能定位到成功 run；首败原因不可考（推测为创建 run 前的进程中断/瞬时错误）。
- 处置：列入剩余风险；若后续再出现同类无输出失败，可在 `run_daily_job.py` 的失败分支补写 stderr/exit code，或把 attempts 递增点同步写一条 job 事件。

### 7.3 未出现的故障

- 全日志 12227 行中 `EventFrame`、`契约校验`、`非空值`、`empty code` 命中数均为 **0**，11-20 那类 `[EventFrame] 列 ['code'] 存在非字符串或空值` 未再出现。
- 12-05/12-06 周末无 close job，jobs 表无对应行，符合交易日历。

## 8. 自动化验证

| 命令 | 结果 |
| --- | --- |
| `.venv\Scripts\python.exe -m pytest tests/test_scheduler_ledger.py -q` | 25 passed |
| `.venv\Scripts\python.exe -m pytest tests/test_research_semantics.py -q` | 127 passed（新增达标分支前缀、§1.1 同步与 live_days=21 次日模拟断言） |
| `.venv\Scripts\python.exe -m pytest tests -q` | 1267 passed, 3 skipped, 52 subtests passed |
| `.venv\Scripts\python.exe -m mypy astock app.py` | Success: no issues found in 47 source files |
| `.venv\Scripts\python.exe -m ruff check astock tests` | All checks passed! |
| `.venv\Scripts\python.exe -m compileall -q astock app.py` | exit 0 |
| `python -m astock.jobs --report 5` | exit 0，5/5 success（§2） |
| `python -m astock.jobs --heartbeat` | exit 0，ok=true，streak=0（§2） |

本轮为验收复验；评审返工新增 `astock/scheduler.py` 的 attempt-start/失败 traceback 日志，以及 `astock/use_cases.py` 的 §1.1 自动同步（`conclusions_section`/`write_conclusions`）并补达标分支“实盘交易日 N/20”前缀；12-07 已用 `--research-review --force` 重新生成报告与 §1.1。上述测试确认验收基线代码与返工改动均无回归。

## 9. 验收结论

| 验收标准 | 结果 | 证据 |
| --- | --- | --- |
| 连续 5 个交易日 close job 全部 success，无 EventFrame 空 code 失败 | ✅ | §2 报告 5/5；§7.3 全日志 0 命中 |
| 每天 attempts/heartbeat 记录完整，失败可定位到 run_id | ⚠️ 部分通过 | §3 jobs 表 + 62 条心跳；12-02 失败逐条可查、成功 run_id 可定位；12-04 attempts=2 但首败无 run_id/日志 → 跟进项 `plan-20261207-008`（已补 attempt-start 日志与回归测试） |
| 第 5 日 `python -m astock.jobs --report 5` 输出 5/5 success | ✅ | exit 0，`all_success=true`，`passed=5/5` |
| 若中途失败，记录原因并从下个交易日重新起算 | ✅（12-02 在补偿窗口内自愈，无需重起算） | §7.1 12 次失败 + 22:45 成功 |

## 10. 剩余风险

1. **12-04 首败无痕迹（部分缓解）**：attempts=2 但首败无失败输出/run_id；`astock/scheduler.py` 已补「调度尝试开始」与带 attempt 的失败 traceback（`test_run_once_logs_attempt_start_and_failure`），之后同类失败会落 `scheduler.log`；历史 12-04 行无法回填，遗留事项由跟进项 `plan-20261207-008` 跟踪（同时查明 12-05 force 重跑未落 runs 行的原因）。
2. **12-02 依赖外部 provider 恢复**：若 Tushare 故障超过补偿窗口（23:00），该日将 stale 并从下一交易日起算；本轮未触发。
3. **日志编码混杂**：`scheduler_task.log` 同时含 GBK 与 UTF-8 段落（历史遗留），新增输出为 UTF-8；解析工具需用 `errors=replace`，否则中文行会乱码。
4. **报告 JSON 不含 run_id/证据链摘要**：`--report 5` 仅输出 jobs 字段，证据链核验需另查 DB（本复盘已手工核对）。如需长期自动化，可扩展报告字段。
5. **达标后结论页漂移（已修复）**：`auto_review` 现在用同一 `ResearchReview` 同步刷新 `docs/AStockAgent_live_sample_review.md` 与 `docs/AStockAgent_research_conclusions_v1.3.md` §1.1（含 marker、台账表、逐 horizon 表与判读）；两者都最新才幂等返回。12-07 已重新生成，下个交易日结算推进后两处会一起前移（`test_auto_review_advances_conclusions_to_next_close` 覆盖 live_days=21 次日模拟）。

## 11. 变更记录（评审返工）

- `rev-20261207-001`（第 1 轮，request_changes，P1×2 + P2×3）：P1#1 AC2 证据缺口 → AC2 标「部分通过」+ 跟进项 `plan-20261207-008`，`astock/scheduler.py` 补 pre-run attempt 日志与失败 traceback；P1#2 §1.1 漂移 → `auto_review` 与 CLI 均同步生成 §1.1（`conclusions_section`/`write_conclusions`），12-07 重新生成两文档；P2#3 §4 引用改为 `AStockAgent_live_sample_review.md` §4；P2#4 §8 断言措辞修正；P2#5 达标分支补 `实盘交易日 30/20` 断言。
- 新增测试：`test_scheduler_ledger.py::test_run_once_logs_attempt_start_and_failure`；`test_research_semantics.py::test_auto_review_advances_conclusions_to_next_close`、`_conclusions_doc` fixture、CLI 同步断言，以及 auto_review 两个既有用例的 §1.1 同步断言。
