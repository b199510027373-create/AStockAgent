# 公开发布检查清单（plan-20261201-002）

> 目标：仓库公开前做到「无 key/API/token、无个人绝对路径、历史里没有浏览器配置/日志，
> README/描述/截图/许可证齐全」；发布后**不再回写历史**。
> 本文件同时是操作手册与验收记录：每条命令都可重跑。

## 0. 一次性结论（2026-12-09）

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| 仓库可见性 | Public（2026-12-07 前已公开） | `gh repo view --json visibility` |
| 描述（About） | 已填，与 README「GitHub 仓库描述」一致 | `gh repo view` |
| LICENSE | MIT（`LICENSE`，© 2026 AStockAgent contributors） | `git ls-files LICENSE` |
| 截图 | 26 张真实运行截图在 `deliverables/screenshots/`，README 表格逐张链接 | `git ls-files deliverables/screenshots` |
| 工作区密钥 | 无 | `python tools/check_public_release.py` |
| 工作区个人路径 | 已替换为 `<repo>` / `<home>` / `<private>` | `python tools/sanitize_local_paths.py --check` |
| 历史敏感路径 | 本地 branches/tags **0 条**；GitHub 远端（heads/tags/PR refs）核对 **0 条**；本地 stash **0 条**（2026-12-09 `git stash drop stash@{0}`，f05a5d8） | `python tools/clean_git_history.py --verify`（三处均 0 条，退出 0） |
| 浏览器凭据轮换 | **无需轮换（审计为空）**：2026-12-09 从 drop 前的 stash 提交（f05a5d8，untracked 父 07696d7）逐文件核查：`Login Data` 0 条登录、`Login Data For Account` 仅 meta、`Vpn Tokens` 0 条 token、`EdgePushStorageWithConnectTokenAndKey/LOG` 0 字节、无 Cookies 文件——未发现已泄露凭据 | 本清单 §8 审计记录 |
| CI 门禁 | 每次 push / PR 跑发布扫描 + 路径脱敏检查 | `.github/workflows/ci.yml` 的 `Public release scan` 步骤 |

> `--allow-stash` 的语义是「**接受保留** stash（不 drop），只要求本地 branches/tags 干净」：
> 传了它 `--apply` 才会在「本地敏感历史已清、stash 仍在」时返回 0；`--verify` 不看这个开关，
> stash 未清一律退 1。owner 若选择保留，须在本节记录轮换日期与理由，并接受 `--verify` 长期非 0。

## 1. 发布前必须跑的三条命令

```powershell
.\.venv\Scripts\python.exe tools\check_public_release.py          # 密钥/个人路径，退出码 1 即阻断
.\.venv\Scripts\python.exe tools\sanitize_local_paths.py --check  # 本机绝对路径是否已脱敏
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify    # git 历史里的敏感路径
```

三条都返回 0 才算可以公开。前两条已接入 CI，第三条只能在本机跑（CI 的 checkout 是浅克隆，
看不到全部历史）。第三条会额外 `git clone --mirror` 远端并用同一套规则复扫 heads/tags；
PR ref 单独处理：先 `git ls-remote --refs origin 'refs/pull/*/head'` 确认服务端是否真的有 PR，
有则显式拉进镜像（拉失败会报「PR 提交未扫描」并退 1，**不会**当成 0 条敏感），没有才跳过。
**远端任一分支/PR 仍敏感、或本机 stash 仍含凭据时都会退出 1**——这是刻意的阻断，
不是脚本坏了；stash 的去留只能由 owner 决定（见 §8）。只想看本地分支可加 `--skip-remote`。

## 2. 路径脱敏（可复现）

`tools/sanitize_local_paths.py` 只处理 `git ls-files` 列出的文本文件，替换表：

| 原样 | 替换为 |
| --- | --- |
| `C:\Users\<name>\Documents\AStockAgent`（含 JSON `\\` 转义与正斜杠写法） | `<repo>` |
| `C:\Users\<name>` | `<home>` |
| `<private>`（本机私有资料目录） | `<private>` |

```powershell
.\.venv\Scripts\python.exe tools\sanitize_local_paths.py            # dry-run：只列出文件与处数
.\.venv\Scripts\python.exe tools\sanitize_local_paths.py --apply    # 写回，并校验 JSON 仍可解析
.\.venv\Scripts\python.exe tools\sanitize_local_paths.py --check    # CI 用：还有命中就退出 1
```

