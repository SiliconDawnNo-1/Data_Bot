# Data_Bot v1 Local-First (CambriX) 从 0 到 1 战略开发路线图 (SDD × DDD × TDD × Multi-Agent)

> **基线版本**：v3.0（对齐 `CLAUDE.md`、`ADR-0002`、`ADR-0003` 与 `deploy/orbstack/docker-compose.cambrix.yml`）+ `ADR-0004` 组件基线升级  
> **物理底座（已就绪 5/5 Healthy）**：`cambrix-postgres` (PG 18.7 + pgvector 0.8.7, 35 表) · `cambrix-redis` (Redis 8.12) · `cambrix-mysql` (MySQL 8.4.13 LTS) · `cambrix-doris` (Apache Doris 4.1.5 arm64, FE 9030/8030 + BE 8040) · `cambrix-gravitino` (Gravitino 1.3.1, 8090)  
> **本地端口避让（2026-12-01）**：宿主 `5432/3306` 被本机原生 PostgreSQL 16.1 / MySQL 8.4 占用（本仓库之外的历史安装）；CambriX 自带 PG/MySQL 实例，改映射为 **`15432`（PG）/ `13306`（MySQL）**，容器内部端口不变。  
> **终局交付目标**：在不突破本机 4.5 GB 内存预算的前提下，以 **单一 Python 3.13+ 模块化单体 (`databot-engine`)** 跑通端到端智能问数闭环，100% 通过 **L1 契约/属性测试 + L2 独立非循环 Oracle ($\ge 95.0\%$ Wilson 下界) + L3 18 条红队硬门禁 (`RT-01`~`RT-18`) + L4 性能与 Chaos 基线**。

---

## 一、 顶层工程方法论与工具链定位裁决

### 1.1 为什么不额外引入 `github/spec-kit`？
- **结论：不引入 `spec-kit`，直接以本仓现有的 v3.0 SSOT 文件作为 SDD（Spec-Driven Development）真源。**
- **工程理由**：
  1. `github/spec-kit` 的核心价值是帮空白项目通过 `.specify/` 模板生成初期的自然语言 Spec 与 Plan；而本仓库已经拥有远比 `spec-kit` 严密得多的机器可执行契约真源：
     - **意图与流水线契约**：`schemas/intent/canonical_metric_query_dsl_v3.schema.json`（1,148 行 Draft 2020-12 封闭 Schema）
     - **语义与代数契约**：`schemas/ontology/enterprise_domain_ontology_example.yaml` + `schemas/metrics/multi_stage_weighted_metric_dag.yaml`
     - **存储与控制面契约**：`schemas/sql_ddl/01_data_agent_control_plane_ddl.sql` (19 表) + `02_data_agent_enhancements_ddl.sql` (13 表 + 快照表)
     - **护栏与开关契约**：`config/guardrails.yaml` + `config/feature_flags.yaml`
     - **验收与红队契约**：`schemas/testing/redteam_and_boundary_acceptance_spec.yaml` (`TRAP-01`~`10` + `RT-01`~`18`)
  2. 再套一层 `spec-kit` Markdown 模板会制造“双份 Spec 同步漂移”，直接违反 `CLAUDE.md` 的 **DRY / YAGNI / SSOT 零复制** 红线。

### 1.2 SDD × DDD × TDD 三位一体融合规范
| 维度 | 在 `Data_Bot` 中的落地载体 | 硬性工程门禁 |
| :--- | :--- | :--- |
| **SDD（契约驱动）** | `schemas/` + `config/` → 生成/对齐 `contracts/`（Pydantic v2 强类型模型）与 `services/core/spi/`（7 个 `typing.Protocol`） | 任何业务代码开工前，`contracts/` 导出 JSON Schema 与 `canonical_metric_query_dsl_v3.schema.json` 双向校验 100% 零偏差；配置参数 100% 从 `config/*.yaml` 强类型加载，零硬编码。 |
| **DDD（领域驱动）** | 严格按限界上下文（Bounded Context）切分 `services/core/` 六大领域模块与 `services/extensions/` 七大插件，通过领域事件（6 类 Event）与 SPI 解耦 | **单向依赖反转（DIP）**：`services/core/` 严禁 `import services.extensions.*`（由 CI AST 静态检查强制阻断）；聚合根状态唯一落 PG 控制面，跨上下文仅传不可变 Value Object（如 `UserSecurityContext`、`CanonicalQueryPlan`、`CompiledPlanBundle`）。 |
| **TDD（测试先行）** | 每个里程碑先写 `tests/` 中的 L1 属性单测 + 对应的 `RT-*` 红队断言 + `oracle_ground_truth.json` 独立真值，看红灯后再写实现 | 严禁“用 Data_Bot 跑出的结果当测试真值”（消除循环论证）；每个 Milestone 合入前对应的 `RT-*` 与 L1/L2 测试必须 100% 绿灯。 |

### 1.3 本地 `pstack` Skill 与上下文隔离 Subagent 协作矩阵
结合本机 `/Users/wyf/.claude/CLAUDE.md` 与 `pstack-models.md`，按阶段精准调用，不做无意义的 Token 浪费：
- **`pstack:tdd` + `pstack:principle-sequence-verifiable-units`**：每个 Milestone 内部严格按“写失败测试（绑定 `RT-*`/`TRAP-*`）→ 最小实现 → 重构”推进。
- **`pstack:principle-boundary-discipline` + `pstack:principle-type-system-discipline`**：在 M1 锁定 Pydantic v2 判别联合体与 `Protocol` SPI。
- **`pstack:swarm` / 并行 `Agent (subagent_type="general-purpose")`**：仅在 **契约与底座（M0–M1）100% 锁定后**，对无共享状态的正交模块（如 Stage 2 的 `intent_engine` vs `semantic_compiler`，Stage 5 的 Wave 2/3 独立插件）做有界并行委托。
- **干净上下文隔离的 Code Review Subagent**：
  - 每次完成一个 Milestone（准备 commit 前），**必须拉起全新的隔离 Subagent**（或调用 `/code-review high` / `pstack:interrogate`）。
  - **喂给 Reviewer Subagent 的唯一输入**：`git diff` + `CLAUDE.md` + `schemas/testing/redteam_and_boundary_acceptance_spec.yaml`，**绝不传递主会话的推理过程或“我已经测过了”的暗示**（防锚定效应），重点审查：DIP 违规、SQL 拼接泄露、外层 WHERE 污染 LEFT JOIN、漏写 `COALESCE`、未锁账填 0、跨权缓存 Key 缺失。

