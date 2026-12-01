# 企业级 Data Agent 核心功能模块、可插拔扩展契约、验证体系与 Local-First 实施路线

> **版本**：**v3.0（全局统一事实来源，已全量合入 `ADR-0002` 与 `ADR-0003` 全部工程裁决）**  
> **关联真源**：[`config/guardrails.yaml`](../../config/guardrails.yaml) · [`config/feature_flags.yaml`](../../config/feature_flags.yaml) · [`canonical_metric_query_dsl_v3.schema.json`](../../schemas/intent/canonical_metric_query_dsl_v3.schema.json) · [`redteam_and_boundary_acceptance_spec.yaml`](../../schemas/testing/redteam_and_boundary_acceptance_spec.yaml)

---

## 一、 模块架构边界：6 大核心主干模块 + 7 大可插拔增强插件（DIP 零反向依赖）

遵循 [`CLAUDE.md`](../../CLAUDE.md) 的 **SOLID（DIP/OCP/ISP）/ KISS / Modularity** 原则，v1–v2 全部收归 **单一 Python 3.13+ 模块化单体**，CI 静态规则**严禁 `services/core/` 反向导入任何 `services/extensions/` 代码**；关闭全部 7 个增强插件开关后，核心主干仍 100% 稳定运行。

### 1.1 稳定核心主干模块（`services/core/`）

| 模块编号与包路径 | 核心职责（单一变更理由） | 输入契约 | 输出契约 |
| :--- | :--- | :--- | :--- |
| **C1: 零信任接入与 Host FSM 协调**<br>(`core/api/`, `core/host_fsm/`) | FastAPI REST + 9 类封闭 SSE 流式网关；IAM JWT 验签组装不可篡改 `UserSecurityContext`（含 `rls_scope_hash`）；进程内确定性 Host FSM 与 Typed Blackboard（PG 分区表唯一真源）；Redis Lua 并发槽账本；Watchdog 心跳与 Schema Drift 哨兵。*(可选 `--profile with-dsh` 仅挂载极薄 IM 壳)* | HTTP/SSE Request + Bearer JWT | 9 类封闭 SSE 事件帧 + `QueryExecutedEvent` |
| **C2: 因果 2-Stage 五步意图引擎**<br>(`core/intent_engine/`) | 安全隔离指代校验（`user_id + rls_scope_hash`）+ 确定性企业日历；Stage A 槽位/意图/`domain_intent`/未定义常量识别；Stage B NEOR 域/MLS 召回 + 负证据 + 受控枚举链接 + 条件式 Call 2；校准三态门控 + `GuidedFallbackPayload`；签发封闭判别联合体 DSL v3。 | `raw_query` + 隔离会话摘要 + `UserSecurityContext` | 100% 符合 `canonical_metric_query_dsl_v3.schema.json` 的契约对象 |
| **C3: 单趟 `SQLGlot` IR 确定性编译器**<br>(`core/semantic_compiler/`) | 消费 Git YAML 编译索引与 Gravitino 单向水位；执行四重物化剪枝；同趟完成骨架 `LEFT JOIN` + `missing_row_default`、对称预聚合、`COALESCE` NULL 防护、半开区间 SCD2、纯函数 `normalize_weights()`、`FROM` 子查询级结构化 JSONB RLS/拆列 CLS/$k$-匿名+支配规则注入，直出 Doris / ClickHouse / MySQL-Safe / Spark 方言。 | `CanonicalQueryPlan` (DSL v3) + `UserSecurityContext` + 分区水位 | `CompiledPlanBundle`（方言 AST + 安全摘要 + 剪枝/权重元数据） |
| **C4: 四道校验栅栏与凭证模块**<br>(`core/verification_harness/`) | Gate 1（DSL v3 引用闭包）；Gate 2（SQLGlot 代数/分区可推导/可加性/防扇出/安全 Linter）；Gate 3（慢路径 `<400` tok 紧凑口径摘要回译，防间接提示注入）；Gate 4（分层统计基线体检，冷启动 `<30` 点不阻断，`MAX_BACKTRACK=0`）；签发三级 `Verifiable Data Receipt`。 | `CompiledPlanBundle` + `PyArrow Table` | `VerificationVerdict` + 三级 `Data Receipt` |
| **C5: QCRG 四级 CBO 与取消执行网关**<br>(`core/execution_gateway/`) | 内存统计初筛 + 灰区限流 `EXPLAIN`（200ms）；三键合一 `safe_result_key` 缓存与 Redis 引用计数 SingleFlight；四级车道隔离（`config/guardrails.yaml`）；透传 `query_id = trace_id` 强制 1s 内物理 `KILL QUERY`；大结果经脱敏后落加密对象存储 Spill（15m TTL, HMAC）；无网白名单统计沙箱（`core/sandbox/`）。 | 通过 Gate 1~3 的 `CompiledPlanBundle` | `PyArrow Table` / 加密 `spill_export_token` / `L3_AsyncOffer` |
| **C6: 受控资产治理与 Schema 哨兵**<br>(`core/governance/`) | 每晚 `information_schema` Schema Drift 哨兵（变更自动挂起受影响指标并告警 Owner）；周级 MPS 子图收益提案生成 SQL/PR 草案（单底表 MV $\le 10$、保留 RLS 列、人工审批合入、30 天零命中 GC）；Phase 3+ 草案态蒸馏（`PENDING_OWNER_CONFIRM`）。 | 审计日志流 / Gravitino 快照 | Git PR 提案 / Drift 告警 / GC 指令 |

