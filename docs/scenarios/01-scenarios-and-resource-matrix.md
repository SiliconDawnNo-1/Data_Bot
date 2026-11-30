# 企业级智能问数 Data Agent：第一性原理、核心场景矩阵与防打崩治理规范

> **版本**：**v3.0（全局统一事实来源，已合入 `ADR-0002` 与 `ADR-0003` 全部裁决）**  
> **阈值引用声明**：本文档所有车道阈值、超时、并发槽位、隐私基数与引擎红线均严格以 [`config/guardrails.yaml`](../../config/guardrails.yaml) 为唯一真源，严禁在实现中另定义冲突数字。

---

## 一、 基于第一性原理（First Principles）的本质解构

传统 Text-to-SQL 在企业内 **90% 以上失败**，根源在于违背了企业数据计算的四条物理与统计公理：

### 公理 1：自然语言的“高熵模糊性”与企业经营指标的“确定性口径”不可直接映射
* **错误范式**：`Natural Language (高熵) --[LLM 端到端猜物理表]--> Raw SQL (静默算错)`。
* **第一性原理推导**：
  * 同一句“上个月华东区净收入”，在不同部门物理来源与公式截然不同（详见 [`schemas/ontology/enterprise_domain_ontology_example.yaml`](../../schemas/ontology/enterprise_domain_ontology_example.yaml)）：
    * **销售部（`sales`）**：`含税已批签约合同额 - 商业折扣额 - 撤单退货冲红额`（按 `sign_date` 统计，Doris `dws_sales_contract_daily`）；
    * **商业化部（`monetization`）**：`广告现金消耗 + 赠款消耗 - 代理商返点扣减 - 流量联盟分成`（按 `consume_date` 统计，与核心客户表物理共置 Doris `dws_ad_billing_consume_d`）；
    * **财务部（`finance`）**：`权责发生制已履约确认收入 - 销项增值税 - 计提坏账准备`（按 `accounting_period_month` 锁账期统计，Doris `ads_fin_recognized_revenue_m`，未锁账强制返回 `DATA_NOT_READY / NULL` 严禁填 0）。
  * **架构必然结论**：**绝对禁止 LLM 面对物理表裸写核心业务指标 SQL**。在 LLM 与物理表之间插入不可绕过的 **企业本体（NEOR）+ 单趟 `SQLGlot` IR 确定性语义编译器**。同时，通过**引导式交互与认证技能（Guided UX & Skills）**主动降低自然语言输入熵，而非把专业数仓门槛转嫁给业务用户。

### 公理 2：企业级复杂指标的本质是“骨架对齐的有向无环计算图（DAG）”，而非单条扁平 SQL
* **现实复杂性**：复杂指标横跨 `DWD（去重、清洗与清洗后窗口计算） -> DIM（SCD2 半开区间权重对齐） -> DWS（先聚后联子指标） -> ADS（权威实体骨架 LEFT JOIN + 显式缺省值 + 纯函数重归一化加权合成）`。
* **第一性原理推导**：让 LLM 单次拼出跨 8 表 300 行含 `COALESCE`、SCD2 半开区间与异常分母保护的 SQL，不仅综合正确率低于 $(0.9)^{15} \approx 20.6\%$，更会滋生 99.9% 健康商户被 `NULL` 湮灭或“0 单 500 客诉拿满分”等静默灾难。
* **架构必然结论**：所有跨层复合指标在 Git YAML 中以声明式 DAG 建模，由单趟 `SQLGlot` IR 编译器配合 **DAG Algebraic Linter** 与 **四重物化剪枝门禁（`spec_hash + additivity + watermark + DQC=PASSED`）** 确定性生成目标方言 SQL。