---

## 二、 架构拆解策略：为什么采用“两端锁死 + 中间正交并行 + 纵向钢线贯通”？

针对从 0 到 1 交付的三种模式权衡：
1. **纯水平分层开发（先写完所有 DB 层 → 再写所有逻辑层 → 最后接 API）**：❌ 极易在最后集成时发现契约错位，且长周期看不到端到端反馈。
2. **盲目全量并行开发（一上来开 6 个 Agent 同时写 6 个模块）**：❌ 在 `contracts/` 与 `oracle_ground_truth.json` 未锁定前并行，会导致 6 个 Agent 各自脑补数据结构，合并时灾难性返工。
3. **本计划采用：V 型混合策略（先锁契约与数据真值 → 核心纯函数正交并行 → Walking Skeleton 垂直钢线贯通 → 插件波次横向扩展）**：✅
   - **第一阶段（串行锁死底座，M0–M1）**：把 Python 工程脚手架、`contracts/` (Pydantic v2 + SPI Protocol) 和 CambriX 合成数据工厂（30 万行 + 10 陷阱 + `oracle_ground_truth.json`）彻底焊死。
   - **第二阶段（有界正交并行，M2A ∥ M2B）**：契约锁死后，**C2 意图引擎**（输出 DSL v3）与 **C3 SQLGlot 编译器 + C4 Gate 1/2**（消费 DSL v3 输出 Doris/MySQL SQL）完全解耦，可双线并行推进并各自对标 L1 单测与 Oracle 真值。
   - **第三阶段（垂直钢线端到端贯通，M3 → M4）**：用 **C5 QCRG 执行网关** 与 **C1 Host FSM + SSE + `[P3] ext_viz_trace`** 将主干串成一条能在 CambriX 上跑通 4 类核心意图与 `RT-01`~`RT-14` 的 **Walking Skeleton（Stage A 交付）**。
   - **第四阶段（插件波次隔离扩展，M5 → M6）**：在不动 Core 一行代码的前提下，通过 SPI 并行挂载 Wave 2（`P1/P4/P6/P7`，攻克 `RT-15`~`RT-18`）与 Wave 3（`P2/P5` + 白名单沙箱），最后收口 L4 压测、Chaos 与轻量交互台。

```mermaid
flowchart TB
    M0["M0: 工程脚手架 + Config Loader + CambriX 连接器自检<br/>(串行主会话, ~0.5 天)"]
    M1A["M1-A: contracts/ Pydantic v2 契约 & core/spi/ 7 Protocol<br/>+ L1 1,000 随机 DSL / 500 权重属性单测"]
    M1B["M1-B: CambriX 混合初始化工厂 (RNG=20261130)<br/>3域≤30万行 + 10陷阱灌入 Doris/MySQL/PG + Gravitino 同步 + oracle_ground_truth.json"]
    M2A["M2-A: C3 单趟 SQLGlot IR 编译器 + C4 Gate 1/2 静态栅栏<br/>(对称聚合 / 骨架 LEFT JOIN / COALESCE / SCD2 / 子查询 RLS / 四重剪枝)"]
    M2B["M2-B: C2 因果 2-Stage 五步意图引擎 + Git YAML 本体编译索引<br/>(隔离指代 / 企业日历 / NEOR 召回 / Value Linker / 三态消歧门控)"]
    M3["M3: C5 QCRG 四级 CBO + 三键合一缓存 + Redis SingleFlight + 1s 物理 KILL QUERY + Gate 4 & 三级凭证"]
    M4["M4 (Wave 1 闭环): C1 FastAPI 零信任网关 + Host FSM + 9 类 SSE + [P3] ext_viz_trace<br/>★ 里程碑大考: RT-01 ~ RT-14 全绿 + 本地 Doris 端到端问数贯通"]
    M5["M5 (Wave 2 插件): [P1] 记忆与预热 + [P4] KPI 卡片 + [P6] 每日快照 + [P7] 步级纠偏与四眼审批<br/>★ 里程碑大考: RT-15 ~ RT-18 全绿"]
    M6["M6 (Wave 3 插件 & 沙箱): core/sandbox 白名单算子 + [P2] 3大认证 Skill + [P5] 主动洞察 + C6 资产治理哨兵"]
    M7["M7 (终局验收): L2 300条独立 Oracle 评测 + L4 并发/5项 Chaos 演练 + 极简 Web Workbench 联调"]

    M0 --> M1A & M1B
    M1A & M1B --> M2A & M2B
    M2A & M2B --> M3 --> M4
    M4 --> M5 & M6
    M5 & M6 --> M7
```

---

## 三、 分阶段里程碑与上下文友好的任务拆解（Milestone Plan）

> **上下文卫生铁律**：每个 Milestone 对应 **1~2 个独立会话窗口**；每个 Milestone 结束必须执行：`pytest` 全绿 → **隔离 Subagent Code Review** → Git Commit → 勾选本路线图状态 → `/compact` 或 `/clear`。

