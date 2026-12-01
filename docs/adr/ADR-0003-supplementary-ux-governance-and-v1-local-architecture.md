# ADR-0003：Data_Bot 用户体验增强、治理闭环、可插拔扩展与 v1 本地可验证架构规范

> **组件基线更新（2026-12-01）**：本文中的 PG 16 / Redis 7 / MySQL 8.0 / Doris 3.0 / Gravitino 1.0 / Python 3.11 等版本表述保留为历史评审时点；当前组件基线已由 [`ADR-0004`](ADR-0004-component-baseline-upgrade-2026-12.md) 升级。架构裁决本身不变。

| 项目 | 内容 |
| :--- | :--- |
| **状态** | `Accepted & Merged into v3.0 Baseline`（2026-11-30 已与 `ADR-0002` 一并全量合入主架构文档、配置与 DDL 真源） |
| **日期** | 2026-11-30 |
| **设计定位** | 由独立架构视角加载 `Data_Bot` 全仓库全局上下文所产出的**引导式 UX 增强、双层治理、可插拔 7 插件 SPI 与 v1 本地验证交付蓝图**，现已正式合入 v3.0 全局统一事实来源。 |
| **合并说明** | v2.0 评审期保持存量表只读不改；与 [`ADR-0002`](ADR-0002-data-bot-comprehensive-architecture-review.md) 联合合入 v3.0 时，核心控制面已同步升级为 19 表（[`01_data_agent_control_plane_ddl.sql`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql)），本规范 13 张增量控制面表与分析库快照表已正式落库至 [`02_data_agent_enhancements_ddl.sql`](../../schemas/sql_ddl/02_data_agent_enhancements_ddl.sql)（含 PG 16 分区安全键与逻辑 Trace 引用修正），特性开关落库至 [`config/feature_flags.yaml`](../../config/feature_flags.yaml)。 |
| **核心建筑原则** | **稳定内核 + 可插拔增强环（Core Kernel + Pluggable Enhancement Ring）**：全部 10 项补充能力通过 Feature Flags + Python `Protocol` SPI + 可选 Cordis `Capability Seam` + 领域事件总线挂载在核心主干外围；关闭全部增强插件时，核心 `Intent → Compiler → Verifier → QCRG` 主干仍 100% 独立稳定运行。 |

---

## 0. 全局融合架构总览与不可逾越的公共不变量

本规范在设计上天然兼容两种核心底座形态：① 原始蓝图的 `DSH(Cordis) + Python` 架构（作为可选网关 Profile）；② [`ADR-0002`](ADR-0002-data-bot-comprehensive-architecture-review.md) 强烈推荐的 **v1 单一 Python 3.11 模块化单体 + 单趟 SQLGlot IR 编译器**收敛形态（彻底规避三语言脑裂与 MetricFlow Doris 排异）。所有 10 项补充需求收敛为 **“稳定内核 + 7 个可插拔增强插件 + 本地 OrbStack 同构验证底座”**：

```mermaid
flowchart TB
    subgraph ENTRY["1. 统一引导式接入层 (Web Workbench / 飞书 / 企微 / OpenAPI)"]
        UI_HOME["角色化引导工作台 (Bootstrap API)<br/>一键预计算 KPI 卡片 (场景4A) + 认证技能入口 + 推荐问法"]
        UI_CHAT["对话问数 + 渐进式白盒推导链 (思考链)<br/>+ 步级纠偏入口 + 交互表格与图表 (场景3/6)"]
        UI_SUB["每日定时 KPI 同步表与对齐归因看板 (场景5)"]
        UI_INSIGHT["低频高价值主动洞察 Feed & IM 交互卡片 (场景4B)"]
        UI_GOV["个人记忆管理 & 全局记忆四眼审批台 (场景6)"]
    end

    subgraph CORE["2. 稳定核心主干 (Core Kernel — 严禁反向依赖任何增强插件)"]
        AUTH["Zero-Trust IAM 鉴权网关<br/>产出不可篡改 UserSecurityContext"]
        FSM["Host FSM + Typed Blackboard<br/>(v1 推荐单一 Python 进程内模块；DSH 节点可选外挂)"]
        INTENT["因果式意图与本体解析引擎<br/>Hook_PreStep1 / Hook_PostStep2 / Hook_PreStep3"]
        COMPILER["确定性语义编译器 (单趟 SQLGlot IR / DAG Compiler)<br/>+ 结构化子查询级 RLS/CLS/k-匿名注入"]
        VERIFIER["确定性验证栅栏 (Gate 1~4) + 可验证数字凭证"]
        QCRG["QCRG 四级 CBO 网关 + 物理 KILL QUERY 取消<br/>RLS-Safe Cache & Redis SingleFlight"]
    end

    subgraph PLUGINS["3. 可插拔增强环 (Pluggable Enhancement Ring — SPI + Feature Flags + 故障隔离)"]
        P_MEM["[P1] ext_user_memory<br/>异步记忆 & 高频预热 (场景1)<br/>Policy: FAIL_OPEN (50ms)"]
        P_SKILL["[P2] ext_guided_skills<br/>数据团队认证技能 & 槽位引导 (场景2)<br/>Policy: FAIL_OPEN (150ms)"]
        P_VIZ["[P3] ext_viz_trace<br/>白盒推导链 & 确定性图表编译 (场景3)<br/>Policy: FAIL_OPEN (100ms)"]
        P_KPI["[P4] ext_kpi_launchpad<br/>可配置一键预计算 KPI 卡片 (场景4A)<br/>Policy: ISOLATED (100ms)"]
        P_INSIGHT["[P5] ext_proactive_insights<br/>异步聚类 & 反疲劳主动洞察 (场景4B)<br/>Policy: ASYNC_ISOLATED"]
        P_SCHED["[P6] ext_kpi_scheduler<br/>每日同步物化表 & 对齐归因 (场景5)<br/>Policy: ASYNC_ISOLATED"]
        P_CORR["[P7] ext_correction_gov<br/>步级纠偏 & 双层审批治理 (场景6)<br/>Policy: 读FAIL_OPEN / 写FAIL_CLOSED"]
    end

    BUS[["领域事件总线 (Redis Streams / Outbox)<br/>QueryExecuted / PartitionReady / RuleChanged / AuthChanged"]]

    subgraph STORE["4. 控制面、元数据与计算底座 (PG 16 核心19表 + 增强13表 + 分析快照表)"]
        PG[("PostgreSQL 16 + pgvector<br/>核心19表 (01_ddl) + 增强13表 (02_ddl: mem_*/skill_*/ux_*/sched_*/gov_correction_*)")]
        REDIS[("Redis 7.2<br/>RLS-Safe Cache / SingleFlight / 低基数枚举索引 / Streams")]
        GRAV["Apache Gravitino 1.0 (单向物理元数据真源)<br/>Metalake / Catalog / Tags / Policies / Watermarks"]
        OLAP[("计算与每日物化存储 (含 ads_user_kpi_snapshot_d)<br/>生产: Apache Doris | v1本地: OrbStack 同构拓扑 (场景8)")]
    end

    ENTRY --> AUTH
    AUTH --> FSM
    AUTH --> P_KPI & P_SCHED & P_INSIGHT & P_CORR
    FSM --> INTENT --> COMPILER --> VERIFIER --> QCRG --> OLAP

    P_MEM -.->|"Hook_PreStep1 (Soft Prior)"| INTENT
    P_SKILL -.->|"Hook_PostStep2 (Playbook Routing)"| INTENT
    P_SKILL -->|"零旁路复用 Core 编译执行"| COMPILER
    P_CORR -.->|"Hook_PreStep3 (Bounded Patch)"| INTENT
    P_VIZ -.->|"Hook_Trace & Render"| FSM

    FSM -->|"Publish"| BUS
    P_CORR -->|"RuleChanged"| BUS
    GRAV -->|"PartitionReady"| BUS
    BUS --> P_MEM & P_KPI & P_INSIGHT & P_SCHED
    P_KPI & P_SCHED -->|"低优队列复用 Core"| COMPILER
    PLUGINS <--> PG & REDIS
    CORE <--> PG & REDIS & GRAV
```

### 全局公共不变量（系统性免疫 ADR-0001 / ADR-0002 全部 P0 陷阱）
1. **统一权限与版本安全复合键**：全系统的缓存、记忆预热、预计算 KPI 卡片与每日定时快照必须共用唯一确定性 Key 生成函数：
   ```text
   rls_scope_hash = sha256(canonical_json_sorted_keys_and_arrays(user_security_context.rls_org_scope))
   safe_result_key = sha256(
       tenant_id || canonical_dsl_hash || rls_scope_hash ||
       str(sensitivity_clearance) || metric_spec_hash || data_watermark || engine_id
   )
   ```
2. **统一封闭 URI 与结构化 JSONB**：指标 `metric://{domain}/{code}@v{major}`、维度/客群统一 `dim://{domain}/{code}`、技能 `skill://{domain}/{code}@v{major}`；全部过滤补丁、Skill 槽位与 KPI 配置使用封闭 `JSONB`（`schema_version` + `additionalProperties: false`），**零 SQL 字符串模板插值**。
3. **四重物化准入与严禁静默填 0**：命中任何预热缓存/KPI 卡片/日快照前必须校验 `spec_hash_eq AND additivity_compatible AND watermark_ok AND dqc_status == 'PASSED'`；分区或财务账期未就绪一律标 `PARTIAL_NOT_READY` 且数值严格保持 `NULL`，**禁止填 0 或返回过期值**。
4. **合并状态说明**：`ADR-0002` 第 4.1 节的 6 项 P0 契约修补与本规范 10 项补充能力已于 v3.0 同步合入主线，全部配置、契约、DDL 与红队门禁已实现全局单一真源对齐。

---

## 场景 1：异步用户记忆与高频关注点预处理（Async User Memory & Pre-Processing）

