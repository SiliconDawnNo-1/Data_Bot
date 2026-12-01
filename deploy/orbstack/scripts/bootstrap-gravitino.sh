#!/usr/bin/env bash
# CambriX — 初始化 Gravitino metalake 与 catalog（幂等，可重复执行）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck disable=SC1091
[[ -f "${STACK_DIR}/.env" ]] && source "${STACK_DIR}/.env"

API="http://127.0.0.1:8090/api"
METALAKE="local_dev_metalake"
PG_USER="${POSTGRES_USER:-databot}"
MYSQL_USER="${MYSQL_USER:-databot}"
MYSQL_PASSWORD="${MYSQL_PASSWORD:-databot_local_mysql}"
MYSQL_DATABASE="${MYSQL_DATABASE:-databot_oltp}"
DORIS_PASSWORD="${DORIS_ROOT_PASSWORD:-}"

log() { printf '[bootstrap] %s\n' "$*"; }

wait_gravitino() {
  for _ in $(seq 1 60); do
    if curl -fsS -m 3 "${API}/version" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "[bootstrap] Gravitino API 未就绪: ${API}" >&2
  return 1
}

create_metalake() {
  local body
  body=$(python3 - <<'PY'
import json
print(json.dumps({
    "name": "local_dev_metalake",
    "comment": "Data_Bot v1 local development metalake",
    "properties": {}
}, ensure_ascii=False))
PY
)
  curl -fsS -m 15 -X POST "${API}/metalakes" \
    -H 'Content-Type: application/json' --data-binary "${body}" >/dev/null
  log "metalake ${METALAKE} created"
}

create_catalog() {
  local name="$1" provider="$2" url="$3" user="$4" password="$5" comment="$6"
  local body
  body=$(python3 - "$name" "$provider" "$url" "$user" "$password" "$comment" <<'PY'
import json, sys
name, provider, url, user, password, comment = sys.argv[1:7]
print(json.dumps({
    "name": name,
    "type": "RELATIONAL",
    "provider": provider,
    "comment": comment,
    "properties": {
        "jdbc-url": url,
        "jdbc-user": user,
        "jdbc-password": password,
        "jdbc-driver": "com.mysql.cj.jdbc.Driver",
    },
}, ensure_ascii=False))
PY
)
  curl -fsS -m 30 -X POST "${API}/metalakes/${METALAKE}/catalogs" \
    -H 'Content-Type: application/json' --data-binary "${body}" >/dev/null
  log "catalog ${name} created"
}

wait_gravitino

code=$(curl -s -o /dev/null -w '%{http_code}' -m 10 "${API}/metalakes/${METALAKE}")
case "${code}" in
  200) log "metalake ${METALAKE} already exists" ;;
  404) create_metalake ;;
  *) echo "[bootstrap] 查询 metalake 失败 HTTP ${code}" >&2; exit 1 ;;
esac

ensure_catalog() {
  local name="$1" provider="$2" url="$3" user="$4" password="$5" comment="$6"
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' -m 10 "${API}/metalakes/${METALAKE}/catalogs/${name}")
  case "${code}" in
    200) log "catalog ${name} already exists" ;;
    404) create_catalog "${name}" "${provider}" "${url}" "${user}" "${password}" "${comment}" ;;
    *) echo "[bootstrap] 查询 catalog ${name} 失败 HTTP ${code}" >&2; exit 1 ;;
  esac
}

ensure_catalog "mysql_oltp" "jdbc-mysql" \
  "jdbc:mysql://mysql-oltp:3306/${MYSQL_DATABASE}" \
  "${MYSQL_USER}" "${MYSQL_PASSWORD}" \
  "OLTP source: contracts/tickets/budget/merchants"

ensure_catalog "doris_olap" "jdbc-doris" \
  "jdbc:mysql://doris:9030/" "root" "${DORIS_PASSWORD}" \
  "OLAP engine: dim/dwd/dws/ads"

log "done. catalogs:"
curl -fsS -m 10 "${API}/metalakes/${METALAKE}/catalogs"
echo
