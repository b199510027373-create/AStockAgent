# 单用户私密版：服务器部署与 BYOK

> 目标：一个人、一台服务器、一个密码门，明天就能在手机/平板上打开自己的研究台。
> **不做**多租户、公开注册、计费、公开 SaaS。对应 ADR-0021 与 plan-20261210-004。

---

## 1. 这套东西是什么

| 能力 | 现状 |
| --- | --- |
| 访问控制 | 单用户 + 密码（Gradio 登录表单 + 会话 token），**没有注册页**，凭据只来自服务器 `.env` |
| 行情/大模型凭据 | BYOK：设置页填自己的 Tushare / DeepSeek key，只存在当前会话的服务器内存 |
| 反代 / HTTPS | Caddy 自动签发证书；无域名时降级为 IP + 端口 |
| 数据 | `data/`（v2 快照、agent 审计库）+ `cache/`（行情缓存）挂在数据盘上 |
| 演示 | `ASTOCK_ADVISOR_DEMO=1` 时用虚构持仓，界面不显示任何真实 key 的末四位 |
| 手机/平板 | 同一套响应式页面，浏览器直接访问，不需要装客户端 |

---

## 2. 凭证隔离模型（为什么 A 的 key 不会给 B 用）

```
浏览器标签页 ──(1) 加载页面──> app.load 发一个随机 session_id（存在 gr.State，服务端按会话保存）
    │
    ├─(2) 设置页保存 key ──> astock.config.register_session(session_id, credentials)
    │                         只写进本进程的内存字典，键是 session_id
    │
    └─(3) 点「体检/组合/AI」 ──> single(..., session_id) / portfolio(..., session_id)
                                  with use_session(session_id):   # contextvar，仅本次调用可见
                                      data.get_client()   -> 按凭证指纹缓存/新建 TushareClient
                                      llm.get_client()     -> 按凭证指纹缓存/新建 OpenAI client
```

四条硬规则：

1. **不跨会话回退**：`session_credentials(sid)` 只返回 `sid` 自己那份，任何情况下都不会去读另一个会话的 key。
2. **没有会话凭证就回退服务端 `.env`**，而不是回退“上一个用户”。所以最坏情况是“用了服务器自己的 key”，不存在“用了别人的 key”。
3. **client 按凭证指纹缓存**（`Credentials.fingerprint()` = sha256 前 16 位），换 key 必换 client，同一个 client 不会服务两份凭证。
4. **明文 key 不出服务器**：页面只显示 `********4a48` 这种掩码；保存成功后前端输入框立即清空。

> 单用户部署里通常 `.env` 和设置页填的是同一个人的 key，两者等价；设置页的意义是「换 key 不用重启容器」。

---

## 3. 准备

- 一台服务器（1C2G 起步，2C4G 更稳），装好 Docker 与 docker compose 插件。
- **大陆服务器**：域名必须先 ICP 备案，否则 80/443 会被拦截。没备案就选香港/新加坡 VPS（无需备案），或只走 IP + 端口降级（§4.3）。
- 把仓库放到服务器上：`git clone` 或 `rsync -av --exclude .venv ./ user@host:/opt/astock/`。
  **运行时不依赖 GitHub**：镜像里已经包含全部代码与依赖，服务器只需能访问 PyPI/镜像源一次来构建。

---

## 4. 部署

### 4.1 域名 + HTTPS（推荐）

```bash
cd /opt/astock
cp .env.example .env
```

编辑 `.env`，**至少**改这几项：

```dotenv
# 密码门（强烈建议现在就填；留空则首次启动自动生成，见 §5）
ASTOCK_ACCESS_PASSWORD=换成你自己的长密码
ASTOCK_ACCESS_USERNAME=owner

# 自己的 key（也可以留空、之后在设置页填）
TUSHARE_TOKEN=
DEEPSEEK_API_KEY=

# Caddy 站点地址：填域名自动 HTTPS
ASTOCK_SITE_ADDRESS=astock.example.com
```

启动：

