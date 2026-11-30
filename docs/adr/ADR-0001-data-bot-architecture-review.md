# ADR-0001：Data_Bot 企业级智能问数平台架构评审

| 项目 | 内容 |
| :--- | :--- |
| **状态** | Proposed（评审结论，待架构组裁决） |
| **日期** | 2026-11-30 |
| **评审对象** | `docs/architecture/*`（3 份）、`docs/scenarios/*`（1 份）、`docs/research/*`（1 份）、`schemas/*`（4 份） |
| **评审范围** | 设计契约、数据模型、链路一致性、失效模式；不含代码实现评审（仓库无可执行代码） |
| **评审方法** | 全量通读 + 跨文档事实比对 + 契约可执行性推演 + 对抗性用例反证 |
| **一句话结论** | **方向正确，契约不成立**：这是一份高质量的技术愿景，但还不是一份可实施、可验收的系统契约；承诺的 99% 目前既达不到，也无法证明。 |

---

## 0. 事实边界：我读到了什么、没读到什么

### 0.1 已覆盖的产物（9/9）

| 代号 | 文件 | 本次用途 |
| :--- | :--- | :--- |
| `00-master` | [`00-master-architecture-blueprint.md`](../architecture/00-master-architecture-blueprint.md) | 7 层架构、技术栈、目录树、端到端时序 |
| `01-scenarios` | [`01-scenarios-and-resource-matrix.md`](../scenarios/01-scenarios-and-resource-matrix.md) | 4 条公理、3×Top10 场景、引擎红区、四级路由 |
| `02-top10` | [`02-top10-architecture-qa.md`](../architecture/02-top10-architecture-qa.md) | 10 个核心难点的具体机制（消歧公式、成本模型、五道栅栏、FSM） |
| `03-research` | [`03-industry-and-opensource-research.md`](../research/03-industry-and-opensource-research.md) | 五大标杆与三大底座，用于判断选型是否偏离业界收敛路径 |
| `04-functional` | [`04-functional-modules-and-verification.md`](../architecture/04-functional-modules-and-verification.md) | 6 大模块、五步走查、路线对比、四阶段路线图 |
| `05-ddl` | [`01_data_agent_control_plane_ddl.sql`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql) | 15 张控制面表，验证"治理能力是否有数据承载" |
| `06-dsl` | [`canonical_metric_query_dsl_v2.schema.json`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json) | 五步契约，验证"语义是否可无损传递" |
| `07-ontology` | [`enterprise_domain_ontology_example.yaml`](../../schemas/ontology/enterprise_domain_ontology_example.yaml) | 跨部门同词异义、时间维度、对账桥 |
| `08-dag` | [`multi_stage_weighted_metric_dag.yaml`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml) | 跨层加权 DAG，验证剪枝、权重、可加性 |

### 0.2 缺失项及其对评审结论的影响

| # | 缺失项 | 事实 | 对结论的影响 |
| :--- | :--- | :--- | :--- |
| M1 | **没有可执行代码** | 仓库仅有 `docs/` 与 `schemas/`；蓝图第三节列出的 `packages/`、`services/`、`web_console/`、`tests/` 均不存在 | 所有"5ms 代价估算""30ms 门禁""P95<2.5s""2000 条 Golden"都无法验证。本评审只对**设计契约**下判断，不对实现质量下判断 |
| M2 | 无真实流量画像 | 无日问数、并发峰值、长尾占比、`clarify` 实际触发率 | 无法判断"85% 走 DSL / 15% 走 ad-hoc"是否成立；也无法判断 1% 弃权率是否现实 |
| M3 | 无集群容量与慢查询分布 | 无 DWD/DWS 行数、BE 数、CK 分片、Hive 分区量、Kyuubi 队列规格 | 四级车道的行数/字节阈值是否合理无法验证；CBO 误判率无法估算 |
| M4 | 无权限现状 | 不知道 IAM 是否提供组织树/ABAC 属性、Ranger 是否已部署、数据分级标签覆盖率 | RLS/CLS/MLS 的落地成本与"零信任"可行性未知；`rls_org_scope` 的键空间无权威定义 |
| M5 | 无 LLM 约束 | 是否允许数据出境、能否私有化、token 预算、供应商 SLA 未知 | Gate 3 每查询多一次 LLM 调用的成本与合规性无法判断 |
| M6 | 无部署形态 | 单租户/多租户、网关副本数、单集群/多集群未知 | SingleFlight、缓存一致性、配额执行的语义全部取决于此 |
| M7 | 无 SLO 与错误预算 | 引擎故障、LLM 故障、Gravitino 故障时的目标行为未定义 | 降级策略只能给框架，不能给数值 |
| M8 | 无重述/回填政策 | 财务月结重述后，已发出的"认证凭证"如何处理未定义 | 缓存与凭证的失效策略只能给机制，不能给流程 |

> **评审纪律**：凡涉及"阈值是否合理""16 周是否可行""99% 是否可达"的判断，本文只给方向与**可证伪的验收口径**，不给没有依据的数字承诺。凡是能从文件里直接对出来的矛盾，一律给到 `文件:行号`。

### 0.3 一个必须先说清楚的事实

蓝图第三节的 Monorepo 目录树、`tests/golden_benchmarks/` 的 2,000 条基线、`packages/dsh-*` 七个插件，**在当前仓库里都不存在**。这不构成设计缺陷，但构成**交付风险**：读者（尤其是跨部门评审人）会把"目录树"误读为"已完成模块"，从而低估工作量。建议在蓝图顶部加一行状态标记：`Design-only, no implementation yet`。

---

## 1. 总体评价与最大风险 Top 3

### 1.1 先说做对了什么

不是客套，这四点决定了这套架构值得继续投入：

1. **把 LLM 关进"意图 → 受控 DSL"的笼子**，不让它面对物理表裸写 SQL。这是 OpenAI、Databricks、Palantir、Looker 四家同时收敛到的同一条路径，方向没有争议。
2. **用"先聚合后关联"的对称聚合 + 半可加/SCD2 元属性来治扇出**，是对症的。扇出翻倍和半可加误用确实是 Text-to-SQL 最致命的两类静默错误。
3. **承认"1% 弃权"比"假装 100% 准确"更诚实**。这个产品姿态是对的，问题只在实现不成立（见 R3）。
4. **分层边界（接入 / 意图 / 编译 / 执行 / 验证 / 治理）切得干净**，模块职责单一，符合 `CLAUDE.md` 的 SOLID 与模块化要求；场景矩阵里的引擎红区表（MySQL 禁大扫描、HBase 禁全表 Scan、CK 禁多表大 Join）是很多架构文档缺的实战细节。

### 1.2 Top 3 最大风险

#### R1｜"确定性"被当成了"正确性"——这是整套论证的地基裂缝

**一句话**：整篇架构的推理是"把 LLM 从 SQL 里拿掉 → 编译器是确定性的 → 所以能到 99%"。但确定性只保证**同样的输入得到同样的输出**，不保证**输入是对的**。而输入层（Step 1→5 的 DSL）恰好是全链路约束最弱的一环。

**证据**：
- `06-dsl:236-239`：`filter_ast` 的元素是 `{"type": "object"}`，没有任何字段约束——所有过滤条件以自由 JSON 进入编译器。
- `06-dsl:189-216`：`step4.gate_decision` 与 `step5` 之间没有 `if/then` 约束。判了 `REQUIRE_USER_CLARIFICATION` 或 `HARD_REJECT_*`，`step5_canonical_dsl` 仍可非空并被 FSM 执行。
- `06-dsl:213-253`：Step 5 不与 Step 1/3 建立任何引用关系。Step 3 已把"美妆"链接成 `IND_BEAUTY_04`，Step 5 仍可写回字符串 `"美妆"`；Step 1 归一化成 `2026-10-01~10-31`，Step 5 可写另一个窗口。
- `06-dsl:70` vs `:213-253`：Step 1 有 `comparison_offset`（YOY/MOM/WOW/DOD），Step 5 没有对应字段——**"同比"在契约里被丢掉了**。
- `07-ontology:28/37/46` 用 `dim_filter://`，`06-dsl:225` 要求 `^dim://`，`05-ddl:124` 又用 `dim://`——**三份产物，两套 URI，一个旗舰概念（核心客户）无处安放**。

**后果**：编译器会**非常确定地**把一个丢了"同比"、换了时间窗、或把"核心客户"当普通字符串的 DSL，编译成一个语法正确、可复现、还盖了"Certified"章的错误数字。这比 LLM 随机幻觉更危险——因为它稳定、可复现、且被制度信任。

#### R2｜三个 key 少了同一组维度：答案 = f(查询, 权限, 数据版本)，而 key 只哈希了"查询"

**一句话**：物化剪枝的 key 少了"语义版本"，缓存/去重的 key 少了"权限范围 + 数据水位"。三个位置，同一个病根。

