# 企业级智能问数 Data Agent：核心架构痛点深度方案与工程裁决（Top 10 + 1）

> **版本**：**v3.0（全局统一事实来源，已全量吸收 `ADR-0002` 与 `ADR-0003` 裁决）**  
> **阈值与契约约束**：本文档所有数值阈值引用 [`config/guardrails.yaml`](../../config/guardrails.yaml)，插件开关引用 [`config/feature_flags.yaml`](../../config/feature_flags.yaml)，意图契约引用 [`canonical_metric_query_dsl_v3.schema.json`](../../schemas/intent/canonical_metric_query_dsl_v3.schema.json)。

---

## 核心架构共识（v3.0 Executive Consensus）

1. **去裸写 SQL 化 + 单趟 `SQLGlot` IR 编译**：剥夺 LLM 面对物理表裸写核心指标 SQL 的权力；弃用不支持 Doris/MySQL 的 `MetricFlow` 在线运行时，自研单趟 `SQLGlot` IR 编译器同层完成对称聚合、NULL `COALESCE` 防护、半开区间 SCD2、四重物化剪枝与子查询级结构化 RLS。
2. **三键合一安全算力 + 受控人工审批资产治理**：缓存/SingleFlight/预热/卡片/快照共用 `safe_result_key`；Phase 1–2 锁定 Apache Doris 单主力引擎（v1 本地 OrbStack 同构）；全链路透传 `trace_id` 保障 1s 内物理 `KILL QUERY`；资产晋升改走周级 MPS 提案 + Git PR 四眼审批 + 单底表 MV $\le 10$ + 30 天零命中 GC。
3. **单一 Python 模块化单体 Host FSM + 四道确定性校验栅栏 + 诚实可证伪准确率**：消灭三语言脑裂；面向上线封闭集 `TIER_A_CERTIFIED` 承诺 **独立非循环 Oracle 准确率 Wilson 95% 置信下界 $\ge 95.0\%$**（冲刺 97%–98.5%）+ 诚实的 5%–15% 引导澄清/弃权预算 + 三级白盒数字凭证。
4. **引导式产品体验是准确率的核心架构层**：通过角色化工作台、一键预计算 KPI 卡片、每日定时同步表与对齐归因、认证分析技能（Skills）、SSE 白盒推导链、确定性图表与步级纠偏/四眼审批流，主动把非技术业务用户引导进确定性覆盖航道。

---

## 核心架构痛点深度解答（Q1 ~ Q11）

### Q1：【同词异义与本体消歧】当销售、商业化、财务与跨部门高管同时问“上月华东区核心客户净收入”时，如何实现确定性消歧且不误锁公司级提问？

1. **统一封闭 URI 命名空间（全面废除 `dim_filter://`）**：
   - **销售域（`sales`）**：`metric://sales/net_revenue@v1`（含税签约合同额 − 折扣 − 撤单退货），`dim://sales/core_customer`（年框签约额 $\ge 100$ 万且在约战略 KA）。
   - **商业化域（`monetization`）**：`metric://monetization/net_revenue@v2`（现金消耗 + 赠款消耗 − 代理商返点扣减 − 流量联盟分成，与客群物理共置 Doris），`dim://monetization/core_customer`（截至期末快照近 30 天日均消耗 $\ge 5$ 万）。
   - **财务域（`finance`）**：`metric://finance/net_revenue@v1`（已锁账权责确认收入 − 销项税 − 坏账准备），`dim://finance/core_customer`（本年累计确认收入 $\ge 500$ 万且信用评级为 `AA` 及以上，即 `credit_rating IN ('AAA', 'AA')`）。
