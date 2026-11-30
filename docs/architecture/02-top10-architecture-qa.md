# 企业级智能问数 Data Agent：Top 10 核心痛点架构博弈与专家子 Agent 对答实录

> **文档说明**：针对企业级智能问数落地中最致命的 10 个核心工程痛点（跨部门同名异义、跨层 DWD/DIM/DWS 加权计算、防高并发打崩集群、即时问数转持久化调度资产、零人工审查下 99%+ 准确率与幻觉消除、异构引擎 CRUD/图计算联邦、意图识别原子拆分与量化验收、存量代码/文档逆向知识蒸馏、多租户细粒度权限与防差分推理、基于 `deepseek-harness` 的确定性状态机防发散），主架构 Agent 向首席数据架构子 Agent 发起深度质询，并对整套工业级收敛方案进行了归纳整理。

---

## 核心架构共识（Executive Consensus）

在全部 10 个问题的深度博弈中，我们确立了本项目的三大基石法则：
1. **去裸写 SQL 化（De-SQLization via Ontology & Metric DAG）**：严禁 LLM 直接面对底层物理表自由生成百行 SQL。LLM 被严格限制在**“自然语言 -> 受控语义契约（`MetricQueryDSL`）”的编译器前端**，所有跨表 Join、粒度对齐、清洗过滤与加权合成，全部下沉到确定性的 **MetricFlow + DAG Compiler**。
2. **算力与资产闭环（CBO Gate & Question-to-Asset Flywheel）**：任何查询在触达物理引擎（MySQL / HBase / Doris / ClickHouse / Hive / Spark / Flink / NebulaGraph）前，必须通过 **QCRG（代价与路由网关）** 的四级车道分流与 `Semantic SingleFlight` 并发合并；高频细碎计算与 L3 重度计算通过 **MPS（物化升格评分）** 自动沉淀为 Doris 异步物化视图或 DolphinScheduler/Airflow 定时 ETL 资产。
3. **确定性 Harness 状态机 + 五道代数安全栅栏 + 保形弃权（Conformal Abstention）**：在 `deepseek-harness` 底座上，用 **宿主机确定性有限状态机（Host FSM）+ 强类型黑板（Typed Blackboard）** 取代多 Agent 自由聊天；通过五道确定性验证栅栏保证 99%+ 正确率，对 1% 未知长尾边界执行保形弃权并一键转专家固化。

---

## Top 10 架构痛点深度问答（Q&A 完整实录）

### Q1：【同词异义与本体消歧】当销售部和商业化部同时问“上月华东区核心客户净收入是多少”时，系统如何在意图识别节点实现 100% 确定性的口径路由与消歧，而不靠 LLM 猜字段？

#### 首席架构师子 Agent 方案：
引入 **带命名空间的企业本体注册表（Namespaced Enterprise Ontology Registry, NEOR）** 与 **基于 RBAC 上下文的确定性三态门控状态机**。

1. **三维坐标唯一寻址（User Context × Domain Namespace × Semantic Metric URI）**：
   每个指标与业务术语在语义层不是扁平词条，而是带作用域的唯一 URI：`metric://{domain}/{metric_code}@v{version}`：
   - **销售域（`sales`）**：`metric://sales/net_revenue`（含税签约合同额 - 退货冲红），`dim_filter://sales/core_customer`（年框签约额 $\ge 100$ 万）
   - **商业化域（`monetization`）**：`metric://monetization/net_revenue`（广告消耗现金流 + 返点冲抵 - 渠道分成），`dim_filter://monetization/core_customer`（近 30 天日均消耗 $\ge 5$ 万）
   - **财务域（`finance`）**：`metric://finance/net_revenue`（权责发生制已开票确认收入 - 税费 - 坏账准备）

2. **确定性上下文先验评分公式（Deterministic Prior Scoring）**：
   当输入 Query $Q$ 并携带调用者身份令牌 $U(\text{dept\_id}, \text{role\_id}, \text{default\_domain})$ 时，先通过 Aho-Corasick 自动机 + 向量检索召回所有同名候选指标 $m_i \in C_{\text{metric}}$，再计算确定性路由得分：
   $$S(m_i \mid U, Q) = w_1 \cdot \mathbb{I}(\text{domain}(m_i) == U.\text{dept}) + w_2 \cdot \mathbb{I}(\text{explicit\_domain}(Q) == \text{domain}(m_i)) + w_3 \cdot \text{CoOccur}(m_i, C_{\text{dim}}) - \infty \cdot \mathbb{I}(\neg \text{Perm}(U, m_i))$$
   - 权重设定：$w_2 = 10.0$（用户显式指定“按财务口径”最高优），$w_1 = 5.0$（提问者所属部门默认主权口径），$w_3 = 2.0$（修饰维度共现率，如“华东区”在销售域有销售大区维表映射，而在财务域仅按法人主体核算）。无权限项直接得 $-\infty$ 剔除。