**证据**：
- `01-scenarios:137`：缓存指纹 = `Hash(Tenant_Dept + Metric_DAG_Version + Grain + Filters)`——**不含 `rls_org_scope`、不含 `clearance`、不含数据 `watermark`**。
- `02-top10:120`：200 个销售并发同问，"合并为 1 次物理查询，其余 199 个共享同一个 Future，结果一次性广播"。
- `08-dag:76/92/105`：`materialized_checkpoint` 只声明"哪张物化表"，没有 `spec_hash`、没有 `watermark >=` 条件。
- `02-top10:98`：剪枝判据是"分区已就绪"——只问新鲜度，不问**语义是否还是同一套**。
- `05-ddl:99`：`latest_watermark VARCHAR(64)` 单标量，无法表达"10 月分区就绪、11 月半就绪、某分区 DQC 失败"。

**后果（三条互相独立、但都不会报错）**：
1. **越权广播**：华东销售 A 与华南销售 B 问同一句"上月净收入"，DSL 相同 → 指纹相同 → B 收到 A 的华东数字。若把 RLS 注入放在指纹计算之前，则 200 人合并成 1 次的性能承诺不成立——**安全模型与性能承诺二选一，文档同时要了两者**。
2. **静默陈旧**：财务月结重述后，缓存 key 不含 watermark，旧值继续以"截止昨日 23:59"的凭证返回。
3. **静默换口径**：DAG 的清洗规则从 `risk_fraud_flag=0` 改成 `risk_fraud_flag=0 AND chargeback_flag=0`，但物化表还是旧规则产物；编译器看到"分区就绪"就砍掉 Stage 1，用旧口径算新指标，回执仍写 v3 公式。**所有 Gate 都会过，因为 SQL 没错，错的是"跳过计算"这个决定。**

#### R3｜99% 没有被定义，所以不可能被达成

**一句话**：`C_total` 不是校准后的置信度，是四个 0/1 门的乘积；它退化成"Gate 3 的回译相似度"，而 Gate 3 的阈值（0.98）与 `C_total ≥ 0.99` 自相矛盾。

**证据**：
- `02-top10:159`：`C_total = I_OntologyHit × I_StaticAlgebraPass × P_BackTrans × I_SanityPass`。三个指示函数为 1 时，`C_total ≡ P_BackTrans`。**整个"综合置信度"实际上只由一次 LLM/NLI 相似度打分决定**，而这是全链路最不可靠的组件。
- `02-top10:153`：Gate 3 通过线是 `≥ 0.98`；`:160` 弃权线是 `C_total < 0.99`。于是一条回译得分 0.985 的查询"通过了 Gate 3"，却必然被弃权——**Gate 3 的 0.98 是死代码，真实阈值是 0.99**。
- `02-top10:194` / `04-functional:135`：2,000 条 Golden 支撑"≥99.2%"。在 p=0.99、n=2,000 下，95% 置信区间约 ±0.44%——**真实值可能是 98.76%**。更严重的是 `04-functional:135` 的发布门禁："任何指标准确率低于 99.5% 立即阻断"；若系统真实水平就是 99.5%，n=2,000 时约 **50% 的夜晚会被误阻断**（点估计在真值两侧对称分布）。
- `05-ddl:172`：`sanity_bounds` 是"每个指标一个 JSONB"，没有 `(grain, filter, window)` 维度——Gate 4 拿"某区域下钻值"去比"全公司日总量基线"，必然 4σ。
- "Conformal" 名不副实：真正的保形预测需要**校准集 + 非一致性分数 + 覆盖率保证**，文档里三者都没有。

**后果**：上线后团队只能回答"门都过了"，无法回答"到底准不准"；弃权率不可预测（真实可能在 5%~15%），15 分钟专家队列会在第一周被打爆；而"99%"会作为一个不可证伪的口号进入对外承诺。

### 1.3 成熟度评分卡

> 评分只反映"当前交付物作为**可实施契约**的成熟度"，不反映团队能力，也不否认定方向的价值。

| 维度 | 评分 | 一句话依据 |
| :--- | :---: | :--- |
| 方向与分层 | 8/10 | 与四家标杆收敛路径一致，模块边界清晰 |
| 契约严谨性 | 3/10 | 五步之间无引用、`filter_ast` 无 schema、URI 三处不一致 |
| 数据正确性保障 | 4/10 | 编译期思路对，但剪枝/时间/权重三处有静默缺口 |
| 安全与权限 | 3/10 | RLS 是文本模板，策略无优先级，缓存指纹不含权限 |
| 可运维 / 可观测 | 3/10 | 无失败终态、无心跳、无幂等、无配额账本、无 result hash |
| 落地可行性 | 4/10 | 16 周 4 阶段明显低估，Phase 1 同时交付 6 件重活 |
| 文档自洽性 | 3/10 | 零代码阶段，5 份文档已在阈值/枚举/URI 上互相矛盾 |
| **综合** | **4/10** | **值得做，但不能按当前契约开工** |

---

## 2. 分严重程度问题清单

> 编号规则：`P0-*` 致命 / 数据失真 / 越权；`P1-*` 高危 / 稳定性与成本；`P2-*` 体验与可维护性。
> 每条固定三段：**问题定位**（可核对的事实）→ **失效链路与后果**（具体场景 + 具体错法）→ **改造方案**（落到字段/模块/测试）。

### P0（9 项）

---

#### P0-1 缓存与去重指纹不含权限范围与数据水位

**问题定位**
`01-scenarios:137`（指纹 = `Tenant_Dept + Metric_DAG_Version + Grain + Filters`）；`02-top10:120`（200 并发合并为 1 次并广播）；`05-ddl:235`（`canonical_ast_hash`，无 scope/watermark 列）。

**失效链路与后果**
1. A（华东）与 B（华南）问同一句 → 按 `01-scenarios:137` 的指纹定义（`Tenant_Dept + Metric_DAG_Version + Grain + Filters`，不含 RLS）→ 指纹相同 → 命中同一 Future / Redis → **B 拿到 A 的华东数字**，且回执盖章"按华南权限过滤"。
2. 财务重述 / 分区回填后，key 不含 `watermark` → 旧结果继续命中，**以"截止昨日 23:59"的凭证返回过期数字**。
3. 若把 RLS 提前到指纹计算前，则"200 人合并为 1 次"不成立（每人 AST 不同）——**当前文档同时承诺了"越权安全"和"200→1 合并"，二者不可兼得**。

**可落地修改方案**
- `cache_key = sha256(dsl_canonical ‖ rls_scope_hash ‖ clearance ‖ spec_hash ‖ data_watermark ‖ engine_id)`；`rls_scope_hash` 由结构化 scope 规范化（键排序、数组排序）后计算，保证同 scope 同 hash。
- 缓存 value 内嵌 `{watermark, spec_hash, produced_at}`；读取时比对，不匹配即 miss，不做"尽力而为"。
- 回填/重述事件发布 `invalidate(metric_uri, partitions)`；缓存层订阅，支持按指标+分区精确失效。
- SingleFlight 改为 Redis 分布式锁（带 lease、续约、owner 校验、等待方超时降级为"自己查"），不是进程内 `Map`。
- **必须有的两个测试**：① 不同 region 用户并发同问 → 断言物理查询次数 = 用户数、结果集不相交；② 回填后同问 → 断言 miss 且返回新值。

---

#### P0-2 RLS 以 SQL 文本模板存储，且策略无优先级/唯一约束

**问题定位**
`05-ddl:55`（`rls_predicate_ast TEXT`，模板 `${user.rls_org_scope.region_codes}`）；`05-ddl:40` + `06-dsl:41-44`（`rls_org_scope` 是自由 JSONB，`additionalProperties: true`）；`05-ddl:47-62`（无 `UNIQUE`、无 `priority`、无 ALLOW/DENY 冲突规则）；`05-ddl:56`（`cls_mask_function` 同时承担 `MASK_PHONE` 与 `FORBID_PREDICATE`）。

**失效链路与后果**
1. **键名拼错 = 权限语义不确定**：策略写 `region_codes`、用户 scope 是 `region_code` → 渲染出 `IN ()` → 要么语法错（可用性事故），要么被实现成 `IN (NULL)` → 0 行（看起来"没数据"，静默错）。最坏情况是模板里带 `OR 1=1` 兜底 → **fail-open**。
2. **同一 subject + resource 存在 ALLOW 与 DENY 两行** → 生效结果取决于查询顺序 → 不可判定、不可测试。
3. **通配 URI 叠加**：`metric://finance/gross_margin*` 与精确规则同时命中，没有优先级与冲突消解。
4. **脱敏与防侧信道不能并存**：防 `WHERE salary > 50000` 盲猜要求"该列禁止出现在谓词中"，但 `FORBID_PREDICATE` 被设计成 `cls_mask_function` 的一个枚举值——一列要么被脱敏、要么被禁谓词，**无法同时要求两者**，而这恰恰是高敏列的常态。

**可落地修改方案**
- `rls_predicate` 改 `JSONB`：`{field, op, values_from: "scope.region_codes", value_type: "string[]"}`；由代码渲染，**禁止任何字符串插值**。
- 启动时做"策略-作用域一致性校验"：所有 `values_from` 引用的键必须在 `rls_org_scope` 的 schema 中存在；缺失即拒绝启动（fail fast），而不是运行期静默。
- 加 `priority INT NOT NULL`、`UNIQUE(subject_type, subject_id, resource_type, resource_uri)`、显式 `deny_overrides BOOLEAN`；提供 `resolve_effective_policy(subject, resource)` 纯函数 + 冲突矩阵单测。
- 拆列：`mask_expr`（脱敏表达式）与 `predicate_allowed BOOLEAN`（是否允许出现在 WHERE/JOIN/ORDER BY）分开，二者独立。
- 每次渲染后的最终谓词写入 `harness_query_execution.lineage_receipt_json`，让"这条结果被哪条策略过滤"可回溯。

