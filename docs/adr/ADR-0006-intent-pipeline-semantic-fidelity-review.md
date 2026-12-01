# ADR-0006：意图入口全链路业务语义保真度专项评审（C2 → DSL v3 → C3 → C4）

- **编号说明**：同目录并行的 Agentic Software Factory 评审已使用 ADR-0005，本评审顺延为 ADR-0006。

- **状态**：评审裁决（Review-only；除本文件外未修改任何代码、配置或数据）
- **日期**：2026-12-01
- **评审对象**：`services/core/intent_engine/`、`contracts/intent_dsl_v3.py`、`services/core/semantic_compiler/`、`services/core/verification_harness/`、`services/core/execution_gateway/`、`services/core/api/orchestrator.py`、语义 YAML、L1/L2/L3 测试与 M7 验收报告。
- **评审方法**：逐文件静态审读 + 使用项目 `.venv` 在 `reference_date=2026-12-01`、`use_llm=False` 下执行可复现探针 + L1 单元测试实跑 + L2 数据集分布统计 + 前沿语义层/NL2SQL 方案公开架构对标。
- **评审原则**：**工程确定性 ≠ 业务准确率**。DSL 100% 符合 Schema、SQL 零语法错误、四道栅栏全放行，只要业务口径、过滤、时间、聚合或权限与用户真实意图存在偏差，即判定为不准确。

---

## 0. 裁决摘要

### 0.1 一句话结论

> **系统对“它能表达的问题”是可靠的；对“它表达不了的问题”是危险的——它通常不会拒答，而是静默回答另一个问题。**

当前 C2→C3→C4 不是一条相互增强的语义闭环，而是一条**单向的“可表达子集”漏斗**：

```text
用户原始提问
   │
   ├─ Step 2 抽取：raw strings（无 source span、无覆盖账本）
   │      ├─ 未识别的时间表达式 ──→ 静默换成“上个月”/“整月”
   │      ├─ 未登记的过滤条件     ──→ 静默丢弃
   │      ├─ 未支持的 HAVING/TopN ──→ 静默丢弃或退化为总量
   │      └─ 未建模的分组维度     ──→ 静默退化为总量
   │
   ▼
Step 5 DSL v3（只能装下“可表达子集”）
   │
   ▼
C3 编译器（对该子集做正确的 SQL 代数）
   │
   ▼
Gate 1/2（工程不变量：引用闭包、COALESCE、SCD2、RLS、分区）
   │  ← 只检查“SQL 是否安全/自洽”，不检查“SQL 是否回答了用户”
   ▼
Gate 4（统计体检；分组/空结果直接跳过，通常返回 CERTIFIED）
   │
   ▼
Verifiable Data Receipt（记录水位/RLS/哈希，不记录实际时间窗、过滤、分组、排序）
```

**结论：工程确定性与安全代数 PASS；业务意图保真与可证伪准确率 FAIL。综合裁决 FAIL——当前形态不允许对外宣称“业务准确率 95%”。**

### 0.2 评分卡（0–5）

| 维度 | 分数 | 判定 | 核心依据 |
| :--- | :---: | :---: | :--- |
| C2 意图识别准确性 | **2** | 不通过 | 10 个认证指标 × 受控问法内准确；同义词、未登记过滤、多值逻辑、单位、TopN、商户/客户分组、多轮时间继承存在系统性静默偏差 |
| C2 门控合理性 | **2** | 不通过 | 公司整体/跨域歧义/未定义阈值处理正确；但“有语义但无法表达”时不触发 Fallback，而是静默降级 |
| C3 SQL 语义等价性 | **3** | 有条件通过 | COALESCE、SCD2 半开区间、RLS 内层子查询、就绪态 NULL、权重归一化强；但 HAVING/排序/多值 OR/粒度/对账残差存在编译级丢失 |
| C4 校验栅栏有效性 | **1** | 不通过 | Gate 3 未实现；Gate 2 只查静态安全不查语义；Gate 4 未接基线且跳过分组/空结果；0 行结果可拿 CERTIFIED |
| **综合** | **2.0 / 5** | **FAIL** | 工程内核优秀，但入口语义与验证闭环未成立 |

### 0.3 必须保留的正确决策

在指出问题前，先明确不应被“重构”冲掉的部分：

1. **封闭 DSL + 单趟编译器**方向正确：比自由 Text-to-SQL 更可控，符合“语义层优先”的企业路线。
2. **跨步引用闭包**（`mc_/db_/sb_/fb_/ta_` 只能引用 Step 1/3 已验证 ID）是很好的防幻觉结构。
3. **确定性企业日历**（自然年/财年/周起点/时区）不交给 LLM，方向正确。
4. **安全代数**：COALESCE、SCD2 半开区间、RLS 只进 FROM 内层子查询、未就绪返回 NULL、分区谓词强制存在，均是同类系统中少见的硬约束。
5. **三键合一缓存键**（叠加解析后 SQL + 参数）修复了 `db_1` 复用导致的错切片，是正确修复。
6. **权重归一化纯函数**（未知键拒绝、和 >1 拒绝、比例重归一化）边界清晰、可测试。
7. **Pydantic 封闭契约 + L1 单元测试**：本机实跑 L1 全绿，工程纪律明显高于平均水准。

这些是本项目的“确定性资产”。问题不在这些资产本身，而在**它们保护的是一个比业务意图更窄的世界**。

---

## 1. 评审范围、证据与边界

### 1.1 已核验的证据等级

| 等级 | 内容 | 说明 |
| :--- | :--- | :--- |
| E1 代码事实 | 逐文件审读并给出 `file:line` | 所有关键结论均可定位 |
| E2 运行事实 | 使用项目 `.venv` 执行意图/编译探针 | 探针不写文件，仅打印结构化结果 |
| E3 测试事实 | `pytest tests/l1_unit` 本机实跑全绿 | 证明现有回归通过，不代表业务覆盖 |
| E4 文档事实 | M7 验收报告、roadmap、架构文档 | 用于对照“设计声明 vs 实际实现” |
| E5 对标事实 | 前沿产品公开架构模式 | 用于判断差距性质，不构成产品功能背书 |

### 1.2 明确未验证的事项

- **未重跑 L2 300 条**：它依赖 CambriX Doris/Redis 实机；本评审引用仓库现有 `artifacts/l2/l2_accuracy_report.json`（300/300，Wilson 95% 下界 98.74%）并分析其**测量有效性**，不否认该结果在样本分布内的正确性。
- **未做真实用户可用性实验**：本评审不掌握真实业务提问分布，因此不给出“生产准确率点估计”；只给出失败模式与可证伪的验收口径。
- **未验证多租户物理隔离**：当前 RLS 仅按 `region_codes` 注入，`tenant_id` 不进入 SQL；若物理表非按租户隔离，这是另一个需要单独裁决的安全问题。
- **未验证 Gravitino/生产水位接入**：本评审关注编译期语义，不评价生产元数据同步链路。

---

## 2. 全链路事实基线：设计声明 vs 实际实现

### 2.1 C2 实际做了什么

| 步骤 | 实际实现 | 关键事实 |
| :--- | :--- | :--- |
| Step 1 | 正则 + 规则日历 | 只覆盖有限的绝对/相对时间；未识别表达式会走默认“上月”，`is_default_applied=True` 但下游无人检查（`calendar.py:129-143`、`step1.py:64-81`） |
| Step 2 | 规则抽取为主，LLM Strict JSON 为辅 | 规则用精确子串匹配；LLM 结果只与规则合并 3 个字段（`step2.py:216-224`）；HAVING 硬编码到健康度指标并丢失“万/亿”单位（`step2.py:101-117`） |
| Step 3 | 内存精确词典 | 指标/维度/枚举只做精确同义词匹配；过滤只绑定 `value_dictionary` 命中的值且一律 `EQ`（`step3.py:131-169`）；`negative_evidence` 被装入候选但从未参与决策（`step3.py:62,88`） |
| Step 4 | w1/w2/w3 打分三态门控 | 跨域歧义、公司整体、未定义阈值处理正确；但不检查“用户语义是否被完整绑定” |
| Step 5 | 只签发可表达子集 | 非 DAG 指标没有 HAVING/排序实现；分组按首个指标域过滤；多锚点复制全部指标（`step5.py:89-104,159-169,289-353`） |