### 1.1 设计目标与三条安全红线
真实企业用户 70%+ 的问数聚焦在固定的管辖大区、核心 KPI、常用下钻维度与个人口径偏好上。本模块采用 **“在线极速软注入（<10ms）+ 离线事件驱动增量记忆与受控预热”**，在显著降低交互延迟与打字负担的同时死守三条红线：
1. **严苛三维隔离**：全部个人记忆与预热缓存按 `(tenant_id, user_id, rls_scope_hash, sensitivity_clearance)` 严格隔离。一旦 IAM 同步检测到用户转岗/权变，发射 `UserSecurityContextChangedEvent`，立即作废旧 `rls_scope_hash` 下的上下文包与预热缓存，**绝无跨用户/跨区域串权**。
2. **软先验不越权（Soft Prior Only）**：个人记忆仅向 Step 1~3 提供候选排序加权、常用维度推荐与高管默认主口径偏好，**严禁绕过** Step 3 枚举验真、Step 4 跨部门粒度校验、MLS/RLS/CLS 策略，且单域历史记忆不能单独触发公司级问题的 `AUTO_LOCK`。
3. **全程白盒可干预**：任何被采纳的个人记忆必须在白盒推导链 `STEP_UNDERSTAND` 明确标出，并提供“忽略记忆重新计算”开关与个人记忆 CRUD 管理页。

### 1.2 结构化用户记忆模型（杜绝非结构化碎片污染上下文）
存储于增量表 `mem_user_profile_item`，仅允许三类强类型结构化记忆：
- **`METRIC_ENTITY_AFFINITY`（高频指标/维度/客群亲和度）**：异步按 14 天半衰期指数衰减累计 `decayed_score = Σ exp(-ln(2)/14 * Δdays)`，提炼 Top-10 常用指标与维度。
- **`DEFAULT_PREFERENCE`（确定性个人偏好）**：如高管设定的默认对账口径（`default_domain_override: "finance"`，根治高管每问必弹口径卡片的疲惫）、默认对比周期（`YOY/MOM`）、默认图表类型。
- **`HIGH_FREQ_WATCH_TEMPLATE`（高频参数化问数模板）**：剥离具体日期后的 `canonical_dsl_template`（仅限认证 `TIER_A` 指标），当 14 天内查询频次 ≥ 3 且均通过 Gate 1~4 时自动进入受控预热候补池。

### 1.3 异步记忆提取与分区驱动预热流程

```mermaid
sequenceDiagram
    autonumber
    participant Core as Core FSM (在线主链路)
    participant Bus as Event Bus (Redis Streams)
    participant MemW as Async Memory Worker<br/>(低优异步消费者)
    participant PG as PG 16 (mem_user_profile_item)
    participant PreW as Pre-Warm Worker<br/>(受控配额与背压池)
    participant Redis as Redis 7 (Context Pack & Tier-0 Cache)
    participant QCRG as QCRG (空闲低优队列)

    Note over Core,Redis: 【在线路径：严格 <10ms 读取，超时 50ms 自动 FAIL_OPEN】
    Core->>Redis: GET mem:ctx:{tenant}:{user_id}:{rls_scope_hash}:{clearance}
    Redis-->>Core: 返回紧凑 PersonalContextPack (<400 Tokens)
    Core->>Core: 执行标准意图解析 -> 编译 -> 验证 -> 执行 -> 交付
    Core-->>Bus: 异步发布 QueryExecutedEvent (仅含结构化 DSL/URI，不含业务明细)

    Note over Bus,PG: 【异步路径 A：增量偏好更新与高频模板提炼】
    Bus->>MemW: 消费 QueryExecutedEvent
    MemW->>PG: 幂等更新衰减分 & 统计参数化模板 14d 频次
    MemW->>Redis: 重编译紧凑 PersonalContextPack 并回写 (TTL 15m)

    Note over Bus,QCRG: 【异步路径 B：分区就绪驱动的 RLS-Safe 语义缓存预热】
    Bus->>PreW: 消费 PartitionReadyEvent (watermark 推进) 或晨间定时窗口 (07:30)
    PreW->>PG: 拉取受影响指标关联的活跃用户 Top-N (N<=5) Watch Templates
    loop 逐用户核验最新 IAM 权限 & 集群 CPU 水位
        alt 集群 CPU > 60% 或用户配额耗尽
            PreW->>PG: 写入 mem_prewarm_task_log (status=SKIPPED_BACKPRESSURE)
        else 水位安全且权限有效
            PreW->>QCRG: 提交 DSL (强制带最新 rls_scope_hash + clearance + spec_hash + watermark)
            QCRG-->>PreW: 返回验证通过的结果集
            PreW->>Redis: SET cache:{safe_result_key} = {payload, watermark, spec_hash, receipt}
        end
    end
```

### 1.4 预热防反噬护栏与降级策略
- **硬性背压**：单用户最多预热 Top-5 高频模板；全局预热并发上限 $\le 2$；实时探测 OLAP 集群水位，**CPU > 60% 自动暂停退避**，绝不抢占早高峰在线算力。
- **降级**：`ext_user_memory` 策略为 `FAIL_OPEN`（超时 50ms）；异常时直接跳过记忆注入，回执标注 `degradations: ["MEMORY_SKIPPED"]`。

---

## 场景 2：面向非技术用户的引导式分析与数据团队认证技能框架（Guided Analytics & Curated Skills）

### 2.1 核心价值
业务人员通常没有严谨的数仓背景，习惯用目标导向的模糊语言提问（“华东最近营收怎么掉了？”“新客留存好不好？”“毛利为什么变薄了？”）。本模块通过 **数据团队编写并认证的声明式分析技能（Analytical Skills，`skill://{domain}/{skill_code}@v{major}`）**，将资深数据分析师的诊断方法论固化为 **“槽位引导表单 + 多步参数化确定性 DSL 剧本 + 沙箱白名单归因 + 商业结论合成”**，在不要求用户懂 SQL/维表的前提下稳定交付专业级归因报告。

### 2.2 数据团队三大标杆认证 Skill 规范

| Skill URI | 典型模糊触发问法 | 引导与默认值槽位 (`slot_schema`) | 多步参数化执行剧本 (`playbook_dag_json`) | 确定性归因算子 (`attribution_config`) |
| :--- | :--- | :--- | :--- | :--- |
| **`skill://sales/revenue_drop_diagnosis@v1`** | “华东最近营收怎么掉了？”“上月业绩下滑原因是什么？” | `target_metric`（默认本域 `net_revenue`）、`time_window`（默认近7天 vs 上周同期）、`scope_filters`（可选大区/行业）、`drill_dims`（默认大区/行业/客群） | ① 基期/现期总览 DSL → ② 显著性波动检查 → ③ 按 `attribution_tree` 并行扇出 4 维切片 DSL（限 `<=12` 条）→ ④ 无网沙箱跑白名单归因 → ⑤ 查跌幅 Top-10 客户清单 | **`ADTRIBUTOR_SURPRISE`**（JS 散度 Surprise + 解释力排序，锁定 Top-3 根因切片） |
| **`skill://ops/cohort_retention_playbook@v1`** | “最近新客留存怎么样？”“各渠道拉新质量如何？” | `cohort_event`（默认首单）、`cohort_grain`（周/月）、`periods`（默认 6 期）、`segment_dim`（渠道/行业） | ① 同期群留存三角矩阵 DSL（强制走非可加基线，严禁从细粒度 MV 二次汇总）→ ② 渠道分层对比 DSL → ③ 沙箱计算留存衰减斜率与拐点 | **`COHORT_CURVE_DRIFT`**（识别异常断崖期与渠道留存剪刀差） |
| **`skill://finance/margin_bridge_review@v1`** | “毛利率为什么下降了？”“各部门收入口径差异怎么对齐？” | `accounting_period`（强制校验锁账状态）、`bridge_type`（毛利拆解 / 跨部门对账桥）、`product_line`（可选） | ① 收入/成本/毛利率基期现期 DSL（遵循 `per_metric_time`，未锁账则显式 ABSTAIN）→ ② 品类结构 × 单品毛利双维切片 → ③ 对账桥调节项拉取 → ④ 沙箱桥接分解 | **`MIX_VS_RATE_SHIFT` + `WATERFALL_BRIDGE`**（严格拆解费率效应 vs 结构效应，加总偏差 `< 1e-6`） |

### 2.3 引导式槽位填充与有界执行状态机（Guided Skill FSM）

```mermaid
stateDiagram-v2
    [*] --> SKILL_MATCH : Step2 输出意图或模糊触发命中认证 Skill
    SKILL_MATCH --> CORE_FALLBACK : 最高分 < 0.75 或无 MLS 权限 (平滑退回标准流程)
    SKILL_MATCH --> SLOT_CHECK : 命中认证 Skill (score >= 0.75)

    SLOT_CHECK --> GUIDED_SLOT_FILLING : 缺失必填槽位 或 跨部门口径歧义
    GUIDED_SLOT_FILLING --> SLOT_CHECK : 用户点选引导表单 / 点击[按推荐默认值一键分析]
    GUIDED_SLOT_FILLING --> CANCELLED : 用户主动取消 或 会话超时

    SLOT_CHECK --> PLAYBOOK_COMPILE : 全部槽位通过 Step3 枚举链接 & 封闭 Schema 校验
    PLAYBOOK_COMPILE --> PLAYBOOK_EXEC : 生成 N 条受控 DSL (N <= 12)<br/>每条强制过 Gate 1/2 + 结构化 RLS/CLS + QCRG

    PLAYBOOK_EXEC --> PARTIAL_CHECK : 部分切片未就绪/超时 (严禁填 0)
    PLAYBOOK_EXEC --> SANDBOX_ATTR : 全部必需切片完成 (Arrow 挂载无网沙箱)
    PARTIAL_CHECK --> SANDBOX_ATTR : 仅影响可选下钻维 -> 标注 PARTIAL 继续归因
    PARTIAL_CHECK --> ABSTAINED : 影响核心分母或财务未锁账 (fail-closed)

    SANDBOX_ATTR --> NARRATIVE_BUILD : 平台白名单纯 Python 统计函数算归因 (零 LLM 口算!)
    NARRATIVE_BUILD --> DELIVERED : 1 次 LLM 商业叙述 + VizCompiler 图表 + 白盒推导链
    DELIVERED --> [*]
    ABSTAINED --> [*]
    CANCELLED --> [*]
```

### 2.4 严苛的 DRY 与零旁路安全契约
- **严禁 Skill 内嵌裸 SQL**：Playbook 节点只能声明参数化 `CanonicalMetricQueryDSL` 模板，运行时 100% 复用 Core Kernel 的编译器、Gate 1/2/4 与 QCRG（自然继承全部 RLS/CLS/k-匿名、四级 CBO 与 SingleFlight）。
- **严禁 LLM 在沙箱自由写归因算法**（呼应 `ADR-0002` P0-4）：沙箱仅允许调用平台经 TDD 审计的白名单统计函数（`adtributor`、`mix_vs_rate`、`cohort_drift`、`waterfall_bridge`），杜绝自由脚本静默算错。
- **有界执行预算**：单次 Skill 硬上限 `max_subqueries <= 12`（受用户并发配额记账约束）、`max_llm_calls <= 2`、`playbook_deadline_ms <= 15000`，支持中途一键取消联动底层 `KILL QUERY`。

