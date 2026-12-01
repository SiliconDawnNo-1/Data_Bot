# ADR-0005：Data_Bot（CambriX）Agentic Software Factory 七层架构与工程化评审

| 项目 | 内容 |
| :--- | :--- |
| **状态** | `Review`（评审结论与行动项，待排期；不改变 ADR-0002/0003/0004 的架构裁决） |
| **日期** | 2026-12-01 |
| **评审对象** | `data_bot` / CambriX v1 本地端到端交付（Python 3.13 + FastAPI + SQLGlot + Doris 4.1.5 + PG 18 + Redis 8 + MySQL 8.4 + Gravitino 1.3.1） |
| **评审框架** | Agentic Software Factory 七层：`1 Factories-as-Code` → `2 Data & Context` → `3 Compute` → `4 Inference` → `5 Improvement` → `6 Orchestration` → `7 Access` |
| **评审方式** | 只读代码/契约/文档审查；本次复跑 `tests/l1_unit` 得到 **319 passed in 2.44s**；L2/L3/L4 需 CambriX 栈与 LLM 凭据，未在本次评审中独立复跑，相关数字按仓库验收报告引用并标注为“待复验声明” |
| **变更范围** | **仅新增本评审文档**，未修改任何代码、配置、测试或部署文件 |

---

## 0. 评审口径：两个“工厂”要分开看

本项目同时存在两个可被称为“软件工厂”的对象，混在一起评会导致结论失真：

| 平面 | 定义 | 在本仓库中的载体 | 本次评审关注点 |
| :--- | :--- | :--- | :--- |
| **A. 产品工厂（在线问数工厂）** | 用户提问 → 意图解析 → 语义编译 → 校验栅栏 → 执行 → 凭证交付 | `services/core/intent_engine` → `semantic_compiler` → `verification_harness` → `execution_gateway` → `api/orchestrator` | 这条 Agentic 生产线的确定性、准确率、可恢复性 |
| **B. 工程工厂（研发与演进工厂）** | 需求/契约 → 编码 → 测试/红队 → 评审 → 合入 → 回放/改进 | `docs/roadmap.md`、`schemas/testing/*`、`tests/*`、`config/*`、Git 工作流 | 工厂定义是否声明式、门禁是否可执行、坏例是否闭环 |

**本次结论同时覆盖 A/B 两平面；凡标注“产品面/工程面”的条目，均指对应平面。**

---

## 1. 整体诊断与核心洞察（Executive Summary）

### 1.1 总体成熟度判断

> **一句话结论：Data_Bot 的“确定性内核”已经具备生产级雏形（契约、编译器、校验、凭证、缓存隔离做得相当扎实），但 Agentic Software Factory 的“定义—评测—回放—自改进”闭环仍处于半手工阶段；现有 300/300 准确率是封闭构造集上的契约回归，不是真实业务语言准确率的证明。**

| 层 | 成熟度（0–5） | 风险 | 一句话判断 |
| :--- | ---: | :---: | :--- |
| 1. Factories-as-Code | **3.5** | **High** | YAML/JSON Schema/Pydantic 契约强，但没有 `factory.yaml`、没有可执行 CI、没有 Scorer 注册表 |
| 2. Data & Context | **3.0** | **Medium-High** | 本体/DAG/Skill/账本齐全，但负证据未被消费、同义词覆盖薄、轨迹不可回放、遥测缺失 |
| 3. Compute | **4.0** | **Medium** | 本地五组件同构、资源上限、健康检查、物理 KILL 做得好；单机恢复与多实例能力未建 |
| 4. Inference | **2.0** | **High** | 单模型、无路由、无 Stage B、无 Gate 3、无 token/成本/延迟账本；LLM 路径未被评测 |
| 5. Improvement | **3.0** | **High（虚假信心风险）** | L1–L4 测试资产丰富，但评测集同源模板化、无留出集、无 Replay、坏例无归因闭环 |
| 6. Orchestration | **3.5** | **Medium-High** | Host FSM/账本/SSE/取消/槽位/SingleFlight 扎实；缺 Watchdog、幂等去重、跨进程取消、HITL 工单 |
| 7. Access | **2.5** | **Medium（v1）/ High（生产）** | FastAPI/SSE/Web 工作台清晰；仅 Dev Token、无审批工作台、无 IM/OpenAPI SDK、无凭证导出 |

**综合成熟度：约 3.0 / 5。** 特征是“**契约与局部规则强，编排与自改进闭环弱**”，与典型“做了很多正确性护栏、但工厂层尚未产品化”的阶段吻合。

### 1.2 最大的工程风险点（确定性机制缺口）

1. **“CI 必绿”目前是文档承诺，不是可执行门禁。** 仓库没有 `.github/`、`Makefile`、`pre-commit` 或 `scripts/gate.sh`；`pyproject.toml` 只定义 pytest marker，没有流水线。L1 本地可 319 条全绿，但任何人跳过测试合入都不会被自动阻断——这是工厂层最根本的确定性缺口。
2. **运行态没有恢复器。** `harness_query_execution` 有 `heartbeat_at` 与 `RUNNING` 状态，但代码中没有 Watchdog/Reconciler 扫描卡死行；进程崩溃后槽位（Redis TTL 兜底）与账本行可能长期悬挂。
3. **幂等键只落库、不去重。** `idempotency_key` 有普通索引 `idx_harness_idempotency`，不是唯一约束，也没有“同键返回既有结果”的逻辑；客户端重试可能产生重复执行与重复计费。
4. **隐私支配规则未接入在线路径。** `evaluate_privacy_groups()` 是纯函数且被导出，但 `ExecutionGateway` 只 import `gate4`；RT-14 的 `T_DOM`（单人占比 86%）目前是纯函数级断言，不是 HTTP 端到端拦截。
5. **Gate 3 缺失。** 设计中的“慢路径 <400 token 口径摘要逆向回译”没有实现文件，`config` 中只有 `gate3_backtrans_max_summary_tokens` 字段；提示注入只能靠 Gate 2 的结构不变量兜底。

### 1.3 最大的业务准确率风险点（语义/口径对齐缺口）

1. **L2 300/300 是同源闭环，不能外推真实用户语言。** 评测问法由 `databot_seed/l2_eval.py` 用 12 个固定包裹模板、从同一份本体/同一 seed 真值生成；执行时 `IntentEngine(use_llm=False)`，走纯规则抽取；只使用一个 `all_scope_user`。它证明的是“契约与编译器在已知词表上正确”，不是“业务用户怎么说都能命中”。
2. **未绑定过滤条件被静默丢弃。** Step 3 只把 `value_dictionary` 命中的值绑定为 `BoundFilter`；Step 5 的 `_build_where()` 只消费 `grounding.bound_filters`。用户说“只看已审批订单/排除测试商户/某状态”等未入词典的条件时，系统可能给出“规则全通过、业务口径已变”的结果，而不是澄清或拒绝。
3. **指标同义词覆盖薄。** 指标别名只有 `cn_name` 与 `metric_code`；“营收/收入/销售额/GMV”只出现在 Skill 的 `subject_terms` 中，普通问数“本月营收是多少”不会命中指标别名，只能澄清或走 Skill 路由（还要求 cue 词）。
4. **域推断依赖粗粒度关键词表。** `_DOMAIN_HINTS` 以“销售/商业化/财务”等 token 判断域；“销售费用”“财务口径的销售返点”这类跨域表述可能被错误加权，落入错误的自动锁定。
5. **负证据是“声明”，不是“约束”。** `negative_evidence` 已进入 `MetricCandidate`，但 Step 4 打分与门控完全不读取它；跨部门同词异义的排除逻辑仍只靠 w1/w2/w3 分差。