### 1.2 七大可插拔增强环与故障隔离矩阵（`services/extensions/`，SPI + Feature Flags）

通过 `services/core/spi/` 中的极简 `typing.Protocol`（`MemoryProvider`、`SkillRegistry`、`VizCompiler`、`KpiLaunchpadService`、`InsightClusterer`、`SnapshotScheduler`、`CorrectionApprover`）与 [`config/feature_flags.yaml`](../../config/feature_flags.yaml) 挂载，完整接口定义见 [`ADR-0003`](../adr/ADR-0003-supplementary-ux-governance-and-v1-local-architecture.md) 第 10 节：

| 插件 | 模块路径 | 挂载点 / 通信方式 | 灰度波次 | 超时上限 | 故障策略 (`failure_policy`) | 降级行为（写入 `receipt.degradations[]`） |
| :--- | :--- | :--- | :-: | :-: | :--- | :--- |
| **`[P1]`** | `ext_user_memory` | `Hook_PreStep1` + `QueryExecuted` / `PartitionReady` / `UserSecurityContextChanged` | Wave 2 | 50 ms | **`FAIL_OPEN`** | 跳过记忆注入退回无状态主干，标 `MEMORY_SKIPPED` |
| **`[P2]`** | `ext_guided_skills` | `Hook_PostStep2`（命中 $\ge 0.75$ 接管槽位引导，零旁路复用 Core） | Wave 3 | 150 ms | **`FAIL_OPEN`** | 路由超时或异常平滑回落标准单问数主干 |
| **`[P3]`** | `ext_viz_trace` | `Hook_FSMTransition` + `Hook_PreDeliver`（0 额外 LLM 成本） | **Wave 1** | 100 ms | **`FAIL_OPEN`** | 图表编译失败自动降级分页交互表格 + 基础凭证 |
| **`[P4]`** | `ext_kpi_launchpad` | 独立 REST/Worker，复用 Core `compile_and_execute`（P95 `<100ms`） | Wave 2 | 100 ms | **`ISOLATED`** | 仅影响 KPI 卡片工作台，0 影响对话问数 |
| **`[P5]`** | `ext_proactive_insights` | 纯异步事件消费者（HDBSCAN + 历史 $\ge 30$ 点 STL + 必带归因 + 每周 $\le 3$ 条） | Wave 3 | 异步 | **`ASYNC_ISOLATED`** | 异常入死信队列告警，0 影响在线服务 |
| **`[P6]`** | `ext_kpi_scheduler` | 独立定时 Worker（落 `ads_user_kpi_snapshot_d` + PG 快照，双期验 RLS） | Wave 2 | 异步 | **`ASYNC_ISOLATED`** | 单订阅失败指数退避重试，记 `FAILED/PARTIAL` |
| **`[P7]`** | `ext_correction_gov` | `Hook_PreStep3`（读补丁）+ 步级纠偏与四眼审批 REST API | Wave 2 | 50 ms | **读 `FAIL_OPEN` / 写 `FAIL_CLOSED`** | 读超时跳过个人补丁并提示；写安全边界校验故障一律拒写 |

