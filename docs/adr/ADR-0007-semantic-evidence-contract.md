# ADR-0007：C2→C3 语义证据契约重构（Semantic Evidence Contract）

- **状态**：已实施（feat/semantic-coverage-gate，基于 `fa46cc4` + `7340829` + `36b6c20`）
- **日期**：2026-12-01
- **前置评审**：`ADR-0005`（Agentic Software Factory 七层评审，另一维度）、`ADR-0006`（意图入口业务语义保真度专项评审）
- **范围**：C2 意图入口、DSL 契约、C3 编译器边界、C4 Gate 3、LLM 槽位边界、指标密级准入
- **原则**：这次不是给某个查询打补丁，而是把“语义元素必须有归宿”变成跨 C2/C3/C4 的架构不变量。

---

## 0. 先回答三个问题

### 0.1 是不是架构本身出了问题？

**模块分层没有坏，坏的是跨边界契约。**

`intent_engine → semantic_compiler → verification_harness → execution_gateway` 的职责划分是合理的，也符合前沿语义层“先锁定口径、再确定性编译、再做验证”的方向。真正的问题是：

> C2 把“用户说了什么”压缩成了 `raw_*` 字符串列表，而 DSL 只能装下其中一部分；装不下的部分既不进入 DSL，也不进入凭证，最终在 C3/C4 之间形成**语义丢失黑洞**。

这不是某个 regex 写错，也不是某个阈值不对，而是 **C2→C3 之间缺少一个“语义证据契约”**。ADR-0006 已经用 18 条探针证明了这一点：`本月第一周` 变整月、`华东或华南` 变同列 AND、`净收入超过100万` 的 HAVING 被丢弃、`Top 10` 排序被忽略、追问时间不继承、`clearance` 不参与指标准入。

### 0.2 需不需要重构？

**需要边界重构，不需要推倒重写。**

- 不重写：Host FSM、单趟 SQLGlot 编译器、三键缓存、SCD2/RLS/COALESCE、Gate 1/2 的安全代数都值得保留。
- 要重构：C2 的输出模型、Step 3 的绑定模型、Step 4 的门控输入、C3 的解释契约、C4 的语义回读。
- 本次已把这条边界改造成：`SemanticMention → SemanticBinding → CoverageReport → InterpretationContract → Gate 3`，并让编译器对“未实现字段”硬失败。

### 0.3 LLM 为什么“整个项目没用”？

**不是架构选择，是边界接线断了，而且断了四次都没被看见。**

| # | 断点 | 证据 | 后果 |
| :---: | :--- | :--- | :--- |
| 1 | `.env` 的 key 只进 `RuntimeSettings`，没进 `os.environ`；`OpenAiCompatibleSlotLlm` 只读 `os.environ` | 本机实测 `settings.llm_api_key_present=True`，`client.api_key_present=False` | 本地运行永远走规则回退 |
| 2 | OpenCode Zen 网关要求 `x-opencode-session`，客户端没发 | 手动请求返回 `400 MissingSessionID`；补头后 `200`，模型可用 | 即使 key 传进来，也被网关拒绝 |
| 3 | `_slot_json_schema` 把 `domain_intent` 定义为普通 string，模型返回 `"sales"` | Pydantic 拒绝：`Literal['SINGLE_DOMAIN', ...]`；整个 LLM 包被丢弃 | LLM 输出无效，静默回退 |
| 4 | `llm_first_extract` 捕获所有异常直接回退，无日志/降级码；且 LLM 输出还要被精确词典二次 grounding | `step2.py` 异常分支；`step3.py` 精确 match | LLM 即使工作，也只能在“规则已能命中”的范围内起作用 |

**结论**：LLM 原本只被设计在 Stage A 槽位抽取，不在编译器/算术里，这是正确的；但 Stage A 本身没有真正接通。本次修复了 key/会话头/schema 枚举/并集合并/来源 grounding，并让 LLM 不得替用户猜部门、不得凭空发明过滤条件。真实调用已验证 `200` 且 Pydantic 通过。

---

## 1. 根因分类：哪些是架构问题，哪些不是

