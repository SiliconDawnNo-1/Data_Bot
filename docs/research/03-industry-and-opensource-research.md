# 全球五大标杆企业级 Data Agent 与三大开源底座真实工程边界调研报告

> **版本**：**v3.0（已合入 `ADR-0002` 第 3.6 节开源物理现实核验与 `ADR-0003` 落地映射）**  
> **调研基准说明**：本报告第一部分拆解 **OpenAI In-house Data Agent、Databricks Unity Catalog Metric Views & Genie、Palantir AIP & Foundry Ontology、Google Cloud Looker Semantic Layer、xAI Grok Data Bot** 五大行业标杆的核心工程机制及在 `Data_Bot v3.0` 中的真实落地映射；第二部分基于源码级物理限制，给出 **`deepseek-ai/deepseek-harness`、`dbt-labs/metricflow`、`apache/gravitino`** 三大开源项目的冷静工程边界评估与最终接入裁决。

---

## 第一部分：全球五大标杆企业级 Data Agent 最新内部工程实现拆解

### 1.1 OpenAI In-house Data Agent：代码级元数据增强 + 六层上下文金字塔 + 双层记忆
* **数据与业务规模**（源自 OpenAI 官方技术博客 *Inside OpenAI’s in-house data agent*）：
  * 服务内部 **3,500+** 名跨部门员工，横跨 **600+ PB** 数据与 **70,000+** 张数据集；单条分析 SQL 经常超 180 行，最致命的静默错误集中在多对多 Join 膨胀、过滤下推错误与未处理 NULL。
* **六层上下文金字塔**：
  1. **Layer #1 Table Usage**：Schema、表级血缘与历史查询共现范式；
  2. **Layer #2 Human Annotations**：数据专家手工业务描述与已知口径陷阱（Known caveats）；
  3. **Layer #3 Codex Enrichment（"Meaning Lives in Code"）**：离线爬取 ETL/SQL/Python/Airflow 代码提取字段真实定义与排除规则；
  4. **Layer #4 Institutional Knowledge**：带 ACL 权限的 Slack/Docs/Notion 事故与发布知识；
  5. **Layer #5 Memory（Global / Personal 双层自学习记忆）**：记录非显式约束与纠偏，实测可将探索型问数耗时从 22m 41s 压至 1m 22s（提速近 17 倍）；
  6. **Layer #6 Runtime Context**：缺失先验时做受控实时探查与调度水位核验。
* **三大教训与双重 Evals**：*Less is More*（收敛工具）、*Guide the Goal, Not the Path*、*Meaning Lives in Code*；采用 **Dataframe 结果集 + SQL 结构双重比对** 驱动 CI 与 Canary。

### 1.2 Databricks Unity Catalog Metric Views & AI/BI Genie：YAML v1.1 动态聚合 + 非可加保护
* **核心哲学**：解耦**度量定义（Measures）**与**分组/过滤字段（Fields/Dimensions）**，通过 `MEASURE()` 在查询期按当前 `GROUP BY` 粒度动态展开，彻底避免比率与 `COUNT DISTINCT` 二次聚合失真。
* **智能物化透明改写铁律**：仅对可加性度量（`SUM`）做 Rollup Match 改写命中 `aggregated` 物化视图；**对 `COUNT DISTINCT` 等非可加度量严禁从细粒度物化表二次汇总**，必须精确匹配粒度或回退读取 `unaggregated` 基线。

### 1.3 Palantir AIP & Foundry Ontology：数字孪生本体 + 认证 AIP Skills
* 将 `Dataset -> Object Type`、`Join -> Link Type`（固化关联基数防 Join 幻觉）、`业务逻辑 -> Function`、`审批写回 -> Action Type`。
* 支持会话前 **Pre-computed Variables** 与将成熟诊断路径固化为可复用 **AIP Skill**，让非技术业务员直接调用认证分析剧本而非裸写 SQL。

### 1.4 Google Cloud Data Agents (Looker Semantic Layer / BigQuery Data Canvas)
* 面向全员业务人员的自治问数全部构建在 **LookML 语义层**之上：
  1. LLM 只生成受控 Explore 查询结构，由确定性生成器输出 **Symmetric Aggregates（对称聚合）** 防 Fan-out；
  2. 限制单域暴露字段防 Field Bloat，通过轻量维表 `suggest_dimension` 做低开销枚举值链接；
  3. 开启 **Aggregate Awareness** 并配套 30~50 条 Verified Queries 与无网 Python 高级分析沙箱。