2. **域隔离同义词 + 负证据 + 校准三维评分公式**：
   召回阶段强制按域与 MLS 权限过滤，并为每个候选附带 `negative_evidence`（排除他域原因）：
   $$S(m_i \mid U, Q) = w_1 \cdot \mathbb{I}(\text{domain}(m_i) == U.\text{effective\_domain}) + w_2 \cdot \mathbb{I}(\text{explicit\_domain}(Q) == \text{domain}(m_i)) + w_3 \cdot \text{CoOccur}_{\text{curr}}(m_i, C_{\text{dim}}) - \infty \cdot \mathbb{I}(\neg \text{Perm}(U, m_i))$$
   - 权重基线（见 `config/guardrails.yaml`）：$w_2 = 10.0$，$w_1 = 5.0$，$w_3 = 2.0$。
   - **三条反误锁铁律（修复 P0-11 / P0-4）**：
     1. **`domain_intent` 公司级防锁死**：当 Step 2 识别到“公司整体/集团/全公司”等修饰词（`domain_intent == COMPANY_WIDE`）时，**禁止单域 `w1` 单独触发 `AUTO_LOCK`**，必触发 `REQUIRE_USER_CLARIFICATION` 或多口径同屏对比（覆盖 `RT-01`）；
     2. **高管个人默认主口径**：支持高管在个人记忆中设置 `default_domain_override`（可一键切换覆盖），根治高管每问必弹窗疲劳；
     3. **`w3` 严禁混入上一轮域/表粘性**：仅计算本轮修饰维度共现率，防止压制用户正常切换业务域。
3. **校准三态门控 + `GuidedFallbackPayload`（废除冷硬死胡同报错）**：
   - **`AUTO_LOCKED`**（$\Delta \ge 3.0$ 且非 `COMPANY_WIDE` 且粒度兼容）：自动锁定并在推导链附 `[一键切换商业化/财务口径]` 按钮。
   - **`REQUIRE_USER_CLARIFICATION`**（$\Delta < 3.0$、公司级提问或存在未定义常量如“及格线”）：`step5_canonical_dsl` 强制为 `null`，下发 `ClarificationCardPayload`。
   - **`HARD_REJECT_GRAIN_MISMATCH` / `OUT_OF_SCOPE_GUIDED`**：`step5_canonical_dsl` 强制为 `null`，必附带 **`GuidedFallbackPayload`**，给出可点击的替代认证指标、认证技能或显式知情进入 `EXPLORATORY` 选项。

---

### Q2：【跨层多阶段加权指标编排】如何设计无静默 NULL 湮灭、无 0 单满分、无 SCD2 翻倍的声明式计算图（DAG）？

完整规范见 [`schemas/metrics/multi_stage_weighted_metric_dag.yaml`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml)，核心代数示范（已修复 `ADR-0002` P0-1/2/8/11 全部致命 Bug）：