### 2.2 C3 实际做了什么

| 能力 | 实际实现 | 评价 |
| :--- | :--- | :--- |
| 度量表达式 | 从 YAML `measure_expression` 直接拼接 | 强：公式在 SSOT |
| 双期对比 | `conditional_aggregate` 对 SUM 做 CASE WHEN 双期聚合 | 强，但仅对 SUM 可靠 |
| SCD2 | 半开区间 `[eff_start, eff_end)` + `eff_end IS NULL` | 强 |
| RLS | `FROM` 内层子查询 + `:rlsN` 参数 | 强，Gate 2 可校验 |
| 未就绪 | `DATA_NOT_READY` + SQL NULL | 强 |
| 加权 DAG | **子分公式硬编码在 Python** | 与 SSOT 声明冲突（`compiler.py:686-763`） |
| HAVING | 仅健康度计划使用；非 DAG 指标完全不编译 | 丢失（`compiler.py:183-314` 无 HAVING 路径） |
| 排序/限行 | 仅健康度使用 `sort_limit`；普通指标查询完全忽略 | 丢失（`compiler.py` 无 `ORDER BY` 生成） |
| 多值过滤 | 每个值生成独立 `EQ`，Step 5 一律 AND | 同列多值必空集（`step5.py:289-323`） |
| 对账桥 | 计算 `residual_ratio`，但不与 `max_residual_ratio` 比较 | 残差门禁未执行（`compiler.py:925-967`） |

### 2.3 C4 实际做了什么

| 栅栏 | 设计声明 | 实际实现 | 结论 |
| :--- | :--- | :--- | :--- |
| Gate 1 | DSL 引用闭包 + 安全/血缘 | 存在（`gate1.py`） | 有效，但只管结构与 RLS 支持性 |
| Gate 2 | SQLGlot 代数/分区/可加性/防扇出/安全 Linter | 存在（`gate2.py`），检查分区、mandatory、RLS 位置、COALESCE、NOT EXISTS、半可加 | **有效但不含“语义等价/扇出唯一性/多值矛盾”** |
| Gate 3 | `<400 tok` 紧凑口径回译 | **不存在**；全仓库仅 `config/guardrails.yaml:223`、DDL 字段与文档提及 | 语义兜底缺失 |
| Gate 4 | 分层统计基线体检 | 存在，但运行时未注入基线；分组/空结果直接 `passed=True` | 认证等级失真 |
| Receipt | 可验证数据凭证 | 有哈希/水位/RLS 摘要；**无实际时间窗、过滤、分组、排序、HAVING 解释** | 无法自证“回答了哪个问题” |

### 2.4 设计-实现偏差（必须显性化）

| 设计/路线图声明 | 实际实现 | 偏差性质 |
| :--- | :--- | :--- |
| “四道确定性校验栅栏” | 只有 Gate 1/2/4 | 对外表述与实现不一致；roadmap 又称 Gate 3“可选”，口径本身不稳定 |
| Step 3 “按域与用户 clearance 检索 PG/Redis 本体索引（带 negative_evidence）” | 内存精确词典；clearance 不参与指标准入；negative_evidence 未使用 | 设计承诺未落地 |
| Step 1 “MTD/QTD” | 只有“本月至今”MTD 标记，且 `mtd_aligned` 只被透传到计划/重编译，未参与时间对齐；无 QTD/YTD | 能力缺口 |
| Step 2 “复合意图” | 只有权重模拟 + METRIC_QUERY；跨部门对账被 `v1_enabled_intents` 挡在 C2 | 编译器有桥，C2 不可达 |
| “可验证准确率 95%” | L2 300 条 100%，但 242 条是同一指标 30 种问法 | 测量覆盖不足，不能外推 |
| “纠偏治理生效” | 只把 rule_id 写进 receipt，未改变 DSL/SQL | 学习闭环未闭合 |

---

## 3. 核心架构判断：为什么组件没有相互增强

### 3.1 语义丢失黑洞

当前链路中，**C2 的 raw slot 是字符串列表，不是带来源与绑定状态的“语义证据”**。一个用户语义元素（时间短语、过滤条件、排序、分组、HAVING、单位）只有两种命运：

1. 被成功绑定进 DSL；
2. **被静默丢弃/替换**。

系统没有第三种状态：“我看到了，但我无法表达，请澄清/拒答”。这直接违反三态门控的初衷：门控只在“指标候选有无/域歧义/阈值未定义”上生效，不在“语义元素是否可表达”上生效。

### 3.2 DSL 表达力与业务意图不闭合

DSL v3 的封闭性带来了安全，但也带来了**表达力天花板**：

- `MetricQueryPlan` 有 `having_predicates`，但编译器只对健康度实现；
- `SortLimit.order_by` 是 `tuple[dict, ...]` 的自由结构，唯一生产者只写 `dim_binding_id`，编译器对普通指标完全忽略；
- `RawFilterMention.logical_group_hint` 存在但全链路未使用；
- 没有“任意维度过滤”的通用绑定：Step 3 只认 `value_dictionary`；
- 没有“实体粒度分组”（商户/客户）的维度定义；
- 没有 ratio/derived/cumulative/period-to-date 指标类型；
- 没有“同一维度多值集合 → IN / OR”的语义。

结果是：**C2 不是不想表达，而是 DSL 没有地方放；C3 不是编译错，而是根本没有收到。**

### 3.3 四道栅栏检查的是四种不同的东西

- Gate 1：结构与引用完整性；
- Gate 2：SQL 安全代数（COALESCE/SCD2/RLS/分区/半可加）；
- Gate 3（缺失）：业务语义回译；
- Gate 4：统计合理性。

一个错误可以同时通过 Gate 1/2/4：例如“华东或华南”被编译成 `region = CN_EAST AND region = CN_SOUTH`，结构合法、参数化安全、分区正确、返回 0 行后 Gate 4 跳过并给 CERTIFIED。**没有任何一道门在问：“这个 SQL 与用户的话是同一件事吗？”**

### 3.4 缺少共享语义 IR 与“丢失账本”

C2、C3、C4 没有共享一个“解释契约”（Interpretation Contract）：

- C2 不知道 C3 会丢弃哪些字段；
- C3 不知道 C2 还有哪些 raw 语义未绑定；
- C4 不知道 C2/C3 之间发生了什么；
- Receipt 只记录“安全/水位”，不记录“解释”。

因此组件之间不是增强关系，而是**串联的盲区**。

---

## 4. 前沿企业方案对标

> 说明：以下为公开资料中已落地的语义层/NL2SQL 常见架构模式，用于判断差距性质，不作为任何产品当前版本的完整功能清单。

### 4.1 前沿方案的共同骨架

1. **语义模型资产化**：指标、维度、实体、同义词、业务描述、样例问法、Verified Query（已验证 SQL）都是模型的一部分，而不是散落在 prompt 或代码里。
2. **混合召回 + 重排**：词典/BM25/向量召回候选指标与历史验证问法，再由 LLM 或规则重排；不是单一精确字符串匹配。
3. **意图解释契约**：在执行前生成结构化解释（指标、时间、过滤、分组、排序、口径），并允许用户确认/纠正。
4. **语义层编译**：比率、累计、派生、半可加、时间粒度、扇出安全（symmetric aggregates/measure-level join）由语义层统一处理。
5. **多层验证**：静态 lint（扇出/粒度/安全）+ 与 Verified SQL 的等价/差分 + 结果合理性 + 回译/解释一致性。
6. **评测运营化**：分层 Golden Set、Benchmark、对抗样本、影子流量、人工抽检；准确率按业务分布报告，而不是只报闭集通过率。
7. **治理闭环**：指标认证、行列级权限、脱敏、纠偏审批、血缘与审计。

### 4.2 能力矩阵（前沿常见做法 vs 本项目实际）