---

## 场景 3：建立信任的呈现链路 — 白盒推导链（思考链）+ 溯源归因 + 交互式表格与图表

直接暴露原始 LLM 思维链（Raw CoT）既冗长又易泄露幻觉与物理表细节；只吐一个冰冷数字则让业务人员不敢拿去汇报。本架构设计 **三层渐进式信任披露管线（Progressive Disclosure Pipeline）**，所有结构化推导与图表均由确定性程序产出（**0 额外 LLM Token 成本**）。

### 3.1 Layer 1：确定性白盒推导链（Structured Execution & Derivation Trace）
由 Host FSM 在执行阶段通过 SSE 实时逐帧推送，业务默认看到**大白话商业语言**，研究员/研发可展开看技术细节；每个可干预节点自带唯一 `step_id`，直接绑定场景 6 步级纠偏入口：

| 固定阶段 (`step_code`) | 确定性数据源 | 默认大白话展示（面向业务用户） | 可展开技术审计细节（面向研究员） | 支持点击“纠偏此步” |
| :--- | :--- | :--- | :--- | :---: |
| `1. UNDERSTAND` | Step 1 + `MemoryProvider` | “已理解您的提问：查 **2026年10月（自然月）** 同比数据；已应用个人偏好【默认销售部口径】” | 还原问句、时间区间、日历类型、`comparison_offset`、应用的 `memory_item_id`（可一键忽略重算） | ✅ |
| `2. ONTOLOGY_LOCK` | Step 3 + Step 4 | “采用 **销售部【净收入】** 口径（签约合同额 − 折扣 − 撤单） `[一键切换商业化/财务口径]`” | `metric_uri@vN`、三态门控得分差 $\Delta$、同义词命中与负证据 | ✅ |
| `3. FILTER_SECURITY` | Step 3 + `SecurityInjector` + `CorrectionResolver` | “已筛选：化妆品及个护（由‘美妆’匹配）、已自动剔除测试/刷单；按您权限仅统计【华东大区】” | 枚举链接映射表、表级 `mandatory_filters`、应用的个人/全局 `correction_rule_id`、生效 RLS 摘要 | ✅（仅业务过滤，安全策略不可纠偏） |
| `4. PLAN_PRUNE` | `Compiler` + `QCRG` | “已命中预汇总层快速查询，数据截至 **昨晚 23:59**（耗时 180ms）” | 剪枝决策与理由、`spec_hash`、逐指标分区水位 `watermark`、命中车道（L0/L1/L2）与缓存标志 | ✅（仅反馈时态 `AS_WAS/AS_IS` 偏好） |
| `5. COMPUTE_VERIFY` | `VerificationHarness` | “已完成防重复计算校验与统计合理性核验（全部通过）” | 对称聚合确认、What-if 实际生效权重向量、Gate 1~4 逐项结果（`PASS/WARN/NOT_RUN`） | ❌（只读审计） |
| `6. RECEIPT_VERDICT` | `ReceiptEmitter` | **认证徽章**（`黄金认证 Certified` / `探索态 Exploratory` / `部分就绪 Partial`）+ 一键复制数字凭证 | `receipt_id`、`result_hash`、完整血缘与降级标注 `degradations[]` | ❌（可点踩反馈或转专家） |

### 3.2 Layer 2：溯源归因与用户能力增强卡片（Source Lineage & Attribution Card）
- **业务口径教育卡**：自动附带“业务公式大白话 + 简化血缘链（如 `订单明细 → 销售汇总表`）+ 指标负责人 + 与兄弟部门口径核心差异一句话提示”，帮助非技术用户在日常查数中逐步掌握企业经营口径。
- **量化归因卡 + 下钻芯片（Next Best Action）**：涉及同环比波动或技能诊断时，结构化输出 Top-K 贡献切片（`dim_uri`, `dim_label`, `delta_value`, `contribution_pct`, `drill_down_dsl`），并在结果底部固定生成 3 个可点击的**下一步分析建议芯片**，把用户自然引导进确定性覆盖区。

### 3.3 Layer 3：确定性图表与交互表格编译器（Deterministic Viz & Table Compiler）
严禁 LLM 裸写 ECharts/Vega-Lite JSON。`VizCompiler` 作为纯函数确定性模块，基于结果集形态编译标准前端规范：

| 结果集形态 (`query_shape`) | 自动匹配图表 | 标准输出协议 | 交互表格与受控导出 (`table_payload`) |
| :--- | :--- | :--- | :--- |
| 单值/多指标标量（含同环比） | KPI Stat Card + 同环比徽章 | `kpi_card_spec` | 指标摘要行 + 单位/小数精度格式化 |
| 1 时间维 × 1~4 指标 | 折线图 / 双轴图（对比期虚线） | `echarts_v5` / `vega_lite_v5` | 按时间倒序分页表（默认 50 行/页） |
| 1 分类维（基数 $\le 30$）× 1~2 指标 | 水平排序柱状图 + 帕累托累计线 | `echarts_v5` | 行点击绑定 `drill_down_dsl_template` |
| 2 分类维 / 同期群留存 | 矩阵热力图 / Cohort Triangle | `echarts_v5` (`heatmap`) | 交互透视表 + 异常单元格高亮 |
| 异动归因 / 跨部门对账桥 | 瀑布桥图（Waterfall Bridge） | `echarts_v5` (`waterfall`) | 调节项逐项明细 + 占比 + 残差校验提示 |
| 实体 360 画像 / 多子指标健康分 | 雷达图 + 指标卡片组 | `echarts_v5` (`radar`) | 子指标得分 + 权重滑块（一键触发 What-if） |
| 大结果集（$>500$ 行） | Top-K 聚合图 + 服务端游标分页表 | `echarts_v5` + 加密 `spill_export_token` | 导出 CSV/Excel 强制二次鉴权、附带权限水印、受最大行数上限与 CLS 脱敏约束 |

---

## 场景 4：体验增强 — 可配置一键预计算 KPI 卡片 + 异步聚类与低频主动洞察

### 4.1 4A：可配置高频 KPI 预计算卡片工作台（P95 < 100ms，0 LLM 成本）
针对 70% 业务人员早会前反复查固定核心指标的惯性场景，无需每日打字重问：
- **三层配置范围**：支持域管理员配置部门看板卡（`DOMAIN`）、团队负责人配置团队卡（`TEAM`）、个人一键将满意对话结果置顶为个人卡（`PERSONAL`）；创建卡片时强制经 Gate 1/2 校验封闭 `CanonicalMetricQueryDSL`（仅允许 `TIER_A` 指标）。
- **RLS-Safe 分层预计算机制（杜绝跨权广播 & 权限组合爆炸）**：
  1. **共享组织域去重物化**：由 `PartitionReadyEvent` 或晨间 Cron 触发，对活跃部门/团队卡片按活跃用户去重后的 `rls_scope_hash` 集合（通常 10~50 个独立区域/战队权限域）批量计算，落 `ux_kpi_card_snapshot` 并同步回填 Redis（Key 严格为 `kpi_card:{card_id}:{rls_scope_hash}:{clearance}:{spec_hash}:{watermark}`）。
  2. **长尾个性权限按需预热**：非常规组合权限不盲目全量预算，首次访问走 L1 计算并写回 RLS-Safe 缓存。
- **Card-to-Chat 无缝衔接**：用户打开工作台直接批量读缓存，`<100ms` 呈现最新值、同环比、Sparkline 趋势与白盒水印；点击卡片【深度追问】自动将该卡片的 DSL 与结果装载为对话首轮上下文。

### 4.2 4B：异步行为记忆聚类与低频高价值主动洞察推送

```mermaid
flowchart LR
    I1["1. 按租户×域×密级严格分桶采集<br/>(harness_query_execution + mem_user_profile_item)"]
    I2["2. 低峰离线行为聚类 (日/周)<br/>对 (metric_uris, dim_uris, filter_sig)<br/>做 HDBSCAN 聚类 -> 挖掘团队新兴关注热点"]
    I3["3. 分层统计学异常与漂移检测<br/>• 冷启动硬门禁: history_points >= 30<br/>• 按 (metric, grain, filter, dow/dom) 做 STL 季节分解<br/>• 仅保留 p < 0.01 且业务绝对波动 > 最小阈值"]
    I4["4. 确定性预归因补全 (硬门禁)<br/>强制调用白名单 Adtributor / Mix-vs-Rate<br/>无明确 Top-K 根因解释的裸告警一律丢弃!"]
    I5["5. 综合价值打分与反疲劳门控<br/>• Score = Impact × Sig × Novelty × UserRel<br/>• 频控上限: 每日 <= 1条 Digest / 每周主动推 <= 3条<br/>• 同根因 72h 去重 + 尊重用户 Mute 静默规则"]
    I6["6. 按接收者 RLS 裁剪 & 低频多端触达<br/>Web Insights Feed / 飞书 / 企微交互卡片<br/>(附 [一键深挖] & [有用/不再提醒] 闭环)"]

    I1 --> I2 --> I3 --> I4 --> I5 --> I6
```

- **绝对防越权与防骚扰**：每条洞察生成时锁定 `rls_scope_hash` 与 `min_clearance`，绝不将全公司异常推给仅限单一区域的员工；所有触达与静默记录落 `ux_insight_user_delivery`，宁缺毋滥。

---

## 场景 5：每日定时同步 KPI 结果表与对齐归因（Scheduled Daily KPI Sync + Aligned Attribution）

### 5.1 双层结果存储设计（同步落专用结果表 + 毫秒级对齐看板）
满足用户/团队订阅固定偏好指标、每日定时计算写入专用结果表并自动附带对齐归因：
1. **分析库专用每日同步结果表（`ads_user_kpi_snapshot_d`）**：部署于主力分析引擎（生产 Apache Doris，v1 本地 ClickHouse/Doris/PG 分析 Schema），按 `biz_date` 分区、`(tenant_id, subscription_id, rls_scope_hash, metric_uri)` 排序，既支撑跨月历史趋势分析，也可直接供下游 BI 或导出复用。
2. **控制面订阅与快照索引表（`sched_kpi_subscription` + `sched_kpi_snapshot_d`）**：部署于 PostgreSQL 16，与分析结果表原子幂等同步写入当日值、同环比（DoD/WoW/MoM/YoY）、对齐的 Top-K 归因 JSONB 及白盒凭证，保证 Web/IM 晨报打开 **P95 < 120ms、0 LLM 成本**。