```yaml
metric_uri: "metric://sales/customer_health_weighted_score@v2"
domain_id: "sales"
output_grain: ["customer_id", "stat_month"]
authoritative_skeleton:
  dataset_uri: "gravitino://prod_metalake/doris_catalog/dim/dim_active_customer_monthly_skeleton"
weight_contract:
  allowed_weight_codes: ["w_retention", "w_service"]
  normalization_function: "normalize_weights_proportional"
  default_weights: { w_retention: 0.60, w_service: 0.40 }
nodes:
  - id: "stage1_clean_orders"
    layer: "DWD"
    source: "gravitino://prod_metalake/doris_catalog/dwd/fact_order_detail"
    dedup_strategy: "ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY update_ts DESC) = 1"
    mandatory_filter: "order_status NOT IN ('CANCEL', 'FRAUD', 'TEST') AND is_deleted = 0"
  - id: "stage2_retention"
    layer: "DWS"
    materialized_checkpoint: "gravitino://prod_metalake/doris_catalog/dws/dws_cust_retention_m"
    base_aggs:
      - { code: "active_day_cnt", expr: "COUNT(DISTINCT active_day)" }
      - { code: "valid_order_cnt", expr: "COUNT(DISTINCT CASE WHEN pay_amount > 0 THEN order_id END)" }
    post_agg_exprs:
      # 修复 P0-8: 使用方言无关规范 IR (SQLGlot 按目标引擎渲染 STR_TO_DATE / TO_DATE，避免对 '2026-10' 直调 LAST_DAY 返回 NULL)
      - { code: "retention_score", expr: "ROUND(active_day_cnt * 100.0 / DAYS_IN_MONTH(stat_month), 2)" }
  - id: "stage2_service"
    layer: "DWS"
    join_strategy: "PRE_AGG_FULL_OUTER_ON_GRAIN"
    post_agg_exprs:
      # 修复 P0-1: 显式封堵 0 单高客诉诈骗商户拿 100 满分漏洞
      - code: "service_score"
        expr: >
          CASE
            WHEN COALESCE(valid_order_cnt, 0) = 0 AND COALESCE(ticket_cnt, 0) > 0 THEN 0.0
            WHEN COALESCE(valid_order_cnt, 0) = 0 AND COALESCE(ticket_cnt, 0) = 0 THEN 100.0
            ELSE ROUND(GREATEST(0.0, 100.0 - (COALESCE(ticket_cnt, 0) * 1.0 / valid_order_cnt) * 100.0), 2)
          END
  - id: "stage4_weighted_synthesis"
    layer: "ADS"
    join_strategy: "SKELETON_LEFT_JOIN_ON_GRAIN"
    dim_joins:
      - table: "gravitino://prod_metalake/doris_catalog/dim/dim_customer_tier_scd2"
        # 修复 P0-8: 完整主键 + 半开区间 [eff_start, eff_end) 兼容 eff_end IS NULL
        on_expr: "sk.customer_id = d.customer_id AND sk.stat_month >= d.eff_start_month AND (d.eff_end_month IS NULL OR sk.stat_month < d.eff_end_month)"
    branch_missing_row_defaults: { retention_score: 0.0, service_score: 100.0 }
    # 编译期先校验 sum(overrides)<=1.0 与键合法性 (违规返 HTTP 400)；再生成按行重归一化 CTE (w.eff_w_*) 适配不同行业维表基础权重
    formula: "ROUND(COALESCE(r.retention_score, 0.0) * w.eff_w_retention + COALESCE(s.service_score, 100.0) * w.eff_w_service, 2)"
```

- **五大编译期确定性代数保障（DAG Algebraic Linter）**：
  1. **权威骨架左联 + 缺失行缺省值**：Stage 4 以当月活跃实体骨架集做 `LEFT JOIN`，每个分支声明 `missing_row_default`，彻底根治 99.9% 无黑产/无客诉商户被 `NULL` 湮灭（`RT-06`）；
  2. **NULL 防护与两层合法 CTE**：所有加减法可空列自动包裹 `COALESCE(col, 0.0)`，跨引擎 `GREATEST` 显式兜底 `NULL`，聚合与后置计算拆为 `base_aggs` + `post_agg_exprs` 两层 CTE（`RT-07`）；
  3. **四重物化剪枝门禁**：仅当 `spec_hash_eq AND additivity_compatible AND watermark_ok AND dqc_status == 'PASSED'` 全部通过才可剪枝（非可加指标严禁跨粒度上卷），任一失效自动 `prune_fallback` 并写凭证（`RT-12`）；
  4. **半开区间 SCD2 + 唯一键断言**：杜绝 `BETWEEN` 月中变更翻倍与 `NULL` 吞当前态（`RT-08`）；
  5. **纯函数权重重归一化**：未知/越界 `weight_code` 一律 HTTP 400，`normalize_weights()` 保证 $\sum w = 1 \pm 10^{-9}$ 并将实际生效权重打印至凭证（`RT-09`）。

---

### Q3：【防止并发打崩与分级路由】如何构建无跨权广播、无 `EXPLAIN` 雪崩、无僵尸查询的 QCRG 网关？

