#!/bin/bash
# 在独立 gravitino 库中初始化 Apache Gravitino 1.0.0 entity store（PG 后端）
set -euo pipefail
psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname gravitino \
  -f /docker-entrypoint-initdb.d/gravitino/schema-1.0.0.sql
