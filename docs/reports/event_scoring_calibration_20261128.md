# 事件分权重单点化与标注校准（2026-11-28）

- 计划项：`plan-20261103-010`
- 版本：`event-score-v2-20261128`
- 标注文件：`docs/calibration/event_labels_v1.csv`
- 实现：`astock/scoring.py`（唯一实现）；`astock/events.py` 只做兼容 re-export；
  `astock/recommend.py` 通过 `event_scoring_params()` 把权重快照写入 `run.params`
- 边界：不调用 LLM，不修改推荐动作/置信度，不把事件分当交易指令（ADR-009）

> 方法名：`calibration.method = "synthetic_labels_grid_search"`。标注标签由
> `astock/scoring.py` 的词表规则构造（153 条中 151 条可逐条复现），仅 `c17`/`c36`
> 两条人工覆盖。因此本报告是“构造样本校准”，不是独立人工标注的泛化验证，见 §2/§6。

## 1. 单点化后的权重

所有事件分只读取 `astock/scoring.py` 顶部常量。`run.params["event_scoring"]` 是同一组常量的
JSON 快照，含 `version`、`type_weights`、`rating_weight`、`policy_bonus`、
`time_decay_days`、`neutral_score`、`default_type_weight`、正负阈值，以及校准元数据
（标注文件、样本数、案例数、方法、固定先验、标注协议、日期、`llm_used=false`）。校准元数据还包含
`calibration.evaluation = "in_sample+5fold_grouped_holdout"` 与
`calibration.holdout`（5 折、153 item、51 case 的留出指标），历史推荐保留当时写入的快照，
不会被新常量覆盖。

> 口径说明：§3 的“校准后”主表是在全部 153 条上选择并评估的 **in-sample** 指标；
> `calibration.holdout` 与 §3.1 是 **按 case 分组的 5 折留出**指标，每折只在训练 case 上
> 重新选权重，再在未参与选择的 case 上评估。两者必须分开引用，不能把 in-sample 当作泛化证据。
> 选择时的同分 tie-break 先验固定为等权配置（§3），不读取当前生效常量。

| 参数 | 校准前（legacy） | 校准后（当前常量） | 说明 |
| --- | --- | --- | --- |
| 公告权重 | 1.0 | **1.2** | 公告在样本中信号最稳定 |
| 研报权重 | 1.2 | **0.8** | 研报评级在标注中不可识别，按 tie-break 降权 |
| 新闻权重 | 0.8 | **0.4** | 新闻噪声/价格重复报道多，降权 |
| 政策权重 | 0.7 | **0.6** | 政策偏中性，降权 |
| 研报评级权重 | 0.35 | **0.35** | 网格 0/0.35/0.7 同分，保留固定先验 |
| 政策加分 | +0.05 | **0.0** | 修复中性政策被推成正面 |
| 默认类型权重 | 0.7 | 0.7 | 未知类型沿用 legacy 0.7；样本无未知类型，不进入网格 |
| 时间衰减 | 45 天 | 45 天 | 样本内不可识别，固定 |
| 中性分 | 50 | 50 | 不变 |
| 正/负阈值 | 50/50 | 50/50 | 严格大于/小于才判正/负 |

## 2. 标注样本（规则构造 + 人工覆盖）

- 153 条 item，51 个 case，每个 case 3 条（同一事件的多条证据）。
- 标签来源：`item_label` 由 `astock/scoring.py` 的 `POSITIVE_WORDS`/`NEGATIVE_WORDS`
  规则生成（`pos>neg → +1`、`neg>pos → -1`、否则 0），151/153 与规则逐条一致；仅两处人工覆盖：
  `c17` 新闻“公司品牌影响力提升 机构关注度上升”（规则 0，人工 +1）、`c36` 政策
  “央行开展逆回购操作”（规则 +1，人工 0）。标签与打分词典同源，见 §6 的循环性说明。
- item 标签：正面 55、中性 50、负面 48。
- case 标签：正面 22、中性 10、负面 19。
- 类型分布：公告 59、新闻 59、研报 27、政策 8。
- 样本覆盖正/中/负三类，并保留上述两条“规则与人工不一致”的噪声样本用于暴露词典边界，
  不为了刷高准确率而删除。
- `case_strength` 是 case 级强度（-1..1），用于 case 聚合与 case IC。
  默认定义为 `label * Σ(item_strength) / 9`（等价于三条 item 强度均值再除以 3），
  保证“三条都同向”时 case 强度为 ±1；CSV 顶部两行 `#` 注释也写明了该定义。
