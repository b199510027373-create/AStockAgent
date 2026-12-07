# 公开发布检查清单（plan-20261201-002）

> 目标：仓库公开前做到「无 key/API/token、无个人绝对路径、历史里没有浏览器配置/日志，
> README/描述/截图/许可证齐全」；发布后**不再回写历史**。
> 本文件同时是操作手册与验收记录：每条命令都可重跑。

## 0. 一次性结论（2026-12-08）

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| 仓库可见性 | Public（2026-12-07 前已公开） | `gh repo view --json visibility` |
| 描述（About） | 已填，与 README「GitHub 仓库描述」一致 | `gh repo view` |
| LICENSE | MIT（`LICENSE`，© 2026 AStockAgent contributors） | `git ls-files LICENSE` |
| 截图 | 24 张真实运行截图在 `deliverables/screenshots/`，README 表格逐张链接 | `git ls-files deliverables/screenshots` |
| 工作区密钥 | 无 | `python tools/check_public_release.py` |
| 工作区个人路径 | 已替换为 `<repo>` / `<home>` / `<private>` | `python tools/sanitize_local_paths.py --check` |
| 历史敏感路径 | 314 条（Edge 配置 283 / parquet 7 / `.tmp_*` 等 24），需重写 | `python tools/clean_git_history.py --verify` |
| CI 门禁 | 每次 push / PR 跑发布扫描 | `.github/workflows/ci.yml` 的 `Public release scan` 步骤 |

## 1. 发布前必须跑的三条命令

```powershell
.\.venv\Scripts\python.exe tools\check_public_release.py          # 密钥/个人路径，退出码 1 即阻断
.\.venv\Scripts\python.exe tools\sanitize_local_paths.py --check  # 本机绝对路径是否已脱敏
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify    # git 历史里的敏感路径
```

三条都返回 0 才算可以公开。前两条已接入 CI，第三条只能在本机跑（CI 的 checkout 是浅克隆，
看不到全部历史）。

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

唯一保留原样的是 `.devloop/project.json` 的 `root`：DevLoop 工具链用它定位工作区，
写成占位符会让下次会话找不到仓库。该文件只含本机仓库根路径，不含用户名以外的隐私。

## 3. 历史清理（可复现）

### 3.1 清理范围

`tools/clean_git_history.py` 按两类规则判定：

- 目录前缀：`.screenshot-profile/`、`.screenshot-profile2/`（Edge 配置：`Login Data`、
  `History`、`Web Data`、`Vpn Tokens`、`EdgePushStorageWithConnectTokenAndKey/*`）、
  `.thesis_compose_out*`（排版中间产物）；
- 文件名：`*.log`、`*.tmp`、`*.parquet`、`*.db-journal`、`.tmp_*`、`.env`、`env.env`。

2026-12-08 实测：历史共 2491 个路径，命中 314 条（`.screenshot-profile/*` 153、
`.screenshot-profile2/*` 130、`.thesis_compose_out/*` 8、parquet 7、`.tmp_*` 与日志 16）。

### 3.2 执行步骤

```powershell
# 1) 先看命中，确认没有误伤（.env.example 不会命中）
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify

# 2) 演练：只打印将要执行的 filter-branch 命令
.\.venv\Scripts\python.exe tools\clean_git_history.py --apply --dry-run

# 3) 真正重写：工作区必须干净；脚本先 git bundle 备份全部 refs 到 .git-history-backup/
.\.venv\Scripts\python.exe tools\clean_git_history.py --apply

# 4) 复核：应输出「历史里没有敏感路径」
.\.venv\Scripts\python.exe tools\clean_git_history.py --verify
```

脚本内部等价于：

```powershell
git bundle create .git-history-backup/history-<时间戳>.bundle --all
$env:FILTER_BRANCH_SQUELCH_WARNING = '1'
git filter-branch -f --index-filter `
  "git rm -r --cached --ignore-unmatch -- .screenshot-profile .screenshot-profile2 .thesis_compose_out* *.log *.tmp *.parquet *.db-journal .tmp_* .env env.env" `
  --prune-empty --tag-name-filter cat -- --all
git for-each-ref --format="%(refname)" refs/original/ | ForEach-Object { git update-ref -d $_ }
git reflog expire --expire=now --all
git gc --prune=now
```

### 3.3 推送与分支影响（**需要人工确认**）

历史重写会改变所有 commit hash，必须强推：

```powershell
git push --force-with-lease origin --all
git push --force-with-lease origin --tags
```

- 重写时本仓库只有 PR #75 一个开放 PR，分支 `feat/plan-20261128-001-product-docs` 会被改写，
  PR 会自动更新；**其他人的 fork / 本地克隆必须重新 clone 或 rebase**。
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

- **GitHub 缓存对象**：force-push 后旧 commit 在 GitHub 上仍可能通过直接 URL 访问，直到
  其 GC 或缓存过期；真正的补救是轮换曾经泄露的凭据（本次历史里没有 `.env`/token，只有
  浏览器配置与日志，风险限于个人信息而非密钥）。
- **Fork 与镜像**：无法回收他人 fork 中的旧历史。
- **MIT 许可证是默认选择**：由开发会话按「公开研究项目」惯例选定，若 owner 需要 Apache-2.0
  或私有条款需在合并前改 `LICENSE` 并同步 README。
- **`.devloop/` 会话日志**：按「保留审计痕迹」保留在仓库中，其中个人路径已脱敏为占位符；
  `tools/check_public_release.py` 对 `.devloop/` 里的个人路径只记 warning，密钥仍是 error。
- **未跟踪文件**：`data/app_capture_*.log`、`.tmp_*.py` 等本机临时文件不在 `git ls-files`
  里，脚本不会处理，也不会被提交（已由 `.gitignore` 与人工确认双重兜底）。
