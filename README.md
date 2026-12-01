# Data_Bot：企业级智能问数平台（v3.0 全局统一事实来源 SSOT 架构与契约库）

> **当前基线**：**v3.0（Unified Production & Local-First Baseline，2026-11-30）** — 已全量合入 [`ADR-0002`](docs/adr/ADR-0002-data-bot-comprehensive-architecture-review.md) 与 [`ADR-0003`](docs/adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md) 全部评审裁决，消除历史文档间全部契约冲突与代数硬伤，作为后续编码开发的唯一事实基准。  
> **收敛技术底座**：**单一 Python 3.13+ 模块化单体核心（Core Kernel）+ 7 插件可插拔增强环（Python `Protocol` SPI + Feature Flags）** + **单趟 `SQLGlot` IR 确定性语义与加权 DAG 编译器** + **`Apache Gravitino 1.3.1`（单向物理元数据与 Tag 真源）** + **`Apache Doris 4.1.5`（Phase 1–2 唯一主力在线引擎；v1 本地 OrbStack 同构验证）** + **可选极薄 `deepseek-harness` 接入壳（`--profile with-dsh`）**。

本项目致力于为企业构建一套 **“跨部门同词异义校准消歧、跨层（DWD/DIM/DWS/ADS）骨架对齐加权计算、三键合一零跨权高并发防打崩、面向非技术业务用户的引导式体验与白盒推导、双层四眼记忆纠偏治理”** 的生产级智能问数（Data Agent）系统：
- **可证伪准确率标准**：面向 Owner 签字的封闭集 `TIER_A_CERTIFIED` 指标，交付 **独立非循环 Oracle 准确率 Wilson 95% 置信下界 $\ge 95.0\%$**（冲刺 **97.0%–98.5%**）+ 透明的 **5%–15% 引导澄清/安全弃权预算**，并按 `metric × intent` 分层公开覆盖率。
- **零大集群本地起步**：通过 OrbStack 同构底座（ARM64 默认 `local-lite ~3.4 GB`，Doris 4.1.5 单节点）+ 含 10 类埋点陷阱的确定性合成数据与独立 Oracle + 18 条 CI 必绿红队硬门禁，开箱验证端到端闭环。

---

## 一、 全局唯一事实来源（SSOT）归属声明

开发过程中严禁在代码或子文档中复制、猜测或另定义冲突阈值与契约；各维度唯一真源如下：

| 事实维度 | 唯一权威真源路径 | 说明 |
| :--- | :--- | :--- |
| **工程原则与架构红线** | [`CLAUDE.md`](CLAUDE.md) | KISS / YAGNI / TDD / DRY / SOLID / Modularity / POLA 与核心红线 |
| **全部阈值、车道 SLA、并发与降级矩阵** | [`config/guardrails.yaml`](config/guardrails.yaml) | L0–L3 阈值、消歧权重、四重剪枝、隐私 $k$/支配规则、引擎红线、故障降级 |
| **运行时 Profile、意图面与 7 插件开关** | [`config/feature_flags.yaml`](config/feature_flags.yaml) | `local_lite`/`local_doris`/`with_dsh`、v1 4 类意图、Wave 1~3 插件与故障策略 |
| **意图识别 5 步流水线与 DSL v3 契约** | [`schemas/intent/canonical_metric_query_dsl_v3.schema.json`](schemas/intent/canonical_metric_query_dsl_v3.schema.json) | Draft 2020-12 封闭 Schema（替代废弃 v2）、跨步引用闭包、判别联合体 |
| **核心与增强控制面 PG 18 DDL** | [`schemas/sql_ddl/01_data_agent_control_plane_ddl.sql`](schemas/sql_ddl/01_data_agent_control_plane_ddl.sql)<br>[`schemas/sql_ddl/02_data_agent_enhancements_ddl.sql`](schemas/sql_ddl/02_data_agent_enhancements_ddl.sql) | 核心 19 表（按天分区审计表、基线/水位/配额/组织树）+ 增强 13 表 + 分析快照表 |
| **本体、对账桥与跨层加权 DAG 示范** | [`schemas/ontology/enterprise_domain_ontology_example.yaml`](schemas/ontology/enterprise_domain_ontology_example.yaml)<br>[`schemas/metrics/multi_stage_weighted_metric_dag.yaml`](schemas/metrics/multi_stage_weighted_metric_dag.yaml) | 无 NULL 湮灭、无 0 单满分、半开区间 SCD2、残差闭合权责对账桥 |
| **CI 18 条红队门禁与 L1–L4 验收标准** | [`schemas/testing/redteam_and_boundary_acceptance_spec.yaml`](schemas/testing/redteam_and_boundary_acceptance_spec.yaml) | `RT-01`~`RT-18` 硬门禁、10 类合成数据陷阱、4 类标准测试账号与性能基线 |