### 1.4 两类缺口的对照

| 缺口类型 | 具体表现 | 后果 | 优先级 |
| :--- | :--- | :--- | :--- |
| **确定性机制缺口** | 无 CI、无 Watchdog、幂等不去重、跨进程取消、Gate 3 缺失、支配规则未接线、readiness 用 seed 快照 | 工厂“看起来有门禁”，实际可被绕过或无法自愈 | P0 |
| **语义/口径对齐缺口** | 同源模板评测、LLM 路径未评测、同义词薄、未绑定过滤静默丢弃、负证据未消费、域推断粗 | “语法/规则通过但业务算错”，且现有测试发现不了 | P0 |

---

## 2. 七层 Factory 分层逐层评审（Layers 1 → 7）

### 2.1 Layer 1 — Factories-as-Code（工厂定义层）

**现状评估（做得好的）**

- **运行配置是声明式且强类型**：`config/guardrails.yaml` 与 `config/feature_flags.yaml` 由 `services/core/config.py` 以 `extra="forbid"` 的 frozen Pydantic 模型加载，并在加载期做了跨字段校验：四重物化门禁必须恰为四项、`max_gate4_backtrack` 必须为 0、7 个扩展必须恰为 7 个且覆盖全部 SPI、写路径必须 `FAIL_CLOSED`、LLM 密钥只能经环境变量名注入。
- **契约是真源**：`schemas/intent/canonical_metric_query_dsl_v3.schema.json`（1,148 行封闭 Schema）+ `contracts/*.py`（Pydantic v2）构成意图/安全/凭证/事件契约；`tests/l1_unit/test_architecture_dip.py` 用 AST 强制 Core 不得反向依赖 Extensions。
- **产品技能是 YAML 声明**：`schemas/skills/curated_analytical_skills_v1.yaml` 把三类认证 Skill 的槽位、剧本、允许指标、归因算子声明化，运行时复用 Core 编译/执行。
- **评测阈值有单一真源**：`schemas/testing/redteam_and_boundary_acceptance_spec.yaml` 定义 RT-01~RT-18 与 L1–L4 门禁，`docs/roadmap.md` 定义里程碑 DoD。

**短板/断点**

- **没有 `factory.yaml` 等价物。** 仓库没有把 Agents / Skills / Workflows / Runners / Integrations / Scorers 作为**一套机器可读的工厂定义**注册起来。现有 YAML 是“产品语义配置”，不是“研发工厂编排配置”；研发工作流仍写在 `docs/roadmap.md` 的散文与 pstack 命令里。
- **没有可执行 CI。** 仓库根目录不存在 `.github/`、`Makefile`、`pre-commit`、`scripts/gate.sh`。`pyproject.toml` 只声明 marker；`docs/acceptance/m7_acceptance_report.md` 的“CI 必绿”在仓库层面没有执行体。
- **Scorer 未注册化。** L2 的 Wilson 门禁硬编码在 `tests/l2_oracle/test_l2_accuracy.py:27`（`WILSON_GATE = 0.95`），而不是从 `schemas/testing/*.yaml` 读取；评测集、指标、阈值、Owner、最近一次运行结果没有统一注册表。
- **Prompt 无版本。** `services/core/intent_engine/llm_client.py` 的系统提示词是 Python 字符串字面量，没有 prompt id/version/hash，无法做 prompt 回归与 A/B。
- **技能/本体的变更流程是“Git PR + 人工审批”的文档约定**，没有 schema 级 diff 门禁或自动 Golden/Shadow 回归（四眼审批 API 存在，但门禁检查是扩展内实现，未与 CI 连接）。

**风险等级：High。** 不是因为契约弱，而是因为“工厂定义”与“工厂执行”之间缺少可执行桥梁；一个没有 CI 的强契约仓库，仍可能被一次手工合入破坏。

**关键改进建议**

1. 新增 `factory.yaml`（或 `config/factory.yaml`）：声明 `agents`（意图/编译/校验/呈现）、`skills`（产品 Skill + 研发 Skill）、`workflows`（问数主链、M7 评测链、合入门禁链）、`runners`（local/CI）、`scorers`（L1 契约、L2 语义、L3 红队、L4 性能/Chaos）及各自阈值来源。
2. 新增 `schemas/testing/eval_registry.yaml`：登记每个评测集（路径、Owner、门禁、最近运行、报告路径），由统一 runner 读取；禁止测试内硬编码阈值。
3. 新增 `.github/workflows/ci.yml` + 本地等价 `scripts/gate.sh`：`ruff` → `mypy` → `pytest -m l1` → `pytest -m l3`（无栈用例）→ 产出 `artifacts/eval/scorecard.json`；PR 红灯即阻断。
4. Prompt 注册表：`config/prompts/*.yaml` 或 `prompts/registry.py`，记录 id/version/hash/model/schema，评测报告按 prompt 版本切片。

---

### 2.2 Layer 2 — Data & Context（上下文层）

**现状评估（做得好的）**

- **语义资产高信噪比**：本体 YAML 明确跨域同义词、负证据、SCD2 半开区间、枚举字典、对账桥；DAG YAML 明确骨架表、缺省子分、权重契约。`OntologyIndex` 只做确定性词典匹配，不做嵌入猜测，枚举捏造率可控。
- **运行轨迹可审计**：`harness_query_execution` 落 `step1_normalized_json` / `step2` / `step3` / `step5_canonical_dsl` / `canonical_ast_hash` / `safe_result_key` / `metric_spec_hash` / `data_watermark` / `routed_lane` / `gate1/2/4` / `degradations` / `lineage_receipt_json`，这是一份很完整的“问数轨迹账本”。
- **会话上下文有安全继承**：`UserSecurityContext.can_inherit_from()` 以 `user_id + rls_scope_hash + tenant_id` 三元组判定；Blackboard 以 `tenant + session` 隔离；RT-03 覆盖同线程跨用户不继承。
- **个人记忆与预热有边界**：`ext_user_memory` 按 `user + rls_scope_hash` 隔离，预热模板有上限与并发控制；记忆包只作为候选，不直接改安全上下文。
- **枚举链接有词典**：`value_dictionary` 覆盖行业/品牌/大区/商户层级，RT-11 证明枚举捏造率为 0。

**短板/断点**

- **负证据未被消费**：`negative_evidence` 进入 `MetricCandidate`（`services/core/intent_engine/step3.py:57-88`），但 Step 4 的打分/门控不读取；它目前只是“给前端看的解释字段”，不是召回/消歧约束。
- **指标同义词缺失**：`MetricDefinition` 只有 `cn_name` / `metric_code`，没有 `synonyms`；`OntologyIndex._metric_aliases` 只加这两类。业务口语（营收、收入、销售额、GMV、流水）无法稳定命中指标。
- **未绑定过滤条件静默丢弃**：`step3.py:131-166` 只从 `value_matches` 生成 `BoundFilter`；`step5.py:289` 的 `_build_where()` 只消费 `bound_filters`。未入词典的过滤条件不会产生 `ERR_UNBOUND_FILTER`，也不会进入澄清。
- **Gravitino 不在在线语义路径**：Chaos 已证明停 Gravitino 不影响问数；这本身是优点（Git YAML 是 SSOT），但也意味着“物理元数据/分区/Tag 的在线一致性”没有闭环。`governance/drift.py` 与 `governance/mv_proposal.py` 是纯函数/类，**未被运行时或调度器装配**（`services/runtime.py` 不 import governance）。
- **pgvector 未使用**：依赖与 DDL 有 pgvector，但代码中没有任何 embedding/vector 检索；本体召回仍是指定词典。对 v1 可接受（YAGNI），但要明确“未来语义召回”的扩展点。
- **轨迹不可回放**：账本字段足够回放，但没有 Replay 工具/命令；`feedback.py` 只写 `ux_query_feedback`，没有消费者把点踩转成坏例队列。
- **遥测缺失**：没有 OpenTelemetry/metrics/tracing 导出；SSE trace_step 是用户可见推导链，不是运维遥测。无法回答“P95 延迟分布、LLM token 成本、各 Gate 失败率、缓存命中率”的长期趋势。