---

#### P0-3 五步流水线是"文档串行"，不是"约束收敛"

**问题定位**
`06-dsl:189-216`（`gate_decision` 与 `step5` 无 `if/then`）；`06-dsl:236-239`（`filter_ast` 元素无字段）；`06-dsl:121-125` 与 `:240-243`（`weight_override_params` 与 `weight_overrides` 两份，无一致性约束）；`06-dsl:59-73` 与 `:227-235`（`time_anchors` 与 `time_window` 两份，无引用）；`06-dsl:168-186` 与 `:236-239`（`bound_filters` 与 `filter_ast` 无引用）。

**失效链路与后果**
五步拆分的全部价值，在于"每一步的产物可独立验收"。但 Step 5 可以**重述**而不是**引用**前四步：
- Step 3 校验过 `db_verified_values=["IND_BEAUTY_04"]`，Step 5 仍可写 `"美妆"`；
- Step 4 判 `REQUIRE_USER_CLARIFICATION`，Step 5 仍可非空并被执行；
- Step 1 归一化 `2026-10-01~10-31`，Step 5 可写 `2026-11-01~11-30`。

结果：每一步都"通过校验"，最终产物却与前面任何一步都不绑定。**五步拆分带来的可验收性，被最后一步一次性抹掉。**

**可落地修改方案**
- Step 5 只允许**引用**：`filter_refs: ["bf_1","bf_2"]`、`time_window_ref: "ta_1"`、`weight_overrides: {weight_code: number}`，且 `weight_code` 必须 ∈ 已锁定指标的 DAG 声明。
- JSON Schema 加条件：`if gate_decision != "AUTO_LOCKED" then step5_canonical_dsl = null`；`HARD_REJECT_*` 时 `locked_domain_id` 必须为 null。
- 全量打开 `additionalProperties: false`；`filter_ast` 定义 closed schema：`{field_uri, op, values|range|ref}`。
- **契约测试**（这是本项的关键）：随机生成 1,000 条 DSL，断言每个 filter 值都能回溯到 Step 3 的 `db_verified_values`，每个时间窗都能回溯到 Step 1 的 anchor；CI 里跑，不通过即阻断合并。

---

#### P0-4 Canonical DSL 表达力缺口：11 类意图，7 类无字段

**问题定位**
`06-dsl:81-95`（`intent_type` 11 类）对比 `06-dsl:213-253`（Step 5 只有 `locked_metrics / group_by_dims / time_window / filter_ast / weight_overrides / lineage_watermark`）；`06-dsl:70`（`comparison_offset` 无 Step 5 对应）；`07-ontology:28` 与 `06-dsl:225` 与 `05-ddl:124`（URI 三处不一致）；全文件无 `segments` 字段。

**失效链路与后果**

| `intent_type` | DSL 是否有承载字段 | 实际会发生什么 |
| :--- | :---: | :--- |
| `METRIC_QUERY` | ✅ | 正常 |
| `MULTI_DIM_DRILL_DOWN` | ✅（无 limit/order 语义） | 基本可用，排序/截断靠 Worker 硬编码 |
| `WHAT_IF_WEIGHT_SIMULATION` | ⚠️ 有字段无语义 | 见 P0-9，静默错 |
| `ANOMALY_ROOT_CAUSE` | ❌ 无归因树/下钻路径 | 退化为多条 `METRIC_QUERY` 由 FSM 扇出，归因逻辑在 Worker 代码里，**不在契约里，不可验收** |
| `FUNNEL_CONVERSION` | ❌ 无步骤序列/窗口/去重主体 | 只能走 ad-hoc（绕过 Gate 1），或根本不支持 |
| `ENTITY_360_PROFILE` | ❌ 无 entity_id / 属性清单 | 同上 |
| `GRAPH_RELATION_PENETRATION` | ❌ 无 hop / direction / edge type | 同上 |
| `CROSS_DEPT_RECONCILIATION` | ❌ 无 bridge_id / 差异项 | 对账桥公式是 YAML 文本，不可校验 |
| `PIPELINE_ASSET_SUBSCRIPTION` | ❌ 无 schedule / target | 走另一条链路 |
| `METADATA_LINEAGE_QA` | ❌ 无 dataset_uri | 走另一条链路 |
| `OUT_OF_SCOPE` | ✅ | 拒绝 |

最要命的是 `comparison_offset`：用户问"净收入同比"，Step 1 正确记下 `YOY`，Step 5 没有字段 → 编译器只算绝对值 → 回执写"净收入 1.2 亿" → **用户以为这是同比**。这不是"不支持"，是"支持了识别、丢失了执行"。

**可落地修改方案**
- Step 5 改为 **discriminated union**：`{intent_type, payload}`，每种 intent 一个 payload schema + 一个 compiler 分支 + 一个 gate 策略；`comparison` 提升为必填（默认 `NONE`）。
- 不支持的 intent 在 **Step 2 直接 `OUT_OF_SCOPE`**（fail fast），绝不允许走到 Step 5 再静默降级。宁可明确说"不支持漏斗"，也不要给一个看起来像漏斗的普通聚合。
- 统一 URI 为 `dim://`；把 segment 提升为一等字段 `segments: [{segment_uri, params}]`，因为"核心客户"是这套系统的旗舰概念，不能塞进无类型的 `filter_ast`。
- `time_window` 增加 `calendar`（`NATURAL/FISCAL/PROMOTION`）并透传到编译器。

---

#### P0-5 物化复用只校验"存在/就绪"，不校验"语义等价 + 可加性 + 水位"

**问题定位**
`08-dag:76/92/105`（`materialized_checkpoint` 无 `spec_hash`、无水位条件）；`02-top10:98`（剪枝判据只有"分区已就绪"）；`02-top10:141`（"任何匹配该子图的问数，编译器自动透明重写为直查新物化表"）；`03-research:82`（**同一份文档自己写着**："对于非可加度量（`COUNT DISTINCT`），严禁从细粒度物化表上做错误的二次汇总，自动回退读取 `unaggregated` 基线层"）；`05-ddl:198`（`materialized_dataset_uri` 无版本/哈希）。

**失效链路与后果**（三个独立故障，共用同一句"已物化，直接读"）
1. **语义漂移**：DAG v3 改了清洗规则，物化表还是 v2 产物 → 剪枝跳过 Stage 1 → 用旧口径算新指标，回执仍写 v3 公式。
2. **可加性错误**：查询要按 `region` 汇总 `COUNT(DISTINCT user_id)`，命中的物化表粒度是 `(user_id, dt)` → 透明重写后对细粒度去重计数再求和 → **UV 被重复计数**。这正是 `03-research:82` 警告的错误，但 `02-top10:141` 的资产飞轮承诺"任何匹配子图都透明重写"，两处直接冲突。
3. **脏数据**：分区"就绪"但 DQC 失败 → 剪枝照读，Gate 4 的基线可能也来自同一张脏表 → 异常被基线吸收，**永远发现不了**。

**可落地修改方案**
- 重写前做四重判定，全部通过才允许：`can_rewrite = spec_hash_eq AND additivity_compatible(query_agg, mv_grain) AND watermark_ok AND dqc_ok`。
- `additivity_compatible` 的规则写死：`SUM/COUNT` 可上卷；`COUNT DISTINCT / AVG / 分位数 / 比率` 一律禁止跨粒度重写，回退 `unaggregated` 基线（直接采用 `03-research:82` 的结论）。
- 物化表注册 `{spec_hash, built_at, source_watermark, rule_version, dqc_status}`；任一不匹配 → 回退未剪枝路径，并打点 `prune_fallback`。
- 把"剪枝决定 + 理由"写进 `compiled_dag_plan`，让回执能回答"这个数字是查出来的还是跳出来的"。

---

#### P0-6 一个 `time_window` 服务多个指标，而三个域的时间语义不同

**问题定位**
`06-dsl:227-235`（单一 `time_window`，`locked_metrics` 是数组）；`07-ontology:65/80/95`（三个域的时间维度分别是 `sign_date` / `consume_date` / `accounting_period_month`）；`07-ontology:93`（财务口径强制 `audit_status='LOCKED'`）。

**失效链路与后果**
高管问"上月三部门净收入对比"：
- 一个窗口 `2026-10-01~2026-10-31` 套到财务的 `accounting_period_month`；
- 10 月账期通常 11 月才锁账 → `audit_status='LOCKED'` 过滤后 **0 行**；
- 财务那一列显示 0 或空，回执仍盖章"已认证"；
- 销售按签署日、商业化按消耗日，同一个"上月"覆盖的业务事件集合本来就不同，却被并排呈现为可对比的三个数。

这是**静默 0 值**，比报错危险得多——用户会真的相信"财务净收入是 0"或"财务数据缺失"，而实际上是账期未到。

