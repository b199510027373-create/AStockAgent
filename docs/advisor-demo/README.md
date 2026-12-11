# Advisor Demo（示例家族 / 虚构资产）

这套截图用于产品文档与面试演示，**不是真实账户，也不构成投资建议**。

## 启动

```powershell
.\scripts\start_advisor_demo.ps1
```

脚本会设置：

- `ASTOCK_ADVISOR_DEMO=1`
- `ASTOCK_AUTO_RECOMMEND=0`

然后启动 `http://127.0.0.1:7861`。页面顶栏会显示“组合 · 示例家族”，Today/Portfolio 使用 `demo_advisor_context()` 的虚构资产；净资产、目标完成度、风险与再平衡数字都来自这套 demo 数据，而不是真实账本。

## 资产内容

示例家族包含：

- 6 只持仓：600519.SH、510300.SH、159915.SZ、511010.SH、AAPL.US、00700.HK
- 3 个现金账户（CNY / USD / HKD）
- 三个目标：家庭流动性、退休储备、子女教育
- 一套 demo IPS、SAA/TAA 与再平衡规则

所有金额、日期、持仓都是虚构的，仅用于展示工作流与版式。

## 截图

`docs/advisor-demo/` 下 01–12 为 1440×1000 的 Light/Dark 截图；13 为 390×844 视口的移动端确认流长图（产物 390×3154），封面为 Today Light。产品文档直接使用这组图；`manifest.json` 记录每张图尺寸与 1440/1280/1024 布局检查。重新生成：

```powershell
$env:ASTOCK_ADVISOR_DEMO = "1"
$env:ADVISOR_DEMO_CAPTURE = "1"
.\.venv\Scripts\python.exe -m pytest tests/test_advisor_demo.py::test_capture_advisor_demo_screenshots -q
```

## 生产模式

不要把 `ASTOCK_ADVISOR_DEMO=1` 带到真实账户。生产启动时设置：

```powershell
$env:ASTOCK_ADVISOR_BOOK = "path/to/book.json"
$env:ASTOCK_ADVISOR_IPS = "path/to/ips.json"
$env:ASTOCK_ADVISOR_POLICY = "path/to/policy.json"
Remove-Item Env:ASTOCK_ADVISOR_DEMO
```

没有配置账本时，页面只显示接入说明，不会用 demo 数字冒充真实资产。