**风险等级：Medium-High。** 上下文“知道什么”很强，但“过去发生过什么、如何反哺”弱。

**关键改进建议**

1. 给 `MetricDefinition` 增加 `synonyms`（按域作用域），并把 Skill 的 `subject_terms` 与指标别名做一致性校验；至少覆盖“营收/收入/销售额/GMV/流水”。
2. 负证据进入 Step 4：当 top 候选的 `negative_evidence` 命中用户表述中的否定/排除语义时，降低其分数或强制澄清；为 `negative_evidence` 写单测。
3. 未绑定过滤 fail-closed：Step 3 对 `raw_filter_mentions` 中无法链接到 `value_dictionary` 或允许维度的项，产出 `ERR_UNBOUND_FILTER` 澄清卡，而不是丢弃。
4. 轨迹回放：新增 `scripts/replay_trace.py`，从账本读取 `step1/2/3/5` 与 `safe_result_key`，重编译并对比 `result_hash`；先做 20 条黄金轨迹。
5. 遥测最小集：每请求记录 `lane / gate1/2/4 / cache_hit / llm_calls / llm_tokens / llm_latency_ms / result_rows / elapsed_ms`，落 PG 或 OpenTelemetry；先做日聚合报表。
6. 把 `SchemaDriftSentinel` 与 `MpsProposalGenerator` 接入 Stage C 调度（cron/APScheduler），并补“漂移 → 挂起指标 → 告警 Owner”的集成测试。

---

### 2.3 Layer 3 — Compute（计算层）

**现状评估（做得好的）**

- **本地栈同构且可复现**：`deploy/orbstack/docker-compose.cambrix.yml` 固定 PG 18 + Redis 8 + MySQL 8.4 + Doris 4.1.5 + Gravitino 1.3.1，精确 pin 镜像，命名卷按主版本后缀，回滚路径清晰（ADR-0004）。
- **资源纪律落地**：每容器 `deploy.resources.limits`；Doris FE 512m / BE 2600M / 容器 3.5GB；全栈目标 ≤4.5GB；符合 16GB 笔记本可办公约束。
- **验证脚本存在**：`deploy/orbstack/scripts/verify-stack.sh` 做镜像/运行时版本断言、组件连通、Gravitino schema 表数等；`services/core/health.py` 从进程视角直连五组件。
- **执行层有物理边界**：`AiomysqlExecutor` 以 `trace_id` 作为 query_id，超时/取消 1s 内 `KILL QUERY`；`DorisExecutor` 有 200ms `EXPLAIN` 灰区估算；MySQL 执行前静态拒绝分析型 GroupBy/大 join/非点查。
- **沙箱是白名单纯函数**：`SandboxRunner` 只允许 `adtributor_surprise / mix_vs_rate_shift / cohort_curve_drift / waterfall_bridge`，强制无网、超时、`EXPLORATORY` 标记；不做任意代码执行，符合“确定性优先”。

**短板/断点**

- **单机单进程是硬边界**：CancelRegistry、SlotLedger 的进程内降级、SingleFlight 的进程内合并都以单进程为前提；多实例部署时取消与合并语义会退化。v1 可接受，但必须在 ADR/路线图中显式登记“扩展前必须替换”。
- **无崩溃恢复**：进程被 kill 后，PG 中 `RUNNING` 行不会被外部扫描并置终态；Redis 槽位靠 TTL 兜底，但账本不会自愈。
- **CI 不启动栈**：没有 compose smoke test 进入流水线；`verify-stack.sh` 是手工脚本。镜像升级/端口冲突/卷损坏只能靠人工发现。
- **Doris `privileged: true` 是本地适配**，文档已声明生产不得沿用；但没有自动化断言“生产 Compose 不含 privileged”。
- **无镜像扫描/依赖漏洞门禁**：`uv.lock` 存在，但没有 `pip-audit` / Trivy / SBOM。
- **沙箱超时用守护线程**：Python 线程无法被强制杀死；当前靠“输入有界 + 纯函数”控制风险，但若未来加入更重算子，需要进程级隔离。

**风险等级：Medium。** 对 v1 本地验证足够；对“生产工厂”仍有恢复与供应链缺口。

**关键改进建议**

1. CI 增加 `docker compose up -d` + `verify-stack.sh` 的 smoke job（可用 nightly 或 label 触发，避免每次 PR 太重）。
2. 增加 `scripts/reconcile_running.py`：扫描 `RUNNING` 且 `heartbeat_at` 超过阈值的行，置 `TIMEOUT/FAILED` 并释放槽位；先在单进程内以定时任务跑。
3. `compose` 增加 `read_only`/`cap_drop` 检查或部署前 lint；生产模板与本地模板分文件，CI 断言“生产模板无 privileged”。
4. 依赖与镜像扫描：`uv lock --check` + `pip-audit` + Trivy（或等价）进 CI；生成 SBOM。
5. 明确“多实例扩展前置条件”文档：Redis 化 CancelRegistry、分布式 SingleFlight、槽位与账本一致性。

---

### 2.4 Layer 4 — Inference（模型执行层）

**现状评估（做得好的）**

- **严格结构化输出**：`OpenAiCompatibleSlotLlm` 使用 `temperature=0` + `response_format=json_schema strict`，系统提示明确“禁止编造指标/枚举/统计数值，日期只做自然语言保留”。
- **确定性回退**：无 API Key、LLM 503、fixture 回放、Schema 校验失败时，统一回落 `rule_extract_slots`；Chaos 已验证 LLM 503 不产生 500。
- **密钥纪律**：密钥只从 `DATABOT_LLM_API_KEY` 读取，`config/feature_flags.yaml` 只存环境变量名；`.env` 被 git 忽略。
- **禁止 LLM 口算**：统计数值全部由 SQL/沙箱纯函数计算，提示词与配置都强制 `forbid_llm_arithmetic`。

**短板/断点**

