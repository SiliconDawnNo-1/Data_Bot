#!/usr/bin/env bash
# CambriX — 一键拉起本地端到端组件栈（幂等，可重复执行）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${STACK_DIR}"

echo "[setup] 1/3 检查 .env"
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "[setup]     已从 .env.example 生成 .env（本地开发默认凭据）"
fi

echo "[setup] 2/3 启动 Compose 栈"
docker compose -f docker-compose.cambrix.yml up -d

echo "[setup] 3/3 初始化 Gravitino 并验收"
"${SCRIPT_DIR}/bootstrap-gravitino.sh"
"${SCRIPT_DIR}/verify-stack.sh"
