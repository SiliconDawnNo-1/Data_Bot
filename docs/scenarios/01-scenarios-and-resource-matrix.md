# 企业级智能问数 Data Agent：第一性原理思考与 3×Top 10 场景及防打崩资源治理矩阵

> **文档定位**：本文件基于**第一性原理（First-Principles Thinking）**剖析企业级智能问数（Data Agent）的本质矛盾，并完整拆解用户要求的三大 Top 10 业务场景矩阵（高频场景 Top 10、行业未解决痛点场景 Top 10、业务价值最大场景 Top 10），同时给出每个场景对应的**数据量级、涉及存储/计算引擎、并发资源消耗模型、防打崩路由与资产化治理方案**。

---

## 一、 基于第一性原理（First Principles）的本质解构

传统的 Text-to-SQL 项目在企业落地中 **90% 以上失败**，其根本原因在于违背了企业数据计算的四条物理与逻辑铁律。我们从第一性原理出发，将问题还原为最基本的公理：

### 公理 1：自然语言的“高熵模糊性”与企业经营指标的“零容忍确定性”不可直接映射
* **错误范式（Naive Text-to-SQL）**：`Natural Language (高熵) --[LLM 端到端猜测]--> Raw Physical SQL (极易幻觉)`。
* **第一性原理推导**：
  * 同一句“上个月华东区净收入”，在**销售部**指的是 `签约合同额 - 商业折扣`（读取 MySQL CRM 同步到 Doris 的 `dws_sales_contract_d`），在**商业化部**指的是 `广告消耗现金流 + 返点冲抵 - 渠道分成`（读取 Hive/ClickHouse 的 `dws_ad_rev_billing_d`），在**财务部**指的是 `已开票确认收入 - 税费 - 坏账准备`（读取 `ads_fin_recognized_rev_m`）。
  * Physical Schema（物理表名、字段名）是面向存储与 ETL 工程师设计的，**不是业务语义的载体**。
  * **架构必然结论**：**绝对禁止 LLM 直接面对物理表裸写复杂业务指标 SQL**。必须在 LLM 与物理表之间插入一层不可绕过的**形式化企业本体与语义层（Enterprise Ontology & Declarative Metric Layer）**。LLM 的职责只能是：**将自然语言编译为受控的语义意图 AST（Intent AST / MetricQuery DSL）**，再由确定性的语义编译器（MetricFlow + 自研 DAG Compiler）100% 确定性地编译为目标引擎方言 SQL。

### 公理 2：企业级复杂指标的本质是“有向无环计算图（DAG）”，而非单条扁平 SQL
* **现实复杂性**：企业核心指标经常横跨 `ODS/DWD（明细清洗与去重） -> DIM（多维属性维表对齐、SCD Type 2 历史拉链快照） -> DWS（多个子指标聚合） -> 复合指标层（多子指标按业务周期/权重系数综合加权）`。
* **第一性原理推导**：
  * 让 LLM 在一次推理中写出包含 6 层 CTE、8 张跨层表 Join、带异常值清洗和分段权重公式的 300 行 SQL，其语法与逻辑同时正确的概率低于 $(0.9)^{15} \approx 20.6\%$。
  * **架构必然结论**：必须采用**分层指标声明式编排（Layered Metric DAG）**。每个原子清洗规则、基础度量（Measure）、派生子指标（Sub-Metric）和加权综合公式（Weighted Composite Formula）都在语义注册中心显式声明。问数时，Agent 只需定位到顶层指标节点，编译器自动展开依赖树，并优先命中已经物化的 DWS/ADS 中间层节点（**剪枝计算 Pruning**），仅对未物化的增量部分发起计算。

### 公理 3：交互式问数的“秒级并发诉求”与离线大数据的“重吞吐分布式物理极限”天然冲突
* **核心矛盾（防打崩命题）**：
  * 过去企业跑批（Spark/Hive）是在凌晨挂在调度器（DolphinScheduler/Airflow）上，按计划分配 YARN/K8s 队列，跑几小时算出 T+1 结果。
  * 一旦开放全员自然语言问数，100 个业务人员在上午 10:00 同时用自然语言提问，若其中 20 个问题触发了对 50 亿行 DWD 明细表的跨表 Join 与全表扫描，ClickHouse/Doris 的内存瞬间 OOM，或者 Spark 队列占满导致核心生产任务雪崩。
  * 同时，MySQL（行存事务库，怕大扫描）、HBase（RowKey 点查毫秒级，全表扫必挂）、ClickHouse（单表宽表极快，多表大 Join 极弱）、Doris（MPP 多表 Star-Join 强，但并发上限受限于 FE/BE 内存）、Hive/Spark（高吞吐高延迟，分钟级启动）、图数据库（多跳遍历强，全图聚合弱）——**各引擎的 CRUD 与计算物理特性截然不同**。
* **架构必然结论**：
  1. **语义重写与物化路由优先（Roll-up & Materialization First）**：任何问数请求先经过**物化视图匹配器（Materialization Matcher）**，能查 ADS/DWS 预计算结果的绝不下钻 DWD。
  2. **CBO 代价预估与四级流量路由闸门（4-Tier Cost-Based Routing Gate）**：在真正执行物理 SQL 前，强制调用目标引擎 `EXPLAIN` + Gravitino 统计信息估算扫描行数（Scan Rows）、内存峰值（Peak Memory）和预估耗时（Estimated Latency），按 L0（缓存毫秒级）、L1（OLAP 在线秒级）、L2（联邦/中度计算十秒级）、L3（离线重度批计算熔断转异步调度）四级分流。
  3. **Text-to-Pipeline 问数资产化飞轮**：任何被拦截到 L3 的重度查询，或连续被不同人高频询问的 L2 细碎计算，系统自动生成物化视图 DDL 与定时调度 DAG（提交至调度器），把“一次性问数”沉淀为“企业持久化数据资产”。

