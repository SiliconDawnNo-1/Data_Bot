# 全球五大标杆企业级 Data Agent 与三大开源底座（DeepSeek-Harness / MetricFlow / Gravitino）深度技术调研报告

> **调研基准说明**：本报告基于 2026 年最新一线的官方技术文档、源码与工程博客构建，完整拆解了 **OpenAI In-house Data Agent**、**Databricks Unity Catalog Metric Views & AI/BI Genie**、**Palantir AIP & Foundry Ontology**、**Google Cloud Data Agents (Looker Semantic Layer / BigQuery Data Canvas)**、**xAI Grok Data Bot (Grok Bot / Grok 4.7 & 4.20 Multi-Agent)** 五大全球行业标杆，以及 **`deepseek-ai/deepseek-harness`（含公众号《Super-agent 设计探索》）**、**`dbt-labs/metricflow`**、**`apache/gravitino`** 三大开源核心底座的源码级架构与融合方案。

---

## 第一部分：全球五大标杆企业级 Data Agent 最新内部工程实现拆解

### 1.1 OpenAI In-house Data Agent：代码级元数据增强 + 六层上下文金字塔 + 闭环自进化
* **数据与业务规模**（源自 OpenAI 官方技术博客 *Inside OpenAI’s in-house data agent*）：
  * **用户与数据体量**：服务内部 **3,500+** 名跨部门员工（Engineering, Product, Research, Data Science, Finance, GTM），横跨 **600+ PB** 数据与 **70,000+** 张数据集。
  * **核心痛点**：海量表结构高度相似（如包含/不包含未登录用户、字段命名重叠），单条分析 SQL 经常超过 **180+ 行**；最常见的静默错误（Silent Failure）包括多对多 Join 膨胀（Many-to-many joins）、过滤条件下推错误（Filter pushdown errors）与未处理空值（Unhandled nulls）。
* **核心底座与多端 MCP 入口架构**：
  * 提供 Web 端（`Agent-UI`）、Slack 机器人（`Slack Agent`）、IDE 插件、`Codex CLI via MCP` 以及内部 ChatGPT App 的 `Remote/Local Agent-MCP` 连接器，统一汇聚到后端的 `Agent-API`，结合 **Codex**（离线代码爬取与表定义抽取）、**Embeddings API** 与 **Evals API**（回归评测与生产金丝雀监控）。
* **六层上下文金字塔（The 6 Layers of Context）与离线/在线检索管线**：
  1. **Layer #1: Table Usage（表使用元数据与历史查询推断）**：提取底层 Schema、**Table Lineage**（上下游表血缘依赖图），并大规模解析历史 SQL 查询日志，挖掘高频共现表、标准 Join 键与典型过滤范式。
  2. **Layer #2: Human Annotations（人类领域专家注解）**：收集数据科学家与领域专家对表和字段的手工业务描述、语义边界与已知陷阱（Known caveats）。
  3. **Layer #3: Codex Enrichment（Codex 代码库级 ETL 逻辑抽取 —— 核心杀手锏）**：
     * **核心洞察（"Meaning Lives in Code"）**：表的真实含义不存在于数仓 Schema 中，而存在于生产该表的 ETL 代码里。
     * **实现机制**：每日触发多路 **Codex 任务**自动爬取内部代码库（跨越 SQL、Spark、Python 及 Airflow/dbt 调度脚本），提取每张表的**代码级定义（Code-level definition）**：埋点事件派生逻辑、主键与数据粒度（Grain and primary keys）、字段值唯一性、更新频率与数据新鲜度、业务范围与排除项（如识别某表是否仅含 `first-party traffic`）、可替代候选表与下游消费模式。
  4. **Layer #4: Institutional Knowledge（企业制度与非结构化知识库）**：接入 **Slack、Google Docs、Notion**，抽取产品发布记录（Launches）、线上故障复盘报告（Reliability incidents，如解释某天埋点丢失导致指标暴跌）、内部代号及核心指标的权威计算公式（Canonical metric definitions），带 ACL 权限切片向量化。
  5. **Layer #5: Memory（多层自学习记忆机制）**：
     * 专门记录难以从前四层推断的非显式约束、特殊过滤条件与用户纠偏（例如某次 A/B 实验必须精确匹配 `experiment gate` 特定字符串）。
     * 分为 **Global Memory（全局组织级）** 与 **Personal Memory（个人级）**。实测在查询“过去 30 天 ChatGPT Image Gen 登录 DAU”案例中，无记忆时耗时 **22m 41s** 摸索表结构，启用 Memory 后直接命中正确表与口径，耗时降至 **1m 22s**（提速近 17 倍）。
  6. **Layer #6: Runtime Context（运行时实时探查）**：当先验上下文缺失或过期时，直接向数仓发送实时采样探查查询（Live queries），并调用 **Metadata Service、Airflow、Spark** 获取实时运行水位。