| 现象 | 根因层级 | 是否架构问题 | 本次处理 |
| :--- | :--- | :---: | :--- |
| 未识别时间静默变默认窗口 | 抽取与绑定混在一起；mention 没有状态 | **是** | 时间 mention + anchor 绑定；UNBOUND → 澄清 |
| 多值过滤 `AND` 化 → 空集 | 值链接层把“集合”表示成多个独立 EQ；DSL 过滤树没有承载集合语义 | **是** | 同维多值 → `IN`；FILTER mention 绑定到 bound filter |
| 未登记过滤被丢弃 | Step 2 只产出“能绑定的值”，不是“所有过滤意图” | **是** | FILTER mention 先抽取，再绑定；未绑定 → 澄清/拒答 |
| HAVING 丢失/指错指标 | DSL 有字段但编译器未实现，且 Step 2 硬编码健康度 | **是**（能力边界） | 覆盖门按 top allowed 指标判断；编译器 `_assert_supported_features` 硬失败 |
| TopN/排序被忽略 | DSL 有 `SortLimit`，编译器未实现 | **是**（能力边界） | 覆盖门标 UNSUPPORTED；编译器拒绝非维度排序；维度排序已实现 ORDER BY/LIMIT |
| 追问时间/域不继承 | 会话状态只有完整 pipeline，没有意图级状态 | **是**（状态模型） | 继承已锁定域；裸月份/下个月解析；GUIDED_DISCOVERY 不被旧指标污染 |
| `clearance` 不参与指标准入 | 权限模型只有域+区域，没有指标密级 | **是**（安全边界） | `required_clearance` 进入 Step 3 与 Gate 1 |
| LLM 不生效 | 边界接线 + 静默回退 | 部分是（边界集成） | 四项修复；失败仍可见回退日志 |
| `华北大区`→`CN_EAST` | 值词典数据错误 | 否（数据治理） | 移除错误同义词；未映射区域 → 澄清 |
| 纠偏/记忆不影响 SQL | 扩展只记账，没有进入 C2/C3 | **是**（闭环缺失） | 本次未做，列入后续 |
| Gate 4 跳过分组/空结果 | 验证模型把“未检查”当“通过” | **是**（验证模型） | 本次未改认证语义，列入后续 |
| 指标同义词/负证据缺失 | 语义资产不足 | **是**（知识层） | 本次未做，列入后续 |

**判断**：问题不是“模块拆错”，而是“跨模块语义契约缺失 + 验证模型只验证工程不变量”。所以做的是**契约重构**，不是把每个 bug 用 if/else 兜住。

---

## 2. 目标架构：五层语义不变量

```text
用户原始提问
  │
  ▼
Step 2  语义抽取（只识别，不判断可执行性）
  └─ SemanticMention(kind, raw_text, start/end, payload, source)
  │
  ▼
Step 3  语义绑定（只绑定，不丢元素）
  └─ SemanticBinding(status=BOUND|UNBOUND|UNSUPPORTED|DEFAULTED, binding_ref, reason)
  │
  ▼
Step 4  覆盖门（只消费 CoverageReport）
  └─ 有 UNBOUND → 澄清；有 UNSUPPORTED → OUT_OF_SCOPE_GUIDED
  │
  ▼
Step 5  DSL v3（只引用已绑定 ID）
  │
  ▼
C3      InterpretationContract（实际编译语义：metrics/time/filters/group/having/order/weights/rls）
  │
  ▼
C4 Gate 3  确定性 diff（evidence ↔ interpretation）
  └─ 任何缺失/未绑定/不支持 → 拒绝交付
```

### 2.1 新增契约（`contracts/semantic_evidence.py`）

- `SemanticMention`：`kind ∈ {TIME, METRIC, DIMENSION, SEGMENT, FILTER, HAVING, ORDER, GROUP}`，带原始文本、归一化文本、字符区间、payload、来源。
- `SemanticBinding`：每个 mention 必须有且只有一个状态；`BOUND/UNBOUND/UNSUPPORTED/DEFAULTED`，带 `binding_ref` 与原因。
- `CoverageReport`：mentions + bindings + issues；`complete` 是派生属性。
- `InterpretationContract`：C3 实际编译出的指标、时间窗、过滤、分组、客群、HAVING、排序/限行、权重、RLS 指纹。
- `IntentPipelineResult` 增加 `semantic_mentions / semantic_bindings / coverage_report`；模型校验器强制 **`AUTO_LOCKED` 不得携带未完成 coverage**。

### 2.2 新增 Gate 3（`verification_harness/gate3.py`）

