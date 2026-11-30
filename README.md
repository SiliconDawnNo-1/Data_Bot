# Data_Bot：企业级智能问数 Multi-Agent 平台（架构设计与规范交付库）

> **底座架构**：`deepseek-ai/deepseek-harness` (Cordis 微内核 + Super-agent `Router/Worker` 双层编排) + `apache/gravitino` (统一元数据湖与跨域权限治理) + `dbt-labs/metricflow` & 自研 `Weighted DAG Compiler` (声明式语义与跨层加权计算图编译器)

本项目旨在为拥有复杂多业务域、多源异构存储与计算引擎（**MySQL、Hive、HBase、ClickHouse、Apache Doris、Spark、Flink、数据湖 Iceberg/Paimon、图数据库 NebulaGraph**）的企业，构建一套**“跨部门同词异义 100% 确定性消歧、跨层（DWD/DIM/DWS）加权指标自动编排、高并发四级 CBO 路由防打崩、即时问数自动沉淀为调度资产（Text-to-Pipeline）、零人工审查下交付准确率 $\ge 99\%$”**的生产级智能问数（Data Agent）系统。

---

## 核心架构交付物索引（Phase 0: 总体架构、场景、调研与契约设计）

| 序号 | 交付物路径 | 核心内容摘要 |
| :--- | :--- | :--- |
| **01** | [`docs/architecture/00-master-architecture-blueprint.md`](docs/architecture/00-master-architecture-blueprint.md) | **总技术架构蓝图**：7 层企业级融合架构全景图、收敛技术栈选型表、完整 Monorepo 项目目录结构、端到端主流程时序图与跨引擎联邦/资产晋升流程图。 |
| **02** | [`docs/scenarios/01-scenarios-and-resource-matrix.md`](docs/scenarios/01-scenarios-and-resource-matrix.md) | **第一性原理与 3×Top 10 场景矩阵**：4 条第一性原理公理推导；**高频场景 Top 10、未解决好痛点场景 Top 10、业务价值最大场景 Top 10**（含数据量级与引擎消耗）；7 大异构引擎 CRUD/计算边界红线表、四级 CBO 防打崩路由网关与 `Question-to-Asset` 资产晋升规范。 |
| **03** | [`docs/architecture/02-top10-architecture-qa.md`](docs/architecture/02-top10-architecture-qa.md) | **Top 10 核心痛点专家子 Agent 深度对答实录**：针对同词异义三维消歧公式、跨层 DAG 防扇出编译、5ms CBO 代价模型与 SingleFlight、Text-to-Pipeline MPS 评分、99%+ 五道栅栏与 1% 保形弃权、跨四源 Arrow/Bitmap 联邦、5 步意图契约、OpenAI 模式代码逆向蒸馏、MLS/RLS/CLS/$k$-匿名差分隐私、DeepSeek-Harness 确定性 FSM 防发散的完整工程解答。 |
| **04** | [`docs/research/03-industry-and-opensource-research.md`](docs/research/03-industry-and-opensource-research.md) | **全球五大标杆与三大开源底座深度调研报告**：深度剖析 **OpenAI In-house Data Agent、Databricks Unity Catalog Metric Views & Genie、Palantir Ontology、Google Looker Semantic Layer、xAI Grok Data Bot**，以及 **`deepseek-harness`（含公众号《Super-agent 设计探索》）**、**`dbt-labs/metricflow`**、**`apache/gravitino`** 源码级机制与接入裁决。 |
| **05** | [`docs/architecture/04-functional-modules-and-verification.md`](docs/architecture/04-functional-modules-and-verification.md) | **功能模块详细设计、意图识别验收与四阶段落地路径**：6 大核心模块接口契约、顶级入口“五步原子意图识别”真实场景走查与量化验收标准、四大技术路线优缺点对比、零人工审查 99%+ 验证闭环及 16 周四阶段分批实施路线图。 |
| **06** | [`schemas/sql_ddl/01_data_agent_control_plane_ddl.sql`](schemas/sql_ddl/01_data_agent_control_plane_ddl.sql) | **核心元数据库完整 DDL（15 张表）**：涵盖部门命名空间、用户安全上下文、四维权限策略、异构引擎特征与统计直方图、企业本体（NEOR）、跨层加权指标 DAG 节点、跨部门对账桥、Harness 强类型黑板审计日志、保形弃权快审工单、物化资产自动晋升与代码逆向蒸馏任务表。 |
| **07** | [`schemas/intent/canonical_metric_query_dsl_v2.schema.json`](schemas/intent/canonical_metric_query_dsl_v2.schema.json) | **意图识别五步原子流水线 JSON Schema 契约**：定义 Step 1（时间/指代）-> Step 2（意图/槽位）-> Step 3（本体/枚举值链接）-> Step 4（三态门控消歧）-> Step 5（`CanonicalMetricQueryDSL`）的强类型验收标准。 |
| **08** | [`schemas/ontology/enterprise_domain_ontology_example.yaml`](schemas/ontology/enterprise_domain_ontology_example.yaml) | **跨部门同词异义本体定义与对账桥 YAML**：示范销售部、商业化部、财务部在同一数仓下对“核心客户”、“净收入”的命名空间隔离定义及高管一键对账桥公式。 |
| **09** | [`schemas/metrics/multi_stage_weighted_metric_dag.yaml`](schemas/metrics/multi_stage_weighted_metric_dag.yaml) | **跨层（DWD->DIM->DWS->ADS）多子指标清洗与权重合成 DAG YAML**：示范横跨 Iceberg、Hive、MySQL、NebulaGraph、Doris 的 4 阶段有序清洗、防扇出子指标预聚合、SCD2 动态行业权重对齐、综合加权合成与 DolphinScheduler 定时调度绑定。 |
