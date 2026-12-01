"""CambriX 混合种子加载器：Doris（业务数仓）+ MySQL（OLTP）+ PostgreSQL（控制面）。

全部幂等：先清空/清表再灌入。行数为 0 的表跳过。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import aiomysql
import asyncpg
import httpx
import yaml
from contracts.ontology_and_dag import metric_dag, ontology
from contracts.security import RlsOrgScope, canonical_json, compute_rls_scope_hash
from services.core.runtime_settings import RuntimeSettings, runtime_settings

from databot_seed.ddl import (
    ADS_KPI_SNAPSHOT_DDL,
    BUSINESS_DATABASES,
    DORIS_TABLES,
    MYSQL_TABLES,
    columns_of,
    dataset_uri,
    doris_create_sql,
)
from databot_seed.generator import Dataset, build_dataset

BATCH_SIZE = 100

IDENTITIES: tuple[dict[str, Any], ...] = (
    {
        "user_id": "u_sales_east", "employee_no": "E0001", "display_name": "华东销售张经理",
        "primary_dept_id": "dept_sales_east", "primary_domain_id": "sales", "secondary_domains": [],
        "default_domain_override": None, "job_level": "MANAGER", "sensitivity_clearance": 2,
        "scope": {"scope_mode": "SCOPED", "region_codes": ["CN_EAST"]},
    },
    {
        "user_id": "u_sales_south", "employee_no": "E0002", "display_name": "华南销售李经理",
        "primary_dept_id": "dept_sales_south", "primary_domain_id": "sales", "secondary_domains": [],
        "default_domain_override": None, "job_level": "MANAGER", "sensitivity_clearance": 2,
        "scope": {"scope_mode": "SCOPED", "region_codes": ["CN_SOUTH"]},
    },
    {
        "user_id": "u_exec_ceo", "employee_no": "E0003", "display_name": "集团高管",
        "primary_dept_id": "dept_exec", "primary_domain_id": "executive_cross_domain",
        "secondary_domains": ["sales", "monetization", "finance"], "default_domain_override": None,
        "job_level": "EXEC", "sensitivity_clearance": 4, "scope": {"scope_mode": "ALL"},
    },
    {
        "user_id": "u_fin_analyst", "employee_no": "E0004", "display_name": "财务分析师",
        "primary_dept_id": "dept_fin", "primary_domain_id": "finance", "secondary_domains": [],
        "default_domain_override": None, "job_level": "ANALYST", "sensitivity_clearance": 3,
        "scope": {"scope_mode": "ALL"},
    },
)

DOMAINS: tuple[tuple[str, str], ...] = (
    ("sales", "销售"),
    ("monetization", "商业化"),
    ("finance", "财务"),
    ("executive_cross_domain", "跨部门高管视角"),
)

TABLE_DOMAIN: dict[str, str] = {
    "dws_ad_billing_consume_d": "monetization",
    "ads_fin_recognized_revenue_m": "finance",
    "ads_fin_revenue_bridge_m": "finance",
}

TABLES_WITH_PARTITIONS: tuple[str, ...] = (
    "dws_sales_contract_daily",
    "dws_ad_billing_consume_d",
    "ads_fin_recognized_revenue_m",
    "ads_fin_revenue_bridge_m",
    "dwd_trade_order_detail_di",
    "dwd_cs_complaint_ticket_di",
    "dws_merchant_trade_summary_m",
    "dim_enterprise_customer_scd2",
    "dim_active_merchant_monthly_skeleton",
)

ONTOLOGY_V1 = "metric://sales/net_revenue@v1"
_METRIC_OWNER = {"finance": "u_fin_analyst", "sales": "u_sales_east", "monetization": "u_exec_ceo"}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _schema_fingerprint(table: str) -> str:
    spec = ";".join(f"{name}:{dtype}" for name, dtype in DORIS_TABLES[table][1])
    return _sha256(f"{table}|{spec}")


async def _mysql_connect(settings: RuntimeSettings, *, doris: bool) -> aiomysql.Connection:
    if doris:
        return await aiomysql.connect(
            host=settings.doris_host, port=settings.doris_port, user=settings.doris_user,
            password=settings.doris_password, autocommit=True, connect_timeout=10,
        )
    return await aiomysql.connect(
        host=settings.mysql_host, port=settings.mysql_port, user=settings.mysql_user,
        password=settings.mysql_password, db=settings.mysql_database, autocommit=True,
        connect_timeout=10,
    )


async def _execute(conn: aiomysql.Connection, sql: str) -> None:
    async with conn.cursor() as cur:
        await cur.execute(sql)


async def _insert_rows(conn: aiomysql.Connection, table: str, rows: list[dict[str, Any]],
                       columns: list[str]) -> None:
    if not rows:
        return
    placeholders = ",".join(["%s"] * len(columns))
    sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})"
    async with conn.cursor() as cur:
        for start in range(0, len(rows), BATCH_SIZE):
            chunk = rows[start:start + BATCH_SIZE]
            await cur.executemany(sql, [tuple(r[c] for c in columns) for r in chunk])


async def load_doris(settings: RuntimeSettings, dataset: Dataset) -> dict[str, int]:
    conn = await _mysql_connect(settings, doris=True)
    counts: dict[str, int] = {}
    try:
        for db in BUSINESS_DATABASES:
            await _execute(conn, f"CREATE DATABASE IF NOT EXISTS {db}")
        for table in DORIS_TABLES:
            await _execute(conn, doris_create_sql(table))
        await _execute(conn, ADS_KPI_SNAPSHOT_DDL)
        for table in DORIS_TABLES:
            db = DORIS_TABLES[table][0]
            await _execute(conn, f"TRUNCATE TABLE {db}.{table}")
            rows = dataset.rows(table)
            await _insert_rows(conn, f"{db}.{table}", rows, columns_of(table))
            counts[table] = len(rows)
    finally:
        conn.close()
    return counts


def _oltp_rows(dataset: Dataset) -> dict[str, list[dict[str, Any]]]:
    contracts = dataset.rows("dws_sales_contract_daily")
    tickets = dataset.rows("dwd_cs_complaint_ticket_di")
    merchants = dataset.rows("dim_active_merchant_monthly_skeleton")
    return {
        "oltp_contract": [
            {
                "contract_id": c["contract_id"],
                "customer_id": c["customer_id"],
                "amount": c["signed_contract_amt_tax_incl"],
                "sign_date": c["sign_date"],
            }
            for c in contracts
        ],
        "oltp_ticket": [
            {
                "ticket_id": t["ticket_id"],
                "merchant_id": t["merchant_id"],
                "severity": t["severity_level"],
                "created_at": t["update_ts"],
            }
            for t in tickets
        ],
        "oltp_merchant": [
            {"merchant_id": m["merchant_id"], "merchant_name": m["merchant_id"], "status": "ACTIVE"}
            for m in merchants
        ],
    }


async def load_mysql(settings: RuntimeSettings, dataset: Dataset) -> dict[str, int]:
    conn = await _mysql_connect(settings, doris=False)
    counts: dict[str, int] = {}
    try:
        for ddl in MYSQL_TABLES.values():
            await _execute(conn, ddl)
        for table, rows in _oltp_rows(dataset).items():
            await _execute(conn, f"TRUNCATE TABLE {table}")
            columns = list(rows[0]) if rows else []
            await _insert_rows(conn, table, rows, columns)
            counts[table] = len(rows)
    finally:
        conn.close()
    return counts


def _metric_rows() -> list[dict[str, Any]]:
    doc = ontology()
    # 控制面 DDL 使用更细粒度的可加性枚举；语义层 SEMI_ADDITIVE 映射为 TIME_LAST
    additivity_for_ddl = {
        "ADDITIVE": "ADDITIVE",
        "SEMI_ADDITIVE": "SEMI_ADDITIVE_TIME_LAST",
        "NON_ADDITIVE_COMPOSITE": "NON_ADDITIVE_COMPOSITE",
    }
    rows: list[dict[str, Any]] = []
    for metric in doc.metrics:
        payload = metric.model_dump(mode="json")
        rows.append(
            {
                "metric_uri": metric.metric_uri,
                "metric_code": metric.metric_code,
                "metric_cn_name": metric.cn_name,
                "domain_id": metric.domain_id,
                "complexity_class": "ATOMIC_SIMPLE",
                "additivity_type": additivity_for_ddl.get(metric.additivity, metric.additivity),
                "supported_grains": json.dumps(["DAY", "MONTH"], ensure_ascii=False),
                "business_formula_doc": metric.business_formula_doc,
                "compiler_spec_yaml": yaml.safe_dump(payload, allow_unicode=True),
                "spec_hash": _sha256(canonical_json(payload)),
                "sanity_bounds": json.dumps(metric.sanity_bounds.model_dump(mode="json")
                                            if metric.sanity_bounds else {}, ensure_ascii=False),
                "owner_user_id": _METRIC_OWNER[metric.domain_id],
                "certification_tier": metric.certification_tier,
                "not_ready_policy": metric.effective_not_ready_policy,
                "negative_evidence": json.dumps(list(metric.negative_evidence), ensure_ascii=False),
            }
        )
    dag = metric_dag()
    rows.append(
        {
            "metric_uri": dag.metric_uri,
            "metric_code": "merchant_comprehensive_health_score",
            "metric_cn_name": dag.cn_name,
            "domain_id": dag.domain_id,
            "complexity_class": "MULTI_STAGE_WEIGHTED_DAG",
            "additivity_type": dag.additivity,
            "supported_grains": json.dumps(list(dag.output_grain), ensure_ascii=False),
            "business_formula_doc": "权威骨架 LEFT JOIN + 缺省分 + 权重比例重归一化加权合成",
            "compiler_spec_yaml": yaml.safe_dump(dag.model_dump(mode="json"), allow_unicode=True),
            "spec_hash": _sha256(canonical_json(dag.model_dump(mode="json"))),
            "sanity_bounds": json.dumps({"cold_start_min_points": 30}, ensure_ascii=False),
            "owner_user_id": "u_sales_east",
            "certification_tier": dag.certification_tier,
            "not_ready_policy": "ABSTAIN_NULL",
            "negative_evidence": "[]",
        }
    )
    return rows


async def seed_postgres(settings: RuntimeSettings, dataset: Dataset) -> dict[str, int]:
    conn = await asyncpg.connect(settings.postgres_dsn)
    counts: dict[str, int] = {}

    def payload(rows: list[tuple]) -> list[tuple]:
        return rows

    try:
        async with conn.transaction():
            for table in (
                "metric_reconciliation_bridge",
                "metric_definition",
                "onto_semantic_dimension",
                "onto_entity_object",
                "meta_dataset_partition_watermark",
                "meta_physical_dataset",
                "meta_storage_compute_engine",
                "sec_access_policy",
                "sys_user_context",
                "sys_org_hierarchy_closure",
                "sys_domain_namespace",
            ):
                await conn.execute(f"DELETE FROM data_agent_meta.{table}")

            await conn.executemany(
                "INSERT INTO data_agent_meta.sys_domain_namespace "
                "(domain_id, tenant_id, domain_name, default_gravitino_metalake, priority_weight, "
                " owner_user_id, description) VALUES ($1,'default',$2,'local_dev_metalake',$3,'system',$4)",
                [(d, name, 5.0, f"{name}域") for d, name in DOMAINS],
            )
            counts["sys_domain_namespace"] = len(DOMAINS)

            org_rows = [("company_root", "company_root", 0, "COMPANY"),
                        ("company_root", "bu_sales", 1, "BU"),
                        ("bu_sales", "dept_sales_east", 2, "DEPT"),
                        ("bu_sales", "dept_sales_south", 2, "DEPT")]
            await conn.executemany(
                "INSERT INTO data_agent_meta.sys_org_hierarchy_closure "
                "(tenant_id, ancestor_org_id, descendant_org_id, depth, org_type) "
                "VALUES ('default',$1,$2,$3,$4)",
                org_rows,
            )
            counts["sys_org_hierarchy_closure"] = len(org_rows)

            user_rows = []
            for ident in IDENTITIES:
                scope = RlsOrgScope(
                    scope_mode=ident["scope"]["scope_mode"],
                    region_codes=tuple(ident["scope"].get("region_codes", ())),
                )
                user_rows.append(
                    (
                        ident["user_id"], ident["employee_no"], ident["display_name"],
                        ident["primary_dept_id"], ident["primary_domain_id"],
                        json.dumps(ident["secondary_domains"]), ident["default_domain_override"],
                        ident["job_level"], ident["sensitivity_clearance"],
                        json.dumps(scope.to_scope_payload()), compute_rls_scope_hash(scope),
                    )
                )
            await conn.executemany(
                "INSERT INTO data_agent_meta.sys_user_context "
                "(user_id, tenant_id, employee_no, display_name, primary_dept_id, primary_domain_id, "
                " secondary_domains, default_domain_override, job_level, sensitivity_clearance, "
                " rls_org_scope, rls_scope_hash) "
                "VALUES ($1,'default',$2,$3,$4,$5,$6::jsonb,$7,$8,$9,$10::jsonb,$11)",
                user_rows,
            )
            counts["sys_user_context"] = len(user_rows)

            policy_rows = [
                ("pol_rls_sales_region", "销售大区 RLS", "DEPT", "dept_sales_east",
                 "PHYSICAL_COLUMN", "gravitino://local_dev_metalake/doris_olap/dim/dim_enterprise_customer_scd2.region_code",
                 json.dumps({"col": "region_code", "op": "IN", "scope_key": "region_codes"}),
                 5, 0.80),
                ("pol_k_anon_high", "高敏 L3/L4 k-匿名", "DOMAIN", "finance",
                 "PHYSICAL_COLUMN", "metric://finance/net_revenue@v1",
                 None, 10, 0.80),
            ]
            await conn.executemany(
                "INSERT INTO data_agent_meta.sec_access_policy "
                "(policy_id, tenant_id, policy_name, subject_type, subject_id, resource_type, "
                " resource_uri, permission_effect, rls_predicate_json, min_k_anonymity, dominance_max_ratio) "
                "VALUES ($1,'default',$2,$3,$4,$5,$6,'ALLOW',$7::jsonb,$8,$9)",
                policy_rows,
            )
            counts["sec_access_policy"] = len(policy_rows)

            await conn.executemany(
                "INSERT INTO data_agent_meta.meta_storage_compute_engine "
                "(engine_id, tenant_id, engine_type, enabled_phase, gravitino_catalog, sql_dialect, "
                " capabilities, guardrail_limits, kill_query_template) "
                "VALUES ($1,'default',$2,'PHASE_1',$3,$4,$5::jsonb,$6::jsonb,$7)",
                [
                    ("doris_local_01", "DORIS", "doris_olap", "doris",
                     json.dumps({"olap": True, "workload_group": True}), json.dumps({}),
                     "KILL QUERY ${engine_query_id}"),
                    ("mysql_local_01", "MYSQL", "mysql_oltp", "mysql",
                     json.dumps({"oltp_point_lookup": True}), json.dumps({"max_scan_rows": 100000}), None),
                ],
            )
            counts["meta_storage_compute_engine"] = 2

            dataset_rows = []
            for table in DORIS_TABLES:
                db, _, key = DORIS_TABLES[table]
                dataset_rows.append(
                    (
                        dataset_uri(table), "doris_local_01", db.upper(), TABLE_DOMAIN.get(table, "sales"),
                        db, table, json.dumps([key]), json.dumps(["2026-10"]),
                        json.dumps({"stat_month": "stat_month"}), _schema_fingerprint(table),
                        len(dataset.rows(table)),
                    )
                )
            for table in MYSQL_TABLES:
                dataset_rows.append(
                    (
                        f"gravitino://local_dev_metalake/mysql_oltp/databot_oltp/{table}",
                        "mysql_local_01", "ODS", "sales", "databot_oltp", table,
                        json.dumps([table.split("_")[1] + "_id"]), json.dumps([]),
                        json.dumps({}), _sha256(f"mysql|{table}"), len(_oltp_rows(dataset)[table]),
                    )
                )
            await conn.executemany(
                "INSERT INTO data_agent_meta.meta_physical_dataset "
                "(dataset_uri, tenant_id, engine_id, dw_layer, domain_id, physical_db, physical_table, "
                " grain_columns, partition_columns, time_dimension_to_partition, schema_fingerprint, "
                " stats_total_rows) "
                "VALUES ($1,'default',$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9::jsonb,$10,$11)",
                dataset_rows,
            )
            counts["meta_physical_dataset"] = len(dataset_rows)

            watermark_rows = []
            for table in TABLES_WITH_PARTITIONS:
                partition = "2026-10"
                watermark_rows.append(
                    (dataset_uri(table), partition, datetime(2026, 11, 1, 2, 30, tzinfo=timezone(timedelta(hours=8))), "PASSED", "LOCKED",
                     len(dataset.rows(table)))
                )
            for table in ("dws_sales_contract_daily", "dws_ad_billing_consume_d"):
                watermark_rows.append(
                    (dataset_uri(table), "2026-11",
                     datetime(2026, 12, 1, 2, 30, tzinfo=timezone(timedelta(hours=8))),
                     "PASSED", "LOCKED", len(dataset.rows(table)))
                )
            watermark_rows.append(
                (dataset_uri("ads_fin_recognized_revenue_m"), "2026-11", datetime(2026, 12, 1, 2, 30, tzinfo=timezone(timedelta(hours=8))),
                 "NOT_READY", "OPEN", len(dataset.rows("ads_fin_recognized_revenue_m")) // 4)
            )
            await conn.executemany(
                "INSERT INTO data_agent_meta.meta_dataset_partition_watermark "
                "(tenant_id, dataset_uri, partition_key_val, watermark_ts, dqc_status, lock_status, row_count) "
                "VALUES ('default',$1,$2,$3,$4,$5,$6)",
                watermark_rows,
            )
            counts["meta_dataset_partition_watermark"] = len(watermark_rows)

            await conn.execute(
                "INSERT INTO data_agent_meta.onto_entity_object "
                "(entity_uri, tenant_id, entity_name, domain_id, primary_key_semantic, backing_datasets, "
                " domain_scoped_synonyms) "
                "VALUES ($1,'default','企业客户/商户','executive_cross_domain','customer_uid',$2::jsonb,$3::jsonb)",
                "entity://executive_cross_domain/customer",
                json.dumps([{"gravitino_uri": dataset_uri("dim_enterprise_customer_scd2"),
                             "engine_id": "doris_local_01", "pk_column": "customer_id",
                             "scd_type": "SCD2_HALF_OPEN"}]),
                json.dumps({"sales": ["客户", "KA客户"], "monetization": ["广告主"],
                            "finance": ["结算主体"]}, ensure_ascii=False),
            )
            counts["onto_entity_object"] = 1

            dim_rows = [
                ("dim://sales/sales_region", "sales_region", "销售大区", "sales", "CATEGORICAL",
                 dataset_uri("dim_enterprise_customer_scd2"), {"expr": "region_code"}, "LOW_LE_50K", True,
                 "销售大区编码（CN_EAST/CN_SOUTH），AS_WAS 历史拉链"),
                ("dim://sales/industry_lvl1", "industry_lvl1", "一级行业", "sales", "CATEGORICAL",
                 dataset_uri("dim_enterprise_customer_scd2"), {"expr": "industry_lvl1_code"}, "LOW_LE_50K", True,
                 "内部一级行业编码（IND_BEAUTY_04=化妆品及个护）"),
                ("dim://sales/core_customer", "core_customer", "核心客户", "sales",
                 "PREDEFINED_SEGMENT_FILTER", dataset_uri("dim_enterprise_customer_scd2"),
                 {"annual_contract_amount_gte": 1000000, "is_strategic_ka": 1}, "MEDIUM_PREFIX", False,
                 "【销售部】年度签约>=100万且在约的战略 KA"),
                ("dim://monetization/core_customer", "core_customer", "核心客户", "monetization",
                 "PREDEFINED_SEGMENT_FILTER", dataset_uri("dws_ad_billing_consume_d"),
                 {"avg_daily_ad_spend_30d_gte": 50000}, "MEDIUM_PREFIX", False,
                 "【商业化】近 30 天日均广告消耗>=5万且无风控违规"),
            ]
            await conn.executemany(
                "INSERT INTO data_agent_meta.onto_semantic_dimension "
                "(dim_uri, tenant_id, dim_code, dim_cn_name, domain_id, entity_uri, dim_type, dataset_uri, "
                " physical_expr_json, temporal_join_policy, snapshot_alignment_policy, cardinality_tier, "
                " value_index_enabled, rls_protected_column, business_definition, spec_hash) "
                "VALUES ($1,'default',$2,$3,$4,'entity://executive_cross_domain/customer',$5,$6,$7::jsonb,'AS_WAS',"
                " 'AS_WAS_SCD2_HALF_OPEN',$8,$9,$10,$11,$12)",
                [
                    (r[0], r[1], r[2], r[3], r[4], r[5], json.dumps(r[6], ensure_ascii=False), r[7],
                     r[8], r[0].startswith("dim://sales/sales_region"), r[9], _sha256(r[0]))
                    for r in dim_rows
                ],
            )
            counts["onto_semantic_dimension"] = len(dim_rows)

            metric_rows = _metric_rows()
            await conn.executemany(
                "INSERT INTO data_agent_meta.metric_definition "
                "(metric_uri, tenant_id, metric_code, metric_cn_name, domain_id, complexity_class, "
                " additivity_type, supported_grains, business_formula_doc, compiler_spec_yaml, spec_hash, "
                " sanity_bounds, certification_tier, not_ready_policy, owner_user_id, negative_evidence) "
                "VALUES ($1,'default',$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10,$11::jsonb,$12,$13,$14,$15::jsonb)",
                [
                    (r["metric_uri"], r["metric_code"], r["metric_cn_name"], r["domain_id"],
                     r["complexity_class"], r["additivity_type"], r["supported_grains"],
                     r["business_formula_doc"], r["compiler_spec_yaml"], r["spec_hash"],
                     r["sanity_bounds"], r["certification_tier"], r["not_ready_policy"],
                     r["owner_user_id"], r["negative_evidence"])
                    for r in metric_rows
                ],
            )
            counts["metric_definition"] = len(metric_rows)

            bridge = ontology().reconciliation_bridges[0]
            await conn.execute(
                "INSERT INTO data_agent_meta.metric_reconciliation_bridge "
                "(bridge_id, tenant_id, metric_concept_name, left_metric_uri, right_metric_uri, "
                " time_axis_alignment_rule, bridge_equation_json, diff_component_uris, max_residual_ratio, "
                " explanation_template) "
                "VALUES ($1,'default',$2,$3,$4,$5::jsonb,$6::jsonb,$7::jsonb,0.001,$8)",
                bridge.bridge_id, bridge.concept_name, bridge.left_metric, bridge.right_metric,
                json.dumps({"alignment_period_grain": "MONTH",
                            "alignment_dimension": "accounting_period_month"}, ensure_ascii=False),
                json.dumps({"equation": bridge.bridge_equation.strip()}, ensure_ascii=False),
                json.dumps(list(bridge.diff_component_uris), ensure_ascii=False),
                "销售净收入 {{sales_val}} → 财务净收入 {{fin_val}}，残差 {{residual_pct}}",
            )
            counts["metric_reconciliation_bridge"] = 1
    finally:
        await conn.close()
    return counts


async def verify_gravitino(settings: RuntimeSettings) -> dict[str, Any]:
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        resp = await client.get(
            f"{settings.gravitino_url}/api/metalakes/{settings.gravitino_metalake}/catalogs"
        )
        resp.raise_for_status()
        payload = resp.json()
    names = sorted(c.get("name", "") for c in payload.get("identifiers", payload.get("catalogs", [])))
    return {"catalogs": names}


async def run_all(settings: RuntimeSettings | None = None, seed: int | None = None) -> dict[str, Any]:
    s = settings or runtime_settings()
    dataset = build_dataset(seed) if seed is not None else build_dataset()
    doris = await load_doris(s, dataset)
    mysql = await load_mysql(s, dataset)
    postgres = await seed_postgres(s, dataset)
    gravitino = await verify_gravitino(s)
    return {
        "rng_seed": dataset.meta["rng_seed"],
        "doris": doris,
        "mysql": mysql,
        "postgres": postgres,
        "gravitino": gravitino,
    }


__all__ = ["IDENTITIES", "load_doris", "load_mysql", "run_all", "seed_postgres", "verify_gravitino"]
