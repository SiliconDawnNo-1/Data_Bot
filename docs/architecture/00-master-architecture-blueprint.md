# 企业级智能问数 Data Agent (`Data_Bot`) 总技术架构蓝图与端到端交付规范

> **版本**：v2.0 (Enterprise Production Architecture)  
> **核心底座**：`deepseek-ai/deepseek-harness` (Cordis 微内核 + Super-agent `Router/Worker` 双层架构) + `apache/gravitino` (统一元数据湖与跨域权限治理) + `dbt-labs/metricflow` & 自研 `Multi-Stage Weighted DAG Compiler` (声明式语义编译引擎)  
> **设计目标**：在横跨 **MySQL、Hive、HBase、ClickHouse、Doris、Spark、Flink、数据湖 (Iceberg/Paimon)、图数据库 (NebulaGraph)** 的复杂企业异构数据环境中，实现 **跨部门同词异义 100% 确定性消歧、跨层 (DWD/DIM/DWS) 多子指标加权计算编排、高并发四级 CBO 路由防打崩、即时问数自动转化为调度资产 (Text-to-Pipeline)，以及零人工审查下 $\ge 99\%$ 的生产级交付准确率**。

---

## 一、 总体技术架构全景图（7 层企业级融合架构）

本架构融合了 **OpenAI In-house Data Agent**（六层上下文与 ETL 代码逆向蒸馏）、**Databricks Metric Views**（查询期动态延迟聚合防比率失真）、**Palantir Ontology**（业务数字孪生本体剥夺 LLM 裸写物理 Join 权力）、**Google Looker**（对称聚合防 Fan-out 扇出翻倍）以及 **xAI Grok Data Bot**（流批双速路由 + SQL/PTC 沙箱协同）的最高工程实践。