### 公理 4：“零人工审查且 99%+ 准确率”只能靠“形式化验证 + 双轨沙箱对账”，不能靠“LLM 自省”
* **第一性原理推导**：
  * LLM 审查自己生成的 SQL（LLM-as-a-Judge）存在同源盲区，无法达到 99% 工业级红线。
  * **架构必然结论**：要做到“无需数据部门逐条审查、上线默认正确”，必须把正确性拆解为**编译期 100% 拦截**与**运行期确定性校验**：
    * **路径 A（标准认证指标路径，占企业问数 85%+）**：不走 Text-to-SQL，走 `Text -> Certified Metric ID + Verified Dimensions/Filters -> MetricFlow Compiler`。只要意图槽位与用户确认（或上下文 100% 命中），生成的 SQL 由确定性编译器产出，**逻辑准确率 = 100%**。
    * **路径 B（长尾自由探索 Ad-hoc 路径，占 15%）**：必须经过 **5 道确定性验证闸门（Five-Stage Deterministic Verification Harness）**：① AST 语法与 Gravitino Schema 静态绑定校验 -> ② 关联键基数（1:1 / 1:N / M:N 扇出膨胀 Fan-out Trap）静态检测 -> ③ 历史 Golden SQL 回归对账 -> ④ 采样沙箱执行与业务合理性边界断言（Range / Null率 / 同比异常波动阈值）-> ⑤ 置信度分级透出（低于 99% 置信度强制触发交互式澄清或标记“探索性口径”）。

---

## 二、 3 × Top 10 核心业务场景全景矩阵

以下结合真实复杂企业（涵盖销售、商业化广告、财务、供应链、用户增长、风控、客服等跨部门场景，横跨 MySQL、Hive、HBase、ClickHouse、Doris、Spark、Flink、数据湖 Iceberg/Paimon、图数据库 NebulaGraph），系统梳理三大 Top 10 场景。

### 2.1 高频业务场景 Top 10（High-Frequency Scenarios）

这类场景占企业日常自然语言问数总流量的 **75% ~ 85%**，特点是：**并发极高、响应延迟要求苛刻（P95 < 3 秒）、强依赖部门口径自动适配**。