* **三大工程教训、权限透传与双重信号 Evals**：
  * **三大教训**：① *Less is More*（收敛合并重叠工具）；② *Guide the Goal, Not the Path*（避免硬编码僵化步骤）；③ *Meaning Lives in Code*（必须爬 ETL 代码）。
  * **Pass-through 权限透传**：严格继承提问用户原有的数仓 ACL 权限，无权限时自动提示或降级到授权替代表。
  * **双重比对 Evals 流水线**：由“自然语言问题 + 专家手写 Golden SQL”组成评测集，同时执行 **Dataframe 结果集比对 + SQL 语法结构比对** 作为日常 CI 与生产 Canary。

---

### 1.2 Databricks Unity Catalog Metric Views & AI/BI Genie：声明式 YAML v1.1 动态聚合 + 智能物化改写
* **核心设计哲学**（源自 Databricks 官方文档 `uc-semantics/metric-views` 最新规范 v1.1）：
  * 传统 SQL View 在创建时就锁死了聚合粒度（Pre-aggregation）。一旦业务人员按更粗粒度二次聚合，对于**比率型指标（Ratios）**、**去重计数（COUNT DISTINCT）**就会产生严重数学错误（把“总和的比率”算成“比率的平均值”）。
  * **Metric Views** 将**度量定义（Measures）**与**分组/过滤字段（Fields / Dimensions）**彻底解耦，实现“一次定义，任意维度组合运行时动态重算”。
* **YAML v1.1 规范完整结构（9 大顶层字段：`version`, `comment`, `parameters`, `source`, `joins`, `filter`, `fields`, `measures`, `materialization`）**：
  ```yaml
  version: 1.1
  parameters:
    - name: discount
      data_type: double
      default: 0
  source: SELECT * FROM samples.tpch.orders
  joins: # 支持星型与多跳雪花模型，以及 cardinality: one_to_many / rely: {at_most_one_match: true}
    - name: customer
      source: samples.tpch.customer
      'on': o_custkey = c_custkey
      rely: { at_most_one_match: true }
  filter: o_orderdate >= '1995-01-01'
  fields:
    - name: order_month
      expr: "DATE_TRUNC('MONTH', o_orderdate)"
  measures:
    - name: total_revenue
      expr: SUM(o_totalprice)
      synonyms: ['revenue', 'sales']
    - name: order_count
      expr: COUNT(DISTINCT o_orderkey)
    - name: avg_order_value # 组合度量 (Composability)：通过 MEASURE() 引用原子度量
      expr: MEASURE(total_revenue) / MEASURE(order_count)
    - name: open_order_revenue # 条件过滤度量
      expr: SUM(o_totalprice) FILTER (WHERE o_orderstatus = 'O')
    - name: t7d_customers # 窗口与半可加度量 (Window / Semiadditive)
      expr: COUNT(DISTINCT o_custkey)
      window:
        - order: order_date
          range: trailing 7 day
  materialization: # 声明式物化加速（服务端自动创建托管流水线并透明改写查询计划）
    schedule: every 6 hours
    mode: relaxed
    materialized_views:
      - name: baseline
        type: unaggregated
      - name: monthly_status_revenue
        type: aggregated
        dimensions: [order_month, order_status]
        measures: [total_revenue, open_order_revenue]
  ```
* **`MEASURE()` 算子动态 AST 展开与智能物化路由**：
  * 查询时强制使用 `SELECT customer_nation, MEASURE(avg_order_value) FROM ... GROUP BY customer_nation`，引擎在编译期沿 AST 依赖树展开为当前 `GROUP BY` 粒度下的 `SUM(o_totalprice) / COUNT(DISTINCT o_orderkey)`，100% 保证 $\frac{\sum Rev}{\sum Ord}$。
  * **智能物化透明改写**：对于可加性度量（`SUM`），优化器自动做 Rollup Match 改写命中 `aggregated` 物化视图；对于非可加度量（`COUNT DISTINCT`），严禁从细粒度物化表上做错误的二次汇总，自动回退读取 `unaggregated` 基线层或仅在维度精确匹配时命中。