```mermaid
flowchart TB
    subgraph L1["1. 统一交互与多信道触发层 (Unified Entry & Trigger Channels)"]
        UI["统一智能问数 Web 工作台<br/>(自然语言对话 / 交互式口径卡片 / 可视化 DAG 画布)"]
        IM["飞书 / 企微 ChatOps 机器人<br/>(@Data_Bot 群聊战报 / 异动告警推送)"]
        API["Data Agent MCP Server & OpenAPI<br/>(赋能下游业务系统与其他 AI Agent)"]
        TRIG["外部事件触发器 (Triggers)<br/>(DolphinScheduler 跑批完成 / DQC 异常波动告警)"]
    end

    subgraph L2["2. 身份鉴权与安全上下文网关 (Zero-Trust Identity & Context Gateway)"]
        IAM["SSO / IAM 身份透传 & 部门命名空间绑定<br/>(生成不可篡改 UserSecurityContext: dept, role, clearance, rls_scope)"]
        FAST_FILTER["Super-agent Fast-Path 两级事件过滤器<br/>(确定性规则降噪 + Thread 话题订阅直通分发)"]
    end

    subgraph L3["3. DeepSeek-Harness (dsh) 核心运行时与 Super-agent 双层编排底座"]
        direction TB
        ROUTER["常驻 Router Session (全局序点与协调层)<br/>• Trigger Batching 高并发批处理合流<br/>• Chain of Recall 链式上下文召回<br/>• 交互式口径澄清卡片收发 (不挂载重型执行工具)"]
        
        BLACKBOARD[("Typed Blackboard & Event-Sourced Session Log<br/>(session.vN.jsonl.zstd + Output Spill Store)")]

        subgraph WORKERS["隔离 Worker Sessions (由确定性 Host FSM 驱动的无状态/有界算子群)"]
            W_INTENT["① Intent & Ontology Worker<br/>(5步原子意图识别与三态口径消歧)"]
            W_COMPILE["② Metric DAG Compiler Worker<br/>(跨层 DWD/DIM/DWS 加权图编译)"]
            W_RCA["③ Root-Cause & PTC Sandbox Worker<br/>(并行多维切片下钻 + 沙箱统计归因)"]
            W_FED["④ Cross-Engine Federation Worker<br/>(图+KV+OLTP+OLAP 分步协同计算)"]
            W_ASSET["⑤ Asset & Distillation Worker<br/>(Text-to-Pipeline 资产晋升 & 代码逆向蒸馏)"]
        end

        WATCHDOG["独立 Watchdog Control Loop<br/>(死循环巡检 / 夜间 Golden Benchmark 回归 / 算力水位监控)"]
    end

    subgraph L4["4. 企业本体与声明式指标语义层 (Enterprise Ontology & Declarative Semantic Layer)"]
        NEOR["带命名空间的企业本体注册中心 (NEOR)<br/>• 部门级指标隔离 (sales vs monetization vs finance)<br/>• 实体对象 / 维表 SCD2 时态策略 / 枚举值倒排字典"]
        MF["扩展版 MetricFlow + Multi-Stage Weighted DAG Compiler<br/>• 原子/派生/比率/累计/转化指标编译 & 对称聚合防 Fan-out<br/>• 跨层 DWD清洗 -> DIM对齐 -> DWS子指标 -> ADS权重合成 & 物化水位剪枝"]
        BRIDGE["跨部门口径对账桥 (Reconciliation Bridge)<br/>(自动拆解销售签约 vs 商业化消耗 vs 财务确认收入 Gap)"]
    end

    subgraph L5["5. 五道确定性正确性验证栅栏 & 四级 CBO 防打崩路由网关"]
        VERIFY["五道确定性正确性验证栅栏 (99%+ Accuracy Harness)<br/>Gate 1: 受限 MetricQueryDSL 免裸写 SQL<br/>Gate 2: SQLGlot 静态代数/防扇出/可加性/必选分区与清洗校验<br/>Gate 3: Dual-Path 逆向回译语义一致性校验 (>=0.98)<br/>Gate 4: 执行后统计分布 Z-Score 与常识边界守门员<br/>Gate 5: 白盒口径水印凭证 + 1% 未知边界保形弃权 (Conformal Abstention)"]
        
        QCRG["查询代价估算与四级防打崩路由网关 (QCRG)<br/>• 5ms 级静态直方图 + EXPLAIN CBO 代价评分<br/>• Semantic SingleFlight 语义指纹并发去重合并<br/>• MLS/RLS/CLS/k-匿名差分隐私 AST 强制注入<br/>• L0(缓存/KV) / L1(Doris/CK秒级) / L2(跨源微批) / L3(Spark离线跑批拦截)"]
    end

    subgraph L6["6. 统一元数据湖与数据资产演进治理层 (Unified Metadata & Asset Governance)"]
        GRAVITINO["Apache Gravitino 统一元数据湖<br/>• Metalake.Catalog.Schema.Table 三级联邦直管<br/>• Tag 向下继承 + RowFilter/ColumnMask Policy + Ranger 权限下推<br/>• 分区行数/NDV统计信息 & 分区就绪水位 (Watermark)"]
        SCHED["Text-to-Pipeline 资产化与调度中心<br/>• MPS 物化收益评分自动挖掘高频/重度计算子图<br/>• 自动生成 Doris 异步物化视图 / Spark dbt 模型<br/>• DolphinScheduler / Airflow 定时任务注册与回填 DQC 对账"]
    end

    subgraph L7["7. 异构多模存储与分布式计算引擎层 (Heterogeneous Storage & Compute Engines)"]
        E_OLTP["MySQL (只读从库)<br/>业务配置 / 实时状态主键点查"]
        E_KV["HBase<br/>千维用户/商户画像 RowKey 批量点查"]
        E_GRAPH["NebulaGraph / Neo4j<br/>多跳关联网络 / 团伙风控子图剪枝"]
        E_OLAP["Apache Doris & ClickHouse<br/>主力在线 MPP 星型聚合 / 大宽表极速分析<br/>(Workload Group 资源硬隔离)"]
        E_BATCH["Hive + Spark (Kyuubi) + Flink<br/>PB级离线 DWD 洗数 / 跨层重度批处理 / 流式增量物化"]
        E_LAKE["数据湖 Iceberg / Paimon & GVFS Fileset<br/>ACID 湖仓存储 / 历史快照 Time-Travel"]
    end

    L1 --> L2 --> L3
    ROUTER <--> BLACKBOARD
    BLACKBOARD <--> WORKERS
    WATCHDOG -.-> BLACKBOARD
    W_INTENT <--> NEOR
    W_COMPILE <--> MF
    W_COMPILE <--> BRIDGE
    MF --> VERIFY --> QCRG
    NEOR <--> GRAVITINO
    QCRG <--> GRAVITINO
    W_ASSET <--> SCHED
    SCHED --> GRAVITINO
    QCRG ==> E_OLTP & E_KV & E_GRAPH & E_OLAP & E_BATCH & E_LAKE
```