### 1.5 xAI Grok Data Bot (Grok Bot / Grok 4.20 Multi-Agent)：强制代码计算 + 守护 MCP + Manager 审批记忆
* **消灭口算幻觉**：将查询结果挂载至无网沙箱并设置 `tool_choice: "required"`，严禁 LLM 对表格文本做口算汇总。
* **Remote MCP 五重硬护栏**：只读连接、仅放行 `SELECT/WITH`、单语句限制、结果截断、独立子进程硬超时强杀与一次性 Token。
* **Team 记忆 Manager 审批门禁**：协作者沉淀的共享口径与 Skill **必须经 Owner / Manager 审批后**方可合入团队/全局记忆，杜绝单人误纠偏污染全公司。

### 1.6 五大标杆关键能力在 `Data_Bot v3.0` 中的真实落地映射

| 行业标杆精华 | 旧版 v2.0 盲区（`ADR-0002` 检出） | `Data_Bot v3.0` 真实落地位置（代码/DDL/契约闭环） |
| :--- | :--- | :--- |
| **OpenAI 双层记忆 & 非循环 Evals** | 调研猛夸但 DDL 0 记忆表、0 反馈表；BI 报表自蒸自验形成循环 Oracle | `02_ddl` 落地 `mem_user_profile_item` + `ux_query_feedback`；本地种子工厂产出独立非循环 `oracle_ground_truth.json` |
| **Databricks 非可加物化红线** | 路由文档宣称任意子图透明改写，与调研自身红线自相矛盾 | `config/guardrails.yaml` 与单趟 IR 编译器强制四重剪枝，严禁 `COUNT DISTINCT/AVG/RATIO` 跨粒度上卷 |
| **Palantir 本体 & AIP Skills** | 无非技术用户认证技能框架，把高门槛转嫁业务 | `02_ddl` 落地 `skill_definition` + `skill_execution_session`；Wave 3 预置 3 大认证引导式 Skill |
| **Google Looker 对称聚合 & 轻量枚举** | `value_index_enabled DEFAULT TRUE` 致千万级维表打爆 Redis | 单趟 SQLGlot IR 对称聚合；`value_index_enabled` 默认改 `FALSE`，仅 $\le 5$ 万低基数维表开倒排，高基数走 RLS 前缀检索 |
| **xAI 强制代码防口算 & Manager 审批** | 沙箱放任自由脚本绕过栅栏；蒸馏与专家快审默认直通 `TIER_A` 无审批回滚 | 无网沙箱仅限白名单纯函数统计；`gov_correction_approval_flow` 强制四眼原则 + Golden/Shadow Diff + 一键回滚；蒸馏永久禁自动进 `TIER_A` |

---

## 第二部分：三大开源底座源码级现实边界与最终接入裁决（v3.0）

针对 `deepseek-ai/deepseek-harness`、`dbt-labs/metricflow`、`apache/gravitino` 三大开源项目，经过工程物理现实核验（详见 [`ADR-0002`](../adr/ADR-0002-data-bot-comprehensive-architecture-review.md) 第 3.6 节），确立以下冷静、收敛、零幻觉的接入裁决：

### 2.1 `deepseek-ai/deepseek-harness` (`dsh`) 与《Super-agent 设计探索》
* **v3.0 接入裁决**：**【降级为可选极薄 IM/Web 接入壳（`--profile with-dsh`）；严禁在 v1 作为全系统三语言核心运行时强绑定】**
* **现实边界与隐患核验**：
  1. **三语言运行态税与契约漂移**：若将 Host FSM 放 Node 22 TS、5 大引擎放 Python、元数据服务放 Java，单次问数须跨进程 4~5 次 RPC 与 Arrow 序列化，且同时维护 JSON Schema / Pydantic / TS / Protobuf / PG DDL / YAML 六套契约，严重违背 [`CLAUDE.md`](../../CLAUDE.md) KISS/DRY 原则。
  2. **入口安全与验证旁路隐患**：文档二手描述的 `Trigger Batching` 跨用户合流 Prefill、群聊 `Thread` 盲直投、`spillStore` 明文本地盘及 `ptcRuntime` 自由脚本算指标，均直接击穿多租户隔离与验证栅栏（P0-4）；且仓库尚无针对 `dsh` 真实 API 的 Spike 验证。