### 1.3 核心 REST / SSE 接口与领域事件契约总览

- **公共请求头**：`Authorization: Bearer <IAM_JWT>`（服务端查 `sys_user_context` 组装不可篡改上下文）、`X-Tenant-Id`、`X-Request-Id`、写接口必传 `Idempotency-Key`（24h 幂等）。
- **核心接口分组**（详细 Request/Response Schema 见 `ADR-0003` 第 10.2 节）：
  1. **引导工作台**：`GET /api/v1/workbench/bootstrap` 返回身份 / 租户 / 部门 / 主域 / 密级 / RLS 范围、Profile、已启用意图与插件、推荐问法与 9 类 SSE 事件清单；KPI 卡片、技能、个人记忆由前端按需调用各自端点，不在 bootstrap 内聚合。
  2. **对话问数、取消、反馈与诊断**：`POST /api/v1/chat/queries`（9 类封闭 SSE 帧：`trace_step` / `clarification_card` / `skill_slot_card` / `table_payload` / `chart_spec` / `attribution_card` / `data_receipt` / `done` / `error`；物理执行期间以 `VERIFY RUNNING` 心跳持续上报耗时）、`GET /api/v1/executions/{trace_id}`（只读诊断：状态/车道/Gate/降级码/凭证，仅 trace 属主可见）、`POST /api/v1/executions/{trace_id}/cancel`（1s 内物理 `KILL QUERY`）、`POST /api/v1/executions/{trace_id}/feedback`（写 `ux_query_feedback` 闭环 Watchdog）。
  3. **认证技能**：`GET /api/v1/skills`、`POST /api/v1/skills/{skill_id}/sessions`、`POST /api/v1/skills/sessions/{session_id}/slots`、`POST /api/v1/skills/sessions/{session_id}/execute`、`POST /api/v1/skills/sessions/{session_id}/attribute`。
  4. **一键 KPI 卡片与每日定时同步表**：`GET/POST /api/v1/kpi-cards`、`POST /api/v1/kpi-cards/{card_id}/refresh`、`GET/POST /api/v1/subscriptions/kpi`、`POST /api/v1/subscriptions/kpi/{sub_id}/run|backfill`、`GET /api/v1/subscriptions/kpi/{sub_id}/snapshots?biz_date=`（读取期强校验 `rls_scope_hash`）。
  5. **步级纠偏、记忆管理与四眼审批**：`POST /api/v1/executions/{trace_id}/corrections`（安全越界返 `403 ERR_CORRECTION_SAFETY_VIOLATION`）、`GET /api/v1/corrections/rules?domain_id=`、`POST /api/v1/corrections/rules/{rule_id}/nominate`、`POST /api/v1/corrections/approvals/{approval_id}/gates|signoff|rollback`、`POST /api/v1/memory/prewarm`、`GET /api/v1/memory/context-pack`。
  6. **主动洞察**：v1 只注册 `[P5]` SPI 与反疲劳内核，REST 触达与定时 worker 属 Stage C 运维接入，当前不暴露 `insights/*` 路由。
- **6 大核心领域事件（Redis Streams）**：`QueryExecutedEvent`（禁含明细行）、`PartitionReadyEvent`、`OntologyOrRuleChangedEvent`、`UserSecurityContextChangedEvent`（立即清扫旧权限缓存并标记订阅重验）、`KpiSnapshotMaterializedEvent`、`CorrectionGlobalPublishedEvent`。

