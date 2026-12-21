# AStockAgent 单用户私密版部署与运维 Runbook（阶段一）

- 计划项：`plan-20261214-001`（阶段一：单用户闭环、模型部署/训练与前后端打通）
- 架构依据：ADR-001（本地单用户 Gradio）、ADR-0021（单用户私密部署 + BYOK / 会话隔离）、ADR-014（模型网关）、ADR-019（Advisor 工作台）
- 适用版本：2026-12-14 工作区；Python 3.13.5 / Gradio 6.15.2 实测
- 目标机器：Windows 10/11 单机（Linux 同样可用，命令替换为 `python3` 即可）

## 0. 验收对照

| 验收标准 | 落地物 | 证据 |
| --- | --- | --- |
| 单用户部署包一键启动，密码门与会话隔离通过 | `start_private.bat`、`scripts/start_private.ps1`、`python -m astock.serve`、`astock/access.py` | §2 实测；401/200/400 登录矩阵；`tests/test_serve.py`、`tests/test_agent_chat_ui_sessions.py` |
| 本地模型部署/训练/评测 runbook 可复现，默认 provider 有门禁 | `astock/deploy.py`、`astock/health.py`、`astock/agent/gateway.py`、§3–§5 | provider 未知/缺参硬失败测试；离线评测 20/20 通过（§5.1） |
| 前后端联调遗留清单清零，Agent/图表/文件/记忆/报告全链路通过 | §6 清单 | 全量测试 @FULL_TEST_RESULT@ |
| 备份/回滚/健康检查有文档并演练一次 | §7、`astock/backup.py`、`astock/health.py` | 2026-12-14 实际演练（§7.5、§7.6） |

## 1. 前置条件与安装

```powershell
# 仓库根目录执行（PowerShell）
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

- 端口默认 `7861`；被占用时 `astock.serve` 自动向后顺延（`--no-port-scan` 可关闭）。
- 首次启动会创建 `.env`（已在 `.gitignore` 中）并生成访问密码；`.env` 必须只留在本机。
- 可选：导出真实 PNG 需要 Chrome/Edge + kaleido（`-m png` 用例）；真实模型联调需要 API key（`-m live`）。

## 2. 一键启动、密码门、会话隔离与 BYOK

### 2.1 一键启动

```powershell
# 方式一：双击 start_private.bat（推荐，自动 chcp 65001 + 延迟打开浏览器）
# 方式二：
powershell -ExecutionPolicy Bypass -File scripts\start_private.ps1 -Port 7861
# 方式三（等价底层命令）：
.venv\Scripts\python.exe -m astock.serve --host 127.0.0.1 --port 7861
```

首次启动的密码只打印一次：

```text
[密码] 首次启动，已生成访问密码并写入 .env（只显示这一次）：
        <24 位随机密码>
```

登录页：`http://127.0.0.1:7861`。若想自己指定密码：

```powershell
# A. 明文写入 .env（启动时哈希，仅本机 .env 可读）
#    ASTOCK_ACCESS_PASSWORD=你的密码
# B. 推荐：只存 PBKDF2 哈希
.venv\Scripts\python.exe -m astock.deploy hash-password
#    把输出的 pbkdf2_sha256$... 写入 .env 的 ASTOCK_ACCESS_PASSWORD_HASH=
```

相关 `.env` 键见 [`.env.example`](../.env.example)：`ASTOCK_ACCESS_USERNAME`（默认 `owner`）、`ASTOCK_ACCESS_TTL_HOURS`（默认 12）、`ASTOCK_ACCESS_MAX_FAILURES`（默认 5）、`ASTOCK_ACCESS_LOCKOUT_SECONDS`（默认 300）、`ASTOCK_ACCESS_ALLOW_INSECURE=1`（仅本机开发、关闭密码门）。

### 2.2 密码门实测（2026-12-14，端口 7955）