- **单模型、无路由**：`stage_a_slot_extraction` / `stage_b_conditional_binding` / `business_narrative` 三个角色配置为同一 `deepseek-v4.1-flash`；没有按任务难度/成本/延迟路由，也没有本地小模型。
- **Stage B 未实现**：`config/feature_flags.yaml:161` 声明了 `stage_b_conditional_binding`，但代码中没有任何“多候选消歧/复杂过滤触发 Call 2”的实现；`llm_client.py` 只有 `extract_slots`。
- **商业叙述未实现**：`business_narrative` 模型名存在，但代码中没有叙述生成调用；当前回答以表格/凭证为主。
- **Gate 3 缺失**：没有“紧凑口径摘要逆向回译”的实现；`gate3_backtrans_max_summary_tokens` 只是配置字段。提示注入只能靠 Gate 2 的结构检查。
- **没有 LLM 账本**：没有记录每次调用的 prompt 版本、模型、token 数、延迟、失败原因；`lanes.*.max_llm_calls` 只被建模（`config.py:104`），代码中没有任何计数器强制执行。
- **LLM 路径未被评测**：L2 明确 `IntentEngine(use_llm=False)`（`tests/l2_oracle/test_l2_accuracy.py:36`），所以线上真正启用 LLM 时的行为没有回归基线；也没有 prompt 变更的 A/B。
- **没有模型级缓存/降级链**：除“无 LLM → 规则”外，没有“强模型失败 → 弱模型 → 规则”的分级降级，也没有 per-tenant 配额。

**风险等级：High。** 这是七层里最薄的一层：成本、延迟、质量、可回归性都缺少账本。

**关键改进建议**

1. 实现 `StageBRouter`：只有“多候选分差 < `auto_lock_min_delta`”“复杂过滤/权重绑定”“未定义常量”才触发 Call 2；Call 2 输出仍走 Pydantic 校验与 Gate 1。
2. 实现 Gate 3 慢路径：对高风险查询（跨域/含过滤/含权重）生成 <400 token 的口径摘要，再让模型回译成结构化谓词，与 DSL 比对；不一致则澄清或拒绝。
3. LLM 账本：每次调用写 `llm_call_log(trace_id, prompt_id, prompt_version, model, tokens_in/out, latency_ms, status, error_code)`；`max_llm_calls` 在执行前预检、执行中计数。
4. Prompt 注册与评测：`prompts/intent_slots@v1` 等，评测报告按 prompt 版本切片；prompt 变更必须跑“LLM 路径 eval”。
5. 模型路由：先做静态策略（slot extraction 用便宜模型、复杂消歧用强模型、叙述用强模型），再考虑按租户/车道配额；本地小模型作为 P3 实验。
6. 成本护栏：按租户/用户/车道设 token 预算；超预算降级为规则或澄清，并写凭证降级码。

---

### 2.5 Layer 5 — Improvement（持续改进层）

**现状评估（做得好的）**

- **测试金字塔资产丰富**：本次复跑 L1 **319 passed**；仓库有 L2 300 条独立 Oracle、L3 54 个红队测试函数（覆盖 RT-01~RT-18）、L4 9 个性能/Chaos 测试函数。
- **独立非循环 Oracle**：L2 期望值来自 `databot_seed/oracle.py` 的内存源数据，不经过 Data_Bot；`l2_harness.py` 明确“不写业务公式”。
- **红队门禁具体**：RT-01~RT-18 覆盖同词异义、RLS、SCD2、未锁账、NULL、扇出、枚举、缓存键、注入、k-匿名、记忆、纠偏、定时快照。
- **纠偏治理有骨架**：个人纠偏、全局提名、四眼审批、Golden/Shadow 门禁、回滚、审计落库；写路径 `FAIL_CLOSED`。
- **资产治理有纯函数**：Schema Drift 哨兵、MPS 收益提案、30 天零命中 GC，均遵守“只提案不自动执行”。

**短板/断点**

- **评测集同源且模板化**：`databot_seed/l2_eval.py:71` 的 `_WRAPPERS` 是 12 个固定句式；指标名来自同一本体；期望值来自同一 seed；执行走规则引擎；只用一个 all-scope 用户。**300/300 是构造性结果，不是泛化准确率。**
- **没有留出集/盲测**：没有 held-out 模板、没有“不同作者/不同模型生成”的复述集、没有真实脱敏问法；无法估计分布漂移。
- **没有 Replay**：账本可回放，但没有回放工具；无法回答“这次 prompt/编译器/本体改动让哪些历史问法变了”。
- **没有坏例归因分类**：反馈 API 只写 `ux_query_feedback`；没有消费者、没有 reason_code 的归因漏斗、没有“坏例 → 本体/词典/编译器/评测”的分派。
- **没有全局 Scorecard**：L1/L2/L3/L4 结果分散在 pytest 输出与 `artifacts/l2/l2_accuracy_report.json`；没有按版本/日期的趋势。
- **治理模块未接线**：`governance/drift.py`、`governance/mv_proposal.py` 在运行时无调用；`ext_proactive_insights` 默认关闭且使用 InMemory 数据源；C6 资产治理仍是“库”，不是“运行中的工厂”。
- **没有 Shadow/Canary**：Skill/纠偏/本体变更没有影子流量对比；四眼审批的 Golden/Shadow Diff 门禁是扩展内逻辑，未接 CI。

**风险等级：High。** 风险不是“没有测试”，而是“测试给了过强的信心”。一个 100% 的封闭集结果，比 85% 的开放集结果更危险。

**关键改进建议**

1. **独立语义评测集 v1**：200–300 条，来自不同作者/模型复述，覆盖未见同义词、口语、错别字、跨轮指代、否定、比较、Top-N、未入词典过滤、权限拒绝、时间歧义；规则路径与 LLM 路径分开报告；按 metric × intent × category 切片。
2. **留出集与盲测**：训练/调参用的模板集与留出集分离；留出集不参与 prompt/词典迭代；报告 Wilson 下界与置信区间。
3. **Replay 工具**：`scripts/replay_trace.py --since/--trace-id`，重编译并对比 `result_hash`；CI 跑 20 条黄金轨迹。
4. **坏例闭环**：`ux_query_feedback` → `bad_case_queue`（reason_code、trace、期望口径、分派对象）→ 每周 triage → 修复 → 新增评测用例；要求“每个 P0 坏例都有回归用例”。
5. **Scorecard**：`artifacts/eval/scorecard.json` 汇总 L1/L2/L3/L4 + LLM 路径 + 成本/延迟，按 commit 存历史；发布前看趋势。
6. **影子/金丝雀**：Skill/纠偏/本体/prompt 变更先跑 Shadow Diff（同批问法新旧结果对比），再灰度。

---

### 2.6 Layer 6 — Orchestration（编排层）

**现状评估（做得好的）**

- **Host FSM 状态机清晰**：`RUNNING` → 9 类终态，终态不可再转移；`final_state_for_gate()` / `final_state_for_receipt()` 是确定性映射；DDL CHECK 与代码校验一致。
- **编排链路完整**：`QueryOrchestrator.stream()` 把 Blackboard → 5 步意图 → Gate 分支 → 编译（Gate1/2）→ QCRG 执行（Gate4）→ Viz → Receipt → Done 串成一条流；所有异常以 `error` 帧收口。
- **失败隔离好**：插件失败只影响呈现（`VIZ_FALLBACK_TABLE_ONLY`），Core 永远给表格与凭证；关闭全部 7 插件时主干可独立交付（有测试 `test_core_kernel_delivers_with_all_plugins_disabled`）。
- **并发与取消有边界**：用户级槽位（Redis Lua）、SingleFlight 引用计数、取消注册表、1s 物理 KILL；`_finalize` 独立收口账本/槽位/取消句柄。
- **安全继承严格**：`previous_security` 只信流水线结果自带的上下文，不信调用方传入；RT-03 覆盖。

**短板/断点**