---

## 二、 核心架构与规范交付物全量索引（建议按序号阅读）

| 序号 | 交付物路径 | 核心内容摘要 |
| :---: | :--- | :--- |
| **01** | [`docs/architecture/00-master-architecture-blueprint.md`](docs/architecture/00-master-architecture-blueprint.md) | **总技术架构蓝图 (v3.0)**：稳定内核 + 7 插件可插拔增强环全景图、收敛技术栈裁决、Monorepo 目录树、端到端主流程时序、Local-First 初始化与 Phase 3+ 受控演进图。 |
| **02** | [`docs/scenarios/01-scenarios-and-resource-matrix.md`](docs/scenarios/01-scenarios-and-resource-matrix.md) | **第一性原理、场景矩阵与防打崩治理 (v3.0)**：4 条第一性原理、3×Top 10 业务场景 + 6 类引导式体验场景（`UX-01`~`UX-06`）、7 引擎分阶段红线、四级 CBO 路由与受控人工审批资产治理铁律。 |
| **03** | [`docs/architecture/02-top10-architecture-qa.md`](docs/architecture/02-top10-architecture-qa.md) | **核心架构痛点深度方案 (Top 10 + 1, v3.0)**：同词异义与防公司级误锁、骨架对齐加权 DAG、QCRG 与物理取消、受控资产化、四道校验栅栏与 $\ge 95\%$ Wilson 验收、Phase 3+ 有界联邦、因果 2-Stage 意图、草案态蒸馏、子查询 RLS 与支配隐私、Python 单体 Host FSM 及引导式 UX 增强环。 |
| **04** | [`docs/research/03-industry-and-opensource-research.md`](docs/research/03-industry-and-opensource-research.md) | **全球五大标杆与三大开源底座现实边界调研 (v3.0)**：OpenAI / Databricks / Palantir / Looker / xAI 关键能力落地映射，以及 `deepseek-harness`、`dbt-labs/metricflow`、`apache/gravitino` 源码级真实边界裁决。 |
| **05** | [`docs/architecture/04-functional-modules-and-verification.md`](docs/architecture/04-functional-modules-and-verification.md) | **功能模块边界、REST/SSE 契约、验证金字塔与实施路线 (v3.0)**：6 核心模块 + 7 扩展插件韧性矩阵、旗舰复杂问句因果走查、L1–L4 验证金字塔、Local-First 分阶段实施路径与前 6 个月 Explicit Non-Goals。 |
| **06** | [`config/guardrails.yaml`](config/guardrails.yaml) & [`config/feature_flags.yaml`](config/feature_flags.yaml) | **全局统一运行时护栏与特性开关真源**：单一维护所有车道阈值、SLA、预算、隐私基数、引擎红线、故障降级矩阵与 Wave 1~3 插件配置。 |
| **07** | [`schemas/intent/canonical_metric_query_dsl_v3.schema.json`](schemas/intent/canonical_metric_query_dsl_v3.schema.json) | **意图五步流水线封闭契约 (DSL v3)**：强约束 `additionalProperties: false`、`gate != AUTO_LOCKED ⇒ step5 == null`、`per_metric_time`、递归 `where_predicates`/`NOT_EXISTS`、`having_predicates`、`counterfactual_spec` 与 `GuidedFallbackPayload`。 |
| **08** | [`schemas/sql_ddl/01_data_agent_control_plane_ddl.sql`](schemas/sql_ddl/01_data_agent_control_plane_ddl.sql)<br>[`schemas/sql_ddl/02_data_agent_enhancements_ddl.sql`](schemas/sql_ddl/02_data_agent_enhancements_ddl.sql) | **PostgreSQL 18 + `pgvector` 全套生产级 DDL（19 核心表 + 13 增强表 + 分析快照表）**：按天/按月声明式分区、分区安全逻辑引用、结构化 JSONB RLS、拆列 CLS、分层统计基线、分区水位、配额账本、记忆/技能/KPI 卡片/定时快照/步级纠偏与四眼审批表。 |
| **09** | [`schemas/ontology/enterprise_domain_ontology_example.yaml`](schemas/ontology/enterprise_domain_ontology_example.yaml)<br>[`schemas/metrics/multi_stage_weighted_metric_dag.yaml`](schemas/metrics/multi_stage_weighted_metric_dag.yaml) | **企业本体与跨层加权指标 DAG 黄金示范 YAML (v3.0)**：全部 `COALESCE` 防护、商业化共置 Doris、半开区间 SCD2、残差闭合权责对账桥、骨架左联防 99.9% NULL 湮灭、0 单高客诉判 0 分与纯函数权重归一化。 |
| **10** | [`schemas/testing/redteam_and_boundary_acceptance_spec.yaml`](schemas/testing/redteam_and_boundary_acceptance_spec.yaml) | **CI 硬门禁对抗与验收规范**：统一 `RT-01`~`RT-18` 18 条 CI 必绿用例、10 类合成数据陷阱、4 类标准测试身份与 L1–L4 性能/Chaos 基线。 |
| **11** | [`docs/adr/ADR-0002-data-bot-comprehensive-architecture-review.md`](docs/adr/ADR-0002-data-bot-comprehensive-architecture-review.md)<br>[`docs/adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md`](docs/adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md)<br>[`docs/adr/ADR-0004-component-baseline-upgrade-2026-12.md`](docs/adr/ADR-0004-component-baseline-upgrade-2026-12.md) | **已审批合入的架构决策记录（Accepted & Merged）**：完整保留 Multi-Agent 深度架构评审证据链、引导体验/治理/SPI 详细协议与 OrbStack 本地拓扑规范；ADR-0004 记录 2026-12 组件基线升级（PG 18 / Redis 8 / MySQL 8.4 / Doris 4.1 / Gravitino 1.3 / Python 3.13）与回滚机制。 |
| **12** | [`deploy/orbstack/`](deploy/orbstack/README.md) | **v1 本地端到端组件栈 CambriX（可运行真源）**：PG 18 + pgvector 0.8.7 / Redis 8.12 / MySQL 8.4 LTS / Doris 4.1.5 / Gravitino 1.3.1 的 Compose、初始化脚本、Gravitino bootstrap 与 25 项基线健康检查（启用 `--profile engine` 时 28 项）。版本矩阵与升级回滚见 [`COMPATIBILITY.md`](deploy/orbstack/COMPATIBILITY.md)。 |
| **13** | [`docs/engineering/00-delivery-pipeline-v1.md`](docs/engineering/00-delivery-pipeline-v1.md) | **工程交付流程 v1（Issue → Agent → PR → 人工合并）**：Issue 契约、优先级与 WIP、CI 门禁矩阵、PR 风险模板、`/pick-issue` 与失败模式。 |
| **14** | [`docs/research/04-agentic-sdlc-and-software-factory.md`](docs/research/04-agentic-sdlc-and-software-factory.md) | **Agentic SDLC 与软件工厂调研**：Claude Code 的确定性/非确定性指令与验证闭环、Warp 七层栈与 triage/spec/verify/merge-risk 流水线、工程判断与落地边界。 |

