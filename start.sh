#!/usr/bin/env bash
# 备考 AI 笔记 · Linux/macOS 本地启动（开发/试用）
set -euo pipefail
cd "$(dirname "$0")"

PY=python3
if [ -x ".venv/bin/python" ]; then PY=".venv/bin/python"; fi

if ! "$PY" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  echo "首次运行：安装依赖..."
  "$PY" -m pip install -r backend/requirements.txt
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "  本机访问:   http://localhost:8000"
[ -n "${IP:-}" ] && echo "  局域网访问: http://$IP:8000"
echo "  Ctrl+C 停止服务"
echo
exec "$PY" -m backend.app.main