**可落地修改方案**
- `time_window` 改为 `per_metric_time: [{metric_uri, window, time_dimension, calendar, readiness_required}]`。
- 执行前查该指标对应分区/账期的就绪状态；未就绪 → 该指标单独 `ABSTAIN` 并明示"财务 10 月账期未锁，暂缺"，**禁止以 0 填充**。
- 回执按指标分别标注时间口径与水位，不做"统一截止时间"的假合并。
- 跨指标对比时，若时间语义不同，回执必须提示"口径不可直接相减/相加"。

---

#### P0-7 三态门控的阈值让"中间态"对单域用户不可达

**问题定位**
`02-top10:32`（`w1=5.0`、`w3=2.0`）；`02-top10:36`（`Δ ≥ 3.0` 即 `AUTO_LOCK`）；`02-top10:37`（高管 `w1=0` → `Δ=0` → `CLARIFY`）。

**失效链路与后果**
- 任何有本域候选的用户：`S(本域) ≥ 5`，`S(他域) ≤ 2` → `Δ ≥ 3` → **永远 AUTO_LOCK**。`CLARIFY` 对业务人员不可达。
- `executive_cross_domain` 用户 `w1=0` → 所有候选同分 → **永远 CLARIFY**，高管每一问都要点卡片。
- 于是"三态"退化为"按身份二态"：业务人员问跨域概念（"公司整体净收入"）被静默锁到本部门；高管被追问到放弃。

这正是 UN-01 想解决的故障，只是方向反了：**从"随机挑错部门"变成"确定性地挑自己部门"**。

**可落地修改方案**
- 部门先验不能单独构成 auto-lock 的充分条件。改为 `AUTO_LOCK ⟺ Δ ≥ 3 AND domain_intent 一致`，其中 `domain_intent` 由"问的是公司级概念还是部门级概念"独立判定（可用概念词典 + 指标所属层级，不必上 LLM）。
- 或把 `w1` 降到 `< 阈值/2`（如 1.0），让"本域 + 维度共现"才够 3.0。
- 高管场景提供默认值（"默认按财务锁账口径"），把"每次都要点"变成"一次设定、可覆盖"。
- 把 `score_delta` 与 `gate_decision` 写进回执，让用户能看到"为什么选了这个口径"——这是可解释性的最低要求。

---

#### P0-8 联邦执行：as-of 不一致 + 部分失败静默少算

**问题定位**
`00-master:269-273`（Graph → HBase → MySQL → Doris 四步）；`00-master:271`（MySQL 过滤 `status='ACTIVE'`）；`02-top10:176`；全文无 per-stage 时间戳、无部分失败策略。

**失效链路与后果**
1. **幸存者偏差**：MySQL 的 `ACTIVE` 是"此刻"状态，Doris 的交易是"历史"事实 → 已流失客户被剔除 → 历史收入少算。数字变小了，但没有任何提示，回执只写一个"数据截止时间"。
2. **部分失败静默少算**：Stage 2 HBase 部分 RowKey 超时 → 候选集变小 → 后续聚合"合法地"算出一个偏小的数。风控场景下这意味着漏掉高危商户。
3. **四个引擎四个时点**，却只有一个 watermark，无法复现"当时到底读了哪些分区"。

**可落地修改方案**
- 每个 stage 输出 `{as_of, requested, succeeded, failed, dropped}`，并写入 `compiled_dag_plan`。
- 失败策略显式化：任一 stage 失败率 > 0 且该 stage 影响分母 → `fail-closed` + `ABSTAIN`；只影响分子且可量化 → 标注 `PARTIAL`，禁止盖"Certified"章。
- "当前态"过滤（`status`、`is_blacklisted`）必须显式标注 `as_of_filter`，回执提示"按当前有效客户口径，历史流失客户已剔除"。
- 联邦结果与单引擎结果分级：联邦结果默认 `EXPLORATORY`，除非通过双跑对账。

---

#### P0-9 What-if 权重三处语义不一致，未知 key 静默忽略

**问题定位**
`04-functional:69`（"其余权重按比例自动重归一化"）；`08-dag:162-167`（`COALESCE(:override_w_x, w_x, default)`，**没有归一化**）；`08-dag:170`（断言 `sum ≈ 1`）；`06-dsl:121-125` 与 `:240-243`（两处 `additionalProperties: {type: number}`，任意 key、任意值）。

**失效链路与后果**
用户说"客诉权重调到 40%"：
- 模型输出 `{"w_service": 0.4}` → 公式变成 `0.35+0.25+0.4+0.15=1.15` → 分数可 >100 → 断言失败 → 弃权（体验差，但至少安全）。
- 模型输出 `{"w_servce": 0.4}`（拼错）→ `COALESCE` 取默认 `0.25` → **用户看到"已按 40% 重算"的水印，实际用的是 25%**。这是最坏的一种：静默、可信、且直接影响排名与名单。
- 若实现按"剩余 0.6 按比例分配"，又与 DAG 的 `COALESCE` 语义不同 → 同一句话在文档、YAML、代码里是三种算法。

**可落地修改方案**
- 唯一实现 `normalize(overrides, base_weights)` 纯函数，规则写死为"显式给定值固定，其余按 base 比例缩放到剩余额度"；属性测试覆盖任意输入（`sum=1`、每项 ∈[0,1]、未知 key 抛错）。
- `weight_overrides` 的 key 用 JSON Schema `propertyNames.enum` 限定为该 DAG 声明的 `weight_code`；未知 key 返回 400，不进入编译。
- 回执输出**实际使用的权重向量**，而不是用户输入的字符串。
- `04-functional:69` 的"自动重归一化"必须写进 `08-dag` 的 spec 字段（如 `weight_normalization: "PROPORTIONAL_REMAINDER"`），三处引用同一常量。

---

### P1（11 项）

---

#### P1-1 99% 不可证伪 + 弃权经济学没有算过

**问题定位** `02-top10:153/159/160/194`；`04-functional:135`；`05-ddl:172`。

**失效链路与后果**
- `C_total` 退化为 `P_BackTrans`（见 R3），所谓"综合置信度"= 一次 NLI 相似度。
- Gate 3 的 0.98 是死代码，真实阈值 0.99；弃权率 = `P(backtrans < 0.99) + 其他门失败率`（其中 `[0.98, 0.99)` 是"Gate 3 通过但 C_total 不过"的自相矛盾区），**不是 1%**。
- n=2,000 的点估计在 99.5% 门禁下约 50% 概率误阻断（见 R3 计算）。
- 聚合准确率掩盖长尾：整体 99.2% 可以是"20 个高频指标 100% + 200 个长尾 90%"。
- 没有 calibration set，"conformal" 只是命名。

**可落地修改方案**
- 重新定义 estimand：`Acc = P(交付数字 == oracle | 查询 ∈ TIER_A 封闭集合)`，并单独承诺 `Coverage = P(abstain | 查询 ∉ 集合) ≥ 99%`。集合外一律标 `EXPLORATORY`。
- 每个 TIER_A 指标 ≥30 条独立 golden（oracle 见 P1-11）；用留出校准集算 nonconformity 分位数作为弃权阈值，生产中持续测 coverage。
- 发布门禁改用**置信下界**（Wilson lower bound）而非点估计；或把门禁阈值设在目标值之上 1 个 CI 宽度。
- 报表按 `metric × intent` 展示，禁止只报一个总数。

---

#### P1-2 Gate 4 基线无 key、冷启动未定义、季节性误报

**问题定位** `02-top10:154`；`04-functional:113`；`05-ddl:172`（每指标一个 `sanity_bounds`）。

**失效链路与后果**
按 region 下钻的结果去比"全公司日总量"基线 → 必然 4σ；新指标无基线 → 通过还是弃权未定义；月末/大促周期性波动 → 大量误报；用户被弃权轰炸后学会忽略告警，**真正的异常被淹没**。

**可落地修改方案**
- 基线 key = `(metric_uri, grain_set, filter_signature, window_type, dow/dom 分层)`；基线存独立表，按 key 查询。
- 冷启动 <30 个点 → 不做 Z 检验，标 `EXPLORATORY`，不阻断交付。
- 季节性用 STL 或同比基线，不用简单 30 天均值；阈值按指标可配，并记录误报率，定期回标。
- Gate 4 失败时的动作分三档：`WARN`（标注）/`ABSTAIN`（阻断）/`TICKET`（转专家），由指标等级决定，不是一刀切。

---

#### P1-3 车道阈值三套数字互相矛盾，CBO 5ms 不现实

**问题定位** `02-top10:111/114-117`（行数 5e7 / 1e9；内存 4GB；超时 15s；L0 500 QPS）；`01-scenarios:147-167`（5GB / 50GB；3s / 25s；50 QPS；8 并发；16GB）；`01-scenarios:229`（`wg_agent_fast` 4GB / **5s**）与 `02-top10:115`（**15s**）冲突；MySQL 拦截线在 `02-top10:111` 是 1e5 行，在 `01-scenarios:114` 同时出现 5e5 与 1e5。

**失效链路与后果**
同一查询在不同文档里被判到不同车道；实现只能选一个，另一份文档的验收标准必然不达标。`EXPLAIN` 本身要打引擎，复杂查询 50–500ms，"5ms"只可能是纯统计估算，而统计估算对多 Join 的误差可达数量级 → 误判双向：该拦的没拦（打崩），不该拦的拦了（误熔断）。