---

## 二、 核心技术栈选型清单与选型理由（收敛、成熟、可落地）

为确保其他部门真实可用、技术方案高度收敛不发散，我们在每一层均选用经过大规模生产验证的工业级组件：

| 架构层次 | 核心技术选型 | 版本基线 | 选型核心理由与在系统中的不可替代职责 |
| :--- | :--- | :--- | :--- |
| **Agent 运行时与多智能体编排底座** | **`deepseek-ai/deepseek-harness` (`dsh`)** | Latest (Cordis 内核) | 微内核插件化架构（`Capability Seam`），原生提供事件溯源日志（`session.vN.jsonl.zstd`）、崩溃恢复、大结果集自动落盘（`ctx.spillStore`）、三级上下文压缩、沙箱代码组合调用（`ctx.ptcRuntime`）、全双工异步任务（`start/stop`）以及 Super-agent `Router + Worker` 双层高吞吐编排。 |
| **大模型推理层 (LLM Matrix)** | **DeepSeek-V3.2 / R1** (或 Claude Fable 5.2 / Sonnet 5.5) | JSON Schema Strict Mode | **快慢双模路由**：Step 1~3 意图槽位抽取与逆向回译采用低延迟模型（DeepSeek-V3 + Structured Outputs，耗时 < 1s）；复杂异动根因归纳（RCA）、What-if 沙盘推演与存量代码逆向蒸馏采用深度推理模型（DeepSeek-R1）。 |
| **统一元数据湖与权限治理** | **Apache Gravitino** + **Apache Ranger** | Gravitino 1.0+ | 直接联邦管理（无同步延迟）MySQL、Doris、ClickHouse、Hive、Iceberg、Paimon、Fileset 与 Semantic Model；提供 `Metalake.Catalog.Schema.Table` 统一坐标、Tag 向下继承、Policy 脱敏绑定与 Ranger 权限下推。 |
| **声明式指标与语义编译层** | **`dbt-labs/metricflow`** + **自研 `Weighted DAG Compiler`** + **`SQLGlot`** | MetricFlow 0.206+ / SQLGlot 25+ | MetricFlow 原生解决原子/派生/比率/累计/漏斗指标编译、多跳 Join 寻路、半可加性指标与 SCD2 拉链表；自研 DAG 编译器补齐“跨 DWD/DIM/DWS 多阶段清洗 + 物化水位动态剪枝 + 权重综合合成”及 Doris/MySQL 方言扩展；`SQLGlot` 负责 AST 静态代数校验与 RLS/CLS 强制注入。 |
| **跨引擎内存传输与缓存层** | **Apache Arrow (Flight SQL)** + **RoaringBitmap** + **Redis 7 (RediSearch/Vector)** | Arrow 17+ / Redis 7.2+ | Arrow 与 RoaringBitmap 实现跨 NebulaGraph、HBase、MySQL、Doris 联邦计算时的中间 ID 集合与列式数据零拷贝高速传递；Redis 承载 Tier-0 语义 AST 缓存、`Semantic SingleFlight` 并发锁与实体枚举值向量/BM25 混合倒排索引。 |
| **主力在线与离线计算引擎** | **在线**：**Apache Doris 2.1/3.0** (主) + **ClickHouse 24.8**<br>**点查/图**：**HBase 2.x** + **MySQL 8.0** + **NebulaGraph 3.x**<br>**批/流/湖**：**Spark 3.5 (Kyuubi)** + **Flink 1.19** + **Iceberg/Paimon** | 企业现有存量集群 | 充分利用 Doris 的 Workload Group 资源隔离、异步物化视图透明改写与 Multi-Catalog 联邦能力承载 80% 在线问数；ClickHouse 承载单大宽表行为分析；Kyuubi 承载 L3 异步 Spark 批计算。 |
| **任务调度与数据质量 (DataOps)** | **Apache DolphinScheduler** (或 Airflow) + **dbt Core** | Dolphin 3.2+ | 承接 `Text-to-Pipeline` 资产化飞轮自动生成的 DWS/ADS 定时跑批任务与历史分区回填 DQC 对账。 |
| **控制面数据库与后端服务** | **PostgreSQL 16 (含 pgvector)** + **Python 3.11 (FastAPI) / TypeScript (Node 22 for DSH)** | PG 16 | PostgreSQL 存储控制面全部 15 张核心治理表（本体、指标 DAG、权限策略、审计黑板、资产晋升流水线）；Node/TS 运行 `deepseek-harness` 内核，通过 gRPC/IPC 与 Python 语义编译及数据科学微服务高速通信。 |

