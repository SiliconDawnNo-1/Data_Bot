# CambriX — Data_Bot v1 本地端到端栈（OrbStack）

这是 Data_Bot v1 的**唯一本地组件栈**，Compose 项目名 `cambrix`。设计范围保持宽泛可扩展，但本版只拉起端到端需要的 5 个组件；其余引擎/组件不下载、不开发。版本矩阵、升级影响与回滚步骤见 [`COMPATIBILITY.md`](COMPATIBILITY.md)。

## 0. 与宿主原生 PostgreSQL / MySQL 的关系

- **本项目的 PostgreSQL 与 MySQL 都在 CambriX 内**（`cambrix-postgres` / `cambrix-mysql`），不依赖宿主安装。
- 宿主 `5432/3306` 上的 `PostgreSQL 16.1`（`/Library/PostgreSQL/16`）与 `MySQL 8.4.11`（`/usr/local/mysql`）是**本仓库之外的历史安装**，供其他项目/日常使用；Data_Bot 代码没有任何 DSN 指向它们。
- CambriX 因此把宿主映射改为 `15432`（PG）/ `13306`（MySQL），容器内仍是标准 `5432/3306`。这与"统一由 OrbStack 管理"并不冲突：CambriX 管的是自己的实例，宿主实例只是端口占用者。
- 若确认宿主实例不再被其他项目使用，可在本项目之外停用（`brew services` / 安装器自带服务）；**不要**把 Data_Bot 的 DSN 指向宿主实例，否则会破坏"本地栈可 `down -v` 重建"的确定性。

## 1. 组件与端口

| 服务 | 镜像 | 宿主端口 | 凭据/连接 | 资源上限 |
| :--- | :--- | :--- | :--- | :--- |
| `postgres-control` | `pgvector/pgvector:0.8.7-pg18`（PG 18.7 + pgvector 0.8.7） | `127.0.0.1:15432` | `databot` / `databot_local_pg`，库 `databot`、`gravitino` | 0.75 CPU / 512 MB |
| `redis-cache` | `redis:8.12.0`（官方 Redis Open Source，内置 RediSearch/JSON/TimeSeries/Bloom） | `127.0.0.1:6379` | 无密码 | 0.25 CPU / 256 MB |
| `mysql-oltp` | `mysql:8.4.13`（LTS） | `127.0.0.1:13306` | `databot` / `databot_local_mysql`，库 `databot_oltp` | 0.5 CPU / 512 MB |
| `doris` | `apache/doris:all-in-one-4.1.5`（原生 arm64） | `9030`(MySQL 协议) / `8030`(FE UI) / `8040`(BE) | `root` / 空密码 | 2 CPU / 3.5 GB |
| `gravitino-server` | `apache/gravitino:1.3.1` | `127.0.0.1:8090` | 无鉴权（本地） | 0.75 CPU / 1 GB |

所有镜像均为**精确补丁版本**，禁止使用 `latest` 或浮动主版本；`verify-stack.sh` 会断言镜像与运行时主版本。

完整宿主访问矩阵、客户端命令、表/键空间索引与安全纪律见
[`docs/database/README.md`](../../docs/database/README.md)。本机可运行
`./scripts/access-info.sh` 查看当前端口与凭据变量（默认隐藏密码，`--show-secrets` 才显示）。

已初始化的内容：

- PostgreSQL：`data_agent_meta` 下 **35 张表**（`01_ddl` 19 表 + `02_ddl` 13 表 + 默认分区），启用 `vector` / `pg_trgm`；独立 `gravitino` 库含 Gravitino 1.3.1 的 **39 张** entity store 表（schema 1.3.0）。
- Gravitino：metalake `local_dev_metalake`，catalog `mysql_oltp`（MySQL 源库）与 `doris_olap`（Doris OLAP），已验证可浏览两侧 schema/table；1.3.x 镜像自带 PostgreSQL/MySQL JDBC 驱动，无需手工提取。
- Redis 8.12：RediSearch / JSON / TimeSeries / Bloom 模块随官方镜像内置可用。
- Doris 4.1.5：FE + BE 单节点，BE 已注册且 `Alive=true`，可建表写入聚合；测试用 `replication_num=1`。

