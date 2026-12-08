# Edge 配置目录凭据审计（冻结证据）

- 审计对象：`07696d79c6d60069577e9fa58dfa93343dd4d9b2`（07696d7 2026-12-08 00:10:29 +0800 untracked files on main: 8615f42 chore(devloop): plan-20261201-001 收口——第 2 轮复核通过记录、reviewer/developer handoff 与合并记录 [skip ci]）
- 生成时间：2026-12-09T02:03:06+08:00
- 范围：`.screenshot-profile/`、`.screenshot-profile2/` 共 **285** 个文件；完整路径/sha256 清单见同名 `.json`。

## 判定规则

- 凭据候选的**存在性**由 `git ls-tree`/`git cat-file -e` 判定，存在才统计内容；「不存在」与「0 字节」在文件中分开记录。
- sqlite 行数为 0 才算没有保存凭据；`-1` 表示该表不存在。
- `EdgePushStorageWithConnectTokenAndKey/` 目录逐个文件列出，不只看 `LOG`/`LOCK`。

## 凭据候选结果

| profile | 文件 | 存在 | 大小 | 内容判定 |
| --- | --- | --- | --- | --- |
| .screenshot-profile | `.screenshot-profile/Default/Login Data` | True | 51200B | logins=0, stats=0, insecure_credentials=0, breached=0 |
| .screenshot-profile | `.screenshot-profile/Default/Login Data For Account` | True | 51200B | logins=0, insecure_credentials=0, password_notes=0, breached=0 |
| .screenshot-profile | `.screenshot-profile/Default/Vpn Tokens` | True | 28672B | vpn_token_config=0, vpn_metrics_config=0 |
| .screenshot-profile | `.screenshot-profile/Default/Network/Cookies` | False | - | **不存在** |
| .screenshot-profile | `.screenshot-profile/Default/Cookies` | False | - | **不存在** |
| .screenshot-profile | `.screenshot-profile/Default/EdgePushStorageWithConnectTokenAndKey` | True | - | 目录内 2 个文件：LOCK=0B, LOG=0B |
| .screenshot-profile2 | `.screenshot-profile2/Default/Login Data` | True | 51200B | logins=0, stats=0, insecure_credentials=0, breached=0 |
| .screenshot-profile2 | `.screenshot-profile2/Default/Login Data For Account` | True | 51200B | logins=0, insecure_credentials=0, password_notes=0, breached=0 |
| .screenshot-profile2 | `.screenshot-profile2/Default/Vpn Tokens` | True | 28672B | vpn_token_config=0, vpn_metrics_config=0 |
| .screenshot-profile2 | `.screenshot-profile2/Default/Network/Cookies` | False | - | **不存在** |
| .screenshot-profile2 | `.screenshot-profile2/Default/Cookies` | False | - | **不存在** |
| .screenshot-profile2 | `.screenshot-profile2/Default/EdgePushStorageWithConnectTokenAndKey` | True | - | 目录内 2 个文件：LOCK=0B, LOG=0B |

## 完整文件清单（按类别统计）

| 类别 | 文件数 | 总字节 |
| --- | --- | --- |
| login-data | 2 | 102400 |
| login-data-account | 2 | 102400 |
| other | 275 | 8864017 |
| push-token | 4 | 0 |
| vpn-tokens | 2 | 57344 |

## 复现

```bash
git rev-parse 'stash@{0}^3'   # drop 之前的 untracked 父提交（本例 07696d7…）
python tools/audit_stash_credentials.py --ref 07696d7 \
    --json docs/AStockAgent_credential_audit_20261209.json \
    --md docs/AStockAgent_credential_audit_20261209.md
```

> stash 对象在 `git gc` 宽限期后可能消失；本报告连同 JSON 已提交，作为冻结证据。
