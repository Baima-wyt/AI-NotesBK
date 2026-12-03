@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 备考 AI 笔记 · 本地服务

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

%PY% --version >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Python，请先安装 Python 3.11+ 并加入 PATH。
  pause
  exit /b 1
)

%PY% -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo 首次运行：正在安装依赖...
  %PY% -m pip install -r backend\requirements.txt
  if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络或 Python 环境。
    pause
    exit /b 1
  )
)

echo.
echo   本机访问:   http://localhost:8000
echo   局域网访问: http://你的电脑IP:8000  ^(手机连同一 WiFi^)
echo   关闭窗口或按 Ctrl+C 停止服务
echo.

%PY% -m backend.app.main
pause
