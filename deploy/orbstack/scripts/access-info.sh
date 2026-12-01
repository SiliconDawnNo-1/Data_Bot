#!/usr/bin/env bash
# CambriX 数据访问矩阵（终端可视化）
#
# 真源：
#   - 端口/服务名：deploy/orbstack/docker-compose.cambrix.yml
#   - 本地凭据：deploy/orbstack/.env（git 忽略）
# 用法：
#   ./scripts/access-info.sh                 # 隐藏密码
#   ./scripts/access-info.sh --show-secrets  # 显示本地密码（仅限本机排查）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORBSTACK_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE="$ORBSTACK_DIR/docker-compose.cambrix.yml"
ENV_FILE="$ORBSTACK_DIR/.env"

SHOW_SECRETS=0
if [[ "${1:-}" == "--show-secrets" ]]; then
  SHOW_SECRETS=1
fi

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
  ENV_NOTE="loaded $ENV_FILE"
else
  ENV_NOTE="no .env, using compose defaults"
fi

POSTGRES_USER="${POSTGRES_USER:-databot}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-databot_local_pg}"
POSTGRES_DB="${POSTGRES_DB:-databot}"
MYSQL_USER="${MYSQL_USER:-databot}"
MYSQL_PASSWORD="${MYSQL_PASSWORD:-databot_local_mysql}"
MYSQL_DATABASE="${MYSQL_DATABASE:-databot_oltp}"

mask() {
  local value="$1"
  if [[ -z "$value" ]]; then
    printf '(empty)'
  elif (( SHOW_SECRETS )); then
    printf '%s' "$value"
  else
    printf '******'
  fi
}

host_port() {
  local service="$1"
  local container_port="$2"
  local fallback="$3"
  local profile_args=""
  if [[ "$service" == "databot-engine" ]]; then
    profile_args="--profile engine"
  fi
  local value=""
  if command -v docker >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    value="$(docker compose -f "$COMPOSE" $profile_args port "$service" "$container_port" 2>/dev/null | head -n1 || true)"
  fi
  printf '%s' "${value:-$fallback}"
}

printf 'CambriX access matrix (%s)\n' "$ENV_NOTE"
printf 'Compose: %s\n\n' "$COMPOSE"

printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'SERVICE' 'HOST ENDPOINT' 'DATABASE / NAMESPACE' 'USER' 'PASSWORD' 'CLIENT'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'postgres-control' "$(host_port postgres-control 5432 '127.0.0.1:15432')" \
  "$POSTGRES_DB / data_agent_meta" "$POSTGRES_USER" "$(mask "$POSTGRES_PASSWORD")" 'psql'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'redis-cache' "$(host_port redis-cache 6379 '127.0.0.1:6379')" 'db0' '-' '-' 'redis-cli'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'doris (mysql)' "$(host_port doris 9030 '127.0.0.1:9030')" 'dim / dwd / dws / ads' 'root' '(empty)' 'mysql'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'mysql-oltp' "$(host_port mysql-oltp 3306 '127.0.0.1:13306')" "$MYSQL_DATABASE" "$MYSQL_USER" "$(mask "$MYSQL_PASSWORD")" 'mysql'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'gravitino-server' "$(host_port gravitino-server 8090 '127.0.0.1:8090')" 'local_dev_metalake' '-' '-' 'browser/curl'
printf '%-20s %-24s %-30s %-10s %-12s %s\n' \
  'databot-engine' "$(host_port databot-engine 8000 '127.0.0.1:8000')" '/console /docs /healthz' 'dev:<user>' '-' 'browser/curl'

printf '\nWeb UI\n'
printf '  Doris FE      http://%s\n' "$(host_port doris 8030 '127.0.0.1:8030')"
printf '  Gravitino     http://%s\n' "$(host_port gravitino-server 8090 '127.0.0.1:8090')"
printf '  Engine        http://%s/console/\n' "$(host_port databot-engine 8000 '127.0.0.1:8000')"

printf '\nContainer-internal endpoints (prefer these inside Compose)\n'
printf '  postgres-control:5432  redis-cache:6379  doris:9030  mysql-oltp:3306  gravitino-server:8090  databot-engine:8000\n'

printf '\nCredential variables\n'
printf '  POSTGRES_USER=%s  POSTGRES_PASSWORD=%s  POSTGRES_DB=%s\n' \
  "$POSTGRES_USER" "$(mask "$POSTGRES_PASSWORD")" "$POSTGRES_DB"
printf '  MYSQL_USER=%s     MYSQL_PASSWORD=%s     MYSQL_DATABASE=%s\n' \
  "$MYSQL_USER" "$(mask "$MYSQL_PASSWORD")" "$MYSQL_DATABASE"

if (( ! SHOW_SECRETS )); then
  printf '\nPasswords hidden. Use --show-secrets only on this local machine.\n'
fi
