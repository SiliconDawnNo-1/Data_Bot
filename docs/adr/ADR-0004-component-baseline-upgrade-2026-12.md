# ADR-0004：CambriX 本地组件基线升级（2026-12）

| 项目 | 内容 |
| :--- | :--- |
| **状态** | `Accepted`（2026-12-01 已落地并通过端到端验收） |
| **日期** | 2026-12-01 |
| **决策范围** | `deploy/orbstack/docker-compose.cambrix.yml` 五个组件镜像、Python 运行时、Gravitino entity store schema、版本化数据卷 |
| **关系** | 不改变 `ADR-0002` / `ADR-0003` 的任何架构裁决；仅更新其引用的**组件版本基线**，并补齐升级影响控制机制 |
| **验收证据** | `scripts/verify-stack.sh` 25/25 通过；`pytest` 198/198 通过（Python 3.13.13）；种子工厂 8,410 行灌入成功；Doris / Gravitino / MySQL / PG / Redis 全部原生 arm64 |

---

## 1. 背景：为什么必须升级

原基线（2026-11-30）为 PG 16 + Redis Stack 7.2 + MySQL 8.0 + Doris 3.0.8 + Gravitino 1.0 + Python 3.11。到 2026-12 出现三类问题：

1. **EOL / 停止维护**
   - MySQL 8.0 已于 2026-04 结束生命周期；继续作为本地 OLTP 源库会积累无法修复的安全问题。
   - `redis/redis-stack-server` 最后更新停留在 7.4.0（2025-11），7.2 线更早；Redis 官方已将模块并入 Redis Open Source 8.x。
   - Apache Doris 3.0.x 在 GitHub Release 与镜像仓库均停留在 3.0.8，4.x 已成为当前主线（Docker Hub 提供 `all-in-one-4.1.5` 原生 arm64）。
2. **跨两个大版本落后**
   - PostgreSQL 16 → 当前稳定线 18/19；Gravitino 1.0.0 → 1.3.1（entity store schema 1.0.0 → 1.3.0，新增 function/view/version/IDP/metrics 等 13 张表）。
3. **本地栈与生产语义漂移**
   - 文档写 "Doris 3.0 线"，但 4.x 已是主线；继续停留在 3.0 会让本地同构验证失去意义。

Python 3.11 本身仍在支持期内（至 2027-10），但项目需要长期维护；选择成熟的 3.13（2024-10 发布，支持至 2029-10）作为新一代基线，而不是刚发布一年的 3.14，以降低第三方 wheel 风险。

---

## 2. 决策矩阵

| 组件 | 原基线 | 新基线 | 决策理由 | 兼容性结论 |
| :--- | :--- | :--- | :--- | :--- |
| PostgreSQL + pgvector | `pgvector/pgvector:pg16` | `pgvector/pgvector:0.8.7-pg18`（PG 18.7） | 18.7 已获 7 次补丁，生态（Gravitino 1.3.1 / pgvector 0.8.7）验证充分；19.0 仅发布约 2 个月，暂不作为默认 | DDL 仅使用 JSONB / 声明式分区 / HNSW / `pg_trgm` 等稳定特性，零改动 |
| Redis | `redis/redis-stack-server:7.2.0-v10` | `redis:8.12.0` | 官方 Redis 8 已内置 RediSearch / JSON / TimeSeries / Bloom；Stack 镜像停止演进 | 应用只用 KV/INCR/Pipeline；`MODULE LIST` 仍含 `search`，健康检查不变 |
| MySQL | `mysql:8.0` | `mysql:8.4.13`（LTS） | 8.0 已 EOL；8.4 为官方 LTS，支持期到 2032 左右 | `aiomysql` 0.3.2 + `cryptography` 支持默认 `caching_sha2_password`；DDL/字符集不变 |
| Apache Doris | `apache/doris:3.0.8-all` | `apache/doris:all-in-one-4.1.5` | 4.x 为当前主线且提供原生 arm64；3.0 已停止补丁 | 使用 SQL 子集（UNIQUE KEY / RANGE 分区 / 动态分区 / `replication_num=1`）保持兼容；4.x 入口改为 `/opt/doris-ci/entrypoint.sh` |
| Gravitino | `apache/gravitino:1.0.0` | `apache/gravitino:1.3.1` | 最新稳定补丁版；1.3.1 修复大量 catalog/authorization 问题 | REST API 与 metalake/catalog 创建方式不变；`GRAVITINO_HOME` 改为 `/opt/gravitino`，schema 升为 1.3.0，镜像自带 JDBC 驱动 |
| Python | 3.11 | 3.13 | 仍受支持但落后两代；3.13 成熟且 wheel 覆盖完整 | `requires-python >=3.13`；`uv.lock` 重新解析；198 项测试与 ruff 全绿 |