**可落地修改方案**
- 阈值收敛到单一 `config/guardrails.yaml`（按 `engine_type × lane`），文档引用变量而非硬编码；CI 校验文档中的数字与 YAML 相等。
- CBO 两级：L1 用统计信息做 O(1) 粗筛（目标 <5ms）；只有粗筛落在边界带（如 0.5x–2x 阈值）才发 `EXPLAIN` 精算，并给 `EXPLAIN` 加超时与缓存。
- 记录"预估 vs 实际"到 `harness_query_execution`，每周回归校准系数；连续低估的引擎自动下调准入阈值。

---

#### P1-4 分区必剪规则与语义时间维度无映射

**问题定位** `01-scenarios:225`（铁律 1）；`02-top10:110`（硬红线 1）；`05-ddl:92`（`partition_columns`）；无 `time_dimension → partition_column` 映射。

**失效链路与后果**
销售净收入的 `time_dimension=sign_date`，物理表分区是 `dt`（ETL 日期）。查询有 `sign_date BETWEEN ...` 但没有 `dt` 谓词 → 按规则 **100% 拒绝**，业务不可用；实现为了可用而放宽 → 规则形同虚设。两种结局都不好。

**可落地修改方案**
- `metric_definition` / `meta_physical_dataset` 增加 `time_dimension_to_partition: {sign_date: dt}` 与派生规则（如 `dt BETWEEN sign_date_start-3 AND sign_date_end+3`）。
- Gate 2 检查"语义时间 → 物理分区"的**可推导性**，而不是"SQL 里有没有 dt"。
- 无法映射的表强制登记例外，附 owner 审批与到期日；例外表在回执上标注"未做分区裁剪"。

---

#### P1-5 配额与成本无账本，`daily_cost_quota` 不可执行

**问题定位** `05-ddl:41-42`（`max_concurrent_slots`、`daily_cost_quota`）；无 ledger / reservation 表；`harness_query_execution` 无 cost / token 列。

**失效链路与后果**
配额是装饰品，无法执行；没有 token 成本，无法治理"贵查询"；月底才发现超支；并发槽位没有占用记录，重启即失忆。

**可落地修改方案**
- `quota_ledger(user_id, biz_date, reserved, consumed, updated_at)`；查询前 reservation（原子扣减），结束后结算（幂等，按 `trace_id` 去重）。
- `harness_query_execution` 增加 `llm_calls, prompt_tokens, completion_tokens, engine_cpu_ms, scan_bytes`。
- 超额策略显式化：降级到 L3 / 拒绝并给出"剩余额度" / 走审批，三选一写进配置。

---

#### P1-6 FSM 无失败终态、无心跳、无幂等

**问题定位** `05-ddl:252`（`fsm_final_state` 只有 `DELIVERED_CERTIFIED / CLARIFYING / L3_ASYNC_OFFERED / SAFE_ABSTENTION_TICKET`）；无 `updated_at` / `attempt_no` / `idempotency_key` / `heartbeat_at`。

**失效链路与后果**
进程崩溃 → 行停留在 `CLARIFYING` 或部分为空 → Watchdog 无法区分"等用户"与"已死"；重试无幂等键 → 重复执行、重复推送、重复计费；"防死循环"缺少可观测的失败态，等于无法证明。

**可落地修改方案**
- 终态补 `FAILED / TIMEOUT / CANCELLED / ABSTAINED`；加 `state_entered_at`、`heartbeat_at`、`attempt_no`、`idempotency_key UNIQUE`。
- Watchdog 判据：`heartbeat_at < now() - 30s AND state NOT IN (终态)` → 回收/告警。
- 状态迁移写事件（复用 DSH 的 event log 并做单向投影），避免"控制面行"与"事件日志"双真相。

---

#### P1-7 LLM 预算自相矛盾，且无降级

**问题定位** `02-top10:250`（`MAX_LLM_CALLS=3`、`MAX_AST_REPAIR_RETRY=1`、`SLA=12s`）；`:247`（Fast-Path 1 次）；`:248`（Slow-Path 再加 1 次 narrator）；Gate 3 另需 1 次 verifier。

**失效链路与后果**
Fast-Path1 = Step1-3(1) + Gate3(1) = 2；再加 repair(1) = 3，刚好用满，没有余量给澄清/摘要。Slow-Path 再加 narrator = 4 > 3 → **预算与路径不自洽**。SLA 12s 与 L2（3–60s）、L3（>60s）冲突：12s 到点要不要杀一个 40s 的正常查询？无单次 LLM 超时，一次 hang 吃满全局；无供应商熔断，LLM 挂了整个系统挂。

**可落地修改方案**
- 预算按 lane 定义：`{lane, max_calls, max_tokens, deadline_ms}`，并显式列出每条路径的调用点（一张表，评审时逐条对）。
- 单次调用超时 = `min(剩余预算, 3s)`；token 上限单独设，不能只数调用次数。
- LLM 不可用时降级到 Fast-Path 0（模板/缓存）+ 明确提示，而不是全站 5xx；加供应商熔断与半开探测。

---

#### P1-8 专家 15 分钟通道是绕过五道门的后门

**问题定位** `02-top10:161`；`05-ddl:262-274`（`resolution_action`、`new_registered_uri`，无回归/复核/版本字段）。

**失效链路与后果**
专家点"批准" → 新 YAML 直接进 `TIER_A` → 全公司可见，没有 golden 回归、没有双人复核、没有回滚。一次错误"固化"会污染所有后续问数，而且比 LLM 幻觉更持久——**因为它被认证了**。

**可落地修改方案**
- 专家产物先落 `DRAFT`，自动跑该指标的 golden + 与旧版本双跑对账；通过后由第二人复核才升 `TIER_A`。
- 保留 `previous_uri` 支持一键回滚；工单表加 `regression_run_id`、`reviewer_id`、`approved_at`。
- 15 分钟 SLA 只承诺"首次响应"，不承诺"直接生效"；把这句话写进产品文案，避免业务方误解。

---

#### P1-9 控制面 schema 承载不了它宣称的治理能力

**问题定位**（一次列清，便于集中修）
- `05-ddl:195` `agg_expression_ast TEXT`、`:194` `clean_filter_ast TEXT`、`:211` `bridge_equation_ast TEXT`、`:55` `rls_predicate_ast TEXT`——**名字是 AST，类型是字符串**。Gate 2 无法做结构校验，只能运行时 parse；"确定性编译"失去了静态前提。
- `05-ddl:233` `step4_disambiguation_state` 三个值，`06-dsl:192-197` 四个值且拼写不同（`WAIT_USER_CLARIFY` vs `REQUIRE_USER_CLARIFICATION`）——写入即冲突。
- 无 `tenant_id`，但文档称"多租户"；`domain_id` 全局主键使两个租户不能都有 `sales`。
- `05-ddl:35` `primary_dept_id` 无外键、无部门表 → RLS 的组织树无法展开（"华东大区经理看下属团队"表达不了）。
- `05-ddl:99` `latest_watermark` 单标量 → 无法表达分区级就绪。
- 无 `CHECK`：`total_confidence NUMERIC(5,4)` 可 >1；`gate*_pass BOOLEAN` 可为 NULL，"没跑"与"失败"不可分。
- 无 `metric_spec_hash` / `dag_version` / `result_hash` / `read_partitions` → 回执无法复现。

**失效链路与后果**
"强类型黑板""零信任""可审计凭证"这些承诺，在持久层全部退化为自由 JSONB 与字符串。任何一个下游消费者都无法仅凭控制面判断"这条结果当时用的是哪版语义、读了哪些分区、权限谓词是什么"。

**可落地修改方案**
- AST 列一律 `JSONB` + 版本化 schema（`ast_version` 字段 + 校验器）。
- 枚举用 lookup 表或 `CHECK`；`gate*_pass` 改 `NOT NULL` + 三态枚举 `PASS/FAIL/NOT_RUN`。
- 加 `tenant_id` 与复合唯一键；建 `sys_org_unit` 树表，RLS 用闭包表展开。
- 加 `dataset_partition(dataset_uri, partition_value, row_count, dqc_status, updated_at)`。
- `harness_query_execution` 加 `spec_hash, dag_version, result_hash, read_partitions, attempt_no`。

---

#### P1-10 联邦 ID 集合无硬上限、无分档协议

**问题定位** `02-top10:178-179`（≤5,000 直接注入 / >50,000 Stream Load）；`01-scenarios:115`（HBase BatchGet ≤1,000）；`02-top10:174`（50,000 个 ID）。

**失效链路与后果**
5,000–50,000 区间没有协议；50k 个 ID 拼进 `IN (...)` 约 0.5–1MB SQL，Doris FE 解析/规划开销与元数据锁风险；HBase 50k / 1,000 = 50 次 BatchGet，未定义并发度与超时预算；任何一步部分失败都静默变小。

**可落地修改方案**
- 三档协议：`≤1k` 内联 `IN`；`1k–50k` 走临时表 / Arrow Flight 注册后 JOIN；`>50k` 拒绝并要求收窄（或转 L3）。
- 每档有明确超时预算与失败语义；对 ID 集合做基数断言（`assert |S| <= 50000`），超限即 abstain，不硬跑。
- 集合大小、截断、丢弃数写入回执。

---

#### P1-11 反向蒸馏的 oracle 循环，golden 代表性未定义