---

## 二、 顶级入口深度设计：因果 2-Stage 五步意图识别与旗舰场景走查

### 2.1 因果 2-Stage 流水线结构（彻底消除“1 次 LLM 猜内部权重键”的因果倒置）

```mermaid
flowchart LR
    IN["自然语言 + 隔离会话摘要 + UserSecurityContext"]
    subgraph STAGE_A["Stage A: Call 1 轻量抽取 + 确定性代码"]
        S1["Step 1: 隔离指代校验 (user_id + rls_scope_hash)<br/>+ 确定性企业日历 (同比/财年/MTD/POLA缺省窗)"]
        S2["Step 2: 复合意图分类 (v1 精做 4 类)<br/>+ domain_intent + 未定义常量检测 + 自然语言权重短语"]
    end
    subgraph STAGE_B["Stage B: 确定性本体召回 + 条件式 Call 2 精绑"]
        S3["Step 3: NEOR 域/MLS 召回 + 负证据<br/>+ <=5万倒排/RLS前缀枚举链接 + 权重枚举核验"]
        S4["Step 4: 校准三态门控 (防 w1 锁公司级)<br/>+ 粒度拓扑检查 + GuidedFallback / Skill Handoff"]
        S5["Step 5: 封闭判别联合体 DSL v3<br/>(仅引用 Step 1/3 ID; 非 AUTO_LOCKED 必为 null)"]
    end
    IN --> S1 --> S2 --> S3 --> S4 --> S5
```

### 2.2 旗舰复杂场景 v3.0 无漏洞完整走查（修复原文档 5 处契约击穿）

* **提问者**：张经理（`domain_id: "monetization"`，`rls_org_scope: {"region_codes": ["CN_EAST"]}`，`clearance: 2`）。
* **上一轮（同一 `user_id` + 同一 `rls_scope_hash`）**：“看下上个月我们部门华东区重点美妆客户的消耗和客诉率。”
* **当前轮**：“那他们的核心客户净收入和综合健康分呢？如果把客诉扣分权重临时调高到 40%，哪些客户健康分会跌破及格线？”

