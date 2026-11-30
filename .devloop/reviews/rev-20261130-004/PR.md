# PR 评审：评审：短缓存静默短历史：short_history 诊断与截断缓存回归

> 自动生成于 2026-11-30T00:46:53.034Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261130-004`
- 计划项：`plan-20261130-002`
- 分支：`feat/plan-20261128-005-agent-experience` → `main`
- 轮次：第 1 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-9c804ea6-118c-44b0-b7ce-23923f587013`
- 本轮问题：3（P0 0 / P1 1 / P2 2）
- 线程未闭环：P0 0 / P1 1 / P2 2

## 本轮结论

第 1 轮全量评审（plan-20261130-002，commit fc244bb）结论：request_changes，openP0=0、openP1=1、openP2=2。

验收对照：AC-1（cache min > start_eff 产生含代码/缓存起点/请求起点的诊断）已实现且有测试；AC-2 补抓成功返回完整窗口已测，补抓失败首次在 coverage 可见已测，但失败诊断在后续扫描丢失（P2）；AC-3 截断缓存回归覆盖 build_daily_dataset + load_daily_panel 已测，但「已核实的短历史（新股/停牌）degraded 入集」分支无任何用例（P1）；AC-4 相关全量 136 passed、ruff/mypy 绿（证据对应 fc244bb）。

必须由开发在本分支修复：
1) P1（tests/test_data_pit_events.py）：补 verified/degraded 入集分支回归测试，构造 meta["start"]<=start_eff 且缓存起点更晚的场景，断言 build summary 的 short_history=True/cache_start/requested_start、load_daily_panel 返回完整窗口且 coverage 标 degraded、不再补抓。
2) P2（astock/data.py:1686-1699,1454-1458）：补抓成功但重建数据集抛异常时，旧 meta 会把已 pop 的 code 用 setdefault 重新标成 pending；需记录 resolved 集合并过滤，且重建异常写入 diagnostics。
3) P2（astock/data.py:1099-1103,1028-1041）：短历史补抓失败后 unfetchable 记录丢失 cache_start/requested_start/gap_days，第二次 load_daily_panel 的 coverage["short_history"] 为空、dropped 退化为「扫描无数据或未加载到日线」，需保留 short_history 上下文并补连续两次调用的测试。

其他观察（未单列，因 astock/data.py 同文件 P2 配额已满）：复用数据集时 _short_history_records 不按当前 start_eff 复核，请求窗口变晚（如 years 3→1）后可能出现假「短历史」，建议同轮顺手在 scan_daily 汇总前按 cache_start > start_eff 过滤。

完全解决判定：上述 3 条全部关闭，且在提交后的同一 revision 上跑 `python -m pytest tests/test_data_pit_events.py -k "short_history or truncated" -q`、`python -m pytest tests/test_data_pit_events.py tests/test_data_time_semantics.py tests/test_data_adj_caliber.py tests/test_factors_panel.py -q`、`python -m ruff check astock tests`、`python -m mypy astock app.py` 全绿，并推送后远端 CI 通过。当前分支 ahead 8/behind 13、push/PR/CI blocked（需先 rebase 统筹）；评审期间工作区仍有未提交改动（astock/data.py 的 _dataset_usable base_factor/adj_base 复核与 scan_daily refresh 绕过、astock/factors.py 的 compute_ic 向量化），本轮结论以 fc244bb 为准，rebase/提交后需以新 revision 重跑上述证据。

## 本轮问题

### P1 · 已核实的短历史（新股/停牌）degraded 入集分支没有任何回归测试

- 位置：`tests/test_data_pit_events.py:750-766, 1492-1574`
- 状态：未闭环
- 置信度：0.9

**证据**

本轮新增 4 个用例只覆盖 pending、dataset_status、补抓成功、补抓失败四条路径（tests/test_data_pit_events.py:1492-1574）。helper truncate_cache（:750-766）把 meta["start"] 改成缓存首日 20250107，因此 build_daily_dataset 里的 verified_start（astock/data.py:1164-1169：`requested_start = pd.Timestamp(meta["start"]).normalize()`、`short = bool(cache_start > start_eff)`、`verified_start = bool(short and requested_start is not None and requested_start <= start_eff)`）在这 4 个用例中恒为 False。没有任何用例构造 cache_start > start_eff 且 meta["start"] <= start_eff 的新股/停牌场景，astock/data.py:1195-1205 的 `if short: record.update({"short_history": True, "cache_start": ..., "requested_start": ..., "gap_days": ...})` 与 load_daily_panel 中该 code 不再补抓、以 degraded 状态进入面板并在 coverage 中显示的分支从未执行。这条分支是唯一允许短窗口进入面板/IC 的路径，也是 DESC 声称「显式降级」的核心，一旦回归就会重新变成静默短历史，而现有测试无法发现。

**建议**