不调用 LLM，只做确定性 diff：

1. 每个 mention 必须有 binding；不能有未知 binding；
2. 所有 `BOUND` 的 METRIC/TIME/FILTER/DIMENSION/SEGMENT 必须出现在 `InterpretationContract`；
3. `BOUND` 的 HAVING/ORDER 必须在契约中有对应项；
4. 任何 `UNBOUND/UNSUPPORTED` 都是 violation。

### 2.3 编译器能力边界

`SemanticCompiler._assert_supported_features` 现在会在编译入口拒绝：

- 普通指标计划按指标值排序（尚未实现）；
- 非 DAG 指标的 HAVING；
- 标量查询携带 ORDER BY/LIMIT；
- 维度排序已实现（`ORDER BY dim ASC/DESC LIMIT n`），不再静默忽略 `SortLimit`。

这条规则的意义：**DSL 中出现但编译器未实现的字段，必须抛错，不得静默忽略。** 这是本次重构最重要的一条工程不变量。

---

## 3. LLM 边界：修复内容与安全约束

| 修复 | 位置 | 行为 |
| :--- | :--- | :--- |
| key 双来源 | `llm_client.py` | 显式 `api_key` → `os.environ[api_key_env]` → `RuntimeSettings.llm_api_key` |
| 会话头 | `llm_client.py` | 每个 client 生成 `x-opencode-session` |
| 可注入 transport | `llm_client.py` | 测试用 `httpx.MockTransport`，不依赖外网 |
| Schema 枚举 | `llm_client.py` | `primary_intent/domain_intent/explicit_domain_hint/operator` 全部 enum 约束 |
| 并集合并 | `step2.py` | LLM 结果与规则结果取并集，LLM 不得漏掉规则已命中的指标 |
| 来源 grounding | `step2.py` | LLM 新增的 metric/dimension/filter/having/weight 必须能在原 query 找到字面依据，否则丢弃 |
| 域不猜测 | `step2.py` | `domain_intent/explicit_domain_hint` 只信规则；LLM 不得凭常识替用户选部门 |
| 失败可见 | `step2.py` | LLM 异常/空包/契约不合法 → warning 日志 + 规则回退 |

**真实验证**：直接调用网关返回 `200`，`domain_intent=SINGLE_DOMAIN`、`raw_metric_mentions=['销售净收入']`，Pydantic 校验通过。对 `2026年10月净收入是多少`，LLM 曾返回 `explicit_domain_hint='finance'`；合并层现在会丢弃这个猜测，保持 `SINGLE_DOMAIN` 并触发跨域澄清。

---

## 4. 本次实际改动

### 4.1 契约与 schema

- 新增 `contracts/semantic_evidence.py`。
- `contracts/intent_dsl_v3.py`：`IntentPipelineResult` 增加语义证据字段与 AUTO_LOCK 覆盖不变量。
- `schemas/intent/canonical_metric_query_dsl_v3.schema.json`：新增 `SemanticMention / SemanticBinding / CoverageIssue / CoverageReport` 定义与根属性。
- `IntentPipelineResult` 的 JSON roundtrip 与 Draft 2020-12 校验保持通过。

### 4.2 C2

- 新增 `services/core/intent_engine/semantic.py`：mention 抽取 + binding + 描述；跨域维度/过滤/客群会按当前指标域与物理数据集校验，不再让 C3 静默忽略或拼出跨域 SQL。
- `pipeline.py`：Step 2 后抽取 mention；Step 3 后绑定；Step 4 消费 `CoverageReport`；结果携带 evidence。
- `step4.py`：不再扫描 query；只按 `CoverageReport.issues` 决策。
- `calendar.py`：裸月份（`11月`）、`下个月`、YTD/MTD/QTD/累计/财年 mention 检测；时间归一化。
- `step2.py`：LLM 并集合并 + 来源 grounding + 域不猜测 + 日志；显式域提示按“强提示优先、出现位置其次”解析，避免“财务口径按销售大区”被误判为销售域。
- `step3.py`：同维多值 → `IN`；`required_clearance` 参与 `mls_permission_allowed`。
- `step1.py`：去掉重复的 `unresolved_time_phrases`，时间未覆盖由 mention/anchor 绑定统一判断。

### 4.3 C3/C4