阈值 100% 源自 [`config/guardrails.yaml`](../../config/guardrails.yaml)：
1. **内存统计初筛 + 灰区限流 `EXPLAIN`（防高负载拖死 FE）**：默认直接用内存缓存的物理表分区统计估算代价；仅对落在车道边界灰区的查询限流发 `EXPLAIN`（超时 `200ms`，全局 `<= 20 QPS`）。
2. **四级执行车道 + 物理取消闭环（`query_id = trace_id`）**：
   - **L0（`< 200ms`，`500 QPS`，0 LLM）**：三键合一 Redis 语义缓存、一键 KPI 卡片（`< 100ms`）、每日定时快照（`< 120ms`）、MySQL/KV 主键点查。
   - **L1（`< 5,000 万行` 且 `< 5 GB` 且 `< 3s`，`50 QPS`）**：Doris `wg_agent_fast`（30% CPU / Session 内存 `4 GB` / 引擎与全局 SLA 统一 `15s` / 开启 Spill）。
   - **L2（`5,000 万~10 亿行` 或 `5~50 GB` 或 Skill 归因，全局 `<= 8` 并发 / 单部门 `<= 3`）**：Doris `wg_agent_heavy`（20% CPU / Session 内存 `16 GB` / 引擎与全局 SLA 统一 `60s`）；Skill 子查询 $\le 12$ 全额计入用户并发槽；**精准财务指标严禁 `HLL` 近似降级**。
   - **L3（`> 10 亿行` 或 `> 50 GB` 或 `> 60s`）**：同步熔断（P95 `< 500ms`，0 扫描），引导缩窗或转 Spark/Kyuubi 异步队列（`root.data_agent.adhoc` 容量上限 `15%`）。
   - **全链路物理 `KILL QUERY`**：网关维护 `CancellationRegistry`，用户取消或超时 `1s` 内向底层引擎下发 `KILL QUERY <trace_id>`，彻底消灭僵尸查询。
3. **RLS-Safe 并发合并与高频分流（修复 P0-3 串权）**：
   - 缓存与 Redis 分布式引用计数 SingleFlight 强制使用三键合一 `safe_result_key`（含 `rls_scope_hash + clearance + spec_hash + watermark + engine_id`）——**仅相同权限域的冷查合并**（不同区域严格独立查询，覆盖 `RT-02`）；Leader 取消时仅在引用计数归零才 Kill 底层查询，杜绝惊群。
   - 70% 固定晨会 KPI 流量直接由**预计算 KPI 卡片与每日同步快照表**按去重后的 `rls_scope_hash` 分层物化承接（`< 120ms`、0 LLM），彻底取代“200 人每天打字重问”。

---

### Q4：【受控问数资产化（Controlled Question-to-Asset）】如何沉淀高频计算资产同时杜绝僵尸 MV 拖垮 Doris？

1. **统一唯一 MPS 评分公式**：
   $$\text{MPS}(P) = \frac{\text{Freq}_{7d}(P) \times \text{AvgCost}(P) \times \text{UserSpread}_{\text{HLL}}(P)}{\text{StorageCost}(P) \times \text{RefreshFreq}(P)}$$
2. **v1–v2 严格降级为“周级收益提案 + Git PR 人工审批”（修复 P1-4）**：
   - **严禁无人审批自动执行 `CREATE MATERIALIZED VIEW` 或自动修改生产 DolphinScheduler**。
   - 提案生成前强制四项静态准入检查：① 单底表托管 MV 总数 $\le 10$；② **强制保留原表全部 RLS 过滤列**（防上卷裁掉权限列导致失效或串权）；③ 合并后维度基数不超过底表阈值；④ **严禁对 MySQL JDBC 外表建高频刷新 Async MV**。
   - 人工四眼审批合入 Git PR 后，执行 7 天回填并按统一数值容差对账（整数精确、金额 `1e-6`、比率 `1e-4`），再写入 `spec_hash` 热挂载至路由表（**严禁对 `COUNT DISTINCT / AVG / RATIO` 跨粒度透明改写**）。
   - **30 天零命中自动 GC**：记录 `last_hit_at` 与 `storage_bytes`，连续 30 天无人命中的托管 MV 自动下线回收，根治 Compaction 雪崩。

