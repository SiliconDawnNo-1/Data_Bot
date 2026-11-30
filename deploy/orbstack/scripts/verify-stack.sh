#!/usr/bin/env bash
# CambriX — 本地栈端到端健康检查（只读，不修改业务数据）
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${STACK_DIR}"
# shellcheck disable=SC1091
[[ -f .env ]] && source .env

PG_USER="${POSTGRES_USER:-databot}"
PG_DB="${POSTGRES_DB:-databot}"
MYSQL_USER="${MYSQL_USER:-databot}"
MYSQL_PASSWORD="${MYSQL_PASSWORD:-databot_local_mysql}"

pass=0
fail=0
ok()   { printf '  ✅ %s\n' "$*"; pass=$((pass + 1)); }
bad()  { printf '  ❌ %s\n' "$*"; fail=$((fail + 1)); }
# check <描述> <命令> [重试次数]：冷启动时允许等待，最多 retries*2 秒
check(){
  local desc="$1" cmd="$2" retries="${3:-15}" i
  for ((i = 0; i < retries; i++)); do
    if eval "${cmd}" >/dev/null 2>&1; then ok "${desc}"; return 0; fi
    sleep 2
  done
  bad "${desc}"
  return 1
}

echo "== CambriX stack =="
echo "-- containers"
for svc in postgres-control redis-cache mysql-oltp doris gravitino-server; do
  check "${svc} running" "docker compose -f docker-compose.cambrix.yml ps --status running --services | grep -qx '${svc}'"
done

echo "-- PostgreSQL (control plane + pgvector)"
check "pg_isready" "docker exec cambrix-postgres pg_isready -U '${PG_USER}' -d '${PG_DB}' -q"
tables=$(docker exec cambrix-postgres psql -U "${PG_USER}" -d "${PG_DB}" -tAc \
  "select count(*) from information_schema.tables where table_schema='data_agent_meta';" 2>/dev/null | tr -d ' ')
if [[ "${tables:-0}" -ge 32 ]]; then ok "data_agent_meta tables=${tables} (>=32)"; else bad "data_agent_meta tables=${tables:-0} (<32)"; fi
check "pgvector extension" "docker exec cambrix-postgres psql -U '${PG_USER}' -d '${PG_DB}' -tAc \"select 1 from pg_extension where extname='vector'\" | grep -qx 1"
g_tables=$(docker exec cambrix-postgres psql -U "${PG_USER}" -d gravitino -tAc \
  "select count(*) from information_schema.tables where table_schema='public';" 2>/dev/null | tr -d ' ')
if [[ "${g_tables:-0}" -ge 20 ]]; then ok "gravitino schema tables=${g_tables} (>=20)"; else bad "gravitino schema tables=${g_tables:-0} (<20)"; fi

echo "-- Redis Stack"
check "PING" "[[ \"\$(docker exec cambrix-redis redis-cli ping | tr -d '\r')\" == PONG ]]"
check "RediSearch module" "docker exec cambrix-redis redis-cli MODULE LIST | grep -qx search"

echo "-- MySQL OLTP"
check "SELECT 1" "docker exec -e MYSQL_PWD='${MYSQL_PASSWORD}' cambrix-mysql mysql -u'${MYSQL_USER}' -Nse 'select 1' | grep -qx 1"

echo "-- Apache Doris 3.0.8"
check "FE query port" "docker exec cambrix-doris mysql -h127.0.0.1 -P9030 -uroot -Nse 'select 1' | grep -qx 1" 30
check "BE alive" "docker exec cambrix-doris mysql -h127.0.0.1 -P9030 -uroot -Nse 'show backends' | grep -qE '[[:space:]]true[[:space:]]'" 45

echo "-- Gravitino 1.0.0"
check "REST /api/version" "curl -fsS -m 5 http://127.0.0.1:8090/api/version"
cat_json=$(curl -fsS -m 5 "http://127.0.0.1:8090/api/metalakes/local_dev_metalake/catalogs" 2>/dev/null || true)
if grep -q 'mysql_oltp' <<<"${cat_json}" && grep -q 'doris_olap' <<<"${cat_json}"; then
  ok "metalake catalogs (mysql_oltp + doris_olap)"
else
  bad "metalake catalogs missing (run scripts/bootstrap-gravitino.sh)"
fi

echo "-- resource snapshot"
docker stats --no-stream --format '  {{.Name}}  {{.MemUsage}}  cpu={{.CPUPerc}}'

echo
printf 'RESULT: %d passed, %d failed\n' "${pass}" "${fail}"
[[ "${fail}" -eq 0 ]]