- 例外清单 `c46–c51` 是人工整体判断覆盖：这些 case 只有一条强信号、另外两条为中性，
  按 item 均值会被稀释到 ±0.11~0.33。为避免“强公告/强研报被两条中性 item 摊薄”，
  人工给出 case_strength（c46 0.9、c47 0.2、c48 0.5、c49 -0.9、c50 -0.2、c51 -0.6），
  并在 `EventScoringCalibrationTests.test_case_strength_definition_and_explicit_overrides`
  中锁定“默认公式 + 六个例外”，防止以后改样本时静默漂移。示例：
  `c46` 是“签订 8 亿元重大合同”+ 两条中性公告，item 均值仅 0.333，人工整体判 0.9；
  `c49` 是“收到证监会立案告知书”+ 两条中性公告，人工整体判 -0.9。

## 3. 校准方法与结果

在 153 条 item / 51 个 case 上做 648 点网格搜索：

- 公告：0.8 / 1.0 / 1.2
- 研报：0.8 / 1.0 / 1.2
- 新闻：0.4 / 0.6 / 0.8 / 1.0
- 政策：0.4 / 0.6 / 0.8
- 研报评级权重：0 / 0.35 / 0.7
- 政策加分：0 / 0.05

目标函数：`100 * item_accuracy + 20 * case_accuracy + case_IC - 0.002 * deviation`，
其中 `deviation = Σ|type_weight - 1|` 抑制极端权重；同分时取离**固定先验**更近的配置：
`prior = {"公告": 1.0, "研报": 1.0, "新闻": 1.0, "政策": 1.0}`、评级 0.35、政策加分 0.0
（`calibration_prior_params()`，同时写入 `run.params["event_scoring"]["calibration"]["prior"]`）。
校准函数只接收显式 `prior` 参数，不读取当前 `EVENT_TYPE_WEIGHTS`；全样本与 5 折留出使用
同一先验，避免把被验证的常量当成选择依据。选中配置即当前 `astock/scoring.py` 常量。

| 指标 | 校准前 | 校准后 | 变化 |
| --- | ---: | ---: | ---: |
| item 准确率 | 0.9477（145/153） | **0.9869（151/153）** | +0.0392 |
| case 准确率 | 0.9020（46/51） | **0.9804（50/51）** | +0.0784 |
| case macro-F1 | 0.8549 | **0.9750** | +0.1201 |
| case Rank IC | 0.9222 | **0.9438** | +0.0216 |
| item Rank IC | 0.9584 | **0.9647** | +0.0063 |

校准后仅剩 2 条 item 错误：

1. `c17` 新闻“公司品牌影响力提升 机构关注度上升”，人工正面，词典无词 → 50 分（中性）。
2. `c36` 政策“央行开展逆回购操作”，人工中性，`逆回购` 命中 `回购` → 100 分（正面）。

`c36` 同时是唯一一个 case 错误。校准前的 8 条 item 错误中，6 条是“中性政策被 +0.05
加分推过 50”；把政策加分归零后修复。剩余 `逆回购` 属于词典子串匹配问题，单靠权重
无法修复，需后续做短语级词表（本轮不引入 LLM）。

### 3.1 按 case 分组的 5 折留出

为了避免“同一批样本既选权重又报指标”，另做按 `case_id` 分组的 5 折交叉验证：
每折把 51 个 case 按 case label 分层后轮转分折，**只在训练 case 上重新做 648 点网格选择**，
再在未参与选择的 case 上同时计算 calibrated 与 legacy 指标。每折调用
`calibrate_event_weights(..., prior=固定等权先验)`，先验不读取当前生效常量；因此留出折的选择
不受“全样本已选常量”影响。作为可观测证据，fold4 在训练 case 上选出
公告 1.2 / 研报 1.2 / 新闻 0.4 / 政策 0.8，与全样本常量（1.2 / 0.8 / 0.4 / 0.6）不同，
但该折指标仍与 legacy 持平（见下表）。实现见 `astock.scoring.grouped_holdout_event_config()`，
结果同时写入 `run.params["event_scoring"]["calibration"]["holdout"]`。

| 指标 | 5 折留出（calibrated） | 5 折留出（legacy） |
| --- | ---: | ---: |
| item 准确率 | **0.9869（151/153）** | 0.9477（145/153） |
| case 准确率 | **0.9804（50/51）** | 0.9020（46/51） |
| case macro-F1 | **0.9750** | 0.8549 |
| case Rank IC | **0.9402** | 0.9222 |
| item Rank IC | **0.9647** | 0.9584 |

