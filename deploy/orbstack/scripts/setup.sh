#!/usr/bin/env bash
# CambriX — 一键拉起本地端到端组件栈（幂等，可重复执行）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${STACK_DIR}"

GRAVITINO_IMAGE="apache/gravitino:1.0.0"
PG_JDBC_JAR="gravitino/libs/postgresql-42.7.0.jar"

echo "[setup] 1/4 检查 .env"
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "[setup]     已从 .env.example 生成 .env（本地开发默认凭据）"
fi

echo "[setup] 2/4 检查 Gravitino PostgreSQL JDBC 驱动"
if [[ ! -f "${PG_JDBC_JAR}" ]]; then
  docker image inspect "${GRAVITINO_IMAGE}" >/dev/null 2>&1 || docker pull "${GRAVITINO_IMAGE}"
  cid=$(docker create "${GRAVITINO_IMAGE}")
  # shellcheck disable=SC2064
  trap "docker rm -f '${cid}' >/dev/null 2>&1 || true" EXIT
  docker cp "${cid}:/root/gravitino/catalogs/jdbc-postgresql/libs/postgresql-42.7.0.jar" "${PG_JDBC_JAR}"
  docker rm -f "${cid}" >/dev/null
  trap - EXIT
  echo "[setup]     已提取 ${PG_JDBC_JAR}"
else
  echo "[setup]     ${PG_JDBC_JAR} 已存在"
fi

echo "[setup] 3/4 启动 Compose 栈"
docker compose -f docker-compose.cambrix.yml up -d

echo "[setup] 4/4 初始化 Gravitino 并验收"
"${SCRIPT_DIR}/bootstrap-gravitino.sh"
"${SCRIPT_DIR}/verify-stack.sh"