唯一需要本机重建的是 `.devloop/project.json` 的 `root`：DevLoop 工具链用它定位工作区。
该文件现已写入 `.gitignore`、不再跟踪（`git rm --cached .devloop/project.json`），
公开仓库里不会出现本机绝对路径；脱敏脚本不再对任何文件开「保留原样」后门。

## 3. 历史清理（可复现）

### 3.1 清理范围

`tools/clean_git_history.py` 按两类规则判定：

- 目录前缀：`.screenshot-profile/`、`.screenshot-profile2/`（Edge 配置：`Login Data`、
  `History`、`Web Data`、`Vpn Tokens`、`EdgePushStorageWithConnectTokenAndKey/*`）、
  `.thesis_compose_out*`（排版中间产物）；
- 文件名：`*.log`、`*.tmp`、`*.parquet`、`*.db-journal`、`.tmp_*`、`.env`、`env.env`。

2026-12-09 实测：

- 本地 branches/tags：2077 个路径、**0 条敏感**（任何分支/标签都没有 `.screenshot-profile*`）；
- 远端 origin（`--mirror` 拉取 heads/tags，另按需显式拉取并核对 `refs/pull/*/head`）：
  1705 个路径、**0 条敏感**；
- 本地 `refs/stash`：2026-12-08 曾含 **314 条敏感**（`.screenshot-profile/*` 153、
  `.screenshot-profile2/*` 130、`.thesis_compose_out/*` 8、parquet 7、`.tmp_*` 与日志 16）。
  2026-12-09 按 owner 指示 `git stash drop stash@{0}`（wip-devloop-main，f05a5d8）后，
  `--verify` 输出本地/远端/stash 均 0 条敏感并**退出 0**。脚本仍**不擅自 drop** 任何 stash：
  只要发现 stash 含敏感路径，`--verify` 与未加 `--allow-stash` 的 `--apply` 都会退出 1。

> 历史结论修正：此前用 `git log --all`（会把 `refs/stash` 算进去）得到「314 条需重写」，
> 误把本地 stash 当成了公开历史。按 `--branches --tags HEAD` 与远端镜像复验，GitHub 上
> 已推送的历史是干净的，**不需要**对公开仓库执行 filter-branch / force-push。

### 3.2 执行步骤

```powershell
# 1) 先看命中，确认没有误伤（.env.example 不会命中）
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify

# 2) 演练：只打印将要执行的 filter-branch 命令
.\.venv\Scripts\python.exe tools\clean_git_history.py --apply --dry-run

# 3) 真正重写（仅当第 1 步 --verify 报出命中时；本地 stash 含敏感时默认拒绝，
#    避免丢掉并发会话的 WIP）。加与不加都会先备份全部 refs。
#    「二选一」：
#    a) 默认（推荐）：stash 必须为空 -> 只重写本地 --branches --tags；
.\.venv\Scripts\python.exe tools\clean_git_history.py --apply
#    b) 可选：owner 已决定保留 stash、不 drop（不是删除它），且已在 §0 记录轮换日期与理由；
#       此模式会重写本地分支/tag 并保留 stash，退出 0，但随后 --verify 仍会因 stash 含敏感
#       路径 BLOCK 退 1（有意为之，--allow-stash 不改变 --verify 的判定）。
# .\.venv\Scripts\python.exe tools\clean_git_history.py --apply --allow-stash

# 4) 复核：三条扫描都干净才输出「历史里没有敏感路径」并退出 0；
#    有任何命中（含保留的 stash）都会退 1
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify
```

脚本内部等价于（pathspec 全部加引号，避免 `*.log` 被 shell 在根目录展开；通配项用
`:(glob)**/` 覆盖任意深度；只重写本地 `--branches --tags`，不改 `refs/remotes/*`）：