### 公理 3：交互式并发诉求与分布式存储物理极限天然冲突，且离线/在线与资产演进必须受控隔离
* **核心矛盾**：高并发自然语言问数一旦触发百亿 DWD 全表扫描、MySQL OLTP 聚合或无人回收的僵尸物化视图，底层集群与控制面将迅速崩溃。
* **架构必然结论**：
  1. **Phase 1–2 单主力引擎收敛（Apache Doris First）**：前 6 个月将高频跨源数据通过 CDC/ETL 汇聚至 Doris 统一在线承接，避免过早引入 9 引擎实时联邦放大静默错误与运维复杂度；
  2. **四级 CBO 流量闸门 + 物理取消闭环**：内存统计初筛 + 灰区限流 `EXPLAIN`（200ms）+ 三键合一 RLS-Safe 缓存与引用计数 SingleFlight + 透传 `trace_id` 物理 `KILL QUERY`；
  3. **高频固定看数由预计算 KPI 卡片与每日同步表承接**（`<120ms`，0 LLM 成本），而非逼 200 人每天打字重问；
  4. **受控资产治理（Human-Approved Proposal + GC）**：周级 MPS 收益提案生成 SQL/PR 经人工审批合入，强制单底表 MV $\le 10$、保留 RLS 列、30 天零命中自动 GC，严禁无人审自动建表打崩集群。

### 公理 4：可信交付只能靠“封闭认证世界 + 四道确定性校验栅栏 + 可证伪统计验收”，绝不靠不可证伪口号或 LLM 自省
* **数学事实纠偏**：文档若承诺“零审查全量 99%+ 且仅 1% 弃权”在数学上无法自洽（前端五步高标准连乘上限已约 `95.96%`，混入 15% 长尾 Ad-hoc 后理论上限更低）。
* **架构必然结论**：
  * **路径 A（`TIER_A_CERTIFIED` 认证封闭集）**：走 `自然语言 -> 因果 2-Stage DSL v3 -> 单趟 SQLGlot IR 编译器 -> Gate 1~4 -> 白盒凭证`。可证伪上线目标为 **独立非循环 Oracle 准确率 Wilson 95% 置信下界 $\ge 95.0\%$**（冲刺 **97.0%–98.5%**），配合诚实的 **5%–15% 引导澄清/安全弃权预算**。
  * **路径 B（域外/未建模问题）**：**严禁静默降级裸 SQL**！默认通过 `GUIDED_DISCOVERY` / `GuidedFallbackPayload` 给出替代认证指标或认证技能；仅在用户显式知情同意后进入带醒目黄标提示的 `EXPLORATORY` 探索模式。

---

## 二、 核心业务场景全景矩阵（3 × Top 10 + 引导式体验场景）

### 2.1 高频业务场景 Top 10（High-Frequency Scenarios，占日常问数 75%–85%）