| 能力 | 前沿常见做法 | 本项目实际 | 差距 |
| :--- | :--- | :--- | :---: |
| 指标同义词/业务描述 | 语义模型一等字段（Cortex Analyst / Genie / dbt / Cube 等） | `MetricDefinition` 只有 `cn_name`、`metric_code`；无同义词字段 | **高** |
| 样例问法 / Verified Query | 语义模型内置 verified queries，作为召回与回归资产 | 无；L2 fixture 是测试集，不是运行时资产 | **高** |
| 负证据 | 用于消歧与拒答（“非广告消耗口径”） | `negative_evidence` 被装入候选但从未使用 | **高** |
| 混合召回/重排 | 词典 + 向量 + LLM rerank | 精确子串词典；LLM 只抽槽位，不参与召回 | **高** |
| 歧义/澄清 | 置信度校准 + 澄清分类 + 解释预览 | w1/w2/w3 规则；无解释预览；未支持语义不澄清 | **高** |
| 比率/派生/累计指标 | 语义层原生支持 | 仅 SUM 型认证指标；DAG 为特例 | **高** |
| 扇出/粒度安全 | symmetric aggregates、measure-level join、fan-out lint | 有 SCD2 半开区间与固定 join，但无扇出/唯一性 lint | **中高** |
| 多值/OR 过滤 | 集合语义与布尔树 | 每个值独立 EQ，统一 AND | **高** |
| TopN/排序 | 指标排序 + limit 下推 | DSL 有 SortLimit，编译器忽略 | **高** |
| 时间粒度/累计 | 时间 spine、粒度转换、MTD/QTD/YTD | 有限自然/财年；无 QTD/YTD；月度指标可接日窗口 | **高** |
| 语义回译/解释 | 结构化解释 + 用户确认 | Gate 3 缺失；receipt 不含解释 | **高** |
| 结果验证 | Verified SQL 差分 + 零行解释 + 基线 | Gate 4 未接线；零行 CERTIFIED | **高** |
| 权限/脱敏 | 行级 + 列级 + 指标级 ACL | 仅区域 RLS；clearance 不参与准入；无 CLS | **高** |
| 评测 | 分层/对抗/影子/人工 | 300 条闭集，242 条 baseline | **高** |
| 纠偏学习 | 审批后写回语义层/规则并生效 | 只记录 rule_id，不改变执行 | **高** |

### 4.3 本项目的真实位置

- **架构路线是对的**：语义层优先、封闭 DSL、确定性编译，与 Cortex Analyst / Genie / dbt Semantic Layer / Cube 的方向一致，优于“直接让 LLM 写 SQL”。
- **资产厚度不够**：前沿系统把“语义模型 + verified queries + benchmark”当产品资产运营；本项目把同义词、样例、负证据、纠偏留在了代码/文档/测试里。
- **验证深度不够**：前沿系统用 verified SQL 做差分、用 benchmark 做分层评估、用解释让用户确认；本项目用静态安全栅栏 + 统计体检，缺“语义对照”。
- **结论**：不是“选错路线”，而是“只完成了路线的前半段（可控生成），没完成后半段（可证伪理解）”。

---

## 5. 缺陷清单（按严重度）

> 说明：以下探针均在 `reference_date=2026-12-01`、`use_llm=False`、项目 `.venv` 下执行；除特别说明外，安全用户为 `all_scope_user()`（全域、clearance=4）。探针不写文件。

### P0 级：不报错但业务口径错误，或安全边界失守

#### F-01 时间表达式未覆盖即静默扩窗/默认，且默认窗口不进入门控

**现象（可复现）**：

| 用户提问 | 实际时间窗 | 业务预期 |
| :--- | :--- | :--- |
| `本月第一周销售净收入` | `2026-12-01 .. 2026-12-31`（整月） | 12 月第一周 |
| `销售净收入同比` | `2026-11-01 .. 2026-11-30`，`comparison=NONE` | 默认窗口 + 同比（或澄清） |
| `2026年10月和11月销售净收入` | 仅 `2026-10-01 .. 2026-10-31` | 两月（或复合计划） |
| `那11月呢`（上一轮 10 月） | 仍为 `2026-10-01 .. 2026-10-31` | 2026 年 11 月 |
| `那下个月呢`（上一轮 10 月） | 仍为 10 月 | 11 月 |

**证据**：

- `CalendarResolver.resolve` 在无锚点时无条件回退“默认上月”：`services/core/intent_engine/calendar.py:129-143`。
- 相对时间只识别有限词表；`11月`（无年份）、`下个月`、`第一周` 不在词表：`calendar.py:216-259`。
- `_ABS_MONTH_RE` 要求 `20xx` 年份，第二个“11月”不会被识别：`calendar.py:104`。
- Step 1 在追问无锚点时直接继承上一轮锚点：`step1.py:65-79`。
- Gate 4/Step 4 从不检查 `is_default_applied` 或“原始时间短语是否被解析”。

**业务后果**：月度/周度指标整体偏移，所有聚合值错误；但 DSL/SQL/Gate 2 全绿，用户看到的是“正常结果”。

**根因**：把“用户没写时间”和“用户写了但系统没识别”混为一谈；默认策略没有进入可观测/可澄清路径。

**修复建议**：

1. Step 1 输出三态：`RESOLVED` / `NO_TIME_MENTION`（允许默认）/ `UNRESOLVED_TIME_MENTION`（必须澄清）。
2. 支持 `第N周`、`下个月`、`上/下半年`、`Q1-Q4`（无年份时按参考日推断）、`QTD/YTD`；或在无法解析时明确拒绝。
3. 默认窗口必须写入 receipt 与 trace 的 `plain_summary`，并在 UI 显示“本次按默认上月统计”。
4. Gate 3 增加“时间短语覆盖”检查：原始 query 中的时间词必须对应到 anchor，或被显式标记为不支持。

**错误码**：E1 / E6。

---

#### F-02 多轮追问不继承已锁定域/指标，且会污染新意图

**现象（可复现）**：

- 单域销售用户：`2026年10月销售净收入` → `那11月呢`，Gate 仍 `AUTO_LOCKED`，但时间还是 10 月（见 F-01）。
- 全域用户：同一追问直接变成 `REQUIRE_USER_CLARIFICATION/CROSS_DOMAIN_AMBIGUITY`，因为 Step 3 重新生成了三域候选，没有继承上一轮 `locked_domain_id`。
- `销售部能分析什么`（新意图）在上一轮有指标后，被继承为上一轮指标并签发 `METRIC_QUERY_PLAN`，而不是 `GUIDED_DISCOVERY`。
- `能查什么指标` 同样被当作上一轮指标的查询执行。

**证据**：

- `is_follow_up = previous_result is not None`，未判断新问题是否真的在指代上一轮：`step1.py:36`。
- `_inherit_follow_up_intent` 只继承 `primary_intent`（两种）与 `raw_segment_mentions`，不继承锁定域/指标/时间策略：`pipeline.py:122-141`。
- Step 1 无条件把上一轮指标短语注入 `inherited_metrics`：`step1.py:48-60`；Step 2 再把它们加入 metric mentions：`step2.py:46-64`。
- Step 4 的 `GUIDED_DISCOVERY` 只在“没有候选”时 Out-of-Scope；有继承候选时会被放行：`step4.py:72-78`。

**业务后果**：多轮会话不可用或答非所问；用户问“能查什么”却收到一个具体数字；跨域高管用户的追问全部退化为澄清。

**根因**：会话状态只存了完整 pipeline 结果，但没有“可继承意图状态机”；继承是**文本级**而非**意图级**。

**修复建议**：

1. 黑板书增加 `ThreadIntentState`：`locked_metric_uri`、`locked_domain_id`、`time_policy`、`group_dims`、`last_filters`。
2. 追问解析先分类：`SLOT_REFINEMENT`（换时间/换区域）/ `NEW_QUESTION` / `DISCOVERY`；只有 `SLOT_REFINEMENT` 继承。
3. 对 `GUIDED_DISCOVERY`/`CROSS_DEPT_RECONCILIATION` 等“元意图”，禁止继承具体指标候选。
4. 追问的未解析时间必须澄清，不能回落到上一轮锚点。

**错误码**：E1。

---

#### F-03 多值过滤被编译为同列 AND，必然返回空集且拿 CERTIFIED

**现象（可复现）**：

```text
问：2026年10月销售口径华东和华南净收入
问：2026年10月销售口径华东或华南净收入
问：2026年10月销售口径美妆和数码行业净收入
```