```powershell
git bundle create .git-history-backup/history-<时间戳>.bundle --all
git bundle verify .git-history-backup/history-<时间戳>.bundle
$env:FILTER_BRANCH_SQUELCH_WARNING = '1'
git filter-branch -f --index-filter `
  "git rm -r --cached --ignore-unmatch -- '.screenshot-profile' '.screenshot-profile2' '.thesis_compose_out*' ':(glob)**/*.log' ':(glob)**/*.tmp' ':(glob)**/*.parquet' ':(glob)**/*.db-journal' ':(glob)**/.tmp_*' '.env' 'env.env'" `
  --prune-empty --tag-name-filter cat -- --branches --tags
git for-each-ref --format="%(refname)" refs/original/ | ForEach-Object { git update-ref -d $_ }
git reflog expire --expire=now --all
git gc --prune=now
```

`.git-history-backup/` 已加入 `.gitignore`：bundle 里就是待清除的旧 refs，绝不能被提交。
脚本在重写完成后会复扫本地并提示「远端仍是旧历史，必须推送后再 `--verify`」——远端核对
不会因为本地重写成功而自动变绿。

### 3.3 推送与分支影响（**需要人工确认**）

先看 §3.1 的结论：可推送历史目前是干净的，**不需要**为了公开而重写。以下步骤只在两种
情况下执行：(a) 将来发现敏感文件确实进了 branch/tag；(b) owner 决定连本地 stash 一起
清理并重建。历史重写会改变所有 commit hash，必须强推：

```powershell
git fetch --prune origin
git push --force-with-lease origin --all
git push --force-with-lease origin --tags
```

- 先 `git fetch --prune`：脚本只重写本地分支/标签，`refs/remotes/origin/*` 仍是旧提交；
  不 fetch 的话 `--force-with-lease` 会拿旧 remote-tracking 当基准而 stale 失败。
- 当前开放 PR 是 **#78**（分支 `chore/plan-20261201-002-public-release`），会被一并改写并
  自动更新；**其他人的 fork / 本地克隆必须重新 clone 或 rebase**。
- 远端还有约 40 个历史分支，`--all` 会一并改写；不想改的分支应先删除或单独处理。
- 回滚方式：`git clone .git-history-backup/history-<时间戳>.bundle AStockAgent-restored`。

## 4. 仓库元数据

```powershell
gh repo edit b199510027373-create/AStockAgent `
  --description "本地优先的 A 股研究助手：单股/组合体检、策略选股、多周期 K 线、每日推荐（技术 65% + 事件 35%，DeepSeek 只做归因）、T+1/5/20 跟踪与显著性检验；alpha 尚未证明，仅供研究。" `
  --add-topic a-share --add-topic quant --add-topic gradio --add-topic tushare `
  --add-topic research --add-topic backtesting --add-topic sqlite --add-topic llm