* **收敛落地方案**：
  * **核心 Host FSM、Typed Blackboard、意图/编译/校验/QCRG 全部收归单一 Python 3.13+ 模块化单体**（进程内零拷贝共享 PyArrow、原生 `asyncio` 取消联动物理 `KILL QUERY`）。
  * 若后续多端 IM（飞书/企微）需要接入 `dsh` Cordis 生态，须先执行 **3 日 API Spike**，且严格限制为**无状态极薄接入壳**：仅负责消息接入、卡片渲染与单安全域内会话透传，**禁止做语义路由决策、禁止跨密级合批 Prefill、禁止使用未审计 `ptcRuntime` 计算业务指标**。

### 2.2 `dbt-labs/metricflow`（语义图谱与指标 SQL 编译参考）
* **v3.0 接入裁决**：**【弃用作在线核心运行时；仅借鉴其 `SemanticManifest` 语义模型与对称聚合算法，自研基于 `SQLGlot` 单趟 IR 的确定性编译器】**
* **现实边界与隐患核验**：
  1. **官方不支持核心主力引擎**：`dbt-labs/metricflow` 官方支持引擎面向 Snowflake/BigQuery/Databricks/Redshift/Postgres/DuckDB/Trino，**原生完全不支持 Apache Doris 与 MySQL**。
  2. **跨层加权 DAG 与双 AST 脆断**：MetricFlow 原生不支持横跨 `DWD 清洗 -> DIM 动态行业权重 -> DWS 子指标骨架对齐 -> What-If 比例重归一化` 的多层 DAG 与物化水位四重剪枝；若魔改其私有 `SqlPlanRenderer` 输出方言 SQL 后再交 `SQLGlot` 二次解析注 RLS，极易在 Doris Hints、窗口函数或方言差异处断链，甚至导致右表 RLS 注入外层 `WHERE` 篡改 `LEFT JOIN`（P0-5 / P1-2）。
* **收敛落地方案**：
  * 吸收 MetricFlow 的核心精华（实体主键基数守恒、禁止 `FOREIGN -> FOREIGN` 扇出路径、对称预聚合、半可加 `SemiAdditiveJoin` 与 SCD2 有效性区间），在单一 Python **`SQLGlot` 单趟 IR 编译器**内同层完成：四重物化剪枝 → 骨架对齐与对称聚合 → `COALESCE` NULL 防护与半开区间 SCD2 → `FROM` 子查询级结构化 RLS/CLS 注入 → Gate 2 静态代数校验 → 直接渲染 **Apache Doris / ClickHouse / MySQL-Safe / Spark** 目标方言 SQL。

### 2.3 `apache/gravitino`（统一物理元数据湖与标签治理）
* **v3.0 接入裁决**：**【保留并收敛定位：作为 Lakehouse + RDBMS/OLAP 的单向物理元数据、分区水位与 Tag 真源；剔除超现实的跨 7 引擎 Ranger 统一下推与实时列直方图幻想】**
* **现实边界与隐患核验**：
  1. **原生目录覆盖边界**：Gravitino 1.3.1 原生稳定支持 `jdbc-mysql`、`jdbc-doris`、`jdbc-clickhouse`、`hive`、`lakehouse-iceberg`、`lakehouse-paimon` 与 `Fileset`；**无原生 HBase 与 NebulaGraph Catalog**（且在本地 Docker Compose 部署 JDBC Catalog 时需显式挂载 `mysql-connector-j` / `clickhouse-jdbc` 驱动 jar）。
  2. **Ranger 下推覆盖边界**：Gravitino 的 Apache Ranger Authorization Pushdown 仅成熟覆盖 **Hive / Iceberg / Paimon / HDFS Fileset**，**不覆盖在线 Apache Doris、ClickHouse、MySQL、HBase 与 NebulaGraph**；且在线交互连接池为受控 Service Account，不能把在线 RLS 安全寄托于 Ranger 下推。
  3. **单向同步防脑裂**：PG 控制面与 Gravitino 双向同步必然产生冲突；Gravitino 也不提供全引擎 5ms 级实时列直方图采集。
* **收敛落地方案**：
  * 确立 **Gravitino 单向同步 → PG 控制面只读物理快照**，配合每晚 `information_schema` **Schema Drift 哨兵**（上游改列自动将受影响指标挂起为 `SCHEMA_DRIFT_SUSPENDED` 并早 8 点前告警唯一 Owner）。
  * **明确分层鉴权**：在线 Doris/CK/MySQL 由编译器执行**子查询级结构化 JSONB RLS 注入**；L3 离线 Spark/Kyuubi 作业经 Gravitino/Kerberos/Ranger 透传执行。
  * HBase 与 NebulaGraph 延后至 Phase 3+ 按真实 ROI 接入（v1 本地由 `RedisHashKvAdapter` 与 `PgAdjacencyGraphAdapter` 同构验证）。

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