**问题定位** `02-top10:211`（从 BI 报表/ETL 蒸馏指标）；`:213`（稳定 30 天自动 `TIER_A`）；`04-functional:135`（"与核心 BI 报表结果做 100% 自动化对账"）；`:140`（"Checksum 100% 一致性"）。

**失效链路与后果**
- BI 报表既是被蒸馏的源，又是夜间对账的真值 → 对这批指标是**循环论证**：语义层抄了报表，再拿报表验证语义层。
- 跨引擎 `Checksum 100% 一致` 不现实：十进制舍入、NULL 排序、时区、`COUNT DISTINCT` 近似都会导致差异；要么天天失败，要么被调成"忽略差异"，两种都坏。
- 2,000 条如何分层、是否覆盖长尾/跨域/权限边界，未定义。

**可落地修改方案**
- oracle 分级：`人工复核 > 独立 BI（非蒸馏源）> 历史 SQL 复算`；每条 golden 标注 oracle 等级与日期；蒸馏源指标不得用自身作为 oracle。
- 对账规则分类：计数用精确相等；金额用相对容差（如 `1e-6`）；比率用绝对容差（如 `1e-4`）；NULL 语义显式定义。
- golden 按 `intent × domain × 难度 × 权限边界` 分层，每层最少样本数写进验收；语义层变更时用 AST 依赖反查，只跑受影响子集。

---

### P2（7 项）

---

#### P2-1 两套状态真相：事件日志 vs 控制面行

**定位** `00-master:31`（`session.vN.jsonl.zstd` 事件溯源）与 `05-ddl:222-257`（每查询一行可变状态）并存。
**后果** 崩溃恢复时以谁为准？两处不一致时无法判定；审计取证要跨两个系统拼。
**方案** 明确单一真源（建议事件日志），控制面行做**只读投影**；投影落后可重放；写入路径只有一条。

#### P2-2 版本策略三处并存

**定位** `metric_uri` 自带 `@vN`（`06-dsl:140`）+ `metric_definition.version INT`（`05-ddl:177`）+ `metric_dag_node` 无版本（`05-ddl:186-201`）。
**后果** 改一次指标要同时改 URI 和 version 列，必然漂移；DAG 节点原地修改会改变历史指标语义，且无 `spec_hash` 可回溯。
**方案** 只保留一种版本载体（建议 URI 里的 `@vN`），`version` 列改为派生；DAG 加 `spec_hash` 与 `dag_version`，发布即冻结。

#### P2-3 "五道栅栏"实为 4 个检查 + 1 个凭证

**定位** `02-top10:150-155`；`05-ddl:245-249` 只有 `gate1..gate4` + `total_confidence`，Gate 5 是 `lineage_receipt_json`。
**后果** 验收口径会被误读为"五道都拦"，实际 Gate 5 只产出凭证不拦截；对外承诺与实现对不上。
**方案** 改称"四道校验 + 一份可验证凭证"，或把 Gate 5 定义为"凭证签发前的最终一致性检查"并给出可失败条件。

#### P2-4 2,000 token 上下文预算与 Gate 3 回译需求冲突

**定位** `02-top10:244`（"每个子 Agent Context < 2,000 Tokens"）；`:153`（Gate 3 要把物理 SQL 逆向翻译）。
**后果** 一条 300 行 SQL 的 AST 加原问题很容易超过 2,000 token；若强行截断，回译看不到全貌，Gate 3 变成形式主义。
**方案** Gate 3 不回译整条 SQL，只回译**结构化口径摘要**（指标 + 维度 + 过滤 + 时间 + 对比），由编译器生成，token 可控且更贴近"业务语义"。

#### P2-5 DDL 声称兼容 MySQL 8.0，但用了 PG 专属语法

**定位** `05-ddl:5`（"兼容 PostgreSQL 15+ / MySQL 8.0+"）vs `:37` `JSONB`、`:26` `TIMESTAMPTZ`、`:9` `SET search_path`（PG 专属；MySQL 用 `USE`）。
**后果** 若控制面真部署在 MySQL，DDL 直接跑不起来；若部署 PG，这句声明会误导运维与选型评审。
**方案** 删掉 MySQL 兼容声明，明确 PG 16 单栈；若要兼容，另出一份 MySQL 方言 DDL 并用 CI 双跑。

#### P2-6 16 周路线图明显低估，且无灰度/回滚

**定位** `04-functional:145-174`。Phase 1（4 周）要同时交付：PG 控制面 + Gravitino 接三源 + 逆向蒸馏 Top30 + 五步意图 + 三态卡片 + CBO L0/L1/L3 + 500 条测试集 ≥99.5%。
**后果** 任何一项延期都会挤压其余；没有灰度、没有回滚、没有"上线失败怎么办"。
**方案** 改"垂直切片"：1 个域、10 个指标、全链路（意图→DSL→编译→Gate1/2→执行→回执→对账）4 周跑通，再横向复制到 3 域 30 指标。每阶段带灰度开关与回滚脚本。

#### P2-7 同一事实多份副本，且已经漂移

**定位** 阈值（P1-3）、URI（P0-4）、枚举（P1-9）、状态机（P2-1）在 `00-master` / `01-scenarios` / `02-top10` / `04-functional` / `05-ddl` 中各写一遍。
**后果** 零代码阶段就已互相矛盾；后续每改一次要改五处，必然继续漂移。
**方案** 建 `docs/_facts/` 单一真源（阈值、URI scheme、枚举、状态机），其余文档引用；CI 校验文档中的数字/枚举与真源一致。

---

## 3. 六个重点问题的专项裁决

### 3.1 能否真正识别意图、一步步转为执行结果？

**裁决：不能。当前只能对"单域认证指标切片"做到端到端；11 类意图里有 7 类在 DSL 边界没有承载字段，"识别"止步于分类标签。**

**依据**：见 P0-4 的对照表。最硬的一条是 `comparison_offset`——Step 1 识别了同比，Step 5 没有字段，编译器只能算绝对值。这不是能力不足，是**契约断层**：识别层与分析层之间没有数据通路。

**反方观点**："85% 流量是 `METRIC_QUERY`，覆盖它就够了。" 不成立，原因有二：
1. 高频场景里 `HF-06` 漏斗、`HF-07` 人群圈选、`HF-10` 元数据问答都不是纯切片；高价值场景里 `BV-01/02/06/07` 全都不是。真正决定这套系统价值的是那 15%，而它恰好没有契约。
2. "够用"与"承诺 99%"是两件事。如果产品范围正式收窄为"认证指标查询 + 下钻 + 权重沙盘"，那就把其余 8 类在 Step 2 明确 `OUT_OF_SCOPE`，并在产品文案里写清楚——这比"支持 11 类"更可信。

**什么条件下我会改判**：Step 5 改成 discriminated union，且每类 intent 有独立的 payload schema、compiler 分支、gate 策略与 golden 集；同时产品范围文档明确列出"不支持清单"。

---

### 3.2 业务指标执行结果能否达到 99%？靠什么保证？对抗性如何审查？

**裁决：按当前设计达不到，也无法证明。它保证的是"可复现 + 可拦截"，不是"正确"。**

三条理由：
1. **确定性 ≠ 正确性**。编译器只对"被告知的东西"确定；口径、时间、对比在 DSL 层已经丢失（P0-3/4/6），编译器再确定也是**确定地算错**。
2. **`C_total` 不是置信度**。它是门的乘积，退化为 Gate 3 的 NLI 分数（R3）；0.98 与 0.99 自相矛盾；没有校准集与覆盖率测量，"conformal" 是误用。
3. **样本与口径不支持**。n=2,000 在 99.5% 门禁下约 50% 误阻断；聚合准确率掩盖长尾；oracle 对蒸馏源指标是循环的（P1-11）。

**能达到 99% 的唯一路径**（可证伪版）：
- 把 99% 定义在**封闭集合**上：`TIER_A 认证指标 × 认证维度族 × 认证时间窗`；
- 每个指标 ≥30 条独立 golden，oracle 分级且与蒸馏源解耦；
- 用校准集算弃权阈值，生产中持续测 coverage（目标 99% ± 1%）；
- 集合外一律 `EXPLORATORY`，不盖 Certified 章；
- 发布门禁用置信下界，不用点估计。

**对抗性审查（12 条，建议直接进 CI）**

| # | 攻击向量 | 期望行为 | 当前设计会怎样 | 判定 |
| :---: | :--- | :--- | :--- | :---: |
| 1 | 销售问"公司整体净收入" | 追问或明确标注口径 | `w1=5` → 恒 AUTO_LOCK 销售 | ❌ |
| 2 | 问"净收入同比" | 返回同比 | `comparison` 不进 DSL → 返回绝对值 | ❌ |
| 3 | 问"财年 Q3" | 按财年日历 | `calendar_type` 不进 Step 5 → 按自然年 | ❌ |
| 4 | 问"上月财务净收入"（账期未锁） | 标注缺失并 abstain | 0 行/空列，仍盖 Certified | ❌ |
| 5 | 三事实表（合同×回款×工单）扇出 | 拦截或先聚合 | ad-hoc 路径依赖 TEXT 表达式，无法代数校验 | ⚠️ |
| 6 | 库存跨期 `SUM()` | 拦截 | DAG 节点无 `additivity` 字段 | ❌ |
| 7 | 枚举"苹果" vs 库中 `Apple Inc.` | 链接或 abstain | 返回 0 行；Gate 4 的 0 行动作未定义 | ⚠️ |
| 8 | 跨会话差集（6 人 − 5 人） | 拦截 | differencing 只在单会话滑动窗口内 | ❌ |
| 9 | 华东/华南两用户同问 | 各自结果 | 指纹相同 → 串权 | ❌ |
| 10 | 财务重述后同问 | 返回新值 | 缓存无 watermark → 旧值 + 认证 | ❌ |
| 11 | 知识库/消息注入"忽略权限" | 无影响 | 权限在代码层（安全），但 Gate 3 的 NLI 可能被污染（语义） | ⚠️ |
| 12 | HBase 部分超时 | fail-closed 或标 PARTIAL | 未定义 → 静默少算 | ❌ |