| 折 | 训练/留出 case | 留出 item | item 准确率（cal / legacy） | case 准确率（cal / legacy） | case IC（cal / legacy） |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 40 / 11 | 33 | 1.0000 / 0.9697 | 1.0000 / 0.9091 | 0.9633 / 0.9703 |
| 2 | 40 / 11 | 33 | 0.9697 / 0.9394 | 1.0000 / 0.9091 | 0.9423 / 0.9263 |
| 3 | 41 / 10 | 30 | 1.0000 / 0.9667 | 1.0000 / 0.9000 | 0.9969 / 0.9816 |
| 4 | 41 / 10 | 30 | 0.9667 / 0.9667 | 0.9000 / 0.9000 | 0.8502 / 0.8502 |
| 5 | 42 / 9 | 27 | 1.0000 / 0.8889 | 1.0000 / 0.8889 | 0.8686 / 0.8650 |

聚合口径下 calibrated 优于 legacy；按折看，fold4 的 item/case 准确率与 case IC 均与 legacy 持平，
fold1 的 case IC 略低于 legacy（0.9633 vs 0.9703），其余折的准确率不低于 legacy。留出指标与
in-sample 基本一致，没有出现“留出明显掉点”的情况；因此报告同时引用 in-sample 与 holdout，而不是只挑好看的
那一组。需要强调：留出只能排除“同一 case 泄漏”，不能排除标签由词典规则构造带来的
循环性，见 §6。

复算命令（约 0.5–2 分钟，648 点 × 5 折）：

```powershell
.venv\Scripts\python.exe -c "import json; from astock import scoring; print(json.dumps(scoring.grouped_holdout_event_config(scoring.load_labeled_samples(), now='2026-11-28'), ensure_ascii=False, indent=2))"
```

## 4. 校准前后推荐排序对比

### 4.1 真实批次（`recommend_20261127_191820_8a3d6229`，5 只有完整证据）

输入已脱敏落库为 `docs/calibration/ranking_comparison_v1.json` 的
`real_batch_20261127` 场景（`data/` 本身被 gitignore，不能作为复现输入）。
`rank_correlation = 0.8`，Top5 重叠 5/5。复合分口径保持 `0.65 * technical + 0.35 * event`。

| 标的 | 旧排名 | 新排名 | 事件分旧→新 | 复合分旧→新 |
| --- | ---: | ---: | ---: | ---: |
| 中芯国际 `688981.SH` | 2 | **1** | 76.2 → 77.5 | 86.0 → 86.4 |
| 工商银行 `601398.SH` | 1 | **2** | 69.5 → 65.5 | 87.1 → 85.7 |
| 美的集团 `000333.SZ` | 4 | **3** | 63.6 → 64.7 | 85.0 → 85.4 |
| 交通银行 `601328.SH` | 3 | **4** | 64.6 → 57.5 | 85.4 → 82.9 |
| 格力电器 `000651.SZ` | 5 | 5 | 51.1 → 56.7 | 80.7 → 82.6 |

解读：公告权重上调、新闻/政策权重下调后，公告驱动的事件分略升；银行股的事件分
主要来自政策/新闻，降权后排名互换。Top5 成员未变，说明权重调整没有把边缘标的
突然推入头部。

### 4.2 合成 10 候选压力测试

同一 fixture 的 `synthetic_10` 场景。`rank_correlation = 0.8909`，Top5 重叠 4/5。

| 候选 | 旧排名 | 新排名 | 事件分旧→新 | 复合分旧→新 |
| --- | ---: | ---: | ---: | ---: |
| 混合信号 | 1 | 1 | 100.0 → 100.0 | 94.8 → 94.8 |
| 公告加研报 | 4 | **2** | 86.7 → 91.7 | 87.5 → 89.3 |
| 研报驱动 | 3 | 3 | 80.0 → 83.3 | 87.8 → 89.0 |
| 公告驱动 | 6 | **4** | 69.2 → 80.0 | 81.4 → 85.2 |
| 新闻驱动 | 2 | **5** | 80.8 → 70.0 | 88.1 → 84.3 |
| 政策驱动 | 5 | **6** | 70.6 → 66.7 | 84.5 → 83.1 |
| 新闻利空 | 7 | 7 | 53.6 → 64.3 | 74.7 → 78.4 |
| 中性事件 | 8 | 8 | 50.0 → 50.0 | 72.1 → 72.1 |
| 公告利空 | 9 | 9 | 22.2 → 12.5 | 61.1 → 57.7 |
| 纯负面 | 10 | 10 | 0.0 → 0.0 | 39.0 → 39.0 |

解读：

- 公告权重上调后，公告加研报 4→2、公告驱动 6→4；纯新闻驱动 2→5、政策驱动 5→6。
- 公告利空从 22.2 降到 12.5，负面公告的惩罚更明显。
- **风险点**：“新闻利空 + 公告增持”混合信号事件分从 53.6 升到 64.3、复合分 74.7→78.4
  （排名仍为 7）。加权平均下正面公告压过负面新闻，单点权重无法表达“负面新闻一票否决”。
  报告保留该反例；后续若要处理，需在证据聚合层引入规则（不在本任务范围）。

