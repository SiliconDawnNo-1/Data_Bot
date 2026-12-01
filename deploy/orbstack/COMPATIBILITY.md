# CambriX 组件兼容性与升级手册

> 真源：`docker-compose.cambrix.yml`（启动）+ 本文件（版本矩阵 / 升级 / 回滚）。
> 架构决策：`docs/adr/ADR-0004-component-baseline-upgrade-2026-12.md`。
> 最后更新：2026-12-01。

## 1. 版本矩阵（精确 pin）

| 服务 | 镜像 | 运行时版本 | 数据卷 | 关键兼容点 |
| :--- | :--- | :--- | :--- | :--- |
| `postgres-control` | `pgvector/pgvector:0.8.7-pg18` | PostgreSQL 18.7 + pgvector 0.8.7 | `cambrix_pg-data-v18` | 控制面 DDL、Gravitino entity store；`PGDATA=/var/lib/postgresql/data/pgdata` |
| `redis-cache` | `redis:8.12.0` | Redis 8.12.0（内置 search/json/timeseries/bf） | `cambrix_redis-data-v8` | 应用只用 KV/INCR/Pipeline；`MODULE LIST` 仍含 `search` |
| `mysql-oltp` | `mysql:8.4.13` | MySQL 8.4.13 LTS | `cambrix_mysql-data-84` | 默认 `caching_sha2_password`；`aiomysql>=0.3` + `cryptography` |
| `doris` | `apache/doris:all-in-one-4.1.5` | Apache Doris 4.1.5（FE + BE） | `cambrix_doris-fe-meta-v41` / `cambrix_doris-be-storage-v41` | 4.x 入口 `/opt/doris-ci/entrypoint.sh`；`FE_HEAP` / `BE_CONFIG_EXTRA` |
| `gravitino-server` | `apache/gravitino:1.3.1` | Gravitino 1.3.1（JDK 17） | 无（元数据在 PG `gravitino` 库） | `GRAVITINO_HOME=/opt/gravitino`；schema 1.3.0；镜像自带 JDBC 驱动 |
| 应用运行时 | — | Python 3.13 | — | `requires-python >=3.13`；`uv sync --python 3.13` |

## 2. 与宿主原生实例的边界

- Data_Bot 的 PG / MySQL **都在 CambriX 容器内**，DSN 指向 `127.0.0.1:15432` / `127.0.0.1:13306`。
- 宿主 `5432/3306` 的 PostgreSQL 16.1 与 MySQL 8.4.11 是本仓库之外的历史安装，仅造成端口占用；不要把它们接入 Data_Bot。
- 若宿主实例不再使用，可在项目外停用；这不会影响 CambriX。

## 3. 本次升级的破坏性变更

| 变更 | 影响 | 处理 |
| :--- | :--- | :--- |
| PG 16 → 18 | 旧数据目录不能直接挂载 | 使用新卷 `pg-data-v18`，重新执行 init SQL / 灌种 |
| MySQL 8.0 → 8.4 | 默认认证插件、部分旧参数语义变化 | 新卷 `mysql-data-84`；连接端使用 `cryptography` |
| Redis Stack 7.2 → Redis 8.12 | 镜像与命令从 `redis-stack-server` 改为 `redis-server` | Compose 已改；模块仍内置 |
| Doris 3.0.8 → 4.1.5 | 元数据格式不向下兼容；入口脚本路径变化 | 新卷 `-v41`；`entrypoint.sh` 自动识别 4.x 入口 |
| Gravitino 1.0.0 → 1.3.1 | schema 1.0.0 → 1.3.0；`GRAVITINO_HOME` 改变 | 新 schema 文件；镜像自带驱动，删除手工提取步骤 |
| Python 3.11 → 3.13 | 需要重建 venv / 重新 lock | `uv lock && uv sync --python 3.13` |

## 4. 标准升级流程（本地）

```bash
cd deploy/orbstack

# 1) 停止旧栈（保留所有旧卷）
docker compose -f docker-compose.cambrix.yml down

# 2) 拉起新栈（新卷名在 compose 中已声明）
docker compose -f docker-compose.cambrix.yml up -d --wait

# 3) 初始化元数据目录
./scripts/bootstrap-gravitino.sh

# 4) 版本 + 健康断言（25 项）
./scripts/verify-stack.sh

# 5) 重新灌入确定性种子并跑测试
cd ../..
uv sync --python 3.13
uv run python -m databot_seed
uv run pytest -q
```

> 本地数据是可确定性重建的（`RNG_SEED=20261130`，8,410 行），因此跨主版本升级采用"新卷 + 重新灌种"，不做原地迁移。

## 5. 回滚流程

旧卷仍在，回滚不需要恢复备份：

```bash
cd deploy/orbstack

# 1) 停新栈（不要加 -v）
docker compose -f docker-compose.cambrix.yml down

# 2) 恢复旧版 compose / 脚本
#    已提交升级：git checkout <upgrade-commit>^ -- deploy/orbstack
#    尚未提交：git stash push -u -- deploy/orbstack && git checkout HEAD -- deploy/orbstack
#              （验证回滚后执行 git stash pop 恢复升级文件）

# 3) 用旧卷启动（旧镜像仍在本地）
docker compose -f docker-compose.cambrix.yml up -d --wait
./scripts/verify-stack.sh
```

旧卷名称：`cambrix_pg-data`、`cambrix_redis-data`、`cambrix_mysql-data`、`cambrix_doris-fe-meta`、`cambrix_doris-be-storage`。确认不再需要回滚后，再手工 `docker volume rm` 清理。

## 6. 生产环境注意

本项目只有本地 CambriX 栈；生产升级**不得**照搬本地"新卷重建"：

- PostgreSQL：`pg_dump` / `pg_restore` 或 `pg_upgrade`，先备份并验证扩展（pgvector / pg_trgm）。
- MySQL：8.0 → 8.4 使用官方 in-place upgrade，先跑 `mysqlcheck` 与备份；确认认证插件兼容。
- Doris：使用官方 `meta_tool` 做跨主版本元数据升级，禁止直接挂旧 FE 卷到 4.x。
- Gravitino：按官方 `docs/how-to-upgrade.md` 依次执行 `upgrade-1.0.0-to-1.1.0` → `1.1.0-to-1.2.0` → `1.2.0-to-1.3.0` PostgreSQL 脚本，禁止直接用 1.3.0 全量 schema 覆盖旧库。
- Redis：8.x 可读取 7.x RDB/AOF，但仍建议先备份；Stack → Redis 8 需确认所用模块在 8.x 中可用。

## 7. 变更检查清单

- [ ] 所有镜像使用精确补丁版本，无 `latest` / 浮动主版本。
- [ ] 新主版本使用新命名卷，旧卷保留。
- [ ] `docker compose config` 校验通过。
- [ ] `verify-stack.sh` 25/25 通过（含版本断言）。
- [ ] `uv run pytest -q` 全绿。
- [ ] `uv run ruff check .` 全绿。
- [ ] 更新 `CLAUDE.md` / `README.md` / 本文件 / `ADR-0004` 中的版本矩阵。
