-- ============================================================================
-- Data_Bot v3.0 可插拔增强环增量控制面 DDL + 分析库每日同步结果表 DDL
-- 目标引擎: Part 1 PostgreSQL 18 (data_agent_meta, 13 张增量表); Part 2 Apache Doris 4.1.5 / ClickHouse（Phase 3+ 参考）
-- 依据: ADR-0003 (Sec 1~6 & 10.5) + ADR-0002 (P0-3/5/12/13, P1-5/10)
-- PG 18 分区一致性设计:
--   1. mem_prewarm_task_log (按确定性 task_date 分区) 与 sched_kpi_snapshot_d (按 biz_date 分区) 均将分区键纳入 PK/UNIQUE
--   2. 引用按天分区表 harness_query_execution 的 trace_id 字段采用带索引逻辑引用 (trace_id, trace_created_at)，
--      确保历史审计分区 ROLLING DETACH 归档永不被长生命周期纠偏/反馈记录阻塞
-- ============================================================================

SET search_path TO data_agent_meta, public;

-- ============================================================================
-- Part 1: 7 大可插拔增强插件控制面增量表 (13 表)
-- ============================================================================

-- A1. [P1 Memory] 结构化用户记忆条目表 (按 tenant + user + rls_scope_hash + clearance 严格四维隔离)
CREATE TABLE mem_user_profile_item (
    item_id                    VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id) ON DELETE CASCADE,
    rls_scope_hash             CHAR(64) NOT NULL,
    sensitivity_clearance      INT NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    memory_kind                VARCHAR(32) NOT NULL CHECK (
                                   memory_kind IN ('METRIC_ENTITY_AFFINITY', 'DEFAULT_PREFERENCE', 'HIGH_FREQ_WATCH_TEMPLATE')
                               ),
    item_key                   VARCHAR(256) NOT NULL,
    payload_json               JSONB NOT NULL,
    decayed_score              NUMERIC(10,4) DEFAULT 1.0000 NOT NULL CHECK (decayed_score >= 0),
    hit_count_14d              INT DEFAULT 1 NOT NULL CHECK (hit_count_14d >= 0),
    is_pinned                  BOOLEAN DEFAULT FALSE NOT NULL,
    is_active                  BOOLEAN DEFAULT TRUE NOT NULL,
    last_hit_at                TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    UNIQUE (tenant_id, user_id, rls_scope_hash, memory_kind, item_key)
);
CREATE INDEX idx_mem_profile_lookup
    ON mem_user_profile_item(tenant_id, user_id, rls_scope_hash, is_active, decayed_score DESC);

-- A2. [P1 Memory] 异步语义缓存预热任务日志表 (按确定性 task_date 按月分区，保证重试幂等键真实生效)
CREATE TABLE mem_prewarm_task_log (
    task_id                    VARCHAR(64) NOT NULL,
    task_date                  DATE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    idempotency_key            CHAR(64) NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    rls_scope_hash             CHAR(64) NOT NULL,
    sensitivity_clearance      INT NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    template_item_id           VARCHAR(64) NOT NULL REFERENCES mem_user_profile_item(item_id) ON DELETE CASCADE,
    metric_spec_hash           CHAR(64) NOT NULL,
    data_watermark             VARCHAR(64) NOT NULL,
    safe_cache_key             CHAR(64) NOT NULL,
    task_status                VARCHAR(24) NOT NULL CHECK (
                                   task_status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'SKIPPED_BACKPRESSURE', 'FAILED', 'TIMEOUT', 'CANCELLED')
                               ),
    attempt_no                 INT DEFAULT 1 NOT NULL CHECK (attempt_no >= 1),
    heartbeat_at               TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    latency_ms                 INT CHECK (latency_ms IS NULL OR latency_ms >= 0),
    error_code                 VARCHAR(64),
    finished_at                TIMESTAMPTZ,
    PRIMARY KEY (task_id, task_date),
    UNIQUE (idempotency_key, task_date)
) PARTITION BY RANGE (task_date);

