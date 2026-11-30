# 企业级智能问数 Data Agent (`Data_Bot`) 总技术架构蓝图与统一交付规范

> **版本**：**v3.0（Unified Production & Local-First Single Source of Truth Baseline）**  
> **架构裁决依据**：已全量合入 [`ADR-0002`](../adr/ADR-0002-data-bot-comprehensive-architecture-review.md)（13 项 P0 / 10 项 P1 / 6 项 P2 重构）与 [`ADR-0003`](../adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md)（引导式 UX、双层记忆治理、7 插件 SPI 增强环与 OrbStack Local-First 验证底座）。  
> **收敛底座**：**单一 Python 3.11+ 模块化单体核心（Core Kernel）+ 7 插件可插拔增强环（Python `Protocol` SPI + Feature Flags）** + **单趟 `SQLGlot` IR 确定性语义与加权 DAG 编译器** + **`Apache Gravitino 1.0`（单向物理元数据与 Tag 真源）** + **`Apache Doris 2.1/3.0`（Phase 1–2 唯一主力在线引擎；v1 本地 OrbStack 默认 ClickHouse/Doris 同构验证）** + **可选极薄 `deepseek-harness` 接入壳（`--profile with-dsh`）**。  
> **可证伪工程目标**：面向 `TIER_A_CERTIFIED` 封闭指标集，实现 **独立非循环 Oracle 准确率 Wilson 95% 置信下界 $\ge 95.0\%$**（冲刺 **97.0%–98.5%**）与透明的 **5%–15% 引导澄清/安全弃权预算**；彻底杜绝跨权串数、SQL NULL 湮灭与集群打崩，并让非技术业务用户通过引导式工作台、一键 KPI 卡片、认证分析技能与白盒推导链低门槛获得可信数据决策。

---

## 一、 总体技术架构全景图（稳定核心主干 + 可插拔增强环）

本架构吸收 **OpenAI In-house Data Agent**（多层上下文 + 个人/全局记忆）、**Databricks Metric Views**（查询期动态聚合与非可加保护）、**Palantir Ontology & AIP Skills**（实体本体消除裸 Join + 认证分析技能）、**Google Looker**（对称聚合防 Fan-out）与 **xAI Grok Data Bot**（强制代码计算防口算 + Manager 审批团队记忆）的最佳工程实践，并严格遵循 [`CLAUDE.md`](../../CLAUDE.md) 的 **KISS / YAGNI / DIP / Modularity** 原则，彻底消除三语言运行时脑裂：

