$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:ASTOCK_ADVISOR_DEMO = "1"
$env:ASTOCK_AUTO_RECOMMEND = "0"

Write-Host "Starting AStockAgent demo (示例家族 / 虚构资产) on http://127.0.0.1:7861"
& "$root\.venv\Scripts\python.exe" app.py