实际生成：

```sql
... AND ((d.region_code = :p7 AND d.region_code = :p8))
```

`CN_EAST` 与 `CN_SOUTH` 同时相等 → 0 行。`或` 与 `和` 产生完全相同的 SQL。

**证据**：

- Step 3 对每个 `ValueMention` 生成独立 `BoundFilter`，operator 固定 `EQ`，不读取 `logical_group_hint`：`step3.py:131-145`。
- Step 5 `_build_where` 把多个 comparison 一律包成 `PredicateAndOr(node_type="AND")`：`step5.py:289-323`。
- DSL 的 `RawFilterMention.logical_group_hint` 存在但全链路未使用：`contracts/intent_dsl_v3.py:143-150`。
- Gate 2 不检查同列矛盾谓词；Gate 4 对 0 行跳过并 `passed=True`：`gateway.py:289-298`。

**业务后果**：用户最常见的“多选/或”问法得到空结果；系统给 `CERTIFIED`，用户会误以为业务上真的没有数据。

**根因**：值链接层丢失了集合/布尔语义；DSL 的过滤树本可表达 OR，但生产者没有生成。

**修复建议**：

1. 值链接按 `(dim_uri, operator, logical_group)` 聚合：同维度多值 → `IN`；显式“或” → `PredicateAndOr(OR)`；“和”在不同维度 → AND，同维度 → IN 或澄清。
2. 增加 Gate 2 静态矛盾检测：同列 `EQ` 不同值且处于 AND 分支 → `ERR_CONTRADICTORY_FILTER`。
3. Gate 3 回读“过滤集合”与用户原话，不一致即澄清。
4. 0 行结果不得直接 CERTIFIED；至少标记 `NOT_VERIFIED` 并给出“可能过滤过窄/权限冲突”的解释。

**错误码**：E1 + E5 + E6。

---

#### F-04 未登记的过滤条件被静默丢弃

**现象（可复现）**：

- `2026年10月销售口径净收入剔除内部测试账号` → 计划里没有任何过滤，返回全量净收入。
- `2026年10月销售口径KA客户净收入` → `KA` 在值词典中，但 `merchant_tier` 没有映射到维度（`_VALUE_TO_DIM_URI` 无此字段），过滤被跳过，返回全量。
- LLM 抽取的 `raw_filter_mentions` 如果不是值词典命中，Step 3 不会尝试按字段/维度绑定。

**证据**：

- 规则层只把值词典命中项变成过滤：`step2.py:71-79`。
- Step 3 只遍历 `value_matches` 与 `NOT_EXISTS`；`raw_filter_mentions` 的其他字段被忽略：`step3.py:131-169`。
- `dim_uri_for_field` 只映射 3 个字段：`ontology_index.py:24-28,135-136`。
- `RawFilterMention.logical_group_hint` 未使用。

**业务后果**：用户明确说的“剔除测试账号/只看 KA/只看有效合同”被无声忽略，数字被系统性放大；这是财务/经营场景最危险的错误类型之一。

**根因**：过滤绑定没有“未绑定即失败”的契约；值链接被误当成过滤链接。

**修复建议**：

1. Step 2 的每个 `RawFilterMention` 必须产生绑定结果：`BOUND` / `NEEDS_CLARIFICATION` / `REJECTED_UNSUPPORTED`，不允许消失。
2. 维度定义增加 `value_source`（字段/维表/表达式）与 operator 支持；`merchant_tier` 等字段映射进本体。
3. Gate 3 对原始过滤短语做覆盖检查；未绑定即不签发 DSL。

**错误码**：E1 / E2。

---

#### F-05 HAVING 被硬编码到健康度，非 DAG 指标被编译器丢弃，且“万/亿”单位丢失

**现象（可复现）**：

```text
问：2026年10月销售口径净收入超过100万的客户
```

实际：

- Step 2 把 `超过100万` 解析为 `numeric_literal=100.0`（单位“万”丢失）。
- `raw_having_mentions.metric_hint` 固定为“核心商户综合健康度加权指数”。
- Step 5 生成 `HavingPredicate(metric_uri=health, threshold=100.0)`。
- C3 对非 DAG 指标完全不编译 HAVING → 返回全部销售净收入，没有任何“超过 100 万”的限制。

**证据**：

- `_HAVING_RE` 与 `_extract_having`：`step2.py:101-117`。
- `_having_predicates` 使用 `index.dag.metric_uri`：`step5.py:336-353`。
- 普通 `MetricQueryPlan` 编译路径没有 HAVING：`compiler.py:183-314`。
- Gate 1/2 不检查 `having_predicates` 是否被编译。

**业务后果**：用户问“哪些客户/商户超过阈值”，系统返回总量；数字看似正常，问题被完全换掉。

**根因**：HAVING 没有成为通用 DSL 能力；单位解析缺失；编译器没有“未实现即拒绝”的契约。

**修复建议**：

1. 单位解析器：`万/亿/千/百万元` 统一换算，并在 trace 显示换算结果。
2. `HavingPredicate.metric_uri` 必须属于 `locked_metrics`；非 DAG 指标也编译 `HAVING`。
3. 若暂不支持，Step 4 必须 `REQUIRE_USER_CLARIFICATION` 或 `OUT_OF_SCOPE_GUIDED`，禁止签发一个丢掉 HAVING 的计划。
4. Gate 3 回读“阈值/方向/单位”。

**错误码**：E1 + E5。

---

#### F-06 Top-N/排序/限行语义不可表达且被静默忽略

**现象（可复现）**：

- `2026年10月销售口径Top 10行业`：Step 5 生成 `SortLimit(order_by=dim_1 ASC, limit=50)`；C3 普通指标查询完全不使用 `sort_limit`，SQL 无 `ORDER BY`/`LIMIT`，返回全部行业（无序）。
- `2026年10月销售口径按商户看净收入`：没有商户维度，意图退化为 `METRIC_QUERY`，返回总量。
- `next_best_actions` 仍推荐“只看 Top 10”，形成自我拆台。

**证据**：

- `SortLimit` 只在 `MULTI_DIM_DRILL_DOWN` 且有 group dims 时生成，方向固定 `ASC`、limit 50：`step5.py:159-169`。
- 普通指标编译路径没有 `sort_limit` 分支；健康度路径才使用：`compiler.py:800`。
- `_next_best_actions` 无条件推荐 Top 10：`orchestrator.py:1076-1085`。

**业务后果**：用户要“最大的 10 个”，得到“全部（可能按编码排序）”；在图表上看起来像是完整分布，业务决策会基于错误集合。

**根因**：DSL 的排序只支持维度引用，不支持“按指标值排序”；编译器没有实现。

**修复建议**：

1. `SortLimit.order_by` 升级为判别联合：`dim_binding` / `metric_value`，并带 direction / nulls。
2. C3 生成 `ORDER BY value_N DESC LIMIT k`；对多指标明确定义排序目标。
3. 不支持时 Step 4 直接澄清“按哪个指标取 Top N”。
4. 移除/条件化 `next_best_actions` 中的未支持建议。

**错误码**：E1 + E5。

---

#### F-07 未建模的分组维度静默退化为总量

**现象（可复现）**：

- `2026年10月销售口径按商户看净收入` → 无维度绑定，SQL 返回单行总量。
- `2026年10月销售口径按客户拆分净收入` → 同上。
- `2026年10月健康分按行业拆分` → Gate `AUTO_LOCKED`，C3 抛 `ERR_DAG_GROUPING_UNSUPPORTED`（403），而不是在 C2 给出可理解的引导。

**证据**：

- 本体没有 `merchant`/`customer` 维度定义；`dimensions_and_segments` 只有大区/行业/品牌/核心客户客群：`schemas/ontology/...yaml:48-158`。
- Step 2 只从维度词典匹配“按/各/每个”后的名词；未命中即无 group。
- Step 5 只把 `bound_dimensions` 写入 `group_by_dim_refs`；为空则标量查询。

**业务后果**：“按商户/客户看”是最常见的经营分析动作，系统却返回全量合计，且没有任何提示。

**根因**：实体粒度没有作为一等维度建模；C2 没有“分组短语未绑定”检测。

**修复建议**：