---

## 三、 `Data_Bot` 完整工程项目目录结构设计

整个工作区 `/Users/wyf/iterative-project/Data_Bot` 采用 **Monorepo 模块化高内聚低耦合结构**，严格遵循项目 `CLAUDE.md` 中的 **KISS、YAGNI、TDD、DRY、SOLID、Modularity、POLA** 七大工程原则：

```text
Data_Bot/
├── CLAUDE.md                                      # 项目级工程原则与架构红线规范
├── README.md                                      # 项目总览与快速导航
├── docs/                                          # 【本轮核心交付】架构、调研、场景与治理设计文档集
│   ├── architecture/
│   │   ├── 00-master-architecture-blueprint.md    # 总技术架构蓝图、技术栈、目录结构与端到端流程图
│   │   ├── 02-top10-architecture-qa.md            # Top 10 生死攸关架构痛点专家子 Agent 深度对答实录
│   │   └── 04-functional-modules-and-verification.md # 核心功能模块详细设计、意图识别边界与 99%+ 正确性验证体系
│   ├── scenarios/
│   │   └── 01-scenarios-and-resource-matrix.md    # 第一性原理思考、3×Top 10 业务场景与防打崩资源治理矩阵
│   └── research/
│       └── 03-industry-and-opensource-research.md # OpenAI/Databricks/Palantir/Google/Grok 及三大开源底座深度调研
│
├── schemas/                                       # 【本轮核心交付】全链路强类型契约、本体定义与数据库 DDL
│   ├── sql_ddl/
│   │   └── 01_data_agent_control_plane_ddl.sql    # 控制面、本体层、指标 DAG、安全策略与资产晋升 15 张核心表 DDL
│   ├── intent/
│   │   └── canonical_metric_query_dsl_v2.schema.json # 意图识别 5 步原子流水线输入输出 JSON Schema 验收契约
│   ├── ontology/
│   │   └── enterprise_domain_ontology_example.yaml # 跨部门（销售 vs 商业化 vs 财务）同词异义本体命名空间定义示例
│   └── metrics/
│       └── multi_stage_weighted_metric_dag.yaml   # 横跨 DWD->DIM->DWS 多子指标清洗与加权合成 DAG 声明式规范示例
│
├── packages/                                      # 基于 DeepSeek-Harness (dsh) 的微内核插件层 (TypeScript / Cordis)
│   ├── dsh-data-router/                           # Super-agent 常驻 Router Session 插件 (Trigger 批处理 / Thread 直通 / 澄清卡片)
│   ├── dsh-data-workers/                          # 隔离 Worker Sessions 定义与 Host FSM 确定性状态机驱动器
│   ├── dsh-seam-gravitino/                        # Capability Seam: 对接 Apache Gravitino 元数据湖与 MCP 鉴权
│   ├── dsh-seam-compiler/                         # Capability Seam: 对接 MetricFlow & Weighted DAG 语义编译器
│   ├── dsh-seam-cbo-gateway/                      # Capability Seam: 四级 CBO 代价网关、SingleFlight 与跨引擎执行器
│   ├── dsh-seam-verifier/                         # Capability Seam: 五道确定性正确性验证栅栏与保形弃权拦截器
│   └── dsh-watchdog-evals/                        # 独立 Watchdog 巡检环路与 Golden SQL Canary 回归插件
│
├── services/                                      # 核心数据编译、联邦执行与治理引擎服务层 (Python 3.11+)
│   ├── intent_engine/                             # 顶级入口：5步原子意图识别引擎
│   │   ├── step1_temporal_coref.py                # 指代消解与企业日历时间锚点确定性归一化
│   │   ├── step2_slot_extractor.py                # 问数范式分类与语法槽位抽取
│   │   ├── step3_ontology_linker.py               # NEOR 本体召回 + 枚举值倒排字典 (ES/Redis) 零幻觉链接
│   │   ├── step4_disambiguation_gate.py           # 三维上下文先验打分与三态门控状态机 (AutoLock/Clarify/Reject)
│   │   └── step5_dsl_emitter.py                   # CanonicalMetricQueryDSL 签发器
│   │
│   ├── semantic_compiler/                         # 声明式指标与跨层 DAG 编译引擎
│   │   ├── metricflow_adapter/                    # MetricFlow 核心封装与 SemanticGraph 多跳寻路
│   │   ├── dialect_renderers/                     # 扩展 SQL 方言渲染器 (DorisRenderer, ClickHouseRenderer, MySQLSafeRenderer)
│   │   ├── weighted_dag_compiler.py               # 跨 DWD/DIM/DWS 多阶段清洗、物化水位剪枝与权重合成编译器
│   │   ├── symmetric_agg_rewriter.py              # 防 Fan-out / Chasm Trap 粒度对齐对称聚合重写器
│   │   └── security_ast_injector.py               # 基于 SQLGlot 的 RLS 行级谓词、CLS 列脱敏与 k-匿名 HAVING 强制注入
│   │
│   ├── execution_gateway/                         # 四级 CBO 防打崩路由与跨引擎联邦计算网关 (QCRG)
│   │   ├── cost_estimator.py                      # 5ms 级直方图 + EXPLAIN 统一代价评估模型
│   │   ├── singleflight_dedup.py                  # 基于 Canonical AST Hash 的高并发请求合并锁
│   │   ├── dynamic_backpressure.py                # Doris/ClickHouse 集群 CPU/内存水位感知与动态降级
│   │   ├── lanes/                                 # 四级计算车道执行器 (L0_CacheKV, L1_FastOLAP, L2_Federated, L3_SparkAsync)
│   │   └── federation_orchestrator.py             # NebulaGraph + HBase + MySQL + Doris 基于 Arrow/RoaringBitmap 的分步协同器
│   │
│   ├── verification_harness/                      # 零人工审查 99%+ 准确率五道验证栅栏
│   │   ├── gate1_schema_validator.py              # DSL Schema 强类型校验
│   │   ├── gate2_algebraic_linter.py              # 静态关系代数、分区必剪、必选清洗条件与可加性校验
│   │   ├── gate3_backtrans_verifier.py            # SQL-to-Text 逆向回译与 NLI 语义等价性比对
│   │   ├── gate4_statistical_sanity.py            # 执行后 Z-Score 历史基线、比例上下界与空值率探针
│   │   └── gate5_conformal_abstention.py          # 保形弃权裁决、白盒数字凭证生成与 15 分钟专家快审工单分发
│   │
│   └── governance_flywheel/                       # 问数资产化 (Text-to-Pipeline) 与存量知识逆向蒸馏引擎
│       ├── sub_dag_miner.py                       # 高频问数 AST 公共子图挖掘与 MPS 物化收益评分计算
│       ├── mv_and_pipeline_codegen.py             # 自动生成 Doris 异步物化视图与 Spark/dbt ETL 代码
│       ├── scheduler_connector.py                 # DolphinScheduler / Airflow 工作流自动编排与 7 天回填对账
│       └── reverse_code_distiller.py              # OpenAI 模式：扫描存量 Spark/Hive/BI SQL 与飞书文档逆向生成语义层
│
├── web_console/                                   # 统一智能问数与本体治理前端工作台 (React / Next.js)
│   ├── chat_workspace/                            # 问数主界面：流式进度卡片、口径切换开关、白盒数字凭证、多维图表
│   ├── ontology_studio/                           # 本体与跨层加权指标 DAG 可视化编排台
│   └── expert_hitl_queue/                         # 1% 保形弃权工单 15 分钟快审与资产晋升审批台
│
└── tests/                                         # TDD 自动化测试与 Golden Benchmark 验收套件
    ├── unit/                                      # 五步意图、三态消歧、防扇出编译、RLS/k-匿名注入单元测试
    ├── integration/                               # 跨引擎联邦与四级 CBO 熔断集成测试
    └── golden_benchmarks/                         # 覆盖销售/商业化/财务/供应链 2,000 条真实复杂问数的端到端验收基线
```