```mermaid
flowchart TB
    subgraph L1["1. 统一引导式多端接入层 (Web Workbench / 飞书 / 企微 / OpenAPI)"]
        UI_HOME["角色化引导工作台 (Bootstrap API)<br/>一键预计算 KPI 卡片 + 认证技能入口 + 推荐问法胶囊"]
        UI_CHAT["对话问数 + SSE 渐进式白盒推导链 + 步级纠偏<br/>+ 确定性交互表格/图表 + 口径切换 + 一键取消"]
        UI_SUB["每日定时 KPI 同步表 & 对齐归因看板 / 主动洞察 Feed"]
        UI_GOV["个人记忆管理 & 团队/全局四眼审批工作台"]
        DSH_SHELL["可选极薄接入壳: deepseek-harness (--profile with-dsh)<br/>仅作 IM/Web 信道适配，严禁跨用户合批与语义路由决策"]
    end

    subgraph L2["2. 零信任鉴权网关 (Zero-Trust Identity & Security Context Gateway)"]
        IAM["SSO / IAM JWT 验签 -> 查询 sys_user_context<br/>组装不可篡改 UserSecurityContext (tenant, user, dept, rls_scope_hash, clearance)<br/>严禁信任客户端透传身份与权限字段"]
    end

    subgraph CORE["3. 稳定核心主干 (Core Kernel — 单一 Python 3.11 模块化单体，严禁反向依赖 extensions/)"]
        FSM["Host FSM + Typed Blackboard (PG 按天分区事件表为唯一状态真源)<br/>• 进程内零拷贝共享 PyArrow + 原生 asyncio 取消联动 KILL QUERY<br/>• 强校验 prev.user_id == curr.user_id AND rls_scope_hash 才允许继承上下文<br/>• 独立 Watchdog 巡检卡死心跳、100% 点踩抽检与每晚 Schema Drift 哨兵"]
        INTENT["因果 2-Stage 五步意图与本体引擎 (DSL v3 Closed Schema)<br/>• Step 1: 隔离指代 + 确定性企业日历 (含同比/财年/MTD/POLA 缺省窗)<br/>• Step 2: 意图/复合意图/domain_intent/未定义常量识别 (v1 精做 4 类)<br/>• Step 3: NEOR 域/MLS 召回 + 负证据 + 低基数/RLS 前缀枚举链接 + 条件 Call 2<br/>• Step 4: 校准三态门控 + 粒度校验 + GuidedFallbackPayload<br/>• Step 5: 判别联合体 CanonicalQueryPlan (仅引用 Step 1/3 校验 ID)"]
        COMPILER["单趟 SQLGlot IR 确定性语义与加权 DAG 编译器 (Git YAML 唯一语义真源)<br/>• 借鉴 MetricFlow 语义与对称聚合 (不引入不支持 Doris 的运行时)<br/>• 四重物化剪枝 (spec_hash + additivity + watermark + DQC)<br/>• 权威骨架 LEFT JOIN + COALESCE NULL 防护 + 半开区间 SCD2 + normalize_weights()<br/>• 子查询级结构化 JSONB RLS/CLS/k-匿名/支配规则注入 (严禁破坏 LEFT JOIN)"]
        VERIFY["四道确定性校验栅栏 + 一份可验证数字凭证 (4 Gates + 1 Receipt)<br/>Gate 1: DSL v3 封闭契约与跨步引用闭包校验<br/>Gate 2: SQLGlot 静态代数/分区可推导/可加性/防扇出/安全 Linter<br/>Gate 3: 慢路径紧凑口径摘要 (<400 tok) 逆向回译 (防间接提示注入)<br/>Gate 4: 分层基线统计体检 (冷启动<30点不阻断，MAX_BACKTRACK=0)<br/>Receipt: CERTIFIED / EXPLORATORY / PARTIAL_NOT_READY 三级数字凭证"]
        QCRG["四级 CBO 防打崩网关 (QCRG — 阈值单一真源 config/guardrails.yaml)<br/>• 内存统计初筛 + 灰区限流 EXPLAIN (200ms)<br/>• 三键合一 safe_result_key 缓存 & Redis 引用计数 SingleFlight<br/>• 透传 trace_id 为 query_id 强制物理 KILL QUERY 取消<br/>• 加密对象存储 SpillStore (仅存已脱敏结果, 15m TTL, HMAC 绑定)"]
        SANDBOX["无网白名单统计沙箱 (仅限平台 TDD 审计纯函数)<br/>Adtributor / Mix-vs-Rate / Cohort / Waterfall (严禁自由脚本算业务指标)"]
    end

    subgraph PLUGINS["4. 可插拔增强环 (Pluggable Enhancement Ring — Python Protocol SPI + config/feature_flags.yaml)"]
        P1["[P1] ext_user_memory (FAIL_OPEN 50ms)<br/>异步结构化记忆 & 背压控流 RLS-Safe 预热"]
        P2["[P2] ext_guided_skills (FAIL_OPEN 150ms)<br/>数据团队认证分析技能 & 槽位引导剧本"]
        P3["[P3] ext_viz_trace (FAIL_OPEN 100ms)<br/>渐进式白盒推导链 & 确定性图表/表格编译"]
        P4["[P4] ext_kpi_launchpad (ISOLATED 100ms)<br/>可配置一键预计算 KPI 卡片 (<100ms, 0 LLM)"]
        P5["[P5] ext_proactive_insights (ASYNC_ISOLATED)<br/>离线聚类 & 反疲劳低频主动洞察 (必带归因)"]
        P6["[P6] ext_kpi_scheduler (ASYNC_ISOLATED)<br/>每日定时同步结果表 & 对齐归因 (双期 RLS 重验)"]
        P7["[P7] ext_correction_gov (读OPEN/写CLOSED)<br/>推导链步级纠偏 & 个人/全局四眼审批流"]
    end

    BUS[["领域事件总线 (Redis Streams / Outbox)<br/>QueryExecuted / PartitionReady / OntologyOrRuleChanged / UserSecurityContextChanged"]]

    subgraph L5["5. 控制面、单向元数据湖与资产治理层 (PG 16 + Redis 7 + Gravitino 1.0)"]
        PG[("PostgreSQL 16 + pgvector<br/>核心 19 表 (01_ddl, 按天分区) + 增强 13 表 (02_ddl)<br/>Git YAML 编译索引 / 配额账本 / 分层基线 / 反馈与审批")]
        REDIS[("Redis 7.2<br/>三键合一语义缓存 / 分布式 SingleFlight / Lua 配额锁 / <=5万低基数枚举 / Streams")]
        GRAV["Apache Gravitino 1.0 (单向物理元数据与 Tag 真源)<br/>Metalake.Catalog.Schema.Table / 分区水位 / Schema Drift 哨兵<br/>(Ranger 下推仅作用于 L3 Hive/Iceberg/Paimon/Fileset)"]
        ASSET["受控资产演进与审批中心 (Git PR + 人工审批)<br/>周级 MPS 收益提案 / 单底表 MV<=10 / 保留 RLS 列 / 30 天零命中 GC"]
    end

    subgraph L6["6. 计算与存储引擎层 (Phase 1-2 Doris 单主力 | v1 本地 OrbStack 同构 | Phase 3+ 按需扩展)"]
        E_DORIS["Apache Doris 2.1/3.0 (Phase 1-2 唯一在线主力)<br/>Workload Group + Session 内存/超时 + Spill + Resource Tag 读写隔离<br/>含每日同步结果表 ads_user_kpi_snapshot_d"]
        E_LOCAL["v1 本地 OrbStack 默认 OLAP: ClickHouse 24.8 (ARM64 1GB)<br/>或 --profile doris (x86_64/CI 全真验证) + DuckDB 进程内单测"]
        E_MYSQL["MySQL 8.0 只读从库 (仅主键/小维表点查 <=10万行，严禁分析聚合)"]
        E_PHASE3["Phase 3+ 按 ROI 逐一 SPI 接入:<br/>ClickHouse 宽表漏斗 / Spark Kyuubi L3 异步队列 / HBase KV / NebulaGraph 有界定点图"]
    end

    L1 --> L2 --> FSM
    L2 --> P4 & P6 & P5 & P7
    FSM --> INTENT --> COMPILER --> VERIFY --> QCRG --> E_DORIS & E_LOCAL & E_MYSQL & E_PHASE3
    QCRG -.->|"白名单统计算子"| SANDBOX

    P1 -.->|"Hook_PreStep1"| INTENT
    P2 -.->|"Hook_PostStep2 (零旁路复用 Core)"| INTENT
    P2 --> COMPILER
    P7 -.->|"Hook_PreStep3"| INTENT
    P3 -.->|"Hook_FSMTransition / PreDeliver"| FSM

    FSM -->|"Publish"| BUS
    P7 -->|"RuleChanged"| BUS
    GRAV -->|"PartitionReady"| BUS
    BUS --> P1 & P4 & P5 & P6
    P4 & P6 -->|"低优队列复用 Core"| COMPILER

    CORE <--> PG & REDIS & GRAV
    PLUGINS <--> PG & REDIS
    ASSET -.->|"Git PR 审批合入"| GRAV
```