```text
GET  /            -> 200（公开的 Gradio HTML 外壳，不含任何对话/配置数据）
GET  /config      -> 401（未登录，拿不到组件与 API 列表）
POST /login       -> 200 {"success":true}（正确账号密码，随后 GET /config -> 200）
POST /login       -> 400 {"detail":"Incorrect credentials."}（错误密码，/config 仍 401）
```

命令行复核：

```powershell
$base = "http://127.0.0.1:7861"
Invoke-WebRequest "$base/config" -UseBasicParsing -TimeoutSec 5   # 期望 401
$s = New-Object Microsoft.PowerShell.Commands.WebRequestSession
Invoke-WebRequest "$base/login" -Method Post -WebSession $s -Body @{username="owner";password="<密码>"}
Invoke-WebRequest "$base/config" -WebSession $s -UseBasicParsing     # 期望 200
```

> 说明：Gradio 的 `/` HTML 外壳本身是公开的（前端资源），真正的数据入口 `/config` 与业务 API 全部在密码门后。不要把“/ 返回 200”误判为未鉴权。

### 2.3 会话隔离

- 每个浏览器标签的 Gradio `session_hash` 对应一个独立 `AgentChatController`（`SessionRegistry`，默认最多 16 个，LRU 淘汰并关闭旧控制器）。
- 会话文件：`data/agent/sessions/<session_hash>/`；图表导出：`data/agent/exports/sessions/<session_hash>/`；`data/agent/exports/latest` 只是最近一次的只读快照。
- 门禁令牌使用 HMAC-SHA256 签名（密钥 `data/agent/access_secret`），带过期时间；审计记录写入 `data/agent/access_log.jsonl`（不含密码/密钥）。
- 验证：`tests/test_agent_chat_ui_sessions.py`（两个 session 的对话/导出互不可见、超容量淘汰）、`tests/test_access.py`（令牌篡改/过期/锁定）、`tests/test_byok_session.py`。

### 2.4 BYOK 与模型切换

`.env` 三选一，改完重启进程即可切换：

```ini
# A. 云端 DeepSeek（默认）
AGENT_PROVIDER=deepseek
AGENT_API_KEY=sk-...
AGENT_MODEL=deepseek-chat

# B. 本地/自建 OpenAI 兼容服务（Ollama / vLLM）
AGENT_PROVIDER=openai_compatible
AGENT_BASE_URL=http://127.0.0.1:11434/v1
AGENT_MODEL=qwen2.5:7b-instruct
AGENT_API_KEY=ollama

# C. 无模型：规则兜底（界面会显示降级横幅）
AGENT_PROVIDER=rule
```

切换后先跑 `python -m astock.health`（§7.3），确认 provider 与门禁状态；再按 §5 跑评测。

## 3. 本地小模型部署

### 3.1 Ollama（最省事，CPU 可跑 7B-Q4）

```powershell
winget install Ollama.Ollama        # 或 https://ollama.com/download
ollama pull qwen2.5:7b-instruct
ollama serve                        # 默认 127.0.0.1:11434
```

`.env`：

```ini
AGENT_PROVIDER=openai_compatible
AGENT_BASE_URL=http://127.0.0.1:11434/v1
AGENT_MODEL=qwen2.5:7b-instruct
AGENT_API_KEY=ollama
```

### 3.2 vLLM（有 NVIDIA GPU 时吞吐更好）

```powershell
.venv\Scripts\python.exe -m pip install vllm
.venv\Scripts\python.exe -m vllm.entrypoints.openai.api_server ^
  --model Qwen/Qwen2.5-7B-Instruct --served-model-name qwen2.5-7b-instruct --port 8000
```

`.env`：`AGENT_BASE_URL=http://127.0.0.1:8000/v1`、`AGENT_MODEL=qwen2.5-7b-instruct`、`AGENT_API_KEY` 可留空。

### 3.3 验收

```powershell
.venv\Scripts\python.exe -m astock.health --json      # provider 行应为 openai_compatible/<model>
.venv\Scripts\python.exe -m astock.agent.evals --no-baseline   # §5.1
```