3. **三态门控状态机（Tri-State Gating）**：
   设最高分候选为 $m_{(1)}$，次高分为 $m_{(2)}$，分差 $\Delta = S(m_{(1)}) - S(m_{(2)})$：
   - **Auto-Lock（自动锁定，$\Delta \ge 3.0$ 且同域粒度兼容）**：如销售部员工直接提问，销售域得分 $7.0$，商业化域得分 $2.0$，$\Delta = 5.0 \ge 3.0$，100% 锁定 `metric://sales/net_revenue`。同时在结果卡片顶部强制渲染**口径水印（Lineage Watermark）**：“当前采用【销售部】口径（签约额-退货）；核心客户定义：年框>=100万。[一键切换商业化/财务口径]”。
   - **Explicit-Clarify（强制追问澄清，$\Delta < 3.0$ 或跨部门高管提问）**：如 CEO 或战略部（无单一业务域归属，$w_1=0$）提问，销售域与商业化域得分差距 $\Delta = 0$。**状态机直接短路拦截（严禁进入 SQL 生成阶段）**，下发交互式口径选择卡片（支持单选或勾选“多口径同屏对比”）。
   - **Hard-Reject（跨域粒度不兼容熔断）**：若用户强行要求“用销售部的核心客户定义，算商业化广告实时消耗”，但两套体系的主键粒度（`crm_cust_id` vs `ad_advertiser_id`）在本体图谱中无 1:1 或 N:1 合法桥接表（Bridge Table），状态机直接报 `ONTOLOGY_GRAIN_MISMATCH` 并给出口径冲突说明。

---

### Q2：【跨层多阶段加权指标编排】针对横跨 DWD/DIM/DWS 多表清洗、多子指标计算再按权重合成的复杂指标，如何设计“声明式语义图谱（DAG）”替代 LLM 一次性生成几百行面条式 SQL？

#### 首席架构师子 Agent 方案：
采用 **声明式多层计算图谱（Declarative Metric DAG Spec）** + **防扇出膨胀对称聚合编译器（Grain-Aware Symmetric Aggregation Compiler）**。

1. **声明式语义图谱（YAML/JSON DAG Spec）**：
   将横跨 `DWD（明细清洗） -> DIM（维表权重对齐） -> DWS（子指标聚合） -> ADS（综合加权合成）` 的复杂逻辑显式建模为 4 阶段有向无环图：
   ```yaml
   metric_id: "metric://crm/customer_health_weighted_score@v2"
   grain: ["customer_id", "stat_month"]
   schedule_policy: "CRON(0 0 2 * * ?)" # T+1 凌晨2点调度
   nodes:
     - id: "stage1_clean_orders"
       layer: "DWD"
       source: "gravitino://prod_metalake/hive_catalog/dwd/fact_order_detail"
       mandatory_filter: "order_status NOT IN ('CANCEL', 'FRAUD', 'TEST') AND pay_amount > 0 AND is_deleted = 0"
       primary_key: ["order_id"]

     - id: "stage2_clean_tickets"
       layer: "DWD"
       source: "gravitino://prod_metalake/hive_catalog/dwd/fact_cs_ticket"
       mandatory_filter: "is_valid = 1 AND severity_level >= 2"
       primary_key: ["ticket_id"]

     - id: "stage3_sub_metric_retention"
       layer: "DWS"
       depends_on: ["stage1_clean_orders"]
       materialized_target: "gravitino://prod_metalake/doris_catalog/dws/dws_cust_retention_m"
       grain: ["customer_id", "stat_month"]
       agg_expr: "COUNT(DISTINCT active_day) * 1.0 / DAY(LAST_DAY(stat_month))"

     - id: "stage3_sub_metric_complaint_rate"
       layer: "DWS"
       depends_on: ["stage2_clean_tickets", "stage1_clean_orders"]
       materialized_target: "gravitino://prod_metalake/doris_catalog/dws/dws_cust_complaint_m"
       join_strategy: "PRE_AGG_FULL_OUTER_ON_GRAIN" # 核心：各自先按 grain 聚合再关联，根治扇出膨胀
       grain: ["customer_id", "stat_month"]
       agg_expr: "COALESCE(ticket_cnt, 0) * 1.0 / NULLIF(order_cnt, 0)"

     - id: "stage4_weighted_synthesis"
       layer: "ADS"
       depends_on: ["stage3_sub_metric_retention", "stage3_sub_metric_complaint_rate"]
       dim_joins:
         - table: "gravitino://prod_metalake/doris_catalog/dim/dim_customer_tier_scd2"
           on: ["customer_id", "stat_month"]
           temporal_mode: "AS_WAS" # 历史拉链时点对齐
       formula: >
         ROUND(
           (stage3_sub_metric_retention * 100.0 * dim_customer_tier_scd2.w_retention) +
           ((1.0 - LEAST(stage3_sub_metric_complaint_rate, 1.0)) * 100.0 * dim_customer_tier_scd2.w_service),
           2
         )
   ```