| 排名 | 场景名称 | 典型自然语言提问示例 | 所属业务域与跨部门口径差异 | 涉及数据层与底层存储/计算引擎 | 单次扫描数据量级 & 资源消耗特征 | 核心架构应对策略 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **HF-01** | **核心经营 KPI 日/周/月报即时查询** | “看下昨天和上周同期华东大区的净收入、订单数和客单价对比” | 销售部（签约口径）vs 商业化（消耗口径）vs 财务（确认口径） | `ADS / DWS` 层<br>引擎：**Apache Doris**（主） | 扫描行数：$10^3 \sim 10^5$ 行<br>数据量：< 50 MB<br>CPU/内存：极低（毫秒级） | **L0/L1 路由**：通过提问者身份 Context 自动绑定部门口径空间；直接命中 Doris 预聚合表 + 语义缓存。 |
| **HF-02** | **多维下钻与切片分析（Drill-down & Slice/Dice）** | “把上个月商业化广告收入按一级行业、投放端（iOS/Android）、代理商等级拆开看 Top 20” | 商业化部、运营部；行业分类维表存在多版本（国标 vs 内部行业树） | `DWS` + `DIM` 层<br>引擎：**Apache Doris / ClickHouse** | 扫描行数：$10^6 \sim 5\times 10^7$ 行<br>数据量：200 MB ~ 2 GB<br>耗时：0.5 ~ 2.5s | **Star-Join / Colocate Join**：在 Doris 中利用 Colocate Group 避免跨节点 Shuffle；维表版本由部门 Ontology 默认锁定。 |
| **HF-03** | **同环比、YTD/MTD 与滚动窗口趋势查询** | “过去 30 天每天的付费转化率和 7 日滚动留存率趋势画个折线图” | 增长部（注册转化）vs 电商部（下单支付转化）；分母定义不同 | `DWS` 汇总层<br>引擎：**ClickHouse / Doris** | 扫描行数：$10^6 \sim 10^7$ 行<br>数据量：100 MB ~ 1 GB | **MetricFlow 派生比率指标**：强制 `SUM(分子)/SUM(分母)` 动态聚合，严禁对单日比率做 `AVG()`。 |
| **HF-04** | **单个大客户/商户/用户 360° 全景画像点查** | “查一下客户 ID 为 CUST_998120 的实时授信额度、近半年回款逾期次数、当前画像标签和对接销售” | 销售部、风控部、客服部；涉及敏感字段脱敏（手机号/底价） | 实时事务 + 宽表画像<br>引擎：**MySQL**（合同）+ **HBase**（千维画像标签）+ **Doris** | 扫描行数：点查（1 ~ 100 行）<br>延迟要求：< 200 ms | **主键/RowKey 路由强制校验**：HBase 必须走 RowKey/二级索引点查 API，严禁走全表 Scan；通过 Trino/Doris Multi-Catalog 联邦拼接。 |
| **HF-05** | **实时大盘监控与分钟级活动战报** | “双十一大促今天截至当前这一分钟，实时支付 GMV 破了多少？最近 15 分钟各品类增速排名” | 电商运营、大促指挥部；含实时退单冲正逻辑 | 流批一体实时层<br>引擎：**Flink**（实时写入）-> **Doris Unique/Aggregate 模型 / ClickHouse** | 扫描行数：$10^7 \sim 10^8$ 行（当日实时增量）<br>并发：高峰数百 QPS | **热点微批缓存（Micro-batch Semantic Cache）**：相同大盘指标设置 10~30 秒 TTL 共享缓存，防止百人刷屏把 Doris 打挂。 |
| **HF-06** | **销售漏斗与管道转化率分析（Funnel Analysis）** | “Q3 从线索录入 -> 商机立项 -> 报价 -> 赢单回款的各阶段转化率和平均停留天数” | B2B 销售管理、CRM 运营 | 事件明细层 `DWD`<br>引擎：**ClickHouse**（`windowFunnel` 函数）或 **Doris** | 扫描行数：$5\times 10^7 \sim 2\times 10^8$ 行<br>数据量：2 ~ 8 GB<br>CPU 密集型 | **引擎原生函数编译**：语义编译器识别漏斗意图，自动编译为 ClickHouse `windowFunnel()` 原生算子而非低效的多重 Self-Join。 |
| **HF-07** | **人群圈选与营销受众规模预估（Audience Sizing）** | “帮我算一下：近 90 天消费满 3 次、客单价大于 500、还没领过周年庆券、且偏好美妆品类的活跃会员有多少人？” | 用户运营、CRM 营销 | 用户标签宽表 + 行为表<br>引擎：**ClickHouse Bitmap / Doris Bitmap** + **HBase** | 扫描行数：$10^8$ 级用户底表，利用 Bitmap 交并差运算<br>内存消耗：中等 | **Bitmap 向量化算子重写**：将多条件 `COUNT(DISTINCT user_id)` 自动改写为预构建的 `bitmapAndCount()` 运算，百毫秒出结果。 |
| **HF-08** | **Top-N 排行榜与帕累托（二八定律）贡献度查询** | “今年贡献毛利最高的前 50 个 SKU 是哪些？它们占了总毛利的百分之多少？” | 商品运营、供应链、财务 | `DWS` 商品汇总层<br>引擎：**Apache Doris** | 扫描行数：$10^6 \sim 10^7$ 行<br>含窗口函数 `SUM() OVER()` | **两阶段聚合编译**：先按维度聚合再计算开窗累计占比，限制返回结果集 `LIMIT 50` 防止前端内存溢出。 |
| **HF-09** | **预算达成率与目标差距追踪（Target vs Actual）** | “各销售战队本季度截至今天的业绩达成率排名，离保底目标还差多少万？” | 销售管理、BP 团队；目标表常在飞书多维表格或 MySQL，实绩在数仓 | 跨源关联<br>引擎：**MySQL**（预算目标表）+ **Doris**（实绩 DWS 表） | 扫描行数：MySQL $10^3$ 行 + Doris $10^6$ 行 | **Doris JDBC External Table / Gravitino Catalog**：将 MySQL 小表广播（Broadcast Join）到 Doris 计算节点完成关联。 |
| **HF-10** | **数据质量与日常对账巡检问答** | “为什么今天早上的商业化消耗报表还没出？昨天 DWD 订单表和支付流水表对账差异是多少？” | 数据工程团队、财务对账岗、业务分析师 | 元数据与血缘层<br>引擎：**Apache Gravitino + DolphinScheduler 元数据库 (MySQL)** | 扫描行数：元数据级（< $10^4$ 行） | **Metadata Agent 专用工具链**：不查业务大表，直接调用 Gravitino 血缘 API 与调度器状态接口返回 SLA 与 DQC（数据质量校验）报告。 |

---

### 2.2 行业尚未解决好的场景 Top 10（Unsolved / Hard Pain-Point Scenarios）

这是目前市面上 95% 的开源/商业 Data Agent 翻车的重灾区，也是本架构重点攻克的技术护城河。