| 排名 | 场景名称 | 典型自然语言提问示例 | 跨部门口径差异与注意项 | 目标引擎与阶段 | 单次扫描特征 | 核心架构应对策略 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **HF-01** | **核心经营 KPI 日/周/月报即时查询** | “看下昨天和上周同期华东大区净收入、订单数和客单价” | 销售（签约）vs 商业化（消耗）vs 财务（锁账确认）；未锁账禁填 0 | `ADS/DWS` **Apache Doris**（Phase 1） | $10^3 \sim 10^5$ 行，< 50 MB | 高频固定 KPI 首选**一键预计算 KPI 卡片 (<100ms)**；临时追问走 L0 三键合一缓存 / L1 Doris。 |
| **HF-02** | **多维下钻与切片分析** | “把上月商业化净收入按一级行业、投放端、代理商等级拆 Top 20” | 商业化净收入与客群表物理共置 Doris；维表版本按域锁定 | `DWS+DIM` **Apache Doris**（Phase 1） | $10^6 \sim 5\times 10^7$ 行，0.2~2 GB | Doris Colocate/Star-Join；低基数行业值走 Value Linker 精确映射 `IND_BEAUTY_04`。 |
| **HF-03** | **同环比、YTD/MTD 与滚动趋势** | “过去 30 天每天付费转化率和 7 日滚动留存率趋势” | 月中环比强制开启 `mtd_aligned=true` 防假暴跌；比率严禁 `AVG()` | `DWS` **Apache Doris**（Phase 1） | $10^6 \sim 10^7$ 行 | DSL v3 `per_metric_time` 完整透传 `comparison_offset` 与 `calendar_type`；单趟 IR 编译 `SUM(分子)/SUM(分母)`。 |
| **HF-04** | **单客户/商户 360° 全景画像点查** | “查客户 CUST_998120 实时授信、近半年回款逾期、画像标签和销售” | 涉及手机号/底价 CLS 脱敏与 `predicate_allowed=false` 防盲注 | Phase 1–2 **Doris 宽表 + MySQL 主键**；Phase 3+ **HBase** | 1~100 行，< 200 ms | MySQL 严禁大扫；Phase 3+ HBase 强制校验 `rowkey_encoder_spec` 与 `limit <= 1000`。 |
| **HF-05** | **实时大盘监控与分钟级战报** | “大促今天截至当前这一分钟，实时支付 GMV 与近 15 分钟品类增速” | 含实时冲正逻辑；Flink 高频写 MoW 与高 QPS 读须防 `-235` 风暴 | **Flink -> Doris**（Resource Tag 读写隔离） | $10^7 \sim 10^8$ 行，高峰数百 QPS | **同 `rls_scope_hash` 微批缓存（10~30s TTL）+ 预计算看板卡片**；Doris 写读节点 Resource Tag 硬隔离。 |
| **HF-06** | **漏斗与管道转化率分析** | “Q3 线索 -> 商机 -> 报价 -> 赢单各阶段转化率与平均停留天数” | B2B 销售管道事件明细 | Phase 3+ **ClickHouse** `windowFunnel` / **Doris** | $5\times 10^7 \sim 2\times 10^8$ 行 | v1 走 `OUT_OF_SCOPE_GUIDED`；Phase 3 编译器原生下推 `windowFunnel()` 避免低效多重 Self-Join。 |
| **HF-07** | **人群圈选与受众规模预估** | “近 90 天消费满 3 次、客单价 >500、还没领过周年庆券的美妆会员人数” | “还没领过券”必须编译为 `NOT_EXISTS / LEFT ANTI JOIN`（禁 `!=`） | **Doris Bitmap**（Phase 1–2） / **CK Bitmap**（Phase 3+） | $10^8$ 级底表，Bitmap 向量化 | DSL v3 原生支持 `NOT_EXISTS` 谓词节点；非可加 `COUNT DISTINCT` 严禁跨粒度命中细粒度 MV。 |
| **HF-08** | **Top-N 排行与帕累托贡献度** | “今年贡献毛利 Top 50 SKU 及累计毛利占比” | 需两阶段聚合，限制返回行数防内存溢出 | `DWS` **Apache Doris**（Phase 1） | $10^6 \sim 10^7$ 行 | 两阶段 CTE 聚合 + 窗口累计占比 + 确定性水平柱状图/帕累托线 (`VizCompiler`)。 |
| **HF-09** | **预算达成率与目标差距追踪** | “各销售战队本季度截至今日业绩达成率排名及保底差距” | 预算目标表由 MySQL 经 CDC 同步至 Doris 维表（或小表点查） | **Apache Doris**（CDC 汇聚 MySQL 预算表） | $10^3 + 10^6$ 行 | Phase 1–2 CDC 汇聚 Doris 零跨库风险；严禁对 MySQL JDBC 外表建高频 Async MV。 |
| **HF-10** | **数据质量与日常对账巡检问答** | “今天商业化报表为何未出？昨天订单表与支付流水对账差多少？” | 不查业务大表，查分区水位、DQC 与调度状态 | **Gravitino + PG 分区水位表 + 调度元数据** | < $10^4$ 行 | 专用元数据只读查询，返回精确 `watermark`、`dqc_status` 与 `lock_status`。 |

### 2.2 行业尚未解决好的痛点场景 Top 10（Hard Pain-Point Scenarios）