---

### 1.3 Palantir AIP & Foundry Ontology：企业数字孪生本体 + 语义/动力学双层工具消灭 SQL 幻觉
* **数据集到本体的映射关系**：
  * `Dataset / Virtual Table` $\to$ **`Object Type`**（支持 `Interfaces` 多态抽象）；
  * `Row` $\to$ **`Object / Object Set`**；
  * `Column` $\to$ **`Property / Derived Property / Time Series`**；
  * `Join` $\to$ **`Link Type`**（固化实体间一对多/多对多中间表关系，支持免写 Join 的 **Search-around** 图遍历）；
  * 业务逻辑与写回 $\to$ **`Function`**（接收 Object Set 的确定性代码函数）与 **`Action Type`**（带人工审批与权限校验的原子写回）。
* **AIP Analyst / Agent Builder 如何实现 99%+ 确定性**：
  * LLM 不对几万张物理表盲写 SQL，而是调用分层确定性工具：`Object type lookup` $\to$ `Object set`（通过预定义 `Link Type` 做 Search-around 关联遍历，彻底消灭猜错外键与关联基数的 Join 幻觉） $\to$ `Ontology aggregation` / `Execute function`。
  * 支持会话前 **Pre-computed Variables** 确定性注入，并通过 `Write skill` 将验证通过的分析路径固化为可复用的 **AIP Skill**。

---

### 1.4 Google Cloud Data Agents (Looker Semantic Layer / Gemini in Looker / BigQuery Data Canvas)
* **双层定位**：`BigQuery Data Canvas` 面向具备 SQL 能力的数据分析师做 DAG 探索；面向全员业务人员的自治问数全部建立在 **LookML 语义层（Conversational Analytics in Looker）** 之上。
* **LookML 确定性编译与四大防幻觉支柱**：
  1. **消除裸写 Raw SQL**：Gemini 只生成 **Looker Explore Query**（选择哪些 LookML Dimensions、Measures、Filters、Pivots），由 **Looker SQL Generator**（内置 **Symmetric Aggregates 对称聚合**防扇出膨胀）编译为精确方言 SQL。
  2. **防字段膨胀（Field Bloat Prevention）**：每个领域 Agent 最多连接 5 个紧密相关的 Explores，通过 `hidden: yes` 隐藏所有主外键与技术中间列，用 LookML Refinements 为 Agent 专门定制语义描述。
  3. **低开销枚举值对齐与聚合感知**：通过 `suggestions` / `suggest_dimension` 路由到轻量维表避免高频 `SELECT DISTINCT` 打挂数仓，开启 **Aggregate Awareness** 自动命中预聚合表。
  4. **Verified Queries + Python 沙箱双引擎**：每个 Agent 配置 30~50 条黄金验证查询对；复杂统计预测无缝切换至无网隔离 Python 高级分析沙箱。

---

### 1.5 xAI Grok Data Bot (Grok Bot / Grok 4.7 & 4.20 Multi-Agent)：云端持久化计算机 + 强制代码执行 + 守护式 MCP
* **核心架构支柱**（源自 `docs.x.ai` 最新技术规范）：
  1. **Realtime Multi-Agent 协同引擎（`grok-4.20-multi-agent`）**：单次调用内并行编排多路子 Agent，融合内部数据库（Remote MCP）、多文档语义库（`collections_search`）与外部实时信号进行交叉归因。
  2. **强制沙箱代码执行消灭口算幻觉（`code_execution` + `tool_choice: "required"`）**：
     * xAI 实测发现 LLM 看到上下文中的表格文本时会偷懒口算导致汇总偏差超 3 倍。因此通过 Files API 将全量数据直接挂载至无网沙箱磁盘，并设置 **`tool_choice: "required"`** 强制必须运行 Python/Pandas 代码打印所有计算数值后才能作答。
     * **极速延迟优化（Low Reasoning Effort）**：在确定性代码分析中将推理强度设为 `low`，耗时从 103 秒骤降至 **10~15 秒**，且同一请求通过 `text.format` 绑定 JSON Schema 边跑代码边流式渲染图表。
  3. **五重服务端硬隔离的 Remote MCP 数据库直连（Database over MCP）**：
     * 仅暴露 `list_tables`、`describe_table`（含 DDL 注释与前 3 行采样）、`run_query` 三个精简工具；
     * **服务端五重硬护栏**：① 底层连接强制 `readOnly: true`；② 语法前缀仅放行 `SELECT / WITH`（拦截 `ATTACH`）；③ 仅编译执行第一条语句（丢弃分号后多语句注入）；④ 结果集强制截断（≤ 100 行进上下文）；⑤ **独立子进程硬超时强杀** + 每次问答签发**一次性销毁 Bearer Token**。
  4. **Team Bots 组织级记忆 Manager 审批门禁**：团队共享的 Team Bot 从协作者对话中提取的口径规则与 Skill，**必须经过 Owner / Manager 审批确认后**才能合入全局记忆，彻底杜绝单人错误纠偏污染全公司问数口径。

