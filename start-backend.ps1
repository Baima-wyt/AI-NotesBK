# 备考 AI 笔记 · Windows 一键启动
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }

& $py --version *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "[错误] 未找到 Python，请先安装 Python 3.11+ 并加入 PATH。" -ForegroundColor Red
  exit 1
}

& $py -c "import fastapi, uvicorn" *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "首次运行：正在安装依赖..." -ForegroundColor Yellow
  & $py -m pip install -r backend/requirements.txt
  if ($LASTEXITCODE -ne 0) { throw "依赖安装失败" }
}

$ip = $null
try {
  $ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
    Select-Object -First 1).IPAddress
} catch { }

Write-Host ""
Write-Host "  本机访问:   http://localhost:8000" -ForegroundColor Green
if ($ip) { Write-Host "  局域网访问: http://${ip}:8000  (手机连同一 WiFi)" -ForegroundColor Green }
Write-Host "  关闭窗口或按 Ctrl+C 停止服务" -ForegroundColor DarkGray
Write-Host ""

& $py -m backend.app.main
