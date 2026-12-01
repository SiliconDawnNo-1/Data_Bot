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
echo "-- pinned images"
check "postgres-control = pgvector 0.8.7 / PG 18" "docker inspect -f '{{.Config.Image}}' cambrix-postgres | grep -q '0.8.7-pg18'"
check "redis-cache = redis 8.12" "docker inspect -f '{{.Config.Image}}' cambrix-redis | grep -q 'redis:8.12'"
check "mysql-oltp = mysql 8.4 LTS" "docker inspect -f '{{.Config.Image}}' cambrix-mysql | grep -q 'mysql:8.4'"
check "doris = 4.1.5 all-in-one" "docker inspect -f '{{.Config.Image}}' cambrix-doris | grep -q 'all-in-one-4.1.5'"
check "gravitino = 1.3.1" "docker inspect -f '{{.Config.Image}}' cambrix-gravitino | grep -q 'gravitino:1.3.1'"
echo "-- containers"
for svc in postgres-control redis-cache mysql-oltp doris gravitino-server; do
  check "${svc} running" "docker compose -f docker-compose.cambrix.yml ps --status running --services | grep -qx '${svc}'"
done

echo "-- PostgreSQL 18 (control plane + pgvector)"
check "pg_isready" "docker exec cambrix-postgres pg_isready -U '${PG_USER}' -d '${PG_DB}' -q"
check "server major = 18" "docker exec cambrix-postgres psql -U '${PG_USER}' -d '${PG_DB}' -tAc 'show server_version' | grep -q '^18\\.'"
tables=$(docker exec cambrix-postgres psql -U "${PG_USER}" -d "${PG_DB}" -tAc \
  "select count(*) from information_schema.tables where table_schema='data_agent_meta';" 2>/dev/null | tr -d ' ')
if [[ "${tables:-0}" -ge 32 ]]; then ok "data_agent_meta tables=${tables} (>=32)"; else bad "data_agent_meta tables=${tables:-0} (<32)"; fi
check "pgvector extension" "docker exec cambrix-postgres psql -U '${PG_USER}' -d '${PG_DB}' -tAc \"select 1 from pg_extension where extname='vector'\" | grep -qx 1"
g_tables=$(docker exec cambrix-postgres psql -U "${PG_USER}" -d gravitino -tAc \
  "select count(*) from information_schema.tables where table_schema='public';" 2>/dev/null | tr -d ' ')
if [[ "${g_tables:-0}" -ge 35 ]]; then ok "gravitino schema tables=${g_tables} (>=35)"; else bad "gravitino schema tables=${g_tables:-0} (<35)"; fi

echo "-- Redis 8.12"
check "PING" "[[ \"\$(docker exec cambrix-redis redis-cli ping | tr -d '\r')\" == PONG ]]"
check "RediSearch module" "docker exec cambrix-redis redis-cli MODULE LIST | grep -qx search"
check "server major = 8.12" "docker exec cambrix-redis redis-cli INFO server | grep -q 'redis_version:8\\.12\\.'"

echo "-- MySQL 8.4 LTS"
check "SELECT 1" "docker exec -e MYSQL_PWD='${MYSQL_PASSWORD}' cambrix-mysql mysql -u'${MYSQL_USER}' -Nse 'select 1' | grep -qx 1"
check "server major = 8.4" "docker exec -e MYSQL_PWD='${MYSQL_PASSWORD}' cambrix-mysql mysql -u'${MYSQL_USER}' -Nse 'select version()' | grep -q '^8\\.4\\.'"

echo "-- Apache Doris 4.1.5"
check "FE query port" "docker exec cambrix-doris mysql -h127.0.0.1 -P9030 -uroot -Nse 'select 1' | grep -qx 1" 30
check "BE alive" "docker exec cambrix-doris mysql -h127.0.0.1 -P9030 -uroot -Nse 'show backends' | grep -qE '[[:space:]]true[[:space:]]'" 45

echo "-- Gravitino 1.3.1"
check "REST /api/version" "curl -fsS -m 5 http://127.0.0.1:8090/api/version"
check "REST reports 1.3.1" "curl -fsS -m 5 http://127.0.0.1:8090/api/version | grep -q '1\\.3\\.1'"
cat_json=$(curl -fsS -m 5 "http://127.0.0.1:8090/api/metalakes/local_dev_metalake/catalogs" 2>/dev/null || true)
if grep -q 'mysql_oltp' <<<"${cat_json}" && grep -q 'doris_olap' <<<"${cat_json}"; then
  ok "metalake catalogs (mysql_oltp + doris_olap)"
else
  bad "metalake catalogs missing (run scripts/bootstrap-gravitino.sh)"
fi

echo "-- optional databot-engine (profile: engine)"
if docker compose -f docker-compose.cambrix.yml ps --status running --services 2>/dev/null | grep -qx 'databot-engine'; then
  check "engine container running" "docker inspect -f '{{.State.Running}}' cambrix-engine | grep -qx true"
  check "engine /healthz" "curl -fsS -m 5 http://127.0.0.1:8000/healthz | grep -q '\"ok\"'"
  check "engine workbench /console/" "curl -fsS -m 5 http://127.0.0.1:8000/console/ | grep -q 'Data_Bot'"
else
  echo "  ℹ️  databot-engine 未启动（可选：docker compose --profile engine up -d --build）"
fi

echo "-- resource snapshot"
docker stats --no-stream --format '  {{.Name}}  {{.MemUsage}}  cpu={{.CPUPerc}}'

echo
printf 'RESULT: %d passed, %d failed\n' "${pass}" "${fail}"
[[ "${fail}" -eq 0 ]]