真实模型冒烟（会消耗 token）：

```powershell
$env:AGENT_LIVE_E2E="1"
.venv\Scripts\python.exe -m pytest tests\test_agent_live_e2e.py -q -m live --timeout=300
```

## 4. 训练 / 微调 runbook（LoRA，可复现）

> 本机没有 NVIDIA GPU，也没有安装 Ollama/LoRA 工具链，因此本轮**未实际训练**；下面是可直接照做的标准流程。训练产物通过 §3 的 OpenAI 兼容服务接入，评测走 §5.2 的真实模型门禁。

### 4.1 数据格式（ShareGPT，一行一条）

`data/training/agent_sft.jsonl`：

```json
{"conversations":[{"from":"human","value":"分析 600519 最近 20 日的量价，并画图"},{"from":"gpt","value":"<调用 market_series/series_table_chart 的完整轨迹与结论>"}]}
{"conversations":[{"from":"human","value":"读一下我上传的研报，列出三条风险"},{"from":"gpt","value":"<调用 file_search，带文件名+页码引用>"}]}
```

数据来源：`data/agent/audit.db` 中已审核通过的 run（只导出 status=success 且人工确认过的轨迹），外加人工构造的拒答/越权样本。**不得**把未脱敏的账户信息、密钥写进训练集。

### 4.2 安装与训练（LLaMA-Factory）

```powershell
git clone https://github.com/hiyouga/LLaMA-Factory.git
cd LLaMA-Factory
pip install -e ".[torch,metrics]"
```

`configs/qwen2_5_7b_lora_sft.yaml`：

```yaml
model_name_or_path: Qwen/Qwen2.5-7B-Instruct
stage: sft
do_train: true
finetuning_type: lora
lora_rank: 16
lora_target: all
dataset: agent_sft
dataset_dir: data
template: qwen
cutoff_len: 2048
overwrite_cache: true
preprocessing_num_workers: 4
per_device_train_batch_size: 1
gradient_accumulation_steps: 8
learning_rate: 1.0e-4
num_train_epochs: 3.0
lr_scheduler_type: cosine
warmup_ratio: 0.1
bf16: true
logging_steps: 10
save_steps: 200
output_dir: saves/qwen2_5-7b-lora-agent
```

`data/dataset_info.json` 增加：

```json
{"agent_sft": {"file_name": "agent_sft.jsonl", "formatting": "sharegpt"}}
```

训练与合并：

```powershell
llamafactory-cli train configs/qwen2_5_7b_lora_sft.yaml
llamafactory-cli export configs/qwen2_5_7b_lora_sft.yaml \
  --export_dir saves/qwen2_5-7b-agent-merged --export_size 4
```

### 4.3 上线与门禁

1. 用 §3.2 vLLM 指向合并后的模型目录；
2. `.env` 改为 `AGENT_PROVIDER=openai_compatible` + `AGENT_MODEL`；
3. 跑 §5.2 真实模型评测，通过后才允许切换默认 provider；
4. 记录本次 run 的 commit、模型路径、评测报告路径到 `docs/reports/`。

### 4.4 DeepSeek 开源蒸馏模型（同一套 LoRA 流程）

DeepSeek-R1-Distill-Qwen 系列与 Qwen 共用 Qwen 模板，把 §4.2 的
`model_name_or_path` 换成对应权重即可（CPU/小显存可用 1.5B 验证流程）：

```yaml
model_name_or_path: deepseek-ai/DeepSeek-R1-Distill-Qwen-7B
template: qwen
output_dir: saves/deepseek-r1-distill-7b-lora-agent
```

接入与门禁同 §4.3：vLLM 指向合并后的目录 → `AGENT_PROVIDER=openai_compatible`
→ §5.2 真实模型评测通过后才切换默认 provider。训练数据仍只来自 §4.1 的脱敏轨迹。

## 5. 评测门禁

### 5.1 离线评测（默认门禁，无需 API key）