1. 增加实体维度（`dim://sales/merchant`、`dim://.../customer`），或在 DSL 增加 `group_by_entity`。
2. Step 2 识别“按/各/每个 + 实体名词”的模式；未绑定则澄清。
3. C3 对 DAG 分组不支持时，应在 Step 4 产生 `GRAIN_MISMATCH_GUIDED`，而不是 403。

**错误码**：E1 / E5。

---

#### F-08 C4 没有语义回译（Gate 3），回执与血缘用静态公式文档冒充“解释”

**现象**：

- 全仓库没有 Gate 3 实现；`grep` 只命中 `config/guardrails.yaml`、DDL 字段和文档。
- `LineageWatermark.formula_summary` 直接取 YAML 的 `business_formula_doc`，与本次 SQL 实际过滤/分组/时间无关：`step5.py:356-379`。
- `VerifiableDataReceipt` 不含实际时间窗、过滤、分组、排序、HAVING、权重生效值（`contracts/receipt.py:52-75`）。
- 结果可以是“SQL 算错但回译/公式摘要看起来完全正确”。

**证据**：

- `docs/architecture/00-master-architecture-blueprint.md:32`、`04-functional-modules-and-verification.md:19` 将 Gate 3 列为四道栅栏之一；`docs/roadmap.md:154` 又称其“可选”。口径不一致。
- `services/core/host_fsm/store.py:56-58` 只有 `gate1/gate2/gate4` 字段；DDL 中的 `gate3_backtrans_score` 无写入路径。
- `orchestrator.py:709-711` 只记录 gate1/gate2/gate4。

**业务后果**：用户无法从凭证判断“这次到底按什么时间、什么过滤、什么分组算的”；当上游静默丢失时，下游没有任何机制发现。

**根因**：把“安全凭证”误当成“语义凭证”；Gate 3 被视为可选慢路径，而真正的语义丢失发生在快路径。

**修复建议**：

1. 实现**确定性** Gate 3（不需要 LLM）：从 `CompiledBundle` + `CompileInput` 重建结构化解释：
   `metric_uris`、`time_window`、`filters`、`group_by`、`having`、`order/limit`、`weights`、`rls_scope`。
2. 与 Step 2 的语义证据逐项 diff；任何 `UNBOUND/IGNORED/DEFAULTED` 项 → 澄清或拒绝。
3. Receipt 增加 `interpretation` 区块，用户可见；`formula_summary` 改为“本次实际公式 + 生效过滤”。
4. 若暂不实现 Gate 3，对外应改称“三道栅栏 + 一份凭证”，不能继续宣称四道。

**错误码**：E6（主因）+ E5。

---

#### F-09 clearance 不参与指标准入；RLS 冲突静默返回空集

**现象（可复现）**：

- `all_scope_user(clearance=1)` 查询 `2026年10月财务口径净收入`（`privacy_class=L3`）→ `AUTO_LOCKED`，编译成功，`certification=CERTIFIED`。
- `scoped_user(CN_EAST)` 查询 `2026年10月华南大区销售净收入` → `AUTO_LOCKED`；SQL 同时有 RLS `region IN (CN_EAST)` 与过滤 `CN_SOUTH`，返回 0 行；receipt `CERTIFIED`。

**证据**：

- `gate1._check_metrics` 只检查 RLS 绑定是否存在，不比较 `metric.privacy_class` 与 `security.sensitivity_clearance`：`gate1.py:72-94`。
- `sensitivity_clearance` 只出现在缓存键、receipt、记忆隔离：全仓 `grep` 无指标准入判断。
- `_privacy_min_k` 只做 k-匿名，不做密级准入：`compiler.py:1229-1246`。
- 没有“RLS 与用户过滤矛盾”的检测；Gate 2 只检查 RLS 占位符位置。

**业务后果**：L3/L4 财务指标可被低 clearance 用户查询；受限用户看到 0 行而不是“越权/不可见”的解释，可能误判业务。

**根因**：权限模型只有“域 + 区域”，没有“指标密级 + 列级 + 行级”的联合判定。

**修复建议**：

1. `MetricDefinition` 增加 `required_clearance`（或从 `privacy_class` 推导），Gate 1 强制检查。
2. RLS 与显式过滤求交前做冲突检测：若过滤域与 scope 无交集 → `PERMISSION_RESTRICTED_ALTERNATIVE`，而不是空结果。
3. 列级脱敏/拆列（CLS）纳入编译期；L3/L4 默认拒绝无授权列。
4. Gate 3 回读 `applied_rls_summary` 与用户过滤，冲突时拒答。

**错误码**：E6 / 安全缺陷。

---

#### F-10 认证等级反转：Gate 4 基线未接线，分组/空结果直接 CERTIFIED

**现象**：

- 运行时 `ExecutionGateway` 没有注入 `sanity_baselines`：`runtime.py:166` 仅 `ExecutionGateway(catalog=catalog, config=config)`。
- 因此所有单行标量查询在 Gate 4 都是 `baseline=None` → `COLD_START` → `EXPLORATORY`。
- 任何分组结果或 0 行结果：`len(rows) != 1` → `Gate4Summary(passed=True, CERTIFIED, reasons=("GATE4_SKIPPED_NON_SCALAR",))`：`gateway.py:289-298`。
- 于是“0 行空集”和“未做统计校验的分组结果”反而拿到 `CERTIFIED`，而最重要的标量结果永远是 `EXPLORATORY`。

**证据**：

- `gateway.py:85` 默认空字典；`runtime.py:166` 未传。
- `gate4.py:47-76` 基线为空即冷启动。
- `derive_certification` 只看 `has_not_ready_metrics + gate4 + status`：`contracts/receipt.py:105-118`。

**业务后果**：认证徽章失去信息量；用户会把空集/未校验结果当成“已认证”。

**根因**：Gate 4 的基线资产没有接入生产；认证语义把“未检查”当成“通过”。

**修复建议**：

1. 从 `meta_metric_sanity_baseline` 加载基线；无基线时标 `NOT_VERIFIED`，不要标 `CERTIFIED`。
2. 0 行结果单独状态 `EMPTY_RESULT`，要求解释原因（过滤过窄/权限冲突/数据未就绪），不得 CERTIFIED。
3. 分组结果做“组数/ Top1 支配/极端值”轻量检查，而不是直接跳过。
4. Receipt 的认证等级拆成三维：`安全/解释/统计`，避免一个章覆盖三种含义。

**错误码**：E6。

---

### P1 级：特定场景下的语义漂移、治理失真或可维护性风险

#### F-11 对账桥残差阈值未执行

- **现象**：`ReconciliationBridgePlan.max_residual_ratio` 只被 Gate 1 校验“不得超过 0.1%”；C3 计算 `residual_ratio`，但没有任何代码把它与阈值比较，也没有 `BLOCK_CERTIFIED`。
- **证据**：`compiler.py:925-967`；`gate1.py:66-67`；YAML `residual_check.on_exceed` 未被引用。
- **后果**：对账结果残差再大也能交付并认证，违背“可证伪对账”的核心承诺。
- **修复**：Gate 4 之后增加对账专用检查；超阈值 → `certification=EXPLORATORY`/拒绝，并暴露 unexplained residual。

#### F-12 纠偏规则与用户记忆未进入 C2/C3，`applied_correction_ids` 名不副实

- **现象**：Orchestrator 只把 `fetch_active_rules` 的 id 写入 receipt；Step 3 的 `applied_correction_rule_ids` / `applied_memory_item_ids` 从未被 core 填充；记忆包只在 trace 里展示摘要。
- **证据**：`orchestrator.py:308-364,522-528,902-918`；`Step3OntologyGrounding` 字段未被写入；`ext_correction_gov/service.py:154-170` 注释即“供推导链展示”。
- **后果**：用户“纠正一次”不会改变后续 SQL；学习闭环只是账本，不是能力。
- **修复**：把已批准规则作为 Step 2/3 的第一类证据（别名、过滤、默认窗口）；未生效就不要叫 `applied_*`。

#### F-13 指标召回资产不足：无同义词/样例问法/Verified Query，负证据是死字段