| 原子步骤 | v3.0 因果精确处理与安全约束 | 独立自动化验收断言 |
| :--- | :--- | :--- |
| **Step 1**<br>(`Stage A`) | 1. 强制核验 `prev.user_id == curr.user_id AND prev.rls_scope_hash == curr.rls_scope_hash` → `inheritance_security_verified = true`（若为群聊他区员工则置 `false` 禁止继承，覆盖 `RT-03`）。<br>2. 确定性企业日历解析“上个月” → `ta_1: 2026-10-01 ~ 2026-10-31 (grain=MONTH, calendar=NATURAL_CALENDAR, comparison=NONE)`。 | 日历转换 Exact Match **= 100%**；跨用户/跨权限群聊继承泄漏 **= 0%**。 |
| **Step 2**<br>(`Stage A`) | 1. 识别复合意图：`primary_intent = METRIC_QUERY`，`secondary_intents = [WHAT_IF_WEIGHT_SIMULATION]`，`domain_intent = SINGLE_DOMAIN`。<br>2. 抽取自然语言权重调整 `{"target_submetric_phrase": "客诉扣分", "target_weight_value": 0.40}`（**不提前臆造内部键 `override_w_service`**）。<br>3. 抽取计算指标比较 `raw_having_mentions: [{"metric_hint": "综合健康分", "operator": "DROP_BELOW", "raw_threshold_phrase": "及格线", "is_defined_numeric_literal": false}]`（**严禁 LLM 自行幻觉猜测 60**）。 | 复合意图识别无降级；未定义常量 `is_defined_numeric_literal = false` 检出率 **= 100%**。 |
| **Step 3**<br>(`Stage B`) | 1. 召回指标（附 `negative_evidence`）：`mc_1 = metric://monetization/net_revenue@v2`（物理共置 Doris，消除原 Doris↔CK 跨引擎撕裂）、`mc_2 = metric://sales/merchant_comprehensive_health_score@v3`（跨部门权限核验通过）。<br>2. 一等客群绑定 `sb_1 = dim://monetization/core_customer`（统一 `dim://` + `snapshot_alignment_policy = MATCH_QUERY_PERIOD_END_SNAPSHOT` 防 30× 日期笛卡尔积）。<br>3. 枚举链接：`fb_1 = dim://sales/industry_lvl1 IN ['IND_BEAUTY_04']`（零幻觉）。<br>4. 检索目标 DAG 的封闭权重枚举 `["w_growth","w_fulfillment","w_service","w_safety"]`，通过条件式 Call 2 将“客诉扣分”精绑为 `w_service = 0.40`（若拼错键名直接返 HTTP 400）。 | 枚举值捏造率 **= 0%**；非法权重键 400 拦截率 **= 100%**。 |
| **Step 4**<br>(`Stage B`) | 1. 消歧打分仅用本轮维度共现计算 `w3`（**严禁把上轮域粘性混入 `w3`**）；“净收入”与“核心客户”在 `monetization` 域得分 `7.0` vs `sales` 域 `2.0`（$\Delta = 5.0 \ge 3.0$）。<br>2. 检测到 Step 2 存在未定义业务常量“及格线” → **第一跳触发 `REQUIRE_USER_CLARIFICATION`**（`step5_canonical_dsl = null`），弹出 1 秒点选胶囊：`请问“健康分及格线”按哪个分值计算？ [60分 (推荐)] [70分] [自定义]`。<br>3. 用户点选 `[60分]` 后重新进入 Step 4 → `gate_decision = AUTO_LOCKED`。 | 未定义阈值必触发澄清（`RT-09`）；`gate != AUTO_LOCKED ⇒ step5 == null` 100% 强制成立。 |
| **Step 5**<br>(`Stage B`) | 签发 `plan_type = COMPOSITE_SUBTASK_PLAN`（符合 DSL v3 封闭 Schema）：<br>• `sub_plans[0]`（`METRIC_QUERY_PLAN`）：查询 `mc_1` 净收入汇总（带 `per_metric_time`、`sb_1`、`fb_1`）；<br>• `sub_plans[1]`（`WHAT_IF_SIMULATION_PLAN`）：查询 `mc_2` 在 `w_service=0.40`（经 `normalize_weights()` 比例重归一化其余权重）下满足 `counterfactual_spec: {mode: THRESHOLD_CROSSING, crossing_direction: DROP_BELOW, threshold_value: 60, threshold_source: CLARIFIED_BY_USER}`（`baseline >= 60 AND simulated < 60`）的客户清单，并在凭证回显实际生效权重向量。 | 1,000 条随机流水线回溯断言 100% 绿；`RT-09` 全量断言通过。 |

---

## 三、 可证伪准确率保障体系、四道校验栅栏与 L1–L4 验证金字塔

### 3.1 四大 Text-to-Data 技术路线冷静对比

| 技术路线 | 真实企业跨表准确率上限 | 延迟与成本 | 核心短板 | 在 `Data_Bot v3.0` 中的取舍 |
| :--- | :---: | :---: | :--- | :--- |
| **路线 1：纯 Prompt + RAG 物理 DDL** | 60% ~ 72% | 2s ~ 4s | 同词异义盲猜、多表扇出翻倍、漏清洗、枚举瞎猜 | **严禁用于认证指标**；域外问题严禁静默降级至本路线，仅用户显式勾选 `EXPLORATORY` 时受限使用 |
| **路线 2：重度微调 SQL-LLM** | 75% ~ 83% | 1.5s ~ 3s | 口径变更灾难性遗忘、无法代数防扇出 | **不采用重度 SQL 微调**；业务口径 100% 外置在 Git YAML 本体真源 |
| **路线 3：多 Agent 自由循环自省** | 82% ~ 88% | 10s ~ 45s | 只能修语法错，**对静默逻辑错完全失盲**，多次重跑打崩集群 | **废除自由循环**；`MAX_AST_REPAIR_RETRY = 1`，`MAX_GATE4_BACKTRACK = 0` |
| **路线 4（本架构）：引导式 UX + 封闭本体/DSL v3 + 单趟 `SQLGlot` IR 编译器 + 四道校验栅栏** | **封闭 `TIER_A` Wilson 95% 下界 $\ge 95.0\%$**（冲刺 97%–98.5%） | 卡片 `<100ms`<br>L0 `<200ms`<br>L1 `1.5s~3.5s` | 需前期精建 Git YAML 语义模型（通过单域 10 指标竖切控冷启动成本） | **核心主干路线**：用确定性编译消灭代数错 + 引导式交互降低输入熵 + 透明 5%–15% 澄清/弃权预算 |

