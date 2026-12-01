#!/bin/bash
# 在独立 gravitino 库中初始化 Apache Gravitino 1.3.1 entity store（PG 后端，schema 1.3.0）
set -euo pipefail
psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname gravitino \
  -f /docker-entrypoint-initdb.d/gravitino/schema-1.3.0.sql