在 tests/test_data_pit_events.py 增加一例（可复用 seed 后直接改逐股 meta）：seed 后把 000001.SZ 的 meta["start"] 改回 "20250102"（parquet 仍从 20250107 开始，模拟数据源确认该股从 20250107 才有行情），然后 (a) 调 build_daily_dataset(start=START, end=END) 断言 summary["codes"]["000001.SZ"]["short_history"] is True、cache_start == "20250107"、requested_start == "20250102"、gap_days == 3；(b) 调 load_daily_panel(["000001.SZ"], start=START, end=END, coverage=cov) 断言返回该 code 的 6 行、cov["short_history"][0]["status"] == "degraded"、cov["dropped"] 不含该 code、client 未被再次调用补抓。若认为该分支不应入集，则应改为 build 阶段也标 dropped 并同步调整 DESC——二者选一，但必须有用例锁住。

### P2 · 补抓成功但数据集重建失败时，旧 meta 会把已解决代码重新标成 short_history pending

- 位置：`astock/data.py:1686-1699, 1454-1458`
- 状态：未闭环
- 置信度：0.85

**证据**

scan_daily 补抓成功后用 `with contextlib.suppress(Exception), _DATASET_LOCK: meta = build_daily_dataset(...)`（astock/data.py:1688-1689）重建数据集；若重建抛异常（盘满、并发删目录、写 meta 失败），suppress 吞掉异常、meta 仍是重建前的旧值。此时 1694-1706 的 `loaded_first[code] <= start_eff` 分支已把该 code 从 short_history pop 掉（表示本次帧里已是完整窗口），但 1714-1720 调用的 _finalize_scan 又会用旧 meta 的 excluded 调 _short_history_records（1028-1041），在 1454-1458 用 setdefault 把该 code 以 status="pending" 补回 attrs["short_history"]。结果是帧数据完整、诊断却报 pending，且没有任何异常/诊断暴露重建失败。

**建议**

在 pop 处把 code 记入 resolved 集合；_finalize_scan 增加 skip/resolved 参数（或在 scan_daily 末尾从 attrs["short_history"] 中过滤 resolved），保证旧 meta 的 pending 记录不会覆盖本次已解决状态。同时把重建异常写进 diagnostics（例如 diagnostics[code] = "数据集重建失败: ..."），不要用 contextlib.suppress 完全静默。

### P2 · 短历史补抓失败后，下一次 load_daily_panel 丢失 cache_start/requested_start，coverage 退化为普通缺数据

- 位置：`astock/data.py:1099-1103, 1028-1041`
- 状态：未闭环
- 置信度：0.75

**证据**

补抓失败后重建数据集，build_daily_dataset 对 `code in failed` 写 `excluded[code] = _unfetchable_record(...)`（1099-1103），该记录只有 last_error/failure_kind/attempted_at/TTL/签名，没有 cache_start/requested_start/gap_days，reason 也不是 short_history；_short_history_records 只认 reason == short_history 的 excluded（1028-1041）。所以第一次 load_daily_panel 能看到 dropped（test_short_history_refetch_failure_is_explicit_in_coverage 已覆盖），但第二次调用时（unfetchable 在 TTL 内被 _carry_unfetchable 携带、不会重抓）coverage["short_history"] 为空，dropped 原因退化为 _panel_coverage 的兜底「扫描无数据或未加载到日线」（1733-1758），排障无法区分「短历史补抓失败」和普通缺数据，AC-2「补抓失败则显式降级并在 coverage 中可见」在后续扫描中失效。

**建议**

_merge_unfetchable/_unfetchable_record 为 short_history 补抓失败保留上下文：build_daily_dataset 的 failed 分支若上一版 excluded 里该 code 是 short_history，就把 cache_start/requested_start/gap_days 带进 unfetchable 记录并置 short_history=True；_short_history_records 对带该标记的 unfetchable 返回 status="dropped"、last_error=记录里的 last_error。补一例连续两次 load_daily_panel（FailingClient），断言第二次 coverage["short_history"] 仍含该 code 且 dropped 原因含「连接超时」。

## 变更文件

- `astock/agent/chat.py`
- `astock/agent_chat_ui.py`
- `astock/data.py`
- `astock/factors.py`
- `astock/ledger.py`
- `astock/recommend.py`
- `astock/recommend_ui.py`
- `astock/thesis_sync.py`
- `docs/AStockAgent_CI_work_calendar.md`
- `docs/AStockAgent_architecture_v1.3.md`
- `docs/AStockAgent_development_status_2026-11-08.md`
- `docs/AStockAgent_scheduler_5d_acceptance_2026-11-27.md`
- `docs/AStockAgent_thesis_product_handoff_v1.md`
- `docs/thesis_product_fact_source_v1.json`
- `tests/test_agent_chat.py`
- `tests/test_ci_quality_gates.py`
- `tests/test_data_pit_events.py`
- `tests/test_factors_panel.py`
- `tests/test_research_semantics.py`
- `tests/test_thesis_sync.py`
- `tools/apply_thesis_plan_links.py`
- `tools/check_thesis_sync.py`

## 交给开发会话

1. 在分支 `feat/plan-20261128-005-agent-experience` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