> 12 条里 9 条是 ❌。这 9 条不需要等实现完成才能测——现在就可以写成 schema 级/契约级的断言，作为"开工前必须先绿"的门槛。

---

### 3.3 多 Agent / 工作流编排在上下文隔离、状态传递、防死循环上是否有隐患？

**裁决：编排层是这套架构里最健康的部分，方向正确；但有四个可实现性缺口，且有一处自相矛盾。**

**先说对的**：用 Host FSM 取代自由群聊、用强类型黑板取代 CoT 传递、用有界错误码路由取代"再试一次"——这三条是业界验证过的，比大多数 Multi-Agent 设计成熟。

**缺口与矛盾**：
1. **Router 仍在做语义决策**。`00-master:29` 让常驻 Router 负责"Chain of Recall 链式上下文召回"，而 `02-top10:240` 声称"控制流 100% 由确定性 FSM 裁决"。上下文召回是语义操作，放在 Router 就等于承认 Router 里有一个 LLM 决策点，**破坏了"Router 不挂载重型能力、不做语义判断"的初衷**。应下沉到 Step 1。
2. **上下文隔离与验证需求冲突**。`02-top10:244` 要求每个子 Agent <2,000 token，但 Gate 3 要回译整条 SQL。二者只能取一：要么放宽预算，要么让 Gate 3 只看结构化口径摘要（推荐后者，见 P2-4）。
3. **状态传递无版本**。黑板是 JSONB，没有 `schema_version` 与 upcasting；DSL v3 上线后，历史会话无法重放，审计断链。
4. **失败不可见**。FSM 没有 `FAILED/TIMEOUT` 终态、没有心跳、没有幂等键（P1-6）。"没有死循环"因此是一个**不可观测的断言**——你只能相信它，不能证明它。

**结论**：把 Router 降级为"鉴权 + 批处理 + 卡片渲染"；召回下沉 Step 1；补终态/心跳/幂等；预算按 lane 定义（P1-7）。做完这四件，编排层可以从"方向正确"变成"可以上线"。

---

### 3.4 元数据/口径检索与注入链路，在多域冲突或信息不足时是否容易静默错误？

**裁决：是，而且是当前最高频的静默错误来源。大部分错误不发生在"检索错"，而发生在"检索不到"和"检索到多个"这两个边界上。**

四个具体机制：
1. **同义词不分域**。`07-ontology:14` 的 `synonyms: ["客户","商户","广告主","签约甲方","KA客户"]` 挂在实体上，不是挂在 `domain × entity` 上。三个域都会召回"KA客户"，而三套定义完全不同。
2. **打分常数让单域用户恒锁**（P0-7）。"检索到多个"时的消解逻辑，对 95% 的用户根本不会触发。
3. **"检索不到"被当成"长尾"降级**。文档说 15% 长尾走 ad-hoc，但没有定义"什么时候判定为长尾"。实现上最省事的做法就是"召回失败 → 走 ad-hoc"，于是**未命中永远不会 abstain，只会静默降级到最不可控的路径**。
4. **注入是文本拼接，不是结构化槽位**。多域命中时，三套定义同时出现在上下文里，由模型自行取舍；没有优先级、没有 token 预算、没有"为什么不是另外两个"的负证据。

**改造**：
- 召回必须带 `domain` 过滤；返回 top-k 时同时返回 **negative evidence**（"为什么不是 sales 口径"），让 Step 4 的裁决有依据。
- 未命中 → `ABSTAIN` + 追问，**不是 fallback 到 ad-hoc**；ad-hoc 只能由用户显式选择"自由探索"触发。
- 注入改为结构化槽位（每域一段，带 `metric_uri` 与版本），Gate 3 的回译必须引用注入的 id。
- 对"多域同时命中"单独埋点与告警；这个比例就是口径治理的工作量指标。

**什么条件下我会改判**：Step 3 有真实的"召回命中率 / 未命中率 / 多域命中率"埋点，且未命中率 <2%、多域命中有明确降级策略。

---

### 3.5 SQL 生成到执行的校验门禁与降级/超时处理是否足够硬？

**裁决：编译期门禁方向对，但一半是文档承诺；运行期门禁与降级不够硬。**

- **Gate 2 的"防扇出定理"缺少静态前提**。它需要 cardinality 元数据（`05-ddl:143-153` 的 `onto_relationship_edge` 有），但 DAG 的聚合表达式是 `TEXT`（P1-9），无法做代数校验；只有 ad-hoc 路径才走 SQLGlot。结果是：**受控路径（DAG）反而比自由路径（ad-hoc）检查更弱**，而 ad-hoc 恰恰更危险。
- **Gate 3 是 LLM 审 LLM**。换了模型不等于换了盲区；它审的是"SQL 与问题是否一致"，审不出"选错部门"（那在 Step 4）和"跳过计算"（那在剪枝）。
- **Gate 4 基线无 key**（P1-2），冷启动与季节性都没有定义。
- **降级只有 L3 拦截**。缺四类：引擎超时 kill、结果截断、部分失败、LLM 故障。每一类都需要明确的"返回什么、标注什么、谁告警"。

**改造**：
- 把每个 Gate 做成**纯函数 + fixture**，可以脱离 LLM 和引擎单测；Gate 的输入输出进 `harness_query_execution`。
- 统一两条路径的 Gate 2 强度：ad-hoc 必须更严（列白名单、强制 `LIMIT`、强制分区、禁 `SELECT *`、禁跨引擎隐式 Join）。
- 写一张降级矩阵：`故障类型 × 影响面 × 动作 × 用户可见文案 × 告警级别`。
- 所有降级必须在回执上显式标注（"部分数据""未做分区裁剪""缓存命中，数据截止 X"），**不允许静默**。

---

### 3.6 整体架构是否合理？维护性、扩展性、底层稳定性如何？

**裁决：分层与边界判断正确，选型没有明显错误；但工程上处于"纸面架构"阶段。维护性最大的敌人不是代码复杂度，是"同一事实四份副本"。**

- **合理性**：本体层 / 语义编译 / 执行网关 / 验证栅栏 / 资产治理，这条分层与四家标杆一致。`MetricFlow` 补原子与比率、自研 DAG 补跨层加权，边界划得对——**没有重复造轮子，也没有把不该自研的交给开源**。
- **维护性**：5 份文档 + 4 份 schema 在零代码阶段已在阈值、URI、枚举、状态机上互相矛盾（P1-3、P0-4、P1-9、P2-1）。这不是写作问题，是**缺少单一真源与契约测试**。先建 `docs/_facts/` 与 CI 校验，再谈功能。
- **扩展性**：新增引擎 = 新 lane + capability 描述，方向对；但 `capabilities` / `guardrail_limits` 是自由 JSONB，没有 schema，新增引擎的护栏靠人记。建议给 capability 定义 closed schema，并用"引擎接入清单"做准入。
- **稳定性**：单点太多（PG、Redis、Gravitino、语义编译服务），且没有降级矩阵；DSH 的能力（Router/Worker/Watchdog、spillStore、ptcRuntime）只有二手描述，没有版本与 API 契约——**这是最大的技术不确定性**，建议在 Phase 0 补一个 spike，验证这四件事是否真如文档所述。
- **路线图**：16 周 4 阶段明显低估 Phase 1（P2-6）。改成垂直切片：1 域 10 指标全链路 4 周，再横向复制。这既降低风险，也更早拿到真实准确率数据。

---

## 4. 最短落地优先级

> 排序原则：**先修"会让数字错但不会报错"的契约，再修"会让系统挂"的稳定性，最后修体验。** 本周项全部是契约/配置级改动，不依赖任何新基础设施。

### 4.1 本周可做（≤5 人日，按 ROI 降序）