CREATE TABLE mem_prewarm_task_log_default PARTITION OF mem_prewarm_task_log DEFAULT;
CREATE INDEX idx_mem_prewarm_watchdog ON mem_prewarm_task_log(task_status, heartbeat_at);

-- B1. [P2 Guided Skills] 数据团队认证分析技能注册表 (仅声明参数化 DSL 剧本 + 白名单归因算子，严禁裸 SQL)
CREATE TABLE skill_definition (
    skill_uri                  VARCHAR(128) PRIMARY KEY CHECK (skill_uri ~ '^skill://[a-z0-9_]+/[a-z0-9_]+@v[1-9][0-9]*$'),
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    skill_code                 VARCHAR(64) NOT NULL,
    skill_cn_name              VARCHAR(128) NOT NULL,
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    min_clearance              INT DEFAULT 1 NOT NULL CHECK (min_clearance BETWEEN 1 AND 4),
    certification_tier         VARCHAR(24) NOT NULL CHECK (certification_tier IN ('TIER_A_CERTIFIED', 'DRAFT', 'DEPRECATED')),
    trigger_profile_json       JSONB NOT NULL,
    slot_schema_json           JSONB NOT NULL,
    playbook_dag_json          JSONB NOT NULL,
    attribution_config_json    JSONB NOT NULL,
    spec_hash                  CHAR(64) NOT NULL,
    max_subqueries             INT DEFAULT 12 NOT NULL CHECK (max_subqueries BETWEEN 1 AND 12),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    is_active                  BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    UNIQUE (tenant_id, domain_id, skill_code, spec_hash)
);

