-- ============================================================================
-- 企业级智能问数 Data Agent (Based on DeepSeek-Harness + Gravitino + MetricFlow)
-- 核心控制面、企业本体层(NEOR)、跨层加权指标DAG、四级CBO防打崩网关、
-- Text-to-Pipeline资产演进飞轮 & 多租户细粒度安全治理 元数据库 DDL
-- 兼容引擎: PostgreSQL 15+ / MySQL 8.0+ (以下采用标准 PostgreSQL 生产级 DDL)
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS data_agent_meta;
SET search_path TO data_agent_meta;

-- ============================================================================
-- 模块一：多租户、组织部门命名空间与细粒度权限控制 (RBAC / MLS / RLS / CLS)
-- 解决痛点：同一个库下不同业务部门（销售 vs 商业化 vs 财务）口径隔离与结果权限控制
-- ============================================================================

-- 1.1 业务域与部门命名空间注册表 (Domain Namespaces)
CREATE TABLE sys_domain_namespace (
    domain_id           VARCHAR(64) PRIMARY KEY,              -- 如 'sales', 'monetization', 'finance', 'supply_chain'
    domain_name         VARCHAR(128) NOT NULL,                -- 如 '大客户销售域', '商业化广告域', '集团财务域'
    parent_domain_id    VARCHAR(64),                          -- 支持集团 -> 事业群 -> 部门层级继承
    default_gravitino_metalake VARCHAR(128) NOT NULL,         -- 绑定的 Apache Gravitino Metalake
    priority_weight     NUMERIC(5,2) DEFAULT 5.00 NOT NULL,   -- 意图消歧时的本域默认先验权重 w1
    owner_user_id       VARCHAR(64) NOT NULL,
    description         TEXT,
    is_active           BOOLEAN DEFAULT TRUE NOT NULL,
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 1.2 企业用户与组织架构上下文表 (同步自企业 IAM / 飞书 / 企微)
CREATE TABLE sys_user_context (
    user_id             VARCHAR(64) PRIMARY KEY,
    employee_no         VARCHAR(64) UNIQUE NOT NULL,
    display_name        VARCHAR(128) NOT NULL,
    primary_dept_id     VARCHAR(64) NOT NULL,
    primary_domain_id   VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    secondary_domains   JSONB DEFAULT '[]'::jsonb,            -- 兼管或可交叉查看的业务域列表
    job_level           VARCHAR(32) NOT NULL,                 -- 职级（影响 k-匿名阈值与高敏指标访问）
    sensitivity_clearance INT DEFAULT 1 NOT NULL,             -- 数据密级许可: 1:L1公开, 2:L2内部, 3:L3机密, 4:L4绝密
    rls_org_scope       JSONB NOT NULL,                       -- 行级权限范围: {"region_codes": ["CN_EAST"], "team_ids": ["T_04"]}
    max_concurrent_slots INT DEFAULT 2 NOT NULL,              -- 单用户最大并发问数槽位数
    daily_cost_quota    NUMERIC(12,2) DEFAULT 1000.00,        -- 每日算力代价配额
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 1.3 四维细粒度安全策略表 (MLS指标级 / RLS行级 / CLS列级脱敏 / k-匿名防推理)
CREATE TABLE sec_access_policy (
    policy_id           VARCHAR(64) PRIMARY KEY,
    policy_name         VARCHAR(128) NOT NULL,
    subject_type        VARCHAR(32) NOT NULL,                 -- 'ROLE' | 'DEPT' | 'USER' | 'DOMAIN'
    subject_id          VARCHAR(64) NOT NULL,
    resource_type       VARCHAR(32) NOT NULL,                 -- 'METRIC' | 'ONTOLOGY_ENTITY' | 'PHYSICAL_TABLE' | 'PHYSICAL_COLUMN'
    resource_uri        VARCHAR(256) NOT NULL,                -- 如 'metric://finance/gross_margin*' 或 'gravitino://.../dwd_order'
    permission_effect   VARCHAR(16) NOT NULL,                 -- 'ALLOW' | 'DENY' | 'MASK'
    rls_predicate_ast   TEXT,                                 -- 强制注入的 SQL WHERE 谓词模板, 如 "region_code IN (${user.rls_org_scope.region_codes})"
    cls_mask_function   VARCHAR(128),                         -- 列级脱敏算子: 'MASK_PHONE' | 'MASK_EMAIL' | 'HASH_SHA256' | 'FORBID_PREDICATE'
    min_k_anonymity     INT DEFAULT 5 NOT NULL,               -- 防差分推理最小聚合样本基数 (HAVING COUNT(DISTINCT entity_key) >= k)
    anti_differencing   BOOLEAN DEFAULT TRUE NOT NULL,        -- 是否开启相邻查询对称差集拦截
    is_enabled          BOOLEAN DEFAULT TRUE NOT NULL,
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_sec_policy_lookup ON sec_access_policy(subject_type, subject_id, resource_type);

-- ============================================================================
-- 模块二：Apache Gravitino 统一物理目录映射与异构引擎特征注册表
-- 解决痛点：管理 MySQL, Hive, HBase, ClickHouse, Doris, Spark, Flink, Iceberg, 图数据库
-- ============================================================================

-- 2.1 异构存储与计算引擎集群注册表 (Engine Profiles & Sweet Spots)
CREATE TABLE meta_storage_compute_engine (
    engine_id           VARCHAR(64) PRIMARY KEY,              -- 如 'doris_prod_01', 'ck_analytics_01', 'hbase_profile_01', 'nebula_risk_01'
    engine_type         VARCHAR(32) NOT NULL,                 -- 'MYSQL' | 'HIVE' | 'HBASE' | 'CLICKHOUSE' | 'DORIS' | 'SPARK' | 'FLINK' | 'ICEBERG' | 'NEBULAGRAPH'
    gravitino_catalog   VARCHAR(128) NOT NULL,                -- 对应 Gravitino Catalog 名称
    sql_dialect         VARCHAR(32) NOT NULL,                 -- SQLGlot / MetricFlow 编译方言: 'doris' | 'clickhouse' | 'spark' | 'mysql' | 'ngql' | 'hbase_api'
    capabilities        JSONB NOT NULL,                       -- 引擎特性矩阵: {"supports_star_join": true, "max_join_tables": 8, "requires_rowkey_point_lookup": false}
    guardrail_limits    JSONB NOT NULL,                       -- 防打崩硬红线: {"max_scan_rows_sync": 50000000, "max_memory_gb": 8, "timeout_ms": 15000, "require_partition_filter": true}
    workload_groups     JSONB NOT NULL,                       -- 资源池映射: {"fast_lane": "wg_agent_fast", "heavy_lane": "wg_agent_heavy"}
    health_metrics_url  VARCHAR(256),                         -- 实时采集 CPU/Memory/Queue 水位地址，用于动态背压熔断
    status              VARCHAR(32) DEFAULT 'ONLINE' NOT NULL,
    updated_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 2.2 统一物理表与统计直方图缓存表 (与 Gravitino 双向同步，供 5ms CBO 代价估算使用)
CREATE TABLE meta_physical_dataset (
    dataset_uri         VARCHAR(256) PRIMARY KEY,             -- 'gravitino://prod/doris_cat/dws/dws_sales_contract_d'
    engine_id           VARCHAR(64) NOT NULL REFERENCES meta_storage_compute_engine(engine_id),
    dw_layer            VARCHAR(16) NOT NULL,                 -- 'ODS' | 'DWD' | 'DIM' | 'DWS' | 'ADS' | 'KV_PROFILE' | 'GRAPH_TAG_EDGE'
    domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    physical_db         VARCHAR(128) NOT NULL,
    physical_table      VARCHAR(128) NOT NULL,
    grain_columns       JSONB NOT NULL,                       -- 物理表唯一粒度主键: ["customer_id", "dt"]，防 Fan-out 核心依据
    partition_columns   JSONB DEFAULT '[]'::jsonb,            -- 分区键列表: ["dt"]
    mandatory_filters   TEXT,                                 -- 表级必选业务清洗谓词: "is_deleted = 0 AND env = 'PROD'"
    scd_type            VARCHAR(16) DEFAULT 'NONE',           -- 'NONE' | 'SCD1' | 'SCD2_RANGE' | 'SNAPSHOT_DAILY'
    scd_time_columns    JSONB,                                -- 若为 SCD2 拉链表: {"start_col": "eff_start_dt", "end_col": "eff_end_dt"}
    stats_total_rows    BIGINT DEFAULT 0 NOT NULL,
    stats_avg_row_bytes INT DEFAULT 128 NOT NULL,
    stats_daily_rows    BIGINT DEFAULT 0 NOT NULL,            -- 单日分区平均行数，用于 CBO 预估
    latest_watermark    VARCHAR(64),                          -- 最新就绪分区水位，如 '2026-11-27'
    freshness_sla_cron  VARCHAR(64),
    updated_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- ============================================================================
-- 模块三：企业本体论层 (Enterprise Ontology) 与语义实体链接字典
-- 解决痛点：Palantir 式业务本体映射、黑话对齐、枚举值零幻觉链接、多跳 Join Graph
-- ============================================================================

-- 3.1 本体实体与语义对象表 (Ontology Objects: 客户、订单、广告计划、SKU、仓库)
CREATE TABLE onto_entity_object (
    entity_uri          VARCHAR(128) PRIMARY KEY,             -- 如 'entity://enterprise/customer', 'entity://monetization/ad_campaign'
    entity_name         VARCHAR(128) NOT NULL,
    domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    primary_key_semantic VARCHAR(64) NOT NULL,                -- 统一语义主键名，如 'customer_uid'
    backing_datasets    JSONB NOT NULL,                       -- 映射的物理表集合(DIM/HBase/MySQL): [{"dataset_uri": "...", "pk_col": "cust_id"}]
    synonyms            JSONB DEFAULT '[]'::jsonb,            -- 同义词/黑话列表: ["KA商户", "广告主", "签约甲方"]
    description         TEXT,
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);

-- 3.2 语义维度与业务客群切片定义表 (Semantic Dimensions & Named Segments)
-- 解决痛点：销售部与商业化部对“核心客户”、“华东区”的定义完全不同
CREATE TABLE onto_semantic_dimension (
    dim_uri             VARCHAR(128) PRIMARY KEY,             -- 如 'dim://sales/core_customer', 'dim://monetization/core_customer'
    dim_code            VARCHAR(64) NOT NULL,                 -- 如 'core_customer', 'sales_region'
    dim_cn_name         VARCHAR(128) NOT NULL,                -- 如 '核心客户', '销售大区'
    domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    entity_uri          VARCHAR(128) NOT NULL REFERENCES onto_entity_object(entity_uri),
    dim_type            VARCHAR(32) NOT NULL,                 -- 'CATEGORICAL' | 'TIME' | 'HIERARCHY' | 'PREDEFINED_SEGMENT_FILTER'
    dataset_uri         VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    physical_expr       TEXT NOT NULL,                        -- 物理列名或切片过滤表达式: 如 "annual_contract_amt >= 1000000"
    temporal_join_policy VARCHAR(16) DEFAULT 'AS_IS',         -- 'AS_IS' (最新归属) | 'AS_WAS' (历史发生时点拉链归属)
    value_index_enabled BOOLEAN DEFAULT TRUE NOT NULL,        -- 是否同步至 ES/向量倒排字典做枚举值链接
    synonyms            JSONB DEFAULT '[]'::jsonb,
    business_definition TEXT NOT NULL,                        -- 白盒口径解释，展示在交付卡片上
    version             INT DEFAULT 1 NOT NULL,
    status              VARCHAR(32) DEFAULT 'CERTIFIED' NOT NULL
);
CREATE INDEX idx_onto_dim_code_domain ON onto_semantic_dimension(dim_code, domain_id);

-- 3.3 本体关系图谱与安全关联边 (Ontology Join Graph & Cardinality Guards)
-- 解决痛点：MetricFlow 自动多跳关联推导，严格标记 1:1 / N:1 / 1:N 防扇出膨胀
CREATE TABLE onto_relationship_edge (
    edge_id             VARCHAR(64) PRIMARY KEY,
    source_dataset_uri  VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    target_dataset_uri  VARCHAR(256) NOT NULL REFERENCES meta_physical_dataset(dataset_uri),
    cardinality         VARCHAR(16) NOT NULL,                 -- 'MANY_TO_ONE' (安全) | 'ONE_TO_ONE' (安全) | 'ONE_TO_MANY' (需先聚合!) | 'GRAPH_EDGE'
    join_type           VARCHAR(16) DEFAULT 'LEFT' NOT NULL,
    join_condition_ast  JSONB NOT NULL,                       -- [{"left_col": "cust_id", "op": "=", "right_col": "customer_id"}]
    bridge_dataset_uri  VARCHAR(256),                         -- 若跨部门实体转换需经过桥接映射表
    is_cross_engine     BOOLEAN DEFAULT FALSE NOT NULL,       -- 是否跨物理引擎(如 Doris 关联 HBase/MySQL)
    federation_strategy VARCHAR(32) DEFAULT 'LOCAL_JOIN'      -- 'LOCAL_JOIN' | 'BROADCAST_DIM' | 'ARROW_BITMAP_FILTER' | 'GRAPH_PREFILTER'
);

-- ============================================================================
-- 模块四：标准化指标注册中心与跨层多阶段加权指标 DAG (Metric Registry & DAG)
-- 解决痛点：同词异义路由 + 横跨 DWD/DIM/DWS 多表清洗、子指标计算、赋权重综合计算
-- ============================================================================

-- 4.1 标准化指标主表 (Namespaced Enterprise Metric Registry)
CREATE TABLE metric_definition (
    metric_uri          VARCHAR(128) PRIMARY KEY,             -- 唯一标识: 'metric://sales/net_revenue@v1', 'metric://crm/cust_health_score@v2'
    metric_code         VARCHAR(64) NOT NULL,                 -- 标准英文编码: 'net_revenue', 'cust_health_score'
    metric_cn_name      VARCHAR(128) NOT NULL,                -- 标准中文名: '净收入', '客户综合健康度得分'
    domain_id           VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    complexity_class    VARCHAR(32) NOT NULL,                 -- 'ATOMIC_SIMPLE' | 'RATIO_DERIVED' | 'CUMULATIVE_WINDOW' | 'MULTI_STAGE_WEIGHTED_DAG'
    additivity_type     VARCHAR(32) NOT NULL,                 -- 'ADDITIVE' (可任意SUM) | 'SEMI_ADDITIVE_TIME_LAST' (余额/库存) | 'NON_ADDITIVE_DISTINCT' (UV/比率)
    supported_grains    JSONB NOT NULL,                       -- 支持的聚合粒度列表
    default_time_window VARCHAR(32) DEFAULT 'LAST_30_DAYS',
    business_formula_doc TEXT NOT NULL,                       -- 面向业务人员的白盒口径公式说明
    metricflow_spec_yaml TEXT,                                -- 标准 MetricFlow 语义定义 YAML (针对 ATOMIC/RATIO/DERIVED)
    sanity_bounds       JSONB NOT NULL,                       -- 第4道验证栅栏常识边界: {"min_val": 0, "max_val": 100, "max_zscore_drift": 4.0, "allow_null": false}
    attribution_tree    JSONB,                                -- 异动归因拆解树: {"decompose_by": ["metric://.../uv", "metric://.../arpu"], "drill_dims": ["region", "industry"]}
    certification_tier  VARCHAR(32) DEFAULT 'TIER_A_CERTIFIED' NOT NULL, -- 'TIER_A_CERTIFIED' (零审查直出) | 'TIER_B_DISTILLED' | 'DRAFT'
    owner_user_id       VARCHAR(64) NOT NULL,
    synonyms            JSONB DEFAULT '[]'::jsonb,
    version             INT DEFAULT 1 NOT NULL,
    is_active           BOOLEAN DEFAULT TRUE NOT NULL,
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_metric_code_domain ON metric_definition(metric_code, domain_id);

-- 4.2 跨层多阶段加权指标计算图节点表 (Multi-Stage Weighted Metric DAG Nodes)
-- 专门承载：DWD清洗 -> DIM维表对齐 -> DWS多子指标计算 -> 权重向量综合合成
CREATE TABLE metric_dag_node (
    node_id             VARCHAR(128) PRIMARY KEY,             -- 如 'metric://crm/cust_health_score@v2#stage3_retention'
    metric_uri          VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri) ON DELETE CASCADE,
    stage_order         INT NOT NULL,                         -- 拓扑执行阶段序号: 1(DWD清洗), 2(DIM关联), 3(DWS子指标聚合), 4(ADS加权合成)
    target_dw_layer     VARCHAR(16) NOT NULL,                 -- 'DWD_CLEAN' | 'DIM_ALIGN' | 'DWS_SUB_METRIC' | 'ADS_WEIGHTED_COMPOSITE'
    upstream_node_ids   JSONB DEFAULT '[]'::jsonb,            -- 依赖的上游节点 ID 数组
    source_dataset_uri  VARCHAR(256) REFERENCES meta_physical_dataset(dataset_uri),
    output_grain        JSONB NOT NULL,                       -- 当前节点强制对齐的粒度主键: ["customer_id", "stat_month"]，防扇出膨胀核心！
    clean_filter_ast    TEXT,                                 -- DWD 阶段的数据清洗与异常值剔除规则
    agg_expression_ast  TEXT NOT NULL,                        -- 聚合或计算表达式 (如子指标计算或归一化 Z-Score / MinMax)
    weight_config       JSONB,                                -- 加权配置: {"weight_mode": "STATIC|DIM_TABLE_DRIVEN|PARAM_OVERRIDABLE", "static_weight": 0.35, "weight_col": "dim_tier.w_ret"}
    join_alignment_rule VARCHAR(32) DEFAULT 'PRE_AGG_FULL_OUTER_ON_GRAIN', -- 强制先按 output_grain 聚合再关联
    materialized_dataset_uri VARCHAR(256) REFERENCES meta_physical_dataset(dataset_uri), -- 若该中间子指标已物化到物理 DWS 表，编译器自动剪枝直查！
    schedule_cron       VARCHAR(64),                          -- 该节点的定时跑批调度周期
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_metric_dag_uri ON metric_dag_node(metric_uri, stage_order);

-- 4.3 跨部门口径对账桥接表 (Cross-Department Metric Reconciliation Bridges)
-- 解决痛点：高管问“为什么销售部报12亿、商业化报11亿、财务只认9.8亿？差在哪？”
CREATE TABLE metric_reconciliation_bridge (
    bridge_id           VARCHAR(64) PRIMARY KEY,
    metric_concept_name VARCHAR(128) NOT NULL,                -- 如 '集团净收入跨部门对账桥'
    left_metric_uri     VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    right_metric_uri    VARCHAR(128) NOT NULL REFERENCES metric_definition(metric_uri),
    bridge_equation_ast TEXT NOT NULL,                        -- 对账平衡公式: "left_metric - unbilled_contract - rebate_offset - tax_diff = right_metric"
    diff_component_uris JSONB NOT NULL,                       -- 构成差异的中间调节项指标 URI 列表
    explanation_template TEXT NOT NULL
);

-- ============================================================================
-- 模块五：DeepSeek-Harness 确定性状态机、五步意图验收与五道验证栅栏日志
-- 解决痛点：全链路白盒可追溯、99%+准确率监控、1%未知边界保形弃权转工单
-- ============================================================================

-- 5.1 问数会话与 Harness 强类型黑板状态表 (Harness Typed Blackboard & Audit Log)
CREATE TABLE harness_query_execution (
    trace_id            VARCHAR(64) PRIMARY KEY,
    session_id          VARCHAR(64) NOT NULL,
    user_id             VARCHAR(64) NOT NULL REFERENCES sys_user_context(user_id),
    active_domain_id    VARCHAR(64) NOT NULL REFERENCES sys_domain_namespace(domain_id),
    raw_user_query      TEXT NOT NULL,

    -- 意图识别五步原子流水线结构化产出 (Step 7.1 ~ Step 7.5 强契约)
    step1_normalized_json JSONB,                              -- 指代消解与绝对时间锚点
    step2_intent_slots_json JSONB,                            -- 意图分类与原始槽位
    step3_grounding_json JSONB,                               -- 本体候选集与枚举值链接结果
    step4_disambiguation_state VARCHAR(32) NOT NULL,          -- 'AUTO_LOCKED' | 'WAIT_USER_CLARIFY' | 'ONTOLOGY_REJECTED'
    step5_canonical_dsl JSONB,                                -- 最终签发的 CanonicalMetricQueryDSL
    canonical_ast_hash  CHAR(64),                             -- SHA-256 指纹 (用于 Semantic SingleFlight 并发合并与高频资产挖掘)

    -- 编译与 CBO 四级防打崩网关签证
    compiled_dag_plan   JSONB,                                -- 编译后的跨引擎物理执行计划
    estimated_scan_rows BIGINT,
    estimated_cost_score NUMERIC(18,2),
    routed_lane         VARCHAR(16),                          -- 'L0_CACHE_KV' | 'L1_FAST_OLAP' | 'L2_FEDERATED_ASYNC' | 'L3_BATCH_INTERCEPTED'
    target_engines      JSONB,                                -- 实际调用的引擎列表: ["doris_prod_01", "hbase_profile_01"]

    -- 五道确定性正确性验证栅栏 (5-Stage Verification Harness) 结果
    gate1_dsl_schema_pass BOOLEAN,
    gate2_static_algebra_pass BOOLEAN,                        -- 防扇出与可加性代数校验
    gate3_backtrans_score NUMERIC(5,4),                       -- 逆向回译语义一致性得分 (>= 0.98)
    gate4_sanity_guard_pass BOOLEAN,                          -- 执行后统计 Z-Score 与边界守门员
    total_confidence    NUMERIC(5,4),                         -- 综合置信度 C_total

    -- 最终状态与耗时
    fsm_final_state     VARCHAR(32) NOT NULL,                 -- 'DELIVERED_CERTIFIED' | 'CLARIFYING' | 'L3_ASYNC_OFFERED' | 'SAFE_ABSTENTION_TICKET'
    execution_latency_ms INT,
    result_summary_json JSONB,
    lineage_receipt_json JSONB,                               -- 交付给前端的白盒口径水印与数字凭证
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
CREATE INDEX idx_harness_ast_hash ON harness_query_execution(canonical_ast_hash, created_at);
CREATE INDEX idx_harness_user_state ON harness_query_execution(user_id, fsm_final_state);

-- 5.2 1% 未知边界保形弃权与专家 15 分钟快审固化表 (Conformal Abstention & HITL Flywheel)
CREATE TABLE gov_abstention_expert_ticket (
    ticket_id           VARCHAR(64) PRIMARY KEY,
    trace_id            VARCHAR(64) NOT NULL REFERENCES harness_query_execution(trace_id),
    user_id             VARCHAR(64) NOT NULL,
    abstention_reason   VARCHAR(64) NOT NULL,                 -- 'UNREGISTERED_METRIC' | 'CROSS_DOMAIN_GRAIN_CONFLICT' | 'BACKTRANS_LOW_CONFIDENCE' | 'SANITY_ZSCORE_ANOMALY'
    draft_metric_yaml   TEXT NOT NULL,                        -- Agent 自动为您准备好的 90% 半成品 YAML / SQL 草案
    verified_partial_data JSONB,                              -- 已确认无误的底层子指标数据
    assigned_expert_id  VARCHAR(64),
    resolution_action   VARCHAR(32),                          -- 'APPROVED_AND_REGISTERED' | 'MODIFIED_AND_REGISTERED' | 'DATA_QUALITY_INCIDENT'
    new_registered_uri  VARCHAR(128),                         -- 专家一键审核后永久沉淀的标准指标 URI
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    resolved_at         TIMESTAMPTZ
);

-- ============================================================================
-- 模块六：Text-to-Pipeline 问数资产化治理飞轮 & 逆向知识蒸馏表
-- 解决痛点：把细碎高频计算与重度 L3 计算自动变成 Doris 物化视图 + DolphinScheduler 定时任务
-- ============================================================================

-- 6.1 高频问数子图挖掘与物化资产自动晋升表 (Query-to-Asset Evolution Registry)
CREATE TABLE gov_asset_promotion_pipeline (
    promotion_id        VARCHAR(64) PRIMARY KEY,
    sub_dag_pattern_hash CHAR(64) UNIQUE NOT NULL,            -- 剥离具体时间参数后的公共计算子图指纹
    pattern_semantic_desc TEXT NOT NULL,                      -- 如 '按[大区,行业,天]汇总[去刷单净消耗,返点,综合ROI加权得分]'
    source_metrics      JSONB NOT NULL,
    rollup_grain_dims   JSONB NOT NULL,                       -- 提取出的最大公约数聚合维度
    query_freq_7d       INT DEFAULT 1 NOT NULL,               -- 近7天命中频次
    distinct_users_7d   INT DEFAULT 1 NOT NULL,               -- 近7天覆盖独立用户数
    avg_scan_rows       BIGINT NOT NULL,
    avg_latency_ms      INT NOT NULL,
    mps_roi_score       NUMERIC(12,4) NOT NULL,               -- 物化升格收益评分 MPS(P)

    -- 自动生成的持久化资产与调度器绑定
    promotion_stage     VARCHAR(32) NOT NULL,                 -- 'STAGE1_CANDIDATE' | 'STAGE2_DORIS_ASYNC_MV' | 'STAGE3_SCHEDULED_DWS_TABLE'
    target_engine_id    VARCHAR(64) REFERENCES meta_storage_compute_engine(engine_id),
    generated_ddl_sql   TEXT,                                 -- 自动生成的 Doris MV 或 Spark/Iceberg DWS 表 DDL & ETL SQL
    scheduler_type      VARCHAR(32),                          -- 'DORIS_INTERNAL_SCHEDULER' | 'DOLPHINSCHEDULER' | 'AIRFLOW'
    scheduler_dag_id    VARCHAR(128),                         -- 注册到 DolphinScheduler/Airflow 的工作流 ID
    schedule_cron       VARCHAR(64),                          -- 如 '0 30 2 * * ?'
    backfill_dqc_passed BOOLEAN DEFAULT FALSE NOT NULL,       -- 7天历史回填与原始查询 Checksum 100% 对账结果
    hot_swapped_in_router BOOLEAN DEFAULT FALSE NOT NULL,     -- 是否已热挂载进编译器聚合感知重写路由表
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL,
    promoted_at         TIMESTAMPTZ
);

-- 6.2 存量代码/ETL/BI报表/文档逆向知识蒸馏任务表 (OpenAI-Style Reverse Knowledge Distillation)
CREATE TABLE gov_knowledge_distillation_job (
    job_id              VARCHAR(64) PRIMARY KEY,
    source_type         VARCHAR(32) NOT NULL,                 -- 'SPARK_HIVE_ETL_GIT' | 'DBT_MANIFEST' | 'BI_DASHBOARD_SQL' | 'LARK_WIKI_DOC'
    source_uri          VARCHAR(512) NOT NULL,                -- Git 路径 / BI 报表 URL / 飞书文档 Token
    extracted_ast_hash  CHAR(64),                             -- SQLGlot 归一化的算子表达式指纹
    extracted_metric_name VARCHAR(128),
    inferred_domain_id  VARCHAR(64) REFERENCES sys_domain_namespace(domain_id),
    lineage_upstream_tables JSONB,                            -- 解析出的 DWD/DIM 上游血缘表
    extracted_mandatory_filters TEXT,                         -- 自动提取出的高频清洗 WHERE 条件
    conflict_with_uri   VARCHAR(128),                         -- 若发现同名但 AST Hash 不同，记录冲突指标并自动触发命名空间分裂
    distill_confidence  NUMERIC(5,4) NOT NULL,
    review_status       VARCHAR(32) DEFAULT 'AUTO_PROMOTED_TIER_A', -- 'AUTO_PROMOTED_TIER_A' | 'PENDING_OWNER_CONFIRM'
    created_at          TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP NOT NULL
);