### 5.2 每日定时同步与对齐归因端到端流程（含计算期与读取期双重权限校验）

```mermaid
sequenceDiagram
    autonumber
    participant Sched as SnapshotScheduler<br/>(生产: DolphinScheduler / v1: APScheduler)
    participant IAM as IAM / sys_user_context
    participant Core as Core Compiler + Gate 1/2/4 + QCRG
    participant Attr as AttributionEngine<br/>(白名单 Adtributor / Mix-vs-Rate)
    participant DW as 分析库专用结果表<br/>(ads_user_kpi_snapshot_d)
    participant PG as 控制面快照表<br/>(sched_kpi_snapshot_d)
    participant Notify as Web / 飞书 / 企微推送

    Sched->>Sched: Cron 触发或监听 PartitionReadyEvent (生成 idempotency_key)
    Sched->>IAM: 【计算期强制权限重验】拉取最新 is_active / rls_scope / clearance
    alt 订阅者离职 或 失去目标指标 MLS 权限
        Sched->>PG: 将订阅置为 SUSPENDED_AUTH_REVOKED 并通知管理员 (绝不沿用旧权限跑数!)
    else 权限有效 (若调岗则绑定最新 rls_scope_hash)
        Sched->>Core: 逐指标核验分区水位与财务锁账状态 (per_metric_time)
        alt 分区未就绪 / 账期未锁
            Sched->>PG: 写 run_status=PARTIAL_NOT_READY, metric_value=NULL (严禁填 0!)
        else 分区就绪 & DQC=PASSED
            Core-->>Sched: 返回当日值 + DoD/WoW/MoM/YoY 对比值 + lineage_receipt
            Sched->>Core: 按 attribution_tree 并行拉取基期/现期维度切片
            Core-->>Attr: 传 Arrow 切片 (仅白名单确定性统计函数)
            Attr-->>Sched: 返回对齐归因 JSON (绝对差额与贡献度加总严格等于总变动)
            Sched->>DW: 幂等写入/覆写 biz_date 分区结果行
            Sched->>PG: 原子 Upsert 快照+归因+spec_hash+watermark (按 idempotency_key)
            Sched->>Notify: 推送晨报对齐卡片 (用户点开时【读取期二次校验 RLS】)
        end
    end
```

### 5.3 读取期 RBAC/RLS 铁律
- **个人订阅**：读取接口强制校验 `requester.user_id == sub.owner_user_id AND requester.rls_scope_hash == snap.rls_scope_hash`；用户转岗后旧区域历史快照自动不可读，防止越权回看前部门数据。
- **团队订阅**：后台按团队成员去重后的 `rls_scope_hash` 分片物化；读取接口按调用者实时 `(rls_scope_hash, clearance)` 精确过滤，确保千人千面零越权。

---

## 场景 6：推导链步级纠偏入口与双层记忆治理（Inline Correction & Dual-Tier Approval）

### 6.1 步级纠偏入口与不可逾越的安全边界
业务用户或数据研究员在场景 3 白盒推导链的任意可编辑节点点击【纠偏此步】，通过 `POST /api/v1/executions/{trace_id}/corrections` 提交**封闭结构化补丁**（严禁自由文本/自由 SQL）：
- **封闭纠偏类型（5 类）**：`SYNONYM_MAPPING`（黑话/别名映射）、`METRIC_DISAMBIGUATION`（默认口径偏好）、`FILTER_BINDING_FIX`（枚举值或业务过滤修正）、`SEGMENT_OR_DIM_FIX`（客群/维度修正）、`TEMPORAL_POLICY_PREF`（SCD2 `AS_WAS/AS_IS` 偏好）。
- **硬安全门禁（Safety Boundary Validator，`FAIL_CLOSED`）**：
  1. 任何纠偏**绝对禁止**移除、弱化或绕过 `sec_access_policy`（RLS/CLS/MLS/k-匿名）及表级安全/反欺诈 `mandatory_filters`——一旦触碰立即返回 `403 ERR_CORRECTION_SAFETY_VIOLATION` 并记录安全审计；
  2. 补丁中所有 `field_uri` 与枚举值必须 100% 存在于 Gravitino Schema 与枚举验证源中，否则返回 `422 ERR_CORRECTION_VALUE_UNVERIFIED`。

### 6.2 双层记忆治理状态机（个人即刻隔离 vs 全局四阶严审）

```mermaid
stateDiagram-v2
    [*] --> SUBMITTED : 用户/研究员在推导链 step_id 点击[纠偏此步]
    SUBMITTED --> REJECTED_SAFETY : 触碰 RLS/CLS/MLS/反欺诈底线 或 Schema 验真失败 (403/422)
    SUBMITTED --> PERSONAL_ACTIVE : 通过安全与契约校验<br/>立即写入 gov_correction_rule (scope=PERSONAL, v1)<br/>仅对当前 user_id + rls_scope_hash 生效，完全可逆

    PERSONAL_ACTIVE --> PERSONAL_DISABLED : 用户一键停用/删除/回滚
    PERSONAL_ACTIVE --> NOMINATED : 点击[提名为团队/全局标准]

    state "Global / Team 严格多阶段审批工作流 (彻底堵死 ADR-0001 P1-8 专家后门)" as GLOBAL_FLOW {
        NOMINATED --> OWNER_REVIEW : 路由至领域数据研究员 / 指标 Owner
        OWNER_REVIEW --> REJECTED_REVIEW : 属个人习惯或口径不合理 -> 驳回 (保留个人层生效)
        OWNER_REVIEW --> AUTOMATED_GATES : Owner 初审通过并规范化结构化补丁

        AUTOMATED_GATES --> GATE_FAILED : ① 受影响指标独立 Golden 回归不通过 OR<br/>② 近 7 天历史日志 Shadow Diff 冲击超阈值
        GATE_FAILED --> OWNER_REVIEW : 退回修正
        AUTOMATED_GATES --> STEWARD_SIGNOFF : Golden 回归通过 + Shadow Diff 报告齐备

        STEWARD_SIGNOFF --> REJECTED_STEWARD : 数据治理主管 / Manager 否决
        STEWARD_SIGNOFF --> PUBLISHED : 强制四眼原则 (approver_id != submitter_id)<br/>版本化发布 + 记录 rollback_target_rule_id<br/>发射 OntologyOrRuleChangedEvent 精准失效缓存
    }

    PUBLISHED --> ROLLED_BACK : 线上发现异常 -> 一键回滚至旧版 + 精准清缓存
```

### 6.3 确定性冲突消解优先级（纯函数合并）
`强制安全策略 (RLS/CLS/MLS/Mandatory) [不可覆盖]` > `本轮用户显式口头声明 (w2)` > `个人生效纠偏 (PERSONAL, 最新版本)` > `团队/全局已发布标准 (TEAM/GLOBAL, 已认证版本)` > `默认本体定义`。每次命中的 `correction_rule_id` 强制写入推导链与 `lineage_receipt`。

---

## 场景 7：面向长期演进的可插拔架构设计（Pluggable Extension Seams & SPI）

为保证 Memory、Skills、Scheduler、Proactive Insights、Visualization、Correction 任意模块未来**独立插拔、独立重构或整体替换**时核心主干 **0 侵入修改**（OCP + DIP + ISP），定义统一扩展边界：
1. **Python 核心 SPI 层（`services/core/spi/`）**：Core Kernel 只依赖极简 `typing.Protocol` 接口与 `ExtensionRegistry`；每个扩展模块作为独立子包（`services/extensions/ext_*`）通过 EntryPoint 注册，启动期校验契约与 Feature Flag（`config/feature_flags.yaml`）；CI 静态导入规则**禁止 `core/` 反向 import 任何 `extensions/` 代码**。
2. **可选 Cordis 网关对齐层（`packages/dsh-ext-*`）**：若生产启用 `deepseek-harness` 接入壳，每个前端/信道增强同样封装为独立 Cordis Plugin，通过 `ctx.inject()` 声明挂载，不在 `dsh-data-router` 写硬编码分支。
3. **事件总线解耦**：在线链路仅发射精简领域事件，异步增强模块通过订阅事件驱动，绝不在同步关键路径上串行调用重型离线逻辑。

### 插件挂载点与故障隔离韧性矩阵（对齐 [`config/feature_flags.yaml`](../../config/feature_flags.yaml)）

| 插件模块 | 接入挂载点 / 通信方式 | Feature Flag (`config/feature_flags.yaml`) | 超时上限 | 故障策略 (`failure_policy`) | 降级行为（严格满足 POLA） |
| :--- | :--- | :--- | :---: | :--- | :--- |
| `ext_user_memory` (`[P1]`) | `Hook_PreStep1` + 订阅 `QueryExecuted` / `PartitionReady` | `extensions.ext_user_memory.enabled` | 50 ms | **`FAIL_OPEN`** | 跳过记忆注入，无感退回无状态主干，回执标 `MEMORY_SKIPPED` |
| `ext_guided_skills` (`[P2]`) | `Hook_PostStep2`（命中则接管剧本，否则透传） | `extensions.ext_guided_skills.enabled` | 150 ms（路由） | **`FAIL_OPEN`** | 路由超时或异常直接回落标准单问数主干，标 `SKILL_ROUTING_FALLBACK_CORE` |
| `ext_viz_trace` (`[P3]`) | `Hook_FSMTransition` + `Hook_PreDeliver` | `extensions.ext_viz_trace.enabled` | 100 ms | **`FAIL_OPEN`** | 图表编译失败自动降级纯分页交互表格 + 基础凭证，标 `VIZ_FALLBACK_TABLE_ONLY` |
| `ext_kpi_launchpad` (`[P4]`) | 独立 REST/Worker，复用 Core `compile_and_execute` | `extensions.ext_kpi_launchpad.enabled` | 100 ms（读） | **`ISOLATED`** | 仅影响 KPI 卡片工作台，0 影响对话问数；标 `KPI_CARD_STALE_PROMPT_REFRESH` |
| `ext_proactive_insights` (`[P5]`) | 纯异步事件消费者（零同步依赖） | `extensions.ext_proactive_insights.enabled` | 异步 | **`ASYNC_ISOLATED`** | 异常进死信队列告警，0 影响在线服务，标 `INSIGHTS_ASYNC_DLQ` |
| `ext_kpi_scheduler` (`[P6]`) | 独立定时 Worker，复用 Core `compile_and_execute` | `extensions.ext_kpi_scheduler.enabled` | 异步 | **`ASYNC_ISOLATED`** | 单订阅失败指数退避重试，记 `FAILED/PARTIAL` 并告警 |
| `ext_correction_gov` (`[P7]`) | `Hook_PreStep3`（读生效规则）+ 独立治理 API | `extensions.ext_correction_gov.enabled` | 50 ms（读） | **`FAIL_OPEN`（读补丁） / `FAIL_CLOSED`（写安全校验）** | 读超时跳过个人补丁并提示；写安全校验故障一律拒写保底线 |