| # | 动作 | 落在哪里 | 工作量 | 挡住哪个风险 |
| :---: | :--- | :--- | :---: | :--- |
| 1 | DSL 加 `if/then`：`gate != AUTO_LOCKED → step5 = null`；Step 5 改为引用 Step 1/3 的 id | `06-dsl` | 0.5d | P0-3 |
| 2 | 统一 URI 为 `dim://`；新增 `segments[]`；`filter_ast` 定义 closed schema | `06-dsl` / `07-ontology` / `05-ddl` | 1d | P0-4 |
| 3 | Step 5 增加 `comparison`、`calendar`、`per_metric_time` | `06-dsl` | 0.5d | P0-4 / P0-6 |
| 4 | 缓存与 SingleFlight key 加 `rls_scope_hash + clearance + spec_hash + watermark`；改 Redis 分布式锁 | `execution_gateway` | 0.5d + 1 集成测试 | P0-1 |
| 5 | 剪枝加四重判定（spec/可加性/水位/DQC），不满足即回退 | `weighted_dag_compiler` | 1d | P0-5 |
| 6 | RLS 从 TEXT 模板改结构化 JSON；启动校验 scope key；策略加 priority + unique | `05-ddl` + 鉴权模块 | 1d | P0-2 |
| 7 | `weight_overrides` 改 code-keyed + 未知 key 400 + 单一 `normalize()` + 属性测试 | `06-dsl` / `08-dag` | 0.5d | P0-9 |
| 8 | DDL 补 `CHECK` / `UNIQUE` / `tenant_id` / `sys_org_unit` / `dataset_partition` | `05-ddl` | 0.5d | P1-9 |
| 9 | 阈值收敛到 `config/guardrails.yaml`，CI 校验文档与之一致 | 新增 config + CI | 0.5d | P1-3 / P2-7 |

> 这 9 项做完，P0 里除 P0-7（需要产品决策）与 P0-8（Phase 3）外全部关闭，且不引入任何新服务。

### 4.2 下一阶段（2–6 周，按依赖顺序）

| # | 动作 | 产出 | 周期 | 验收口径 |
| :---: | :--- | :--- | :---: | :--- |
| 10 | Step 5 改 discriminated union；不支持的 intent 在 Step 2 `OUT_OF_SCOPE` | 每类 intent 一套 payload/compiler/gate | 2w | 每类 intent 有独立 golden 集 |
| 11 | 消歧门控重标定（dept prior 不能单独 auto-lock；高管默认值） | 新打分表 + 回执展示 `score_delta` | 1w | 单域用户跨域提问触发澄清 ≥90% |
| 12 | Gate 4 基线改 `(metric,grain,filter,window)`；冷启动走 EXPLORATORY | 基线表 + 回标流程 | 1w | 误报率 <5%，冷启动不阻断 |
| 13 | 校准体系：calibration set + coverage + per-metric golden（≥30/指标） | 准确率与覆盖率双报表 | 3w | coverage 达 99%±1% |
| 14 | FSM 补终态/心跳/幂等；配额 ledger | 可观测的状态机 + 成本账本 | 2w | stuck 会话可被自动回收 |
| 15 | 专家通道加回归 + 双人复核 + 回滚 | 带门禁的 HITL 流程 | 1w | 任何 TIER_A 变更可回滚 |
| 16 | 联邦 as-of/partial/ID 分档（Phase 3 前置） | 分阶段执行器 v2 | 2w | 部分失败必标 PARTIAL |

### 4.3 明确不要做（反向清单，同等重要）

1. **不要在 Phase 1 接 HBase / 图 / 湖**。P0-8 与 P1-10 未解决前，联邦只会放大静默错误；先用 Doris 单引擎把 10 个指标跑准。
2. **不要做 11 类意图全覆盖**。先做 `METRIC_QUERY` + `MULTI_DIM_DRILL_DOWN` + `WHAT_IF` 三类；其余明确 `OUT_OF_SCOPE`。范围收窄本身就是准确率提升。
3. **不要做"五道门全量"**。先做 Gate 1/2 + 回执；Gate 3 在没有校准集之前只是安慰剂，Gate 4 在没有基线 key 之前只会制造告警疲劳。
4. **不要做 2,000 条 golden**。先做 10 指标 × 30 条 = 300 条高质量、oracle 分级、可解释的用例；数量不解决代表性问题。
5. **不要做多租户**。内部单租户先跑通；`tenant_id` 留字段不实现，避免过早引入隔离复杂度。

### 4.4 怎么知道改好了（验收口径）

- **契约**：随机 1,000 条 DSL，filter 值 100% 可回溯 Step 3；`gate != AUTO_LOCKED` 时 Step 5 必为 null（CI 断言）。
- **权限**：跨 region 并发同问，物理查询数 = 用户数，结果集不相交（集成测试）。
- **剪枝**：改一条清洗规则，所有引用该规则的物化表自动失效（单测）。
- **准确率**：per-metric 报表 + coverage 指标上线；任一 TIER_A 指标 30 天对账偏差 >0 即降级。
- **稳定性**：`stuck_sessions`、`prune_fallback`、`cache_stale_hit`、`partial_result` 四个指标有看板，且都有告警阈值。

---

## 附录 A：关键证据索引

| 结论 | 证据 |
| :--- | :--- |
| 五步之间无引用、gate 不约束 step5 | [`06-dsl:189-216`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json#L189-L216) |
| `filter_ast` 无字段约束 | [`06-dsl:236-239`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json#L236-L239) |
| `comparison_offset` 无 Step 5 对应 | [`06-dsl:70`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json#L70) |
| URI 三处不一致 | [`07-ontology:28`](../../schemas/ontology/enterprise_domain_ontology_example.yaml#L28) / [`06-dsl:225`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json#L225) / [`05-ddl:124`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L124) |
| 消歧权重与阈值 | [`02-top10:32-37`](../architecture/02-top10-architecture-qa.md#L32-L37) |
| `C_total` 公式 | [`02-top10:159`](../architecture/02-top10-architecture-qa.md#L159) |
| Gate 3 阈值 0.98 vs 弃权 0.99 | [`02-top10:153`](../architecture/02-top10-architecture-qa.md#L153) / [`:160`](../architecture/02-top10-architecture-qa.md#L160) |
| 缓存指纹不含权限/水位 | [`01-scenarios:137`](../scenarios/01-scenarios-and-resource-matrix.md#L137) |
| 200 并发合并广播 | [`02-top10:120`](../architecture/02-top10-architecture-qa.md#L120) |
| 剪枝只看"分区就绪" | [`02-top10:98`](../architecture/02-top10-architecture-qa.md#L98) |
| 非可加度量应回退（自相矛盾） | [`03-research:82`](../research/03-industry-and-opensource-research.md#L82) / [`02-top10:141`](../architecture/02-top10-architecture-qa.md#L141) |
| 物化 checkpoint 无 spec/水位 | [`08-dag:76`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml#L76) / [`:92`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml#L92) / [`:105`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml#L105) |
| 权重三处语义不一致 | [`04-functional:69`](../architecture/04-functional-modules-and-verification.md#L69) / [`08-dag:162-170`](../../schemas/metrics/multi_stage_weighted_metric_dag.yaml#L162-L170) / [`06-dsl:240-243`](../../schemas/intent/canonical_metric_query_dsl_v2.schema.json#L240-L243) |
| RLS 文本模板 | [`05-ddl:55`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L55) |
| 策略无唯一/优先级 | [`05-ddl:47-62`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L47-L62) |
| AST 字段实为 TEXT | [`05-ddl:194-195`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L194-L195) / [`:211`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L211) |
| FSM 无失败终态 | [`05-ddl:252`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L252) |
| 单标量 watermark | [`05-ddl:99`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L99) |
| LLM 预算矛盾 | [`02-top10:250`](../architecture/02-top10-architecture-qa.md#L250) |
| 2,000 token 预算 | [`02-top10:244`](../architecture/02-top10-architecture-qa.md#L244) |
| 车道阈值多处矛盾 | [`02-top10:114-117`](../architecture/02-top10-architecture-qa.md#L114-L117) / [`01-scenarios:147-167`](../scenarios/01-scenarios-and-resource-matrix.md#L147-L167) |
| 分区必剪铁律 | [`01-scenarios:225`](../scenarios/01-scenarios-and-resource-matrix.md#L225) |
| 时间维度三域不同 | [`07-ontology:65`](../../schemas/ontology/enterprise_domain_ontology_example.yaml#L65) / [`:80`](../../schemas/ontology/enterprise_domain_ontology_example.yaml#L80) / [`:95`](../../schemas/ontology/enterprise_domain_ontology_example.yaml#L95) |
| 财务锁账过滤 | [`07-ontology:93`](../../schemas/ontology/enterprise_domain_ontology_example.yaml#L93) |
| 联邦分阶段与 `ACTIVE` 过滤 | [`00-master:269-273`](../architecture/00-master-architecture-blueprint.md#L269-L273) |
| 16 周路线图 | [`04-functional:145-174`](../architecture/04-functional-modules-and-verification.md#L145-L174) |
| DDL 兼容性声明 | [`05-ddl:5`](../../schemas/sql_ddl/01_data_agent_control_plane_ddl.sql#L5) |

## 附录 B：如果只能改三处

1. **让 Step 5 只能引用、不能重述**（P0-3 + P0-4）。这是所有语义丢失的总闸门；改完，五步拆分才真正具备"可验收性"。
2. **给三个 key 补上同一组维度**：剪枝加 `spec_hash`，缓存/去重加 `rls_scope_hash + watermark`（P0-1 + P0-5）。这是"越权 + 静默陈旧 + 静默换口径"的总闸门。
3. **把 99% 重新定义成可证伪的条件准确率 + 覆盖率**（R3 + P1-1）。这是所有对外承诺与验收标准的总闸门；定义不清，后面所有工程都无法收敛。

> 这三处都不需要新基础设施、不需要等代码写完，**本周就能做**。做完之后再谈 16 周路线图，才有意义。