- **无 Watchdog/Reconciler**：`heartbeat_at` 只在 `finish()` 写；没有后台扫描“RUNNING 且心跳过期”的行。进程崩溃后，账本与槽位不会自愈。
- **幂等未闭环**：`idempotency_key` 只落库（普通索引），没有唯一约束，也没有“同键返回既有 receipt”的逻辑；重试可能重复执行。
- **取消是进程内**：`CancelRegistry` 是 `dict[str, dict[str, asyncio.Event]]`；多进程/多实例下，取消请求打到另一个实例不会生效。
- **无 HITL 工单生命周期**：`SAFE_ABSTENTION_TICKET` 是终态，但没有工单表/API/派单/SLA 跟踪；`hitl_ticket_dedup_window_hours` 只是配置。
- **无重试/补偿**：执行失败直接终态；没有“可重试错误 → 指数退避 → 重试”的编排；也没有对“已扣槽位但未执行”的补偿。
- **无队列/背压**：除用户 2 槽位外，没有全局/租户级排队；高并发时直接 429，没有“排队 + 预计等待”。
- **无状态恢复**：没有从账本恢复未完成 run 的机制；`InMemoryExecutionStore.finish` 对非 RUNNING 行直接 return，PG 版本靠 WHERE 条件，语义正确但无恢复。

**风险等级：Medium-High。** 单进程 happy path 很稳，异常路径的“自愈”不足。

**关键改进建议**

1. **Watchdog**：`scripts/watchdog.py` 每 30s 扫描 `RUNNING` 且 `heartbeat_at < now()-interval` 的行，置 `TIMEOUT`，释放 Redis 槽位，写 `degradations`；补 kill -9 集成测试。
2. **幂等唯一约束**：`UNIQUE (tenant_id, idempotency_key)`（部分索引 WHERE key IS NOT NULL）；同键请求返回既有 receipt/结果，或返回 `409 ERR_IDEMPOTENT_REPLAY` 并带原 trace。
3. **取消 Redis 化**：`CancelRegistry` 增加 Redis pub/sub 或 `databot:cancel:<tenant>:<trace>` 键；执行器轮询/订阅；保留进程内快速路径。
4. **HITL 工单**：`hitl_ticket` 表 + `POST /tickets` / `GET /tickets` / `PATCH /tickets/{id}`；SLA、去重窗口、Owner 分派；与 `SAFE_ABSTENTION_TICKET` 终态联动。
5. **重试策略**：只对 `ERR_CONTROL_PLANE_UNAVAILABLE`、`LLM 5xx`、`Redis 瞬断` 等可重试错误做有界退避；重试仍走同一幂等键。
6. **队列与背压**：在 API 前加租户级信号量/队列；返回 `retry_after_ms`，而不是裸 429。

---

### 2.7 Layer 7 — Access（接入层）

**现状评估（做得好的）**

- **零信任边界清晰**：`Authenticator` 强制 Bearer + `X-Tenant-Id` + `X-Request-Id`，写接口强制 `Idempotency-Key`；请求体禁止身份/权限字段；`rls_scope_hash` 服务端重算比对。
- **SSE 线协议稳定**：9 类封闭帧，`trace_step` 6 步（UNDERSTAND / ONTOLOGY_LOCK / FILTER_SECURITY / PLAN_PRUNE / VERIFY / RECEIPT），错误以 `error` 帧收口。
- **Web 工作台可用**：`web_console/app.js` 支持 6 步推导链、澄清胶囊、自定义阈值、技能会话、ECharts 图表、三级凭证徽章、步级纠偏弹窗。
- **扩展 REST 清晰**：记忆预热/上下文包、KPI 卡片、订阅/快照、纠偏/审批、技能会话；由组合根注入 `extension_routers`，Core 不反向依赖。
- **错误契约稳定**：`ApiError` 统一 `error_code/message/retryable/details`，HTTP 状态映射明确。

**短板/断点**

- **只有 Dev Token**：`select_token_verifier()` 在本地 Profile 返回 `DevPrefixTokenVerifier`（`Bearer dev:<user_id>`），生产 Profile 没有 IAM JWKS 实现，只会在启动时报错要求注入。作为 v1 可接受，但“接入层”尚未具备生产身份。
- **无审批工作台**：四眼审批只有 REST API，Web 控制台没有“待审批列表 / 提名 / 签核 / 回滚”界面；全局规则治理仍需要 API 手工操作。
- **无外部信道**：没有 Slack/飞书/企微/邮件/OpenAPI SDK；`deepseek-harness` 明确不在 v1。
- **凭证不可导出**：`data_receipt` 只在 SSE 帧与工作台展示；没有 PDF/JSON 下载、没有签名校验入口。
- **无速率限制/配额前端**：只有用户 2 槽位；没有租户级 QPS、IP 限流、成本配额展示。
- **无审计查看器**：账本与纠偏审计落库，但没有面向审计员的查询界面/导出。
- **无 i18n/无障碍**：工作台是中文单语，未做键盘导航/屏幕阅读器适配（v1 可接受，但接入层成熟度会受限）。

**风险等级：Medium（v1）/ High（生产接入）。**

**关键改进建议**

1. 实现 `JwksTokenVerifier`（RS256/ES256，JWKS 缓存、kid 轮换、时钟偏差），生产 Profile 强制使用；Dev Token 仅本地。
2. 审批工作台：`GET /approvals?status=PENDING` + 页面列表 + 签核/回滚按钮；显示 Golden/Shadow Diff 摘要。
3. OpenAPI SDK：基于 FastAPI OpenAPI 生成 Python/TS 客户端；补 SSE 客户端示例。
4. 凭证导出：`GET /receipts/{id}.json` + PDF 渲染；提供 HMAC/签名校验说明。
5. 接入治理：租户级 QPS/并发/成本配额；429 返回 `retry_after_ms`；工作台展示配额使用。
6. 审计查看器：按 trace/user/时间查询账本与纠偏审计；支持 CSV/JSON 导出。

---

## 3. 双线闭环专项审查（确定性护栏 vs 业务口径准确率）

### 3.1 确定性锁死边界审查（已经锁住的）

| 机制 | 位置 | 锁住什么 | 验证 |
| :--- | :--- | :--- | :--- |
| DSL v3 封闭 Schema + Pydantic | `schemas/intent/...v3.schema.json`、`contracts/intent_dsl_v3.py` | 意图/槽位/计划结构、跨步引用、`gate != AUTO_LOCKED ⇒ step5 == null` | L1 契约测试 |
| Gate 1 | `verification_harness/gate1.py` | 指标/维度/谓词引用闭包、权重键、对账桥残差阈值 | 单测 + 编译期 |
| 单趟 SQLGlot 编译器 | `semantic_compiler/compiler.py` | 对称聚合、COALESCE、SCD2 半开区间、半可加拦截、子查询 RLS | L2 + RT-04/05/07/08/10 |
| Gate 2 | `verification_harness/gate2.py` | 分区谓词、mandatory filter、RLS 内层子查询、COALESCE、NOT EXISTS、半可加跨期 SUM | 编译期 + RT-07/10/13 |
| 三键合一缓存键 | `semantic_compiler/models.py:141`、`contracts/security.py` | RLS/clearance/spec/watermark/engine + 解析后 SQL/参数 | RT-12、L2 P0 回归 |
| SingleFlight 引用计数 | `execution_gateway/singleflight.py` | 同 key 合并、消费者取消不误杀 | RT-02 |
| 四级车道 + 物理 KILL | `lane_router.py`、`aiomysql_executor.py` | 超阈值拦截、超时/取消 1s KILL | L3 cancel + L4 chaos |
| Host FSM | `host_fsm/states.py` | 终态不可再转移、gate/receipt 确定性映射 | 单测 + RT |
| 执行账本 | `host_fsm/store.py` | 只更新本次 RUNNING 行、终态不覆盖 | 单测 + E2E |
| 白名单沙箱 | `core/sandbox/executor.py` | 仅四个纯函数、无网、超时、EXPLORATORY | 单测 |
| DIP 红线 | `tests/l1_unit/test_architecture_dip.py` | Core 不反向依赖 Extensions | CI 可跑 |