| 排名 | 痛点场景名称 | 具体表现与为什么现有方案做不好 | 涉及底层引擎与复杂度 | 导致打崩或幻觉的根因 | 本架构的破局方案（详见第 4~8 节） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **UN-01** | **跨部门“同名异义”与“异名同义”的隐式口径冲突** | 两个部门问同一个词“活跃客户”或“净GMV”，LLM 随机挑选了一张带 `gmv` 字样的表，导致给销售总监算出了财务口径，酿成经营决策事故。 | 全引擎（MySQL/Hive/Doris/CK） | 物理表字段缺乏部门级命名空间隔离；RAG 向量检索按字面相似度召回必然混淆。 | **三级本体路由（User RBAC Context -> Domain Namespace -> Certified Metric Spec）**：指标绑定部门上下文，歧义度 > 0 时强制触发选口径卡片。 |
| **UN-02** | **横跨 DWD->DIM->DWS 的多阶段清洗与多子指标加权综合计算** | 如“商户综合健康度评分”= `0.3×(去刷单清洗后近30天复购率标准化得分) + 0.25×(履约及时率得分) + 0.25×(客诉负向扣分) + 0.2×(图谱关联风险分)`。LLM 无法一次性拼出跨 8 张表且带 Z-Score 标准化的正确 SQL。 | **Hive / Spark + Doris + NebulaGraph** | 单次 Prompt 推理链条过长；跨层粒度和归一化分母不对齐导致 Fan-out 笛卡尔积膨胀。 | **声明式复合指标计算图（Composite Metric DAG）**：将清洗算子、子指标、归一化函数、权重向量声明为 YAML DAG，由 Harness 分步编排与中间态落盘。 |
| **UN-03** | **高并发重度 Ad-hoc 查询瞬间打崩 OLAP / 生产库** | 业务员问“帮我查过去三年所有用户的每一次点击行为与后续7天内购买商品的交叉明细”，触发 1000 亿行 Hive/CK 全表笛卡尔积，集群直接宕机。 | **ClickHouse / Doris / MySQL / Hive** | 缺乏前置代价评估（CBO Gate）和分区键强制裁剪；把离线 ETL 级任务直接放进在线同步连接池执行。 | **Pre-Execution CBO Gate + 4级自适应路由**：强制 `EXPLAIN` 算代价；超阈值禁止同步执行，自动降级为 Spark 异步批任务或引导缩小时间窗口。 |
| **UN-04** | **多事实表关联时的“扇出陷阱（Fan-out / Chasm Trap）”导致指标翻倍** | 同时查询“某客户的合同总金额（1对N合同表）”与“该客户的回款总金额（1对M回款表）”，LLM 写成 `FROM customer JOIN contract JOIN payment` 后直接 `SUM()`，导致金额被重复乘以 N×M 倍！ | **Doris / Hive / Spark / MySQL** | LLM 不理解关系代数的粒度对齐律（Grain Alignment Rule）；语法完全合法但数值错得离谱。 | **语义编译器粒度锁定（Grain-Aware Symmetric Aggregation）**：强制各事实表先按公共维度各自聚合为 CTE，再在顶层做 `FULL/LEFT JOIN`，从根源消灭扇出倍增。 |
| **UN-05** | **半累加/非累加指标（Semi-Additive / Non-Additive）的时间与维度聚合错误** | 如“期末库存余额”、“账户月底余额”（时间维度不可 SUM，只能取期末快照 `LAST_VALUE`）或“去重 UV / 中位数 P50”（跨天不可直接把每天 UV 相加）。 | **Doris / ClickHouse / Hive / Iceberg** | LLM 习惯性地对所有指标套用 `SUM()`，算出“一季度库存 = 90天每天库存之和”的荒谬结果。 | **度量可加性元属性契约（Additivity Contract）**：在指标注册表显式标记 `additive | semi_additive(time_last) | non_additive(bitmap/hll)`，编译器按类型生成聚合算子。 |
| **UN-06** | **缓慢变化维（SCD Type 2）的历史时点口径穿越（Time-Travel 错乱）** | 问“去年 Q1 各销售大区的业绩”，但今年初公司做过组织架构调整（某销售从华东调到华南）。LLM 直接 Join 当前最新维表，把历史业绩算到了新部门头上。 | **Hive / Iceberg / Paimon / Doris** | 未区分“按发生时点归属（As-Was）”与“按当前最新归属（As-Is）”；缺拉链表区间关联条件 `dt BETWEEN start_dt AND end_dt`。 | **时态本体关联策略（Temporal Join Policy）**：DIM 维表注册 `as_was`（拉链快照/Iceberg Time-Travel）与 `as_is` 两种绑定模式，并在结果卡片显式声明所用时态口径。 |
| **UN-07** | **跨关系型、宽表 KV、数仓与图数据库的异构联邦推理** | 问“找出与黑名单欺诈商户在图谱上有 2 度以内资金/设备关联、且在 HBase 实时风控分 > 80、近 30 天在 Doris 交易额超 100 万的所有商户清单”。 | **NebulaGraph + HBase + Doris + MySQL** | 单一 SQL 引擎无法同时表达图遍历（Cypher/nGQL）、HBase RowKey 批量点查与 OLAP 聚合。 | **Harness Multi-Agent 跨引擎算子编排**：Graph Agent 先跑 nGQL 产出候选 ID 集合 -> 注入 HBase BatchGet 过滤 -> 写入临时内存表/Arrow 流 -> 交由 Doris OLAP Agent 聚合。 |
| **UN-08** | **细碎临时问数泛滥导致的“重复造轮子与集群慢性失血”** | 每天有 50 个运营用不同问法问同一个复杂的“渠道新客首月 LTV 拆解”，每次都重新扫 20 亿行 DWD 表算 40 秒，既慢又浪费算力，且算完即丢。 | **Doris / ClickHouse / Spark / DolphinScheduler** | 问数系统与数仓研发调度系统（ETL Pipeline）割裂，缺乏从“高频 Query”向“持久化 DWS 表/物化视图”演进的闭环。 | **Text-to-Pipeline 资产化治理引擎**：基于 AST 树指纹聚类识别高频重计算模式，自动生成物化视图或 DWS 增量 ETL 任务并注册至调度器。 |
| **UN-09** | **隐式业务黑话、过滤条件缺失与静默空值（Silent Empty / Wrong Filter）** | 业务问“真实有效订单”，未说明需剔除 `status NOT IN (测试单, 刷单, 秒退单)` 且 `is_deleted = 0`；或者过滤值写了“苹果”而库里存的是 `'Apple Inc.'`，返回 `0` 却以为真没销量。 | 全引擎 | 缺乏强制默认业务过滤器（Mandatory Business Filter）与实体枚举值倒排索引对齐（Value Linking）。 | **强制域级过滤注入 + 枚举值高维向量/BM25 实体链接器（Entity Value Linker）**：所有查询自动附带表级必选清洗过滤；筛选值先过倒排字典校准再入 SQL。 |
| **UN-10** | **无数据工程师介入下的“99%+ 零幻觉自证体系”缺失** | 业务部门不敢直接用 Agent 跑出的数字向 CEO 汇报，必须拉数据工程师重新手写 SQL 核对，导致 Data Agent 沦为玩具。 | 全链路 | 黑盒输出单一数字，无血缘溯源、无确定性边界验证、无置信度分级与历史基准锚点对账。 | **五层确定性验证 Harness + 可验证数字凭证（Verifiable Data Receipt）**：每个结果附带口径身份证、血缘 DAG、DQC 校验签章与 100% 确定性编译标记。 |