### 3.2 四道确定性校验栅栏 + 一份白盒凭证 + Watchdog 监控闭环

```text
[Gate 1: DSL v3 封闭契约与跨步引用闭包 (<5ms)]
  • 校验 additionalProperties=false、gate != AUTO_LOCKED => step5==null、所有引用 ID 源自 Step 1/3
    │
    ▼
[Gate 2: 单趟 SQLGlot 静态代数、时态与安全 Linter (<25ms)]
  • 分区可推导性 (time_dimension_to_partition) + 表级必选清洗 + 对称预聚合防扇出
  • 可加性禁令 (禁半可加跨期 SUM / 禁非可加跨粒度 MV 上卷) + COALESCE NULL 防护 + 半开区间 SCD2
  • 子查询级结构化 RLS 未污染 LEFT JOIN + 禁谓词列未入 WHERE/HAVING/ORDER BY + k-匿名/支配规则
    │
    ▼
[Gate 3: 慢路径紧凑口径摘要回译 (可选, <400 tok 摘要)]
  • 仅针对动态合成/探索路径；包裹外部不可信数据边界防间接提示注入；按留出校准集标定阈值
    │
    ▼ (经 QCRG 四级 CBO + 物理 KILL QUERY 保障执行)
[Gate 4: 执行后分层统计基线体检 (<15ms, MAX_BACKTRACK=0)]
  • 按 (metric_uri, grain_sig, filter_sig, window_type, seasonality_bucket) 核验 Z-Score 与上下界
  • 冷启动 (<30 历史点) 标 EXPLORATORY 不误阻断；严禁 0 行触发隐藏回溯死循环
    │
    ▼
[交付: 6 步 SSE 渐进白盒推导链 + 三级 Verifiable Data Receipt + 离线 Watchdog]
  • 三级认证徽章: CERTIFIED / EXPLORATORY / PARTIAL_NOT_READY (绝不静默填 0 或隐藏降级)
  • 离线 Watchdog: 100% 抽检 ux_query_feedback 点踩会话 + 夜间独立非循环 Oracle 分层回归 + Schema Drift 早 8 点前告警
```

### 3.3 四层 TDD 验证金字塔与 18 条 CI 红队硬门禁

