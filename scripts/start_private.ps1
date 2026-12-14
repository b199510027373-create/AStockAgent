<#
.SYNOPSIS
  单用户私密版一键启动（密码门 + 会话隔离）。

.DESCRIPTION
  等价于 `python -m astock.serve`，额外做两件事：
  - 检查 .venv 是否存在，缺依赖时给出可复制的安装命令；
  - 启动 8 秒后用默认浏览器打开 http://127.0.0.1:<port>。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start_private.ps1
  powershell -ExecutionPolicy Bypass -File scripts\start_private.ps1 -Port 7870 -NoBrowser
#>
param(
  [int]$Port = 7861,
  [string]$HostName = "127.0.0.1",
  [switch]$NoBrowser,
  [switch]$Share
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
  Write-Host "[错误] 未找到 $python" -ForegroundColor Red
  Write-Host "请先安装依赖：" -ForegroundColor Yellow
  Write-Host "  python -m venv .venv"
  Write-Host "  .venv\Scripts\python.exe -m pip install -r requirements.txt"
  exit 1
}

$env:NO_PROXY = "127.0.0.1,localhost,::1"
$arguments = @("-m", "astock.serve", "--host", $HostName, "--port", "$Port")
if ($Share) { $arguments += "--share" }

if (-not $NoBrowser) {
  $url = "http://${HostName}:$Port"
  Start-Job -ScriptBlock {
    param($target)
    Start-Sleep -Seconds 8
    Start-Process $target
  } -ArgumentList $url | Out-Null
}

Write-Host "单用户私密版启动中：首次运行会在下方打印一次访问密码。" -ForegroundColor Cyan
& $python @arguments