2. **编译器三大确定性代数保障**：
   - **Pre-Aggregation First（先对齐粒度后关联）**：所有 `DWD -> DWS` 子指标节点必须先在各自单表内 `GROUP BY grain`（如 `customer_id, stat_month`），产出主键唯一的 CTE 或中间表，**严禁跨事实表在明细层直接 Join 后再 SUM/COUNT**（彻底消灭 Chasm Trap / Fan-out 金额翻倍故障）。
   - **Dynamic DAG Pruning（物化水位感知动态剪枝）**：编译器编译该 DAG 时，自动查询 Gravitino 与调度元数据中的分区就绪水位（Watermark）。若 `stage3_sub_metric_retention` 对应的 Doris 物化表 `dws_cust_retention_m` 在 `stat_month='2026-10'` 分区已就绪，编译器自动砍掉 `stage1 -> stage3` 的 Hive DWD 扫描子树，直接改写为读取 Doris 物理 DWS 表，将 50 亿行扫描坍缩为 50 万行！
   - **Parameterized Weight Override（动态权重沙盘推演）**：由于权重公式与底层子指标物化解耦，当高管问“如果把客诉权重从 0.3 调到 0.5，排名怎么变？”，编译器仅在 `stage4` 注入动态参数重算顶层加权表达式，0.1 秒即可返回沙盘结果。

---

### Q3：【防止并发打崩与分级计算路由】如何设计一套基于 CBO（代价估算）+ 引擎特性感知的智能路由与并发熔断机制，防止自然语言问数把线上数据库和 OLAP 集群打崩？

#### 首席架构师子 Agent 方案：
设立独立的 **Query Cost & Routing Gateway（QCRG，查询代价与路由网关）**，执行“静态/动态双重 CBO 评估 + 四级计算车道隔离 + 语义级 SingleFlight 去重 + 集群水位动态背压”。

1. **5ms 级统一代价估算公式（Unified Cost Model）**：
   $$\text{Cost}(Q) = \alpha \cdot \sum_{t \in T} \left( \text{Rows}(t, P_{\text{pruned}}) \cdot \text{Width}(t) \cdot \psi_{\text{idx}}(t) \right) + \beta \cdot \sum_{j \in J} \left( \text{Card}(L_j) \times \text{Card}(R_j) \cdot \phi_{\text{join}}(j) \right) + \gamma \cdot \text{ShuffleBytes}(Q)$$
   - **硬红线 1（无分区键立斩）**：任何命中行数 $> 10^7$ 的 Hive/Iceberg/Doris/ClickHouse 事实表但 `WHERE` 未包含分区键（Partition Key）的查询，$\text{Cost} \to \infty$，100% 拒绝下发。
   - **硬红线 2（OLTP 与 KV 保护）**：MySQL 只读从库严禁跨表 `GROUP BY` 或扫描行数 $> 10^5$；HBase 若无精确 RowKey / PrefixFilter（即 $\psi_{\text{idx}} = 1.0$ 全表扫），$\text{Cost} \to \infty$，立即拦截。

2. **四级计算车道（4-Tier Execution Lanes）**：
   - **L0 亚秒级点查与缓存车道（< 200ms）**：Semantic Cache（Redis）、HBase RowKey 精确点查、MySQL 主键点查。令牌桶 QPS $\le 500$。
   - **L1 秒级交互式 OLAP 车道（< 3s）**：扫描行数 $< 5 \times 10^7$，优先路由至 **Apache Doris**（命中 Rollup/物化视图/星型 Join）或 **ClickHouse**（单大宽表极速聚合）。绑定 Doris `wg_agent_fast` 资源组（单查询内存 $\le 4\text{GB}$，超时 15s）。
   - **L2 近线联邦与图计算车道（3s ~ 60s）**：扫描行数 $5 \times 10^7 \sim 10^9$，或含 **NebulaGraph** 图遍历（强制限制 `MAX_HOP <= 3` 且单起点展开边数 `< 10,000`，防超级节点打爆内存）。走异步微批队列 + WebSocket 进度流，单部门并发槽位 $\le 3$。
   - **L3 离线重度批处理车道（> 60s）**：扫描行数 $> 10^9$ 或跨多层 DWD 大 Shuffle。**严禁同步执行！** 立即熔断并返回交互卡片，由用户确认后提交 **Spark on K8s / Kyuubi** 离线弹性队列异步执行，完成后通过飞书/企微卡片推送。