### 全局四条不可逾越的架构不变量（Architecture Invariants）
1. **三键合一安全复合键（防跨权广播与陈旧投毒）**：全系统语义缓存、SingleFlight、记忆预热、KPI 卡片与每日快照共用唯一确定性指纹（详见 [`config/guardrails.yaml`](../../config/guardrails.yaml)）：
   ```text
   rls_scope_hash = sha256(canonical_json_sorted_keys_and_arrays(user_security_context.rls_org_scope))
   safe_result_key = sha256(
       tenant_id || canonical_dsl_hash || rls_scope_hash ||
       str(sensitivity_clearance) || metric_spec_hash || data_watermark || engine_id
   )
   ```
2. **统一封闭 URI 与单一配置真源**：指标 `metric://{domain}/{code}@v{major}`（唯一版本载体）、维度与客群统一 `dim://{domain}/{code}`（彻底废除 `dim_filter://`）、实体 `entity://{domain}/{code}`、技能 `skill://{domain}/{code}@v{major}`、对账桥 `bridge://{domain}/{code}@v{major}`；**Git YAML 是唯一语义与护栏配置真源**，控制面 PG 仅作编译后只读索引与运行状态账本。
3. **四重物化准入与严禁静默填 0**：命中任何缓存/物化表/快照必须同时满足 `spec_hash_eq AND additivity_compatible(agg, mv_grain) AND watermark_ok AND dqc_status == 'PASSED'`（严禁对 `COUNT DISTINCT / AVG / RATIO / PERCENTILE` 跨粒度上卷）；分区或财务账期未就绪一律标 `DATA_NOT_READY / PARTIAL_NOT_READY` 且数值保持 `NULL`，**严禁补 0**。
4. **单向依赖反转（Core ↔ Extensions DIP）**：`services/core/` 仅依赖 `services/core/spi/` 中的精简 `Protocol`，CI 静态规则**严禁 `core/` 反向导入任何 `extensions/` 代码**；关闭全部 7 个 Feature Flag 后核心主干仍 100% 稳定交付。

