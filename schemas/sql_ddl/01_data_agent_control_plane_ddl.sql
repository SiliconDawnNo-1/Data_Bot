-- ============================================================================
-- Data_Bot v3.0 核心控制面、本体索引 (NEOR)、加权指标 DAG、四维安全策略与审计元数据库 DDL
-- 目标引擎: PostgreSQL 18 + pgvector 0.8.7 (严格单栈 PG 18，已移除不兼容的 MySQL 伪兼容声明)
-- 配置真源原则: 语义本体/指标/护栏以 Git YAML 为唯一配置真源，本库作为编译后运行索引与状态账本
-- 依据: ADR-0002 (P0-3/5/6/8/9/12, P1-4/5/7/8, P2-2/4) 全局重构 — 共 19 张核心控制面表
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS data_agent_meta;
-- 必须保留 public 以便 pgvector 的 vector(768) 类型解析正常
SET search_path TO data_agent_meta, public;

-- ============================================================================
-- 模块一：多租户、组织树闭包、用户安全上下文、四维权限策略与并发配额账本 (5 表)
-- ============================================================================

-- 1.1 业务域与部门命名空间注册表
CREATE TABLE sys_domain_namespace (
    domain_id                  VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    domain_name                VARCHAR(128) NOT NULL,
    parent_domain_id           VARCHAR(64) REFERENCES sys_domain_namespace(domain_id),
    default_gravitino_metalake VARCHAR(128) NOT NULL,
    priority_weight            NUMERIC(5,2) DEFAULT 5.00 NOT NULL CHECK (priority_weight >= 0),
    owner_user_id              VARCHAR(64) NOT NULL,
    description                TEXT,
    is_active                  BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_sys_domain_tenant ON sys_domain_namespace(tenant_id, is_active);

-- 1.2 组织架构闭包表 (用于确定性展开 RLS 管辖大区/战队层级，同步自企业 IAM)
CREATE TABLE sys_org_hierarchy_closure (
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    ancestor_org_id            VARCHAR(64) NOT NULL,
    descendant_org_id          VARCHAR(64) NOT NULL,
    depth                      INT NOT NULL CHECK (depth >= 0),
    org_type                   VARCHAR(32) NOT NULL CHECK (org_type IN ('COMPANY', 'BU', 'REGION', 'DEPT', 'TEAM')),
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    PRIMARY KEY (tenant_id, ancestor_org_id, descendant_org_id)
);
CREATE INDEX idx_org_closure_descendant ON sys_org_hierarchy_closure(tenant_id, descendant_org_id);

-- 1.3 企业用户与不可篡改安全上下文表 (同步自 IAM / 飞书 / 企微)
CREATE TABLE sys_user_context (
    user_id                    VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    employee_no                VARCHAR(64) NOT NULL,
    display_name               VARCHAR(128) NOT NULL,
    primary_dept_id            VARCHAR(64) NOT NULL,
    primary_domain_id          VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    secondary_domains          JSONB DEFAULT '[]'::jsonb NOT NULL,
    default_domain_override    VARCHAR(64) REFERENCES sys_domain_namespace(domain_id),
    job_level                  VARCHAR(32) NOT NULL,
    sensitivity_clearance      INT DEFAULT 1 NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    rls_org_scope              JSONB NOT NULL,                 -- 封闭 Schema: {"scope_mode":"SCOPED"|"ALL", "region_codes":[], ...}
    rls_scope_hash             CHAR(64) NOT NULL,              -- sha256(canonical_json_sorted(rls_org_scope))
    max_concurrent_slots       INT DEFAULT 2 NOT NULL CHECK (max_concurrent_slots BETWEEN 1 AND 16),
    daily_cost_quota           NUMERIC(12,2) DEFAULT 1000.00 NOT NULL CHECK (daily_cost_quota > 0),
    is_active                  BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    UNIQUE (tenant_id, employee_no)
);
CREATE INDEX idx_sys_user_tenant_domain ON sys_user_context(tenant_id, primary_domain_id, is_active);
CREATE INDEX idx_sys_user_rls_hash ON sys_user_context(tenant_id, rls_scope_hash);

-- 1.4 四维细粒度安全策略表 (MLS / 结构化 JSONB RLS / 拆列 CLS 脱敏与禁谓词 / k-匿名 + 支配规则)
-- 修复 P0-5 / P0-6: 废除字符串插值模板与不可实现的相邻会话 Bitmap 差集拦截
CREATE TABLE sec_access_policy (
    policy_id                  VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    policy_name                VARCHAR(128) NOT NULL,
    priority                   INT DEFAULT 100 NOT NULL CHECK (priority >= 1),
    subject_type               VARCHAR(32) NOT NULL CHECK (subject_type IN ('ROLE', 'DEPT', 'USER', 'DOMAIN')),
    subject_id                 VARCHAR(64) NOT NULL,
    resource_type              VARCHAR(32) NOT NULL CHECK (resource_type IN ('METRIC', 'ONTOLOGY_ENTITY', 'PHYSICAL_TABLE', 'PHYSICAL_COLUMN')),
    resource_uri               VARCHAR(256) NOT NULL,
    permission_effect          VARCHAR(16) NOT NULL CHECK (permission_effect IN ('ALLOW', 'DENY', 'MASK')),
    -- 结构化封闭 JSONB RLS 规则 (启动期校验 scope_key，编译期在 FROM 子查询内注入，严禁泄漏至外层 WHERE 破坏 LEFT JOIN)
    rls_predicate_json         JSONB,
    -- 拆开投影脱敏与谓词禁令：支持高敏列同时脱敏输出且禁止用于 WHERE/HAVING/JOIN/ORDER BY 侧信道盲注
    cls_mask_expr              VARCHAR(128) CHECK (cls_mask_expr IS NULL OR cls_mask_expr IN ('MASK_PHONE', 'MASK_EMAIL', 'MASK_ID_CARD', 'HASH_SHA256', 'REDACT_NULL')),
    predicate_allowed          BOOLEAN DEFAULT TRUE NOT NULL,
    -- 生产级防差分推理组合：安全切片白名单 + k-匿名 (L2>=5, L3/L4>=10) + Top-1 支配规则 (>80% 抑制)
    min_k_anonymity            INT DEFAULT 5 NOT NULL CHECK (min_k_anonymity >= 1),
    dominance_max_ratio        NUMERIC(5,4) DEFAULT 0.8000 NOT NULL CHECK (dominance_max_ratio > 0 AND dominance_max_ratio <= 1.0),
    safe_slice_whitelist_json  JSONB,
    is_enabled                 BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    UNIQUE (tenant_id, subject_type, subject_id, resource_type, resource_uri, priority)
);
CREATE INDEX idx_sec_policy_lookup ON sec_access_policy(tenant_id, subject_type, subject_id, resource_type, is_enabled, priority);

-- 1.5 用户并发槽位与每日算力配额预留账本 (配合 Redis Lua 原子扣减，防并发超发与 RCA 扇出逃逸)
CREATE TABLE sys_user_quota_ledger (
    reservation_id             VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    trace_id                   VARCHAR(64) NOT NULL,
    biz_date                   DATE NOT NULL,
    slots_reserved             INT NOT NULL CHECK (slots_reserved >= 1),
    estimated_cost             NUMERIC(12,2) DEFAULT 0.00 NOT NULL CHECK (estimated_cost >= 0),
    actual_cost                NUMERIC(12,2),
    ledger_status              VARCHAR(24) NOT NULL CHECK (ledger_status IN ('RESERVED', 'COMMITTED', 'RELEASED', 'EXPIRED')),
    expires_at                 TIMESTAMPTZ NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_quota_ledger_user_date ON sys_user_quota_ledger(tenant_id, user_id, biz_date, ledger_status);
CREATE INDEX idx_quota_ledger_expire ON sys_user_quota_ledger(ledger_status, expires_at) WHERE ledger_status = 'RESERVED';

-- ============================================================================
-- 模块二：Apache Gravitino 单向物理元数据快照、分区水位与引擎红线注册表 (3 表)
-- 修复 P1-5 / P1-8: 确立 Gravitino 单向物理源（废除双向同步脑裂），补齐时间->分区派生与分区级水位锁账表
-- ============================================================================

-- 2.1 异构存储与计算引擎集群注册表 (含物理 KILL QUERY 取消句柄与 HBase RowKey 编码规范)
CREATE TABLE meta_storage_compute_engine (
    engine_id                  VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    engine_type                VARCHAR(32) NOT NULL CHECK (engine_type IN ('DORIS', 'CLICKHOUSE', 'MYSQL', 'HIVE', 'SPARK', 'FLINK', 'ICEBERG', 'PAIMON', 'HBASE', 'NEBULAGRAPH', 'DUCKDB')),
    enabled_phase              VARCHAR(16) DEFAULT 'PHASE_1' NOT NULL CHECK (enabled_phase IN ('PHASE_1', 'PHASE_2', 'PHASE_3')),
    gravitino_catalog          VARCHAR(128) NOT NULL,
    sql_dialect                VARCHAR(32) NOT NULL CHECK (sql_dialect IN ('doris', 'clickhouse', 'spark', 'mysql', 'duckdb', 'ngql', 'hbase_api')),
    capabilities               JSONB NOT NULL,
    guardrail_limits           JSONB NOT NULL,
    workload_groups            JSONB DEFAULT '{}'::jsonb NOT NULL,
    supports_cancellation      BOOLEAN DEFAULT TRUE NOT NULL,
    kill_query_template        TEXT,                           -- 如 'KILL QUERY ${engine_query_id}'
    rowkey_encoder_spec        JSONB,                          -- HBase 必选：盐值与字段拼接编码契约
    health_metrics_url         VARCHAR(256),
    status                     VARCHAR(32) DEFAULT 'ONLINE' NOT NULL CHECK (status IN ('ONLINE', 'DEGRADED', 'OFFLINE')),
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 2.2 统一物理数据集单向同步快照表 (Gravitino -> PG 单向同步 + Schema Drift 哨兵)
CREATE TABLE meta_physical_dataset (
    dataset_uri                VARCHAR(256) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    engine_id                  VARCHAR(64) NOT NULL REFERENCES meta_storage_compute_engine(engine_id),
    dw_layer                   VARCHAR(24) NOT NULL CHECK (dw_layer IN ('ODS', 'DWD', 'DIM', 'DWS', 'ADS', 'KV_PROFILE', 'GRAPH_TAG_EDGE')),
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    physical_db                VARCHAR(128) NOT NULL,
    physical_table             VARCHAR(128) NOT NULL,
    grain_columns              JSONB NOT NULL,                 -- 防 Fan-out 唯一粒度主键
    partition_columns          JSONB DEFAULT '[]'::jsonb NOT NULL,
    -- 修复 P1-8: 业务时间维到物理分区键的确定性派生规则，如 {"sign_date": "dt = DATE(sign_date)"}
    time_dimension_to_partition JSONB DEFAULT '{}'::jsonb NOT NULL,
    mandatory_filters_json     JSONB DEFAULT '{}'::jsonb NOT NULL,
    rls_columns                JSONB DEFAULT '[]'::jsonb NOT NULL,
    scd_type                   VARCHAR(24) DEFAULT 'NONE' NOT NULL CHECK (scd_type IN ('NONE', 'SCD1', 'SCD2_HALF_OPEN', 'SNAPSHOT_DAILY')),
    scd_time_columns           JSONB,                          -- {"start_col": "eff_start_dt", "end_col": "eff_end_dt", "null_means_current": true}
    stats_total_rows           BIGINT DEFAULT 0 NOT NULL CHECK (stats_total_rows >= 0),
    stats_avg_row_bytes        INT DEFAULT 128 NOT NULL CHECK (stats_avg_row_bytes > 0),
    stats_daily_rows           BIGINT DEFAULT 0 NOT NULL CHECK (stats_daily_rows >= 0),
    latest_watermark           VARCHAR(64),
    freshness_sla_cron         VARCHAR(64),
    schema_fingerprint         CHAR(64) NOT NULL,              -- 物理列与类型指纹，用于每晚 Schema Drift 哨兵
    schema_drift_status        VARCHAR(32) DEFAULT 'SYNCED' NOT NULL CHECK (schema_drift_status IN ('SYNCED', 'SCHEMA_DRIFT_SUSPENDED')),
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_phys_dataset_engine_domain ON meta_physical_dataset(tenant_id, engine_id, domain_id, dw_layer);
CREATE INDEX idx_phys_dataset_drift ON meta_physical_dataset(schema_drift_status) WHERE schema_drift_status <> 'SYNCED';

-- 2.3 分区级就绪水位、DQC 与财务锁账状态表 (支撑 per_metric_time 精确就绪判定与严禁填 0)
CREATE TABLE meta_dataset_partition_watermark (
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    dataset_uri                VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri) ON DELETE CASCADE,
    partition_key_val          VARCHAR(64) NOT NULL,           -- 如 '2026-10', '2026-11-29'
    watermark_ts               TIMESTAMPTZ NOT NULL,
    dqc_status                 VARCHAR(16) NOT NULL CHECK (dqc_status IN ('PASSED', 'NOT_READY', 'FAILED')),
    lock_status                VARCHAR(16) DEFAULT 'LOCKED' NOT NULL CHECK (lock_status IN ('OPEN', 'LOCKED', 'RESTATED')),
    row_count                  BIGINT DEFAULT 0 NOT NULL CHECK (row_count >= 0),
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    PRIMARY KEY (tenant_id, dataset_uri, partition_key_val)
);
CREATE INDEX idx_partition_wm_status ON meta_dataset_partition_watermark(dataset_uri, dqc_status, lock_status);

-- ============================================================================
-- 模块三：企业本体论索引 (NEOR — 由 Git YAML 编译同步) 与安全关联图谱 (3 表)
-- ============================================================================

-- 3.1 本体实体与语义对象表
CREATE TABLE onto_entity_object (
    entity_uri                 VARCHAR(128) PRIMARY KEY CHECK (entity_uri LIKE 'entity://%'),
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    entity_name                VARCHAR(128) NOT NULL,
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    primary_key_semantic       VARCHAR(64) NOT NULL,
    backing_datasets           JSONB NOT NULL,
    domain_scoped_synonyms     JSONB DEFAULT '{}'::jsonb NOT NULL, -- 按域隔离同义词，防跨域误召回
    description                TEXT,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 3.2 语义维度与业务客群切片索引表 (统一 dim:// URI；value_index_enabled 默认 FALSE 防 Redis OOM)
CREATE TABLE onto_semantic_dimension (
    dim_uri                    VARCHAR(128) PRIMARY KEY CHECK (dim_uri LIKE 'dim://%'),
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    dim_code                   VARCHAR(64) NOT NULL,
    dim_cn_name                VARCHAR(128) NOT NULL,
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    entity_uri                 VARCHAR(128) NOT NULL REFERENCES onto_entity_object(entity_uri),
    dim_type                   VARCHAR(32) NOT NULL CHECK (dim_type IN ('CATEGORICAL', 'TIME', 'HIERARCHY', 'PREDEFINED_SEGMENT_FILTER')),
    dataset_uri                VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    physical_expr_json         JSONB NOT NULL,
    temporal_join_policy       VARCHAR(16) DEFAULT 'AS_WAS' NOT NULL CHECK (temporal_join_policy IN ('AS_IS', 'AS_WAS')),
    snapshot_alignment_policy  VARCHAR(40) DEFAULT 'AS_WAS_SCD2_HALF_OPEN' NOT NULL CHECK (
                                   snapshot_alignment_policy IN ('AS_WAS_SCD2_HALF_OPEN', 'MATCH_QUERY_PERIOD_END_SNAPSHOT', 'LATEST_AS_IS_SNAPSHOT')
                               ),
    cardinality_tier           VARCHAR(24) DEFAULT 'HIGH_ON_DEMAND' NOT NULL CHECK (
                                   cardinality_tier IN ('LOW_LE_50K', 'MEDIUM_PREFIX', 'HIGH_ON_DEMAND')
                               ),
    -- 修复 P1-7: 严禁默认开启全局枚举索引，仅对 <=50,000 基数维表显式启用
    value_index_enabled        BOOLEAN DEFAULT FALSE NOT NULL,
    rls_protected_column       BOOLEAN DEFAULT FALSE NOT NULL,
    synonyms                   JSONB DEFAULT '[]'::jsonb NOT NULL,
    negative_evidence          JSONB DEFAULT '[]'::jsonb NOT NULL,
    business_definition        TEXT NOT NULL,
    spec_hash                  CHAR(64) NOT NULL,
    embedding                  vector(768),                    -- 真实启用 pgvector 语义召回
    status                     VARCHAR(32) DEFAULT 'CERTIFIED' NOT NULL CHECK (status IN ('CERTIFIED', 'DRAFT', 'DEPRECATED')),
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_onto_dim_code_domain ON onto_semantic_dimension(tenant_id, dim_code, domain_id, status);
CREATE INDEX idx_onto_dim_embedding_hnsw ON onto_semantic_dimension USING hnsw (embedding vector_cosine_ops);

-- 3.3 本体关系图谱与安全关联边 (补齐双方向二级索引)
CREATE TABLE onto_relationship_edge (
    edge_id                    VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    source_dataset_uri         VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    target_dataset_uri         VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    cardinality                VARCHAR(16) NOT NULL CHECK (cardinality IN ('MANY_TO_ONE', 'ONE_TO_ONE', 'ONE_TO_MANY', 'MANY_TO_MANY', 'GRAPH_EDGE')),
    join_type                  VARCHAR(16) DEFAULT 'LEFT' NOT NULL CHECK (join_type IN ('LEFT', 'INNER', 'SEMI')),
    join_condition_ast         JSONB NOT NULL,
    bridge_dataset_uri         VARCHAR(256) REFERENCES meta_physical_dataset(dataset_uri),
    is_cross_engine            BOOLEAN DEFAULT FALSE NOT NULL,
    federation_strategy        VARCHAR(32) DEFAULT 'LOCAL_JOIN' NOT NULL CHECK (
                                   federation_strategy IN ('LOCAL_JOIN', 'BROADCAST_DIM', 'ARROW_TEMP_TABLE_JOIN', 'GRAPH_PREFILTER')
                               )
);
CREATE INDEX idx_onto_edge_source ON onto_relationship_edge(source_dataset_uri);
CREATE INDEX idx_onto_edge_target ON onto_relationship_edge(target_dataset_uri);

-- ============================================================================
-- 模块四：标准化指标索引、跨层加权 DAG、分层统计基线与会计对账桥 (4 表)
-- 修复 P2-2 / P1-8: 仅保留 URI @vN 作为唯一版本载体；按 spec_hash 冻结版本；补齐分层基线表
-- ============================================================================

-- 4.1 标准化指标注册索引表 (由 Git YAML 编译导入，单版本载体 URI @vN)
CREATE TABLE metric_definition (
    metric_uri                 VARCHAR(128) PRIMARY KEY CHECK (metric_uri ~ '^metric://[a-z0-9_]+/[a-z0-9_]+@v[1-9][0-9]*$'),
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    metric_code                VARCHAR(64) NOT NULL,
    metric_cn_name             VARCHAR(128) NOT NULL,
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    complexity_class           VARCHAR(32) NOT NULL CHECK (
                                   complexity_class IN ('ATOMIC_SIMPLE', 'RATIO_DERIVED', 'CUMULATIVE_WINDOW', 'MULTI_STAGE_WEIGHTED_DAG')
                               ),
    additivity_type            VARCHAR(32) NOT NULL CHECK (
                                   additivity_type IN ('ADDITIVE', 'SEMI_ADDITIVE_TIME_LAST', 'NON_ADDITIVE_DISTINCT', 'NON_ADDITIVE_RATIO', 'NON_ADDITIVE_COMPOSITE')
                               ),
    supported_grains           JSONB NOT NULL,
    default_time_window        VARCHAR(32) DEFAULT 'LAST_30_DAYS' NOT NULL,
    not_ready_policy           VARCHAR(24) DEFAULT 'ABSTAIN_NULL' NOT NULL CHECK (not_ready_policy IN ('ABSTAIN_NULL', 'FAIL_CLOSED_ALL')),
    business_formula_doc       TEXT NOT NULL,
    compiler_spec_yaml         TEXT NOT NULL,                  -- 单趟 SQLGlot IR 编译器规范 YAML (源于 Git)
    spec_hash                  CHAR(64) NOT NULL,              -- 语义规范与清洗条件版本指纹 (四重剪枝与缓存核心键)
    source_git_sha             VARCHAR(64),
    previous_metric_uri        VARCHAR(128) REFERENCES metric_definition(metric_uri), -- 一键回滚句柄
    sanity_bounds              JSONB NOT NULL,
    attribution_tree           JSONB,
    certification_tier         VARCHAR(32) DEFAULT 'DRAFT' NOT NULL CHECK (
                                   certification_tier IN ('TIER_A_CERTIFIED', 'TIER_B_DISTILLED', 'DRAFT', 'DEPRECATED')
                               ),
    schema_status              VARCHAR(32) DEFAULT 'ACTIVE' NOT NULL CHECK (
                                   schema_status IN ('ACTIVE', 'SCHEMA_DRIFT_SUSPENDED', 'DEPRECATED')
                               ),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    synonyms                   JSONB DEFAULT '[]'::jsonb NOT NULL,
    negative_evidence          JSONB DEFAULT '[]'::jsonb NOT NULL,
    embedding                  vector(768),
    is_active                  BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_metric_code_domain ON metric_definition(tenant_id, metric_code, domain_id, is_active);
CREATE INDEX idx_metric_tier_status ON metric_definition(tenant_id, domain_id, certification_tier, schema_status);
CREATE INDEX idx_metric_def_embedding_hnsw ON metric_definition USING hnsw (embedding vector_cosine_ops);

-- 4.2 跨层多阶段加权指标计算图节点表 (全结构化 JSONB 表达式 + 骨架缺省值 + 物化 spec_hash)
CREATE TABLE metric_dag_node (
    node_id                    VARCHAR(128) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    metric_uri                 VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri) ON DELETE CASCADE,
    stage_order                INT NOT NULL CHECK (stage_order >= 1),
    target_dw_layer            VARCHAR(24) NOT NULL CHECK (
                                   target_dw_layer IN ('DWD_CLEAN', 'DIM_ALIGN', 'DWS_SUB_METRIC', 'DWS_GRAPH_FEATURE', 'ADS_WEIGHTED_COMPOSITE')
                               ),
    upstream_node_ids          JSONB DEFAULT '[]'::jsonb NOT NULL,
    source_dataset_uri         VARCHAR(256) REFERENCES meta_physical_dataset(dataset_uri),
    output_grain               JSONB NOT NULL,
    dedup_strategy_json        JSONB,                          -- 显式 ROW_NUMBER 去重策略
    clean_filter_json          JSONB,                          -- 结构化清洗过滤 AST
    agg_expression_json        JSONB NOT NULL,                 -- 结构化 base_aggs / post_agg_exprs AST
    missing_row_default        NUMERIC(24,6),                  -- Stage 4 骨架 LEFT JOIN 缺失行显式缺省分
    weight_config              JSONB,
    join_alignment_rule        VARCHAR(32) DEFAULT 'PRE_AGG_FULL_OUTER_ON_GRAIN' NOT NULL CHECK (
                                   join_alignment_rule IN ('PRE_AGG_FULL_OUTER_ON_GRAIN', 'SKELETON_LEFT_JOIN_ON_GRAIN', 'SCD2_HALF_OPEN_JOIN')
                               ),
    materialized_dataset_uri   VARCHAR(256) REFERENCES meta_physical_dataset(dataset_uri),
    materialized_spec_hash     CHAR(64),                       -- 物化表对应的规范指纹，不匹配则自动 prune_fallback
    schedule_cron              VARCHAR(64),
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_metric_dag_uri ON metric_dag_node(metric_uri, stage_order);

-- 4.3 Gate 4 分层统计基线表 (修复 P1-8: 按 metric × grain × filter × window × seasonality 建键，防下钻误报 4σ)
CREATE TABLE meta_metric_sanity_baseline (
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    metric_uri                 VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri) ON DELETE CASCADE,
    grain_sig                  VARCHAR(128) NOT NULL,
    filter_sig                 CHAR(64) NOT NULL,
    window_type                VARCHAR(32) NOT NULL,           -- 'DAY' | 'WEEK' | 'MONTH' | 'MTD'
    seasonality_bucket         VARCHAR(32) NOT NULL,           -- 'DOW_1'..'DOW_7' | 'DOM_END' | 'PROMO' | 'ALL'
    history_point_count        INT DEFAULT 0 NOT NULL CHECK (history_point_count >= 0),
    mean_val                   NUMERIC(24,6),
    stddev_val                 NUMERIC(24,6) CHECK (stddev_val IS NULL OR stddev_val >= 0),
    p01_val                    NUMERIC(24,6),
    p99_val                    NUMERIC(24,6),
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    PRIMARY KEY (tenant_id, metric_uri, grain_sig, filter_sig, window_type, seasonality_bucket)
);

-- 4.4 跨部门口径对账桥接表 (强制对齐时间轴与残差上限校验)
CREATE TABLE metric_reconciliation_bridge (
    bridge_id                  VARCHAR(128) PRIMARY KEY CHECK (bridge_id LIKE 'bridge://%'),
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    metric_concept_name        VARCHAR(128) NOT NULL,
    left_metric_uri            VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    right_metric_uri           VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    time_axis_alignment_rule   JSONB NOT NULL,
    bridge_equation_json       JSONB NOT NULL,
    diff_component_uris        JSONB NOT NULL,
    max_residual_ratio         NUMERIC(6,5) DEFAULT 0.00100 NOT NULL CHECK (max_residual_ratio > 0 AND max_residual_ratio <= 0.05),
    explanation_template       TEXT NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- ============================================================================
-- 模块五：Host FSM 按天分区审计日志 (唯一状态真源) 与受控专家快审工单 (2 表)
-- 修复 P1-5 / P2-2: 按天分区防 TOAST 风暴；大载荷外置加密对象存储；补全终态、心跳、幂等键与取消句柄
-- ============================================================================

-- 5.1 问数会话与 Host FSM 强类型黑板按天分区审计表
CREATE TABLE harness_query_execution (
    trace_id                   VARCHAR(64) NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    idempotency_key            CHAR(64),
    session_id                 VARCHAR(64) NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    active_domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    rls_scope_hash             CHAR(64) NOT NULL,
    sensitivity_clearance      INT NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    raw_user_query             TEXT NOT NULL,

    -- 紧凑结构化五步契约摘要 (重型计划与大结果外置加密对象存储，杜绝单行超大 JSONB 引发 Autovacuum 风暴)
    step1_normalized_json      JSONB,
    step2_intent_slots_json    JSONB,
    step3_grounding_summary    JSONB,
    step4_disambiguation_state VARCHAR(36) CHECK (
                                   step4_disambiguation_state IS NULL OR step4_disambiguation_state IN (
                                       'AUTO_LOCKED', 'REQUIRE_USER_CLARIFICATION', 'GUIDED_SKILL_HANDOFF',
                                       'OUT_OF_SCOPE_GUIDED', 'HARD_REJECT_GRAIN_MISMATCH', 'HARD_REJECT_PERMISSION'
                                   )
                               ),
    step5_canonical_dsl        JSONB,
    canonical_ast_hash         CHAR(64),
    safe_result_key            CHAR(64),                       -- 三键合一安全缓存与 SingleFlight 指纹
    metric_spec_hash           CHAR(64),
    data_watermark             VARCHAR(64),

    -- 编译、CBO 车道与物理取消句柄 (大执行计划/大结果集落加密对象存储 URI)
    compiled_plan_object_uri   VARCHAR(512),
    spill_object_uri           VARCHAR(512),
    estimated_scan_rows        BIGINT,
    estimated_cost_score       NUMERIC(18,2),
    routed_lane                VARCHAR(24) CHECK (
                                   routed_lane IS NULL OR routed_lane IN (
                                       'L0_CACHE_KV', 'L1_FAST_OLAP', 'L2_HEAVY_FEDERATED', 'L2_RCA_SKILL', 'L3_ASYNC_BATCH'
                                   )
                               ),
    target_engines             JSONB DEFAULT '[]'::jsonb NOT NULL,
    engine_query_ids_json      JSONB DEFAULT '[]'::jsonb NOT NULL, -- 透传底层 query_id 用于物理 KILL QUERY

    -- 四道确定性校验栅栏结果 (Gate 1~4) + 显式降级清单
    gate1_dsl_schema_pass      BOOLEAN,
    gate2_static_algebra_pass  BOOLEAN,
    gate3_backtrans_score      NUMERIC(5,4) CHECK (gate3_backtrans_score IS NULL OR (gate3_backtrans_score >= 0 AND gate3_backtrans_score <= 1)),
    gate4_sanity_guard_pass    BOOLEAN,
    degradations_json          JSONB DEFAULT '[]'::jsonb NOT NULL,

    -- 完整终态、心跳、重试与白盒凭证
    fsm_final_state            VARCHAR(32) NOT NULL CHECK (
                                   fsm_final_state IN (
                                       'RUNNING', 'DELIVERED_CERTIFIED', 'DELIVERED_EXPLORATORY', 'DELIVERED_PARTIAL',
                                       'CLARIFYING', 'L3_ASYNC_OFFERED', 'SAFE_ABSTENTION_TICKET',
                                       'FAILED', 'TIMEOUT', 'CANCELLED'
                                   )
                               ),
    attempt_no                 INT DEFAULT 1 NOT NULL CHECK (attempt_no >= 1),
    heartbeat_at               TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    execution_latency_ms       INT CHECK (execution_latency_ms IS NULL OR execution_latency_ms >= 0),
    lineage_receipt_json       JSONB,
    finished_at                TIMESTAMPTZ,
    PRIMARY KEY (trace_id, created_at),
    -- 仅允许 RUNNING 或 Step 1~3 早期中止态 (FAILED/TIMEOUT/CANCELLED) 的 step4 状态为空
    CHECK (fsm_final_state IN ('RUNNING', 'FAILED', 'TIMEOUT', 'CANCELLED') OR step4_disambiguation_state IS NOT NULL)
) PARTITION BY RANGE (created_at);

-- 默认兜底分区（生产按天通过 pg_partman 预建与滚动 DETACH 归档至对象存储）
CREATE TABLE harness_query_execution_default PARTITION OF harness_query_execution DEFAULT;

CREATE INDEX idx_harness_ast_hash ON harness_query_execution(tenant_id, canonical_ast_hash, created_at DESC);
CREATE INDEX idx_harness_idempotency ON harness_query_execution(tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX idx_harness_user_state ON harness_query_execution(tenant_id, user_id, fsm_final_state, created_at DESC);
CREATE INDEX idx_harness_session ON harness_query_execution(tenant_id, session_id, created_at DESC);
CREATE INDEX idx_harness_watchdog_stuck ON harness_query_execution(fsm_final_state, heartbeat_at) WHERE fsm_final_state = 'RUNNING';

-- 5.2 未知边界弃权与专家快审工单表 (24h 去重限流 + DRAFT->Golden 回归->四眼复核->回滚句柄)
-- 注: 对按天分区的 harness_query_execution 采用带索引逻辑引用 (trace_id, trace_created_at)，避免阻塞历史分区 DETACH 归档
CREATE TABLE gov_abstention_expert_ticket (
    ticket_id                  VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    trace_id                   VARCHAR(64) NOT NULL,
    trace_created_at           TIMESTAMPTZ NOT NULL,
    dedup_fingerprint          CHAR(64) NOT NULL,              -- 24h 内同类未知问题合并去重防打爆值班队列
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    abstention_reason          VARCHAR(64) NOT NULL CHECK (
                                   abstention_reason IN (
                                       'UNREGISTERED_METRIC', 'CROSS_DOMAIN_GRAIN_CONFLICT',
                                       'BACKTRANS_LOW_CONFIDENCE', 'SANITY_ZSCORE_ANOMALY', 'DATA_NOT_READY'
                                   )
                               ),
    draft_metric_yaml          TEXT NOT NULL,
    verified_partial_data      JSONB,
    assigned_expert_id         VARCHAR(64) REFERENCES sys_user_context(user_id),
    reviewer_id                VARCHAR(64) REFERENCES sys_user_context(user_id),
    approver_id                VARCHAR(64) REFERENCES sys_user_context(user_id),
    regression_passed          BOOLEAN DEFAULT FALSE NOT NULL,
    resolution_action          VARCHAR(32) CHECK (
                                   resolution_action IS NULL OR resolution_action IN (
                                       'DRAFT_PR_OPENED', 'APPROVED_AND_PUBLISHED', 'DATA_QUALITY_INCIDENT', 'REJECTED'
                                   )
                               ),
    new_registered_uri         VARCHAR(128) REFERENCES metric_definition(metric_uri),
    rollback_target_uri        VARCHAR(128) REFERENCES metric_definition(metric_uri),
    sla_first_response_at      TIMESTAMPTZ,                    -- 15 分钟 SLA 仅承诺首次响应
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    resolved_at                TIMESTAMPTZ,
    CHECK (approver_id IS NULL OR (approver_id <> reviewer_id AND (assigned_expert_id IS NULL OR approver_id <> assigned_expert_id))),
    CHECK (resolution_action <> 'APPROVED_AND_PUBLISHED' OR (regression_passed = TRUE AND reviewer_id IS NOT NULL AND approver_id IS NOT NULL))
);
CREATE INDEX idx_abstention_dedup ON gov_abstention_expert_ticket(tenant_id, dedup_fingerprint, created_at DESC);
CREATE INDEX idx_abstention_queue ON gov_abstention_expert_ticket(tenant_id, assigned_expert_id, resolved_at);

-- ============================================================================
-- 模块六：受控人工审批版资产提案与草案态知识蒸馏表 (2 表)
-- 修复 P0-12 / P1-4: 严禁无人审批自动建 MV/改生产调度；严禁蒸馏自动进 TIER_A
-- ============================================================================

-- 6.1 高频子图收益评估与人工审批物化提案表 (含 MV 配额、RLS 列保留、存储监控与 30 天零命中 GC)
CREATE TABLE gov_asset_promotion_pipeline (
    promotion_id               VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    sub_dag_pattern_hash       CHAR(64) NOT NULL,
    pattern_semantic_desc      TEXT NOT NULL,
    source_metrics             JSONB NOT NULL,
    rollup_grain_dims          JSONB NOT NULL,
    rls_columns_preserved      BOOLEAN NOT NULL CHECK (rls_columns_preserved = TRUE), -- 强制保留底表 RLS 列
    query_freq_7d              INT DEFAULT 1 NOT NULL CHECK (query_freq_7d >= 0),
    distinct_user_hll_sketch   BYTEA,                          -- HLL 草图支持滑动窗口去重用户计数
    avg_scan_rows              BIGINT NOT NULL CHECK (avg_scan_rows >= 0),
    avg_latency_ms             INT NOT NULL CHECK (avg_latency_ms >= 0),
    mps_roi_score              NUMERIC(12,4) NOT NULL,

    -- 受控治理审批与生命周期字段 (v1-v2 仅产 PR 提案，严禁自动 DDL/自动改生产调度)
    promotion_stage            VARCHAR(32) NOT NULL CHECK (
                                   promotion_stage IN ('STAGE1_PROPOSAL', 'STAGE2_MANAGED_MV', 'STAGE3_SCHEDULED_DWS_TABLE')
                               ),
    approval_status            VARCHAR(32) DEFAULT 'PROPOSED_PENDING_APPROVAL' NOT NULL CHECK (
                                   approval_status IN ('PROPOSED_PENDING_APPROVAL', 'APPROVED_READY_TO_DEPLOY', 'DEPLOYED', 'GC_RECLAIMED', 'REJECTED')
                               ),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    approved_by                VARCHAR(64) REFERENCES sys_user_context(user_id),
    pr_url                     VARCHAR(512),
    target_engine_id           VARCHAR(64) REFERENCES meta_storage_compute_engine(engine_id),
    mv_quota_checked           BOOLEAN DEFAULT FALSE NOT NULL, -- 核验单底表 MV <= 10 且非 MySQL JDBC 源
    generated_ddl_sql          TEXT,
    scheduler_type             VARCHAR(32) CHECK (scheduler_type IS NULL OR scheduler_type IN ('DORIS_INTERNAL_SCHEDULER', 'DOLPHINSCHEDULER', 'AIRFLOW', 'PG_CRON_LOCAL')),
    scheduler_dag_id           VARCHAR(128),
    schedule_cron              VARCHAR(64),
    storage_bytes              BIGINT DEFAULT 0 NOT NULL CHECK (storage_bytes >= 0),
    ttl_days                   INT DEFAULT 30 NOT NULL CHECK (ttl_days >= 7),
    last_hit_at                TIMESTAMPTZ,                    -- 连续 30 天零命中自动触发 GC 回收
    backfill_dqc_passed        BOOLEAN DEFAULT FALSE NOT NULL,
    hot_swapped_in_router      BOOLEAN DEFAULT FALSE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    promoted_at                TIMESTAMPTZ,
    UNIQUE (tenant_id, sub_dag_pattern_hash),
    CHECK (approved_by IS NULL OR approved_by <> owner_user_id),
    CHECK (approval_status <> 'DEPLOYED' OR (approved_by IS NOT NULL AND mv_quota_checked = TRUE AND backfill_dqc_passed = TRUE)),
    CHECK (hot_swapped_in_router = FALSE OR approval_status = 'DEPLOYED')
);
CREATE INDEX idx_asset_promo_gc ON gov_asset_promotion_pipeline(tenant_id, approval_status, last_hit_at);

-- 6.2 存量代码/BI/文档逆向知识蒸馏候选表 (Phase 3+ 指标 >100 后启用；永远只产 DRAFT 候选，彻底废除 AUTO_PROMOTED_TIER_A)
CREATE TABLE gov_knowledge_distillation_job (
    job_id                     VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    source_type                VARCHAR(32) NOT NULL CHECK (source_type IN ('SPARK_HIVE_ETL_GIT', 'DBT_MANIFEST', 'BI_DASHBOARD_SQL', 'LARK_WIKI_DOC')),
    source_uri                 VARCHAR(512) NOT NULL,
    extracted_ast_hash         CHAR(64),
    extracted_metric_name      VARCHAR(128),
    inferred_domain_id         VARCHAR(64) REFERENCES sys_domain_namespace(domain_id),
    lineage_upstream_tables    JSONB DEFAULT '[]'::jsonb NOT NULL,
    -- 修复 P0-12: 高频 WHERE 仅作候选建议，严禁自动写入表级 mandatory_filter
    suggested_filters_json     JSONB DEFAULT '[]'::jsonb NOT NULL,
    conflict_with_uri          VARCHAR(128) REFERENCES metric_definition(metric_uri),
    distill_confidence         NUMERIC(5,4) NOT NULL CHECK (distill_confidence >= 0 AND distill_confidence <= 1),
    review_status              VARCHAR(32) DEFAULT 'PENDING_OWNER_CONFIRM' NOT NULL CHECK (
                                   review_status IN ('PENDING_OWNER_CONFIRM', 'OWNER_APPROVED_DRAFT', 'REJECTED_STALE')
                               ),
    owner_reviewer_id          VARCHAR(64) REFERENCES sys_user_context(user_id),
    reviewed_at                TIMESTAMPTZ,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_distill_review ON gov_knowledge_distillation_job(tenant_id, review_status, created_at DESC);