完整用例矩阵与 10 类合成数据埋点陷阱见 [`schemas/testing/redteam_and_boundary_acceptance_spec.yaml`](../../schemas/testing/redteam_and_boundary_acceptance_spec.yaml)：
- **L1（契约、代数、属性与 7 插件 SPI 纯函数单测，无 LLM/无 DB，`< 30s`）**：1,000 条随机 DSL 回溯断言 + 500 组 Hypothesis 权重归一化 + 50 组 Doris/ClickHouse 双目标 SQLGlot 快照 + 7 插件超时/异常注入与静态零反向 import 检查。
- **L2（独立非循环 Oracle 分层准确率评测）**：10 认证指标 × 30 条 = 300 条分层用例（真值直接由内存源数据产出，零经过 Data_Bot 消除循环论证），硬门禁：**Step 1 日历 `100%`、Step 3 枚举捏造 `0%`、`TIER_A` Wilson 95% 下界 $\ge 95.0\%$**；统一数值容差（整数 `==`、金额相对 `1e-6`、比率绝对 `1e-4`、`NULL != 0`）。
- **L3（18 条业务边界与安全对抗 CI 必绿套件，`RT-01`~`RT-18`）**：覆盖公司级消歧防锁死、跨区并发串权、群聊跨人隔离、同比/财年保真、财务未锁账禁填 0、DAG 空行湮灭与 0 单 500 客诉、NULL 减法、SCD2 半开区间、What-If 未知键与未定义阈值、扇出/`NOT EXISTS`/半可加、对账桥残差 `0.00`、`spec_hash`/重述缓存失效、防注入与 `LEFT JOIN` RLS 保护、$k$-匿名与支配规则、以及 4 项增强环隔离安全测试，**18/18 100% CI 阻断**。
- **L4（端到端性能、并发去重与 5 项 Chaos 故障注入）**：KPI 卡片 50 并发 P95 `<100ms`；每日快照 P95 `<120ms`；L0 缓存 P95 `<200ms`；L1 冷查 P95 `<3.5s`（本地）/`<2.5s`（生产 Doris）；同 `rls_scope_hash` 50 并发 SingleFlight 物理查询 `= 1`；运行中取消 1s 内物理 `KILL QUERY` 生效；停 Redis / 停 Gravitino / LLM 503 / 插件抛错 / OLAP 超时 5 项 Chaos 演练 **0 静默错数、0 悬挂会话**。

---

## 四、 务实可落地的 Local-First 分阶段实施路线与明确 Non-Goals

彻底抛弃旧版不切实际的 16 周大爆炸计划，按照 **“先锁死契约总闸门 → 本地 OrbStack 单机竖切闭环 → 单先锋域生产 Doris 灰度 → 跨三域复制与引导技能扩展”** 节奏推进：

| 阶段 | 周期与前置波次 | 核心交付内容 | 硬性过关门禁（不绿不进下一阶段） |
| :--- | :---: | :--- | :--- |
| **Week 1**<br>**全局契约与真源锁定** | 第 1 周<br>*(已完成基线)* | 锁定 DSL v3 封闭 Schema、无代数 Bug 的本体/DAG YAML、PG 18 核心 19 表 + 增强 13 表 DDL、`config/guardrails.yaml`、`config/feature_flags.yaml` 与 18 条红队规格。 | 全仓库 Schema/YAML/DDL 自动化校验与 SSOT 一致性审计 100% 通过。 |
| **Stage A**<br>**Local-First OrbStack 竖切原型** | 第 2 ~ 4 周<br>*(Wave 1)* | 搭起 OrbStack 本地闭环（PG 18 + Redis 8.12 + MySQL 8.4 LTS + Gravitino 1.3.1 + Doris 4.1.5 all-in-one，常驻约 2.8~3.4 GB）；运行混合种子工厂（3 域 30 万行 + 10 陷阱 + 独立 Oracle + Gravitino 纳管）；交付单一 Python 核心（4 类意图 + 单趟 SQLGlot 编译器 + Gate 1/2 + `KILL QUERY` + `[P3]` 白盒推导链/图表 SSE + 7 插件 SPI 骨架）。 | ① L1 1,000 条 DSL & 权重测试 100% 绿；<br>② **L3 18 条红队用例 18/18 全绿**；<br>③ 本地 L1 冷查 P95 `<3.5s`，L0 `<200ms`，5 项 Chaos 全绿。 |
| **Stage B**<br>**单先锋域生产 Doris 灰度 + Wave 2 提效闭环** | 第 5 ~ 7 周<br>*(Wave 2)* | 切换 `DorisExecutor`（WG + Session 限额 + Spill + Resource Tag + `KILL QUERY`）；手工 Git YAML 精建 **销售域 Top 10 `TIER_A` 指标**（Owner 签字）；上线 300 条独立分层 Golden + 夜间 `information_schema` Schema Drift 哨兵；启用 `[P1]` 个人记忆、`[P4]` 一键 KPI 卡片、`[P6]` 每日同步表+对齐归因、`[P7]` 步级纠偏+四眼审批。 | ① 销售域 10 指标独立 Oracle 准确率 **Wilson 95% 下界 $\ge 95.0\%$**；<br>② 跨区并发 0 串权；<br>③ 20~50 名真实业务灰度 2 周：点踩率 `<5%`，澄清放弃率 `<15%`，7 日核心留存 $\ge 40\%$。 |
| **Stage C**<br>**跨三域扩展、认证技能与受控资产化** | 第 8 ~ 10 周<br>*(Wave 3)* | 复制至商业化、财务域（合计 30 指标，全共置 Doris）；上线高管默认偏好 + 修正版会计对账桥；上线 `[P2]` 3 大认证引导式 Skill（营收异动诊断 / 同期群留存 / 毛利桥接复盘）与 `[P5]` 反疲劳低频主动洞察；上线 Gate 4 分层基线与周级人工审批 MV 提案 + 30 天 GC。 | ① 3 域 30 指标 `metric × intent` 报表全线达标；<br>② 对账桥残差 `<0.1%`；<br>③ Skill Top-3 根因命中 `100%`，高频固定看数 70% 由卡片/快照 `<120ms` 承接。 |

