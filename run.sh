#!/usr/bin/env bash
# 一键启动 Web 体验台（自动创建 venv + 安装依赖 + 启动服务）
# 用法：在本目录执行  bash run.sh
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "==> 创建虚拟环境 .venv"
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "==> 安装依赖（首次较慢）"
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt

echo "==> 启动服务，浏览器打开 http://127.0.0.1:8000  （Ctrl+C 停止）"
python server.py