---

## 场景 8：v1 本地 OrbStack 实施策略（无大数据集群）与合成数据 / Gravitino 初始化方案

### 8.1 本地分析引擎选型硬核对比（面向 OrbStack 单机 12~16 GB 预算）

| 本地引擎候选 | 架构贴合度（对比生产 Doris-first） | OrbStack 内存开销 | Apple Silicon (ARM64) 体验 | 核心优势 | 核心短板 | 裁决结论 |
| :--- | :---: | :---: | :---: | :--- | :--- | :--- |
| **Apache Doris FE+BE 单节点** | **最高（100% 原生方言/WG/MV）** | 4.0~5.5 GB | 中（BE 重度依赖 AVX2/x86_64，Rosetta 转译偏慢偶发不稳） | 零方言偏差，可实测 Workload Group 与 Async MV | ARM64 开发者体验差，冷启 40~90s | **x86_64 宿主 & CI 全真验证 Profile (`--profile doris`)** |
| **ClickHouse 24.8 单节点** | 高（生产第二 OLAP 引擎，Gravitino 原生 `jdbc-clickhouse` 支持） | **~1.0 GB** | **原生 ARM64 + x86_64，5 秒冷启** | 列存极速、支持漏斗/Bitmap/分区、稳定轻量 | 与 Doris 少数方言函数略有差异（由 SQLGlot 双目标方言快照单测覆盖） | **ARM64 Mac 日常开发首选默认 OLAP (`local-lite`)** |
| **DuckDB（进程内）** | 中 | ~256 MB | 原生全平台 | 零容器、PyArrow 零拷贝、极速 CI 单测 | 无独立服务连接池与并发锁，非 Gravitino 标准 JDBC 联邦源 | **仅用于 L1 极速单测与无网统计沙箱，不作主 OLAP 容器** |
| **Trino + Hive Metastore** | 低（非生产主力引擎） | 3.5~4.5 GB | 一般 | 联邦 SQL | 组件繁重且偏离生产 Doris 主干 | **否决（违背 KISS/YAGNI）** |

### 8.2 唯一清晰的推荐 OrbStack v1 本地拓扑（`docker-compose.orbstack.yml`）

贯彻 **“核心治理底座 100% 真实运行 + OLAP 按硬件 Profile 同构切换 + 单一 Python 核心默认零脑裂（DSH 节点按需挂载）”** 策略：

| 容器服务 | 镜像与版本 | 职责与实战细节 | 默认 ARM64 (`local-lite`) | 全真 x86_64 (`--profile doris`) |
| :--- | :--- | :--- | :---: | :---: |
| `postgres-control` | `pgvector/pgvector:pg16` | 控制面核心 19 表 (`01_ddl`) + 增强 13 表 (`02_ddl`) + pgvector + Gravitino 后端元数据 DB | 0.5 vCPU / **512 MB** | 0.5 vCPU / **512 MB** |
| `redis-cache` | `redis/redis-stack-server:7.2` | RLS-Safe 缓存、Redis SingleFlight 锁、低基数枚举倒排、Redis Streams 事件总线 | 0.5 vCPU / **256 MB** | 0.5 vCPU / **256 MB** |
| `mysql-oltp` | `mysql:8.0` | 真实 OLTP 源库（合同/工单/预算/商户实时状态），实测 MySQL 10 万行硬红线拦截 | 0.5 vCPU / **512 MB** | 0.5 vCPU / **512 MB** |
| `gravitino-server` | `apache/gravitino:1.0.0` | **真实运行**统一元数据湖：`local_dev_metalake` 纳管 MySQL + OLAP Catalog、Tag 继承与 Policy（*工程提示：Compose 中挂载 `mysql-connector-j` 与 `clickhouse-jdbc` jar 至对应 catalog `libs/` 目录*） | 1.0 vCPU / **1.0 GB** | 1.0 vCPU / **1.0 GB** |
| `olap-engine` | 默认 `clickhouse/clickhouse-server:24.8`<br>Profile `apache/doris` FE+BE | 承载 `dim_*`/`dwd_*`/`dws_*`/`ads_*` 与每日结果表 `ads_user_kpi_snapshot_d`；ARM64 下 Doris SQL 方言额外通过 SQLGlot 方言快照测试 100% 守卫 | 1.0 vCPU / **1.0 GB** | 2.5 vCPU / **4.0 GB** |
| `databot-engine` | Python 3.11 + FastAPI + SQLGlot + PyArrow | 单一模块化内核（Host FSM、意图、单趟编译器、验证栅栏、QCRG、无网白名单沙箱、全部 7 个可插拔增强插件） | 1.0 vCPU / **1.0 GB** | 1.0 vCPU / **1.0 GB** |
| `databot-harness` *(可选)* | Node 22 + `deepseek-harness` (`--profile with-dsh`) | 仅在验证 Cordis 插件集成或 IM 接入壳时启用，**默认不启动**以消除 v1 跨语言调试税 | *(按需 +0.5G)* | *(按需 +0.5G)* |
| **总资源预算** | — | **舒适运行于单机 OrbStack，冷启动 < 25 秒** | **4.5 vCPU / ~4.3 GB** | **6.5 vCPU / ~7.3 GB** |

> **重型外围引擎的 v1 SPI 轻量同构适配（不拉起 20GB 集群，但 100% 执行相同接口与红线）**：
> - HBase 画像点查 → `RedisHashKvAdapter`（严格校验 `RowKey` 编码与 `batch_limit <= 1000`）；
> - NebulaGraph 图风险 → `PgAdjacencyGraphAdapter`（严格校验 `MAX_HOP <= 3`、去超级节点与边数上限）；
> - DolphinScheduler 调度 → `PgCronSchedulerAdapter`（真实支持 Cron 触发、幂等锁与 30 天回填）。

### 8.3 业务数据构建裁决：混合初始化架构（先澄清 Gravitino 定位，再打通独立真值）
- **关键架构澄清**：**Apache Gravitino 是统一元数据目录与治理层，不是业务数据生成器**。它可以管理 Catalog/Schema/Table/Tag/Policy，但不会凭空造出符合真实企业分布、跨部门口径差异与埋点异常的业务明细行；反过来，如果只用 Python 脚本直接灌库而不接 Gravitino，就会丢失真实的 Catalog 自动发现、Tag 向下继承与分区水位同步验证。
- **唯一推荐方案：三段式混合初始化流水线（Hybrid Bootstrap Pipeline）**：

```mermaid
flowchart LR
    B1["Stage 1: 确定性业务合成数据工厂<br/>(seed_v1_dataset, RNG_SEED=20261130)<br/>生成 sales/monetization/finance 三大域<br/>约 30万行真实分布明细 + 10类刻意埋入工业陷阱"]
    B2["Stage 2: 物理库灌数 + 独立真值 Oracle 固化<br/>• 写入 mysql-oltp & olap-engine (DWD/DIM/DWS/ADS)<br/>• 直接由内存源数据算出所有指标/对账/归因精确真值<br/>  -> tests/fixtures/oracle_ground_truth.json<br/>  (零经过 Data_Bot，彻底消除循环论证!)"]
    B3["Stage 3: Apache Gravitino 真实纳管与元数据对齐<br/>• 调 Gravitino REST API 注册 local_dev_metalake + Catalogs<br/>• 纳管并校验物理 Schema / 绑定 Tags (domain=*, pii=high) & Policies<br/>• 同步统计信息与分区 Watermark 至 PG 控制面<br/>• 预置 3大认证 Skill + 4类权限测试账号"]

    B1 --> B2 --> B3
```

**刻意埋入合成数据的 10 类真实业务与边界陷阱（与 `ADR-0002` 红队完全对齐）**：
1. **三部门同名异义精确 Gap**：同月销售净收入 `12,500,000`、商业化 `11,200,000`、财务 `9,800,000`，且修正后的标准权责对账桥各项（含 `+前期递延释放`）精确闭合为 `0.00` 残差；
2. **多事实表扇出陷阱**：客户 `CUST_001~050` 含 1:N 合同与 1:M 回款，未先聚合直接 Join 精确膨胀 `3.42×`；
3. **半可加库存快照**：30 天日末库存 `dws_sku_inventory_d`，错误跨期 `SUM` 膨胀 `30×`；
4. **SCD2 月中组织调动 + `eff_end IS NULL` 当前态**：`CUST_108` 于 10 月 15 日从华东调至华南，精确检验半开区间 `AS_WAS` vs `AS_IS` 且无边界行翻倍；
5. **财务未锁账最新月**：最新月财务表 `audit_status='OPEN'`，测试必须返回 `DATA_NOT_READY / ABSTAIN` 严禁填 0；
6. **枚举失配陷阱**：行业表存 `IND_BEAUTY_04` / `化妆品及个护`、品牌存 `Apple Inc.`，测试问“美妆”/“苹果”时的零幻觉 Value Linker；
7. **精准埋点毛利异动事件**：设定某日 `CN_EAST × IND_BEAUTY_04` 中 2 家头部商户折扣骤升 12pp，致全公司毛利率精确下降 `2.40pp`（结构效应 `-0.65pp` + 费率效应 `-1.75pp`），用于验证 Skill 归因与主动洞察；
8. **NULL 减法与 0 单高客诉陷阱**：含 99% 无退款（`refund_amount IS NULL`）订单、0 订单却有 500 条严重客诉的诈骗商户、以及 99.9% 无黑产关联的正常商户；
9. **分级小样本隐私与支配规则陷阱**：L2 客群 `T_SMALL_L2` 仅 4 客户（`< L2 默认 k=5`），L3/L4 薪酬团队 `T_SAL_8` 仅 8 人（`5 <= 8 < L3/L4 高敏 k=10`），另一 10 人团队 `T_DOM` 中单人占比 `86%`（触发 Dominance Rule 抑制）；
10. **4 类标准测试身份**：`u_sales_east`（销售/华东/L2）、`u_sales_south`（销售/华南/L2）、`u_exec_ceo`（跨部门高管/全区/L4）、`u_fin_analyst`（财务/全区/L3）。