| 排名 | 痛点场景 | 导致静默算错或打崩的根因 | v3.0 破局机制 |
| :--- | :--- | :--- | :--- |
| **UN-01** | **跨部门“同名异义”与公司级提问误锁** | 无域命名空间、同义词混用，或 `w1` 过大导致单域员工问“公司整体净收入”被静默锁死 | **域隔离 NEOR + `domain_intent` 判定 + 负证据 + 校准三态门控**；高管可设 `default_domain_override` 防每问弹窗。 |
| **UN-02** | **跨 DWD/DIM/DWS 多阶段清洗与加权合成** | 缺骨架左联致 99.9% 无黑产商户被 `NULL` 湮灭；0 单高客诉拿满分；`COALESCE` 缺失吞 99% 收入 | **权威实体骨架 `LEFT JOIN` + 分支 `missing_row_default` + 两层合法 CTE (`base_aggs`/`post_agg_exprs`) + `COALESCE` 强制包裹 + `normalize_weights()`**。 |
| **UN-03** | **高并发重度查询与僵尸查询打崩集群** | 缺乏前置 CBO、高负载全量 `EXPLAIN` 拖死 FE、超时无物理 `KILL QUERY` | **内存统计初筛 + 灰区限流 `EXPLAIN` + 四级车道 + 全链路 `query_id=trace_id` 物理 `KILL QUERY` + Redis Lua 并发槽账本**。 |
| **UN-04** | **多事实表关联扇出陷阱（Fan-out / Chasm Trap）** | 1:N 合同与 1:M 回款直接 Join 后 `SUM()` 致金额精确膨胀 $N \times M$ 倍 | **单趟 SQLGlot IR 对称聚合（Pre-Aggregation First）** + Gate 2 静态粒度守恒 Linter，100% 拦截未预聚合多事实表 Join。 |
| **UN-05** | **半可加/非可加指标跨期或跨粒度错误汇总** | 对期末库存做跨期 `SUM()` 或对细粒度 MV 里的 `COUNT DISTINCT` 二次汇总 | **度量可加性契约** + 四重物化剪枝禁令（严禁 `COUNT DISTINCT / AVG / RATIO / PERCENTILE` 跨粒度上卷）。 |
| **UN-06** | **SCD Type 2 历史拉链穿越与闭区间翻倍** | 混用 `AS_WAS/AS_IS`、用 `BETWEEN` 闭区间月中变更翻倍、`eff_end IS NULL` 丢当前态 | **强制半开区间 `[eff_start, eff_end)` 兼容 `eff_end IS NULL`** + 唯一键断言 `COUNT(*)=COUNT(DISTINCT pk, period)` + 凭证显式标注时态。 |
| **UN-07** | **跨关系型、KV、OLAP 与图数据库异构联邦** | 无锚点图扫撞超级节点 OOM、MySQL 当前态 `ACTIVE` 幸存者偏差、部分失败静默少算 | **Phase 1–2 离线/CDC 汇聚至 Doris 零联邦风险**；Phase 3+ 严格按三档 ID 协议（`<=1k` / `1k~50k` Arrow 临时表 / `>50k` L3）、`as-of` 对齐与分母 `fail-closed` 执行。 |
| **UN-08** | **细碎重复问数消耗算力与僵尸 MV 反噬** | 不物化浪费算力；全自动无配额建 MV 又用 Compaction 雪崩打崩 Doris | **周级 MPS 提案 + 人工 PR 审批 + 单底表 MV $\le 10$ + 保留 RLS 列 + 30 天零命中自动 GC**；固定高频 KPI 改走预计算卡片/每日快照表。 |
| **UN-09** | **隐式业务黑话、枚举失配与大表 Redis OOM** | 缺表级必选清洗、把“美妆”硬拼 SQL 查出 0 行、或默认对亿级 SKU 开向量索引打爆 Redis | **`value_index_enabled` 默认 `FALSE`**；$\le 5$ 万低基数维表走倒排字典，高基数走 **RLS 过滤按需前缀检索**，杜绝存在性侧信道。 |
| **UN-10** | **无工程师审核下的可信交付与防越权泄漏** | 缓存/SingleFlight 缺 RLS 键致串权、右表 RLS 篡改 `LEFT JOIN`、Bitmap 反差分不可实现 | **三键合一安全指纹 + 子查询级结构化 JSONB RLS + `k-匿名 + Top-1 支配规则 (>80%)` + 四道确定性栅栏 + 三级白盒凭证**。 |

### 2.3 业务价值最大的场景 Top 10（Highest Business Value Scenarios）