fixture 与复算：

```powershell
# 输出两个场景的 rows / rank_correlation / top_n_overlap
.venv\Scripts\python.exe -m astock.scoring --compare docs/calibration/ranking_comparison_v1.json
```

## 5. 复现与验证

```powershell
# 重新跑校准（输出 legacy/calibrated/top 配置）
.venv\Scripts\python.exe -m astock.scoring --now 2026-11-28

# 目标测试
.venv\Scripts\python.exe -m pytest tests/test_research_semantics.py -q

# 相关回归（含契约落盘与 CLI）
.venv\Scripts\python.exe -m pytest tests/test_research_semantics.py tests/test_contracts.py tests/test_recommend.py tests/test_data_pit_events.py tests/test_architecture_gate.py tests/test_ci_quality_gates.py -q

# 全量
.venv\Scripts\python.exe -m pytest tests -q -m "not png"

# 静态检查
.venv\Scripts\python.exe -m ruff check astock/scoring.py astock/events.py astock/recommend.py tests/test_research_semantics.py tests/test_contracts.py tests/test_ci_quality_gates.py
```

本次在干净 worktree（`origin/main` + 本任务改动）的验证结果（2026-11-29 复跑）：

- `pytest tests/test_research_semantics.py -q`：39 passed（含全量 153 条留出复算）。
- `pytest tests/test_research_semantics.py tests/test_contracts.py tests/test_recommend.py tests/test_data_pit_events.py tests/test_architecture_gate.py tests/test_ci_quality_gates.py -q`：184 passed。
- `pytest tests -q -m "not png"`：1048 passed, 3 skipped, 6 deselected。
- 本地全量 coverage：13773 statements / 2489 miss = 81.93%；`astock/scoring.py` 98.01%（302 statements / 6 miss）。
- PR #55 CI：run `46171968986` 的 `test` 与 `png-export` 均 success；`test` 为 1047 passed / 4 skipped、覆盖率 13773/2493 = 81.90%、`astock/scoring.py` 98.01%。
- `mypy astock/scoring.py astock/events.py astock/recommend.py`：Success。
- `ruff check` 上述 Python 文件：All checks passed。

修复评审 `rev-20261130-008` 后的复跑（2026-11-30，固定等权先验 + 默认权重 0.7 + 标签协议）：

- `pytest tests/test_research_semantics.py -q`：109 passed（新增先验独立性、标签来源、未知类型、默认权重快照断言）。
- 六文件相关回归：324 passed, 6 subtests passed。
- `pytest tests -q -m "not png"`：1219 passed, 3 skipped, 6 deselected, 52 subtests passed。
- `ruff check astock tests`：All checks passed；`mypy astock app.py`：Success（47 files）。
- `python -m astock.scoring --compare docs/calibration/ranking_comparison_v1.json`：real 0.8 / Top5 5，synthetic 0.8909 / Top5 4，与 §4 一致（权重未变，故排序对比数值不变）。
- `python -m astock.scoring --now 2026-11-28`：选中配置仍为当前常量；5 折留出聚合指标与上表一致；fold4 在训练 case 上选出 公告 1.2/研报 1.2/新闻 0.4/政策 0.8，证明留出选择未读取全样本常量。

## 6. 限制与后续

- 标注协议：单标注者（`annotators=1`），无双人标注、无 Kappa；标签由本模块词表规则构造
  （151/153 与规则逐条一致，`c17`/`c36` 人工覆盖），与打分词典同源、未做隔离，见
  `run.params["event_scoring"]["calibration"]["label_protocol"]`。因此验收 #2 的口径是
  “构造样本上的权重与 IC/准确率”，不是独立人工标注的泛化证据；方法名使用
  `synthetic_labels_grid_search`。
- 5 折留出只能排除 case 泄漏，不能排除“标签由同一套词典规则构造”的循环性——高准确率
  应理解为“权重与词典标注一致”，不是外部有效性证明；153 条也不足以证明跨市场阶段稳定性。
- 真实批次只有 5 只有完整证据，排序对比是 sanity check，不构成 alpha/收益声明。
- 词典仍是子串计数，`逆回购` 这类误命中未修复；本轮不引入 LLM 或语义模型。
- 时间衰减、复合分 0.65/0.35 未参与校准；任务只收敛事件分权重。
- LLM 仍只解释：`scoring.py` 不 import 任何 LLM 模块，`recommend._llm_rank` 的
  输入/输出契约未改。