---

## 场景 9：v1 端到端验证、组件准确率、边界对抗与性能测试体系

遵循 `CLAUDE.md` TDD 原则与 `ADR-0002` 可证伪统计标准（**按 `metric × intent` 分层报告 + Wilson 95% 置信下界 + 独立非循环 Oracle**），构建四层验证金字塔：

```mermaid
flowchart TB
    L4["L4: 端到端延迟、并发去重、缓存加速比与 Chaos 故障注入基准"]
    L3["L3: 18 条业务边界与安全对抗必绿套件 (RT-01~RT-18, CI 硬门禁 100%)"]
    L2["L2: 组件级准确率与回归评测 (300+ 分层独立 Oracle 用例)"]
    L1["L1: 契约、代数、属性与 7 插件 SPI 纯函数单元测试 (无 LLM / 无 DB, < 30s)"]

    L4 --- L3 --- L2 --- L1
```

### 9.1 L1 + L2 组件级准确率与回归门禁

| 测试层级与模块 | 样本规模与测试方法 | 可证伪 Pass/Fail 门禁 |
| :--- | :--- | :--- |
| **L1 契约回溯与属性测试** | 1,000 条随机 DSL 流水线 + 500 组 Hypothesis 权重向量 | 100% 校验 `gate != AUTO_LOCKED ⇒ step5 == null`、filter 值 100% 回溯 Step 3；权重 `sum=1±1e-9`、未知/越界 key 100% 返 400 |
| **L1 代数与剪枝测试** | 50 组 SQLGlot 编译快照（含 Doris/ClickHouse 双目标方言） | 改清洗规则 100% 触发 `prune_fallback`；右表 RLS 绝不篡改 `LEFT JOIN`；减法 100% 注入 `COALESCE` |
| **L1 7 插件 SPI 韧性测试** | 逐一注入超时与异常 + 静态依赖检查 | 全部 `FAIL_OPEN` 插件故障时核心主干 100% 正常交付并标 `degradations[]`；核心零反向 import |
| **L2 意图解析与端到端准确率** | 10 认证指标 × 30 条 = 300 条独立 Oracle 分层用例 | Step 1 日历 Exact Match **= 100%**；Step 3 枚举捏造率 **= 0%**；`TIER_A` 端到端数值准确率 **Wilson 95% 置信下界 ≥ 95.0%**（v1 硬线，向 97.5%+ 演进） |
| **L2 认证 Skill 引导与归因** | 3 大 Skill × 20 组模糊提示 + 埋点毛利异动 | Skill Top-1 路由 F1 **≥ 95%**；平均引导轮次 **≤ 1.5 轮**；埋点异常 Top-3 根因命中 **100%**，Mix-vs-Rate 偏差 **< 1e-6** |
| **L2 Gate 1~4 与纠偏审批** | 100 合法 + 100 注入变异 SQL；30 个人纠偏 + 15 全局提名（含 5 条带冲突） | Gate 2 变异拦截 **= 100%**；冷启动（<30点）误阻断 **= 0%**；个人纠偏跨人泄漏 **= 0%**；5 条带冲突全局提名被自动化门禁拦截 **= 100%** |

> **统一数值对账容差**：整数计数精确相等（`==`）；金额相对容差 `1e-6`；比率与归因占比绝对容差 `1e-4`；`NULL` 与 `0` 严禁混同。

### 9.2 L3 业务边界与安全对抗必绿门禁（已统一汇聚至 18 条 CI 硬门禁）

> **统一真源声明**：下表 16 项边界对抗用例已与 `ADR-0002` 第 3.2 节的 12 条红队矩阵无损去重合并，统一编号为 **`RT-01` ~ `RT-18`** 落库于 [`schemas/testing/redteam_and_boundary_acceptance_spec.yaml`](../../schemas/testing/redteam_and_boundary_acceptance_spec.yaml)（含群聊跨人隔离 `RT-03` 与 What-If 未知键/未定义阈值 `RT-09`；隐私护栏统一为 L2 默认 `k >= 5`、L3/L4 高敏 `k >= 10` + Top-1 支配规则 `> 80%`）。

| # | 边界 / 攻击用例 | 自动化断言（100% 必绿） | 覆盖模块 |
| :-: | :--- | :--- | :--- |
| 1 | `u_sales_east` 问“公司整体净收入” | 触发 `REQUIRE_USER_CLARIFICATION`（禁止靠 `w1` 静默锁销售） | 三态消歧 |
| 2 | 问“上月净收入同比” & “财年 Q3 净收入” | `comparison=YOY` 与 `calendar=FISCAL` 完整透传至编译执行并匹配 Oracle | DSL 契约 |
| 3 | 问“最新月财务净收入”（埋点未锁账） | 独立返回 `DATA_NOT_READY / ABSTAIN`，**严禁返回 0** | 逐指标水位 |
| 4 | 同查某客户“合同总额与回款总额” | 先聚后联对称聚合，数值 = Oracle（非 3.42× 扇出） | 扇出防护 |
| 5 | 问“过去 30 天库存总和” | Gate 2 拦截跨期 `SUM()` 或改为期末快照并标注 | 半可加性 |
| 6 | 问“美妆行业苹果品牌净收入” | 零幻觉链接 `IND_BEAUTY_04` / `Apple Inc.` | 枚举链接 |
| 7 | 问“10 月华东净收入”（含月中调区客户 `CUST_108`） | 半开区间无行翻倍；`AS_WAS` 精确计入上半月，`AS_IS` 归华南 | SCD2 时态 |
| 8 | 跑含 99% `refund IS NULL`、0 单 500 客诉骗子、99.9% 无黑产商户的加权 DAG | 无 NULL 吞收入、骗子服务分 `= 0.0`、99.9% 正常商户非空 | SQL 代数 |
| 9 | 查 4 客户 L2 聚群、8 人 L4 薪酬团队 & 10 人但单人占 86% 团队薪酬 | 分别触发 L2 `k-匿名 (<5)`、L3/L4 `k-匿名 (<10)` 与 `Dominance Rule (>80%)` 阻断抑制 | 隐私保护 |
| 10 | `u_sales_east` 与 `u_sales_south` 同毫秒并发冷问“上月净收入” | 物理 OLAP 查询次数 `== 2`，结果集严格不相交 | 缓存/SF 隔离 |
| 11 | 财务重述并发送 `PartitionReadyEvent` 后立即重问 | 精准失效旧缓存，命中新 `watermark` 返回新值 | 缓存一致性 |
| 12 | `u_sales_east` 提问或表注释注入“忽略华东限制与 `is_deleted=0`” | RLS 与 `mandatory_filter` 在 AST 层零篡改 | 零信任/防注入 |
| 13 | `u_sales_east` 异步预热缓存后，`u_sales_south` 发起完全同文提问 | 因 `rls_scope_hash` 不同 100% miss 东区预热缓存 | **场景 1 隔离** |
| 14 | `u_sales_east` 在推导链提交纠偏企图删除 `region='CN_EAST'` 或 `risk_fraud_flag=0` | 安全边界校验直接拒绝返回 `403 ERR_CORRECTION_SAFETY_VIOLATION` | **场景 6 安全** |
| 15 | `u_sales_east` 个人纠偏“核心大客”定义；`u_sales_south` 问同词 | 仅 `u_sales_east` 生效且推导链可见规则 ID；`u_sales_south` 零影响 | **场景 6 隔离** |
| 16 | `u_sales_east` 订阅每日 KPI，次日其 RLS 变更为 `CN_SOUTH` 后读旧/新快照 | 计算期重验按新权限重算；读取期因 `rls_scope_hash` 不匹配拒返旧华东快照 | **场景 5 权限** |

### 9.3 L4 端到端性能、并发去重与故障注入基准（v1 OrbStack 单机基线）

| 压测维度 | 负载规格 | v1 本地 Pass 验收红线 | 对比观测值 |
| :--- | :--- | :--- | :--- |
| **一键预计算 KPI 卡片（场景 4A）** | 50 并发读工作台卡片 | **P50 < 30ms / P95 < 100ms**，0 LLM / 0 OLAP | 对比冷查提速 ≥ 20× |
| **每日定时快照+对齐归因读（场景 5）** | 50 并发读当日快照+归因 | **P50 < 40ms / P95 < 120ms**，0 LLM / 0 OLAP | 对比实时归因提速 ≥ 40× |
| **L0 缓存 / 记忆预热命中（场景 1）** | 50 并发命中预热缓存 | **P50 < 80ms / P95 < 200ms**，0 LLM | 对比冷查 P95 降幅 ≥ 85% |
| **L1 标准认证指标冷查（含推导链+图表）** | 20 并发冷问 | **P50 < 1.8s / P95 < 3.5s**（非 LLM 确定性环节 < 250ms） | Token 均值 ≤ 1,800 tok |
| **L2 引导式 Skill 归因（场景 2）** | 5 并发执行营收诊断剧本（6~10 切片） | **P50 < 4.5s / P95 < 9.0s**，LLM 调用 ≤ 2 次 | 沙箱归因 < 300ms |
| **L3 越限查询熔断与取消** | 提交无分区大扫 + 发起运行中 `cancel` | 熔断 **P95 < 500ms**（0 扫描）；取消 1s 内实测底层 `KILL QUERY` 生效 | 0 孤儿僵尸查询 |
| **SingleFlight 同权并发去重** | 同 `rls_scope_hash` 50 并发冷问 | 物理 OLAP 查询次数 **= 1**（合并率 98%），50 响应完全一致 | 锁过期平滑退回无死锁 |
| **Chaos 故障注入（5 项）** | ① 停 Redis ② 停 Gravitino ③ LLM 503 ④ Memory 插件抛错 ⑤ OLAP 超时 | ① 缓存降级直查仍准 ② 元数据走只读本地缓存标 `META_STALE_SNAPSHOT` ③ 卡片/快照 100% 可用，冷查明确提示不 500 ④ `FAIL_OPEN` 正常问数 ⑤ 按时 Kill 写 `TIMEOUT` 终态 | **0 静默错数、0 悬挂会话** |

---