| 排名 | 高价值场景 | 核心业务问题与计算重点 | 落地波次与引擎 | 商业价值与交付形态 |
| :--- | :--- | :--- | :--- | :--- |
| **BV-01** | **跨渠道全链路 ROI 与多触点归因（MTA）** | 40%/40%/20% 触点加权归因 + 扣除退货与渠道返点，算 30/60/90 天 LTV/CAC | Phase 2–3（Spark 离线归因 -> Doris 在线分析） | 指导千万/亿级预算动态调整；通过 PR 固化为认证指标。 |
| **BV-02** | **异动归因与多维根因自动定位（Guided Skill）** | “昨天毛利率跌了 2.4pp，哪个大区/行业/折扣导致？”沿归因树并行扇出 $\le 12$ 切片 + 无网白名单沙箱跑 `Adtributor / Mix-vs-Rate` | Wave 3 标杆认证 Skill（`skill://sales/revenue_drop_diagnosis@v1`） | 1~2 天排查缩至 **< 15s**，零 LLM 口算，结构+费率偏差 `<1e-6`。 |
| **BV-03** | **客户流失预警与综合健康度评分** | 跨交易/履约/客诉/图风险 4 阶段骨架对齐加权评分（[`multi_stage_weighted_metric_dag.yaml`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml)） | Phase 2（Doris DWS 预聚合 + 实时权重重算） | 提前 30~60 天锁定高风险 KA 客户，避免百万级 ARR 流失。 |
| **BV-04** | **供应链产销存与安全库存模拟** | 半可加库存快照 + 采购在途 + 动销率 + 交期权重多阶段仿真 | Phase 2–3（Doris + Spark） | 降低库存占压 10%~20%，减少核心爆品断货损失。 |
| **BV-05** | **团伙欺诈与关联网络风控穿透** | 月度全量图特征离线 Spark GraphFrames 算完落 Doris；Phase 3+ 单点 1~2 跳 `SAMPLE` 有界复核 + HBase 画像 | Phase 2（离线图特征） / Phase 3（在线定点图+KV） | 拦截黑产骗补，零超级节点 OOM 与未来黑名单穿越。 |
| **BV-06** | **销售佣金与阶梯返点 What-If 试算** | 参数化权重/阶梯重算，强校验封闭 `weight_code` 枚举与 `normalize_weights()`，支持反事实 `DROP_BELOW` 名单 | Phase 1–2（Doris + DSL v3 `WHAT_IF_SIMULATION_PLAN`） | 数分钟内完成激励政策沙盘推演，凭证回显实际生效权重。 |
| **BV-07** | **管理层跨部门口径一键对齐与审计** | 修正版标准权责对账桥：`销售签约净收入 - 当期新增未履约递延 + 前期递延当期履约释放 - 销售渠道返点 - 销项增值税 - 坏账准备 = 财务确认净收入`（残差校验 $\le 0.1\%$） | Phase 2（Doris + `RECONCILIATION_BRIDGE_PLAN` + `skill://finance/margin_bridge_review@v1`） | 终结高管周会口径内耗，所有调节项外键闭合并强制展示残差。 |
| **BV-08** | **商品/服务全生命周期真实净利（Unit Economics）** | 跨 10+ 表全成本按 GMV/件数权重分摊计算真实净利 | Phase 2–3（Spark 离线精细分摊 -> Doris 即席切片） | 穿透“表面高 GMV 幻觉”，精准识别负毛利出血品类。 |
| **BV-09** | **A/B 实验深度下钻与护栏指标评估** | 实验分流与转化/退单护栏指标显著性检验（无网白名单统计沙箱） | Phase 3（ClickHouse / Doris + 沙箱） | 防止局部转化虚高掩盖长期留存或退单伤害。 |
| **BV-10** | **高频探索沉淀为受控生产数仓资产** | 经用户订阅或周级 MPS 提案 -> 生成 SQL/PR -> 人工四眼审批合入 Git -> 回填 DQC 对账 -> 路由热挂载 | Phase 2–3（Git PR + Doris MV / DolphinScheduler） | 释放数据团队 70% 机械取数工单，同时零僵尸 MV 污染风险。 |

### 2.4 面向非技术业务用户的引导式体验与治理场景（UX-01 ~ UX-06，源自 `ADR-0002` Q7 & `ADR-0003`）