gh repo view b199510027373-create/AStockAgent --json description,repositoryTopics,licenseInfo
```

`licenseInfo` 只有在默认分支上存在 `LICENSE` 时才会被 GitHub 识别；本次提交合入 main 后
再跑一次 `gh repo view` 确认。

## 5. 发布后不回写历史

- 公开之后**不再**执行 `git filter-branch` / force-push 重写历史：已经公开的 SHA 会被
  fork、缓存、镜像抓走，重写只会让协作者的历史分叉；
- 新出现的问题靠**向前修复**：删除文件 + 轮换密钥 + 在 `docs/` 记录事故，而不是重写；
- 每次 push 由 CI 的 `Public release scan` 拦截新的密钥/个人路径；本地提交前建议跑
  `python tools/check_public_release.py`（可加 `--json release_scan.json` 留档）；
- 若密钥曾经泄露：先在对应平台轮换，再按需用 `git filter-repo` 处理并接受「旧 SHA 仍可能
  被缓存访问」的事实，不要把它当作撤销手段。

## 6. 残留风险与已知取舍

- **GitHub 缓存对象**：若真的 force-push，旧 commit 在 GitHub 上仍可能通过直接 URL 访问，
  直到其 GC 或缓存过期。本次**可推送历史里没有** `.env`/API token，也没有
  `.screenshot-profile*`；但本地 `refs/stash` 含 Edge 的 `Login Data`、`Vpn Tokens`、
  `EdgePushStorageWithConnectTokenAndKey/*`——这些是浏览器 Cookie / VPN 令牌，
  **不能**当作「无凭据」处理；补救的第一顺位是 owner 轮换/退出相关会话（见 §8），
  并决定是否 `git stash drop`。
- **Fork 与镜像**：无法回收他人 fork 中的旧历史。
- **MIT 许可证是默认选择**：由开发会话按「公开研究项目」惯例选定，若 owner 需要 Apache-2.0
  或私有条款需在合并前改 `LICENSE` 并同步 README。
- **`.devloop/` 会话日志**：按「保留审计痕迹」保留在仓库中，其中个人路径已脱敏为占位符；
  `tools/check_public_release.py` 对 `.devloop/` 与源码一视同仁（个人路径也是 error），
  不再留「warning 放行」的例外。
- **未跟踪文件**：`data/app_capture_*.log`、`.tmp_*.py` 等本机临时文件不在 `git ls-files`
  里，脚本不会处理，也不会被提交（已由 `.gitignore` 与人工确认双重兜底）。

## 8. 浏览器凭据轮换（2026-12-09 全量审计：无需轮换）

历史里的 `.screenshot-profile/`、`.screenshot-profile2/` 是 Edge 用户配置目录，曾出现在
**本地 stash**（不是 GitHub 历史）；2026-12-09 已 `git stash drop stash@{0}`（wip-devloop-main，
f05a5d8），但 stash 对象只是解除引用，底层 blob 要等 `git gc`/2 周宽限期后才真正消失。

为避免「按文件名假定泄露」，2026-12-09 用可复现脚本
[`tools/audit_stash_credentials.py`](../tools/audit_stash_credentials.py) 对 drop 前的
untracked 父提交 `07696d79c6d6…` 做了**全量**审计：两个 profile 共 **285 个文件**逐文件
sha256，凭据候选逐个判定「存在/不存在」与内容是 0 行还是非 0；完整清单见
`docs/AStockAgent_credential_audit_20261209.json`，可读报告见同名 `.md`。

| 文件（两个 profile 各一份） | 存在 | 大小 | 内容判定 |
| --- | --- | --- | --- |
| `Default/Login Data` | 是 | 51200 B | `logins=0`、`stats=0`、`insecure_credentials=0`、`breached=0` |
| `Default/Login Data For Account` | 是 | 51200 B | `logins=0`、`insecure_credentials=0`、`password_notes=0`、`breached=0`（仅 `meta` 5 行） |
| `Default/Vpn Tokens` | 是 | 28672 B | `vpn_token_config=0`、`vpn_metrics_config=0` |
| `Default/EdgePushStorageWithConnectTokenAndKey/` | 是 | — | 目录只有 `LOCK`、`LOG` 两个文件，各 **0 字节** |
| `Default/Network/Cookies`、`Default/Cookies` | **否** | — | 两处均不存在（`git cat-file -e` 显式判定） |

脚本把「缺失」和「0 字节」分开记录，并列出 EdgePush 目录的**每个**文件；结论：stash 只有
Edge 配置目录的空壳与 Cache/Storage，**没有任何已保存密码、VPN token、推送 token 或站点
Cookie**。此前「314 条敏感」是按文件名命中，不是按内容命中。因此 **无需轮换**，§0 第 18 行
据此标「审计为空」。桌面版 Edge 的真实用户配置（`%LOCALAPPDATA%\Microsoft\Edge\User Data`）
从未进入 stash，不受影响。

复现（对象在 `git gc` 宽限期后可能消失，已提交的报告即冻结证据）：

```bash
git rev-parse 'stash@{0}^3'   # = 07696d7…（drop 前的 untracked 父提交）
python tools/audit_stash_credentials.py --ref 07696d7 \
    --json docs/AStockAgent_credential_audit_20261209.json \
    --md docs/AStockAgent_credential_audit_20261209.md
```

若仍不放心，可按以下顺序自查（可选，不作为发布门禁）：

1. Edge 设置 → 个人资料 → 退出登录/关闭同步；
2. Microsoft 账户安全中心 → 查看并注销不认识的设备与会话；
3. 曾在该浏览器登录过的站点（GitHub/Tushare/DeepSeek 等）改密并按 §5 更新密钥；
4. 完成后把「已轮换日期 + 操作人」补到 §0 表格。

> 历史重写仍然不是必做项：本地 branches/tags、远端 heads/tags/PR refs、stash 三处
> `--verify` 都是 0 条敏感并退出 0（2026-12-09）。发布后按 §5 只向前修复、不回写历史。