---

### Q5：【可证伪准确率保障与四道确定性校验栅栏】如何诚实稳守 $\ge 95\%$ 真实生产准确率并妥善处理未知边界？

1. **用可证伪统计标准取代数学证伪的“零审查 99%”口号（修复 P1-1 / P2-3）**：
   - 原五步高线连乘上限约 `95.96%`，混入 15% 长尾上限约 `~95.6%`，且原 `C_total` 退化为未校准 NLI 分数（`0.98` 与 `0.99` 矛盾）。
   - **v3.0 诚实上线标准**：面向 Owner 签字的封闭集 `TIER_A_CERTIFIED` 指标，承诺 **独立非循环 Oracle 准确率 Wilson 95% 置信下界 $\ge 95.0\%$**（冲刺 **97.0%–98.5%**），按 `metric × intent` 分层报表同屏公开**真实覆盖率与 5%–15% 引导澄清/弃权率**（由留出校准集 Risk-Coverage 曲线标定）。
2. **四道确定性校验栅栏 + 一份可验证白盒凭证（4 Gates + 1 Receipt）**：
   - **Gate 1（DSL v3 封闭契约与引用闭包）**：验证 `gate_decision != AUTO_LOCKED ⇒ step5 == null`，且 Step 5 仅引用 Step 1/3 校验产出 ID。
   - **Gate 2（单趟 SQLGlot 静态代数与安全 Linter）**：校验分区可推导性、必选清洗条件、先聚后联防扇出、半可加与非可加禁令、`COALESCE` 减法、半开区间 SCD2、子查询级 RLS 未污染 `LEFT JOIN`、禁谓词列未入 `WHERE/ORDER BY`。
   - **Gate 3（慢路径紧凑摘要回译，可选）**：仅针对动态合成/探索路径，将编译器产出的 **$< 400$ token 结构化口径摘要**（非 300 行裸 SQL）逆向回译核对，外部注释严格包裹不可信数据边界防间接 Prompt 注入。
   - **Gate 4（分层统计基线体检）**：读取 `meta_metric_sanity_baseline` 按 `(metric_uri, grain_sig, filter_sig, window_type, seasonality_bucket)` 校验；**冷启动 `< 30` 点自动标 `EXPLORATORY` 不误阻断**；`MAX_GATE4_BACKTRACK = 0`（堵死 0 行隐藏回溯死循环）。
   - **Verifiable Data Receipt（三级数字凭证）**：明确标注 `CERTIFIED` / `EXPLORATORY` / `PARTIAL_NOT_READY`、`spec_hash`、`per_metric_watermarks[]`、`applied_effective_weights`、`applied_correction_ids` 与 `degradations[]`。
3. **受控 HITL 闭环（堵死专家后门）**：未知边界优先给 `GuidedFallbackPayload`；转专家工单执行 24h `dedup_fingerprint` 去重防队列打爆；15 分钟 SLA 仅承诺**首次响应**；专家产出必先落 `DRAFT` → 自动 Golden 回归与双跑对账 → **四眼复核**上线 → 保留 `previous_metric_uri` 一键回滚。

---

### Q6：【异构引擎联邦查询】跨图谱、KV、OLTP 与 OLAP 的联邦应该何时做、怎么做才不静默少算？

