## Key Development Principles

遵循以下工程原则；当多条原则出现张力时，优先保证**可验证正确性**与**边界清晰度**，不为了“看似优雅”引入未经验证的复杂度：

1. **KISS（保持简洁）**：优先选择最直接、易读、易维护的实现方案。禁止在没有明确收益的情况下引入多层抽象、设计模式或复杂架构。
2. **YAGNI（按需构建）**：只实现当前需求与验收标准明确要求的功能。禁止提前编写“未来可能用到”的泛化接口、预留配置或 speculative 逻辑。
3. **TDD（测试驱动/测试先行）**：核心业务逻辑、状态流转与关键修复必须具备可执行的自动化测试。先明确预期行为与边界用例，再写实现，确保变更前后可通过测试验证。
4. **DRY（消除重复）**：避免复制粘贴业务逻辑、数据结构或核心算法。若发现多处存在相同规则或重复代码，应抽离为单一复用单元；但若两处只是巧合相似且未来演进方向不同，不要强行合并。
5. **SOLID（面向对象/模块设计准则）**：
   - **Single Responsibility（单一职责）**：每个模块、类或函数只承担一个清晰内聚的职责，变更理由单一。
   - **Open-Closed（开闭原则）**：通过扩展点或清晰接口增加新行为，尽量减少对已有稳定逻辑的侵入式修改。
   - **Liskov Substitution（里氏代换）**：子类型或实现类必须可无缝替换基类型/接口契约，不得破坏调用方的前提与后置预期。
   - **Interface Segregation（接口隔离）**：保持接口精简专注，不强迫调用方依赖用不到的方法或字段。
   - **Dependency Inversion（依赖反转）**：高层业务模块依赖抽象/接口，不直接耦合底层具体实现或外部细节。
6. **Modularity（模块化）**：按高内聚、低耦合划分独立模块，通过显式、稳定的接口通信，禁止跨模块随意读写内部状态或制造循环依赖。
7. **POLA（最小惊讶原则）**：命名、参数、返回值、错误行为与副作用必须符合开发者与用户的直觉预期，避免隐式全局状态修改或反常的静默失败。

## v3.0 Global SSOT & Architectural Redlines

后续所有编码与演进必须严格遵守本仓库 v3.0 统一事实来源（已全量合入 `ADR-0002` 与 `ADR-0003`）：

1. **单一真源（SSOT）零复制**：
   - 所有车道阈值、SLA、预算、隐私与降级策略只读 `config/guardrails.yaml`；
   - 所有插件开关与意图面门控只读 `config/feature_flags.yaml`；
   - 语义本体、指标 DAG、技能与对账桥以 Git YAML 为唯一配置真源，PostgreSQL 16 仅作编译后只读索引与运行状态账本；
   - 意图契约以 `contracts/`（Pydantic v2）导出并严格对齐 `schemas/intent/canonical_metric_query_dsl_v3.schema.json`。
2. **核心与扩展单向依赖反转（DIP）**：`services/core/` 仅依赖 `services/core/spi/` 中的精简 `Protocol`，**严禁反向 `import services.extensions.*`**；关闭全部 7 个增强开关时核心主干必须 100% 独立稳定运行。
3. **数据正确性与安全零妥协**：
   - 缓存/SingleFlight/预热/卡片/快照必须使用三键合一 `safe_result_key`（含 `rls_scope_hash + clearance + spec_hash + watermark + engine_id`）；
   - 在线 RLS 必须通过结构化 JSONB 在 `FROM` 内层子查询注入（零 SQL 字符串插值，严禁污染 `LEFT JOIN`）；
   - 四重物化剪枝必检 `spec_hash + additivity + watermark + dqc_status='PASSED'`，严禁对 `COUNT DISTINCT / AVG / RATIO` 跨粒度上卷；
   - 数值加减必须包裹 `COALESCE(col, 0)`，SCD2 必须半开区间 `[eff_start, eff_end)` 兼容 `NULL`，未就绪分区/未锁账期必须返回 `DATA_NOT_READY / NULL`（严禁填 0），超时/取消 1s 内物理 `KILL QUERY`。
4. **前 6 个月 Explicit Non-Goals（严禁越界提前建设）**：
   - 坚持 **单一 Python 3.11+ 模块化单体 + 单趟 `SQLGlot` IR 编译器**（不引入三语言分布式运行态与魔改 `MetricFlow`）；
   - 生产坚持 **Apache Doris 单主力在线引擎**，本地坚持 **OrbStack 同构单机**（前半年不做 9 引擎跨四源实时联邦）；
   - 严禁无人审批自动建 Doris Async MV / 改生产调度、严禁逆向蒸馏自动晋升 `TIER_A`、严禁实现单会话 Bitmap 差集反差分。
5. **CI 必绿门禁**：合入代码前必须 100% 通过 `schemas/testing/redteam_and_boundary_acceptance_spec.yaml` 中定义的 `RT-01`~`RT-18` 全部 18 条对抗红队断言与 L1 契约/属性单测。