---

## 四、 核心端到端工作流与状态机流程图（End-to-End Flows）

### 4.1 主流程：从自然语言输入到 99%+ 确定性结果交付（含跨部门消歧、跨层编译、五道验证与四级防打崩路由）

```mermaid
sequenceDiagram
    autonumber
    actor User as 业务用户 (销售/商业化/财务/高管)
    participant Router as DSH Router Session<br/>(全局序点 & 交互层)
    participant Intent as Intent & Ontology Worker<br/>(5步原子意图流水线)
    participant NEOR as 企业本体与指标中心<br/>(NEOR + Gravitino)
    participant Compiler as MetricFlow + DAG Compiler<br/>(对称聚合 & 安全注入)
    participant Verifier as 五道确定性验证栅栏<br/>(Pre/Post Gates)
    participant QCRG as CBO 四级防打崩网关<br/>(SingleFlight & Router)
    participant Engines as 异构计算集群<br/>(Doris/CK/HBase/Graph/Spark)

    User->>Router: 自然语言提问 (如："上月华东区核心客户综合健康分和净收入是多少？")
    Router->>Router: 提取 IAM Token -> 构建 UserSecurityContext(dept=销售部, clearance=L2, rls=华东)
    
    rect rgb(235, 245, 255)
        Note over Router,NEOR: 阶段一：顶级入口 — 五步原子意图识别与三态口径消歧
        Router->>Intent: 派发结构化黑板任务 (Typed Blackboard)
        Intent->>Intent: Step 1: 指代消解 + 企业日历引擎归一化 ("上月" -> 2026-10-01~2026-10-31)
        Intent->>Intent: Step 2: 意图分类 (METRIC_QUERY) + 原始槽位抽取 ([综合健康分, 净收入], [华东区, 核心客户])
        Intent->>NEOR: Step 3: 召回跨部门候选指标 + 倒排字典链接枚举值 ("华东区" -> region_code='CN_EAST')
        NEOR-->>Intent: 返回候选集: sales/net_revenue(7.0分) vs monetization/net_revenue(2.0分) + MLS权限校验
        Intent->>Intent: Step 4: 三态门控裁决 (Delta = 7.0 - 2.0 = 5.0 >= 3.0 -> AUTO_LOCK 销售部口径)
        alt 若存在跨部门歧义 (Delta < 3.0，如高管提问未指明部门)
            Intent-->>Router: 返回 REQUIRE_USER_CLARIFICATION + 口径对比卡片
            Router-->>User: 渲染交互卡片："检测到【净收入/核心客户】存在销售/商业化/财务3种口径，请单选或同屏对比"
        end
        Intent->>Intent: Step 5: 签发强类型 CanonicalMetricQueryDSL (零物理 SQL)
    end

    rect rgb(240, 255, 240)
        Note over Intent,Verifier: 阶段二：跨层加权 DAG 编译、四维安全注入与编译期静态验证 (Gates 1~3)
        Intent->>Compiler: 提交 CanonicalMetricQueryDSL
        Compiler->>NEOR: 检查跨层 DAG 节点 (DWD清洗 -> DIM对齐 -> DWS子指标) 的物理物化水位 (Watermark)
        NEOR-->>Compiler: 反馈 stage3 子指标已在 Doris DWS 表物化就绪 -> 执行【DAG 动态剪枝】砍掉 Hive DWD 扫描！
        Compiler->>Compiler: 生成防扇出对称聚合 CTE + 顶层权重合成公式 + 注入 RLS(region='CN_EAST') / CLS / k-匿名(HAVING cnt>=5)
        Compiler->>Verifier: 提交编译后的物理 AST 与执行计划
        Verifier->>Verifier: Gate 1 (DSL契约) + Gate 2 (SQLGlot 代数/必选分区dt/必选清洗校验) + Gate 3 (逆向回译一致性 >= 0.98)
    end

    rect rgb(255, 245, 235)
        Note over Verifier,Engines: 阶段三：四级 CBO 防打崩路由与 Semantic SingleFlight 执行
        Verifier->>QCRG: 静态校验通过，申请计算车道签证
        QCRG->>QCRG: 计算 Canonical AST SHA-256 指纹 -> 检查 Tier-0 Redis 语义缓存与 SingleFlight 并发锁
        QCRG->>QCRG: 5ms 直方图 + EXPLAIN 估算代价 Score -> 判定车道 (L0 / L1 / L2 / L3)
        alt 判定为 L3 重度离线跑批 (扫描 > 10亿行或预估耗时 > 60s)
            QCRG-->>Router: 触发 L3 同步熔断拦截！不打底层在线库
            Router-->>User: 推送卡片："该查询需跨4张百亿DWD表重算，已为您拦截同步阻塞。是否一键转 Spark 后台异步跑批或固化为每日定时资产？"
        else 判定为 L0 / L1 / L2 在线或近线联邦车道
            QCRG->>Engines: 绑定独立资源组 (如 Doris wg_agent_fast) 或分步联邦 (Graph->HBase->MySQL->Doris) 执行
            Engines-->>QCRG: 返回 Arrow 结果集 (若超大则自动写入 DSH ctx.spillStore)
        end
    end

    rect rgb(250, 240, 255)
        Note over QCRG,User: 阶段四：执行后统计守门员 (Gate 4)、保形弃权与白盒数字凭证交付 (Gate 5)
        QCRG->>Verifier: 提交执行结果集进行 Gate 4 统计分布核验
        Verifier->>Verifier: 校验历史30天基线 Z-Score (< 4σ)、非负与比例边界、核心维度空值率
        alt 综合置信度 C_total >= 0.99 (99%+ 确定性通过)
            Verifier-->>Router: 签发 Gate 5 白盒数字凭证 (Verifiable Data Receipt)
            Router-->>User: 渲染最终结果 + 图表 + 【口径水印身份证：销售部口径 | 公式 | 数据源 dws_sales_* | 截止昨日23:59 | Certified签章】
        else 遇到 1% 极端未知边界或数据质量异常 (C_total < 0.99)
            Verifier-->>Router: 触发 SAFE_ABSTENTION (保形弃权，严禁输出幻觉数字！)
            Router-->>User: 展示已验证的部分子指标数据 + 异常说明 + 【一键转数据专家 15 分钟快审并永久固化】
        end
    end
```