---

## 二、 收敛技术栈选型清单与工程现实裁决

所有技术选型均经过源码级与物理引擎特性核验（详见 [`03-industry-and-opensource-research.md`](../research/03-industry-and-opensource-research.md) 第 2 部分）：

| 架构层次 | 收敛技术选型 | 版本基线 | 工程定位与明确取舍 |
| :--- | :--- | :--- | :--- |
| **核心后端与 Host FSM 编排** | **Python 3.11+（FastAPI + Pydantic v2 + PyArrow + asyncio）** | Python 3.11+ | **v1–v2 唯一核心运行时（模块化单体）**：Host FSM、意图引擎、单趟编译器、验证栅栏、QCRG、无网沙箱与 7 插件均在单进程内零拷贝共享 PyArrow 并原生联动 `KILL QUERY`，彻底消灭三语言 IPC/契约同步税。 |
| **可选多端接入壳** | **`deepseek-ai/deepseek-harness` (`dsh`)** *(可选 Profile)* | Node 22 (`--profile with-dsh`) | **降级为可选极薄 IM/Web 接入壳**：仅在需对接飞书/企微多信道或 Cordis 生态时启用（须先做 3 日 Spike）；严禁在 Router 做语义路由决策、跨密级合批 Prefill 或盲目 Thread 钉死。 |
| **大模型推理层 (LLM Matrix)** | **`deepseek-v4.1-flash`**（OpenAI 兼容网关 `https://opencode.ai/zen/go/v1`，支持 JSON Schema Strict Mode） | Strict Structured Outputs | **因果 2-Stage 条件解析**：Call 1（低延迟模型）做槽位与指代抽取；仅多候选消歧/复杂过滤/动态权重绑定时触发 Call 2；商业归因叙述限 1 次调用，**严禁 LLM 口算任何统计数值**。模型与网关的唯一配置真源：`config/feature_flags.yaml → llm`；密钥仅经环境变量 `DATABOT_LLM_API_KEY` 注入（`.env` 已被 git 忽略）。 |
| **确定性语义与 DAG 编译器** | **自研单趟 `SQLGlot` IR 编译器**（借鉴 MetricFlow 语义） | SQLGlot 25+ | **弃用 `dbt-labs/metricflow` 作为在线运行时**（官方不支持 Doris/MySQL 且二次解析脆断）；单趟 IR 内同层完成对称聚合、NULL `COALESCE`、半开区间 SCD2、子查询级结构化 RLS 与 Gate 2 静态代数 Linter，直接渲染 Doris / ClickHouse / MySQL-Safe / Spark 方言。 |
| **统一物理元数据底座** | **Apache Gravitino 1.0**（单向物理元数据与 Tag 真源） | Gravitino 1.0+ | 纳管 `jdbc-doris`、`jdbc-clickhouse`、`jdbc-mysql`、`hive`、`iceberg`、`paimon` 与 `Fileset`；**单向同步**至控制面 PG 并驱动每晚 Schema Drift 哨兵；明确 Apache Ranger 下推仅覆盖 L3 湖仓（Hive/Iceberg/Paimon/Fileset），在线引擎 RLS 由编译器子查询级注入守卫。 |
| **控制面与缓存/事件总线** | **PostgreSQL 16（+ `pgvector`）+ Redis 7.2** | PG 16 / Redis 7.2 | PG 16 承载核心 19 表（`harness_query_execution` 按天分区）+ 增强 13 表（`01_ddl` + `02_ddl`）；Redis 7.2 承载三键合一缓存、分布式 SingleFlight、Lua 并发配额锁、$\le 5$ 万低基数枚举倒排与 Redis Streams 事件总线。 |
| **主力在线与本地计算引擎** | **生产（Phase 1–2）**：**Apache Doris 2.1/3.0**（唯一在线主力）<br>**本地 v1（OrbStack）**：**ClickHouse 24.8**（ARM64 默认） / **Doris 单节点**（`--profile doris`）+ **DuckDB**（单测/沙箱）<br>**OLTP**：**MySQL 8.0 只读从库**（仅 $\le 10$ 万行点查） | 企业集群 / OrbStack 4.3~7.3 GB | **前 6 个月死守 Doris 单主力引擎**，通过 CDC/ETL 汇聚跨源数据，彻底规避早期多引擎联邦与跨库撕裂；Phase 3+ 按 ROI 通过 SPI 逐一接入 ClickHouse 宽表、Spark Kyuubi L3、HBase KV 与 NebulaGraph 有界定点图。 |
| **定时调度与资产化治理** | **生产**：**DolphinScheduler 3.2+ / dbt Core**<br>**本地 v1**：**`PgCronSchedulerAdapter` (APScheduler)** | Git PR 审批流 | 每日 KPI 同步表与认证指标跑批走调度器；**v1–v2 禁止无人审批自动建 Doris Async MV 或改生产调度**，资产晋升一律生成周级收益报告 + SQL/PR 草案经人工审批合入，并配 30 天零命中自动 GC。 |