- **明确阶段边界（前 6 个月坚持 Doris 单主力）**：**v1–v2 严禁建设跨四源实时联邦**，常规分析数据经 CDC/ETL 汇聚 Doris，月度全量图特征由离线 Spark GraphFrames 算完落 Doris DWS（带历史分区快照）。
- **Phase 3+ 按真实 ROI 启用的有界联邦协议**：
  1. **有界起点图遍历（NebulaGraph）**：强制锚点起点 `GO 1..2 STEPS ... SAMPLE`（`MAX_HOP <= 3`、展开边 $\le 10,000$、带 Tag 限定符、去自环 `id($$) != anchor`、带历史生效月滤除未来黑名单）。
  2. **受控 KV 批量点查（HBase）**：强制登记 `rowkey_encoder_spec`，单批 $\le 1,000$、全局并发 $\le 4$，绝不全表 Scan。
  3. **`as-of` 历史对齐（防幸存者偏差）**：涉及历史交易过滤严禁用 MySQL 当前态 `status='ACTIVE'` 回滤历史，必须使用 `as-of` 历史快照表。
  4. **联邦中间 ID 三档协议（消除 5k~50k 真空与字符串 Bitmap 漏洞）**：`<= 1,000` 内联 `IN`；`1,001 ~ 50,000` 通过 Arrow Flight 临时表 JOIN（仅在具备跨引擎全局 `entity_int64_id` 代理键字典时才启用 RoaringBitmap）；`> 50,000` 拒绝并引导收窄或转 L3。
  5. **部分失败 `fail-closed` 纪律**：每阶段记录 `{as_of, requested, succeeded, failed}`，凡影响分母计算或风控高危名单的任意分片超时/失败一律 **`fail-closed / ABSTAIN`**，严禁静默输出缩水名单。

---

### Q7：【意图识别原子拆分与可验收契约】如何消除因果倒置并让 5 步流水线闭环验收？

全面升级为 **因果 2-Stage Grounded Parsing + 封闭 DSL v3**（契约真源：[`canonical_metric_query_dsl_v3.schema.json`](../../schemas/intent/canonical_metric_query_dsl_v3.schema.json)）：
- **v1 开放 4 类成熟意图**：`METRIC_QUERY`、`MULTI_DIM_DRILL_DOWN`、`WHAT_IF_WEIGHT_SIMULATION`、`GUIDED_DISCOVERY`；其余规划意图在 Step 2 识别后走 `OUT_OF_SCOPE_GUIDED` + 替代推荐，严禁静默降级裸 SQL。
- **因果 2 阶段分工（修复“1 次 LLM 完成 Step 1~3”因果不可能）**：
  - **Stage A（Call 1 + 确定性代码）**：Step 1（强校验 `user_id + rls_scope_hash` 隔离指代 + 确定性企业日历输出 `time_anchors` 含 `comparison_offset / calendar_type / mtd_aligned / is_default_applied`）+ Step 2（抽 `primary_intent / secondary_intents / domain_intent`、自然语言权重调整短语与未定义阈值标记 `is_defined_numeric_literal`，**不臆造内部权重键**）。
  - **Stage B（确定性召回 + 条件式 Call 2）**：Step 3（NEOR 域/MLS 召回 + 负证据 + $\le 5$ 万低基数倒排/RLS 前缀枚举链接 + 核验目标 DAG 封闭权重枚举；仅多候选消歧/复杂嵌套过滤/参数绑定时触发 Call 2）→ Step 4（校准三态门控 + 粒度检查 + `GuidedFallbackPayload`）→ Step 5（签发判别联合体 `CanonicalQueryPlan`，仅引用 Step 1/3 校验 ID，完整承载 `per_metric_time`、递归 `where_predicates`/`NOT_EXISTS`、`having_predicates`、`counterfactual_spec`）。
- **独立量化验收基线**：Step 1 日历 Exact Match `= 100%`；Step 3 枚举捏造率 `= 0%`；L1 1,000 条随机流水线回溯断言 `100%` 通过；L2 300 条独立非循环 Oracle 分层集上 `TIER_A` 端到端 Wilson 95% 下界 `>= 95.0%`。

---

### Q8：【存量代码逆向知识蒸馏】如何避免僵尸 ETL 投毒企业指标真源？