### 明确不要做清单（Explicit Non-Goals — 前 6 个月严禁投入）
1. **严禁在 v1–v2 接入 9 大异构引擎与跨四源（NebulaGraph + HBase + MySQL + Doris）实时联邦**：前半年死守 **Apache Doris 单主力在线引擎**（本地 OrbStack 同构适配），待单引擎契约与 `as-of` 稳固后再按 ROI 进 Phase 3。
2. **严禁在 v1 投入三语言分布式架构（TS Cordis 7 插件 + Python 5 微服务 + gRPC）与魔改 `dbt-labs/metricflow` Doris Renderer**：坚持单一 Python 3.13 模块化单体 + 单趟 SQLGlot IR 编译器。
3. **严禁在指标数 `< 100` 前开发“存量代码逆向蒸馏自动认证管线”与“全自动改生产 DolphinScheduler / 无人审建 Doris Async MV”**：手工 Git YAML 精建前 30–50 个指标更准更快；资产推荐一律走周级 PR 人工审批 + 30 天 GC。
4. **严禁在 v1 承诺“11 类意图全覆盖 + 2,000 条 Golden + 15 分钟全天候人工完结 SLA + 全量 Gate 3 NLI 兜底”**：先精做 4 类核心意图 + 300 条高质量独立 Oracle + 引导式降级，15 分钟仅承诺首次响应。
5. **严禁实现“单会话实体 Bitmap 对称差反差分守卫”、全功能自研 `ontology_studio` GUI 双写编辑器与多租户物理隔离**：隐私防线改用安全切片白名单 + `k>=10` + 支配规则；配置唯一走 Git PR；控制面仅预留 `tenant_id` 列先跑单租户。

### 上线硬核可观测与验收口径（怎么知道真的改好了？）
- **契约与安全**：1,000 条随机流水线回溯 100% 绿；`RT-01`~`RT-18` 18/18 全绿；修改任一清洗规则 100% 触发关联缓存与剪枝失效。
- **准确率与覆盖率**：按 `metric × intent` 公开报表，`TIER_A` Wilson 95% 下界 $\ge 95.0\%$，覆盖率/澄清率/弃权率同屏透明。
- **六大运行健康度告警看板**：实时暴露 `stuck_sessions`、`killed_orphan_queries`、`prune_fallback`、`cache_stale_hit`、`partial_result`、`schema_drift_alerts`，全部绑定告警与降级演练。
- **产品真实采纳**：业务灰度点踩率 `< 5%`、澄清放弃率 `< 15%`、核心用户 7 日留存 $\ge 40\%$、70% 固定高频看数流量以 `< 120ms` 和 0 LLM 成本由 KPI 卡片/每日快照承接。