-- B2. [P2 Guided Skills] 技能引导会话与多步有界执行状态表
CREATE TABLE skill_execution_session (
    skill_session_id           VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    chat_session_id            VARCHAR(64) NOT NULL,
    root_trace_id              VARCHAR(64),
    root_trace_created_at      TIMESTAMPTZ,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    rls_scope_hash             CHAR(64) NOT NULL,
    skill_uri                  VARCHAR(128) NOT NULL REFERENCES skill_definition(skill_uri),
    skill_spec_hash            CHAR(64) NOT NULL,
    fsm_state                  VARCHAR(32) NOT NULL CHECK (
                                   fsm_state IN (
                                       'GUIDED_SLOT_FILLING', 'PLAYBOOK_EXECUTING', 'SANDBOX_ATTRIBUTING',
                                       'DELIVERED', 'PARTIAL_DELIVERED', 'ABSTAINED', 'FAILED', 'TIMEOUT', 'CANCELLED'
                                   )
                               ),
    filled_slots_json          JSONB DEFAULT '{}'::jsonb NOT NULL,
    sub_trace_ids_json         JSONB DEFAULT '[]'::jsonb NOT NULL,
    attribution_result_json    JSONB,
    heartbeat_at               TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_skill_sess_user ON skill_execution_session(tenant_id, user_id, fsm_state, updated_at DESC);
CREATE INDEX idx_skill_sess_trace ON skill_execution_session(root_trace_id) WHERE root_trace_id IS NOT NULL;

-- C1. [P4 KPI Launchpad] 可配置高频 KPI 卡片定义表 (仅限 TIER_A 指标且经 Gate 1/2 校验)
CREATE TABLE ux_kpi_card_config (
    card_id                    VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    card_title                 VARCHAR(128) NOT NULL,
    card_scope                 VARCHAR(16) NOT NULL CHECK (card_scope IN ('PERSONAL', 'TEAM', 'DOMAIN')),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    primary_metric_uri         VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    canonical_dsl_json         JSONB NOT NULL,
    dsl_hash                   CHAR(64) NOT NULL,
    refresh_cron               VARCHAR(64) DEFAULT '30 7 * * *' NOT NULL,
    viz_hint_json              JSONB DEFAULT '{}'::jsonb NOT NULL,
    display_order              INT DEFAULT 100 NOT NULL,
    is_enabled                 BOOLEAN DEFAULT TRUE NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_kpi_card_scope ON ux_kpi_card_config(tenant_id, domain_id, card_scope, is_enabled, display_order);

-- C2. [P4 KPI Launchpad] KPI 卡片 RLS-Safe 预计算快照表 (P95 < 100ms, 0 LLM)
CREATE TABLE ux_kpi_card_snapshot (
    snapshot_id                VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    card_id                    VARCHAR(64) NOT NULL REFERENCES ux_kpi_card_config(card_id) ON DELETE CASCADE,
    rls_scope_hash             CHAR(64) NOT NULL,
    sensitivity_clearance      INT NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    metric_spec_hash           CHAR(64) NOT NULL,
    data_watermark             VARCHAR(64) NOT NULL,
    dqc_status                 VARCHAR(16) NOT NULL CHECK (dqc_status IN ('PASSED', 'NOT_READY', 'FAILED')),
    payload_json               JSONB NOT NULL,
    lineage_receipt_json       JSONB NOT NULL,
    computed_at                TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    expires_at                 TIMESTAMPTZ NOT NULL,
    UNIQUE (tenant_id, card_id, rls_scope_hash, sensitivity_clearance, metric_spec_hash, data_watermark)
);
CREATE INDEX idx_kpi_card_snap_fast
    ON ux_kpi_card_snapshot(card_id, rls_scope_hash, sensitivity_clearance, computed_at DESC);

-- C3. [P5 Proactive Insights] 低频高价值主动洞察表 (强制历史点>=30 & 必带白名单确定性归因)
CREATE TABLE ux_proactive_insight (
    insight_id                 VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    rls_scope_hash             CHAR(64) NOT NULL,
    min_clearance              INT NOT NULL CHECK (min_clearance BETWEEN 1 AND 4),
    insight_type               VARCHAR(32) NOT NULL CHECK (
                                   insight_type IN ('ANOMALY_WITH_RCA', 'EMERGING_TEAM_HOTSPOT', 'MIX_SHIFT_DRIFT')
                               ),
    dedup_root_hash            CHAR(64) NOT NULL,
    primary_metric_uri         VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    biz_date                   DATE NOT NULL,
    history_point_count        INT NOT NULL CHECK (history_point_count >= 30),
    p_value                    NUMERIC(10,8) NOT NULL CHECK (p_value >= 0 AND p_value <= 1),
    insight_score              NUMERIC(8,4) NOT NULL CHECK (insight_score >= 0),
    title                      VARCHAR(256) NOT NULL,
    summary_markdown           TEXT NOT NULL,
    attribution_json           JSONB NOT NULL,
    drill_down_dsl_json        JSONB NOT NULL,
    lineage_receipt_json       JSONB NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_insight_dedup ON ux_proactive_insight(tenant_id, dedup_root_hash, created_at DESC);
CREATE INDEX idx_insight_scope ON ux_proactive_insight(tenant_id, domain_id, rls_scope_hash, min_clearance, created_at DESC);

-- C4. [P5 Proactive Insights] 洞察触达与反疲劳频控记录表
CREATE TABLE ux_insight_user_delivery (
    delivery_id                VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    insight_id                 VARCHAR(64) NOT NULL REFERENCES ux_proactive_insight(insight_id) ON DELETE CASCADE,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    channel                    VARCHAR(16) NOT NULL CHECK (channel IN ('WEB_FEED', 'FEISHU', 'WECOM')),
    delivery_status            VARCHAR(24) NOT NULL CHECK (
                                   delivery_status IN ('DELIVERED', 'SUPPRESSED_FATIGUE', 'SUPPRESSED_MUTED', 'FAILED')
                               ),
    user_feedback              VARCHAR(24) CHECK (user_feedback IS NULL OR user_feedback IN ('USEFUL', 'DISMISS', 'MUTE_PATTERN')),
    delivered_at               TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    feedback_at                TIMESTAMPTZ,
    UNIQUE (insight_id, user_id, channel)
);
CREATE INDEX idx_insight_fatigue_check ON ux_insight_user_delivery(user_id, delivery_status, delivered_at DESC);

-- C5. [Core UX / Watchdog] 用户问数点赞/点踩反馈表 (彻底补齐 Watchdog 100% 点踩抽检闭环)
CREATE TABLE ux_query_feedback (
    feedback_id                VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    trace_id                   VARCHAR(64) NOT NULL,
    trace_created_at           TIMESTAMPTZ NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    rating                     SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
    reason_code                VARCHAR(32) CHECK (
                                   reason_code IS NULL OR reason_code IN (
                                       'WRONG_TIME', 'WRONG_DEPT_METRIC', 'MISSING_FILTER', 'WRONG_NUMBER', 'HARD_TO_UNDERSTAND'
                                   )
                               ),
    comment                    TEXT,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    UNIQUE (tenant_id, trace_id, user_id)
);
CREATE INDEX idx_ux_feedback_watchdog ON ux_query_feedback(tenant_id, rating, created_at DESC);

-- D1. [P6 Scheduler] 每日/每周固定 KPI 同步订阅表
CREATE TABLE sched_kpi_subscription (
    subscription_id            VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    sub_name                   VARCHAR(128) NOT NULL,
    sub_scope                  VARCHAR(16) NOT NULL CHECK (sub_scope IN ('PERSONAL', 'TEAM')),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    domain_id                  VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    subscribed_dsls_json       JSONB NOT NULL,
    schedule_cron              VARCHAR(64) NOT NULL,
    attribution_enabled        BOOLEAN DEFAULT TRUE NOT NULL,
    attribution_top_k          INT DEFAULT 5 NOT NULL CHECK (attribution_top_k BETWEEN 1 AND 20),
    notify_channels_json       JSONB DEFAULT '["WEB"]'::jsonb NOT NULL,
    status                     VARCHAR(32) DEFAULT 'ACTIVE' NOT NULL CHECK (
                                   status IN ('ACTIVE', 'PAUSED', 'SUSPENDED_AUTH_REVOKED')
                               ),
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_sched_sub_owner ON sched_kpi_subscription(tenant_id, owner_user_id, status);

-- D2. [P6 Scheduler] 每日 KPI 同步快照与对齐归因表 (按 biz_date 按月分区，读取期强制核验实时 rls_scope_hash)
CREATE TABLE sched_kpi_snapshot_d (
    snapshot_row_id            VARCHAR(64) NOT NULL,
    biz_date                   DATE NOT NULL,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    idempotency_key            CHAR(64) NOT NULL,
    subscription_id            VARCHAR(64) NOT NULL REFERENCES sched_kpi_subscription(subscription_id) ON DELETE CASCADE,
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    rls_scope_hash             CHAR(64) NOT NULL,
    sensitivity_clearance      INT NOT NULL CHECK (sensitivity_clearance BETWEEN 1 AND 4),
    metric_uri                 VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    metric_spec_hash           CHAR(64) NOT NULL,
    data_watermark             VARCHAR(64) NOT NULL,
    dqc_status                 VARCHAR(16) NOT NULL CHECK (dqc_status IN ('PASSED', 'NOT_READY', 'FAILED')),
    run_status                 VARCHAR(24) NOT NULL CHECK (
                                   run_status IN ('SUCCEEDED', 'PARTIAL_NOT_READY', 'FAILED', 'TIMEOUT', 'CANCELLED')
                               ),
    metric_value               NUMERIC(24,6),                  -- NOT_READY 严禁填 0，必为 NULL
    comparisons_json           JSONB DEFAULT '{}'::jsonb NOT NULL,
    aligned_attribution_json   JSONB,
    lineage_receipt_json       JSONB NOT NULL,
    attempt_no                 INT DEFAULT 1 NOT NULL CHECK (attempt_no >= 1),
    heartbeat_at               TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    computed_at                TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    PRIMARY KEY (snapshot_row_id, biz_date),
    UNIQUE (idempotency_key, biz_date),
    -- 自然幂等 Upsert 唯一键 (与 Doris ads_user_kpi_snapshot_d UNIQUE KEY 100% 同构，确保重跑回填覆盖而非写重)
    UNIQUE (tenant_id, subscription_id, biz_date, rls_scope_hash, sensitivity_clearance, metric_uri),
    CHECK (run_status <> 'SUCCEEDED' OR dqc_status = 'PASSED'),
    CHECK (dqc_status <> 'NOT_READY' OR metric_value IS NULL),
    CHECK (run_status <> 'PARTIAL_NOT_READY' OR metric_value IS NULL)
) PARTITION BY RANGE (biz_date);

CREATE TABLE sched_kpi_snapshot_d_default PARTITION OF sched_kpi_snapshot_d DEFAULT;
CREATE INDEX idx_sched_snap_query
    ON sched_kpi_snapshot_d(tenant_id, subscription_id, biz_date DESC, rls_scope_hash, sensitivity_clearance);

-- E1. [P7 Correction Gov] 版本化步级纠偏规则表 (PERSONAL 即刻隔离生效 / TEAM & GLOBAL 四眼严审生效)
CREATE TABLE gov_correction_rule (
    rule_id                    VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    rule_group_id              VARCHAR(64) NOT NULL,
    rule_version               INT DEFAULT 1 NOT NULL CHECK (rule_version >= 1),
    previous_rule_id           VARCHAR(64) REFERENCES gov_correction_rule(rule_id),
    source_trace_id            VARCHAR(64) NOT NULL,
    source_trace_created_at    TIMESTAMPTZ NOT NULL,
    source_step_id             VARCHAR(64) NOT NULL,
    scope                      VARCHAR(16) NOT NULL CHECK (scope IN ('PERSONAL', 'TEAM', 'GLOBAL')),
    owner_user_id              VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    rls_scope_hash             CHAR(64),
    target_domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    correction_type            VARCHAR(32) NOT NULL CHECK (
                                   correction_type IN (
                                       'SYNONYM_MAPPING', 'METRIC_DISAMBIGUATION',
                                       'FILTER_BINDING_FIX', 'SEGMENT_OR_DIM_FIX', 'TEMPORAL_POLICY_PREF'
                                   )
                               ),
    trigger_phrase             VARCHAR(256) NOT NULL,
    structured_patch_ast       JSONB NOT NULL,                 -- 封闭结构化 JSONB 补丁，零 SQL 字符串插值
    safety_verified            BOOLEAN NOT NULL CHECK (safety_verified = TRUE),
    rule_status                VARCHAR(24) NOT NULL CHECK (
                                   rule_status IN ('ACTIVE', 'DISABLED', 'PENDING_APPROVAL', 'SUPERSEDED', 'ROLLED_BACK')
                               ),
    rationale                  TEXT NOT NULL,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CHECK (scope <> 'PERSONAL' OR rls_scope_hash IS NOT NULL),
    UNIQUE (tenant_id, rule_group_id, rule_version)
);
CREATE INDEX idx_corr_personal_active
    ON gov_correction_rule(tenant_id, owner_user_id, rls_scope_hash, rule_status)
    WHERE scope = 'PERSONAL';
CREATE INDEX idx_corr_global_active
    ON gov_correction_rule(tenant_id, target_domain_id, scope, rule_status)
    WHERE scope IN ('TEAM', 'GLOBAL');

-- E2. [P7 Correction Gov] 团队/全局记忆晋升四阶审批流表 (强制四眼原则 + Golden 回归 + Shadow Diff + 一键回滚)
CREATE TABLE gov_correction_approval_flow (
    approval_id                VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    idempotency_key            CHAR(64) UNIQUE NOT NULL,
    source_personal_rule_id    VARCHAR(64) NOT NULL REFERENCES gov_correction_rule(rule_id),
    candidate_rule_id          VARCHAR(64) REFERENCES gov_correction_rule(rule_id),
    published_rule_id          VARCHAR(64) REFERENCES gov_correction_rule(rule_id),
    rollback_target_rule_id    VARCHAR(64) REFERENCES gov_correction_rule(rule_id),
    target_scope               VARCHAR(16) NOT NULL CHECK (target_scope IN ('TEAM', 'GLOBAL')),
    target_domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    approval_state             VARCHAR(24) NOT NULL CHECK (
                                   approval_state IN (
                                       'NOMINATED', 'OWNER_REVIEW', 'AUTOMATED_GATES', 'GATE_FAILED',
                                       'STEWARD_SIGNOFF', 'PUBLISHED', 'REJECTED', 'ROLLED_BACK'
                                   )
                               ),
    submitter_id               VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    reviewer_id                VARCHAR(64) REFERENCES sys_user_context(user_id),
    approver_id                VARCHAR(64) REFERENCES sys_user_context(user_id),
    regression_run_id          VARCHAR(64),
    golden_pass_rate           NUMERIC(5,4) CHECK (golden_pass_rate IS NULL OR (golden_pass_rate >= 0 AND golden_pass_rate <= 1)),
    shadow_diff_summary        JSONB,
    gates_passed               BOOLEAN DEFAULT FALSE NOT NULL,
    review_comment             TEXT,
    signoff_comment            TEXT,
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    reviewed_at                TIMESTAMPTZ,
    published_at               TIMESTAMPTZ,
    rolled_back_at             TIMESTAMPTZ,
    CHECK (approver_id IS NULL OR approver_id <> submitter_id),
    CHECK (approval_state <> 'PUBLISHED' OR (gates_passed = TRUE AND approver_id IS NOT NULL AND published_rule_id IS NOT NULL))
);
CREATE INDEX idx_gov_approval_queue
    ON gov_correction_approval_flow(tenant_id, target_domain_id, approval_state, created_at DESC);

-- E3. [P7 Correction Gov] 纠偏安全审计日志 (拒绝/接受/提名/发布/回滚全链路可追溯)
CREATE TABLE IF NOT EXISTS gov_correction_audit_log (
    audit_id                   VARCHAR(64) PRIMARY KEY,
    tenant_id                  VARCHAR(64) DEFAULT 'default' NOT NULL,
    user_id                    VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    trace_id                   VARCHAR(64) NOT NULL,
    step_id                    VARCHAR(64) NOT NULL,
    decision                   VARCHAR(24) NOT NULL CHECK (
                                   decision IN ('REJECTED_SAFETY', 'ACCEPTED_PERSONAL', 'NOMINATED', 'PUBLISHED', 'ROLLED_BACK')
                               ),
    violation_code             VARCHAR(64),
    patch_json                 JSONB NOT NULL,
    rationale                  TEXT NOT NULL DEFAULT '',
    created_at                 TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_corr_audit_user
    ON gov_correction_audit_log(tenant_id, user_id, created_at DESC);

-- ============================================================================
-- Part 2: 分析库每日定时同步专用结果表 DDL (Apache Doris 4.1.5 生产 & ClickHouse Phase 3+ 参考；v1 不执行 ClickHouse 分支)
-- ============================================================================
/*
-- [生产环境: Apache Doris 4.1.5 Unique Key Merge-on-Write]
CREATE TABLE IF NOT EXISTS ads.ads_user_kpi_snapshot_d (
    biz_date               DATE          NOT NULL COMMENT '统计业务日期',
    tenant_id              VARCHAR(64)   NOT NULL COMMENT '租户 ID',
    subscription_id        VARCHAR(64)   NOT NULL COMMENT '订阅 ID',
    rls_scope_hash         CHAR(64)      NOT NULL COMMENT '权限域指纹 (防跨权查询)',
    sensitivity_clearance  TINYINT       NOT NULL COMMENT '密级许可 1~4',
    metric_uri             VARCHAR(128)  NOT NULL COMMENT '标准化指标 URI@vN',
    domain_id              VARCHAR(64)   NOT NULL COMMENT '所属业务域',
    metric_spec_hash       CHAR(64)      NOT NULL COMMENT '指标语义版本指纹',
    data_watermark         VARCHAR(64)   NOT NULL COMMENT '底层数据源就绪水位',
    dqc_status             VARCHAR(16)   NOT NULL COMMENT 'PASSED / NOT_READY / FAILED',
    metric_value           DECIMAL(24,6)     NULL COMMENT '指标当日值 (未就绪为 NULL 严禁填 0)',
    dod_delta              DECIMAL(24,6)     NULL COMMENT '日环比绝对变化',
    dod_pct                DECIMAL(12,6)     NULL COMMENT '日环比变化率',
    wow_pct                DECIMAL(12,6)     NULL COMMENT '周同比变化率',
    mom_pct                DECIMAL(12,6)     NULL COMMENT '月环比变化率',
    yoy_pct                DECIMAL(12,6)     NULL COMMENT '年同比变化率',
    top_attribution_json   STRING            NULL COMMENT '对齐的 Top-K 确定性归因 JSON',
    lineage_receipt_json   STRING        NOT NULL COMMENT '白盒口径与数据凭证 JSON',
    computed_at            DATETIME      NOT NULL COMMENT '计算完成时间'
)
UNIQUE KEY (biz_date, tenant_id, subscription_id, rls_scope_hash, sensitivity_clearance, metric_uri)
PARTITION BY RANGE (biz_date) ()
DISTRIBUTED BY HASH (subscription_id, rls_scope_hash) BUCKETS 8
PROPERTIES (
    "enable_unique_key_merge_on_write" = "true",
    -- 注: v1 本地单 BE (--profile doris) 需设置 "replication_num" = "1"；生产多 BE 默认 3
    "replication_num" = "3",
    "dynamic_partition.enable" = "true",
    "dynamic_partition.time_unit" = "MONTH",
    "dynamic_partition.start" = "-18",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p"
);

-- [Phase 3+ 参考: ClickHouse ReplacingMergeTree(computed_at)；v1 本地不引入 ClickHouse]
-- 读取提示: 查询 ReplacingMergeTree 必须使用 SELECT ... FINAL 或按 computed_at 取 argMax，避免后台合并前读到重复版本行
CREATE TABLE IF NOT EXISTS ads.ads_user_kpi_snapshot_d (
    biz_date               Date,
    tenant_id              String,
    subscription_id        String,
    rls_scope_hash         FixedString(64),
    sensitivity_clearance  UInt8,
    metric_uri             String,
    domain_id              String,
    metric_spec_hash       FixedString(64),
    data_watermark         String,
    dqc_status             LowCardinality(String),
    metric_value           Nullable(Decimal(24, 6)),
    dod_delta              Nullable(Decimal(24, 6)),
    dod_pct                Nullable(Decimal(12, 6)),
    wow_pct                Nullable(Decimal(12, 6)),
    mom_pct                Nullable(Decimal(12, 6)),
    yoy_pct                Nullable(Decimal(12, 6)),
    top_attribution_json   Nullable(String),
    lineage_receipt_json   String,
    computed_at            DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(computed_at)
PARTITION BY toYYYYMM(biz_date)
ORDER BY (biz_date, tenant_id, subscription_id, rls_scope_hash, sensitivity_clearance, metric_uri);
*/