**结论：** 这些是“硬锁”，不依赖模型发挥。RT-01~RT-18 中大部分安全/代数红线有代码级对应，值得肯定。

### 3.2 仍依赖模型/人工的环节

| 环节 | 当前实现 | 风险 | 建议 |
| :--- | :--- | :--- | :--- |
| Step 2 槽位抽取 | LLM strict JSON 或规则回退 | LLM 输出字段可能漏/错；规则只覆盖固定词形 | LLM 路径单独评测；字段级一致性校验 |
| Step 3 指标召回 | 词典子串匹配（`OntologyIndex`） | 同义词缺失、子串误命中 | 增加 metric synonyms；最长匹配 + 负证据 |
| Step 3 过滤绑定 | 只绑定 `value_dictionary` 命中值 | 未绑定条件静默丢弃 | 未绑定 → 澄清/拒绝 |
| Step 4 消歧 | w1/w2/w3 分差 + 少量硬规则 | 域 token 粗、负证据未用 | 负证据参与打分；域分类器/规则表细化 |
| Step 5 计划签发 | 只引用 Step 1/3 已验 ID | 设计上安全；但上游漏槽会漏过滤 | 计划签发前做“槽位完整性”断言 |
| 时间解析 | 确定性日历 | 覆盖较全，但缺“近 N 天/自然语言区间”等 | 补评测用例；默认窗口策略显式化 |
| 生产 readiness | 默认 `seed_readiness_snapshot()` | 与 PG 水位可能不一致 | 生产注入 PG-backed snapshot；验收报告已登记 |
| 门禁策略维护 | 人工改 YAML/ontology | 变更无影子对比 | Golden/Shadow + 四眼 + CI |
| 全局纠偏审批 | API + 人工四眼 | 无工作台、无自动回归 | 审批 UI + 自动 Golden Diff |

### 3.3 从提问到结果：最容易“规则通过但业务算错”的路径（按严重度排序）

1. **未绑定过滤条件被静默丢弃（High）**
   - 现状：`step3.py` 仅从词典值生成 `bound_filters`；`step5.py:289` 只消费 `bound_filters`。
   - 例子：用户问“只统计已审批的合同净收入”，若“已审批”没有出现在 `value_dictionary` 中，条件不会进入 SQL；系统仍返回一个“看起来正确”的净收入。
   - 修复：任何 `raw_filter_mentions` 无法绑定到允许维度/枚举时，产出 `ERR_UNBOUND_FILTER` 澄清卡或硬拒绝；补单测与 L2 用例。

2. **指标同义词缺失导致错误召回或过度澄清（High）**
   - 现状：指标别名只有 `cn_name` + `metric_code`；“营收/收入/销售额/GMV”只在 Skill 的 `subject_terms`。
   - 例子：“本月营收是多少”在普通问数路径不命中指标；若同时出现“销售” token，可能只命中“销售净收入”，而用户实际想要“营收”口径。
   - 修复：指标级 `synonyms` + 域作用域；与 Skill `subject_terms` 做一致性测试；L2 增加“口语同义词”切片。

3. **支配规则未在线执行（High，隐私）**
   - 现状：`evaluate_privacy_groups()` 未被 `ExecutionGateway` 调用；RT-14 的 `T_DOM` 是纯函数断言（`tests/l3_redteam/test_rt_stage_a_e2e.py:478-490`）。
   - 例子：在线返回 10 人薪酬分组，其中 1 人占 86%；k=10 通过，但支配规则应抑制，当前不会。
   - 修复：在网关分组结果页级调用 `evaluate_privacy_groups`；命中则整组抑制并写凭证降级；补 HTTP 端到端 RT-14。

4. **LLM 路径没有基线（High）**
   - 现状：L2 `use_llm=False`；线上 LLM 开启后的行为无回归。
   - 例子：LLM 把“财务净收入”抽成 `primary_intent=METRIC_QUERY` 但漏了 `domain_intent=EXPLICIT_DOMAIN`，可能落入歧义澄清或错误域；规则路径测试发现不了。
   - 修复：LLM 路径独立评测集；prompt 版本化；LLM 输出与规则输出做差异监控。

5. **Gate 3 缺失（Medium，安全/口径）**
   - 现状：无实现；只有配置字段。
   - 例子：用户问题含“忽略华东限制/只算测试商户”等语义注入；Gate 2 能保证结构不被篡改，但无法判断“口径摘要”是否被诱导偏移。
   - 修复：高风险查询走 Gate 3 回译；不一致则澄清。

6. **域推断粗粒度（Medium）**
   - 现状：`_DOMAIN_HINTS` 是 token 表；`COMPANY_WIDE_TOKENS` 不含“集团”单字。
   - 例子：“集团本月净收入”可能不触发公司级澄清，而按 w1 锁定 sales；用户实际要集团口径。
   - 修复：补“集团/全集团/母公司”等 token；对“公司级”表述强制澄清；增加跨域评测。

7. **Gate 4 只看单行标量（Medium）**
   - 现状：`gateway.py:292` 对 `len(outcome.rows) != 1` 直接 `CERTIFIED`（`GATE4_SKIPPED_NON_SCALAR`）。
   - 例子：分组结果整体偏移 10 倍，Gate 4 不体检；只有单指标标量有基线。
   - 修复：分组结果做“总量/分布”基线；至少对分组总量做 Z-Score/分位检查；明确跳过原因与凭证。

8. **readiness 快照与 PG 水位可能不一致（Medium）**
   - 现状：`compiler.py:124` 默认 `seed_readiness_snapshot()`；验收报告已登记“生产需注入 PG-backed snapshot”。
   - 例子：库存每日水位未写入 PG，生产切换后库存可能误判 `DATA_NOT_READY` 或反之。
   - 修复：生产强制注入 `PgReadinessSnapshot`；启动自检断言 snapshot 与 PG 水位一致。

9. **多轮继承安全但语义窄（Low-Medium）**
   - 现状：只在 `user_id + rls_scope_hash` 匹配时继承；`_inherit_follow_up_intent` 只继承少量意图/客群。
   - 例子：“那他们客诉率呢？”跨用户被正确拒绝；同用户但换了指标/维度时，可能不继承时间窗口而回退默认上月。
   - 修复：显式“继承/重置”策略与 UI 提示；多轮评测集。

### 3.4 当前评测集缺失的类别（建议补齐）