---

### 1.6 五大标杆 Data Agent 底层原理全景对比表

| 核心维度 | OpenAI In-house Data Agent | Databricks Metric Views & Genie | Palantir AIP & Foundry Ontology | Google Cloud (Looker + BQ Canvas) | xAI Grok Data Bot (Grok 4.7 / Bot) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **核心架构范式** | **代码增强 6 层 RAG + 闭环自纠错** | **声明式 YAML v1.1 动态度量视图 + UC 治理** | **企业数字孪生本体 (Ontology) + 语义/动力学工具** | **LookML 依赖语义层 + 对称聚合 SQL 生成器** | **实时多 Agent + 强制沙箱代码 + 5重守护 MCP** |
| **底层语义抽象层** | 面向 70k 物理表，靠 **6 层上下文金字塔**消歧 | **Metric View (YAML)**：解耦 `fields` 与 `measures`，`MEASURE()` 动态聚合 | **Ontology**：`Object Type`, `Property`, `Link Type`, `Action Type`, `Function` | **LookML**：`.model`（Join/Explore）与 `.view`（Dimension/Measure） | **轻语义 + 强执行**：`describe_table`（注释+3行采样）+ Pandas 沙箱 |
| **元数据与业务口径获取** | **Codex 每日爬 ETL 代码库**（Spark/Python/SQL/Airflow）+ 历史血缘 + Slack/Docs | YAML 内置 **Agent Metadata**（`synonyms`, `display_name`, `format`）+ 视图关系 | 将 RDBMS/Spark/图/HBase 统一映射为实体与关系边，复杂逻辑固化在 Function | LookML `label`, `description`, `synonyms`, `hidden: yes` + `suggestions` | DDL 内联注释 + `collections_search` 文档库 + 实时信号流 |
| **防幻觉与计算确定性机制** | 运行时实时采样探查（Layer 6）+ **0 行/异常自动回滚重写 SQL** | **`MEASURE()` 算子 AST 展开**防预聚合比率失真；`one_to_many` 独立粒度聚合防膨胀 | **用 Search-around 图遍历替代手写 Join**；用 `Ontology aggregation` 与 `Function` 替代裸写 SQL | **LLM 只生成 Explore 查询结构**，由 Looker 编译对称聚合 SQL + **Verified Queries** | **`tool_choice: "required"` 强制跑 Python 代码**严禁口算；MCP 5 重服务端硬护栏 |
| **记忆与自进化机制** | **Global / Personal 双层记忆**（提速 17 倍）+ Workflow 模板 | Genie 空间 Instructions + **Verified Answers** + Genie ZeroOps 根因诊断 | **Pre-computed Variables** + `Write skill` 固化可复用 **AIP Skill** | **Authored Context**（术语表/默认时间护栏）+ 审计反哺 LookML | **Shared / Bot / Team 三级记忆**：Team 记忆变更强制 **Manager 审批** |
| **混合计算与延迟优化** | 离线聚合 Layer 1~5 统一向量索引，在线混合检索 | **声明式 Materialization**（`unaggregated` + `aggregated`），Rollup Match 透明改写 | **Federated Compute** 下推 + `Context cleanup` 动态裁剪上下文 | **Aggregate Awareness（聚合感知）** + `suggest_dimension` 轻量维表路由 | **Low Reasoning Effort** 压至 **10~15s** + 单请求流式代码与 SVG 图表 |
| **评测与质量保障 (Evals)** | **OpenAI Evals API**：Golden SQL + **Dataframe 结果集 & SQL 语法双重 Grader** | Catalog Explorer YAML 校验 + Genie 空间质量调优闭环 | **AIP Evals** + 完整工具调用审计链 | `ci-lookml-validator` CI 校验 + System Activity 监控 | **Reasoning Effort Evals**：代码断言 + LLM Judge 寻优 |