## 2. 启动

```bash
cd deploy/orbstack
./scripts/setup.sh        # 一键：生成 .env → 起栈 → bootstrap → 验收
```

分步等价命令：

```bash
cd deploy/orbstack
cp .env.example .env          # 首次；.env 已被 git 忽略
docker compose -f docker-compose.cambrix.yml up -d --wait
./scripts/bootstrap-gravitino.sh   # 幂等：metalake + 2 个 catalog
./scripts/verify-stack.sh          # 25 项基线健康检查（含版本断言）
```

首次启动约 1–2 分钟（Doris FE/BE 冷启最慢）。`verify-stack.sh` 全绿即组件层就绪，可以进入 `services/` 开发。

### 可选第 6 个服务：`databot-engine` + Web 工作台

```bash
docker compose -f docker-compose.cambrix.yml --profile engine up -d --build
./scripts/verify-stack.sh          # 28 项（5 组件 + engine 健康 /healthz /console/）
open http://127.0.0.1:8000/console/
```

默认不启动，5 组件基线不变。Engine 容器内存上限 512M（实测约 72M），
通过 Compose 网络直连 PG/Redis/MySQL/Doris/Gravitino；LLM 密钥只经 `DATABOT_LLM_API_KEY` 注入。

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
3. **Doris 内存**：Doris 4.x 官方入口支持 `FE_HEAP` / `BE_CONFIG_EXTRA`，Compose 已设为 FE `512m`、BE `mem_limit=2600M` / `soft_mem_limit=2200M`，并关闭 storage page cache、compaction 并发降到 2；容器上限 3.5 GB，给 4.x 灌库峰值留余量。3.x 回滚路径仍由 `doris/entrypoint.sh` 手改 conf（FE 512m / BE 1300M）。
4. **Gravitino PG 后端**：启动脚本会重写 `conf/gravitino.conf`，元数据后端通过环境变量 `GRAVITINO_ENTITY_STORE_RELATIONAL_*` 注入。1.3.x 的 `GRAVITINO_HOME=/opt/gravitino`，镜像自带 `/opt/gravitino/jdbc-drivers/postgresql-42.7.11.jar` 并自动软链到 `libs/`；PG schema 由 `init/gravitino/schema-1.3.0.sql` 在首次建卷时预建。
5. **Doris 版本与网络身份**：`all-in-one-4.1.5` 是官方 multi-arch 镜像（含原生 arm64），4.x 单容器入口自行写入 `priority_networks=127.0.0.1/32`，不再依赖容器 IP。Compose 仍固定网络 `172.28.0.0/16` 与 Doris `172.28.0.10` 以保持容器身份稳定；**不要把 3.0 的 FE 卷直接挂给 4.1**（跨主版本元数据需升级工具），本项目用全新 `-v41` 卷。

## 5. 资源纪律

- 全栈实测常驻约 **2.8–3.4 GB**（Doris ~2.4–2.8 GB、Gravitino ~0.35 GB、MySQL ~0.2 GB、PG/Redis <0.05 GB），低于宿主 16 GB 的 1/4。
- 测试数据一律小批量：单域 ≤ 5 万行、全库 ≤ 30 万行；Doris 建表统一 `replication_num=1`。
- 日志已限制 `max-size=10m / max-file=3`；版本化命名卷（`pg-data-v18` / `mysql-data-84` / `doris-*-v41`）保留旧版本数据用于回滚，确认无需回滚后再手工清理。

## 6. 不在本栈内

- `deepseek-harness`（`dsh`）**不安装、不启动**：它是可选的 IM/Web 接入壳（Node 22），v1 的 LLM 调用由 Python 内核直连 API；按架构裁决需先做 3 日 Spike，本版明确不做。
- ClickHouse / Trino / DuckDB 服务、Milvus / Qdrant / ES、Hive Metastore、调度集群等一律不引入；对应能力用 SPI 轻量适配（Redis Hash / PG 邻接表 / PG Cron）。
- 应用本体 `databot-engine`（Python 3.13 + FastAPI + 交互界面，端口 8000）在开发阶段作为第 6 个服务加入。