---

### Milestone 0：Python 3.13 模块化单体脚手架与 CambriX 连通性基线
- **开发模式**：主会话串行（低风险直接做）
- **核心任务**：
  1. 初始化 `pyproject.toml`（`uv` 管理：Python 3.13+、`fastapi`、`pydantic>=2.7`、`sqlglot>=25.0`、`pyarrow`、`sqlalchemy[asyncio]`/`asyncpg`、`aiomysql`、`redis>=5.0`、`pyyaml`、`httpx`、`pytest`、`pytest-asyncio`、`hypothesis`）。
  2. 建立 `contracts/`、`services/core/{api,spi,host_fsm,intent_engine,semantic_compiler,verification_harness,execution_gateway,sandbox,governance}`、`services/extensions/{ext_user_memory,ext_guided_skills,ext_viz_trace,ext_kpi_launchpad,ext_proactive_insights,ext_kpi_scheduler,ext_correction_gov}`、`tests/{l1_unit,l2_oracle,l3_redteam,l4_chaos,fixtures}` 标准包骨架。
  3. 实现 `services/core/config.py`：强类型只读加载 `config/guardrails.yaml` 与 `config/feature_flags.yaml`（**修正项**：在 `feature_flags.yaml` 中将 `local_cambrix` 设为 v1 默认 Profile，直连本地 CambriX 的 `doris:9030`、`postgres:5432`、`redis:6379`、`mysql:3306`、`gravitino:8090`）。
  4. 编写 AST 架构守护单测 `tests/l1_unit/test_architecture_dip.py`：扫描 `services/core/**.py`，一旦发现 `import services.extensions` 立即报错。
- **准出硬门禁（DoD）**：
  - `deploy/orbstack/scripts/verify-stack.sh` 16/16 全绿；
  - `pytest tests/l1_unit/test_architecture_dip.py` 与配置加载单测 100% 通过。

---

### Milestone 1：SDD 强类型契约层 (`contracts/`) 与 CambriX 混合初始化种子工厂
- **开发模式**：`M1-A` 与 `M1-B` 可在主会话顺序完成，或派发 1 个 Subagent 编写 `M1-B` 数据生成脚本。
- **M1-A（契约与 SPI 锁定）**：
  1. `contracts/security.py`：`UserSecurityContext`、三键合一指纹函数 `compute_rls_scope_hash()` 与 `compute_safe_result_key()`（严格对齐 `config/guardrails.yaml` 第 1 节）。
  2. `contracts/intent_dsl_v3.py`：1:1 映射 `schemas/intent/canonical_metric_query_dsl_v3.schema.json` 的全部 `$defs`（`Step1TemporalCoref` ~ `Step5 CanonicalQueryPlan` 判别联合体，强制校验 `gate_decision != AUTO_LOCKED => step5_canonical_dsl is None` 及跨步 ID 引用闭包）。
  3. `contracts/ontology_and_dag.py`：强类型解析 `schemas/ontology/*.yaml` 与 `schemas/metrics/*.yaml`，含纯函数 `normalize_weights()`（比例重归一化，非法键/和超 1 抛 `HTTP 400 ERR_INVALID_WEIGHT_OVERRIDE`）。
  4. `contracts/events_and_sse.py`：6 大领域事件信封与 9 类封闭 SSE 事件帧模型。
  5. `services/core/spi/protocols.py` + `registry.py`：7 大插件 `Protocol`（`MemoryProvider` ~ `SnapshotScheduler`）+ 带 `asyncio.wait_for(timeout)` 与 `failure_policy`（`FAIL_OPEN` / `FAIL_CLOSED` / `ISOLATED`）的统一调用装饰器。
- **M1-B（CambriX 混合初始化与独立非循环 Oracle）**：
  1. 编写 `deploy/orbstack/scripts/seed_cambrix_v1.py`（固定 `RNG_SEED = 20261130`，总行数严格 $\le 15$ 万行，单域 $\le 5$ 万行，保护 3.5 GB Doris 容器）：
     - 在 **Doris (`127.0.0.1:9030`)** 创建 `dim` / `dwd` / `dws` / `ads` 四个 Database（全部 `replication_num=1`），建表并灌入 `TRAP-01`~`TRAP-10` 全部数据（三部门净收入 Gap、1:N×1:M 扇出合同与回款、30 天半可加库存、SCD2 月中调动 `CUST_108`、11 月财务 `audit_status='OPEN'` 未锁账、`IND_BEAUTY_04`/`Apple Inc.` 枚举、毛利异动 `-2.40pp`、99% `refund IS NULL` + 0 单 500 客诉骗子商户 + 99.9% 无黑产商户、`T_SMALL_L2`/`T_SAL_8`/`T_DOM` 隐私测试集，以及 `ads.ads_user_kpi_snapshot_d`）。
     - 在 **MySQL (`127.0.0.1:13306/databot_oltp`)** 建表并灌入 OLTP 合同/工单/商户点查表。
     - 在 **PostgreSQL (`127.0.0.1:15432/databot`, schema `data_agent_meta`)** 灌入 4 类标准测试身份（`u_sales_east`、`u_sales_south`、`u_exec_ceo`、`u_fin_analyst`）、组织闭包树、RLS/CLS 策略、分区水位（含 11 月财务未锁账状态）、Git YAML 本体与 DAG 编译索引。
     - 调用 **Gravitino REST API (`127.0.0.1:8090`)** 校验 `local_dev_metalake` 下的 `doris_olap` 与 `mysql_oltp` 表元数据并打上 domain/pii Tag。
     - **直接从内存源数据（零经过 Data_Bot）** 计算并落盘 `tests/fixtures/oracle_ground_truth.json`。