```powershell
.venv\Scripts\python.exe -m astock.agent.evals --no-baseline
# 2026-12-14 实测：20/20 通过，工具选择准确率 100.00%，平均步数 1.30，EXIT=0
```

- 数据集：`.devloop/evals/agent_eval_tasks.json`，`validate_dataset` 强制 20 条、5 类各 4 条。
- 退出码：任一任务失败 → 1；数据集不可用 → 2。
- 与 baseline 比较（CI/发版前）：

```powershell
.venv\Scripts\python.exe -m astock.agent.evals
# task_success_rate / tool_selection_accuracy / tool_sequence_accuracy 不得下降，
# avg_steps 不得上升；任一 regression → exit 1。时延只展示、不设门槛。
.venv\Scripts\python.exe -m astock.agent.evals --baseline .devloop\evals\agent_eval_baseline.json
```

> 注意：离线 harness 用脚本化 FakeModel 验证“运行时按预期轨迹执行、失败会判失败”，衡量的是执行与判定链，不是模型自主选择能力；模型能力门禁看 §5.2。

### 5.2 真实模型门禁

```powershell
$env:AGENT_LIVE_E2E="1"
.venv\Scripts\python.exe -m pytest tests\test_agent_live_e2e.py -q -m live --timeout=600
```

未设置 `AGENT_LIVE_E2E=1` 时该文件默认跳过，CI 不跑；切换默认 provider 前必须在本机跑一次并保存输出。

### 5.3 Provider 配置门禁（fail-closed）

```powershell
.venv\Scripts\python.exe -m pytest tests\test_agent_gateway.py -q -k "config or provider"
```

- 未知 `AGENT_PROVIDER` → `GatewayConfigError`（启动失败，不会静默降级）。
- `openai_compatible` 缺 `AGENT_BASE_URL` / `AGENT_MODEL` → 启动失败。
- `deepseek` 缺 key → 规则兜底并在界面显示降级横幅（可用但可见，不假装有模型）。

## 6. 前后端联调清单（遗留项 = 0）

| 领域 | 覆盖点 | 测试文件 | 状态 |
| --- | --- | --- | --- |
| Agent | 流式对话、停止、清空、多标签会话隔离、导出文件按会话隔离 | `tests/test_agent_chat_ui.py`、`tests/test_agent_chat_ui_sessions.py`、`tests/test_agent_chat.py` | 通过 |
| 图表 | ChartSpec 校验、渲染、真实 PNG 导出、图注口径 | `tests/test_agent_chart_spec.py`、`tests/test_agent_chart_render.py`、`tests/test_agent_chart_png_export.py`（`-m png`） | 通过 |
| 文件 | 上传/索引/检索、引用页码、大小与类型限制 | `tests/test_agent_files.py`、`tests/test_agent_tools.py` | 通过 |
| 记忆 | 决策记忆写入/刷新、跨会话工作记忆、状态持久化 | `tests/test_advisor_decision.py`、`tests/test_agent_runtime.py`、`tests/test_agent_store.py` | 通过 |
| 报告 | 今日/研究/决策/记忆/报告六工作区、可审计报告与导出 | `tests/test_advisor_reports.py`、`tests/test_advisor_shell.py`、`tests/test_advisor_demo.py` | 通过 |
| 会话/鉴权 | 登录、锁定、令牌过期、BYOK | `tests/test_access.py`、`tests/test_byok_session.py` | 通过 |

全量回归（与 CI 一致）：

```powershell
.venv\Scripts\python.exe -m ruff check astock tests tools/e2e_object_jump.py
.venv\Scripts\python.exe -m mypy astock app.py tools/e2e_object_jump.py
.venv\Scripts\python.exe -m pytest tests -q -m "not png and not ui"
```

2026-12-14 本机实测（Windows 11、`.venv`、Python 3.13）：

```text
ruff: All checks passed!                                   EXIT=0
mypy: Success: no issues found in 64 source files          EXIT=0
pytest: 1750 passed, 3 skipped, 13 deselected, 80 subtests passed in 252.77s   EXIT=0
```

