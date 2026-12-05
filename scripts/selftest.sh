#!/usr/bin/env bash
# 本地自测编排：
#   1) 安装/复用依赖，运行 pytest（单元 + FastAPI 集成）
#   2) 启动 uvicorn，运行 scripts/e2e_check.py（三组 /docs 同款动作）
#
# 若服务已经在运行（例如 docker compose up 后），直接：
#   BASE_URL=http://localhost:8000 bash scripts/selftest.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -n "${BASE_URL:-}" ]; then
  echo "[selftest] 对已运行服务 $BASE_URL 执行 HTTP 端到端自检"
  exec python3 scripts/e2e_check.py
fi

PY="${PYTHON:-${PY:-python3}}"
if ! "$PY" -c "import fastapi, httpx, pytest" >/dev/null 2>&1; then
  echo "[selftest] 当前 Python 缺少依赖，创建 .venv 并安装 requirements-dev.txt ..."
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv --python 3.11
    uv pip install --python .venv/bin/python -r requirements-dev.txt
    PY=".venv/bin/python"
  else
    "$PY" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements-dev.txt
    PY=".venv/bin/python"
  fi
fi

echo "[selftest] == pytest =="
"$PY" -m pytest tests -q

echo "[selftest] == 启动 uvicorn (127.0.0.1:8000) =="
"$PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 \
  >/tmp/prop-workshop-uvicorn.log 2>&1 &
SRV_PID=$!
trap 'kill "$SRV_PID" 2>/dev/null || true' EXIT

for _ in $(seq 1 40); do
  if "$PY" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "[selftest] == HTTP e2e（54 项断言）=="
"$PY" scripts/e2e_check.py

echo "[selftest] == 停派修复 /docs 同款演示（开单即停 + 中途停派收尾，31 项）=="
"$PY" scripts/demo_halt_flows.py