| 编号 | 真实用户场景 | 痛点根因 | v3.0 可插拔架构方案（对应插件与波次） |
| :--- | :--- | :--- | :--- |
| **UX-01** | **空白对话框综合症与模糊经营提问** | 60%+ 真实提问如“华东最近怎么了？”，用户不懂指标全名与表粒度 | 角色化引导工作台（`GET /workbench/bootstrap`）+ `GUIDED_DISCOVERY` 意图 + **`[P2] ext_guided_skills`** 三大认证技能槽位引导表单（Wave 3）。 |
| **UX-02** | **早会前 70% 固定高频 KPI 惯性看数** | 每天逼 200 人重复打字重问同一批指标，慢且白烧 LLM 成本 | **`[P4] ext_kpi_launchpad`** 一键预计算 RLS-Safe KPI 卡片（P95 `<100ms`, 0 LLM）+ Card-to-Chat 深度追问（Wave 2）。 |
| **UX-03** | **每日定时 KPI 同步结果表与自动对齐归因** | 业务需要每日固定结果表留存趋势，且一打开就知道涨跌 Top-K 原因 | **`[P6] ext_kpi_scheduler`** 每日定时写入分析表 `ads_user_kpi_snapshot_d` + PG 索引快照与白名单对齐归因（P95 `<120ms`，计算期+读取期双验 RLS，Wave 2）。 |
| **UX-04** | **黑盒数字不敢汇报与等待期黑屏焦虑** | 只吐数字或物理表名，业务看不懂口径且无图表可贴周报 | **`[P3] ext_viz_trace`** SSE 实时推送 6 步大白话白盒推导链 + 确定性 ECharts/分页表格/受控导出 + Next Best Action 下钻芯片（Wave 1）。 |
| **UX-05** | **业务纠偏无法沉淀与跨人污染风险** | 昨天刚改过的业务习惯今天再犯；若直接全局生效又会被单人错误投毒 | **`[P7] ext_correction_gov`** 推导链步级结构化纠偏（禁止弱化 RLS/Mandatory，`FAIL_CLOSED`）→ 个人即刻隔离生效 → 团队/全局四阶四眼审批 + Golden/Shadow Diff + 一键回滚（Wave 2）。 |
| **UX-06** | **个人常用偏好自动记忆与低频主动异常预警** | 每天重复选口径、异常发现太晚；传统告警无归因造成骚扰疲劳 | **`[P1] ext_user_memory`**（14 天衰减个人记忆 + 集群 CPU $\le 60\%$ 受控预热，Wave 2）+ **`[P5] ext_proactive_insights`**（HDBSCAN 聚类 + 历史 $\ge 30$ 点 STL 检验 + 必带确定性归因 + 每周 $\le 3$ 条反疲劳频控，Wave 3）。 |

---

## 三、 防打崩核心专题：异构引擎物理红线、四级 CBO 路由与受控资产治理

### 3.1 七大异构存储与计算引擎物理特性与分阶段接入红线表

> **收敛铁律**：**Phase 1–2（前 6 个月）仅启用 Apache Doris 作为生产唯一在线分析主力引擎**（MySQL 仅限极小主键点查，其余分析数据经 CDC/ETL 汇聚至 Doris）；ClickHouse、HBase、NebulaGraph、Spark Kyuubi 按真实业务 ROI 在 Phase 3+ 通过统一 SPI 逐一接入。