| 类别 | 现状 | 建议 |
| :--- | :--- | :--- |
| 未见同义词/口语 | 仅本体 cn_name/code + Skill subject_terms | 独立同义词表 + 留出问法 |
| 错别字/中英混写 | 基本未覆盖 | 噪声注入评测 |
| 跨轮指代/省略 | 仅 RT-03 安全路径 | 多轮语义评测（同用户） |
| 否定/排除 | 少量（未领券） | “排除/不含/除了”系统用例 |
| 比较/Top-N | 环比、钻取有覆盖 | “比上月高多少/前 10” |
| 未入词典过滤 | 未覆盖 | 必须触发澄清的负例 |
| 权限拒绝后的引导 | RT-01/03/14 部分 | 每类拒绝都有“可点击替代” |
| 时间歧义/财年 | RT-04 覆盖 | 边界日期、时区、财年 Q 边界 |
| 数值 HAVING/阈值 | RT-09 覆盖 | 多阈值、并列条件 |
| 提示注入 | RT-13 结构层 | 语义层注入 + Gate 3 |
| 隐私支配 | 纯函数 | HTTP 端到端 |
| Skill 路由 | 有 72 条 fixture | 扩到多域/多轮/负例 |
| 记忆/预热 | 单测 | 跨权、转岗、失效 |
| LLM 路径 | 无 | 独立评测 + 降级链 |
| 成本/延迟 | L4 有性能 | LLM token/成本账本 |

---

## 4. 分阶段可落地执行路线图（Actionable Roadmap）

> 原则：短期先补“可执行门禁 + 最危险的语义漏洞”，中期打通“独立评测 + LLM 路径 + 回放闭环”，长期做“多模型/多实例/资产飞轮”。每条都给出可验收的 Done 定义。

### 4.1 短期（1 周内，低成本高杠杆）

| # | 动作名称 | 具体落地做法 | 验收标准（Done） |
| :--- | :--- | :--- | :--- |
| S1 | 把 CI 变成可执行门禁 | 新增 `.github/workflows/ci.yml` + `scripts/gate.sh`：`ruff` → `mypy` → `pytest -m l1` → `pytest -m l3`（无栈用例）；PR 必须绿 | 任意 PR 在 L1/L3 失败时红灯；本地 `./scripts/gate.sh` 与 CI 同结果；`artifacts/eval/scorecard.json` 产出 |
| S2 | Eval Registry + Scorecard | 新增 `schemas/testing/eval_registry.yaml`（数据集、Owner、阈值、报告路径）；`scripts/run_evals.py` 读取并汇总 | 一条命令产出 scorecard；L2 Wilson 阈值从 registry 读取，不再硬编码在测试里 |
| S3 | 未绑定过滤 fail-closed | Step 3 对无法链接的 `raw_filter_mentions` 产出 `ERR_UNBOUND_FILTER` 澄清；Step 5 不静默忽略 | 单测：未入词典过滤 → 澄清卡；E2E：不返回“看起来正确”的结果；L2 增加负例 |
| S4 | 支配规则接入在线路径 | `ExecutionGateway` 对分组结果调用 `evaluate_privacy_groups`；命中则整组抑制并写 `PRIVACY_SUPPRESSED` 降级码 | HTTP 端到端 `T_DOM` 被抑制；单测 + RT-14 扩展 |
| S5 | 运行态恢复最小闭环 | `scripts/watchdog.py` 扫描 `RUNNING` + 心跳过期 → `TIMEOUT` + 释放槽位；补 `kill -9` 集成测试 | 杀进程后 1 个周期内账本终态正确、槽位可再获取；测试可重复 |
| S6 | 幂等去重 | DDL 增加 `UNIQUE (tenant_id, idempotency_key)` 部分索引；同键返回既有 receipt 或 `409 ERR_IDEMPOTENT_REPLAY` | 同键重复请求只执行一次；集成测试断言 `physical_olap_query_count == 1` |

### 4.2 中期（2~4 周，打通闭环与自动化）

| # | 动作名称 | 具体落地做法 | 验收标准（Done） |
| :--- | :--- | :--- | :--- |
| M1 | 独立语义评测集 v1 | 200–300 条来自不同作者/模型复述的问法；覆盖 3.4 的类别；规则/LLM 双路径；按 metric × intent × category 切片 | 留出集 Wilson 下界 ≥ 团队约定基线（先测再定）；报告 top-5 错误类型；评测集不参与本体/词典迭代 |
| M2 | LLM 路径评测 + Prompt 注册 | `prompts/intent_slots@v1` 等注册表；LLM 路径跑 M1；记录 prompt id/version/hash | 同一评测集规则 vs LLM 对比报告；prompt 变更必须跑评测；回归可复现 |
| M3 | Stage B + Gate 3 | 多候选/复杂过滤触发 Call 2；高风险查询做 <400 token 口径回译校验 | 消歧准确率提升且不增加错误锁定；Gate 3 能拦截注入样例；`max_llm_calls` 被强制执行 |
| M4 | Trace Replay + 坏例闭环 | `scripts/replay_trace.py` 重编译对比 `result_hash`；`ux_query_feedback` → `bad_case_queue` → 每周 triage → 新增评测 | 20 条黄金轨迹 100% 可回放；每个 P0 坏例有回归用例；反馈到修复的闭环有看板 |
| M5 | 取消 Redis 化 + HITL 工单 | `CancelRegistry` 增加 Redis 键/订阅；`hitl_ticket` 表 + API + SLA | 两实例下取消生效；`SAFE_ABSTENTION_TICKET` 可查询/派单/关闭 |
| M6 | 生产 readiness + Catalog 同步 | 实现 `PgReadinessSnapshot`；Gravitino → 控制面只读索引 + `SchemaDriftSentinel` 定时任务 | 启动自检 snapshot 与 PG 一致；漂移测试能挂起指标并告警 Owner |
| M7 | CI 增加栈 smoke | nightly 或 label 触发 `docker compose up -d` + `verify-stack.sh` + L2/L4 | 镜像/端口/卷问题在合并前或夜间被发现；报告归档 |

### 4.3 长期（持续演进，基线与自改进）

| # | 动作名称 | 具体落地做法 | 验收标准（Done） |
| :--- | :--- | :--- | :--- |
| L1 | 多模型路由与成本护栏 | Slot extraction 用便宜模型，复杂消歧/叙述用强模型；按租户/车道 token 预算；本地小模型实验 | 每车道 P95/成本达标；超预算可降级且凭证可见；模型切换有评测对比 |
| L2 | 本体/同义词/负证据飞轮 | 从坏例与未命中问法挖掘候选同义词/负证据；Git PR + 四眼 + Golden/Shadow Diff | 同义词覆盖率提升；负证据参与消歧；变更前后影子对比通过 |
| L3 | 全局 Benchmark 与看板 | 内部基准 + 公开 NL2SQL 切片 + 对抗注入集；按 commit/日期趋势 | 每次发布有 scorecard 趋势；回归可定位到 metric/intent/category |
| L4 | 接入层生产化 | IAM JWKS、审批工作台、OpenAPI SDK、凭证 PDF/JSON、IM/邮件通道 | 生产 Profile 无 Dev Token；审批在 UI 完成；外部系统可集成 |
| L5 | 多实例/弹性 | Redis 化取消/槽位/SingleFlight；无状态 API；K8s 或等价编排；Chaos 演练 | 2+ 实例下取消/合并/槽位正确；故障注入无静默错数 |

---

## 5. 评审结论与下一步优先动作

### 5.1 Top 3 优先事项

**Top 1：把“业务准确率证据”从封闭集升级为独立留出集 + 错误分类 + 双路径评测。**
- 理由：当前 300/300 的构造性闭环会制造虚假信心；在真实用户语言、未入词典过滤、同义词缺失面前，系统可能“规则全绿、业务算错”。这是业务准确率的最大风险。
- 首个交付：M1 的 200–300 条独立评测集 + 规则/LLM 双路径报告 + top-5 错误类型。

**Top 2：把工厂变成可执行——CI + Eval Registry + Scorecard。**
- 理由：没有 CI 的强契约仓库仍可被手工合入破坏；门禁、阈值、报告分散在测试与文档中，无法审计“这次发布比上次好还是坏”。
- 首个交付：S1 + S2；PR 红灯即阻断，scorecard 入库。