3. **Semantic SingleFlight（语义级并发合并）与动态背压**：
   - 当早高峰 200 个销售同时问“昨天华东区战报指标”，网关对规范化后的 `Canonical MetricQueryDSL` 计算 SHA-256 指纹，200 个并发请求在网关层合并为 **1 次物理数据库查询**，其余 199 个请求共享监听同一个 Future，结果返回后一次性广播。
   - 实时监控 Doris BE / ClickHouse 节点 CPU 与内存水位：当集群 CPU $> 80\%$ 时，自动将 L1 准入阈值下调 50%，非高优查询平滑降级至 L2 排队。

---

### Q4：【即时问数转持久化资产（Text-to-Pipeline）】当用户问出一个需要跑批 20 分钟的复杂指标，或者某个细碎计算被高频询问时，系统如何自动识别并将其升格为“预计算物化资产 + 定时调度任务”？

#### 首席架构师子 Agent 方案：
构建 **Query-to-Asset 自动化演进守护进程（Asset Evolution Daemon）**，打通 Data Agent 与数仓调度系统（DolphinScheduler / Airflow）及 Doris 物化视图引擎。

1. **物化升格收益评分公式（Materialization Promotion Score, MPS）**：
   对所有问数日志的规范化 AST 提取公共子图模式（Sub-DAG Pattern $P$，剥离具体时间参数后的结构树），每日/实时计算：
   $$\text{MPS}(P) = \frac{\text{Freq}_{7d}(P) \times \text{AvgCost}(P) \times \text{UserSpread}(P)}{\text{StorageCost}(P) \times \text{RefreshFreq}(P)}$$
   - 当 $\text{Freq}_{7d}(P) \ge 15$ 且单次耗时 $> 3\text{s}$（高频细碎重计算），或用户在 L3 熔断卡片上点击“每日定时订阅该复杂指标”时，触发自动升格流水线。

2. **四步自动化 Text-to-Pipeline 交付闭环**：
   - **Step 1 公共最大公约数粒度提取（Frequent Sub-DAG Rollup）**：识别多个相似提问的最小公共维度集（例如不同用户按 `region`、`industry`、`region + industry` 查同一组加权子指标），自动合并为包含 `{dt, region, industry}` 粒度的候选 DWS 汇总表或 Doris 异步物化视图。
   - **Step 2 调度代码与血缘自动生成（DAG CodeGen）**：
     - 轻量/准实时级：自动生成 **Doris Async Materialized View** DDL（`BUILD IMMEDIATE REFRESH AUTO ON SCHEDULE EVERY 1 HOUR`）。
     - 跨层重度级：通过模板引擎生成标准 **dbt model / Spark SQL** 脚本，并根据 Gravitino 血缘自动解析上游依赖表（如 `dwd_fact_order`、`dim_customer`）在 DolphinScheduler 中的 Task Node ID，调用 DolphinScheduler OpenAPI 在 `AI_Managed_Assets` 空间下自动编排定时工作流。
   - **Step 3 沙箱回填与双跑对账（Backfill & Shadow DQC）**：自动回填最近 7 天分区，并注入数据质量探针（非空率、主键唯一性、与原始查询 Checksum 100% 一致性校验）。
   - **Step 4 语义路由表热挂载（Aggregate-Aware Hot-Swap）**：验证通过后，将该物化表写入 Gravitino 与 Ontology Registry 的 `materialization_bindings` 表。此后任何匹配该子图的自然语言问数，编译器自动透明重写为直查新物化表，耗时从 20 分钟降至 200 毫秒。

---

### Q5：【零人工审查的 99%+ 正确性保障体系】在没有数据工程师逐条人工审核 SQL 的前提下，如何通过架构设计把最终数据交付准确率推向 99%+？如果遇到那 1% 的未知边界怎么办？

#### 首席架构师子 Agent 方案：
依靠 **“受限语法编译 + 五道确定性代数与统计验证栅栏 + 保形弃权协议（Conformal Abstention）”**，将准确率从概率问题转化为确定性工程问题。