```bash
docker compose -f deploy/docker-compose.yml up -d --build
docker compose -f deploy/docker-compose.yml ps          # app 应为 healthy
docker compose -f deploy/docker-compose.yml logs -f caddy
# 一条命令自检（访问门 / 模型密钥 / 数据目录 / SQLite / 状态文件 / HTTP 探针）
docker compose -f deploy/docker-compose.yml exec app \
  python -m astock.health --url http://127.0.0.1:7861/ --expect-running
# 不依赖诊断脚本时的最小探针：未登录时数据接口必须 401，登录后 200
# 注意 Gradio 的首页外壳（GET /）本身是公开的，它只返回登录表单；真正拦人的是 /config 等数据接口
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:7861/config
```

DNS 把 `astock.example.com` 的 A/AAAA 记录指向服务器；Caddy 会自动申请证书（首次约 10–30 秒）。
浏览器打开 `https://astock.example.com` → GitHub 之外的所有访问都先看到 Gradio 的登录表单 → 输入 §5 的用户名/密码 → 进入研究区。

命令行验证密码门（把 `OWNER_PASSWORD` 换成真实密码）：

```bash
curl -s -c /tmp/astock.cookie -X POST \
  -d 'username=owner&password=OWNER_PASSWORD' http://127.0.0.1:7861/login/
# {"success":true} 且写入 cookie；错密码返回 400 Incorrect credentials.
curl -s -o /dev/null -w '%{http_code}\n' -b /tmp/astock.cookie http://127.0.0.1:7861/config   # 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:7861/config                          # 401
```

> Caddy 的证书存在 `caddy_data` 卷里，**不要** `docker compose down -v`，否则要重新签发。

### 4.2 大陆域名（备案后）

和 4.1 一样，只把 `ASTOCK_SITE_ADDRESS` 换成备案过的域名。
备案没下来之前先用 §4.3 的 IP 模式顶一段时间，别指望 80/443 能通。

### 4.3 纯 IP 降级（无域名 / 未备案 / 内网）

浏览器地址栏不会出现锁，**只在临时或内网场景使用**；password 门仍然有效，但 key 在公网明文传输，风险自负。

```bash
# 1) .env 里把站点地址设成 :80（Caddy 不再申请证书）
ASTOCK_SITE_ADDRESS=:80

# 2) 或者干脆不经 Caddy，直接把 7861 暴露到公网：
#    把 compose 里 app.ports 改成 "7861:7861"，然后只起 app
docker compose -f deploy/docker-compose.yml up -d app
```

访问 `http://<服务器IP>/`（Caddy 模式）或 `http://<服务器IP>:7861/`（直连模式）。
大陆未备案 IP 的 80/443 也常被拦，此时用非标端口，例如 `ports: "18661:7861"` → `http://IP:18661/`。

### 4.4 不用 Docker（可选，最小 systemd 版）

```ini
# /etc/systemd/system/astock.service
[Unit]
Description=AStockAgent single-user
After=network.target

[Service]
WorkingDirectory=/opt/astock
EnvironmentFile=/opt/astock/.env
ExecStart=/opt/astock/.venv/bin/python app.py
Restart=always
User=astock

[Install]
WantedBy=multi-user.target
```

前面照旧用 Caddy/Nginx 反代到 `127.0.0.1:7861`（Nginx 记得 `proxy_buffering off;`，否则流式对话会卡住）。

---

## 5. 密码门

- 一对「用户名 + 密码」就是全部账号体系：**没有注册、没有找回、没有多用户**。
  默认用户名 `owner`（可用 `ASTOCK_ACCESS_USERNAME` 改）。
- 密码有两种写法，任选其一：
  - `ASTOCK_ACCESS_PASSWORD=<明文>`（最简单，`.env` 请 `chmod 600`）；
  - `ASTOCK_ACCESS_PASSWORD_HASH=<pbkdf2_sha256$...>`，生成方式：
    ```bash
    docker compose -f deploy/docker-compose.yml exec app \
      python -c "from astock.deploy import hash_password_for_cli as h; print(h('你的密码'))"
    ```
    这样 `.env` 里不出现明文，泄露文件也不等于泄露密码。
- **首次启动兜底**：一个密码都没配时，`app.py` 会自动生成一把强密码、追加进 `.env`，
  并**只在启动日志里打印一次**：
  ```bash
  docker compose -f deploy/docker-compose.yml logs app | grep -A1 "首次启动已生成访问密码"
  ```
  抄下来登录后，建议改成自己记得住的密码（改 `.env` → 重启）。