---

### 2.3 业务价值最大的场景 Top 10（Highest Business Value Scenarios）

这类场景未必每秒都在发生，但每一次成功交付都能直接创造或挽回数百万至数千万的商业价值，是将 Data Agent 从“查数工具”升维为“企业智能决策中枢”的关键。

| 排名 | 高价值场景名称 | 核心业务问题描述 | 综合计算逻辑（跨层/加权/多引擎协同） | 涉及引擎与数据规模 | 量化商业价值与交付形态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **BV-01** | **跨渠道全链路 ROI 与多触点归因（MTA）加权优化** | “对比抖音、快手、微信广告、线下地推在过去一季度的真实获客 LTV/CAC 比值（按首次触点 40% + 末次触点 40% + 中间线性 20% 加权归因，并扣除退货与渠道返点）” | 横跨 `DWD 广告点击流(Iceberg/Hive)` -> `DWD 归因转化路径` -> `DIM 渠道返点政策表(MySQL)` -> `DWS 用户 30/60/90 天净贡献毛利(Doris)` -> 多子指标加权合成 | **Spark / Iceberg**（百亿级曝光点击）+ **Doris**（亿级转化）+ **MySQL** | 直接指导数千万/亿级营销预算的动态削减与追加；支持将归因模型一键固化为每日定时调度大盘。 |
| **BV-02** | **异动归因与多维根因自动定位（Automated Root-Cause Analysis）** | “昨天公司整体毛利率突然下降了 2.4 个百分点，到底是因为哪个大区、哪类商品、哪家供应商提价还是某场促销折扣过深导致的？” | 触发 **RCA Sub-Agent**：自动沿 `大区 × 品类 × 渠道 × 客群 × 价格带` 展开 Adtributor / Shapley Value 贡献度拆解，计算各维度的基尼系数与结构性偏移（Mix Shift vs Rate Shift） | **Apache Doris / ClickHouse**（并行发射 10~15 条经过剪枝的多维聚合 SQL） | 将分析师原本需要 1~2 天的排查缩短至 **15 秒**，第一时间止损异常促销或渠道作弊。 |
| **BV-03** | **客户流失预警与高价值客群挽回综合评分（Churn & Health Score）** | “找出年贡献收入 > 50 万、但近 30 天活跃度综合健康分环比下跌超 30%、且近期有未解决一级客诉的 KA 客户名单，并附带对接销售主管” | 跨层加权指标：`健康分 = 0.35×登录调用频次衰减率(CK) + 0.35×续费订单金额斜率(Doris) + 0.2×工单负面情绪扣分(MySQL/ES) + 0.1×关键联系人离职风险(HBase)` | **ClickHouse + Doris + MySQL + HBase** | 提前 30~60 天锁定高流失风险大客户，单次挽回即可避免百万级 ARR 流失。 |
| **BV-04** | **供应链产销存协同与动态安全库存模拟（S&OP & Inventory Optimization）** | “结合未来 14 天大促销量预测、各区域仓当前可用库存、在途采购单以及供应商历史交期准时率，哪些核心 SKU 会出现断货或严重滞销压货？” | 跨 `DWD 仓储库存快照(Semi-additive)` + `DWD 采购在途(MySQL/Doris)` + `DWS 动销率与周转天数` + `供应商履约权重系数` 进行多阶段仿真计算 | **Doris + Hive/Spark + MySQL**（千万级 SKU×仓库×天） | 降低库存资金占压 10%~20%，减少大促核心爆品断货损失。 |
| **BV-05** | **团伙欺诈、黑产套利与关联网络风险穿透（Graph + OLAP 风控）** | “排查本次营销活动中，是否存在共用同一批设备指纹/收货地址/支付卡号、且聚集在特定代理商名下的疑似刷单骗补团伙？涉及补贴金额多少？” | **NebulaGraph** 执行 2~3 度连通分量（Connected Components）与共同邻居发现 -> 提取高危实体群组 -> **Doris/Hive** 汇总该群组的补贴金额与异常转化率 -> **HBase** 校验实时黑名单 | **NebulaGraph**（十亿边关系图）+ **Doris** + **HBase** | 实时拦截羊毛党与渠道骗补，单场大促直接挽回百万级无效营销资损。 |
| **BV-06** | **销售佣金、阶梯返点与商业化绩效精准试算（Incentive Simulation）** | “如果下季度把华东区销售的新签提成阶梯从 8%/12% 调整为按回款毛利加权（毛利率>40%部分提成15%，低于20%部分提成3%），总佣金支出会变化多少？” | 读取 `DWD 历史合同与回款明细` + `DIM 商品标准成本表` -> 注入用户自然语言定义的**参数化分段加权公式（What-if Parameterized Metric）** -> 沙箱重算对比 | **Doris / Spark**（千万级合同订单行级重算） | 辅助管理层与 HR/财务在数分钟内完成薪酬与返点政策沙盘推演，避免激励机制设计漏洞。 |
| **BV-07** | **管理层经营驾驶舱跨部门口径一键对齐与审计（Executive Alignment）** | “把今年上半年销售部汇报的 12.5 亿业绩、商业化系统记账的 11.2 亿消耗、以及财务部最终确认的 9.8 亿净收入之间的差额（Gap），逐项拆解出差异去向” | 调用 **Reconciliation Agent（对账智能体）**：基于知识图谱中的跨部门指标映射桥接规则（Bridge Formula：`签约额 - 未执行合同 - 商业返点 - 待摊销递延收入 - 税差 = 财务确认收入`）逐层对齐 | **Doris / Hive**（跨 `dws_sales`、`dws_ad`、`ads_finance` 三大域对账） | 终结高管周会上各部门“各执一词、花半天吵数据口径”的内耗，建立企业唯一可信数字真相（Single Source of Truth）。 |
| **BV-08** | **商品/服务全生命周期真实净利（Unit Economics / 单客单品损益表）** | “扣除采购成本、头程物流、仓储履约费、渠道分佣、支付通道费、售后退货损耗和分摊营销费用后，我们哪些长尾品类其实是在亏钱卖的？” | 典型的跨 10+ 张 DWD/DWS 表的全成本分摊加权计算（部分费用按 GMV 权重分摊，部分按件数/重量分摊） | **Hive / Spark**（离线精细分摊）-> **Doris**（多维即席分析） | 穿透“表面高 GMV 幻觉”，精准识别负毛利出血点，指导产品线砍削与定价重塑。 |
| **BV-09** | **A/B 实验效果深度下钻与护栏指标综合评估（Experimentation Analytics）** | “实验组 EXP_2026_11 的核心转化率提升了 1.8%，但在不同人群分层下是否显著？有没有牺牲客单价或导致次日退单率上升（护栏指标恶化）？” | 结合 `DWD 实验分流日志(ClickHouse/Iceberg)` + `DWD 转化与售后事件` -> 计算均值、方差、P-value 显著性检验及综合收益加权得分 | **ClickHouse / Spark**（亿级实验曝光与事件流） | 防止局部指标虚高掩盖全局负向伤害，加速产品与算法迭代闭环。 |
| **BV-10** | **高频探索性问数自动转化为生产级数仓流水线（Text-to-Pipeline 资产沉淀）** | “把刚才我们讨论通过的‘跨部门高价值商户综合健康度加权指标’，设为每天早上 7:00 自动重算，结果写进 Doris 供全国城市经理查询，并配置权限按城市隔离” | **Asset Governance Agent**：将经过验证的语义 DAG 编译为 `Spark/Doris 物化视图 ETL 脚本 + DolphinScheduler 调度工作流 + Gravitino 权限标签` | **Spark / Doris + DolphinScheduler + Gravitino** | 彻底打通“即席问数 -> 数据治理 -> 生产资产”最后一公里，让数据团队从 70% 的机械取数与建表工单中解放出来。 |