- `compiler.py`：`_assert_supported_features`、`InterpretationContract` 构建、维度 ORDER BY/LIMIT。
- `models.py`：`CompiledBundle.interpretation`。
- `gate3.py`：`verify_semantics`；`verification_harness/__init__.py` 导出。
- `orchestrator.py`：编译后执行 Gate 3；失败发 `ERR_GATE3_SEMANTIC_MISMATCH`，不进入执行；VERIFY trace 增加 `gate3_semantic_pass`。

### 4.4 数据与兼容

- 修正 `华北大区` 被错误映射为 `CN_EAST` 的值词典。
- 新字段均为可选，旧调用方不传不会破坏；工作区基于 `fa46cc4` + `7340829` + `36b6c20`，保留了另一维度的跨轮继承修复、进度帧与诊断接口。

---

## 5. 验证结果

| 验证 | 结果 |
| :--- | :--- |
| L1 单元测试（`tests/l1_unit`） | **358 项全绿** |
| L3 意图红队（`test_rt_intent.py`） | 5 项全绿 |
| Ruff（本次改动文件） | All checks passed |
| JSON Schema roundtrip | Draft 2020-12 校验通过 |
| 真实 LLM 客户端 | `200`，payload 通过 `Step2IntentSlots` 校验 |
| 关键探针 | `本月第一周`→澄清；`Top 10`→OUT_OF_SCOPE；`按商户`→澄清；`剔除`→OUT_OF_SCOPE；`华北大区`→澄清；`华东和华南`→`IN`；`clearance=1` 财务→HARD_REJECT_PERMISSION |
| L2 300 条 | 未在本次 worktree 重跑（需 CambriX Doris）；新增的“300 条 AUTO_LOCKED 不被覆盖门误杀”测试已通过 |

### 5.1 可复现探针（摘要）

| 提问 | 旧行为 | 新行为 |
| :--- | :--- | :--- |
| `本月第一周销售净收入` | 静默按整月 | 澄清“第一周”未绑定 |
| `销售净收入同比` | 默认上月且丢失同比 | 澄清“同比”无锚点 |
| `2026年10月销售口径Top 10行业净收入` | 排序字段被忽略 | `OUT_OF_SCOPE_GUIDED` |
| `2026年10月销售口径按商户看净收入` | 退化为总量 | 澄清“商户”无分组维度 |
| `2026年10月销售口径净收入剔除内部测试账号` | 过滤被丢弃 | `OUT_OF_SCOPE_GUIDED` |
| `2026年10月健康分按行业拆分` | C2 AUTO_LOCK，C3 403 | C2 `OUT_OF_SCOPE_GUIDED` |
| `2026年10月销售口径华东和华南净收入` | 同列 AND → 0 行 | `IN (CN_EAST, CN_SOUTH)` |
| `2026年10月华北大区销售净收入` | 静默映射到华东 | 澄清“华北”未绑定 |
| `clearance=1` 查财务净收入 | AUTO_LOCK + CERTIFIED | `HARD_REJECT_PERMISSION` |

---

## 6. 影响评估：为什么说“可控”

| 维度 | 影响 | 控制方式 |
| :--- | :--- | :--- |
| 数据库 | 无迁移 | 未改 DDL/表结构 |
| 外部 API | 无破坏性变更 | 仅在 trace/receipt 增加 `gate3_semantic_pass`；错误码新增 `ERR_GATE3_SEMANTIC_MISMATCH` |
| 旧调用方 | 兼容 | 新字段有默认值；旧 pipeline 结果仍可反序列化 |
| 行为变化 | **以前静默答错的问法，现在澄清/拒答** | 这是正确方向的负向变化；需产品侧接受 5%–15% 澄清预算 |
| 性能 | 每个请求多一次纯函数抽取/绑定 + 一次 diff；无额外 LLM/DB 调用 | 纯内存，L1 实测无影响 |
| LLM | 修复后会真实调用；失败仍回退 | 失败日志可见；仍建议加超时/熔断（后续） |
| 回滚 | 可回滚到 `36b6c20` | 本次为独立 worktree 分支，未覆盖另一维度提交 |

---

## 7. 明确未完成（避免“重构幻觉”）

这次解决的是**语义契约与安全边界**，不是全部架构问题。以下仍然成立，必须进入下一阶段：

