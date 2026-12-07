# 调度首败可追溯性复盘（2026-12-04 close job，attempts=2）

> 计划项：`plan-20261207-008` · 2026-12-08 · 关联 `plan-20261201-001` / reviewer `rev-20261207-001` P1#1

## 1. 结论

1. **12-04 close job 不存在「首败」**。`scheduler.log` 中 `2026-12-04:close` 只有一次自动尝试：
   16:45:21 `attempt=1` → 16:46:07 `完成：success`，run_id=`rec_20261204T164521_95a1ca14`。
2. **`jobs.attempts=2` 来自 2026-12-05 20:24 的手动 `--force` 重跑**（同一幂等键
   `2026-12-04:close`，`late_by=1664m`，`attempt=2`），该次也成功生成了 JSON
   `data/recommendations/recommend_20261205_202422_3ce2c8cb.json`。
3. **12-05 重跑并非「未落 runs 行」，而是写入成功后被人工回滚删除**。12-05 20:26 的
   周期复核会话按「同一天多次重跑只算一次」口径做了手术式回滚，删除了 runs 1 行与
   tracking 15 行、把 jobs 行恢复指向 12-04 的 run_id，但：
   - 漏删了该 run 的 `items` 5 行与 `evidence` 26 行 → 形成孤儿行；
   - 未把 `jobs.attempts` 从 2 复原为 1；
   - 该次 JSON 保留在磁盘，CSV 缺失（原因未能独立证明，见 §5）。
4. 因此 reviewer 看到的「attempts=2 但只有一次成功日志、首败输出不可见」是**回滚残留的
   数据不一致**，不是调度器丢日志。Windows Task Scheduler Operational 日志在
   12-04 16:30–18:00 为空，与「确实没有失败」一致；新方案不再依赖该日志。
5. 已完成的修复：清理孤儿行并写入 **run tombstone**（防止 `ledger sync` 从 JSON 复活该
   run）；新增只读巡检工具 `tools/dispatch_traceability.py`；补充测试。12-04 起的失败
   attempt 追溯机制（`调度尝试开始` + `失败（attempt=N）`+ traceback）已于 2026-12-07
   23:01 的 `4586ea2` 落地，生产进程首次生效批次是 2026-12-08 16:40 close。

## 2. 事件时间线

| 时间 | 事件 | 证据 |
| --- | --- | --- |
| 2026-12-04 16:45:21 | 自动 close 批次 attempt=1 启动 | `data/recommendations/scheduler.log` |
| 2026-12-04 16:46:07 | 完成：success，run_id `rec_20261204T164521_95a1ca14` | 同上；`runs`/`jobs` |
| 2026-12-04 16:30–18:00 | Task Scheduler Operational 无记录 | `Get-WinEvent`（本机） |
| 2026-12-05 20:24:04 | 手动 `--once --slot close --force`：attempt=2 启动 | `scheduler.log` |
| 2026-12-05 20:24:23 | 完成：success；生成 `recommend_20261205_202422_3ce2c8cb.json` | 同上；JSON `generated_at` |
| 2026-12-05 20:26 | 人工回滚：删 runs 1 行 + tracking 15 行，恢复 jobs 指向 12-04 run | `ho-20261205-001`、`worklog/2026-12.jsonl:66` |
| 2026-12-07 23:01 | `4586ea2` 增加「调度尝试开始」与失败 attempt traceback | `git show -s 4586ea2` |
| 2026-12-08 01:20 | 巡检发现 `rec_20261205T202404_3ce2c8cb` 的 5 items/26 evidence 为孤儿行 | 本报告 |

## 3. 根因

- **直接原因**：回滚脚本只覆盖 `runs` 与 `tracking`，未覆盖 `items`/`evidence`；同时
  未恢复 `jobs.attempts`。回滚目标是「同日重复 run 不计入样本」，但残留证据把
  「一次被删除的重跑」误读成「一次失败尝试」。