- **严格阶段限制**：**前 30–50 个核心指标手工 Git YAML 精建（更准更快）**；仅当指标规模 $> 100$ 进入 Phase 3+ 后再按需启用逆向蒸馏管线。
- **彻底废除无人审自动晋升 `TIER_A`（修复 P0-12）**：
  - `gov_knowledge_distillation_job.review_status` 默认值锁定为 **`PENDING_OWNER_CONFIRM`**，CHECK 约束禁止出现 `AUTO_PROMOTED_TIER_A`；蒸馏永远只产出 `DRAFT` 候选卡片供业务/数仓 Owner 签字提交 Git PR。
  - 高频 `WHERE` 条件仅写入 `suggested_filters_json` 供人工确认，**严禁自动写入表级 `mandatory_filter`**。
  - 所有被扫描的表注释、BI 标题与飞书文档均包裹不可信数据边界，禁止覆写安全/清洗策略（防间接 Prompt 注入，`RT-13`）。

---

### Q9：【细粒度权限与隐私保护】如何避免 Gravitino Ranger 下推假象、右表 RLS 破坏 `LEFT JOIN` 与不可实现的 Bitmap 反差分？

1. **诚实分层鉴权模型（修复 P0-5）**：
   - **在线交互引擎（Doris / ClickHouse / MySQL）**：明确 Apache Gravitino 的 Ranger 下推仅成熟覆盖 Hive/Iceberg/Paimon/Fileset，**不覆盖在线 Doris/CK/MySQL**；在线统一走受控 Service Account 池 + **编译期子查询/逻辑视图级结构化 JSONB RLS 注入**（在 `FROM` 内层过滤带域属性表，缺域列事实表用主实体 `SEMI JOIN` 约束，**严禁把右表 RLS 泄漏进外层 `WHERE` 篡改 `LEFT JOIN`**，覆盖 `RT-13`）。
   - **L3 离线批作业（Spark / Kyuubi）**：走 Kerberos / JWT + Apache Ranger 终端用户身份透传。
2. **确定性策略解析与拆列 CLS**：`sec_access_policy` 引入 `priority`、`UNIQUE` 与 `DENY_OVERRIDES` 纯函数解析；RLS 使用封闭 `rls_predicate_json`（零字符串插值）；将 `cls_mask_expr`（投影脱敏）与 `predicate_allowed BOOLEAN`（禁入 `WHERE/HAVING/JOIN/ORDER BY` 防侧信道盲注）拆为独立两列。
3. **生产级防隐私推断防线（修复 P0-6，彻底删除相邻会话 Bitmap 差集）**：
   - 对 L2 敏感聚合默认 `HAVING COUNT(DISTINCT entity_id) >= 5`；
   - 对 L3/L4 薪酬/佣金/底价个人高敏指标实施组合防线：**固定粗粒度安全切片白名单（禁任意多维自由过滤）+ `HAVING COUNT(DISTINCT entity_id) >= 10` + Top-1 支配规则（单实体占比 `> 80%` 自动抑制）+ 审计告警**（覆盖 `RT-14`）。

---

### Q10：【确定性 Host FSM 与上下文隔离】如何消灭三语言运行态脑裂、跨用户污染与沙箱旁路？

1. **单一 Python 3.11+ 模块化单体核心（修复 P1-2 / 3.3）**：
   - 统一收归 Python 单进程模块化架构（消除旧文档 Node 22 TS vs Python/Rust 矛盾），进程内零拷贝传递 PyArrow，原生 `asyncio` 取消句柄直通引擎 `KILL QUERY`；`deepseek-harness` 仅作为可选极薄 IM/Web 接入壳（`--profile with-dsh`），严禁跨安全域合批 Prefill 与跳过意图重分类的盲目 Thread 钉死。
2. **入口上下文与大结果集严格隔离（修复 P0-4）**：
   - 多轮 Blackboard 继承强校验 `prev.user_id == curr.user_id AND prev.rls_scope_hash == curr.rls_scope_hash`（覆盖 `RT-03`）。
   - `spillStore` 升级为**加密对象存储**（15m TTL + HMAC 绑定 `(trace_id, user_id)`），且仅存储引擎端已完成 CLS/k-匿名脱敏后的结果。