1. **语义资产**：指标 synonyms、description、sample_questions、verified_sql、negative_examples；负证据进入消歧。
2. **Gate 4 / 认证语义**：运行时未注入 sanity baseline；分组/空结果仍可能被标 CERTIFIED；需要 `NOT_VERIFIED`/`EMPTY_RESULT` 语义。
3. **纠偏/记忆闭环**：规则仍只写 receipt，不改变 DSL/SQL。
4. **TopN 编译器**：目前按指标值排序仍 `OUT_OF_SCOPE`；需要 DSL `order_by metric_value` + 编译器实现。
5. **实体粒度维度**：商户/客户分组仍是 UNBOUND；需要本体维度或 `group_by_entity`。
6. **扇出/SCD2 唯一性 lint**：INNER JOIN 丢行、区间重叠翻倍仍无静态检查。
7. **`spec_hash` 覆盖编译器语义**：DAG 子分公式仍在 Python，YAML hash 不能检测编译逻辑变更。
8. **完整 L2/L4 复验**：需 CambriX 栈；本次只跑 L1 + 意图红队 + 300 条 gate 检查。

---

## 8. 决策

**接受本次 C2→C3 语义证据契约重构。**

理由：

- 它把 ADR-0006 的 18 条静默错答，从“逐条补 if”变成“一类不变量”；
- 它让 LLM 回到正确位置：可失败的、必须 grounded 的注释器，而不是替用户选口径的决策者；
- 它让编译器从“忽略未实现字段”变成“硬失败”，让 C4 从“只查 SQL 安全”变成“同时查语义是否被回答”；
- 它保留了既有的确定性资产，没有把系统推向自由 Text-to-SQL。

下一步优先级：**语义资产（同义词/verified query/负证据）→ Gate 4 认证语义 → 纠偏/记忆闭环 → TopN/实体维度 → 扇出 lint**。不要先换更大模型；模型不是这次的主因，契约才是。

---

## 附录 A：改动文件

```text
contracts/semantic_evidence.py                          新增
contracts/intent_dsl_v3.py                              + 语义证据字段与 AUTO_LOCK 不变量
schemas/intent/canonical_metric_query_dsl_v3.schema.json + 新契约定义
services/core/intent_engine/semantic.py                  新增（mention/binding）
services/core/intent_engine/pipeline.py                  证据流与域继承
services/core/intent_engine/step2.py                     LLM grounded 并集
services/core/intent_engine/step3.py                     多值 IN + clearance
services/core/intent_engine/step4.py                     消费 CoverageReport
services/core/intent_engine/step1.py                     移除重复时间状态
services/core/intent_engine/calendar.py                  裸月份/下月/累计 mention
services/core/intent_engine/llm_client.py                key/会话头/enum/transport
services/core/semantic_compiler/compiler.py              能力断言/解释契约/维度排序
services/core/semantic_compiler/models.py                CompiledBundle.interpretation
services/core/verification_harness/gate3.py              新增
services/core/verification_harness/__init__.py           导出
services/core/api/orchestrator.py                        Gate 3 接线与 trace
contracts/ontology_and_dag.py                            required_clearance
schemas/ontology/enterprise_domain_ontology_example.yaml 修正华北同义词
tests/l1_unit/test_semantic_coverage.py                  新增 20 项
tests/l1_unit/test_semantic_gate3.py                     新增 6 项
tests/l1_unit/test_llm_boundary.py                       新增 7 项
```

## 附录 B：与另一维度提交的关系

- 基线：`fa46cc4 fix: 修复跨轮 DAG 指标继承污染并补执行进度与诊断面` + `7340829 docs(adr): ADR-0005` + `36b6c20 docs(access): 统一 CambriX 数据访问矩阵与实时查看脚本`。
- 本分支保留其 `VERIFY RUNNING` 进度帧、执行诊断接口、结构化日志与“显式指标/维度不继承”修复。
- 本分支在其之上增加语义证据契约；两者不冲突。
- 主工作区：本重构已以未提交形式应用到 `/Users/wyf/iterative-project/Data_Bot`（基于 `36b6c20`），未触碰其他窗口的 `README/deploy/docs` 未提交变更。
- 隔离工作区：`/Users/wyf/iterative-project/Data_Bot_semantic_coverage`，分支 `feat/semantic-coverage-gate`，作为可回滚备份。