- **准出硬门禁（DoD）**：
  - L1 1,000 条随机 DSL 契约测试 + 500 组 Hypothesis 权重归一化测试 + 7 插件 `FAIL_OPEN` 故障注入测试 **100% 绿（`< 15s`）**；
  - `seed_cambrix_v1.py` 幂等运行成功，`oracle_ground_truth.json` 生成且覆盖 `TRAP-01`~`TRAP-10` 精确真值。

---

### Milestone 2：核心双擎正交开发（C3 单趟 SQLGlot 编译器 ∥ C2 因果 2-Stage 意图引擎）
> **并行策略**：因 M1 已锁死 `CanonicalQueryPlan` (DSL v3) 与 PG 本体索引，M2-A 与 M2-B 零文件冲突，可并行推进。

#### Milestone 2-A：C3 单趟 `SQLGlot` IR 确定性语义编译器 + C4 Gate 1/2 静态栅栏
- **核心任务**（`services/core/semantic_compiler/` & `verification_harness/`）：
  1. **逐指标分区水位与财务锁账核验**：编译前查 `meta_dataset_partition_watermark`；若遇 `audit_status='OPEN'` 或水位未就绪，按 `not_ready_policy: ABSTAIN_NULL` 标记该指标为 `DATA_NOT_READY` 且返回 `NULL`（严禁滤空返 0，覆盖 **`RT-05`**）。
  2. **四重物化剪枝器**：核验 `spec_hash_eq AND additivity_compatible AND watermark_ok AND dqc_status == 'PASSED'`；对 `COUNT_DISTINCT / AVG / RATIO` 严禁跨粒度上卷；规则变更自动触发 `MV_PRUNE_FALLBACK`（覆盖 **`RT-12`**）。
  3. **单趟 SQLGlot AST 构建器（原生输出 Doris & MySQL 方言，附 ClickHouse 快照兼容）**：
     - **对称预聚合 CTE**：多事实表（如合同 × 回款）先按粒度独立聚合为 CTE 再 Join（消灭 3.42× 扇出，覆盖 **`RT-10`①**）；
     - **反连接 `NOT_EXISTS`**：编译为 `LEFT ANTI JOIN / NOT EXISTS`（覆盖 **`RT-10`②**）；
     - **可空列加减法 `COALESCE(col, 0.0)` 自动包裹**与跨引擎 `GREATEST` 保护（覆盖 **`RT-07`**）；
     - **SCD2 半开区间 `[eff_start, eff_end)` + `eff_end IS NULL`** 兼容、`AS_WAS` vs `AS_IS` 切换及快照对齐策略 `MATCH_QUERY_PERIOD_END_SNAPSHOT`（覆盖 **`RT-08`**）；
     - **跨层加权 DAG 编译**：权威骨架表 `LEFT JOIN` + 每个子分支 `missing_row_default` + 0 单高客诉判 `0.0` 分 + 行级 `normalize_weights()` 重归一化与 `COUNTERFACTUAL (base >= T AND sim < T)`（覆盖 **`RT-06`、`RT-09`**）；
     - **会计对账桥编译**：对齐同账期，包含 `+ prior_deferred_revenue_released` 并计算残差率 $\le 0.1\%$（覆盖 **`RT-11`②**）；
     - **子查询级结构化 JSONB RLS + 拆列 CLS + 分级 $k$-匿名（L2 $\ge 5$，L3/L4 $\ge 10$）+ Top-1 支配规则（$>80\%$）注入**：RLS 100% 注入在 `FROM (SELECT ... WHERE rls)` 内层子查询，**绝不泄漏到外层 `WHERE` 破坏 `LEFT JOIN`**（覆盖 **`RT-13`、`RT-14`**）。
  4. **Gate 1 & Gate 2 静态校验器**：拦截半可加库存跨期 `SUM`（**`RT-10`③**）、拦截未带分区谓词、拦截任何篡改 RLS/`mandatory_filter` 的变异 AST（**`RT-13`**）。
- **准出硬门禁（DoD）**：
  - 50 组 SQLGlot 编译快照 + 在本地 `cambrix-doris` 上实跑编译出的 SQL，结果与 `oracle_ground_truth.json` 误差 $\le 10^{-6}$；
  - **`RT-04`、`RT-05`、`RT-06`、`RT-07`、`RT-08`、`RT-10`、`RT-11`②、`RT-12`、`RT-13`、`RT-14`** 共 10 条红队在编译器+Doris 执行层 100% 绿灯。