---

## 第二部分：三大开源核心底座深度剖析与接入架构裁决

针对您指定的三个核心开源项目（`deepseek-ai/deepseek-harness`、`dbt-labs/metricflow`、`apache/gravitino`），我们基于源码级调研给出明确的接入架构设计：

### 2.1 `deepseek-ai/deepseek-harness` (`dsh`) 及公众号《Super-agent 设计探索》
* **接入裁决**：**【100% 深度接入，作为全系统的微内核运行时与 Multi-Agent 编排底座】**
* **核心源码机制提取与落地映射**：
  1. **Cordis 微内核与 `Capability Seam`（能力接缝三元组）**：
     * `dsh` 基于 Cordis 时空可组合范式（*Everything is a Plugin, Registrations are Effects*），无特权内核，所有能力划分为 **Service Definition / Service Provider / Consumer**。
     * 我们将企业问数六大核心能力全部封装为标准 `dsh` 插件：`@databot/dsh-seam-gravitino`、`@databot/dsh-seam-compiler`、`@databot/dsh-seam-cbo-gateway`、`@databot/dsh-seam-verifier`、`@databot/dsh-data-router`、`@databot/dsh-data-workers`。
  2. **公众号《Super-agent 设计探索》的 `Router + Worker + Watchdog` 架构**：
     * **常驻 `Router Session`（全局序点与协调层）**：承接所有外部交互与告警 Trigger，**不挂载任何重型 SQL 执行工具**。支持高并发 **Trigger Batching（批处理合流注入 Prefill）**、**Fast-Path 两级过滤**与 **Thread 订阅直通分发**（同一会话追问直接由程序 Fast-Path 投递给已订阅的领域 Worker，节省 37% 读缓存 Token 与 30% 决策延迟）。
     * **隔离 `Worker Sessions`（领域执行层）**：由宿主机确定性状态机（Host FSM）驱动，支持 **全双工异步 ReAct Loop（`start()` / `stop()`）** 处理 L2/L3 异步任务，并通过 **`ctx.ptcRuntime`（沙箱 TypeScript/Python 代码组合调用）** 在单步推理内完成多子指标拉取、加权试算与统计检验。
     * **独立 `Watchdog Session`（外部控制环路）**：在主链路外定时巡检死循环、驱动夜间 2,000 条 Golden Benchmark 金丝雀回归（Dataframe + AST 双重比对）与存量代码逆向蒸馏。
  3. **Event Sourcing 会话日志与三级 Context 容量治理**：
     * 启用 `session.vN.jsonl.zstd` 仅追加事实日志（*Model-visible ⟺ logged*）与撕裂帧崩溃恢复（Torn-tail Recovery）。
     * 启用 **`ctx.spillStore`（Output Spill）**：任何查询返回超过阈值的数据集自动落盘为私有 Parquet/Arrow Spill 文件，上下文内仅内联（Inline）Schema 摘要、统计分布与 `SpillLocator`，彻底防止大查询结果撑爆上下文窗口。