- **为什么之前无法取证**：旧版 `run_once` 只在 run 创建并写入 `runs` 之后才写
  `attempt` 日志，失败分支的 traceback 也不带 attempt；进程在创建 run 前崩溃时
  `jobs`/`runs` 均无痕迹。`4586ea2` 已在触碰台账前写「调度尝试开始」，并在失败分支
  写 `失败（attempt=N）：<traceback>`。
- **不是 Windows 计划任务的问题**：Task Scheduler 在 12-04 16:30–18:00 无记录，恰好
  对应「没有失败尝试」。新方案把可追溯性放在应用侧日志 + `jobs`/`runs`，不依赖
  操作系统历史日志。

## 4. 修复与验证

### 4.1 数据修复（本地 ledger，一次性）

- 删除前备份：`data/astock.db.bak-orphans-20261208`（sqlite backup API，未入库）。
- 删除 `rec_20261205T202404_3ce2c8cb` 的孤儿行：items 5、evidence 26、tracking 0。
- 写入 `run_tombstones`：`rec_20261205T202404_3ce2c8cb`，原因
  `12-05 20:24 rollback leftover; duplicate close run ... deleted 2026-12-05`。
- 清理后 ledger：`runs=83, items=403, evidence=1044, jobs=23, tracking=855`；
  `audit` 返回 `ok=true, orphans=[], issues=[]`。
- 未改 `runs` 行数（83）与 `jobs` 行；实盘复核口径不受影响。

### 4.2 代码

- `astock/ledger.py`：新增 `run_tombstones` 表、`find_orphans()`、
  `prune_orphans(dry_run=True)`；`sync_json_dir()` 跳过 tombstone run，避免
  `python -m astock.ledger sync` 把已回滚批次重新写回 runs。
- `tools/dispatch_traceability.py`：只读 `audit`（attempt 标记、失败 traceback、
  jobs.attempts 与日志缺口、孤儿行）与 `prune`（默认 dry-run，`--yes` 才写）。
- 未改 `astock/scheduler.py` 运行时行为，避免扩大回归面（12-04 追溯机制已由
  `4586ea2` 覆盖）。

### 4.3 测试

| 命令 | 结果 |
| --- | --- |
| `pytest tests/test_scheduler_ledger.py tests/test_backfill_ledger_contract.py tests/test_dispatch_traceability.py -q` | 39 passed（scheduler 27） |
| `python -u -m pytest tests -q -m "not png and not live" --timeout=90` | 2 failed, 1291 passed, 9 deselected, 70 subtests passed, 309.01s |
| `ruff check astock/scheduler.py astock/jobs.py astock/ledger.py tools/dispatch_traceability.py tests/test_scheduler_ledger.py tests/test_backfill_ledger_contract.py tests/test_dispatch_traceability.py` | All checks passed |
| `mypy astock tools/dispatch_traceability.py` | Success: no issues found in 47 source files |

全量 2 个失败均为本机环境问题，与本次改动无关，且已在 clean HEAD
（`761d9cc`，worktree `.pytest-tmp/head-check`）复现：

- `tests/test_product_docs_consistency.py::test_product_materials_share_same_facts`：
  Windows 控制台 GBK 与测试 `encoding="utf-8"` 冲突；设 `PYTHONIOENCODING=utf-8`
  后通过，clean HEAD 不设时同样失败。
- `tests/test_public_release.py::HistoryCleanerTests::test_verify_apply_and_recheck`：
  `git filter-branch` 调起 `sh.exe` 时报
  `couldn't create signal pipe, Win32 error 5`（本会话沙箱不允许命名管道），
  clean HEAD 同样失败。该测试只覆盖 `tools/clean_git_history.py`，与本次文件无交集。
- 从仓库根直接 `pytest -q` 会因 `_archive/` 内不可读目录产生 74 个 collection error；
  正确入口是 `pytest tests`。

新增测试：
- `tests/test_scheduler_ledger.py::OrphanRowRepairTests`：孤儿计数、dry-run 不删、
  真删后写 tombstone。