- 改密码 = 改 `.env` → 重启容器：已签发的会话 token 全部失效。
- 防爆破：同一来源连续失败 `ASTOCK_ACCESS_MAX_FAILURES`（默认 5）次，锁定
  `ASTOCK_ACCESS_LOCKOUT_SECONDS`（默认 300 秒）；登录成功/失败都写审计
  `data/agent/access_log.jsonl`（`ASTOCK_ACCESS_AUDIT_LOG=off` 可关）。
- 登录有效期 `ASTOCK_ACCESS_TTL_HOURS`（默认 12 小时），过期要重新登录。
- 显式 `ASTOCK_ACCESS_ALLOW_INSECURE=1` 才允许无密码监听（**只在本机内网实验时用**，
  启动时会打印醒目告警）。这是唯一的降级开关，没有第二个。
- 密码本身在启动时登记进脱敏表，不会出现在日志里；日志里用「凭证指纹」比对身份（§7）。

---

## 6. BYOK：设置页怎么用

页面路径：研究区 → `⚙ 设置`。

1. **Tushare Token / API 地址**：粘贴 token；自建/代理网关的话把地址改成对应 URL（默认 `https://api.tushare.pro`）。
2. **DeepSeek API Key / Base URL**：默认 `https://api.deepseek.com`；用中转站就改 Base。
3. 点 **测试 Tushare 连接 / 测试 DeepSeek 连接** —— 只做一次最小请求（交易日历 / `models.list()`），不消耗对话额度，结果显示 ✅/❌ 与脱敏后的错误原因。
4. 点 **保存到本会话** —— 写入当前浏览器会话的服务器内存；提示区变成「当前凭证来源：本会话（BYOK）」。
5. **清除本会话凭证** —— 立刻回退到服务端 `.env`。

约定与边界：

- 输入框**留空 = 不修改**该项，所以可以只换其中一个 key。
- 保存成功后 token/key 输入框会被清空，页面上只剩 `********末四位`。
- 会话凭证**不落盘**：容器/进程重启后回到 `.env`。这是刻意的——内存里的东西最难被翻出来。
- 每个浏览器标签页是独立会话；换设备/换标签页要在那边重新填（或直接用 `.env` 里的那份）。
- 演示模式（`ASTOCK_ADVISOR_DEMO=1`）下设置页拒绝写入，界面连末四位都不显示。

---

## 7. 日志脱敏

- 所有已知密钥（`.env` 里的、设置页保存的、密码本身）在启动/保存时登记进 `astock.config` 的脱敏表；
  `redact(text)` 会把它们替换成 `********`，`astock.llm` 的异常、设置页的错误提示都先过 `redact()`。
- 掩码只用 ASCII `*`：Windows GBK 控制台编码不了 `•`，避免打日志时自己崩掉。
- 界面只显示末四位：`mask_secret("abcdef...4a48") -> "********4a48"`。
- 排障需要确认“当前用的是哪份 key”时，看 `凭证指纹`（sha256 前 12 位），它不含明文、换 key 必变。
- 反代层不记录请求体：Caddy 只记 URL/状态码，`/gradio_api/...` 的 POST body 不会落盘。

---

## 8. 数据盘与备份

| 路径 | 内容 | 是否必须备份 |
| --- | --- | --- |
| `data/astock.db` | agent 运行/步骤审计、会话消息 | 是 |
| `data/`（其余） | v2 快照等运行期产物 | 是 |
| `cache/` | 行情 Parquet 缓存 | 否（可重建，删了只是变慢） |
| `stocks.csv` | 自选股清单 | 建议 |

备份（容器运行中也能跑，SQLite 用 `.backup` 更安全）：

```bash
docker compose -f deploy/docker-compose.yml exec app python -c \
  "import sqlite3;s=sqlite3.connect('/app/data/astock.db');d=sqlite3.connect('/app/data/backup.db');s.backup(d)"
tar czf astock-data-$(date +%F).tgz data/
```

`stocks.csv` 目前写在容器内的 `/app` 下；需要持久化就在 `app.volumes` 里补一行
`- ../stocks.csv:/app/stocks.csv`（宿主机上先 `touch stocks.csv`，否则 Docker 会建成目录）。