| 引擎类型 | 接入阶段 | 物理特性与 Green Zone | 严禁的 Red Zone（物理隐患） | v3.0 强制工程护栏（对齐 `config/guardrails.yaml`） |
| :--- | :---: | :--- | :--- | :--- |
| **Apache Doris 2.1/3.0** | **Phase 1–2 唯一在线主力** | MPP 列存、星型/Colocate Join 强、Async MV、Short-Circuit 点查 | MoW 高频写与高 QPS 读同节点触发 `-235`；Async MV 禁 `ALTER`/禁窗口改写、改写失效静默回扫 DWD；无 GC 僵尸 MV 打爆 Compaction | 按车道同时下发 `workload_group` + Session `exec_mem_limit` + `query_timeout` + 启用 Disk Spill；**读写分离 Resource Tag**；MV 改写失效触发熔断；单底表 MV $\le 10$ + 30 天零命中 GC。 |
| **ClickHouse 24.8** | **v1 本地 ARM64 默认** / Phase 3 宽表 | 单大宽表向量化极速、原生 ARM64 仅 ~1GB、`windowFunnel`/Bitmap 强 | 多表大 Join 易 `MEMORY_LIMIT_EXCEEDED`；漏 `GLOBAL JOIN` 引分片风暴、加 `GLOBAL JOIN` 致协调节点 OOM；开 `join_use_nulls=1` 拖慢向量化 | v1 本地作同构 OLAP（Doris 方言由 SQLGlot 双目标快照单测 100% 守卫）；生产 Phase 3 限 $\le 2$ 表宽表漏斗/行为分析。 |
| **MySQL 8.0**（只读从库） | **Phase 1（仅点查）** | 行存事务库、主键/唯一索引点查毫秒级 | 任何分析型 `GROUP BY`、多表大 Join、扫描 $> 10^5$ 行、基于 MySQL JDBC Catalog 建高频 Async MV | **严禁直连主库**；扫描 $> 10^5$ 行硬熔断；所有分析明细（如客诉工单、预算表）经 **Flink CDC 入 Doris**。 |
| **Hive / Spark (Kyuubi) + Iceberg/Paimon** | **Phase 2–3（L3 异步批）** | PB 级高吞吐、任意复杂清洗 Shuffle、ACID Time-Travel | 在线同步阻塞等待；无分区键全表扫；高并发小 Spark App 占满 YARN/K8s | 全部 L3 走 `root.data_agent.adhoc` 队列（集群容量上限 15%）+ **Kerberos/Ranger 透传**；前台转异步任务卡片。 |
| **Flink** | **Phase 1–2（仅流式写入）** | 分钟级流式增量状态计算 | 交互式即席查询海量冷数据 | 严格读写分离：仅作 CDC/流式写入 Doris（隔离写 Resource Tag）或 Paimon，不承接在线查询。 |
| **HBase 2.x** | **Phase 3+（按需 SPI）** | LSM-Tree 按 RowKey 毫秒点查（v1 本地由 `RedisHashKvAdapter` 同构替代） | 全表 Scan、缺 RowKey 编码元数据、50 批高并发 BatchGet 打穿热 Region | 强制在控制面登记 `rowkey_encoder_spec`；仅暴露强类型 `BatchGet`（单批 $\le 1,000$，全局并发 $\le 4$）。 |
| **NebulaGraph 3.x** | **Phase 3+（按需 SPI）** | 分布式邻接表 1~3 跳定点遍历（v1 本地由 `PgAdjacencyGraphAdapter` 同构替代） | 无锚点全图扫描撞超级节点（度 $10^5$）致 $10^{10}$ 路径 OOM；缺 Tag 限定符与历史快照致未来黑名单穿越 | **月度全量图特征改离线 Spark GraphFrames 算完落 Doris DWS**；在线仅限带起点 `GO 1..2 STEPS ... SAMPLE`（`MAX_HOP <= 3`，边数 $\le 10,000$，去自环 `id($$) != anchor`）。 |

### 3.2 四级代价感知路由与并发防打崩状态机（100% 对齐 `config/guardrails.yaml`）

```text
经 Gate 1~3 校验通过的 Compiled SQL + UserSecurityContext
   │
   ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ L0: 三键合一 RLS-Safe 缓存、预计算 KPI 卡片、每日快照与主键点查车道 (< 200ms)          │
│ • 唯一安全指纹: sha256(tenant || dsl || rls_scope_hash || clearance || spec_hash   │
│                       || watermark || engine_id)                                  │
│ • 命中 Redis 缓存 / 卡片 / 快照 ──> P95 < 100~200ms，0 LLM / 0 OLAP 负载            │
│ • 同 rls_scope_hash 冷查走 Redis 分布式引用计数 SingleFlight 并发去重合并            │
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ Miss (仅内存统计初筛; 仅灰区限流发 EXPLAIN <=200ms)
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ L1: 在线秒级交互式 OLAP 车道 (扫描 < 5,000 万行 且 < 5 GB 且 预估耗时 < 3s)           │
│ • 路由至 Doris [wg_agent_fast]: CPU 30%, 单查内存 <= 4 GB, 引擎超时 15s, 全局 SLA 15s│
│ • 令牌桶 <= 50 QPS; 集群 CPU > 80% 时准入阈值自动下调 50% 动态背压                   │
│ • 透传 query_id = trace_id; 超时/用户中止 1s 内下发物理 KILL QUERY                  │
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ 5,000 万~10 亿行 或 5~50 GB 或 认证 Skill 归因
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ L2: 中度计算、Skill 并行归因与 Phase 3+ 受控联邦车道 (全局 <= 8 并发 / 单部门 <= 3)    │
│ • Doris [wg_agent_heavy]: CPU 20%, 单查内存 <= 16 GB, 超时 60s, 全局 SLA 60s         │
│ • Skill/RCA 子查询上限 <= 12 且全额计入用户并发槽; 精准财务指标【严禁 HLL 近似降级】    │
│ • 超时 1s 内物理 KILL QUERY 并引导转入 L3                                           │
└───────────────────────────────────────┬───────────────────────────────────────────┘
                                        │ 扫描 > 10 亿行 或 > 50 GB 或 预估耗时 > 60s
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│ L3: 离线重度批处理熔断层 (严禁同步直跑！P95 < 500ms 拦截，0 物理扫描)                 │
│ • 立即返回引导卡片：① 缩窄时间窗立即秒查；② 转 Spark/Kyuubi 异步队列（Kerberos/     │
│   Ranger 透传，容量上限 15%，完成后 IM 推送）；③ 提报周级资产化 PR 提案               │
└───────────────────────────────────────────────────────────────────────────────────┘
```