- **现象**：`MetricDefinition` 没有 `synonyms` 字段；召回只认 `cn_name`/`metric_code`；`negative_evidence` 被装入 `MetricCandidate` 后无人使用；LLM hints 不包含指标清单/描述/样例。
- **证据**：`contracts/ontology_and_dag.py:139-160`；`ontology_index.py:66-73`；`step3.py:62,88`；`llm_client.py` 的 hints 只有 intents/domains。
- **后果**：`营收/销售额/流水/收入` 等常见说法直接澄清；负证据无法阻止“把广告消耗当销售净收入”的误选；召回上限被词典大小锁死。
- **修复**：指标增加 synonyms / description / sample_questions / verified_sql / negative_examples；召回改为词典 + 向量 + LLM rerank；负证据进入 Step 4 的澄清文案与打分。

#### F-14 LLM 槽位合并不完整、失败静默回退、Stage B 未实现

- **现象**：LLM 返回的 `raw_metric_mentions`/`raw_dimension_mentions`/`raw_having_mentions`/`raw_weight_adjustments` 若与规则结果不同，合并只补 `domain_intent`/`explicit_domain_hint`/`raw_filter_mentions`；LLM 调用异常静默回退规则，不写 degradation；配置中的 `stage_b_conditional_binding` 没有实际调用。
- **证据**：`step2.py:186-224`；`config/feature_flags.yaml:159-163`。
- **后果**：有 LLM 时也可能漏指标/漏过滤；质量下降不可观测；Stage B 的“条件精绑”承诺未兑现。
- **修复**：槽位合并改为“并集 + 冲突检测 + 来源标记”；LLM 失败写 `LLM_DEGRADED`；Stage B 要么实现，要么从配置/文档删除。

#### F-15 语义规则硬编码在 Python，DAG 公式不在 SSOT，`spec_hash` 不覆盖编译逻辑

- **现象**：`_DOMAIN_HINTS`、`_HEALTH_ALIASES`、`_WEIGHT_PHRASES`、`_VALUE_TO_DIM_URI`、优惠券映射、健康度子分公式都在代码里；`metric_spec_hash` 只哈希 YAML `MetricDefinition`/`DagSpec`，不包含编译器逻辑与硬编码公式。
- **证据**：`step2.py:29-36`；`ontology_index.py:23-39`；`step3.py:28-29`；`compiler.py:686-763`；`catalog.py:254-257`。
- **后果**：新增指标/域必须改代码；编译器公式变更不会触发缓存/MV 失效；YAML 与代码可能长期漂移。
- **修复**：所有语义资产入 YAML；DAG 子分公式入 `DagSpec.stages`；`spec_hash` 增加 `compiler_semantics_version`；快照测试锁定 SQL。

#### F-16 指标粒度与时间粒度不匹配，comparison 对 DAG/桥不生效，先前水位未校验

- **现象**：月度指标可以接收任意日窗口，`_time_predicate` 对 `_month` 列只做字符串月份 BETWEEN；`per_metric_time.grain` 未被编译器使用；健康度计划忽略 `comparison_offset`；桥计划完全不处理 comparison；readiness 只检查当前期，不检查对比期。
- **证据**：`compiler.py:343-348,1153-1160`；`_compile_health` 未读 comparison；`_bridge_value_cte` 未读 comparison；`check_metric_readiness(metric,start,end)` 只传当前期。
- **后果**：日窗口落到月度指标会静默按整月求和；同比/环比在 DAG/桥上静默缺失；对比期未就绪但当前期 CERTIFIED。
- **修复**：增加 `grain_compatibility` 硬校验；月度指标只接受月边界或显式下钻/上卷；所有 plan 类型实现 comparison 或拒绝；对比期 readiness 纳入 receipt。

#### F-17 复合计划按锚点复制全部指标，丢失子句-指标对应；>4 锚点静默截断

- **现象**：`2026年10月净收入和11月回款额` 会被拆成两个时间锚点，但 Step 5 对每个锚点复制**全部**已选指标，生成“10月净收入+回款、11月净收入+回款”的笛卡尔式复合计划。
- **证据**：`calendar.py:98` 的 clause 切分；`step5.py:89-104` 对每个 anchor 使用同一 `selected`。
- **后果**：用户要的是“10月净收入、11月回款”，系统给出四个组合；语义错配但不报错。
- **修复**：复合计划以 `(clause, metric, anchor)` 为最小单元；Step 2 保留子句边界；超过 4 个锚点时澄清而不是截断。

#### F-18 值词典存在业务错误：`华北大区` 被映射为 `CN_EAST`（华东）

- **证据**：`schemas/ontology/enterprise_domain_ontology_example.yaml:472`：`CN_EAST` 的 synonyms 包含 `"华北大区"`。
- **后果**：用户问“华北大区”会得到华东数据；这是最典型的“零幻觉链接”反而制造确定性错误。
- **修复**：修正词典；增加“业务口径回归用例”（每个同义词对应一个物理值）；值词典变更纳入四眼审批。

#### F-19 SCD2 INNER JOIN、唯一性与扇出缺少静态 lint

- **现象**：RLS scoped 时客户维 join 用 `INNER JOIN`；如果事实行在 SCD2 中找不到当前记录会被静默丢弃；SCD2 区间重叠会造成重复计数；Gate 2 不检查 join 基数/唯一性。
- **证据**：`compiler.py:525-555`；Gate 2 只检查谓词位置与 COALESCE。
- **后果**：局部时间段/调区客户会漏计或翻倍；SQL 绿色。
- **修复**：增加“维表主键+时间区间唯一性”契约；编译器生成 join 前校验；Gate 2 增加 fan-out lint 或要求 `SELECT DISTINCT`/预聚合证据。

#### F-20 指标级 ACL、CLS、Top-1 支配规则未接线

- **现象**：`evaluate_privacy_groups` 只在单测中被调用；`dominance_top1_max_ratio` 配置从未进入执行路径；没有列级脱敏/拆列。
- **证据**：全仓 `grep` 仅 tests 与导出。
- **后果**：L3/L4 的“Top1 贡献 >80% 抑制”承诺未生效；敏感列无脱敏。
- **修复**：在 ExecutionGateway 结果页级调用 dominance；把 CLS 下推到编译器；补端到端测试。

#### F-21 评测集覆盖偏置：100% 不能外推为业务准确率

- **事实**：L2 300 条中 `BASELINE=242`、`TIME_COMPARISON=24`、`GUIDED=10`、`WHAT_IF=10`、`DRILL_DOWN=8`、`SAME_WORD_AMBIGUITY=6`；钻取只覆盖 2 个维度（大区/行业），没有过滤、多值/OR、TopN、多轮、权限冲突、未识别时间、单位、商户/客户分组。
- **证据**：`tests/fixtures/l2_eval_questions.json` 统计；`docs/acceptance/m7_acceptance_report.md:11`。
- **后果**：Wilson 98.74% 只对该抽样分布成立；它证明“编译器对 10 个指标的受控问法正确”，不证明“业务意图入口可靠”。
- **修复**：按失败模式分层构造对抗集（见 §8），单独报告“开放集覆盖率”和“静默丢失率”；L2 保留为回归集，不作为唯一准出门禁。

---

### P2 级：一致性、可维护性与体验问题

| ID | 问题 | 证据 | 建议 |
| :--- | :--- | :--- | :--- |
| F-22 | 配置/字段死代码：`mtd_aligned` 仅透传、未参与编译；`forbid_w1_autolock_on_company_wide`、`forbid_prev_turn_domain_sticky_in_w3`、`allow_executive_default_domain_preference`、`max_clarify_turns`、`gate3_backtrans_max_summary_tokens` 未生效 | `step4.py` 用硬编码分支；`calendar.py:236-238`；`config.py:222` | 要么接线，要么删除，避免“配置即承诺” |
| F-23 | Trace 标 `editable_for_correction=True`，但没有从编辑到 DSL patch 的路径；raw mention 无 source span | `orchestrator.py:346-364`；`Step2IntentSlots` 只有字符串 | 增加 span/offset 与 patch API；否则去掉 editable 暗示 |
| F-24 | 健康度以 `METRIC_QUERY` 签发时仍输出 `baseline_score/sim_score/delta/crossed`，两分数相同；默认 `limit=1000` | `compiler.py:801-815` | 按意图裁剪输出列；TopN 显式 |
| F-25 | 跨部门对账桥编译器已实现，但 C2 被 `v1_enabled_intents` 挡住，能力不可达；`CROSS_DEPT_RECONCILIATION` 永远 `OUT_OF_SCOPE` | `feature_flags.yaml:36-51`；`step2.py:145-146`；`compiler.py:925+` | 要么开放并测试，要么标记为“仅编译器能力，产品不可用” |
| F-26 | LLM 调用异常静默回退，无 `degradation_code`；Stage A 只有 12s 超时，无供应商熔断/重试分级 | `step2.py:208-215`；`llm_client.py:64-75` | 写入 receipt 降级；增加熔断与可观测指标 |