---

## 三、 `Data_Bot` 完整工程项目目录结构（Monorepo SSOT 布局）

全仓库采用高内聚低耦合的 **单一 Python 核心 + 可插拔扩展环 + 单一契约/配置真源** 结构，彻底消除重复契约：

```text
Data_Bot/
├── CLAUDE.md                                      # 七大工程原则与架构不可逾越红线
├── README.md                                      # 全局 SSOT 总览与交付物权威索引
├── config/                                        # 【全局唯一运行时配置真源】
│   ├── guardrails.yaml                            # 全部车道阈值、SLA、预算、隐私、引擎红线与降级矩阵
│   └── feature_flags.yaml                         # 运行时 Profile、v1 意图面门控与 7 大增强插件开关
├── docs/                                          # 架构、场景、调研与 ADR 裁决文档集
│   ├── architecture/
│   │   ├── 00-master-architecture-blueprint.md    # 总技术架构蓝图、技术栈、目录结构与端到端时序 (v3.0)
│   │   ├── 02-top10-architecture-qa.md            # Top 10+1 核心架构痛点深度方案与工程裁决 (v3.0)
│   │   └── 04-functional-modules-and-verification.md # 核心/插件模块边界、REST/SSE API、L1-L4 验证与分阶段路线 (v3.0)
│   ├── scenarios/
│   │   └── 01-scenarios-and-resource-matrix.md    # 第一性原理、3×Top10 + 引导体验场景、引擎红线与受控资产治理 (v3.0)
│   ├── research/
│   │   └── 03-industry-and-opensource-research.md # 五大标杆拆解与三大开源底座真实工程边界裁决 (v3.0)
│   └── adr/
│       ├── ADR-0002-data-bot-comprehensive-architecture-review.md            # [Accepted & Merged] Multi-Agent 深度评审裁决
│       └── ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md # [Accepted & Merged] 引导体验/治理/插件/本地 v1 规范
├── schemas/                                       # 【全局强类型契约、本体、DAG、DDL 与对抗测试基线】
│   ├── intent/
│   │   └── canonical_metric_query_dsl_v3.schema.json   # v3.0 封闭五步意图与判别联合体 JSON Schema (唯一真源)
│   ├── ontology/
│   │   └── enterprise_domain_ontology_example.yaml     # v3.0 跨部门同词异义本体与修正版权责对账桥 YAML
│   ├── metrics/
│   │   └── multi_stage_weighted_metric_dag.yaml        # v3.0 跨层骨架对齐加权指标 DAG 声明式规范 YAML
│   ├── sql_ddl/
│   │   ├── 01_data_agent_control_plane_ddl.sql         # PG 16 + pgvector 核心控制面 19 张表 (含按天分区与基线/水位/配额表)
│   │   └── 02_data_agent_enhancements_ddl.sql          # PG 16 增强环 13 张表 + Doris/ClickHouse ads_user_kpi_snapshot_d
│   └── testing/
│       └── redteam_and_boundary_acceptance_spec.yaml   # 18 条 CI 必绿对抗红队门禁 + 10 类合成数据陷阱 + L1-L4 门禁
├── contracts/                                     # [实现期] 单一 Pydantic v2 代码真源 (自动导出 JSON Schema 与校验文档)
├── services/                                      # [实现期] Python 3.11+ 模块化单体主干与可插拔扩展环
│   ├── core/                                      # 稳定核心主干 (CI 严禁 import services.extensions.*)
│   │   ├── api/                                   # FastAPI REST & 9 类封闭 SSE 流式网关 + IAM 鉴权中间件
│   │   ├── spi/                                   # 极简 Python Protocol 扩展接口与 ExtensionRegistry
│   │   ├── host_fsm/                              # 确定性 Host FSM、Typed Blackboard、事件总线与 Watchdog
│   │   ├── intent_engine/                         # 因果 2-Stage 五步解析 (日历/槽位/NEOR+ValueLinker/三态门控/DSL v3)
│   │   ├── semantic_compiler/                     # 单趟 SQLGlot IR (对称聚合/NULL防护/SCD2/四重剪枝/子查询级RLS/多方言渲染)
│   │   ├── verification_harness/                  # Gate 1~4 确定性校验栅栏 + 三级 Verifiable Data Receipt
│   │   ├── execution_gateway/                     # QCRG 四级 CBO、三键合一缓存、Redis SingleFlight、KILL QUERY 注册表
│   │   └── sandbox/                               # 无网白名单统计沙箱 (Adtributor / Mix-vs-Rate / Cohort / Waterfall)
│   └── extensions/                                # 7 大可插拔增强插件 (通过 Feature Flag 独立启停与故障隔离)
│       ├── ext_user_memory/                       # [P1] 异步结构化记忆 & 背压控流 RLS-Safe 预热
│       ├── ext_guided_skills/                     # [P2] 数据团队认证引导式 Skill 剧本编排
│       ├── ext_viz_trace/                         # [P3] 渐进式白盒推导链 & 确定性图表/分页表格编译
│       ├── ext_kpi_launchpad/                     # [P4] 可配置一键预计算 KPI 卡片 (<100ms)
│       ├── ext_proactive_insights/                # [P5] 离线 HDBSCAN 行为聚类 & 反疲劳低频主动洞察
│       ├── ext_kpi_scheduler/                     # [P6] 每日定时同步结果表 & 对齐归因
│       └── ext_correction_gov/                    # [P7] 推导链步级纠偏 & 个人/全局四眼审批流
├── infra/                                         # [实现期] 本地 OrbStack 同构环境与混合初始化工厂
│   └── orbstack/
│       ├── docker-compose.orbstack.yml            # 默认 local-lite (CK 4.3GB) / --profile doris (7.3GB) / --profile with-dsh
│       └── bootstrap/                             # 确定性种子数据工厂 (10 陷阱) + 独立非循环 Oracle + Gravitino 纳管脚本
├── packages/                                      # [可选 Profile] Node 22 deepseek-harness 极薄 IM/Web 接入壳
│   └── dsh-gateway/                               # 仅信道接入与卡片渲染，严禁语义决策与跨用户合批
├── web_console/                                   # [实现期] React/Next.js 引导式工作台 (首页KPI/对话推导链/图表/审批台)
└── tests/                                         # [实现期] L1 契约属性单测 + L2 300条独立 Oracle + L3 18条红队 + L4 压测 Chaos
```