1. **五道确定性验证栅栏（5-Stage Deterministic Verification Gates）**：
   - **Gate 1：Grammar-Constrained Metric DSL（受限语义生成）**：85%+ 的标准与复合指标问数，LLM **不写一行 SQL**，只输出 JSON Schema 强约束的 `MetricQueryDSL`，由 100% 经过单元测试的 MetricFlow + DAG Compiler 生成物理 SQL，语法与 Join 逻辑错误率 $= 0\%$。
   - **Gate 2：Static Algebraic & Schema Validator（静态关系代数与元数据校验）**：对 15% 需要生成受限 Ad-hoc SQL AST 的长尾查询，使用 `SQLGlot` 解析 AST 并校验：① 所有库/表/列/枚举值 100% 存在于 Gravitino Catalog 与倒排值索引中；② **粒度守恒与防扇出定理检查**：一旦检测到未先聚合的 `1:N / M:N` 多事实表关联、或对 `semi_additive`（如期末库存余额）指标使用了跨期 `SUM()`，静态验证器直接判 `ALGEBRAIC_VIOLATION` 拦截。
   - **Gate 3：Dual-Path Back-Translation Consensus（逆向回译交叉验证）**：独立的小型 Verifier 模型将编译出的物理 SQL AST 逆向翻译为自然语言结构化口径描述，与用户原始问题及部门本体定义做 NLI（自然语言推理）等价性比对，一致性得分 $< 0.98$ 立即拦截。
   - **Gate 4：Post-Execution Statistical Sanity Guard（执行后统计分布与常识守门员）**：查询执行出结果后，自动经过统计探针校验：① 历史基线 $Z\text{-Score}$ 检验（偏离近 30 天均值 $> 4\sigma$ 触发告警复核）；② 边界与不变量断言（ 비율/转化率 $\in [0, 1]$、非负指标 $\ge 0$、子集之和 $\le$ 全集总额、核心维度 `NULL` 占比 $< 1\%$）。
   - **Gate 5：Verifiable Data Receipt（白盒数字凭证同屏交付）**：每个结果卡片强制附带自动生成的口径身份证（采用哪个部门口径、计算公式、底层物理表、数据截止时间、校验通过徽章）。

2. **1% 未知边界的自治处理：保形弃权协议（Conformal Abstention Protocol）**：
   定义综合确定性置信度：
   $$C_{\text{total}} = \mathbb{I}_{\text{OntologyHit}} \times \mathbb{I}_{\text{StaticAlgebraPass}} \times P_{\text{BackTrans}} \times \mathbb{I}_{\text{SanityPass}}$$
   - 当遇到那 1% 的极端未知问题导致 $C_{\text{total}} < 0.99$ 时，**严禁强行猜一个可能错误的数字返回给业务方**（宁可诚实拒识并给出半成品，绝不输出幻觉毒化决策）。
   - 系统自动进入 **`SAFE_ABSTENTION`（安全弃权与半成品交付）**：向用户展示目前已 100% 确认的子指标数据与卡壳的未知逻辑点，并提供**【一键转数据值班专家 15 分钟快审】**按钮。专家在后台确认或补充 3 行 YAML 后，结果立即推送给用户，且该新口径永久并入 99%+ 确定性知识库。

---

### Q6：【异构引擎联邦查询与 CRUD/计算特性适配】一个复杂问题如果同时涉及 MySQL 维表、HBase 用户画像标签、Hive/Doris 交易明细、图数据库二度关联关系，如何做跨引擎联邦计算或数据协同？

#### 首席架构师子 Agent 方案：
采用 **“有向高选择率算子下推（High-Selectivity Pushdown）+ Apache Arrow / RoaringBitmap 内存零拷贝传递 + 分阶段 DAG 编排”**，严禁把亿级大表拉到单一联邦节点做内存 Join。

以典型跨四源风控商机查询为例（**NebulaGraph 图关系 + HBase 千维画像 + MySQL 实时账户状态 + Doris 亿级交易聚合**）：
1. **Stage 1 图计算子图剪枝（NebulaGraph）**：
   下推 nGQL 执行 2 度拓扑遍历（限制最大跳数与单点度数），100ms 内从十亿边中筛出高关联实体 ID 集合 $S_1$（如 50,000 个 `user_id`）。
2. **Stage 2 KV 引擎并发批量点查（HBase Async BatchGet）**：
   将 $S_1$ 转换为 HBase `RowKey` 列表，调用异步并行 `Table.get(List<Get>)` 批量读取画像列族 `cf:risk_score` 与 `cf:tags`（**绝不触发 HBase 全表 Scan**），过滤出符合画像条件的目标集合 $S_2$（缩减至 3,000 人）。
