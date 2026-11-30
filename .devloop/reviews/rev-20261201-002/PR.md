# PR 评审：评审：产品组合层：波动率目标、约束与成本

> 自动生成于 2026-11-30T17:05:43.506Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261201-002`
- 计划项：`plan-20261128-003`
- 分支：`—` → `main`
- 轮次：第 1 轮（full）
- 结论：需要修改（request_changes）
- 开发会话：`session-d95a0ebd-76c3-4448-8161-a0089c7225a7`
- 本轮问题：4（P0 0 / P1 2 / P2 2）
- 线程未闭环：P0 0 / P1 2 / P2 2

## 本轮结论

第 1 轮全量评审（scope=full，plan-20261128-003，base=main）。评审对象为 astock/recommend.py 的组合层（PortfolioParams/_cap_single_name/_cap_groups/_apply_constraints/_apply_vol_target/_blend_toward_previous/_turnover_stats/_exposures/_cov_digest/build_portfolio/build_run_portfolio/portfolio_nav/replay_portfolio/_previous_weights/_portfolio_markdown/portfolio_view_markdown 及 generate_recommendation 中的组合步骤）、astock/recommend_ui.py 的组合层展示装配、tests/test_research_semantics.py::PortfolioLayerTests 全 35 例，并与契约 LEDGER-01/DATA-01/STAT-01/RC-04 对照。

结论：request_changes。两条 P1 未关闭，故不 approve、不标记完全解决。四条验收中②（权重/净值/余额可追溯到同一 run、digest 可复算）与④（单测齐备）的实现质量总体可用：digest 覆盖 params/holdings/cov/previous_weights/weights，replay_portfolio 可从 inputs 复算并复现 digest；约束（单票 20%、行业 40%、小市值档 30% 且 mid/large 档缺失时不受限、beta [0.80,1.20] 平移、波动率只降杠杆、换手 30% 凸组合 + 10bp/单边成本）逐项核对无越界或计算错误，_cap_groups 对 None 档用 math.inf 处理、_close_returns 用 DatetimeIndex 对齐多票日期，未发现此前怀疑的位置错配或成本少算一半问题；AST 用例确实验证了不引入 scipy/cvxpy/optimize/riskfolio（验收③）；UI 未破坏原 6 元组契约。

需修项（P1，必须在本轮之后修复并复审）：
1) iss-mx3iq8x3-57248f — astock/recommend.py:1779-1820：换手基准取自 REC_DIR 目录扫描（`REC_DIR.glob("recommend_*.json")` + run_id 字典序 max），而非 ledger；_save 先写 JSON（L851-852）再静默吞掉 ledger 失败（L854-859），孤儿 JSON 会成为下一批基准并改变权重/成本，违反 LEDGER-01 与 RC-04。改法：以 runs 表 `run_id < ? AND json_path IS NOT NULL ORDER BY run_id DESC` 枚举候选、补 basis_source、加“只有 JSON 无 ledger 行”的用例。
2) iss-mx3iq8yd-71337e — tests/test_research_semantics.py:2075-2094：generate_recommendation 中组合层的失败隔离（astock/recommend.py:2383-2395）与成功落盘（_save 的 `if portfolio:`，L840-842）两条路径都无端到端用例；现有用例是手工 _save 造假 diagnostics，tests/test_data_pit_events.py:2942-2948 只 patch 成空组合且不断言。改法见该条建议（side_effect=RuntimeError 与成功路径 digest/weights_sum/portfolio_view_markdown 读回两例）。

提示项（P2，不阻断，可同轮修）：iss-mx3irc0b-1c4dd7（约束状态漏报 vol_target 缩放，报告会自相矛盾地同时显示“未触发”与“现金 33%、constraints_bind”）、iss-mx3irc1f-2bb129（_previous_weights docstring 声称排除回填批次但只做 run_id 字符串比较，同名用例未构造 backfill_* 数据）。

未上报表述的观察：`_index_returns`（L1754-1760）与 `_market_caps`（L1764-1770）用 `except Exception` 吞掉一切异常，而 `_load_one`（L143-145）对同类取数显式 `except ContractError: raise`；schema 漂移会被静默降级为 beta/市值 unavailable 且不留异常原因。因置信度不足 0.7 未作为 issue 记录，建议开发者顺手按 ContractError 单独处理并在 diagnostics 保留异常文本。

修复责任与完全解决判定：由开发（plan-20261128-003 负责人）在本轮 request_changes 后修复上述 2 条 P1（P2 建议同轮处理），并同步更新 handoff 的测试证据；第 2 轮评审只审 diff 与新增用例，条件为 openP0=0 且 openP1=0（即两条 P1 通过复审关闭、新增用例在全量 `pytest tests -q -m "not png"` 与 ruff/mypy 下通过）时，才可判定完全解决并置 plan-20261128-003 为 done。若开发认为 LEDGER-01 的落点应接受“JSON 扫描”，需先写 ADR 并把该裁决写进 contract 的 RC-04 例外，否则按上面改法实现。

## 本轮问题

### P1 · 换手基准由文件系统扫描决定，而不是由 ledger 决定（LEDGER-01 / RC-04）

- 位置：`astock/recommend.py:1779-1820`
- 状态：未闭环
- 置信度：0.7

**证据**

_previous_weights 的唯一候选来源是 REC_DIR 目录扫描：`files = sorted(REC_DIR.glob("recommend_*.json"), key=lambda path: path.name)`（L1790），随后按 payload["run_id"] 字典序取最大者（L1804、L1819）；全过程不查询 ledger。而 `_save` 的落盘顺序是先写 JSON、再写 ledger，且 ledger 失败被静默吞掉：`json_path = REC_DIR / f"recommend_{stamp}_{suffix}.json"; _atomic_write_text(json_path, text)`（L851-852）之后才 `try: from .ledger import save_run; save_run(payload, ...) except Exception: pass`（L854-859）。因此只要一次 ledger 写入失败（库锁、磁盘、schema 升级），就会出现“有 JSON、无 runs 行”的孤儿批次：它不会出现在历史列表/台账视图里，却会成为下一批的换手基准，并通过 `_blend_toward_previous` 直接改变落盘权重、`traded_notional`/`cost_pct` 与 `turnover.status`。反向也成立：归档/迁移/回滚把某个 JSON 移出 REC_DIR（docstring 自己承认“复制/恢复/备份会改 mtime”）后，基准会悄悄退化到 `basis="cash"`，报告里只剩“上一批次权重：不可用”。契约 LEDGER-01 规定“运行事实以 SQLite ledger 为准，JSON 仅作交换与归档”，评审落点 RC-04 正是检查是否出现“只以 JSON 判定运行事实”的新路径；ledger 的 runs 表已存 `json_path`（astock/ledger.py:23-39），实现不需要新表。

**建议**

把“上一批”的判定搬到 ledger：用 runs 表按 run_id 倒序取 `run_id < 当前 run_id 且 json_path 非空` 的最近若干行（`SELECT run_id, data_as_of, json_path FROM runs WHERE run_id < ? AND json_path IS NOT NULL ORDER BY run_id DESC`），逐个读 json_path 的 JSON，跳过没有 `portfolio.weights` 的批次，取第一个有组合块的作为基准；目录里未被 ledger 记录的 JSON 一律不参与。同时在 turnover 里补一个 `basis_source`（如 "ledger" / "cash"）并把实际读取的 json_path 写进 diagnostics，供审计。测试补充：写一个只有 JSON、无 ledger 行的 `recommend_*.json`（例如 `_save` 之后 `DELETE FROM runs WHERE run_id=?`），断言 `_previous_weights` 不选它、`turnover.basis` 为 "cash" 或退回到更早的 ledger 批次。改完后 `_previous_weights` 的返回签名与现有 3 个测试（tests/test_research_semantics.py:1881、1925、2040）应保持不变，只新增来源约束。

### P1 · “组合层失败不阻断推荐主产物”这条不变量在 generate_recommendation 层面没有任何用例

- 位置：`tests/test_research_semantics.py:2075-2094`
- 状态：未闭环
- 置信度：0.6

**证据**

实现把组合层显式做成可失败、不影响主产物的一步：`try: portfolio = build_run_portfolio(...); diagnostics["portfolio"] = {"status": "ok", ...} except Exception as exc: portfolio = None; diagnostics["portfolio"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}`（astock/recommend.py:2383-2395，注释即“组合层失败不能阻断推荐主产物，只记诊断”），随后 `_save(..., portfolio=portfolio)`（L2425-2442），`_save` 用 `if portfolio:` 决定是否写 payload（L840-842）。但 tests/ 里对 portfolio 的 89 处引用中，没有任何一处让 `generate_recommendation` 走到这个 except：tests/test_research_semantics.py:2075-2094 的 test_portfolio_view_reports_generation_failure 直接 `_save(diagnostics={"portfolio": {"status": "failed", "error": "ValueError: boom"}})` 手工造假数据，只验证渲染；tests/test_data_pit_events.py:2942-2948 是把 `build_run_portfolio` patch 成成功的 `{"digest": {}, "weights": []}`，也没有断言 diagnostics["portfolio"]["status"]=="ok"、weights_sum 或 payload 里 portfolio 的存在。结果是：若这个 except 被误改成 re-raise（或 `_save` 的 `if portfolio` 改成无条件写入），整轮日报会因组合层异常直接失败/写出空组合块，而现有 1248 个用例全部仍会通过——组合层的失败隔离与成功落盘两条路径都缺证据。

**建议**

在 tests/test_research_semantics.py 里补两条端到端用例（可复用 tests/test_data_pit_events.py:2890-2958 的 `_generate` 夹具，其中 load_daily/事件/LLM 已 patch）：①`patch.object(recommend, "build_run_portfolio", side_effect=RuntimeError("boom"))` → 断言 generate 正常返回、`payload["diagnostics"]["portfolio"]["status"] == "failed"` 且 error 含 "RuntimeError: boom"、`"portfolio" not in payload`、`len(payload["table"])` 仍等于 top_n；②不 patch（或 patch 成功返回真实 `build_portfolio` 结果）→ 断言 `payload["portfolio"]["digest"]` 与 `deterministic 复算 replay_portfolio(payload["portfolio"])["digest"]` 相等、`payload["diagnostics"]["portfolio"]["status"] == "ok"`、`weights_sum` 与 `sum(w["weight"] for w in payload["portfolio"]["weights"])` 一致，并且 `portfolio_view_markdown(run_id)` 能读回同一 digest。这两条同时覆盖验收②（权重/净值可追溯到同一 run）在真实 generate 链路而不是手工 _save 链路。

### P2 · 约束状态不报“波动率目标缩放”，报告会在留 33% 现金时写“未触发（等权组合本身满足全部上限）”

- 位置：`astock/recommend.py:1964-1976`
- 状态：未闭环
- 置信度：0.72

**证据**

报告“约束状态”只遍历四个键：`for key, label in (("single_name", "单票上限"), ("industry", "行业上限"), ("market_cap", "小市值档上限"), ("beta", "组合 beta 区间")): state = status.get(key, "ok")`（astock/recommend.py:1964-1973），四键都 ok 时输出 `"未触发（等权组合本身满足全部上限）"`（L1974-1975）；`_apply_constraints` 返回的 `binding` 也只有这四键（L1216）。但波动率目标同样会改变权重：`_apply_vol_target` 在 `scale = min(1.0, vol_target / sigma, max_gross / gross)` 后写 `volatility.scale/...`（L1667-1672），而同一份 `constraints.status["cash"]` 在留现金时写 `"constraints_bind"`（L1633 `"cash": "constraints_bind" if exposures_after["cash"] > 1e-6 else "fully_invested"`）。用现有用例的真实数字即可复现自相矛盾：tests/test_research_semantics.py:1545-1552 中 5 票等权、年化波动 0.2236 > 0.15 → scale=0.670820、gross=0.670820、cash=0.329180、`status["vol_target"]="ok"`，四键全 ok，于是报告在“约束状态：未触发（等权组合本身满足全部上限）”的同一屏里显示“现金 32.92%”“现金状态 constraints_bind”。验收①要求展示波动率目标这一约束，但归因信息缺失，审计时无法把这 33% 现金归到某条约束上。

**建议**

把波动率目标并入 `constraints.binding/status`：在 `build_portfolio` 中场约束之后加 `binding["vol_target"] = bool(vol_state["scale"] < 1.0 - 1e-12)`、`status["vol_target"] = "binding" if binding["vol_target"] else vol_status`（unavailable/partial 优先）；`_portfolio_markdown` 的 active 元组补 `("vol_target", "波动率目标")`，空态文案改成“未触发（等权组合本身满足全部上限与波动率目标）”。用例：在 tests/test_research_semantics.py:1545-1552 追加 `assert block["constraints"]["binding"]["vol_target"] is True`、`assert block["constraints"]["status"]["vol_target"] == "binding"`，再补一条 scale==1 时 binding 为 False 的负向断言；digest 不含 constraints（L1570-1579 已核实），不影响 replay。

### P2 · _previous_weights 声称排除回填批次，实现只做 run_id 字符串比较，靠“回填不写组合块”偶然成立

- 位置：`astock/recommend.py:1784-1804`
- 状态：未闭环
- 置信度：0.7

**证据**

`_previous_weights` 的 docstring 承诺“回填的历史批次、未来时间的批次都不允许成为换手基准”（astock/recommend.py:1784-1787），实现只有两条 run_id 字符串判断：`if not candidate_id or candidate_id == run_id: continue`（L1802）、`if run_id and candidate_id >= run_id: continue`（L1804），没有 `payload["source"]` 过滤也没有 `backfill_` 前缀过滤。现在“看起来”排除了回填批次，是因为 astock/backfill.py 的 payload 不含 portfolio 块（L145 `run_id=f"backfill_{date:%Y%m%d}"`、L150 `source="backfill_technical"`，L171 写 `recommend_{date}_backfill.json`），走到 L1806-1813 时 `weights` 为空被跳过。该保证依赖“回填永不写组合块”这一外部约定：一旦回填补组合层，字典序 `"backfill_20261101" < "rec_20261201T..."` 会让它静默成为下一批基准，直接决定 `_blend_toward_previous` 的 alpha 与 `traded_notional`/`cost_pct`。同名用例也没有守住：tests/test_research_semantics.py:2040-2073 的 `test_turnover_basis_ignores_future_and_backfilled_runs` 只构造了 `rec_20261201T010000_aaaa`/`..._bbbb`/`..._cccc`，没有任何 `backfill_*` run_id，用例名与覆盖不符。

**建议**

二选一但必须让代码、docstring、用例三者一致：①代码侧显式过滤——L1804 之后加 `if payload.get("source") == "backfill_technical" or candidate_id.startswith("backfill_"): continue`，并把跳过原因记进 turnover 诊断；②若确定由“无 portfolio 块”承担该职责，就把 docstring 改成“只接受带 portfolio.weights 的批次；回填批次因不含组合块被跳过”。无论哪条，都把 tests/test_research_semantics.py:2040-2073 补成一个真正含 `run_id="backfill_20261101"` 且带完整 `portfolio.weights` 的 JSON，断言它不被选为基准（`turnover.basis == "cash"` 或退回更早的 `rec_` 批次），保留现有“忽略 mtime”的断言。

## 变更文件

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
- `.tmp_full_fail.log`
- `Del.bat`
- `__probe.txt`
- `__probe2.txt`
- `__w.tmp`
- `astock/agent_chat_ui.py`
- `font_test.docx`
- `tests/test_agent_chat.py`
- `tests/test_agent_chat_ui.py`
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
- `warning: in the working copy of '.devloop/calendar/2026-12.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261128-003.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261128-005.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261128-006.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261130-001.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261130-002.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/plan/items/plan-20261130-003.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/reviews/rev-20261130-004/issues/iss-mx2jsima-b76087.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/reviews/rev-20261130-004/issues/iss-mx2jsinq-2a7786.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/reviews/rev-20261130-004/issues/iss-mx2jsip4-d82183.json', LF will be replaced by CRLF the next time Git touches it`
- `warning: in the working copy of '.devloop/reviews/rev-20261130-004/thread.json', LF will be replaced by CRLF the next time Git touches it`

## 交给开发会话

1. 在分支 `当前分支` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