---

## 四、 核心端到端工作流与演进流程图（v3.0）

### 4.1 在线主流程：从引导式提问到白盒可信交付（零跨权、零死循环、物理可取消）

```mermaid
sequenceDiagram
    autonumber
    actor User as 业务用户 (销售/商业化/财务/高管)
    participant API as FastAPI 接入 & IAM 鉴权网关
    participant FSM as Core Host FSM (Python 单体)
    participant Ext as 可插拔增强环<br/>(Memory / Skill / Correction / Viz)
    participant Intent as 因果 2-Stage 意图引擎
    participant Comp as 单趟 SQLGlot IR 编译器<br/>(NEOR + Gravitino 单向水位)
    participant Gate as 校验栅栏 (Gate 1~4)<br/>& QCRG 路由网关
    participant OLAP as 主力计算引擎<br/>(生产 Doris / 本地 CK)

    User->>API: POST /api/v1/chat/queries (Accept: text/event-stream, Bearer JWT)
    API->>API: 服务端验签并组装不可篡改 UserSecurityContext<br/>(tenant_id, user_id, rls_scope_hash, clearance)
    API->>FSM: 启动有界会话 (写 PG 分区表 RUNNING + 心跳, 占 Redis Lua 并发槽)

    rect rgb(235, 245, 255)
        Note over FSM,Intent: 阶段一：因果 2-Stage 五步意图解析 + 外围插件软挂载 (超时自动 FAIL_OPEN)
        FSM-.->Ext: Hook_PreStep1: 读个人记忆包 (<50ms, 按 user+rls_scope_hash 隔离)
        FSM->>Intent: Stage A (Call 1 + 确定性日历): Step 1 隔离指代校验 + 绝对时间/同比/财年 + Step 2 意图/domain_intent/未定义常量识别
        FSM-->>User: SSE event: trace_step (1. UNDERSTAND — 大白话摘要 + 可纠偏 step_id)
        FSM-.->Ext: Hook_PostStep2: 匹配认证 Skill (score>=0.75 则进入槽位引导剧本，零旁路复用 Core)
        FSM-.->Ext: Hook_PreStep3: 加载个人/已发布全局结构化纠偏补丁 (严禁覆盖 RLS/Mandatory)
        Intent->>Comp: Stage B (确定性召回 + 条件 Call 2): Step 3 域/MLS 过滤召回 + 负证据 + 低基数/RLS 前缀枚举链接 + 权重枚举核验
        Intent->>Intent: Step 4 校准三态门控 (防 w1 锁死公司级提问, 检测未定义阈值如"及格线") + 粒度检查
        alt gate_decision != AUTO_LOCKED (歧义 / 缺槽 / 超范围 / 粒度不兼容)
            Intent-->>FSM: step5_canonical_dsl = null + ClarificationCard / GuidedFallbackPayload
            FSM-->>User: SSE event: clarification_card (必带可点击替代方案，无死胡同报错)
        else gate_decision == AUTO_LOCKED
            Intent->>Intent: Step 5 签发封闭判别联合体 DSL v3 (仅引用 Step 1/3 校验 ID)
            FSM-->>User: SSE event: trace_step (2. ONTOLOGY_LOCK & 3. FILTER_SECURITY)
        end
    end

    rect rgb(240, 255, 240)
        Note over FSM,Gate: 阶段二：单趟 SQLGlot IR 编译、子查询级 RLS 注入与静态门禁 (Gate 1~3)
        FSM->>Comp: 提交 DSL v3 + UserSecurityContext
        Comp->>Comp: 逐指标核验分区水位与财务锁账 (未就绪则标记 DATA_NOT_READY 严禁填 0)
        Comp->>Comp: 四重物化剪枝 (spec_hash + additivity + watermark + DQC=PASSED, 非可加禁跨粒度上卷)
        Comp->>Comp: 单趟生成对称聚合 CTE + COALESCE NULL 防护 + 半开区间 SCD2 + normalize_weights()<br/>+ FROM 子查询级结构化 RLS / 拆列 CLS / k-匿名 + 支配规则
        Comp->>Gate: Gate 1 (DSL 闭环) + Gate 2 (SQLGlot 代数/分区可推导/安全 Linter) + [慢路径 Gate 3 <400 tok 摘要回译]
        FSM-->>User: SSE event: trace_step (4. PLAN_PRUNE)
    end

    rect rgb(255, 245, 235)
        Note over Gate,OLAP: 阶段三：QCRG 四级 CBO、三键合一缓存/SingleFlight 与物理可取消执行
        Gate->>Gate: 计算三键合一 safe_result_key -> 查 Redis L0 缓存 & 引用计数 SingleFlight (仅同 rls_scope_hash 合并)
        Gate->>Gate: 内存统计初筛 + 灰区限流 EXPLAIN (200ms) -> 判定车道 (L0 / L1 / L2 / L3)
        alt 落入 L3 离线重度批处理 (>10亿行 / >50GB / >60s)
            Gate-->>FSM: 同步拦截！推送引导缩窗或转 Spark/Kyuubi 异步批任务卡片
        else 落入 L1 / L2 在线计算车道
            Gate->>OLAP: 下发 SQL (透传 query_id = trace_id + Workload Group + Session 限额/Spill)
            Note right of OLAP: 若用户点击取消或超时 -> 1s 内下发物理 KILL QUERY {trace_id}
            OLAP-->>Gate: 返回 PyArrow 结果 (超大脱敏结果落加密 Spill 对象存储 15m TTL)
        end
    end

    rect rgb(250, 240, 255)
        Note over Gate,User: 阶段四：Gate 4 分层统计体检 + 确定性图表/凭证交付 + 异步事件沉淀
        Gate->>Gate: Gate 4 分层基线 Z-Score 与业务不变量体检 (冷启动<30点不阻断, MAX_BACKTRACK=0)
        FSM-.->Ext: Hook_PreDeliver: VizCompiler 确定性编译图表 spec + 分页表格 + Next Best Action 芯片
        FSM-->>User: SSE: trace_step (5. VERIFY & 6. RECEIPT) + table_payload + chart_spec + data_receipt + done
        FSM->>FSM: 更新 PG 终态 (DELIVERED_CERTIFIED / EXPLORATORY / PARTIAL) + 释放并发槽
        FSM-->>Ext: 异步发布 QueryExecutedEvent (不含业务明细行) -> 驱动记忆更新与聚类
    end
```

