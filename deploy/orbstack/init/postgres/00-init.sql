-- CambriX / Data_Bot v1 控制面初始化
-- 仅在 postgres 数据卷为空时执行（docker-entrypoint-initdb.d 语义）
-- 业务 DDL 由 ../../schemas/sql_ddl/*.sql 以只读挂载方式在后续顺序执行。

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Apache Gravitino 1.3 entity store 后端库（schema 由 30-gravitino-schema.sh 预建）
CREATE DATABASE gravitino;
COMMENT ON DATABASE gravitino IS 'Apache Gravitino entity store backend';