#### Milestone 2-B：C2 因果 2-Stage 五步意图引擎 (`services/core/intent_engine/`)
- **核心任务**：
  1. **Step 1（隔离指代 + 确定性企业日历）**：强制核验 `prev.user_id == curr.user_id AND prev.rls_scope_hash == curr.rls_scope_hash`（不匹配则 `inheritance_security_verified = False`，阻断群聊跨人继承，覆盖 **`RT-03`**）；纯确定性代码解析自然日历、财年（`FISCAL_CALENDAR`）、同比/环比（`YOY`/`MOM`）、MTD/QTD（覆盖 **`RT-04`**）。
  2. **Step 2（Stage A 槽位与复合意图识别）**：支持 LLM Strict JSON Schema 输出 + 本地确定性规则回退/录制 Fixture（保证无外部 API Key 时 CI 100% 可重放，有 API Key 时直连真实大模型）；识别 4 类 v1 意图、复合意图（`METRIC_QUERY + WHAT_IF_WEIGHT_SIMULATION`）、`domain_intent`（`COMPANY_WIDE` vs `SINGLE_DOMAIN`）以及未定义业务常量（如“及格线” `is_defined_numeric_literal = False`）。
     **LLM 基线（2026-12-01 起）**：统一 `deepseek-v4.1-flash`，OpenAI 兼容网关 `https://opencode.ai/zen/go/v1`；路由真源 `config/feature_flags.yaml → llm`，密钥仅存本地 `.env` 的 `DATABOT_LLM_API_KEY`（git 忽略）。
  3. **Step 3（Stage B NEOR 本体召回 + Value Linker + 条件 Call 2）**：按域与用户 `clearance` 检索 PG/Redis 本体索引（带 `negative_evidence`）；通过 Redis RediSearch / 前缀索引将“美妆”→`IND_BEAUTY_04`、“苹果”→`Apple Inc.` 零幻觉链接（覆盖 **`RT-11`①**）；核验目标 DAG 的 `allowed_weight_codes` 封闭权重键（非法键如 `w_servce` 直接抛 400，覆盖 **`RT-09`**）。
  4. **Step 4（校准三态消歧门控 + `GuidedFallbackPayload`）**：实现 `w1=5.0, w2=10.0, w3=2.0, min_delta=3.0`；当 `domain_intent == 'COMPANY_WIDE'` 时**严禁靠 `w1` 自动锁死部门口径**（覆盖 **`RT-01`**）；当存在未定义常量“及格线”时强制返回 `REQUIRE_USER_CLARIFICATION`（覆盖 **`RT-09`**）；非 `AUTO_LOCKED` 时 `step5_canonical_dsl` 必为 `None` 且附带可点击澄清胶囊。
  5. **Step 5（签发封闭判别联合体 DSL v3）**：仅引用 Step 1 / Step 3 已验证 ID 产出 `CanonicalQueryPlan`。
- **准出硬门禁（DoD）**：
  - Step 1 日历 Exact Match = 100%，Step 3 枚举捏造率 = 0%；
  - **`RT-01`、`RT-03`、`RT-09`、`RT-11`①** 及旗舰走查场景（张经理两轮追问）100% 绿灯。

---

### Milestone 3：C5 QCRG 四级 CBO 执行网关、三键合一缓存/SingleFlight、物理 `KILL QUERY` 与 Gate 4 凭证
- **开发模式**：主会话串行（涉及 Redis 分布式锁、Doris 并发会话与异步取消生命周期）
- **核心任务**（`services/core/execution_gateway/` & `verification_harness/`）：
  1. **三键合一 L0 语义缓存 & Redis 引用计数 SingleFlight**：使用 `safe_result_key`（含 `rls_scope_hash + clearance + spec_hash + watermark + engine_id`）；同 `rls_scope_hash` 50 并发冷问合并为 1 次物理 Doris 查询；不同大区（如 `u_sales_east` vs `u_sales_south`）`safe_result_key` 严格不同，并发物理查询次数 `== 2`（覆盖 **`RT-02`**）。
  2. **四级 CBO 车道判定（L0 / L1 / L2 / L3）**：内存基线初筛 + 灰区 200ms `EXPLAIN`；超阈值（L3）同步拦截返回缩窗引导卡片；MySQL OLTP 点查强制校验 $\le 10$ 万行且禁分析 GroupBy。
  3. **Doris 物理可取消执行器 (`DorisExecutor`)**：通过 `aiomysql` 连接 `cambrix-doris:9030`，透传 `trace_id`（设置查询标记 / 记录 connection thread id），当收到取消请求或超时（`15000ms`），1 秒内通过独立控制连接下发物理 `KILL QUERY` 并清理会话槽位。
  4. **Gate 3（可选慢路径紧凑摘要回译）、Gate 4（分层统计基线 Z-Score 体检，冷启动 `<30` 点标 `EXPLORATORY` 不阻断，`MAX_BACKTRACK=0`）与三级 `Verifiable Data Receipt`（`CERTIFIED` / `EXPLORATORY` / `PARTIAL_NOT_READY`）**。
  5. **故障降级矩阵落地**：Redis 停机、Gravitino 停机、Doris 超时等全部按 `config/guardrails.yaml` 第 10 节优雅降级并写入 `receipt.degradations[]`。
- **准出硬门禁（DoD）**：
  - **`RT-02`**（跨区并发零串数）+ 同区 50 并发 SingleFlight 物理查询 `= 1` 测试通过；
  - 运行中 `cancel` 1s 内物理 `KILL QUERY` 生效，0 僵尸查询。

---

### Milestone 4（Stage A / Wave 1 端到端闭环）：C1 零信任网关 + Host FSM + 9 类 SSE + `[P3] ext_viz_trace`
- **开发模式**：主会话串行贯通 + **第一次全量隔离 Subagent Code Review**
- **核心任务**：
  1. **零信任 IAM 鉴权中间件 (`services/core/api/auth.py`)**：解析 Bearer Token，从 PG `sys_user_context` 组装不可篡改 `UserSecurityContext`（绝不信任客户端 Body 里的权限字段）；校验 `X-Tenant-Id`、`X-Request-Id` 与写接口 `Idempotency-Key`。
  2. **Host FSM 与 Typed Blackboard (`services/core/host_fsm/`)**：基于 PG `harness_query_execution` 分区表管理会话状态流转、Redis Lua 用户并发槽账本（`user_max_concurrent_slots = 2`）、异步发布 `QueryExecutedEvent` 至 Redis Streams。
  3. **Wave 1 唯一默认开启插件 `[P3] ext_viz_trace`**：纯函数编译 6 步白盒推导链（`trace_step`）、确定性 ECharts v5 图表 Spec（`chart_spec`）、分页表格（`table_payload`）与推荐追问芯片；测试其超时/抛错时自动 `FAIL_OPEN` 降级为纯表格且写入 `VIZ_FALLBACK_TABLE_ONLY`。
  4. **挂载核心 REST/SSE 路由**：
     - `GET /api/v1/workbench/bootstrap`
     - `POST /api/v1/chat/queries`（流式输出 9 类封闭 SSE 帧）
     - `POST /api/v1/executions/{trace_id}/cancel`
     - `POST /api/v1/executions/{trace_id}/feedback`