---

## 三、 防打崩核心专题：异构引擎 CRUD/计算特性适配与四级流量路由治理规范

针对您重点指出的核心问题：**“复杂指标涉及数据量大、分布式资源如何协调？如何平衡高并发防止把集群打崩？不同数据库有不同的 CRUD 与计算存储特性如何适配？如何把细碎计算与问题结果变成企业资产？”**，我们制定以下刚性架构规范。

### 3.1 七大异构存储与计算引擎物理特性及问数边界红线表

在 Gravitino 统一目录之上，**Smart Router Agent** 严格遵循以下物理特性矩阵进行算子下推与熔断保护：

| 引擎类型 | 核心定位与存储物理特性 | 擅长的计算模式（Green Zone） | 严禁直接执行的危险操作（Red Zone - 必打崩） | Data Agent 强制路由与保护策略 |
| :--- | :--- | :--- | :--- | :--- |
| **MySQL** (OLTP) | B+ 树行存、事务锁、连接数敏感、主库承载线上核心业务写入 | 主键/唯一索引点查、极小规模配置表/维表（< 10万行）读取 | 大表 `GROUP BY` 聚合、无索引 `LIKE '%x%'`、多表大 Join、扫描行数 > 50万行 | **只读从库隔离 + 硬熔断**：严禁直连业务主库；单次查询预估扫描 > 10万行或无索引直接拦截，强制路由至 CDC 同步后的 Doris/Iceberg 镜像表。 |
| **HBase** (NoSQL KV) | LSM-Tree 按 RowKey 字典序存储、列族宽表、无原生二级索引与 Join 能力 | 基于精确 `RowKey` 或前缀 `PrefixFilter` 的毫秒级单点/小批量（BatchGet ≤ 1000）画像点查 | 全表 `Scan`、非 RowKey 字段过滤、跨表关联、`GROUP BY` 聚合 | **API 封装隔离**：禁止对 HBase 生成任意 SQL Scan；仅暴露 `get_entity_profile_by_rowkeys(rowkeys[])` 强类型算子，且单次调用硬上限 `limit <= 1000`。 |
| **ClickHouse** (OLAP) | 极致列存压缩、SIMD 向量化单表扫描极快、稀疏索引、内存上限硬刚性 | 单大宽表（亿~百亿行）极速聚合、漏斗 `windowFunnel`、留存、Bitmap 人群圈选、时序分析 | 5 张以上大表复杂关联（缺乏成熟分布式 Shuffle Join，右表全载入内存极易 `MEMORY_LIMIT_EXCEEDED`）、高频单行点查 | **大宽表专属路由**：单表或“一大表 + 极小字典表（dictGet）”优先走 CK；一旦涉及多张千万级以上表 Join，自动切流至 Doris 或 Spark。 |
| **Apache Doris** (MPP OLAP) | 列存 MPP 架构、支持完备 CBO 优化器、Colocate/Bucket/Broadcast Join、物化视图透明改写、高并发点查（Short-Circuit） | 星型/雪花模型（DWD+DIM+DWS）多表关联聚合、高并发 BI 问数、准实时 Unique 模型更新分析 | 单次扫描未裁剪分区的百亿级原始日志、超长耗时（> 60s）阻塞式 ETL 洗数 | **主力在线问数引擎（Workhorse）**：承载 80% 的在线聚合与多维下钻；开启 **Workload Group（资源组隔离）**，将 Ad-hoc 问数限制在独立资源池（CPU ≤ 40%，单查询内存 ≤ 8GB，超时 30s）。 |
| **Hive / Spark** (Batch ETL) | HDFS/对象存储文件级切分、高吞吐容错、支持任意复杂 Shuffle 与 UDF，但启动与执行延迟在分钟~小时级 | 横跨多年历史分区（TB~PB 级）的全量重算、超多表复杂清洗、高基数精确 Shuffle Join、物化表构建 | 在线同步阻塞式等待（用户等着页面转圈 15 分钟）、高并发提交数百个小 Spark Application 把 YARN/K8s 打满 | **异步队列化（L3 Async Queue）**：严禁在前台同步连接中直跑重型 Spark/Hive；所有路由到 Spark 的任务必须进入优先级消息队列，通过 Kyuubi / Livy 共享长驻 Session 池执行，前台转为“异步任务卡片 + 完成推送”。 |
| **Flink + 数据湖** (Iceberg/Paimon) | 流式增量状态计算 + ACID 湖格式（支持 Snapshot Time-Travel、Schema Evolution） | 实时分钟级增量指标流计算、湖仓一体历史快照回溯（As-Was 时间旅行查询） | 直接用 Flink 跑海量历史冷数据交互式即席查询 | **读写分离**：Flink 仅作为持续流式物化引擎（由资产治理模块下发常驻流任务写 Paimon/Doris）；交互式读取统一由 Doris External Catalog 或 Spark 承担。 |
| **图数据库** (NebulaGraph) | 顶点（VID）与边（Edge）分布式邻接存储、原生多跳图遍历极快 | 1~4 度关联关系穿透、最短路径、共同邻居、子图社区发现 | 全图顶点属性的大规模数值统计聚合（如“算全图所有节点的历史交易总额”） | **图算分离（Graph-First, OLAP-Second）**：NebulaGraph 只负责算出关联拓扑与目标实体 ID 列表（限制最大展开边数 ≤ $10^5$），数值指标计算回传给 Doris 完成。 |