---

## 三、 本地启动（CambriX）

```bash
cd deploy/orbstack
./scripts/setup.sh
```

组件范围、资源上限、OrbStack 适配细节（Doris `vm.max_map_count` / swap 检查 / 内存压缩，Gravitino PG 后端建表）见 [`deploy/orbstack/README.md`](deploy/orbstack/README.md)。

数据库/缓存/元数据的**宿主地址、端口、库名、账号与客户端命令**统一见
[`docs/database/README.md`](docs/database/README.md)；本机随时运行
`deploy/orbstack/scripts/access-info.sh` 查看当前端口与凭据变量（默认隐藏密码）。

### 启动 `databot-engine`（C1 零信任网关 + Host FSM + SSE）

```bash
uv run python -m services          # 默认 http://127.0.0.1:8000
```

本地零信任令牌为 `Authorization: Bearer dev:<user_id>`（`u_sales_east` / `u_sales_south` / `u_exec_ceo` / `u_fin_analyst`），
所有请求必须同时携带 `X-Tenant-Id: default` 与 `X-Request-Id`，写接口（问数/取消/反馈）还必须携带 `Idempotency-Key`。

```bash
curl -N -X POST http://127.0.0.1:8000/api/v1/chat/queries \
  -H 'Authorization: Bearer dev:u_sales_east' \
  -H 'X-Tenant-Id: default' \
  -H 'X-Request-Id: demo-trace-0001' \
  -H 'Idempotency-Key: demo-idem-0001' \
  -H 'Content-Type: application/json' \
  -d '{"query":"2026年10月销售净收入","session_id":"demo-session-001","reference_date":"2026-11-15"}'
```