3. **Stage 3 OLTP 只读从库主键核验（MySQL Replica Batch PK Lookup）**：
   将 $S_2$ 按每批 1,000 个 ID 分片，向 MySQL 只读从库执行主键 `WHERE user_id IN (...) AND status = 'ACTIVE'` 查询，15ms 内产出集合 $S_3$（缩减至 1,200 人）并封装为 **Apache Arrow RecordBatch** 或 **64-bit RoaringBitmap**。
4. **Stage 4 OLAP 聚合与最终拼装（Apache Doris）**：
   - 若 $|S_3| \le 5,000$：直接注入 Doris 分区裁剪 SQL 或通过 Bitmap Filter 下推完成亿元级交易明细的秒级聚合。
   - 若中间集 $|S_3| > 50,000$：联邦执行器通过 **Doris Arrow Flight SQL / Stream Load** 将中间 Arrow 表毫秒级写入 Doris 临时内存/会话表，在 Doris 内部利用 MPP Colocate/Broadcast Join 完成最终指标计算。

---

### Q7：【意图识别节点的边界切分与可验收契约】作为最顶级的入口，意图识别（Intent & Ontology Resolution）应该拆分为哪几个原子步骤？每一步的输入输出 JSON Schema 契约是什么？如何做到可量化验收？

#### 首席架构师子 Agent 方案：
将黑盒的“意图识别”切分为 **5 个职责单一、强类型 JSON Schema 约束、可独立单元测试与离线 Benchmark 验收的原子节点**：

| 步骤序号与原子节点名称 | 核心职责与内部实现机制 | 输入契约 (Input) | 输出契约 (Output Schema 核心字段) | 独立量化验收红线 (Acceptance SLA) |
| :--- | :--- | :--- | :--- | :--- |
| **Step 1: 指代消解与时间锚点归一化**<br>(`CorefAndTimeNormalizer`) | 结合会话短期记忆还原代词（“他们”、“同比上期”），并用**确定性日历引擎**将“上个月/Q3/大促期间”转为精确日期区间與粒度 | `raw_query`, `session_history`, `current_timestamp`, `corp_calendar` | `rewritten_query`, `time_anchors: [{start, end, grain, calendar_type}]`, `is_follow_up` | 时间表达式转换准确率 **= 100%**；多轮指代还原 Exact Match **≥ 98.5%** |
| **Step 2: 分析范式分类与语法槽位抽取**<br>(`IntentAndSlotExtractor`) | 判定 7 大问数范式（`METRIC_QUERY` / `DRILL_DOWN` / `ROOT_CAUSE` / `FUNNEL` / `ENTITY_360` / `WHAT_IF` / `META_QA`），抽取原始指标词、维度词、过滤短语 | Step 1 输出的 `rewritten_query` | `intent_type`, `raw_metrics[]`, `raw_dimensions[]`, `raw_filters: [{field_hint, op, raw_val}]`, `modifiers[]` | 意图分类 Macro-F1 **≥ 99.0%**；关键槽位召回率（Slot Recall）**≥ 99.5%** |
| **Step 3: 企业本体绑定与实体枚举值链接**<br>(`OntologyAndValueLinker`) | 将原始词映射到 NEOR 本体 URI（召回多部门候选），并通过 **ES/BM25 + 向量倒排字典** 将过滤值（如“华东”）对齐到数据库真实枚举值（`'CN_EAST'`） | Step 2 槽位 + `UserSecurityContext` | `metric_candidates: [{uri, domain, prior_score}]`, `bound_dimensions: [{uri, grain}]`, `bound_filters: [{dim_uri, db_enum_val, link_score}]` | Top-1 实体绑定准确率 **≥ 99.0%**；数据库枚举值捏造幻觉率 **= 0%** |
| **Step 4: 三态口径消歧与粒度拓扑校验**<br>(`DisambiguationAndGrainGate`) | 执行 Q1 的三态门控算法（`AUTO_LOCK` / `CLARIFY` / `REJECT`），并在本体图谱上验证指标与维度之间是否存在合法无扇出的 Join 路径 | Step 3 候选集 + 本体连通图 (Join Graph) | `gate_status: "AUTO_LOCKED" \| "NEED_CLARIFY" \| "REJECTED"`, `locked_domain`, `clarification_card`, `join_path_dag` | 跨部门口径歧义漏报率（False Negative）**< 0.1%**；非法粒度拦截率 **= 100%** |
| **Step 5: 规范化语义查询契约签发**<br>(`CanonicalDSLEmitter`) | 生成唯一可被 MetricFlow / DAG Compiler 消费的强类型 AST 契约，附带必选业务清洗谓词与口径水印元数据 | Step 4 锁定对象 + 部门安全上下文 | `CanonicalMetricQueryDSL`（含 `dsl_version`, `metric_dag_uris`, `grain`, `time_window`, `filter_ast`, `rls_context`, `lineage_watermark`） | JSON Schema 校验通过率 **= 100%**；2000 条企业 Golden Benchmark 端到端 AST 等价率 **≥ 99.2%** |