- **★ Stage A 里程碑大考（DoD）**：
  - **`RT-01` ~ `RT-14` 前 14 条核心红队通过 FastAPI HTTP/SSE 接口端到端 14/14 全绿**；
  - 关闭全部 7 个插件开关（含 P3）时，核心问数主干 100% 正常返回结果与数字凭证。

---

### Milestone 5（Stage B / Wave 2 插件环）：高频提效、定时快照与双层纠偏治理（攻克 `RT-15`~`RT-18`）
- **开发模式**：4 个插件彼此通过 SPI 与事件总线隔离，可**双线并行委托 Subagent**（线 1：`P1 + P7`；线 2：`P4 + P6`），主会话负责集成与红队验收。
- **核心任务**：
  1. **`[P1] ext_user_memory`**：消费 `QueryExecutedEvent` 记录频次衰减记忆；`Hook_PreStep1` 50ms 内注入 `PersonalContextPack`（严格按 `user_id + rls_scope_hash` 隔离）；消费 `PartitionReadyEvent` 触发背压受控预热（**覆盖 `RT-15`：东区预热后南区同文提问 100% miss 东区缓存**）。
  2. **`[P7] ext_correction_gov`**：`POST /api/v1/executions/{trace_id}/corrections` 步级结构化补丁提交；**写操作 `FAIL_CLOSED` 安全校验**（企图改 RLS 或删 `is_deleted=0 / risk_fraud_flag=0` 直接返 `403 ERR_CORRECTION_SAFETY_VIOLATION`，**覆盖 `RT-16`**）；个人纠偏严格隔离 + 提名 `TEAM/GLOBAL` 自动跑 Golden 回归/Shadow Diff + 四眼审批 `approver_id != submitter_id` + 一键回滚（**覆盖 `RT-17`**）。
  3. **`[P4] ext_kpi_launchpad`**：`/api/v1/kpi-cards` CRUD 与快照读取（复用 Core `compile_and_execute`，按 `safe_result_key` 落 `ux_kpi_card_snapshot` 与 Redis L0，P95 `< 100ms`，0 LLM）。
  4. **`[P6] ext_kpi_scheduler`**：`/api/v1/subscriptions/kpi` 每日定时同步至 Doris `ads.ads_user_kpi_snapshot_d` 与 PG `sched_kpi_snapshot_d`（支持 30 天幂等回填）；**计算期与读取期双期重验 IAM `rls_scope_hash`**（转岗后 100% 拒返旧华东快照，离职自动挂起，**覆盖 `RT-18`**）。
- **★ Stage B 里程碑大考（DoD）**：
  - **`RT-01` ~ `RT-18` 全部 18 条 CI 红队硬门禁 18/18 100% 全绿！**

---

### Milestone 6（Stage C / Wave 3 插件环）：无网白名单统计沙箱、认证引导式 Skill、主动洞察与资产治理
- **开发模式**：2 条独立支线并行（线 1：`core/sandbox` + `[P2] ext_guided_skills`；线 2：`[P5] ext_proactive_insights` + `C6 governance`）
- **核心任务**：
  1. **无网白名单统计沙箱 (`services/core/sandbox/`)**：纯 Python/PyArrow 确定性实现 4 个 TDD 审计纯函数：`adtributor_surprise`、`mix_vs_rate_shift`、`cohort_curve_drift`、`waterfall_bridge`（零网络、3s 超时、严禁 LLM 口算）。
  2. **`[P2] ext_guided_skills`**：预置 3 大数据团队认证 Skill（营收/毛利异动诊断、同期群留存、跨部门毛利桥接复盘）；`Hook_PostStep2` 路由匹配（$\ge 0.75$）与缺槽引导卡片（`skill_slot_card`）；子查询受用户并发槽信号量（`user_max_concurrent_slots=2`）限流排队（防 12 槽死锁）；在 `TRAP-07` 毛利异动埋点上精确算出 `-2.40pp = 结构 -0.65pp + 费率 -1.75pp`（误差 $< 10^{-6}$）。
  3. **`[P5] ext_proactive_insights`**：离线聚类与历史 $\ge 30$ 点异常检测 + 必带确定性归因 + 反疲劳频控（每日 $\le 1$ 摘要、每周 $\le 3$ 条、同根因 72h 去重）。
  4. **`C6 core/governance`**：`information_schema` Schema Drift 哨兵（发现列变更自动挂起受影响指标并告警）+ 周级 MPS 物化视图收益提案生成器（仅生成含 RLS 列的 SQL/PR 草案供人工审批，严禁无人审自动建 MV）。
- **准出硬门禁（DoD）**：
  - 3 大认证 Skill 路由 F1 $\ge 95\%$，`TRAP-07` Top-3 根因命中率 `100%`，Mix-vs-Rate 偏差 $< 10^{-6}$。

---