### 4.2 v1 Local-First 混合初始化底座 与 Phase 3+ 受控资产治理/联邦演进图

```mermaid
flowchart LR
    subgraph BOOT["A. v1 Local-First OrbStack 混合初始化闭环 (0 大集群依赖, ~4.3GB 内存)"]
        direction TB
        B1["Stage 1: 确定性合成数据工厂 (RNG_SEED=20261130)<br/>生成 sales / monetization / finance 三域 ~30万行<br/>刻意埋入 10 类代数/权限/口径/异动陷阱"]
        B2["Stage 2: 物理灌库 + 独立非循环 Oracle 固化<br/>写入 mysql-oltp & clickhouse/doris<br/>直接由内存源数据产出 oracle_ground_truth.json"]
        B3["Stage 3: Apache Gravitino 1.0 真实纳管<br/>注册 local_dev_metalake / Catalog / Tags / Watermarks<br/>预置 3 大认证 Skill + 4 类权限账号 + 18 条红队 CI"]
        B1 --> B2 --> B3
    end

    subgraph GOV["B. 受控资产治理飞轮 (Git PR 审批 + 30 天零命中 GC，绝不打崩集群)"]
        direction TB
        G1["1. AST 子图挖掘与统一 MPS 评分<br/>MPS = (Freq_7d × AvgCost × UserSpread_HLL) ÷ (StorageCost × RefreshFreq)"]
        G2["2. 硬护栏前置校验<br/>• 单底表 MV <= 10 & 禁 MySQL JDBC 建高频 MV<br/>• 强制保留底表全部 RLS 列 & 校验基数不反超明细"]
        G3["3. 周级收益提案 + SQL/PR 草案<br/>推送数仓/业务 Owner 人工审批 (v1-v2 严禁自动改生产调度)"]
        G4["4. 7 天回填 DQC 对账 + 四重门禁热挂载<br/>校验数值容差 + spec_hash 注册；连续 30 天零命中自动 GC 回收"]
        G1 --> G2 --> G3 -->|"人工四眼审批合入"| G4
    end

    subgraph FED["C. Phase 3+ 按需扩展：有界跨源联邦协议 (前 6 个月坚持 Doris 单主力)"]
        direction TB
        F1["Step 1: 有界起点图遍历 (NebulaGraph)<br/>带 Tag 限定符 + 去自环 + SAMPLE 防超级节点<br/>(月度全量特征改离线 Spark GraphFrames 落 Doris)"]
        F2["Step 2: HBase 异步点查 (<=1000/批, 并发<=4)<br/>强制校验 rowkey_encoder_spec，绝不全表 Scan"]
        F3["Step 3: 联邦 ID 三档协议 & as-of 对齐<br/>• <=1k: 内联 IN  • 1k~50k: Arrow Flight 临时表<br/>• >50k: 拒绝收窄或转 L3 (影响分母/风控 fail-closed)"]
        F1 --> F2 --> F3
    end
```