3. **剥夺沙箱业务指标计算权（封堵验证旁路）**：
   - 严禁 LLM 在沙箱自由写脚本算业务指标或加权得分；无网硬隔离沙箱仅允许调用经 TDD 审计的白名单纯函数统计模块（`adtributor_surprise`、`mix_vs_rate_shift`、`cohort_curve_drift`、`waterfall_bridge`），探索型输出强制标 `EXPLORATORY`。
4. **有界环路与 PG 单一状态真源**：
   - 封死全部隐藏环路：`MAX_CLARIFY = 2`、`MAX_AST_REPAIR = 1`、`MAX_GATE4_BACKTRACK = 0`、按车道分级 SLA（L0 2s / L1 15s / L2 60s / Skill 15~30s，彻底废除 12s 自杀全局超时）。
   - 以按天分区表 `harness_query_execution` 为唯一状态真源，补齐 `heartbeat_at`、`attempt_no`、`idempotency_key` 与完整终态（`RUNNING / DELIVERED_* / CLARIFYING / L3_ASYNC_OFFERED / SAFE_ABSTENTION_TICKET / FAILED / TIMEOUT / CANCELLED`）。

---

### Q11：【增补 — 面向非技术用户的引导式体验、可插拔增强环与双层记忆治理】如何把防御型数仓工具升级为业务爱用、越用越准的数据产品？

核心设计与完整接口契约已整合入 [`04-functional-modules-and-verification.md`](04-functional-modules-and-verification.md)、[`02_data_agent_enhancements_ddl.sql`](../../schemas/sql_ddl/02_data_agent_enhancements_ddl.sql) 与 [`ADR-0003`](../adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md)：
1. **稳定内核 + 7 插件可插拔增强环（Core Kernel + Pluggable Enhancement Ring）**：通过 `services/core/spi/` 精简 Python `Protocol` + `config/feature_flags.yaml` + Redis Streams 领域事件总线解耦，每个插件独立超时与故障策略（`FAIL_OPEN` / `ISOLATED` / `ASYNC_ISOLATED` / 纠偏写安全校验 `FAIL_CLOSED`），CI 禁止 `core/` 反向 import `extensions/`。
2. **问前 + 问中 + 问后全周期引导**：
   - **问前**：角色化工作台（`GET /workbench/bootstrap`）直接交付 **一键预计算 RLS-Safe KPI 卡片（`< 100ms`, 0 LLM）**、每日定时同步结果表 + 对齐归因（`ads_user_kpi_snapshot_d` + `sched_kpi_snapshot_d`，计算与读取双期验 RLS）、认证分析技能目录与推荐问法；
   - **问中**：模糊提问命中数据团队认证的 **3 大标杆 Analytical Skills**（营收异动诊断 / 同期群留存 / 毛利桥接复盘），通过槽位引导表单一键编译为 $\le 12$ 条受控 DSL（100% 复用 Core 编译与安全门禁，零旁路裸 SQL）；
   - **问后**：SSE 推送 **6 步大白话渐进式白盒推导链 + 确定性 `VizCompiler` 图表/分页表格/受控导出 + 3 个 Next Best Action 下钻芯片**。
3. **步级纠偏与个人/全局双层审批闭环**：业务在推导链任意可编辑步骤点击【纠偏此步】，提交封闭 JSONB 补丁 → **`FAIL_CLOSED` 安全边界校验**（严禁弱化 RLS/CLS/Mandatory，`RT-16`）→ 个人规则按 `(user_id, rls_scope_hash)` 立即隔离生效（`RT-17`）→ 提名团队/全局须过 **Owner 初审 → Golden 回归 + 近 7 天 Shadow Diff → 数据治理主管四眼终审（`approver_id != submitter_id`）→ 版本化发布并支持一键回滚**。