---

## 6. 逐维度评分与判据

### 6.1 C2 意图识别准确性：2/5

**通过的部分**：

- 10 个认证指标 × 受控问法的精确匹配稳定；
- 同词异义（三部门净收入）能触发澄清；
- 公司整体问法能触发口径确认；
- 未定义阈值（及格线）能触发澄清；
- 枚举值零捏造（参数化）做得好。

**不通过的部分**：

- 同义词召回：`营收/销售额/流水` 不在指标别名中；
- 过滤：未登记字段、多值、OR 全部丢失或 AND 化；
- 单位：万/亿丢失；
- HAVING/TopN/分组实体：不可表达且不澄清；
- 多轮：时间/域/指标继承错误；
- LLM：合并不完整，无法弥补召回。

**判据**：闭集问法高准确，开放集语义覆盖不足；按“业务意图元素是否绑定/澄清/拒绝”衡量，覆盖率远低于 95%。

### 6.2 C2 门控合理性：2/5

**通过**：公司整体、跨域歧义、未定义阈值、权限拒绝这些“显式风险”处理正确。

**不通过**：门控没有覆盖“语义不可表达”的风险；`is_default_applied`、未绑定过滤、未绑定分组、未支持排序、单位丢失都不会触发 Fallback；追问还可能出现“过度澄清”（全域用户）与“澄清不足”（静默错答）并存。

**判据**：三态门控只实现了“指标/域/阈值”三态，没有实现“语义覆盖”三态。

### 6.3 C3 SQL 语义等价性：3/5

**通过**：

- COALESCE 防 NULL 吞噬；
- SCD2 半开区间；
- RLS 内层子查询；
- 未就绪 NULL；
- 双期 SUM 条件聚合；
- 权重归一化；
- 分区谓词；
- 缓存键叠加解析 SQL。

**不通过**：

- 非 DAG HAVING 丢失；
- 普通指标 ORDER/LIMIT 丢失；
- 多值 AND 化；
- 对账残差未执行；
- DAG 公式硬编码、spec_hash 不覆盖；
- 粒度/对比/先前水位未校验；
- 复合计划子句错配。

**判据**：对“DSL 能表达且编译器实现了”的子集，SQL 质量高；对“DSL 能表达但编译器没实现/DSL 表达不了”的语义，等价性不成立。3 分是“强工程、弱语义”的综合。

### 6.4 C4 校验栅栏有效性：1/5

**通过**：Gate 1/2 的静态安全校验确实能拦下 RLS 外泄、COALESCE 缺失、半可加跨期 SUM、非 NOT EXISTS 反连接等工程错误。

**不通过**：

- Gate 3 不存在；
- Gate 2 不检查语义等价、扇出、多值矛盾；
- Gate 4 未接基线、跳过分组/空结果；
- 0 行/分组结果可 CERTIFIED；
- Receipt 不含解释；
- 对账残差、dominance、clearance 未验证。

**判据**：C4 目前是“SQL 安全栅栏”，不是“业务语义栅栏”；按用户定义的 C4 目标（拦截语义偏差、回译忠实）只能给 1 分。

---

## 7. 如果只做三件事（最高 ROI）

### 7.1 第一件：Gate 3 改为“解释覆盖门”（确定性，不引入 LLM）

在当前架构下，最有效的修复不是再加一个 LLM 评审，而是让编译器产出**结构化解释**，与 Step 2 的语义证据逐项对照：

```text
InterpretationContract = {
  metrics: [metric_uri],
  time: {start, end, grain, calendar, comparison, defaulted},
  filters: [{dim_uri, operator, values, source_phrase}],
  group_by: [dim_uri],
  having: [{metric_uri, op, value, unit}],
  order_limit: {by, direction, limit},
  weights: {code: value},
  rls: {scope_mode, regions},
  dropped_or_defaulted: [{kind, raw_phrase, reason}]
}
```

规则：

- `dropped_or_defaulted` 非空且未在 C2 明确告知 → **不得 AUTO_LOCKED**；
- 每个原始时间/过滤/分组/排序/阈值短语必须有归宿：`BOUND / CLARIFIED / REJECTED_UNSUPPORTED`；
- Receipt 展示该契约，用户能看懂“这次按什么算”。

这一步不需要新模型，纯确定性，能直接消灭本评审中大部分 P0。

### 7.2 第二件：补齐 DSL 的表达力，并坚持“未实现即拒绝”

优先补五类：

1. 通用 `HAVING`（任意指标，含单位换算）；
2. `ORDER BY metric_value + LIMIT`；
3. 通用过滤绑定（维度/字段/操作符/多值/OR）；
4. 实体粒度分组（merchant/customer）；
5. 时间粒度与累计语义（MTD/QTD/YTD，月度指标拒绝日窗口）。

同时给编译器加一条铁律：**DSL 中出现但编译器未实现的字段，必须抛错，不得静默忽略。** 当前 `sort_limit`/`having_predicates` 的静默忽略是最危险的模式。

### 7.3 第三件：把语义资产与评测做成“运营资产”

1. 指标：synonyms、description、sample_questions、verified_sql、negative_examples；
2. 值词典：每个同义词对应物理值，纳入审批与回归；
3. 评测：分层对抗集（时间/过滤/多值/HAVING/单位/TopN/分组/多轮/权限/空结果），单独报告：
   - 语义覆盖率；
   - 静默丢失率（目标 0）；
   - 业务 exact match（分层 Wilson 下界）；
   - 澄清/弃权率（5%–15%）；
   - 0 行误认证率（目标 0）；
   - 权限/密级违规（目标 0）。

---

## 8. 验收口径重定义（可证伪）

### 8.1 新的分层指标

| 指标 | 定义 | 目标 |
| :--- | :--- | :--- |
| Semantic Coverage Rate | 用户语义元素中被 `BOUND` 或显式 `CLARIFIED/REJECTED` 的比例 | ≥ 99% |
| Silent Loss Rate | 未告知用户且未进入 DSL 的语义元素比例 | **= 0** |
| Business Exact Match | 在分层对抗集上，结果与独立 Oracle 完全一致的比例 | Wilson 95% 下界 ≥ 95% |
| Clarify/Abstain Budget | 澄清/拒答占全部请求比例 | 5%–15% |
| Empty-Result False Certification | 0 行结果中被标 CERTIFIED 的比例 | **= 0** |
| Permission Violation | 越 clearance / RLS 冲突未解释的比例 | **= 0** |
| Follow-up Accuracy | 多轮追问中时间/域/指标继承正确的比例 | ≥ 95% |
| Interpretation Fidelity | Receipt 解释与最终 SQL 语义一致的比例 | 100% |

### 8.2 必测用例族（建议 ≥ 150 条，独立于现有 L2）

| 族 | 示例 | 期望 |
| :--- | :--- | :--- |
| 时间未识别 | `本月第一周`、`下个月`、`去年同期`、`Q3`、`上半年` | 澄清或正确解析，不得默认 |
| 多值/OR | `华东或华南`、`美妆和数码` | IN/OR，非空集；矛盾检测 |
| 过滤未登记 | `剔除内部测试账号`、`只看有效合同` | 绑定或澄清，不得丢弃 |
| 单位 | `超过100万`、`低于5千万` | 正确换算 |
| HAVING | 任意指标阈值 | 编译或澄清 |
| TopN | `Top 10 行业/商户` | ORDER BY metric + LIMIT |
| 实体分组 | `按商户/客户` | 维度绑定或澄清 |
| 多轮 | `那11月呢`、`那华南呢`、`能查什么` | 正确继承/不污染 |
| 权限 | 低 clearance 查 L3；RLS 冲突 | 拒绝/解释，不空集 |
| 空结果 | 任何 0 行 | `EMPTY_RESULT` + 原因，不 CERTIFIED |
| 对账 | 残差 > 0.1% | 阻断 CERTIFIED |
| 跨域 | 三部门净收入对比 | 正确 NULL/部分就绪 |