---

## 9. 手机 / 平板验证清单

部署完在真机上过一遍（这是验收项，不要只看桌面浏览器）：

- [ ] `https://域名/` 打开登录页（Gradio 的登录表单），输错密码进不去，输对进入研究区
- [ ] 页面能横向自适应，无横向滚动条；底部命令面板可点开
- [ ] `🔍 单股` 输入 `600519.SH` → 体检出结果和 K 线
- [ ] `⚙ 设置` → 填 key → 测试连接 ✅ → 保存 → 提示「本会话（BYOK）」
- [ ] 下拉页面后重试一次「体检」，仍然正常（会话 id 在刷新后会变，需重新填 key——见 §11）
- [ ] `📊 组合` 输入 `600519.SH:0.6,000001.SZ:0.4` 能出结果
- [ ] 锁屏/切后台再回来，页面仍在、无需重新登录（cookie 里有 12 小时有效的会话 token）

---

## 10. 演示模式（招聘会 / 面试）

```dotenv
ASTOCK_ADVISOR_DEMO=1
```

- 持仓/家族信息换成虚构 demo 数据，不读真实账户。
- 设置页不显示任何 key 的末四位，连掩码都只显示 `********`。
- 建议演示前 `docker compose ... exec app python -c "import astock.config as c; c.clear_sessions()"`，
  确保没有残留会话凭证；演示用的 `.env` 单独一份，别把真 key 带上去。

---

## 11. 已知限制 / 剩余风险

1. **刷新页面 = 新会话**：`session_id` 由页面加载时下发，刷新后旧 id 作废，设置页填的 key 需要重填。
   单用户场景影响不大（`.env` 那份一直在），但如果经常换 key，建议直接改 `.env`。
2. **会话凭证在内存里**：进程重启即失效；`_MAX_SESSIONS=64` 上限之外的老会话会被挤掉。
3. **部分二级页仍走服务端 `.env`**：多周期/推荐跟踪/回测/策略实验室等旧 UI 模块尚未接会话凭证，
   它们用的是服务器自己的 key（**不会**用别人的 key）。核心页（单股/组合/简报/选股）已接。
4. **AI 对话的页面上下文**（新闻检索）走服务端凭据；对话本身同理，属于第 3 条的同一类。
5. **PNG 导出**：镜像内没有 Chrome，图表 PNG 会降级为 HTML（页面有提示）；需要 PNG 就自己装 chromium 并设 `CHROME_BIN`。
6. **密码门不是企业级 SSO**：靠长密码 + 内置失败锁定（§5）；再想加固就在反代层加限速或前置 Cloudflare。
7. **明文 HTTP 的 IP 模式**：key 在公网明文传输，只建议临时用。

---

## 12. 故障排查

| 现象 | 排查 |
| --- | --- |
| 浏览器一直转圈 / 502 | `docker compose ps` 看 app 是否 healthy；`logs app` 看是否在装依赖或端口被占 |
| 没有出现登录页 | `docker compose logs app \| grep -i "访问门\|密码门"`；再 `docker compose exec app env \| grep ASTOCK_ACCESS` 确认 `.env` 被读到（compose 用的是 `../.env`） |
| 忘了密码 | 改 `.env` 里的 `ASTOCK_ACCESS_PASSWORD`（或删掉 `ASTOCK_ACCESS_PASSWORD_HASH`）后重启容器 |
| 登录成功但一直要求重新登录 | 服务器时间偏差超过 token 有效期；`docker compose exec app date` 对一下 NTP |
| 证书申请失败 | 域名解析没生效 / 80 端口被占 / 大陆未备案；`logs caddy` 里会有 ACME 报错 |
| 设置页保存后仍是「服务端 .env」 | 页面刷新过导致 session 变了；重填一次，或改用 `.env` |
| 测试连接报 401/403 | key 错了，或被 Tushare/DeepSeek 限流；错误信息已脱敏，可直接贴群里 |
| 手机能开首页但按钮没反应 | 反代缓冲导致 SSE 卡住；Nginx 加 `proxy_buffering off;`，Caddy 默认不缓冲 |