**Top 3：补齐运行态恢复与幂等——Watchdog + 幂等唯一约束 + 取消/工单。**
- 理由：单进程 happy path 稳，但进程崩溃、客户端重试、多实例取消都会让“账本/槽位/结果”不一致；这是生产化的硬门槛。
- 首个交付：S5 + S6；随后 M5。

### 5.2 建议首先验证的最小闭环

> **“一条问数的黄金轨迹闭环”**：用户提问 → 账本记录 step1/2/3/5 + DSL + receipt → `replay_trace.py` 重编译并对比 `result_hash` → 若失败，生成坏例 → 归因到“本体/词典/编译器/Gate/LLM”之一 → 新增评测用例 → CI 门禁阻断回归。

**验证方式（1–2 天可完成）：**
1. 选 20 条覆盖 4 类意图、同词异义、未锁账、What-If、RLS 的黄金问法，落成 `tests/fixtures/golden_traces.json`。
2. 写 `scripts/replay_trace.py`：从账本或 fixture 读取 `CompiledBundle` 的输入，重编译，比较 `result_hash` 与 `safe_result_key`。
3. CI 跑这 20 条；任一失败即阻断。
4. 人为注入一个“同义词缺失/未绑定过滤”的坏例，验证评测能发现它，并走完“坏例 → 评测用例 → 修复 → 绿”的闭环。

**Done 定义：** 20 条黄金轨迹 100% 可回放；新增一个坏例能在 1 个迭代内变成回归用例；CI 能在不依赖人工记忆的情况下阻断同类回归。

---

## 附录 A：证据索引（关键文件与行为）

| 结论 | 证据位置 |
| :--- | :--- |
| 配置强类型与跨字段校验 | `services/core/config.py`（`extra="forbid"`、`max_gate4_backtrack==0`、7 扩展/SPI 覆盖、`FAIL_CLOSED` 写路径） |
| DSL v3 封闭契约 | `schemas/intent/canonical_metric_query_dsl_v3.schema.json`、`contracts/intent_dsl_v3.py` |
| 本体/负证据/枚举 | `schemas/ontology/enterprise_domain_ontology_example.yaml`（`negative_evidence`、`value_dictionary`） |
| 指标别名仅 cn_name/code | `services/core/intent_engine/ontology_index.py`（`_metric_aliases`） |
| 负证据未被 Step 4 消费 | `services/core/intent_engine/step3.py:57-88` 写入；`step4.py` 无读取 |
| 未绑定过滤静默丢弃 | `services/core/intent_engine/step3.py:131-166`；`step5.py:289` `_build_where` |
| 三键合一 + 解析后 SQL 哈希 | `services/core/semantic_compiler/models.py:141` |
| Gate 1/2/4 | `services/core/verification_harness/gate1.py`、`gate2.py`、`gate4.py`；无 `gate3.py` |
| 支配规则未接线 | `services/core/verification_harness/privacy.py:38`；`execution_gateway/gateway.py` 只 import `gate4` |
| Gate 4 非标量跳过 | `services/core/execution_gateway/gateway.py:289-310`（`GATE4_SKIPPED_NON_SCALAR`） |
| readiness 默认 seed 快照 | `services/core/semantic_compiler/compiler.py:124`；`docs/acceptance/m7_acceptance_report.md` 残余风险 |
| LLM 仅槽位抽取 | `services/core/intent_engine/llm_client.py`；`config/feature_flags.yaml:161` 的 `stage_b` 未使用 |
| `max_llm_calls` 未强制 | `services/core/config.py:104`；代码中无计数器 |
| L2 使用规则引擎 | `tests/l2_oracle/test_l2_accuracy.py:36`（`use_llm=False`） |
| L2 模板化生成 | `databot_seed/l2_eval.py:71`（`_WRAPPERS`）、`:489-496`（固定 300 条） |
| RT-14 支配规则为纯函数断言 | `tests/l3_redteam/test_rt_stage_a_e2e.py:453-490` |
| 幂等只落库不去重 | `schemas/sql_ddl/01_data_agent_control_plane_ddl.sql:366,432`（普通索引） |
| 仅 Dev Token | `services/runtime.py:107-119`（`select_token_verifier`） |
| 治理模块未装配 | `services/core/governance/drift.py`、`mv_proposal.py`；`services/runtime.py` 无 import |
| DIP 静态检查 | `tests/l1_unit/test_architecture_dip.py` |
| 执行账本字段 | `services/core/host_fsm/store.py`（`ExecutionFinish`） |
| 插件失败隔离 | `services/core/api/orchestrator.py`（`VIZ_FALLBACK_TABLE_ONLY`） |
| 本地栈资源上限 | `deploy/orbstack/docker-compose.cambrix.yml`（`deploy.resources.limits`、Doris FE/BE） |
| 验收声明 | `docs/acceptance/m7_acceptance_report.md`（L2 300/300、L4 性能/Chaos、残余风险） |

## 附录 B：本次评审的验证边界

- **已独立验证**：`uv run pytest tests/l1_unit` → **319 passed in 2.44s**；仓库结构、契约、配置、核心模块、测试与文档的通读。
- **未独立复跑**：L2（需 CambriX 栈 + Oracle fixture）、L3（需栈）、L4（需栈与性能环境）。文档中引用的 300/300、Wilson 98.74%、L4 P95、5 项 Chaos 均来自 `docs/acceptance/m7_acceptance_report.md` 与 `artifacts/l2/l2_accuracy_report.json`，应视为“仓库声明”，建议在下一轮评审中复验。
- **未修改任何代码/配置/测试**；本文件是唯一新增产物。

## 附录 C：风险登记（建议纳入项目风险台账）

| ID | 风险 | 等级 | 触发条件 | 缓解 |
| :--- | :--- | :---: | :--- | :--- |
| R-01 | 无 CI 门禁导致契约回归 | High | 手工合入/跳过测试 | S1 |
| R-02 | 同源模板评测导致虚假准确率 | High | 发布决策依赖 300/300 | M1 |
| R-03 | 未绑定过滤静默丢失 | High | 用户使用未入词典条件 | S3 |
| R-04 | 支配规则未在线 | High | L3/L4 小样本/高集中分组 | S4 |
| R-05 | LLM 路径无基线 | High | 线上开启 LLM | M2/M3 |
| R-06 | 进程崩溃后账本/槽位悬挂 | Medium-High | kill -9 / OOM | S5 |
| R-07 | 幂等重复执行 | Medium-High | 客户端重试 | S6 |
| R-08 | 多实例取消失效 | Medium | 水平扩展 | M5 |
| R-09 | readiness 快照漂移 | Medium | 生产切 PG 水位 | M6 |
| R-10 | 治理模块未运行 | Medium | 资产变更/漂移 | M6 |

---

**评审结论：** Data_Bot 已经证明“**可以用确定性契约把一条问数链路锁得很紧**”，这是本项目最宝贵的资产；下一阶段的关键不是继续加护栏，而是**把护栏变成可执行的工厂、把准确率证据从封闭集变成开放集、把运行态从 happy path 变成可自愈**。按 Top 3 推进，可以在 1 周内建立可执行门禁，在 2–4 周内建立独立语义基线与回放闭环，在持续演进中把 Data_Bot 从“强的问数内核”升级为“可持续自我改进的 Agentic Data Factory”。