说明：`13 deselected` 是按 `-m "not png and not ui"` 排除的慢测；`png`/`ui` 两组按下方命令在发版前另跑。

慢测（按需，nightly/发版前）：

```powershell
.venv\Scripts\python.exe -m pytest tests\test_agent_chart_png_export.py tests\test_agent_chart_png_zh.py tests\test_agent_tools.py -q -m png --timeout=180
.venv\Scripts\python.exe -m pytest tests\test_advisor_dom.py -q -m ui --timeout=300
```

## 7. 备份 / 回滚 / 健康检查

### 7.1 备份

```powershell
# 默认备份 data/，包内路径相对仓库根；产物为 zip + 同名 .sha256
.venv\Scripts\python.exe -m astock.backup backup
# 指定数据与输出目录，并只保留最新 7 份
.venv\Scripts\python.exe -m astock.backup backup data --out backups --keep 7
# 列出备份（按时间倒序）
.venv\Scripts\python.exe -m astock.backup list --out backups
```

- 包内 `manifest.json` 记录每个文件的 sha256/大小；`__pycache__` 自动跳过；空目录/不存在的源直接报错。
- 建议 Windows 计划任务每日收盘后执行一次（示例）：

```powershell
schtasks /Create /SC DAILY /ST 20:30 /TN "AStockAgentBackup" ^
  /TR "cmd /c cd /d %USERPROFILE%\Documents\AStockAgent && .venv\Scripts\python.exe -m astock.backup backup data --out backups --keep 7"
```

### 7.2 回滚（先预演，再落盘）

```powershell
# 默认干跑：校验包完整性 + 打印将写入/跳过的文件，不写盘
.venv\Scripts\python.exe -m astock.backup restore backups\astock-backup-YYYYMMDD-HHMMSS.zip
# 确认后真正恢复（默认覆盖）
.venv\Scripts\python.exe -m astock.backup restore backups\astock-backup-YYYYMMDD-HHMMSS.zip --apply
# 只补缺失文件、不动已有文件
.venv\Scripts\python.exe -m astock.backup restore <zip> --target C:\restore-point --no-overwrite --apply
```

回滚顺序（数据坏了）：

1. 停进程（Ctrl+C）；
2. `restore <zip>` 干跑，确认文件清单与 sha256 校验通过（篡改/缺成员会失败且**不写任何文件**）；
3. `--apply` 恢复；
4. `python -m astock.health --status-path ...` 跑健康检查；
5. 重启 `python -m astock.serve`，登录后抽查一份历史报告。

代码回滚：`git switch <上一个稳定 tag>` 或 `git revert <commit>`，再 `pip install -r requirements.txt`、跑 §5.1 离线评测、重启。**先回滚代码再恢复数据**，避免旧代码读新 schema。

### 7.3 健康检查

```powershell
# 默认检查：密码门配置、provider、data 可写、审计库、导出目录、状态文件
.venv\Scripts\python.exe -m astock.health
# 机器可读 + 服务在跑时探活（/config 返回 401 视为“活着且门禁生效”）
.venv\Scripts\python.exe -m astock.health --url http://127.0.0.1:7861/config --expect-running --json
```

退出码：`0` 全通过（允许非必需项 WARN）；`1` 有必需项失败；`2` 健康检查自身异常。`--json` 输出纯 ASCII 转义，Windows GBK 控制台也能被程序解析。

### 7.4 密码/锁定应急

- 忘记密码：删除 `.env` 中 `ASTOCK_ACCESS_PASSWORD*` 两行后重启（会重新生成并打印一次），或 `python -m astock.deploy hash-password` 写入新哈希。
- 被锁定：等待 `ASTOCK_ACCESS_LOCKOUT_SECONDS`（默认 300 秒），或删除 `data/agent/access_log.jsonl` 中对应失败记录后重启（仅本机单人场景）。
- 状态文件显示“进程已退出”：服务没起来或已停止；先看控制台报错，再跑 `python -m astock.health --expect-running`。