---

### Q8：【代码与历史资产逆向知识抽取（OpenAI 模式）】企业现有的口径往往藏在老旧的 Spark/Hive ETL 脚本、dbt 模型、飞书/企微文档和 BI 报表 SQL 里，如何构建自动化的知识蒸馏管线喂给 Semantic Layer？

#### 首席架构师子 Agent 方案：
借鉴 OpenAI In-house Data Agent 的代码库知识蒸馏架构，构建 **“SQL AST 静态血缘解析（确定性骨架）+ BI/文档语义锚定（业务血肉）+ 冲突自动分裂与沙箱校验”** 的四阶自动化蒸馏管线：

1. **第一阶：ETL 代码与 BI SQL 的 AST 算子指纹提取（`SQLGlot` + `ANTLR`）**：
   扫描 Git 仓库中的 Spark/Hive SQL、DolphinScheduler 调度脚本、dbt 模型以及 Superset/Tableau/FineBI 后台查询日志：
   - 构建 **字段级计算血缘图（Column-Level Expression Lineage）**，提取每个 `DWS/ADS` 指标字段的完整聚合表达式树、上游 `DWD/DIM` 来源表、`JOIN` 条件以及高频共现的 `WHERE` 清洗条件（如 `is_deleted=0 AND status!=9` 自动识别为该表的 `mandatory_filter`）。
   - **表达式代数归一化（Canonical Expression Hashing）**：将等价写法（如 `SUM(IF(a=1, b, 0))` 与 `SUM(CASE WHEN a=1 THEN b ELSE 0 END)`）归一化为同一 AST Hash。
2. **第二阶：多源业务语义对齐（Cross-Modal Semantic Grounding）**：
   - 提取 BI 报表的图表标题、字段中文展示名（Alias）、数据字典注释，以及飞书/企微知识库中的指标口径文档。
   - 通过 LLM 结构化抽取器将文档中的自然语言公式与第一阶提取的 AST 表达式树进行 **树结构对齐（AST-to-Doc Alignment）**，自动为冷冰冰的物理字段挂载业务中文名、所属部门命名空间和业务解释。
3. **第三阶：同名异义冲突自动检测与命名空间分裂**：
   - 当管线发现同一中文词“净收入”在销售看板 SQL 和商业化 ETL 脚本中对应的 `Canonical Expression Hash` 不同时，**自动分裂为 `metric://sales/net_revenue` 与 `metric://monetization/net_revenue`**，并自动生成 AST Diff 摘要（如：“销售口径来源于 `dws_sales_order` 未扣返点；商业化口径来源于 `dws_ad_billing` 扣除了 `rebate_amt`”）。
4. **第四阶：置信度分级上架**：
   - 在生产调度和核心 BI 看板中稳定运行 $>30$ 天且血缘闭环的指标，自动生成 MetricFlow / NEOR YAML 定义并标记为 `TIER_A_AUTO_CERTIFIED`；存在文档与代码冲突的标记为 `TIER_B_PENDING_OWNER`，推送可视化卡片给表 Owner 一键确认。

---

### Q9：【细粒度权限与多租户安全沙箱】不同部门、不同职级人员通过同一个统一自然语言界面问数，如何确保行级（RLS）、列级（CLS）、指标级（MLS）以及跨表关联时的差分隐私/防越权推理？

#### 首席架构师子 Agent 方案：
践行 **“零信任 LLM 安全准则（Zero-Trust LLM Security）”**——绝不依赖 Prompt 让 LLM 自己做权限过滤，所有权限强制在 **确定性 AST 编译层与 Apache Gravitino / Ranger 网关层** 执行：

1. **MLS（指标级权限）前置裁剪**：在意图识别 Step 3 召回阶段，直接按用户 IAM Token 中的 `role_scopes` 过滤本体库。无权访问的指标（如普通员工查“高管薪酬包”或“公司毛利底盘”）直接拦截返回 `ERR_METRIC_PERMISSION_DENIED`。
2. **CLS（列级权限、脱敏与防侧信道盲注）**：
   - 敏感列（标记为 `PII_HIGH` / `CONFIDENTIAL`）在无授权用户的投影列中自动改写为脱敏算子（如 `MASK_MOBILE(phone)`）。
   - **防 `WHERE / HAVING / ORDER BY` 侧信道探测**：若用户无权查看 `base_price`（底价）或 `salary`，编译器**严禁该列出现在 `WHERE`、`HAVING`、`JOIN ON` 和 `ORDER BY` 的任何节点中**（防止攻击者通过 `WHERE salary > 50000` 二分法盲猜出具体数值）。
