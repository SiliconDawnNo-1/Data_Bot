# CambriX — Data_Bot v1 本地端到端栈（OrbStack）

这是 Data_Bot v1 的**唯一本地组件栈**，Compose 项目名 `cambrix`。设计范围保持宽泛可扩展，但本版只拉起端到端需要的 5 个组件；其余引擎/组件不下载、不开发。

## 1. 组件与端口

| 服务 | 镜像 | 宿主端口 | 凭据/连接 | 资源上限 |
| :--- | :--- | :--- | :--- | :--- |
| `postgres-control` | `pgvector/pgvector:pg16` | `127.0.0.1:15432` | `databot` / `databot_local_pg`，库 `databot`、`gravitino` | 0.75 CPU / 512 MB |
| `redis-cache` | `redis/redis-stack-server:7.2.0-v10` | `127.0.0.1:6379` | 无密码 | 0.25 CPU / 256 MB |
| `mysql-oltp` | `mysql:8.0` | `127.0.0.1:13306` | `databot` / `databot_local_mysql`，库 `databot_oltp` | 0.5 CPU / 512 MB |
| `doris` | `apache/doris:3.0.8-all`（原生 arm64） | `9030`(MySQL 协议) / `8030`(FE UI) / `8040`(BE) | `root` / 空密码 | 2 CPU / 3.0 GB |
| `gravitino-server` | `apache/gravitino:1.0.0` | `127.0.0.1:8090` | 无鉴权（本地） | 0.75 CPU / 1 GB |

已初始化的内容：

- PostgreSQL：`data_agent_meta` 下 **35 张表**（`01_ddl` 19 表 + `02_ddl` 13 表 + 默认分区），启用 `vector` / `pg_trgm`；独立 `gravitino` 库含 Gravitino 1.0.0 的 26 张 entity store 表。
- Gravitino：metalake `local_dev_metalake`，catalog `mysql_oltp`（MySQL 源库）与 `doris_olap`（Doris OLAP），已验证可浏览两侧 schema/table。
- Redis Stack：RediSearch / ReJSON / TimeSeries / Bloom 均可用。
- Doris：FE + BE 单节点，BE 已注册且 `Alive=true`，可建表写入聚合；测试用 `replication_num=1`。

## 2. 启动

```bash
cd deploy/orbstack
./scripts/setup.sh        # 一键：生成 .env → 提取 JDBC 驱动 → 起栈 → bootstrap → 验收
```

分步等价命令：

```bash
cd deploy/orbstack
cp .env.example .env          # 首次；.env 已被 git 忽略
docker compose -f docker-compose.cambrix.yml up -d
./scripts/bootstrap-gravitino.sh   # 幂等：metalake + 2 个 catalog
./scripts/verify-stack.sh          # 16 项端到端健康检查（冷启动内部会重试等待）
```

首次启动约 1–2 分钟（Doris FE/BE 冷启最慢）。`verify-stack.sh` 全绿即组件层就绪，可以进入 `services/` 开发。

常用命令：

```bash
docker compose -f docker-compose.cambrix.yml ps
docker compose -f docker-compose.cambrix.yml logs -f doris
docker compose -f docker-compose.cambrix.yml down          # 保留数据卷
docker compose -f docker-compose.cambrix.yml down -v       # 清空数据（慎用）
```

## 3. 访问入口

| 用途 | 地址 |
| :--- | :--- |
| Gravitino REST / Web UI | <http://127.0.0.1:8090> |
| Doris FE Web UI | <http://127.0.0.1:8030> |
| PostgreSQL DSN | `postgresql://databot:databot_local_pg@127.0.0.1:15432/databot` |
| Doris MySQL 协议 | `mysql -h127.0.0.1 -P9030 -uroot` |
| MySQL OLTP | `mysql -h127.0.0.1 -P13306 -udatabot -pdatabot_local_mysql` |
| Redis | `redis-cli -h 127.0.0.1 -p 6379` |

## 4. OrbStack 实机适配（已内置，不要删除）

1. **Doris `vm.max_map_count`**：Doris BE 硬性要求 `>= 2000000`，该参数不是内核 namespace 隔离项，Compose 的 `sysctls` 会直接报错。因此 `doris` 服务使用 `privileged: true`，由 `doris/entrypoint.sh` 在每次启动时执行 `sysctl -w vm.max_map_count=2000000`。仅限本机开发；上生产改用宿主机预置。
2. **Doris swap 检查**：OrbStack VM 默认启用 zram/vdc swap，Doris 启动脚本会直接退出。已设置 `SKIP_CHECK_ULIMIT=true` 跳过该检查（`nofile` 仍由 `ulimits` 保证 65536）。
3. **Doris 内存**：镜像默认 FE `-Xmx8192m`，在 2.5G 容器内会被 OOM。`doris/entrypoint.sh` 幂等压到 `768m`，BE 设 `mem_limit=1300M`、关闭 storage page cache。
4. **Gravitino PG 后端**：启动脚本会重写 `conf/gravitino.conf`，所以元数据后端通过环境变量 `GRAVITINO_ENTITY_STORE_RELATIONAL_*` 注入；PostgreSQL JDBC 驱动从镜像 `catalogs/jdbc-postgresql/libs` 提取到 `gravitino/libs/`（已 git 忽略）。Gravitino 不会自动建表，初始化 SQL 在 `init/gravitino/schema-1.0.0.sql`，由 `init/postgres/30-gravitino-schema.sh` 在首次建卷时执行。
5. **Doris 版本与网络身份**：`3.0.8-all` 是官方 multi-arch 镜像（含 arm64），比 Rosetta 跑 x86 镜像稳定；与架构文档的生产 Doris 3.0 线一致。Compose 网络固定为 `172.28.0.0/16`，Doris 固定 `172.28.0.10`，FE `priority_networks=172.28.0.0/16`——否则容器重建后 IP 漂移会让持久化的 FE 元数据失配，FE 卡在 `UNKNOWN`。**修改该子网后必须同时删除 Doris 两个数据卷重建**。

## 5. 资源纪律

- 全栈实际常驻约 **3.5–4 GB**（Doris ~1.9 GB、Gravitino ~0.3 GB、MySQL ~0.14 GB、PG/Redis <0.05 GB），低于宿主 16 GB 的 1/4。
- 测试数据一律小批量：单域 ≤ 5 万行、全库 ≤ 30 万行；Doris 建表统一 `replication_num=1`。
- 日志已限制 `max-size=10m / max-file=3`；命名卷可 `down -v` 重置。

## 6. 不在本栈内

- `deepseek-harness`（`dsh`）**不安装、不启动**：它是可选的 IM/Web 接入壳（Node 22），v1 的 LLM 调用由 Python 内核直连 API；按架构裁决需先做 3 日 Spike，本版明确不做。
- ClickHouse / Trino / DuckDB 服务、Milvus / Qdrant / ES、Hive Metastore、调度集群等一律不引入；对应能力用 SPI 轻量适配（Redis Hash / PG 邻接表 / PG Cron）。
- 应用本体 `databot-engine`（Python 3.11 + FastAPI + 交互界面，端口 8000）在开发阶段作为第 6 个服务加入。
