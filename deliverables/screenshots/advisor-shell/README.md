# Advisor Shell 对象跳转 e2e 证据

本目录是 `tools/e2e_object_jump.py` 的归档输出，供评审与长期回归复跑；它不是手工截图，
每次复跑都会覆盖，内容与当次真实浏览器状态一致。

| 文件 | 说明 |
| --- | --- |
| `e2e-object-jump.png` | 断言通过后的整页截图：顶部命令框显示对象，命令面板提示「在研究区打开该对象」，工作区停在「研究 · 单股」，代码框预填 `600519.SH`；视口高度按页面实际高度自适应，resize 后复核命令框与代码框都在视口内 |
| `e2e-object-jump.json` | 运行清单：对象、断言动作、App/CDP 地址、检查时间、预填耗时、跳转前后工作区与代码框状态；`after` 是 resize 后重读的快照 |

## 复跑

前置条件：应用已启动（`python app.py`，7861–7870 自动选端口）；headless Chrome 已开 CDP
（`--headless=new --remote-debugging-port=9222`）；`websockets` 随 requirements 安装。

```powershell
python tools/e2e_object_jump.py
# 指定端口/浏览器/对象时：
python tools/e2e_object_jump.py --app-url http://127.0.0.1:7862 --cdp-url http://127.0.0.1:9222 --object 600519.SH
```

退出码：0 通过、1 脚本异常、2 前置条件不满足、3 断言失败。失败时会另存
`.tmp/e2e-object-jump-failure.png` 方便排查，本目录不写入失败证据。

失败分支可这样自检（未知代码不会触发跳转，命令面板提示「未找到匹配项」）：

```powershell
python tools/e2e_object_jump.py --object 000000.SZ
# 期望退出码 3，末行 [FAIL] 列出未通过项，并生成 .tmp/e2e-object-jump-failure.png
```

断言方式：在命令面板上派发真实鼠标点击（`Input.dispatchMouseEvent`）→ `Input.insertText`
写入对象代码 → `Input.dispatchKeyEvent` 发送 Enter → 轮询 DOM，要求
`.ad-workspace-on == ["ad-workspace-research"]`、研究区单股代码框
`#ad-research-single-code textarea` 的值等于对象代码、命令框也保留该代码、命令面板提示包含
「在研究区打开该对象」。页面内不合成 `KeyboardEvent`。

## 维护

- 脚本或 UI 选择器变化时同步更新 `tools/e2e_object_jump.py` 与 `tests/test_e2e_object_jump.py`，
  再复跑一次刷新本目录，二者缺一不可。
- 截图宽度固定 1600，高度取页面实际 `scrollHeight`（不低于 1450、最高 3200）；resize 后脚本会
  重读 DOM 并检查命令框与代码框的 `rect` 都在视口内，否则按断言失败（退出码 3）。命令面板、
  研究单股表单、右栏证据栏同时可见，用于评审时核对「命令回车 → 研究区激活 + 代码框预填」
  的因果链；只保留这一张，避免多份过期证据。
- `tests/test_e2e_object_jump.py` 会解析本目录 PNG 的 IHDR，断言实际宽度 1600、高度等于清单
  `viewport.height` 且高于旧 1450 视口；只改清单数字或回退固定视口都会红。
- `tools/e2e_object_jump.py` 已纳入 CI 的 `ruff`/`mypy` 门禁（`.github/workflows/ci.yml`），
  改脚本后 CI 会同时校验 lint 与类型。