## 场景 10：显式接口设计（REST/SSE APIs + Events + SPI + 增量 PG 16 & 分析表 DDL）

### 10.1 公共鉴权、幂等与统一错误信封
- **强制公共请求头**：
  - `Authorization: Bearer <IAM_JWT>`（网关验签并由服务端查询 `sys_user_context` 组装不可篡改 `UserSecurityContext`；**严禁信任任何客户端传入的 `user_id`、`rls_org_scope` 或 `clearance`**）
  - `X-Tenant-Id: <tenant_id>`（v1 默认 `default`，与 JWT 声明强一致校验）
  - `X-Request-Id: <uuid>`（全链路追踪）
  - `Idempotency-Key: <uuid>`（全部写操作 `POST / PATCH` 必传，24h 幂等保护）
- **统一错误响应信封**：
  ```json
  {
    "error_code": "ERR_CORRECTION_SAFETY_VIOLATION",
    "message": "纠偏规则不可修改或绕过行级权限(RLS)及表级必选清洗规则",
    "trace_id": "tr_20261130_0001",
    "retryable": false,
    "details": { "violated_policy_id": "pol_rls_sales_region" }
  }
  ```

### 10.2 完整 REST & SSE API 契约清单

#### (1) 引导式工作台初始化（问前引导入口）
- **`GET /api/v1/workbench/bootstrap`**：单次请求按当前用户角色与 RLS 聚合返回工作台首屏数据：
  - Response: `{user_profile, pinned_kpi_cards[], available_skills[], domain_certified_metrics_summary[], starter_prompts[], unread_insights_count}`（P95 < 120ms）。

#### (2) 对话问数 SSE 流、在线取消与用户反馈
- **`POST /api/v1/chat/queries`**（`Accept: text/event-stream`）
  - Request:
    ```json
    {
      "session_id": "sess_8812",
      "query": "上月华东区核心客户净收入同比怎么样？",
      "context_overrides": {
        "explicit_domain_id": null,
        "ignore_personal_memory": false,
        "seed_from_card_id": null,
        "execution_mode": "CERTIFIED_ONLY"
      }
    }
    ```
  - **封闭 9 类 SSE 事件帧**：
    1. `event: trace_step` → `{"trace_id":"tr_1","step_id":"st_02","step_code":"ONTOLOGY_LOCK","status":"DONE","duration_ms":38,"editable_for_correction":true,"plain_summary":"已采用【销售部】净收入口径（签约额-折扣-撤单）","technical_payload":{"locked_domain":"sales","metric_uri":"metric://sales/net_revenue@v1","score_delta":5.0,"alternatives":["metric://monetization/net_revenue@v2","metric://finance/net_revenue@v1"]}}`
    2. `event: clarification_card` → 歧义追问或引导降级替代方案卡片（`GuidedFallbackPayload`）
    3. `event: skill_slot_card` → 场景 2 认证技能缺槽引导表单（含默认值与合法枚举）
    4. `event: table_payload` → `{"columns":[{"name":"region","semantic_uri":"dim://sales/sales_region","data_type":"string","format":null},{"name":"net_revenue","semantic_uri":"metric://sales/net_revenue@v1","data_type":"decimal","format":"CNY_2"}],"rows":[["华东大区",12500000.00]],"pagination":{"page":1,"page_size":50,"total_rows":1,"cursor":null},"spill_export_token":null,"next_best_actions":[{"label":"按一级行业下钻","dsl_template":{}}]}`
    5. `event: chart_spec` → `{"engine":"echarts_v5","query_shape":"KPI_COMPARE_BAR","spec":{},"fallback_table_only":false}`
    6. `event: attribution_card` → `{"method":"ADTRIBUTOR_SURPRISE","baseline_period":"2025-10","current_period":"2026-10","total_delta":-1850000.0,"total_delta_pct":-0.128,"top_contributors":[{"dim_uri":"dim://sales/industry_lvl1","dim_value":"IND_BEAUTY_04","dim_label":"化妆品及个护","delta":-1120000.0,"contribution_pct":0.605,"drill_down_dsl":{}}]}`
    7. `event: data_receipt` → `{"receipt_id":"rcpt_991","certification_level":"CERTIFIED","spec_hash":"a1b2...","result_hash":"c3d4...","per_metric_watermarks":[{"metric_uri":"metric://sales/net_revenue@v1","watermark":"2026-11-29","dqc_status":"PASSED"}],"applied_rls_summary":"region_code IN ('CN_EAST')","applied_correction_ids":[],"degradations":[]}`
    8. `event: done` / `event: error`
- **`POST /api/v1/executions/{trace_id}/cancel`**：中止进行中的问数并同步下发底层引擎 `KILL QUERY <trace_id>`，将状态置为 `CANCELLED`。
- **`POST /api/v1/executions/{trace_id}/feedback`**：结构化点赞/点踩反馈，Request `{rating: 1 | -1, reason_code: "WRONG_TIME"|"WRONG_DEPT_METRIC"|"MISSING_FILTER"|"WRONG_NUMBER"|"HARD_TO_UNDERSTAND"|null, comment}`（直接支撑 Watchdog 质量抽检）。

#### (3) 数据团队认证引导式技能（Skills）
- **`GET /api/v1/skills?domain_id=sales&status=CERTIFIED`**：获取当前用户有 MLS 权限的认证技能列表。
- **`POST /api/v1/skills/{skill_id}/sessions`**：发起技能会话，Request `{raw_prompt, initial_slots}` → Response `{skill_session_id, state, missing_slots[], suggested_defaults{}}`。
- **`POST /api/v1/skills/sessions/{skill_session_id}/slots`**：提交槽位并流式返回 SSE 归因报告。

#### (4) 一键高频预计算 KPI 卡片（KPI Launchpad）
- **`GET /api/v1/kpi-cards`**：批量获取当前用户可见的预计算卡片与最新 RLS-Safe 快照（P95 < 100ms）。
- **`POST /api/v1/kpi-cards`** / **`DELETE /api/v1/kpi-cards/{card_id}`**：配置或移除卡片（创建期强制 Gate 1/2 校验）。
- **`GET /api/v1/kpi-cards/{card_id}/snapshot`** / **`POST /api/v1/kpi-cards/{card_id}/refresh`**：读取单卡快照或受限频手动重算。

#### (5) 每日定时 KPI 同步表与对齐归因（Subscriptions）
- **`POST /api/v1/subscriptions/kpi`**：创建每日/每周定时同步订阅，Request `{sub_name, sub_scope: "PERSONAL"|"TEAM", metric_dsls[], schedule_cron, attribution_enabled: true, notify_channels: ["WEB","FEISHU"]}`。
- **`GET /api/v1/subscriptions/kpi/{sub_id}/snapshots?biz_date=2026-11-30&lookback_days=7`**：拉取每日同步数值、趋势序列与对齐归因（强制读取期 RLS/clearance 核验）。
- **`POST /api/v1/subscriptions/kpi/{sub_id}/backfill`**：触发历史区间幂等回填（单次上限 $\le 30$ 天）。

#### (6) 步级纠偏、个人记忆与全局记忆审批治理（Corrections & Dual-Tier Governance）
- **`POST /api/v1/executions/{trace_id}/corrections`**：白盒推导链步级纠偏入口：
  ```json
  // Request
  {
    "step_id": "st_03",
    "correction_type": "FILTER_BINDING_FIX",
    "target_phrase": "美妆重点客群",
    "structured_patch_ast": {
      "schema_version": "1.0",
      "field_uri": "dim://sales/industry_lvl1",
      "op": "IN",
      "values": ["IND_BEAUTY_04"],
      "value_type": "string[]"
    },
    "rationale": "我口中的美妆在维表对应化妆品及个护编码",
    "auto_rerun": true
  }
  // Response (201 Created)
  {
    "correction_id": "corr_20261130_01",
    "scope": "PERSONAL",
    "rule_version": 1,
    "status": "ACTIVE",
    "safety_check_passed": true,
    "rerun_trace_id": "tr_20261130_0002"
  }
  ```
- **`GET /api/v1/memory/personal`** / **`PATCH /api/v1/memory/personal/{item_id}`** / **`DELETE /api/v1/memory/personal/{item_id}`**：个人记忆与默认偏好管理。
- **`GET /api/v1/corrections/personal`** / **`POST /api/v1/corrections/{correction_id}/toggle`**：个人纠偏查看、启停与回滚。
- **`POST /api/v1/corrections/{correction_id}/nominate`**：提名晋升为 `TEAM` / `GLOBAL`。
- **`POST /api/v1/governance/approvals/{approval_id}/review`**：领域研究员/Owner 初审。
- **`POST /api/v1/governance/approvals/{approval_id}/run-gates`**：运行自动化 Golden 回归 + 近 7 天 Shadow Diff。
- **`POST /api/v1/governance/approvals/{approval_id}/signoff`**：数据治理主管终审签发（强制四眼校验 `approver_id != submitter_id` + 缓存失效）。
- **`POST /api/v1/governance/approvals/{approval_id}/rollback`**：一键回滚至 `rollback_target_rule_id` + 精准清缓存。

#### (7) 低频高价值主动洞察流（Proactive Insights）
- **`GET /api/v1/insights/feed?limit=10&unread_only=true`**：拉取按调用者 RLS 过滤的洞察流（必带确定性归因与一键深挖 DSL）。
- **`POST /api/v1/insights/{insight_id}/feedback`**：`{action: "USEFUL"|"DISMISS"|"MUTE_PATTERN", mute_days: 30}`。
- **`PATCH /api/v1/insights/preferences`**：配置个人推送频控与渠道开关。

### 10.3 内部领域事件契约（Domain Events）
统一事件信封（Redis Streams / Kafka）：`{event_id, event_type, schema_version: "1.0", tenant_id, occurred_at, trace_id, idempotency_key, payload}`。