---

### 3.2 四级代价感知路由与并发防打崩状态机（4-Tier Cost-Based Routing & Circuit Breaker）

为了确保**无论多少人同时问数，绝不把底层数据库打崩**，所有通过意图识别与语义编译生成的查询计划，在接触物理引擎前必须经过 **`CBO Guard & Traffic Router`** 的四级分流：

```
用户自然语言提问
   │
   ▼
[意图识别 & 本体语义编译器] ──> 生成规范化 Semantic AST (含 MetricID, Dimensions, TimeRange, Filters)
   │
   ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ Tier 0: 语义缓存与预计算精确命中层 (Semantic & MV Cache Layer)                      │
│ • 计算规范化 AST 指纹: Hash(Tenant_Dept + Metric_DAG_Version + Grain + Filters)    │
│ • 命中 Redis / Alluxio 语义缓存且在数据新鲜度 SLA 内 ──> 【50ms 内直接返回，零数据库负载】│
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ Miss
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ Tier 1: 智能物化上卷重写与轻量化 OLAP 在线层 (Roll-up Rewrite & Fast OLAP)         │
│ • 物化视图匹配器检查: 能否从 DWS/ADS 或 Doris 异步物化视图直接回答？                   │
│ • 强制注入分区裁剪校验 (Partition Pruning Check): 必须包含 dt/时间分区上界与下界       │
│ • 调用目标引擎 EXPLAIN 估算代价 Score = w1*ScanBytes + w2*JoinCardinality           │
│ • 判定标准: 预估扫描 < 5 GB 且 预估耗时 < 3s                                        │
│ ──> 路由至 Doris / ClickHouse 【Interactive Fast Workload Group】(并发令牌桶: 50 QPS)│
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ 超过 Tier 1 阈值 (如跨多张 DWD 表或扫描 5GB~50GB)
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ Tier 2: 中度跨层联邦与降级近似计算层 (Heavy Ad-hoc & Approximate Computing)        │
│ • 判定标准: 预估扫描 5 GB ~ 50 GB，或涉及跨源联邦 (Doris + MySQL + HBase/Graph)     │
│ • 保护机制 1 (并发限流): 进入 【Ad-hoc Heavy Workload Group】(并发硬上限: 8 并发，其余排队)│
│ • 保护机制 2 (算子降级建议): 若为超大基数去重，自动提示或切换为 HLL/Approx_Count_Distinct│
│ • 保护机制 3 (单查询熔断): 内存硬上限 16GB，执行超时 25s 自动 Kill 并转入 Tier 3      │
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ 预估扫描 > 50 GB 或 耗时 > 25s 或 跨 TB 级 Hive/Iceberg
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ Tier 3: 离线重度批计算熔断与异步调度层 (Batch Offload & Text-to-Pipeline)           │
│ • 【严禁同步直跑！】拦截同步请求，立即向用户返回交互卡片：                              │
│   “该复杂指标涉及跨 4 张 DWD/DIM 表扫描约 3.2 亿行数据（预估耗时 4 分钟）。           │
│    您可以选择：① 缩小时间范围至近 7 天立即查看；② 转为后台 Spark 异步计算（完成后飞书推送）；│
│    ③ 申请将该指标固化为每日定时预计算资产（次日起秒级可查）。”                        │
│ • 后台走 Kyuubi/Spark 低优先级批处理队列，完全隔离在线 OLAP 资源！                     │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

### 3.3 细碎计算治理与“问题即资产（Question-to-Asset）”演进规范

您提到一个极其深刻的痛点：**“以前跑批一晚上挂调度器上算好久，现在每个人自然语言查询都涉及复杂或细碎计算，如何把问题和结果变成资产？怎么制定治理规范？”**

我们设计了一套 **三级数据资产晋升飞轮（3-Stage Asset Promotion Flywheel）**，将转瞬即逝的自然语言提问转化为结构化的企业数据资产：

```
                 ┌─────────────────────────────────────────┐
                 │  Stage 0: 瞬态问数记录 (Ephemeral Query)  │
                 │  • 每次成功交付的问数均记录 Semantic AST   │
                 │    指纹、执行耗时、扫描字节、调用部门       │
                 └────────────────────┬────────────────────┘
                                      │
          触发条件 A: 同一 AST 模式 (忽略时间参数) 7 天内被 >= 3 人/次查询
          触发条件 B: 单次查询落入 Tier 2 / Tier 3 (扫描 > 10GB 或耗时 > 10s)
                                      │
                                      ▼
                 ┌─────────────────────────────────────────┐
                 │  Stage 1: 自动语义缓存与虚拟视图候选池     │
                 │  (Candidate Virtual Asset Pool)         │
                 │  • 结果集按分区 TTL 自动缓存复用           │
                 │  • Asset Agent 自动提取公共子图 (Common    │
                 │    Sub-DAG)，生成《物化收益评估报告》       │
                 │    ROI = (日均频次 × 单次扫描成本) / 存储成本│
                 └────────────────────┬────────────────────┘
                                      │
          触发条件: ROI 评分 > 阈值 (或业务人员点击“固化为常用指标/订阅日报”)
                                      │
                                      ▼
                 ┌─────────────────────────────────────────┐
                 │  Stage 2: 准生产物化视图 (Managed MV)     │
                 │  • 自动生成 Doris Async Materialized View │
                 │    定义并挂载定时刷新策略 (如每小时/每日凌晨) │
                 │  • 查询路由表自动更新：后续同类问数透明改写 │
                 │    直查 MV，耗时从 40s 降至 0.2s！         │
                 └────────────────────┬────────────────────┘
                                      │
          触发条件: 跨部门核心加权复合指标 / 连续 30 天高频使用 / 需进入正式报表
                                      │
                                      ▼
                 ┌─────────────────────────────────────────┐
                 │  Stage 3: 认证黄金指标与数仓 DWS/ADS 资产 │
                 │  (Certified Golden Metric & ETL DAG)    │
                 │  • 自动生成 dbt / Spark SQL 模型代码       │
                 │  • 自动通过 DolphinScheduler API 注册定时  │
                 │    调度 DAG（绑定上游 DWD 表血缘依赖与 DQC）│
                 │  • 注册进 Gravitino & Metric Registry 为  │
                 │    L1 Certified 黄金指标，全公司授权复用   │
                 └─────────────────────────────────────────┘
