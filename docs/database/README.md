# CambriX 数据访问矩阵（本地唯一人读入口）

> 用途：忘记 IP、端口、库名、账号或客户端命令时先看这一页。
> 真源：端口/镜像/资源以 `deploy/orbstack/docker-compose.cambrix.yml` 为准；凭据以
> `deploy/orbstack/.env`（本地真实值，git 忽略）与 `.env.example`（变量名与本地默认值）为准；
> 引擎进程默认连接见 `services/core/runtime_settings.py`。
> 本页只做索引与命令示例，不复制业务阈值，也不保存生产凭据。

## 1. 宿主访问矩阵

所有宿主端口只绑定 `127.0.0.1`，仅本机可访问。

| 服务 | 宿主地址 | 容器内地址 | 库 / 命名空间 | 账号 | 密码变量（本地默认） | 客户端 / UI |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| PostgreSQL 控制面 | `127.0.0.1:15432` | `postgres-control:5432` | `databot`，schema `data_agent_meta`；另有 `gravitino` 库 | `databot` | `POSTGRES_PASSWORD`（`databot_local_pg`） | `psql`、DBeaver、DataGrip |
| Redis | `127.0.0.1:6379` | `redis-cache:6379` | DB `0` | 无 | 无 | `redis-cli`、RedisInsight |
| Apache Doris | `127.0.0.1:9030`（MySQL 协议） | `doris:9030` | `dim` / `dwd` / `dws` / `ads` | `root` | 空字符串（本地） | `mysql` 客户端、DBeaver；FE UI `:8030`，BE UI `:8040` |
| MySQL OLTP 源库 | `127.0.0.1:13306` | `mysql-oltp:3306` | `databot_oltp` | `databot` | `MYSQL_PASSWORD`（`databot_local_mysql`） | `mysql` 客户端、DBeaver |
| Apache Gravitino | `127.0.0.1:8090` | `gravitino-server:8090` | metalake `local_dev_metalake` | 本地无鉴权 | 无 | 浏览器、REST `curl` |
| databot-engine | `127.0.0.1:8000` | `databot-engine:8000` | 无状态 API | 本地 `Bearer dev:<user_id>` | 无 | `/console/`、`/docs`、`/healthz` |

> `POSTGRES_USER`、`POSTGRES_DB`、`MYSQL_USER`、`MYSQL_DATABASE` 也可在 `.env` 覆盖；
> 上表括号内是 `.env.example` 的本地默认值。生产必须全部覆盖，且不得使用这些默认值。

## 2. 客户端连接示例

```bash
# PostgreSQL 控制面（推荐先只读查询）
psql "postgresql://databot:databot_local_pg@127.0.0.1:15432/databot"
docker exec -it cambrix-postgres psql -U databot -d databot

# Redis
redis-cli -h 127.0.0.1 -p 6379
docker exec -it cambrix-redis redis-cli

# MySQL OLTP
mysql -h127.0.0.1 -P13306 -udatabot -pdatabot_local_mysql databot_oltp
docker exec -it cambrix-mysql mysql -udatabot -pdatabot_local_mysql databot_oltp

# Doris（MySQL 协议）
mysql -h127.0.0.1 -P9030 -uroot
docker exec -it cambrix-doris mysql -uroot -h127.0.0.1 -P9030

# Gravitino
curl -s http://127.0.0.1:8090/api/version
curl -s http://127.0.0.1:8090/api/metalakes/local_dev_metalake/catalogs

# Engine
open http://127.0.0.1:8000/console/
open http://127.0.0.1:8000/docs
curl -s http://127.0.0.1:8000/healthz
```

在容器内排查时优先用 `docker exec`，不依赖宿主端口和客户端安装。

## 3. 表与键空间索引

### PostgreSQL `data_agent_meta`

- 执行账本：`harness_query_execution`（按天分区，包含 `trace_id`、五步 DSL、Gate 结果、
  `execution_latency_ms`、`routed_lane`、`degradations_json`、`lineage_receipt_json`）。
- 身份与权限：`sys_user_context`、`sys_domain_namespace`、组织闭包与 RLS/CLS 策略表。
- 运行状态：`meta_dataset_partition_watermark`、`meta_metric_sanity_baseline`、配额账本。
- 反馈与治理：`ux_query_feedback`、纠偏规则/审批/审计、KPI 订阅与快照表。
- DDL 真源：`schemas/sql_ddl/01_data_agent_control_plane_ddl.sql`、
  `schemas/sql_ddl/02_data_agent_enhancements_ddl.sql`。

### Apache Doris

- `dim`：客户 SCD2、商户行业权重、活跃商户骨架等。
- `dwd` / `dws` / `ads`：销售、商业化、财务、库存、商户健康度与 KPI 快照。
- 物理建表与种子数据：`databot_seed/ddl.py`、`databot_seed/generator.py`、`databot_seed/loaders.py`。
- 快速盘点：

```sql
SHOW DATABASES;
SHOW TABLES FROM dws;
SELECT * FROM ads.ads_user_kpi_snapshot_d ORDER BY biz_date DESC LIMIT 20;
```

### MySQL `databot_oltp`

- 合同、回款、工单、预算、商户等 OLTP 点查表，供 Gravitino 纳管。
- 种子数据：`databot_seed/`；只应做点查，不要在这里跑分析聚合。

### Redis

- `databot:l0:*`：三键合一语义缓存。
- `databot:sf:refcount:*`：SingleFlight 引用计数。
- `databot:bb:*`：会话黑板书。
- `databot:slots:*`：用户并发槽。
- `databot:events:query_executed`：Redis Streams 领域事件。

### Gravitino

- metalake：`local_dev_metalake`。
- catalog：`mysql_oltp`（MySQL 源库）、`doris_olap`（Doris OLAP）。
- 只做元数据浏览与 Tag/Policy，不在在线查询热路径。

## 4. 安全与变更纪律

- 本地默认密码只用于本机开发；`.env` 已被 git 忽略，禁止提交真实密码。
- 查看数据优先 `SELECT`；不要手工改 `harness_query_execution`、`sys_user_context`、
  `meta_dataset_partition_watermark` 等控制面状态。
- 生产必须覆盖全部默认凭据，并通过 IAM、VPC、只读账号和最小权限访问。
- 新增或修改服务时，按顺序更新：`docker-compose.cambrix.yml` → `.env.example` →
  `services/core/runtime_settings.py` → 本页 → `scripts/access-info.sh`（如新增端口）。
- 当前端口与凭据变量可用 `deploy/orbstack/scripts/access-info.sh` 实时打印；默认隐藏密码，
  `--show-secrets` 才显示本地值。