### Milestone 7：L2 300 条独立 Oracle 准确率评测、L4 性能/Chaos 验收与轻量引导工作台
- **开发模式**：主会话总控验收 + 隔离 Subagent 终审
- **核心任务**：
  1. **L2 300 条分层独立 Oracle 回归套件 (`tests/l2_oracle/`)**：10 个 `TIER_A` 认证指标 × 30 条问法（覆盖 4 类意图、同词异义、时间对比、未锁账、What-If），输出 `metric × intent` 准确率矩阵与 Wilson 95% 置信下界报告（硬门禁 $\ge 95.0\%$）。
  2. **L4 并发压测与 5 项 Chaos 故障注入 (`tests/l4_chaos/`)**：
     - 压测 KPI 卡片（50 并发 P95 `<100ms`）、每日快照（P95 `<120ms`）、L0 缓存（P95 `<200ms`）、L1 冷查（P95 `<3.5s`）；
     - 注入 5 项故障（停 Redis / 停 Gravitino / 模拟 LLM 503 / 插件抛异常 / Doris 查询超时），验证 **0 静默错数、0 悬挂会话、100% 写入 `receipt.degradations[]`**。
  3. **轻量引导式 Web 工作台 (`web_console/`)**：零构建原生 ES Module，对接 `/workbench/bootstrap` 与 9 类 SSE 帧；问数白盒链、澄清续跑、步级纠偏、ECharts 真实数据、三级凭证、运行诊断、KPI / 技能 / 订阅 / 治理视图，支持本机浏览器一键演示与可重复 Playwright 冒烟验证。
  4. **容器化合龙**：将 `databot-engine`（端口 `8000`）作为第 6 个服务接入 `deploy/orbstack/docker-compose.cambrix.yml`（设为可选 profile 或一键启动），更新 `verify-stack.sh`。

---

## 四、 每个 Milestone 的标准 Agent 协作 SOP（循环剧本）

在后续每一个 Milestone 的开发中，我和你严格按以下 5 步闭环推进：

1. **Step 1 — 契约与红队测试先行（主会话，`pstack:tdd`）**：
   - 先写本 Milestone 对应的 `tests/l1_unit/test_*.py` 与 `tests/l3_redteam/test_rt_*.py`，运行 `pytest` 确认预期红灯。
2. **Step 2 — 最小干净实现（主会话 或 有界正交 Subagent）**：
   - 仅当存在两个无共享文件的独立子模块（如 M2-A 编译器 vs M2-B 意图引擎，或 M5 的 4 个独立插件）时，派发 Subagent 并行编码；核心主干与跨模块状态流转留主会话。
3. **Step 3 — 实机 CambriX 验证（主会话）**：
   - 针对真实运行中的 `cambrix-doris` / `cambrix-postgres` / `cambrix-redis` / `cambrix-gravitino` 跑通测试，严禁只靠 Mock 自嗨。
4. **Step 4 — 干净上下文隔离 Code Review（独立 Subagent / `/code-review high`）**：
   - 拉起**零历史上下文**的 Review Subagent，仅传入 `git diff` + `CLAUDE.md` 红线清单，做对抗式挑刺；发现任何 P0/P1 缺陷立即在主会话修复并补单测。
5. **Step 5 — 阶段收口与上下文清理**：
   - 更新 `docs/roadmap.md` 进度勾选 → 提交原子 Git Commit → 执行 `/compact` 保持上下文窗口始终高信噪比。

---

## 五、 进度追踪看板（Execution Checklist）