- `tests/test_backfill_ledger_contract.py::SyncJsonDirTests::test_tombstoned_run_is_not_reimported`。
- `tests/test_dispatch_traceability.py`：attempt 标记 + traceback、缺失 traceback、
  attempt 缺口、孤儿行、`--since` 过滤。

> 本机测试环境提示：Python 3.13 的 `tempfile.mkdtemp` 使用 `mkdir(0o700)`，在本会话
> 沙箱 ACL 下新建目录不可写；本次通过临时插件（`.pytest-tmp/_dsh_tmpfix.py`，不入库）
> 改用 0o777 并忽略清理错误。CI/Linux 不受影响。

## 5. 未决项

- **CSV 缺失原因未知**：`_save` 先写 CSV 再写 JSON，若 CSV 从未写入则 JSON 也不应存在；
  现存 JSON 与缺失 CSV 只能说明回滚时还删除了 CSV（或事后清理），未能独立证明。
  该 run 的完整推荐内容仍可从 JSON 复核，且 JSON 已标记 tombstone，不影响台账。
- `jobs.attempts` 仍为 2（保留「12-05 确实手动重试过一次」的事实）；报告与巡检工具
  已明确它不对应失败。
- 历史 `jobs` 行中存在 `2026-11-02` attempts=0、run_id=`close` 的遗留行（旧数据），
  不影响 12-04 起的追溯口径。

## 6. 验收对照

| 验收标准 | 状态 | 说明 |
| --- | --- | --- |
| 12-04 起所有调度失败 attempt 均能在 `scheduler.log` 找到 `attempt=N` + traceback，无需 Task Scheduler 历史 | **机制已具备，观察中** | 12-04 至今无失败 attempt；`4586ea2` 已写尝试开始 + 失败 traceback，`audit` 可校验；生产首次覆盖 2026-12-08 16:40 批次 |
| 查清 12-05 force 重跑为何未落 runs 行，并给出结论 | **已完成** | 已落库后被 12-05 20:26 人工回滚删除；孤儿行为回滚遗漏，已清理并 tombstone |
| 连续 10 个交易日 close job 复核无同类不可追溯事件 | **未完成（观察期）** | 交易日窗口 2026-12-08 ～ 2026-12-19（10 个交易日）；每日收盘后执行 `python -m tools.dispatch_traceability audit --since 2026-12-08`，记录结果 |

> **排期冲突**：本计划项 due=2026-12-14，但 10 个交易日观察最早 2026-12-19 结束。
> 2026-12-14 只能完成前 5 个交易日复核；建议到期时按「机制已交付、观察期顺延」复评，
> 或以独立跟进项承载剩余观察。

## 7. 日常巡检

```powershell
# 只读巡检（退出码 1 = 发现问题）
python -m tools.dispatch_traceability audit --since 2026-12-08
python -m tools.dispatch_traceability audit --json

# 清理孤儿行（默认 dry-run；--yes 才删除并写 tombstone）
python -m tools.dispatch_traceability prune --dry-run
python -m tools.dispatch_traceability prune --yes `
  --backup data/astock.db.bak-orphans-YYYYMMDD --reason "..."
```

`audit` 判定规则：
- `失败（attempt=N）` 后续块必须含 `Traceback (most recent call last)`；
- `jobs.attempts` 大于同 key 日志最大 attempt → 缺口；
- `items`/`evidence`/`tracking` 中存在 `run_id` 不在 `runs` 的行 → 孤儿。

## 8. 证据路径

- 日志：`data/recommendations/scheduler.log`
- 12-05 JSON：`data/recommendations/recommend_20261205_202422_3ce2c8cb.json`
- 回滚记录：`.devloop/handoffs/ho-20261205-001.md`、`.devloop/worklog/2026-12.jsonl`
- 备份：`data/astock.db.bak-orphans-20261208`
- 巡检工具：`tools/dispatch_traceability.py`