其余端点：`GET /api/v1/workbench/bootstrap`、`GET /api/v1/executions/{trace_id}`（只读诊断：状态/车道/Gate/降级码/凭证）、`POST /api/v1/executions/{trace_id}/cancel`、`POST /api/v1/executions/{trace_id}/feedback`；

**调试与排障**：

- `/docs` 与 `/openapi.json` 可直接调用全部 REST 接口；
- 每个请求的 `X-Request-Id` 即执行账本 `trace_id`，可用 `GET /api/v1/executions/{trace_id}` 或
  `data_agent_meta.harness_query_execution` 查看 `execution_latency_ms / routed_lane / gate* / degradations_json / lineage_receipt_json`；
- 问数 SSE 在物理执行期间会持续发送 `trace_step` 的 `VERIFY RUNNING` 心跳，工作台显示耗时与取消按钮；
- 设置 `DATABOT_LOG_LEVEL=debug` 可提高日志级别；`query.begin/intent/compile/execute/finish` 每条日志都带 `trace_id` 与阶段耗时；
SSE 帧的 9 类封闭契约见 [`contracts/events_and_sse.py`](contracts/events_and_sse.py)。

**Wave 2 增强环端点（M5 已交付，默认开启；关闭开关即 503 `ERR_EXTENSION_DISABLED`）**：

- `[P1]` `POST /api/v1/memory/prewarm`、`GET /api/v1/memory/context-pack`
- `[P4]` `GET|POST /api/v1/kpi-cards`、`POST /api/v1/kpi-cards/{card_id}/refresh`
- `[P6]` `GET|POST /api/v1/subscriptions/kpi`、`POST /api/v1/subscriptions/kpi/{id}/run|backfill`、`GET /api/v1/subscriptions/kpi/{id}/snapshots?biz_date=`
- `[P7]` `POST /api/v1/executions/{trace_id}/corrections`、`GET /api/v1/corrections/rules`、`POST /api/v1/corrections/rules/{rule_id}/nominate`、`POST /api/v1/corrections/approvals/{approval_id}/gates|signoff|rollback`

插件只依赖 `services/core/spi/` 的 `Protocol`（含 Core 提供的 `QueryEngine`/`SecurityContextProvider`），
REST 路由由组合根装配注入 `ApiServices.extension_routers`，Core 主干零反向依赖。

---

## 四、 M7 终局验收（L2 300 条 Oracle / L4 性能与 Chaos / Web 工作台）

### 1. L2 300 条分层独立 Oracle

```bash
uv run pytest tests/l2_oracle/test_l2_accuracy.py -m cambrix -s
```

- **10 个 `TIER_A_CERTIFIED` 指标 × 30 条问法 = 300 条**，覆盖 `METRIC_QUERY` / `MULTI_DIM_DRILL_DOWN` /
  `WHAT_IF_WEIGHT_SIMULATION` / `GUIDED_DISCOVERY` 四类意图、三类“净收入”同词异义、环比、未锁账 `DATA_NOT_READY`；
- 期望值只来自 `databot_seed/oracle.py` 的内存源数据，零经过 Data_Bot；
- 报告写入 `artifacts/l2/l2_accuracy_report.json`，输出 `metric × intent` 矩阵与 Wilson 95% 置信下界；
- 当前基线：**300/300，Wilson 95% 下界 98.74%**（硬门禁 ≥95.0%）。