### 3.3 受控“问题即资产（Controlled Question-to-Asset）”演进与五条治理铁律

1. **统一唯一 MPS 物化收益评分公式**（消除旧文档两套冲突公式）：
   $$\text{MPS}(P) = \frac{\text{Freq}_{7d}(P) \times \text{AvgCost}(P) \times \text{UserSpread}_{\text{HLL}}(P)}{\text{StorageCost}(P) \times \text{RefreshFreq}(P)}$$
   *(注：独立用户数采用 HLL 草图支持真实滑动窗口去重，详见 `gov_asset_promotion_pipeline.distinct_user_hll_sketch`)*。
2. **严控防反噬晋升流（v1–v2 严禁全自动改生产调度与无配额建 MV）**：
   * **Stage 0（瞬态观测）** → **Stage 1（周级收益提案 `STAGE1_PROPOSAL`）**：校验**单底表 MV 数量 $\le 10$、保留原表全部 RLS 列、合并后基数不反超底表、非 MySQL JDBC 源** → 自动生成 Doris Async MV / dbt SQL 草案与 Git PR；
   * **Stage 2 / Stage 3（人工四眼审批部署）**：经数仓/业务 Owner 评审合入 Git → 7 天回填分类型数值容差对账（整数精确、金额 `1e-6`、比率 `1e-4`）→ 写入 `spec_hash` 热挂载至四重剪枝路由表；
   * **自动生命周期 GC**：记录 `last_hit_at` 与 `storage_bytes`，**连续 30 天零命中自动触发 GC 回收**，彻底杜绝僵尸 MV 拖垮 Doris。

#### 企业智能问数计算与治理五条铁律（v3.0 修订版）：
1. **分区可推导与 POLA 缺省窗原则**：`meta_physical_dataset` 显式登记 `time_dimension_to_partition` 派生规则，Gate 2 校验业务时间谓词能否确定性推导出物理分区裁剪；若用户口语省略时间窗，按指标 `default_time_window` 直接出数（标 `is_default_applied=true`）并在顶栏提供 `[昨日][近7天][本月][上月]` 一键切换胶囊，严禁冷硬拒答。
2. **四重门禁上卷原则**：仅当同时满足 `spec_hash_eq AND additivity_compatible AND watermark_ok AND dqc_status == 'PASSED'` 时才允许物化剪枝；对 `COUNT DISTINCT / AVG / RATIO / PERCENTILE` **严禁跨粒度上卷**；任一不满足自动 `prune_fallback` 并写入回执。
3. **骨架对齐与解耦加权原则**：跨多层多子指标加权 DAG 必须以权威实体骨架集 `LEFT JOIN` 各预聚合子指标并声明 `missing_row_default`，权重覆盖一律经封闭枚举与纯函数 `normalize_weights()` 校验后注入顶层重算。
4. **多维资源隔离与物理取消原则**：Doris 严格隔离 `wg_agent_fast`（30% CPU / 4 GB / 15s）与 `wg_agent_heavy`（20% CPU / 16 GB / 60s / 8 并发），同步下发 Session 限额与 Spill，并隔离 MoW 读写 Resource Tag；全链路透传 `query_id = trace_id` 保障 1s 内物理 `KILL QUERY`。
5. **渐进白盒推导与三级凭证原则**：所有交付结果强制附带 6 步大白话白盒推导链与结构化 `Verifiable Data Receipt`（明确区分 `CERTIFIED` / `EXPLORATORY` / `PARTIAL_NOT_READY`、逐指标水位、`applied_effective_weights`、`applied_correction_ids` 与 `degradations[]`，零静默降级）。