---

## 3. 影响面与"不变"清单

**必须随之调整的资产（已在本 ADR 中落地）**

- `docker-compose.cambrix.yml`：五个镜像精确 pin、Gravitino 挂载移除（镜像自带驱动）、Doris 资源改由 `FE_HEAP` / `BE_CONFIG_EXTRA` 注入、卷名加主版本后缀。
- `doris/entrypoint.sh`：4.x 走 `/opt/doris-ci/entrypoint.sh`；3.x 回滚路径保留旧逻辑。
- `init/gravitino/schema-1.3.0.sql`：替换 1.0.0 schema（26 → 39 表）。
- `scripts/setup.sh`：移除 JDBC 驱动提取步骤（1.3.x 已内置）。
- `scripts/verify-stack.sh`：新增镜像/运行时版本断言（25 项）。
- `pyproject.toml` / `.python-version` / `uv.lock` / `services/core/spi/registry.py`：Python 3.13 与 PEP 695 泛型语法。
- 文档：`CLAUDE.md`、`README.md`、`deploy/orbstack/README.md`、`docs/roadmap.md`、架构/场景文档、`config/*.yaml` 描述。

**明确不变的资产（升级不触碰）**

- 业务 SQL 方言子集、编译器 IR、`safe_result_key`、RLS/CLS 注入、四重剪枝、取消语义。
- Redis 键空间与 SingleFlight 协议。
- Gravitino metalake/catalog REST 契约与 bootstrap 脚本。
- 控制面 35 张表的 DDL 结构（仅头注释更新）。
- `services/` 与 `contracts/` 的业务逻辑（除 PEP 695 语法的一处 lint 修复）。

---

## 4. 影响控制机制（可回滚、可检测、可复现）

1. **精确版本 pin**：所有镜像固定到补丁版本，不用 `latest` / `8.0` 这类浮动标签。
2. **版本化数据卷**：`pg-data-v18` / `redis-data-v8` / `mysql-data-84` / `doris-fe-meta-v41` / `doris-be-storage-v41`。升级使用全新卷，旧卷 `cambrix_pg-data` 等原样保留；回滚只切回旧 Compose/旧卷，不丢数据。
3. **迁移策略**：本地数据是可确定性重建的种子（8,410 行），因此跨主版本采用"新卷 + 重新灌种"，而不是原地升级；生产升级另行走 dump/restore 或 Doris meta_tool 流程。
4. **自动检测漂移**：`verify-stack.sh` 断言镜像 tag 与运行时主版本（PG 18 / Redis 8.12 / MySQL 8.4 / Doris 4.1.5 / Gravitino 1.3.1），并检查 Gravitino schema 表数 ≥35。
5. **测试门禁**：升级后重跑 `pytest`（198 项）、`ruff`、种子工厂与 25 项栈检查；任何一项失败即视为升级未完成。
6. **文档单一事实源**：版本矩阵只在本 ADR 与 `COMPATIBILITY.md` 维护，其他文档引用而不复制升级步骤。

---

## 5. 风险与缓解

| 风险 | 缓解 |
| :--- | :--- |
| Doris 3.x → 4.x 元数据不可逆 | 本地用全新 `-v41` 卷重新灌种；旧卷保留；回滚切回旧 Compose 即可 |
| Doris 4.x 灌库内存峰值更高 | `BE_CONFIG_EXTRA` 显式 `mem_limit=2600M / soft_mem_limit=2200M`，FE 512m，容器上限 3.5 GB；全栈实测 2.8–3.4 GB |
| Gravitino 1.3 schema 变更 | 使用官方 `schema-1.3.0-postgresql.sql` 全新建库；不做 1.0 → 1.3 原地迁移 |
| MySQL 8.4 默认认证插件变化 | 保留 `cryptography` 依赖；已用 `aiomysql` 实测连接与写入 |
| Redis Stack → Redis 8 模块行为差异 | 应用仅用基础命令；`MODULE LIST` 与 RediSearch 检查保留 |
| Python 3.13 wheel 缺失 | `uv lock`/`uv sync` 实测 58 包全部解析；198 项测试通过 |

---

## 6. 结论

升级五个组件与 Python 运行时**不会改变 Data_Bot 的架构裁决、业务契约或核心算法**；影响集中在部署层、初始化 schema、版本断言与文档。通过精确 pin、版本化卷、自动版本断言和全量测试，升级影响被限制在可回滚的本地栈范围内。

后续每季度复查一次组件线：仅在 EOL、安全修复或架构必需时升级，并复用本 ADR 的影响控制流程。