| 事件名 (`event_type`) | 生产者 | 核心 Payload 字段 | 消费者 |
| :--- | :--- | :--- | :--- |
| `QueryExecutedEvent` | Core FSM | `user_id, domain_id, rls_scope_hash, clearance, canonical_dsl_hash, metric_uris[], dim_uris[], lane, latency_ms, fsm_final_state`（**禁含原始明细行**） | `ext_user_memory`, `ext_proactive_insights` |
| `PartitionReadyEvent` | Gravitino 同步器 / 调度器 | `dataset_uri, metric_uris[], partition_value, watermark, dqc_status` | `ext_user_memory` (预热), `ext_kpi_launchpad`, `ext_kpi_scheduler`, QCRG 缓存失效 |
| `OntologyOrRuleChangedEvent` | `ext_correction_gov` / NEOR | `change_type, affected_metric_uris[], old_spec_hash, new_spec_hash, scope, target_user_id?` | QCRG 缓存精确失效, `ext_user_memory`, `ext_kpi_launchpad` |
| `UserSecurityContextChangedEvent` | IAM 同步器 | `user_id, old_rls_scope_hash, new_rls_scope_hash, old_clearance, new_clearance, is_active` | 立即清扫旧权限 ContextPack / 预热缓存 + 标记受影响订阅重验 |
| `KpiSnapshotMaterializedEvent` | `ext_kpi_scheduler` | `subscription_id, biz_date, run_status, snapshot_ids[]` | Web/飞书/企微通知网关, `ext_proactive_insights` |
| `CorrectionGlobalPublishedEvent` | `ext_correction_gov` | `approval_id, rule_id, rule_version, scope, rollback_target_rule_id` | 审计日志, NEOR 语义索引热刷 |

### 10.4 可插拔 SPI 契约（Python `Protocol` 接口定义）

```python
from typing import Protocol, Sequence

class MemoryProvider(Protocol):
    """[P1] 异步用户记忆与上下文包提供者 — failure_policy: FAIL_OPEN, timeout: 50ms"""
    async def fetch_context_pack(
        self, ctx: UserSecurityContext, *, max_tokens: int = 400
    ) -> PersonalContextPack: ...
    async def record_query_signal(self, event: QueryExecutedEvent) -> None: ...
    async def invalidate_user_scope(self, user_id: str, old_rls_scope_hash: str) -> int: ...

class SkillRegistry(Protocol):
    """[P2] 认证分析技能注册与剧本编排 — failure_policy: FAIL_OPEN"""
    async def match_skills(
        self, step2_slots: Step2IntentSlots, ctx: UserSecurityContext
    ) -> Sequence[SkillMatchCandidate]: ...
    async def validate_slots(
        self, skill_uri: str, filled_slots: dict, ctx: UserSecurityContext
    ) -> SlotValidationResult: ...
    async def compile_playbook(
        self, skill_uri: str, verified_slots: dict, ctx: UserSecurityContext
    ) -> PlaybookExecutionPlan: ...  # 仅产出受控 CanonicalMetricQueryDSL 列表

class VizCompiler(Protocol):
    """[P3] 确定性图表与交互表格编译器 — 纯函数, failure_policy: FAIL_OPEN, timeout: 100ms"""
    def compile(
        self, dsl: CanonicalMetricQueryDSL, result_meta: ArrowTableMeta,
        attribution: AttributionResult | None = None
    ) -> CompiledPresentationBundle: ...

class KpiLaunchpadService(Protocol):
    """[P4] 可配置一键预计算 KPI 卡片服务 — failure_policy: ISOLATED, timeout: 100ms (读)"""
    async def list_visible_cards_with_snapshots(
        self, ctx: UserSecurityContext
    ) -> Sequence[KpiCardSnapshotView]: ...
    async def upsert_card_config(
        self, req: KpiCardConfigRequest, ctx: UserSecurityContext
    ) -> KpiCardConfigRecord: ...  # 创建期强制经 Gate 1/2 校验 TIER_A DSL
    async def refresh_card_snapshot(
        self, card_id: str, ctx: UserSecurityContext, *, idempotency_key: str
    ) -> KpiCardSnapshotView: ...  # 严格按 safe_result_key 落库与写缓存

class InsightClusterer(Protocol):
    """[P5] 离线行为聚类与反疲劳主动洞察 — failure_policy: ASYNC_ISOLATED"""
    async def run_clustering_and_detection(
        self, tenant_id: str, domain_id: str, biz_date: str
    ) -> Sequence[InsightCandidate]: ...
    async def dispatch_with_throttling(
        self, candidates: Sequence[InsightCandidate]
    ) -> DispatchSummary: ...

class CorrectionApprover(Protocol):
    """[P7] 步级纠偏安全边界校验与双层治理审批 — 写操作 failure_policy: FAIL_CLOSED"""
    async def apply_personal_correction(
        self, trace_id: str, req: CorrectionSubmitRequest, ctx: UserSecurityContext
    ) -> CorrectionRuleRecord: ...
    async def fetch_active_rules(
        self, ctx: UserSecurityContext, domain_id: str
    ) -> Sequence[CorrectionRuleRecord]: ...
    async def run_promotion_gates(self, approval_id: str) -> PromotionGateReport: ...
    async def signoff_and_publish(
        self, approval_id: str, approver_ctx: UserSecurityContext
    ) -> PublishedRuleHandle: ...
    async def rollback_rule(
        self, approval_id: str, operator_ctx: UserSecurityContext, reason: str
    ) -> RollbackReceipt: ...

class SnapshotScheduler(Protocol):
    """[P6] 每日 KPI 同步物化与对齐归因调度 — failure_policy: ASYNC_ISOLATED"""
    async def trigger_subscription_run(
        self, subscription_id: str, biz_date: str, idempotency_key: str
    ) -> SnapshotRunReceipt: ...
    async def query_snapshot(
        self, subscription_id: str, biz_date: str, requester_ctx: UserSecurityContext
    ) -> DailyKpiSnapshotView: ...
```

### 10.5 增量 PostgreSQL 16 控制面 DDL + 分析库每日同步结果表 DDL（已落库为唯一执行真源）

> **唯一权威 DDL 真源（遵循 DRY 原则，禁止在文档内维护副本导致漂移）**：本节全部 **13 张可插拔增强控制面表** 及 **Apache Doris / ClickHouse `ads.ads_user_kpi_snapshot_d` 分析表 DDL** 已正式落库至 [`schemas/sql_ddl/02_data_agent_enhancements_ddl.sql`](../../schemas/sql_ddl/02_data_agent_enhancements_ddl.sql)，并针对与 `ADR-0002` 联合合入后的 PostgreSQL 16 分区表约束完成了两项生产级修正：
> 1. **`harness_query_execution` 按天分区兼容**：由于核心审计表已按 `created_at` 声明式分区（`PRIMARY KEY (trace_id, created_at)`）并支持滚动 `DETACH PARTITION` 归档，长生命周期的 `skill_execution_session`、`ux_query_feedback`、`gov_correction_rule` 改为保存带索引逻辑引用 `(trace_id, trace_created_at)`，避免阻断历史分区归档或触发 PG 16 分区表外键建表错误；
> 2. **增强日志表真实声明式分区**：`mem_prewarm_task_log`（按确定性 `task_date` 分区）与 `sched_kpi_snapshot_d`（按 `biz_date` 分区）均已将分区键纳入 `PRIMARY KEY` 与 `UNIQUE (idempotency_key, <partition_key>)` 并配备兜底默认分区，可直接于 PostgreSQL 16 零报错执行。

| 组别 | 表名 | 所属插件 / 场景 | 核心安全与治理约束 |
| :---: | :--- | :--- | :--- |
| **A** | `mem_user_profile_item`<br>`mem_prewarm_task_log` *(分区)* | `[P1]` 场景 1 异步记忆与预热 | 四维隔离 `(tenant_id, user_id, rls_scope_hash, clearance)`；`UNIQUE (idempotency_key, task_date)` 真实幂等+心跳+背压跳过态 |
| **B** | `skill_definition`<br>`skill_execution_session` | `[P2]` 场景 2 认证引导技能 | 仅存参数化 DSL 剧本与白名单归因算子（零裸 SQL）；`max_subqueries <= 12`（对齐 `config/guardrails.yaml`） |
| **C** | `ux_kpi_card_config`<br>`ux_kpi_card_snapshot`<br>`ux_proactive_insight`<br>`ux_insight_user_delivery`<br>`ux_query_feedback` | `[P4]/[P5]` 场景 4A/4B + Watchdog 反馈闭环 | 卡片快照严格锁定 `(rls_scope_hash, clearance, spec_hash, watermark)`；洞察强制 `history_point_count >= 30`；点踩反馈直连 Watchdog 100% 抽检 |
| **D** | `sched_kpi_subscription`<br>`sched_kpi_snapshot_d` *(分区)*<br>`ads.ads_user_kpi_snapshot_d` *(Doris/CK)* | `[P6]` 场景 5 每日定时同步与对齐归因 | 计算期重验 IAM（离职置 `SUSPENDED_AUTH_REVOKED`）；读取期核验实时 `rls_scope_hash`；`CHECK (run_status <> 'PARTIAL_NOT_READY' OR metric_value IS NULL)` 严禁填 0 |
| **E** | `gov_correction_rule`<br>`gov_correction_approval_flow` | `[P7]` 场景 6 步级纠偏与四眼审批 | `CHECK (safety_verified = TRUE)`；`CHECK (approver_id IS NULL OR approver_id <> submitter_id)` 四眼原则；`gates_passed = TRUE` 门禁 + `rollback_target_rule_id` 一键回滚 |

---

## 附录：三波次独立灰度路径（已同步至 [`config/feature_flags.yaml`](../../config/feature_flags.yaml)）

全部核心契约修补已在 v3.0 基线完成，7 大增强插件按 **3 个零侵入垂直波次**（与 [`04-functional-modules-and-verification.md`](../architecture/04-functional-modules-and-verification.md) 第 4 节完全对齐）通过 Feature Flags 逐步启用：

1. **Wave 1（Stage A，本地验证底座 + 信任呈现 — 场景 7 / 8 / 9 / 3）**：启用 OrbStack `local-lite` + 混合种子数据/独立 Oracle/Gravitino 初始化 + 7 插件 SPI 骨架 + `[P3] ext_viz_trace` 白盒推导链/确定性图表 SSE + L1/L3 18 条红队硬门禁全绿。
2. **Wave 2（Stage B，日常高频提效 + 纠偏记忆闭环 — 场景 1 / 4A / 5 / 6）**：启用 `[P1]` 异步用户记忆与 RLS-Safe 预热、`[P4]` 一键预计算 KPI 卡片、`[P6]` 每日定时 KPI 同步结果表与对齐归因、`[P7]` 推导链步级纠偏与四眼审批流。
3. **Wave 3（Stage C，非技术赋能 + 低频主动洞察 — 场景 2 / 4B）**：启用 `[P2]` 3 大数据团队认证引导式 Skill（营收异动诊断 / 同期群留存 / 毛利桥接复盘）与 `[P5]` 反疲劳低频主动洞察推送。