- [x] **Pre-M0**：v3.0 架构蓝图、ADR-0002/0003、DSL v3 Schema、PG 35 表 DDL、CambriX 5 组件本地容器栈就绪并 Healthy
- [x] **Milestone 0** ✅ 2026-12-01：`uv` 工程脚手架、`config/*.yaml` 强类型加载器（含 `llm` 路由段）、DIP 静态检查、`services.core.health` 5/5 连通
- [x] **Milestone 1-A** ✅ 2026-12-01：`contracts/` Pydantic v2 全量契约（security / DSL v3 / 本体与 DAG / 事件与 SSE / 插件 DTO）+ `core/spi/` 7 大 Protocol 与注册熔断器，L1 52 条全绿
- [x] **Milestone 1-B** ✅ 2026-12-01：`databot_seed` 确定性工厂（8,010 行 + `TRAP-01`~`TRAP-10`）+ 独立 Oracle `tests/fixtures/oracle_ground_truth.json`；Doris 16 表 / MySQL 3 表 / PG 11 表种子 + Gravitino 双 catalog 校验；L1 71 条 + 实库对账 6 条全绿
- [x] **Milestone 2-A** ✅ 2026-12-01：`C3` 单趟 SQLGlot IR 编译器（对称预聚合 CTE / `NOT EXISTS` / COALESCE / SCD2 半开区间 / 双期对齐 / 会计对账桥 / 加权 DAG / 半可加拦截 / 结构化 RLS / 四重物化剪枝 / 分级 k-匿名 HAVING）+ `C4` Gate 1/2 静态栅栏；L1 18 条编译器契约 + 12 组 SQL 快照 + Doris 实跑对账（RT-04~08、10、11②、13）全绿
- [x] **Milestone 2-B** ✅ 2026-12-01：`C2` 因果 2-Stage 五步意图引擎（隔离指代继承 / 确定性企业日历 / 槽位规则 + LLM 严格 JSON Schema + 录制回放 / NEOR 枚举零幻觉链接 / 三态消歧门控 / 封闭 DSL 签发）；RT-01、03、09、11① 与旗舰两轮追问全绿
- [x] **Milestone 3** ✅ 2026-12-01：`C5` QCRG 四级 CBO（内存初筛 + 灰区 200ms `EXPLAIN`）/ 三键合一 L0 语义缓存 / 引用计数 SingleFlight（50 并发→1 次物理）/ `aiomysql` 可取消执行器（1s 内物理 `KILL QUERY`、0 僵尸）/ Gate 4 统计体检（冷启动 `EXPLORATORY` 不阻断）/ 三级 `Verifiable Data Receipt` / Redis 停机降级矩阵；RT-02 与取消 SLA 全绿
- [x] **Milestone 4 (Stage A / Wave 1 交付)** ✅ 2026-12-01：`C1` FastAPI 零信任网关（Bearer → `sys_user_context` 服务端组装 + 租户/`X-Request-Id`/`Idempotency-Key` 校验）· `Host FSM`（`harness_query_execution` 生命周期 + Redis Lua 用户并发槽 + Typed Blackboard 跨用户隔离 + `QueryExecutedEvent`）· 9 类 SSE 封闭帧 · `[P3] ext_viz_trace`（6 步推导链 + 确定性 ECharts v5 + FAIL_OPEN 纯表格降级）· 取消/反馈路由（`ux_query_feedback` 属主校验）；**`RT-01`~`RT-14` 经 FastAPI HTTP/SSE 端到端 15/15 全绿（含关闭全部 7 插件的主干验证）**；隔离评审 P0/P1 全部修复（真实 SingleFlight 取消落 `CANCELLED`、Redis 槽位恢复自愈、`(trace_id, created_at)` 幂等账本、RT-09 前置 HTTP 400、插件不可覆盖 Core 核验字段）
- [x] **Milestone 5 (Stage B / Wave 2 交付)** ✅ 2026-12-01：`[P1] ext_user_memory`（四维隔离记忆 + `QueryExecutedEvent` 信号 + `PartitionReady` 背压预热，`QueryEngine` 复用主核）/ `[P4] ext_kpi_launchpad`（单指标卡片 CRUD + 0-LLM 快照，`DATA_NOT_READY` 值为 `None`）/ `[P6] ext_kpi_scheduler`（计算期/读取期 `rls_scope_hash` 双期重验 + 转岗/离职挂起 + 30 天幂等回填 + Doris 派生同步）/ `[P7] ext_correction_gov`（`FAIL_CLOSED` 安全补丁校验 + 安全审计落库 + 个人隔离 + Golden/Shadow Diff 四眼审批 + 一键回滚）；Core 新增 `QueryEngine`/`SecurityContextProvider` SPI 能力与组合根路由装配；**`RT-01`~`RT-18` 18/18 全绿（L1 228 + L2 6 + L3 48 = 282 条全绿）**
- [x] **Milestone 6 (Stage C / Wave 3 交付)** ✅ 2026-12-01：`core/sandbox` 无网白名单四算子（`adtributor_surprise` / `mix_vs_rate_shift` / `cohort_curve_drift` / `waterfall_bridge`，白名单+3s 超时+独立线程隔离+`EXPLORATORY`）· `[P2] ext_guided_skills`（Git YAML 技能真源、确定性主体词×线索词路由、目标指标/时间窗**真实生效**、未认证指标显式 503、`Hook_PostStep2` 仅在 `MISSING_REQUIRED_SLOT`/`OUT_OF_SCOPE_GUIDED` 且非 `COMPANY_WIDE` 时接管、用户并发槽 2 排队 + 15s 总预算、技能会话 REST）· `[P5] ext_proactive_insights`（冷启动门禁、MAD 零方差回退、Jaccard 新兴热点、必带确定性归因、按租户/域显式触达、Asia/Shanghai 日频控）· `C6 governance`（Schema Drift 仅挂起+Owner 告警、MPS 空 RLS 声明直接拒绝、脏时间戳不进 GC、全部人工审批）；**Skill Top-1 路由 F1 = 100%（72 条评测集）、TRAP-07 归因 `-2.40pp = -0.65pp + -1.75pp`（残差 2.8e-17）且 Top-3 根因 100% 命中；营收 Skill 剧本已在 Doris 实机执行并验证选中指标生效**。注：cohort/margin 技能指标尚未进入本体，当前显式 `ERR_SKILL_METRIC_NOT_CERTIFIED`（路由与沙箱归因可用）；P5 定时 worker 与 C6 `information_schema`/cron 装配待 Stage C 运维接入，P5 开关默认关闭。技能会话 REST 已升级为「编译 → 真实 Doris 执行 → 白名单归因」三端点（`/sessions/{id}/execute`、`/sessions/{id}/attribute`，M7 收口）；技能剧本 v1 为标量两期，按维度分组的切片行由上游 SQL/作业提供，沙箱归因保持确定性 `EXPLORATORY`。
- [x] **Milestone 7 (v1 终局验收)** ✅ 2026-12-01：**L2 300 条分层独立 Oracle**（10 个 `TIER_A` × 30 问法，覆盖 4 类意图/同词异义/环比/未锁账/What-If，实测 **300/300、Wilson 95% 下界 98.74%**，报告 `artifacts/l2/l2_accuracy_report.json`）· **L4 性能**（KPI 卡片 50 并发 P95 33ms / 每日快照 30ms / L0 缓存 20ms / L1 冷查 33ms，全部低于 100/120/200/3500ms 门槛）· **5 项 Chaos**（停 Redis / 停 Gravitino / LLM 503 / 插件异常 / Doris 1ms 超时；0 静默错数、0 悬挂会话、凭证降级码齐全、超时后 `active_connection_ids=∅`）· **Web 引导工作台** `/console/`（零构建多视图：问数 6 步白盒链 / 阈值与同词异义澄清续跑 / 表格 + ECharts 真实数据 / 三级凭证与降级码 / 取消 / 反馈 / 步级纠偏 / 运行诊断 / KPI 看板 / 认证技能 / 订阅快照 / 纠偏治理；ECharts 本地 vendored；`scripts/verify_web_console.py` 浏览器冒烟 20/20）· **engine 容器化**（`--profile engine` 第 6 服务，`verify-stack.sh` 28/28 通过，容器内存 72MB）。**评审捕获并修复 P0：** `canonical_plan_hash` 不含 Step 3 维度身份导致「按大区/按行业」共享 L0 缓存键串结果，`safe_result_key` 现叠加解析后 SQL+参数哈希并补回归测试；另修复 MOM 环比前期区间被 `min(day,28)` 截断（11 月→10 月漏 29–31 日）的 P1。