### 7.5 备份/恢复演练记录（2026-12-14，真实执行）

```text
> python -m astock.backup backup .tmp-tests\rehearsal\data --out .tmp-tests\rehearsal\backups --root .tmp-tests\rehearsal
备份完成：.tmp-tests\rehearsal\backups\astock-backup-20261214-092334.zip（1 个文件，16.0B）
校验文件：...zip.sha256                         BACKUP_EXIT=0

> （把 ledger.db 改成 corrupted，模拟数据损坏）
> python -m astock.backup restore <zip> --target .tmp-tests\rehearsal\preview
将恢复 1 个文件
这是预演；确认无误后加 --apply 真正写盘。        PREVIEW_EXIT=0

> python -m astock.backup restore <zip> --target .tmp-tests\rehearsal\restored --apply
已恢复 1 个文件                                  APPLY_EXIT=0
RESTORED_CONTENT=original-payload                # 内容与备份前一致
```

### 7.6 健康检查演练记录（2026-12-14，真实执行）

服务在 7956 端口启动后：

```text
> python -m astock.health --status-path .tmp-tests\serve-smoke\status-live.json \
    --url http://127.0.0.1:7956/config --expect-running --json
{"ok": true, ... "HTTP 探针": {"ok": true, "detail": "... 返回 401"}}   EXIT=0
```

停止服务后再跑同一命令：`运行状态` 显示“进程已退出，状态文件是旧的”，退出码 1 —— 证明健康检查能识别陈旧状态，而不是只看文件存在。

## 8. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 启动报 `必须配置访问密码` | `.env` 缺失且 `ASTOCK_ACCESS_ALLOW_INSECURE!=1` | 首次启动自动生成；或按 §2.1 显式配置 |
| 登录一直 401 | 密码哈希/明文不一致；`.env` 有 BOM | 重新生成哈希；`read_env_file` 已按 `utf-8-sig` 读取 |
| `POST /login` 422 | 用了 JSON body | 用表单 `username/password`（浏览器登录页自动处理） |
| 控制台中文乱码 | Windows GBK 代码页 | 用 `start_private.bat`（`chcp 65001`），或只消费 `--json` |
| 端口被占用 | 之前的进程未退出 | 服务自动顺延端口；或 `Get-NetTCPConnection -LocalPort 7861` 后结束进程 |
| 图表导出 404 | 会话目录被清理 / 非本会话文件 | 重新生成；导出只允许本会话目录下的文件 |
| 评测 exit 1 | 有任务失败或相对 baseline 回归 | 看报告 `summary.failed` 与 `regressions`，不要直接改 baseline |

## 9. 已知限制与剩余风险

1. **Gradio HTML 外壳公开**：`/` 可匿名拿到前端静态资源，但 `/config` 与所有业务 API 均需登录；如需连外壳也隐藏，应在前置反向代理做统一鉴权（本轮未做）。
2. **本机未执行真实模型部署/训练**：无 NVIDIA GPU、未安装 Ollama 与 LLaMA-Factory；§3–§4 命令与配置可复现，但“训练后模型质量”没有实测数据。
3. **真实模型评测未跑**：没有可用 API key，§5.2 只提供命令与跳过逻辑；切换默认 provider 前必须补跑。
4. **会话容量**：`SessionRegistry` 默认 16 个会话，超出按 LRU 淘汰并关闭旧控制器；单用户多标签足够，长期多设备并发需调大或改持久化。
5. **备份不含代码与 `.env`**：只备份 `data/`（审计库、文件、会话、导出）；密钥与代码回滚走 git/单独保管。
6. **UI 全链路点击**：本轮以 `-m ui` 之外的自动化用例 + 登录 HTTP + 报告/决策/记忆测试覆盖；浏览器点击级回归仍在 nightly `advisor-dom-e2e`。