---

### 4.2 跨引擎联邦计算与 Text-to-Pipeline 问数资产化演进流程图

```mermaid
flowchart LR
    subgraph FED["A. 跨四源异构引擎联邦协同流水线 (High-Selectivity Pushdown)"]
        direction TB
        F1["Step 1: 图数据库拓扑剪枝<br/>(NebulaGraph 执行 2 度关联遍历<br/>100ms 筛出 50,000 个候选 user_id)"]
        F2["Step 2: HBase 异步批量点查<br/>(封装 RowKey 调用 Async BatchGet<br/>绝不全表 Scan，过滤出 3,000 高危户)"]
        F3["Step 3: MySQL 只读从库主键核验<br/>(分片 IN 查询实时状态 status='ACTIVE'<br/>15ms 缩减至 1,200 人 -> 封装 Arrow/Bitmap)"]
        F4["Step 4: Apache Doris MPP 聚合下推<br/>(通过 Bitmap Filter / Arrow Stream Load<br/>在 Doris 内完成亿级交易明细秒级汇总)"]
        F1 -->|"RoaringBitmap IDs"| F2 -->|"Filtered RowKeys"| F3 -->|"Arrow RecordBatch"| F4
    end

    subgraph FLY["B. Text-to-Pipeline 细碎/重度问数自动转持久化资产飞轮"]
        direction TB
        A0["1. 问数日志 AST 流采集<br/>提取剥离时间参数后的<br/>公共计算子图 (Sub-DAG Pattern P)"]
        A1["2. MPS 物化收益评分引擎<br/>MPS = (7日频次 × 单次扫描代价 × 用户广度)<br/>÷ (存储成本 × 刷新频率)"]
        A2["3. 自动提取最大公约数粒度<br/>合并相似细碎查询维度<br/>生成候选物化视图 / DWS 表定义"]
        A3["4. 自动代码生成与调度编排<br/>• 准实时: 生成 Doris Async MV DDL<br/>• T+1跨层: 生成 Spark/dbt SQL 并调用<br/>  DolphinScheduler API 注册定时 DAG"]
        A4["5. 7天历史回填与双跑 DQC 对账<br/>校验 Checksum 100% 一致性<br/>与主键唯一性/空值率"]
        A5["6. 编译器路由表热挂载 (Hot-Swap)<br/>注册进 Gravitino & NEOR<br/>后续同类问数透明改写直查物化表<br/>(耗时从 20 分钟骤降至 200ms！)"]
        A0 --> A1 -->|"MPS > 阈值 或 用户点击定时订阅"| A2 --> A3 --> A4 -->|"100% 对账通过"| A5
    end
```