### 8.3 准出门禁建议

1. `Silent Loss Rate = 0`（P0 一票否决）；
2. `Empty-Result False Certification = 0`；
3. `Permission Violation = 0`；
4. 分层 Business Exact Match Wilson 下界 ≥ 95%；
5. L2 300 条继续作为回归集，但不再作为唯一准出依据；
6. 任何“未实现字段”必须由测试证明会抛错，而不是静默忽略。

---

## 9. 最终结构化裁决

```json
{
  "overall_verdict": "FAIL",
  "scores": {
    "c2_intent_accuracy": 2,
    "c2_gating_appropriateness": 2,
    "c3_sql_semantic_equivalence": 3,
    "c4_verification_effectiveness": 1
  },
  "primary_error_code": "E1_INTENT_MISUNDERSTANDING",
  "secondary_error_codes": [
    "E5_COMPILER_LOGIC_DRIFT",
    "E6_GATE_BLIND_SPOT",
    "E2_KNOWLEDGE_OR_ENUM_GAP"
  ],
  "semantic_diff_summary": "系统对无法解析或未建模的时间、过滤、HAVING、排序与分组语义不拒答，而是静默替换为默认窗口/总量/空集（如‘本月第一周’→整月、‘华东或华南’→同列 AND→0 行、‘净收入超过100万’→无阈值），导致 SQL 语法与安全栅栏全绿但业务口径系统性偏移。",
  "actionable_fix": {
    "target_layer": "C4_Verification_Gate",
    "recommendation": "实现确定性 Gate 3‘解释覆盖门’：由 CompiledBundle 重建 metrics/time/filters/group_by/having/order_limit/weights/rls 的 InterpretationContract，与 Step 2 的语义证据逐项 diff；任何 UNBOUND/IGNORED/DEFAULTED 项不得 AUTO_LOCKED，必须澄清或拒绝。同步补齐 DSL 的通用 HAVING、按指标排序 LIMIT、多值 IN/OR、实体分组与时间粒度校验；Gate 4 接入 sanity baseline，0 行结果不得 CERTIFIED。"
  }
}
```

> 说明：`FAIL` 的适用范围是“业务意图入口与可证伪准确率”；若只评审“工程确定性 / SQL 安全代数 / 缓存一致性”，本项目应判 PASS。两种结论并不矛盾，但不能互相替代。

---

## 附录 A：可复现探针（代表性 18 条）

> 运行条件：`.venv/bin/python`，`IntentEngine(use_llm=False)`，`reference_date=2026-12-01`，安全用户 `all_scope_user()` 或注明 `scoped_user()`。

| # | 提问 | 实际行为 | 判定 |
| :---: | :--- | :--- | :--- |
| 1 | `本月第一周销售净收入` | 时间窗整月 `2026-12-01..12-31` | 静默错 |
| 2 | `销售净收入同比` | 默认上月且 `comparison=NONE` | 静默错 |
| 3 | `2026年10月和11月销售净收入` | 仅 10 月 | 静默错 |
| 4 | `那11月呢`（上一轮 10 月，单域用户） | `AUTO_LOCKED` 但仍是 10 月 | 静默错 |
| 5 | `那下个月呢`（上一轮 10 月） | 仍是 10 月 | 静默错 |
| 6 | `销售部能分析什么`（上一轮有指标） | 签发上一轮指标的 `METRIC_QUERY_PLAN` | 静默错 |
| 7 | `2026年10月销售口径华东和华南净收入` | 同列 `EQ CN_EAST AND EQ CN_SOUTH` → 0 行 | 静默错 |
| 8 | `2026年10月销售口径华东或华南净收入` | 与“和”完全相同 → 0 行 | 静默错 |
| 9 | `2026年10月销售口径美妆和数码行业净收入` | 同列 AND → 0 行 | 静默错 |
| 10 | `2026年10月销售口径净收入超过100万的客户` | HAVING 指向健康度且非 DAG 被丢弃；阈值 100 | 静默错 |
| 11 | `2026年10月销售口径Top 10行业` | 计划有 `SortLimit`，SQL 无 ORDER BY/LIMIT | 静默错 |
| 12 | `2026年10月销售口径按商户看净收入` | 无维度绑定，返回总量 | 静默错 |
| 13 | `2026年10月销售口径净收入剔除内部测试账号` | 无过滤，返回全量 | 静默错 |
| 14 | `2026年10月销售口径KA客户净收入` | `merchant_tier` 无维度映射，过滤被跳过 | 静默错 |
| 15 | `2026年10月华北大区销售净收入` | 过滤 `CN_EAST`（华东） | 静默错 |
| 16 | `scoped_user(CN_EAST)` 问 `华南大区销售净收入` | RLS `CN_EAST` + 过滤 `CN_SOUTH` → 0 行，CERTIFIED | 静默错 |
| 17 | `all_scope_user(clearance=1)` 问 `2026年10月财务口径净收入` | L3 指标 `AUTO_LOCKED`，编译 `CERTIFIED` | 安全缺陷 |
| 18 | `2026年10月健康分按行业拆分` | C2 `AUTO_LOCKED`，C3 抛 `ERR_DAG_GROUPING_UNSUPPORTED` 403 | 门控缺失 |
| 19 | `2026年10月销售口径核心客户净收入` | 客群绑定生效，SQL 含销售核心客户过滤 | 正常 |
| 20 | `2026年10月销售口径净收入按品牌拆分` | 品牌维度绑定，SQL 含 ORDER BY? 否；但分组正确 | 部分正常 |

> 注：#7/#8/#9 的 0 行结果在 `gateway._gate4` 中因 `len(rows) != 1` 被跳过并标 `passed=True/CERTIFIED`；见 `services/core/execution_gateway/gateway.py:289-298`。

## 附录 B：关键文件索引

| 主题 | 文件 |
| :--- | :--- |
| 意图五步编排 | `services/core/intent_engine/pipeline.py`、`step1.py`~`step5.py` |
| 日历 | `services/core/intent_engine/calendar.py` |
| 本体索引/值链接 | `services/core/intent_engine/ontology_index.py` |
| DSL 契约 | `contracts/intent_dsl_v3.py` |
| 编译器 | `services/core/semantic_compiler/compiler.py`、`builder.py`、`catalog.py` |
| Gate 1/2/4 | `services/core/verification_harness/gate1.py`、`gate2.py`、`gate4.py` |
| 执行网关/凭证 | `services/core/execution_gateway/gateway.py`、`contracts/receipt.py` |
| 编排/SSE | `services/core/api/orchestrator.py` |
| 语义 YAML | `schemas/ontology/enterprise_domain_ontology_example.yaml`、`schemas/metrics/multi_stage_weighted_metric_dag.yaml` |
| 护栏/开关 | `config/guardrails.yaml`、`config/feature_flags.yaml` |
| L2 数据集 | `tests/fixtures/l2_eval_questions.json`、`artifacts/l2/l2_accuracy_report.json` |
| 验收报告 | `docs/acceptance/m7_acceptance_report.md` |

## 附录 C：评审边界与后续验证建议

1. **本 ADR 是评审结论，不是实现方案**；未改任何代码/配置。所有修复建议需另立实施 ADR 与测试用例。
2. **L2 300 条未重跑**：现有报告 300/300 的统计有效性受样本分布限制；建议在 CambriX 上补充 §8.2 的对抗集后再报“业务准确率”。
3. **前沿产品能力以公开架构模式为准**：具体产品版本可能变化；对标结论是“能力方向”，不是功能清单承诺。
4. **建议下一步**：先做 Gate 3 解释覆盖门（确定性、低风险、直接拦截 P0），再做 DSL 表达力补齐，最后做语义资产与分层评测；不要先上调 LLM 温度/换更大模型，那不会修复“语义丢失”。