### 2.2 `dbt-labs/metricflow`（语义图谱与指标 SQL 编译引擎）
* **接入裁决**：**【作为原子/比率/派生/累计/转化指标的确定性 SQL 编译内核接入，并在外围扩展 `Doris/MySQL 方言渲染器` 与 `Multi-Stage Weighted DAG Compiler`】**
* **核心源码机制提取与工程扩展**：
  1. **四层编译管线**：`SemanticManifest` $\to$ `SemanticGraph & DunderNameTrieResolver`（双节点图自动多跳寻路，严禁 `FOREIGN -> FOREIGN` 多对多直接关联防扇出） $\to$ `DataflowPlan`（24 种代数算子 DAG） $\to$ `SqlPlan & Dialect Renderer`。
  2. **原生解决五大痛点指标**：
     * `RATIO` 与 `DERIVED` 指标：通过 `CombineAggregatedOutputsNode` 强制分子分母在各自事实表先按目标维度完成聚合，再 `FULL OUTER JOIN` 对齐相除；
     * 半可加性指标（`non_additive_dimension`）：针对期末库存/账户余额自动生成 `SemiAdditiveJoinNode` 取时间窗口极值；
     * SCD Type 2 拉链表：通过 `ValidityWindowJoinDescription` 自动生成区间关联；
     * ClickHouse 原生支持：内置 `ClickHouseSqlPlanRenderer` 自动追加 `SETTINGS join_use_nulls = 1` 与 `Nullable(Float64)`。
  3. **我们的两项关键扩展**：
     * **扩展 `DorisSqlPlanRenderer` 与 `MySQLSafePlanRenderer`**：适配主力 OLAP 引擎 Apache Doris 的 `DATE_TRUNC`、`PERCENTILE_APPROX` 与 Workload Group Hints；将 MySQL 不支持的 `FULL OUTER JOIN` 降级改写或路由至 Doris Multi-Catalog 执行。
     * **上层包裹 `Multi-Stage Weighted DAG Compiler`**：针对横跨 `DWD 清洗 -> DIM 权重对齐 -> DWS 多子指标预聚合 -> ADS 权重合成` 的复杂指标，先查询 Gravitino 分区水位执行**物化动态剪枝（Watermark Pruning）**，再分阶段编译 CTE 并拼装顶层加权公式。

### 2.3 `apache/gravitino`（统一元数据湖与跨域权限治理中心）
* **接入裁决**：**【作为横跨全公司异构存储的唯一物理元数据真源（Single Source of Truth）与统一权限下推底座接入】**
* **核心源码机制提取与落地映射**：
  1. **Direct Metadata Management（实时联邦直管）**：通过 `metalake.catalog.schema.table` 三级坐标，原生纳管 `jdbc-mysql`、`jdbc-doris`、`jdbc-clickhouse`、`hive`、`lakehouse-iceberg`、`lakehouse-paimon`、非结构化 `Fileset`（通过 GVFS 虚拟文件系统与 STS 动态凭证签发）以及原生 `SEMANTIC_MODEL`（带 `expected_revision` 乐观锁）与内置 `mcp-server`。
  2. **自定义扩展纳管 HBase 与 NebulaGraph**：利用 Gravitino Custom Catalog Provider / Schema Properties 统一注册 HBase 列族画像表与 NebulaGraph 图空间点边 Schema。
  3. **RBAC + Ownership + Tag 继承 + Policy 联动 + Ranger 双层链式下推**：在 Gravitino 中按部门与密级打标（`domain=sales`, `pii=high`），自动向下继承并触发 `system_row_filter`（RLS）与 `system_column_mask`（CLS），同时通过 `authorization-provider = chain` 同步下推至 Apache Ranger，实现从 Agent 网关到底层物理存储的双重零信任防护。

---

## 参考资料与信息源 (Sources)
- [DeepSeek Harness GitHub Repository (`deepseek-ai/deepseek-harness`)](https://github.com/deepseek-ai/deepseek-harness)
- [DeepSeek Harness 公众号：Super-agent 设计探索：迈向更自主的 Agent 系统](https://mp.weixin.qq.com/s/zoS7GlReWPhfCjENGxXCdg)
- [dbt Labs MetricFlow GitHub Repository (`dbt-labs/metricflow`)](https://github.com/dbt-labs/metricflow)
- [Apache Gravitino GitHub Repository (`apache/gravitino`)](https://github.com/apache/gravitino)
- [Inside OpenAI’s in-house data agent (OpenAI Engineering Blog, 2026)](https://openai.com/zh-Hans-CN/index/inside-our-in-house-data-agent/)
- [Unity Catalog Metric Views Overview & YAML v1.1 Syntax Reference (Databricks Documentation)](https://docs.databricks.com/gcp/en/uc-semantics/metric-views/)
- [Databricks AI/BI Genie & Genie Ontology Overview](https://docs.databricks.com/gcp/en/genie/)
- [Palantir Foundry Ontology Core Concepts & AIP Analyst Capabilities](https://www.palantir.com/docs/foundry/ontology/core-concepts)
- [Conversational Analytics in Looker & LookML Data Agents Best Practices (Google Cloud)](https://cloud.google.com/looker/docs/conversational-analytics-looker-best-practices)
- [xAI Grok Bot Architecture, Realtime Multi-Agent (`grok-4.20-multi-agent`) & Database over MCP](https://docs.x.ai/grok-bot/how-grok-bot-works.md)