```

#### 企业智能问数计算与治理五条铁律（Governance Specification）：
1. **分区必剪原则（Mandatory Partition Pruning）**：任何针对 `DWD/DWS` 分区表（Hive/Iceberg/Doris/ClickHouse）的生成 SQL，若 AST 中不包含明确的时间分区谓词（`dt >= ... AND dt <= ...`），**网关层 100% 拒绝执行**，并由 Clarifier Agent 追问时间窗口或按指标默认窗口（如近 7 天/上月）补齐。
2. **上卷优先原则（Roll-up Over Raw Detail）**：当用户的分析粒度（Grain）高于或等于某张已认证 `DWS/ADS` 汇总表时，编译器必须绑定 `DWS/ADS` 表，**禁止跨越汇总层直接去扫 `DWD` 明细表**。
3. **跨层加权解耦原则（Decoupled Weighted Composition）**：涉及超过 3 张表清洗 + 多子指标加权合成的指标，禁止编译为单条嵌套超过 3 层的即时大 SQL；必须拆解为**已物化的基础子指标（Sub-Metrics in DWS） + 轻量级实时加权合成层（On-the-fly Weighting Expression）**。这样业务调整权重系数时只需毫秒级重算顶层公式，无需重扫底层百亿明细。
4. **读写与资源池硬隔离（Strict Workload Isolation）**：
   * 在 Doris 中建立 `wg_agent_fast`（CPU 30%, 内存 4GB, 超时 5s）、`wg_agent_heavy`（CPU 20%, 内存 16GB, 超时 25s, 最大并发 8）两个专属资源组，与核心报表组 `wg_bi_prod` 物理/逻辑隔离。
   * 在 Spark/Yarn 中设立 `root.data_agent.adhoc` 弹性队列，最大容量上限锁死在集群总资源的 15%，绝不挤占核心夜间/白天的生产跑批队列。
5. **口径实名制与结果溯源签章（Lineage & Receipt Mandate）**：任何通过统一界面返回给业务人员的计算结果，禁止只吐一个孤立数字；必须同步返回**结构化数字凭证（Data Receipt）**：包含所命中的【部门口径空间】、【标准指标编码与计算公式】、【底层物理表名与数据截止快照时间】、【质量校验签章（Certified / Exploratory）】。