> 2026-12-01 评测捕获并修复了一个 P0 缓存缺陷：`canonical_plan_hash` 只覆盖 DSL 骨架，
> “按大区”与“按行业”复用同一个 `db_1` 维度引用会共用 L0 缓存键并返回错误切片。
> 现在 `safe_result_key` 叠加解析后的 SQL + 参数哈希，回归见
> `tests/l1_unit/test_execution_gateway_cache.py::test_safe_result_key_includes_resolved_dimension_identity`。

### 2. L4 性能与 5 项 Chaos

```bash
uv run pytest tests/l4_chaos -m cambrix -s
```

| 场景 | 硬门禁 | 本机实测 |
| :--- | :--- | :--- |
| KPI 卡片 50 并发 | P95 < 100ms | ~33ms |
| 每日快照 50 并发 | P95 < 120ms | ~30ms |
| L0 缓存 50 并发 | P95 < 200ms | ~20ms |
| L1 冷查 | P95 < 3.5s | ~33ms |

5 项 Chaos：停 Redis / 停 Gravitino / LLM 503 / 插件抛异常 / Doris 查询超时。
断言：0 静默错数、0 悬挂会话、凭证 `degradations[]` 显式记录降级码；Doris 超时后
`active_connection_ids == ∅` 且同一网关可立即正常查询。
（Gravitino 不在在线查询路径上：Git YAML 是语义 SSOT，停 Gravitino 只影响自检与运维告警。）

### 3. Web 引导工作台

```bash
uv run python -m services
# 浏览器打开 http://127.0.0.1:8000/console/
```

- **零构建**：`web_console/` 为 `index.html + api.js + store.js + ui.js + app.js` 原生 ES Module，无打包、无 CDN；ECharts 已本地 vendored（`web_console/vendor/echarts.min.js`），离线可用。
- **问数视图**：6 步白盒推导链、澄清胶囊（阈值 / 同词异义，答案在同一条提问内续跑）、表格与 ECharts（按 `dataBinding + table_payload` 绑定真实行）、三级数字凭证、降级码、取消、结果反馈与步级纠偏。
- **运行诊断（右侧）**：车道、Gate 1–4、引擎、行数、缓存、执行耗时、`trace_id` 复制；执行账本收口竞态会自动重读，不展示“运行中”旧快照。
- **其余业务视图**：KPI 看板（快照 / 刷新）、认证技能（槽位、时间窗、真实 Doris 子计划执行）、订阅快照（运行 / 查询 / 回填）、纠偏治理（规则 / 提名 / 门禁 / 四眼签发 / 回滚）与个人记忆预热。
- **浏览器冒烟验证**（真实引擎 + 系统 Chrome）：

```bash
uv run --with playwright python scripts/verify_web_console.py --base http://127.0.0.1:8000
```

  覆盖桌面 1440 与移动 390：RLS 回执、部分未就绪空值、图表真实数据、阈值澄清续跑、诊断 / 反馈 / 纠偏弹窗、KPI / 技能 / 订阅 / 治理与无横向滚动；截图与 `summary.json` 写入 `artifacts/frontend-refactor/verify/`。
- 一键演示：自动切换到 `u_exec_ceo` 并问“2026年11月财务口径净收入”，演示未锁账 `PARTIAL_NOT_READY` 与显式空值。
- 交互模型、API 映射与 v1 边界详见 [`docs/architecture/05-web-console-ux.md`](docs/architecture/05-web-console-ux.md)。

### 4. 第 6 个可选服务（engine 容器）

```bash
cd deploy/orbstack
docker compose -f docker-compose.cambrix.yml --profile engine up -d --build
./scripts/verify-stack.sh   # 5 组件 + 可选 engine /healthz、/console/
```

默认不启动 `databot-engine`，5 组件基线不变；`--profile engine` 才会构建并加入宿主 `8000` 端口。
容器内通过 Compose 网络直连 PG/Redis/MySQL/Doris/Gravitino，LLM 密钥仅经 `DATABOT_LLM_API_KEY` 注入。