3. **RLS（行级权限 AST 强制谓词注入）**：
   编译器根据用户的组织架构与地域授权表，在 AST 最底层的每一个物理表扫描节点强制包裹不可绕过的安全谓词（例如销售经理只能看 `region_code IN ('CN_EAST') AND sales_team_id = 'T_04'`），并与 Doris Row Policy / Apache Ranger 双重对齐。
4. **防小样本差分推理攻击（$k$-Anonymity & Differencing Guard）**：
   - **最小聚合基数保护（$k$-Anonymity Enforcement）**：针对敏感度量（薪酬、佣金、客单底价）的聚合查询，编译器自动在顶层注入 `HAVING COUNT(DISTINCT entity_id) >= 5`。若某次查询圈出的样本不足 5 人（例如试图通过多维条件精确锁定某 1 个人的均值），直接拒绝返回具体数值。
   - **互补差集攻击拦截（Complementary Differencing Guard）**：在会话滑动窗口内记录查询影响的实体集合 Bitmap 指纹；若检测到相邻两次聚合查询的样本对称差 $|S_A \ominus S_B| < 5$（企图用 10 人总和减去 9 人总和算出第 10 人隐私），网关立即触发差分隐私阻断。

---

### Q10：【基于 DeepSeek-Harness 的 Multi-Agent 协同防发散】Multi-Agent 极易出现死循环、上下文爆炸、Agent 之间互相甩锅或延迟高达几分钟。在 DeepSeek-Harness 底座上，如何设计确定性的状态机编排（Deterministic Harness Loop）保证低延迟与高收敛？

#### 首席架构师子 Agent 方案：
在 `deepseek-harness` 底座上，彻底摒弃“自治多 Agent 自由群聊（Autonomous Chat）”模式，采用 **“宿主机确定性有限状态机（Host FSM）+ 强类型共享黑板（Typed Blackboard）+ 快慢路径短路 + 有界错误码路由”**：

1. **Harness Host FSM 掌控全局控制流，Sub-Agent 降级为无状态纯函数算子**：
   - 控制流（下一步调哪个节点、是否重试、是否追问用户、是否并行扇出）**100% 由宿主 Python/Rust 确定性状态机代码根据返回状态码裁决**，不靠 LLM 决定流程跳转。
   - 每个 Sub-Agent 仅接收极简的结构化输入，输出严格符合 Pydantic / JSON Schema 的结构化对象。
2. **Typed Blackboard（强类型黑板）根治上下文爆炸**：
   - Agent 之间**严禁传递冗长的思维链（CoT）或历史对话全文**。
   - Harness 维护一个强类型的 `QueryBlackboard` 状态对象，每个 Agent 执行后只将结构化契约（几百字节 JSON）写入对应槽位，立即丢弃中间推理 Token，保证每个子 Agent 的 Context 始终控制在 $< 2,000$ Tokens。
3. **三层快慢路径短路（Fast-Path Short-Circuiting）保障极致低延迟**：
   - **Fast-Path 0（模板/缓存直通，< 150ms）**：高频参数化问数直接命中 AST 模板缓存，0 次大模型调用。
   - **Fast-Path 1（标准单域/跨层注册指标，1.2s ~ 2.5s）**：仅需 **1 次** LLM 调用（完成 Step 1~3 意图与槽位提取），后续消歧打分、DAG 编译、RLS 注入、CBO 网关、物理执行全部由确定性代码在 300ms 内完成！
   - **Slow-Path 2（复杂异动归因 / 跨源探索，4s ~ 10s）**：当用户问“为什么毛利率下降”时，Harness 读取预定义的归因拆解树，利用 `deepseek-harness` 的并行扇出（Parallel Fan-out）同时向 Doris 发射多条维度切片查询，最后仅调 **1 次** `Insight Narrator Agent` 汇总归因报告。
4. **有界自愈预算与精确错误码路由（Bounded Self-Healing）**：
   - 全局硬预算：`MAX_LLM_CALLS = 3`、`MAX_AST_REPAIR_RETRY = 1`、`GLOBAL_SLA_TIMEOUT = 12s`。
   - 失败时按精确 `ErrorCode` 状态转移：`ONTOLOGY_AMBIGUITY` 直接转用户澄清；`CBO_COST_EXCEEDED` 直接转 L3 异步跑批确认；`AST_COMPILE_ERROR` 最多允许 `Repair Agent` 修正 1 次，若仍不通过立即转入 Q5 的 `SAFE_ABSTENTION` 保形弃权，绝不死循环。
