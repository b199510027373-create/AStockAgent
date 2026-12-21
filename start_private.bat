@echo off
chcp 65001 >nul
cd /d "%~dp0"
set NO_PROXY=127.0.0.1,localhost,::1
if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到 .venv。请先安装依赖：
  echo   python -m venv .venv
  echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)
echo 单用户私密版启动中：首次运行会自动生成访问密码，并在本窗口打印一次。
echo 端口默认 7861，被占用时自动顺延；按 Ctrl+C 停止。
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 8; Start-Process 'http://127.0.0.1:7861'"
.venv\Scripts\python.exe -m astock.serve %*
pause
