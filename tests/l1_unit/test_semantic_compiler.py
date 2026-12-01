"""C3 编译器 + C4 Gate 1/2 的 L1 纯函数契约（无 DB）。"""

from __future__ import annotations

import pytest
import sqlglot
from contracts.intent_dsl_v3 import (
    PredicateComparison,
    PredicateNotExists,
)
from services.core.semantic_compiler import (
    CompileInput,
    CompileRejected,
    MaterializationCandidate,
    SemanticCompiler,
    default_catalog,
)
from services.core.verification_harness import (
    Gate2Expectations,
    GateFailure,
    PrivacyGroup,
    evaluate_privacy_groups,
    verify_compiled_sql,
)

from tests.support import (
    all_scope_user,
    anchor,
    candidate,
    compile_plan,
    dim_binding,
    filter_binding,
    grounding,
    metric_plan,
    scoped_user,
)

CATALOG = default_catalog()
SALES = "metric://sales/net_revenue@v1"
PAYMENT = "metric://sales/payment_collected@v1"
MONETIZATION = "metric://monetization/net_revenue@v2"
FINANCE = "metric://finance/net_revenue@v1"
INVENTORY = "metric://sales/sku_inventory_units@v1"
HEALTH = "metric://sales/merchant_comprehensive_health_score@v3"


def _sales_plan(*, dims=(), filters=(), where=None, security_user=None, dev=None):
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(
        CATALOG,
        candidates=candidates,
        time_anchor=anchor(),
        group_refs=tuple(d.dim_binding_id for d in dims),
        where=where,
    )
    ground = grounding(metrics=candidates, dims=dims, filters=filters)
    return compile_plan(plan, security=security_user or scoped_user(), ground=ground, anchors=[anchor()])


def test_compile_sales_net_revenue_invariants() -> None:
    bundle = _sales_plan()
    sql = bundle.sql
    assert "COALESCE(commercial_discount_amt, 0.0)" in sql
    assert "COALESCE(canceled_refund_amt, 0.0)" in sql
    assert "dt BETWEEN" in sql
    assert "sign_date BETWEEN" in sql
    assert "region_code IN" in sql
    assert "eff_end_dt IS NULL" in sql
    assert bundle.metric_readiness[SALES].status == "READY"
    assert bundle.certification_level == "CERTIFIED"
    assert bundle.rls_applied is True
    assert bundle.parameters["rls0"] == "CN_EAST"
    assert bundle.engine_id == "doris_prod_01"


def test_rls_only_inside_from_subquery_for_grouped_query() -> None:
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    bundle = _sales_plan(dims=dims)
    ast = sqlglot.parse_one(bundle.sql, read="doris")
    placeholders = [p for p in ast.find_all(sqlglot.exp.Placeholder) if p.name == "rls0"]
    assert placeholders
    for placeholder in placeholders:
        node = placeholder
        inside_from = False
        while node.parent is not None:
            node = node.parent
            if (
                isinstance(node, sqlglot.exp.Select)
                and isinstance(node.parent, sqlglot.exp.Subquery)
                and isinstance(node.parent.parent, (sqlglot.exp.From, sqlglot.exp.Join))
            ):
                inside_from = True
                break
        assert inside_from
    assert "GROUP BY d.region_code" in bundle.sql


def test_scd2_half_open_interval_shape() -> None:
    bundle = _sales_plan(dims=[dim_binding("db_1", "dim://sales/sales_region")])
    assert "f.sign_date >= d.eff_start_dt" in bundle.sql
    assert "(d.eff_end_dt IS NULL OR f.sign_date < d.eff_end_dt)" in bundle.sql


def test_dual_dialect_and_clickhouse_snapshot_parse() -> None:
    for dialect in ("doris", "mysql", "clickhouse"):
        bundle = _sales_plan(security_user=all_scope_user())
        compiler = SemanticCompiler()
        result = compiler.compile(
            __import__("services.core.semantic_compiler", fromlist=["CompileInput"]).CompileInput(
                plan=metric_plan(CATALOG, candidates=[candidate(CATALOG, "mc_1", SALES)], time_anchor=anchor()),
                security=all_scope_user(),
                grounding=grounding(metrics=[candidate(CATALOG, "mc_1", SALES)]),
                anchors=(anchor(),),
            ),
            dialect=dialect,
        )
        assert sqlglot.parse_one(result.sql, read=dialect) is not None
        assert bundle.sql


def test_symmetric_preaggregation_cte_avoids_fanout() -> None:
    candidates = [
        candidate(CATALOG, "mc_1", SALES),
        candidate(CATALOG, "mc_2", PAYMENT),
    ]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    plan = metric_plan(
        CATALOG,
        candidates=candidates,
        time_anchor=anchor(),
        group_refs=("db_1",),
    )
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates, dims=dims),
        anchors=[anchor()],
    )
    assert bundle.sql.count("dws.dws_sales_contract_daily") == 1
    assert bundle.sql.count("dwd.dwd_contract_payment_di") == 1
    assert "FULL OUTER JOIN" in bundle.sql


def test_not_exists_anti_join_shape() -> None:
    not_exists = PredicateNotExists(
        node_type="NOT_EXISTS",
        filter_binding_id="fb_1",
        target_entity_uri="entity://executive_cross_domain/customer",
        event_dim_uri="dim://sales/anniversary_coupon_redemption",
        correlation_key="customer_id",
        event_predicate=PredicateComparison(
            node_type="COMPARISON",
            filter_binding_id="fb_2",
            dim_uri="dim://sales/coupon_type",
            operator="EQ",
            verified_values="ANNIV",
        ),
    )
    filters = [
        filter_binding("fb_1", "dim://sales/anniversary_coupon_redemption", operator="NOT_EXISTS", value="周年"),
        filter_binding("fb_2", "dim://sales/coupon_type", value="ANNIV"),
    ]
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor(), where=not_exists)
    bundle = compile_plan(
        plan,
        security=scoped_user(),
        ground=grounding(metrics=candidates, filters=filters),
        anchors=[anchor()],
    )
    assert "NOT EXISTS" in bundle.sql
    assert "coupon_type = " in bundle.sql
    assert "coupon_type <>" not in bundle.sql


def test_semi_additive_cross_period_sum_is_rejected_with_guidance() -> None:
    candidates = [candidate(CATALOG, "mc_1", INVENTORY)]
    plan = metric_plan(
        CATALOG,
        candidates=candidates,
        time_anchor=anchor(start="2026-10-01", end="2026-10-30", grain="DAY"),
    )
    with pytest.raises(CompileRejected) as excinfo:
        compile_plan(
            plan,
            security=all_scope_user(),
            ground=grounding(metrics=candidates),
            anchors=[anchor(start="2026-10-01", end="2026-10-30", grain="DAY")],
        )
    assert excinfo.value.code == "ERR_SEMI_ADDITIVE_CROSS_PERIOD_SUM"
    assert excinfo.value.guidance["recommended_mode"] == "PERIOD_END_SNAPSHOT"


def test_semi_additive_single_day_compiles_as_snapshot() -> None:
    candidates = [candidate(CATALOG, "mc_1", INVENTORY)]
    snapshot_anchor = anchor(start="2026-10-31", end="2026-10-31", grain="DAY")
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=snapshot_anchor)
    bundle = compile_plan(
        plan, security=all_scope_user(), ground=grounding(metrics=candidates), anchors=[snapshot_anchor]
    )
    assert "stat_date = " in bundle.sql
    assert "SUM(COALESCE(stock_units, 0))" in bundle.sql


def test_rt05_finance_open_period_abstains_null() -> None:
    candidates = [candidate(CATALOG, "mc_1", FINANCE)]
    nov = anchor(start="2026-11-01", end="2026-11-30")
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=nov)
    bundle = compile_plan(plan, security=all_scope_user(), ground=grounding(metrics=candidates), anchors=[nov])
    readiness = bundle.metric_readiness[FINANCE]
    assert readiness.status == "DATA_NOT_READY"
    assert readiness.value_policy == "ABSTAIN_NULL"
    assert readiness.reason_code == "FINANCE_PERIOD_OPEN"
    assert "CAST(NULL AS DECIMAL(24,6))" in bundle.sql
    assert "ads.ads_fin_recognized_revenue_m" not in bundle.sql
    assert bundle.certification_level == "PARTIAL_NOT_READY"


def test_materialization_pruning_four_gates_and_fallback() -> None:
    correct = CATALOG.metric_spec_hash(SALES)
    good = MaterializationCandidate(
        materialization_id="dws.mv_sales_net_revenue_m",
        dataset_table="dws.dws_sales_contract_daily",
        spec_hash=correct,
        additivity="ADDITIVE",
        watermark="2026-11-01T02:30:00",
        dqc_status="PASSED",
        grain=("sign_date",),
    )
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor())
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates),
        anchors=[anchor()],
        compiler=SemanticCompiler(materializations=[good]),
    )
    assert "dws.mv_sales_net_revenue_m" in bundle.sql
    assert bundle.pruning[0].accepted is True

    stale = MaterializationCandidate(
        materialization_id="dws.mv_stale_m",
        dataset_table="dws.dws_sales_contract_daily",
        spec_hash="0" * 64,
        additivity="ADDITIVE",
        watermark="2026-11-01T02:30:00",
        dqc_status="PASSED",
        grain=("sign_date",),
    )
    bundle2 = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates),
        anchors=[anchor()],
        compiler=SemanticCompiler(materializations=[stale]),
    )
    assert bundle2.pruning[0].fallback_code == "MV_PRUNE_FALLBACK"
    assert "MV_PRUNE_FALLBACK" in bundle2.degradations
    assert "dws.dws_sales_contract_daily" in bundle2.sql


def test_rls_unsupported_dataset_is_gate1_rejected() -> None:
    candidates = [candidate(CATALOG, "mc_1", MONETIZATION)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor())
    with pytest.raises(GateFailure) as excinfo:
        compile_plan(
            plan,
            security=scoped_user(),
            ground=grounding(metrics=candidates),
            anchors=[anchor()],
        )
    assert excinfo.value.code == "ERR_RLS_UNSUPPORTED_DATASET"


def test_privacy_k_anonymity_having_for_sensitive_grouped_metric() -> None:
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    bundle = _sales_plan(dims=dims)
    assert "HAVING COUNT(DISTINCT f.customer_id)" in bundle.sql
    k_values = {value for name, value in bundle.parameters.items() if value in (5, 10)}
    assert 5 in k_values


def test_gate2_blocks_rls_outer_where_leak() -> None:
    sql = (
        "SELECT SUM(pay_amount) FROM dwd.dwd_contract_payment_di f "
        "WHERE region_code IN (:rls0) AND pay_date BETWEEN :p0 AND :p1"
    )
    report = verify_compiled_sql(
        sql,
        expectations=Gate2Expectations(
            rls_placeholder_names=("rls0",),
            partition_columns=("pay_date",),
        ),
    )
    assert report.ok is False
    assert any(v.code == "ERR_RLS_OUTER_WHERE_LEAK" for v in report.violations)


def test_gate2_blocks_missing_partition_and_nullable_without_coalesce() -> None:
    sql = "SELECT SUM(refund_amount) FROM dwd.dwd_trade_order_detail_di"
    report = verify_compiled_sql(
        sql,
        expectations=Gate2Expectations(
            partition_columns=("dt",),
            nullable_columns=frozenset({"refund_amount"}),
        ),
    )
    codes = {violation.code for violation in report.violations}
    assert "ERR_MISSING_PARTITION_PREDICATE" in codes
    assert "ERR_NULLABLE_COLUMN_WITHOUT_COALESCE" in codes


def test_gate2_blocks_negated_anti_join() -> None:
    sql = (
        "SELECT SUM(pay_amount) FROM dwd.dwd_contract_payment_di "
        "WHERE pay_date BETWEEN :p0 AND :p1 AND coupon_type <> :p2"
    )
    report = verify_compiled_sql(
        sql,
        expectations=Gate2Expectations(
            anti_join_columns=("customer_id",),
            anti_join_event_columns=("coupon_type",),
        ),
    )
    codes = {violation.code for violation in report.violations}
    assert "ERR_ANTI_JOIN_NOT_NOT_EXISTS" in codes
    assert "ERR_ANTI_JOIN_NEGATED_PREDICATE" in codes


def test_rt14_privacy_guards_k_anonymity_and_dominance() -> None:
    small = evaluate_privacy_groups(
        [PrivacyGroup("T_SMALL_L2", (1.0, 1.0, 1.0, 1.0))], privacy_class="L2"
    )
    assert small[0].allowed is False
    assert "K_ANONYMITY_VIOLATION" in small[0].reason
    salary8 = evaluate_privacy_groups(
        [PrivacyGroup("T_SAL_8", tuple(1.0 for _ in range(8)))], privacy_class="L4"
    )
    assert salary8[0].allowed is False
    assert "k=10" in salary8[0].reason
    dominant = evaluate_privacy_groups(
        [PrivacyGroup("T_DOM", (8.6, *(0.1555 for _ in range(9))))], privacy_class="L4"
    )
    assert dominant[0].allowed is False
    assert "DOMINANCE_RULE_VIOLATION" in dominant[0].reason


def _compile_variant(uri: str, time_anchor, *, dialect: str, extra=None):
    candidates = [candidate(CATALOG, "mc_1", uri)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=time_anchor)
    compiler = SemanticCompiler()
    from services.core.semantic_compiler import CompileInput

    return compiler.compile(
        CompileInput(plan=plan, security=all_scope_user(), grounding=grounding(metrics=candidates), anchors=(time_anchor,)),
        dialect=dialect,
    )


def test_compiler_matrix_at_least_fifty_plans_parse_on_both_dialects() -> None:
    metrics = [uri for uri in CATALOG.metric_uris() if uri != HEALTH]
    anchors = [anchor(), anchor(start="2026-10-31", end="2026-10-31", grain="DAY")]
    compiled = 0
    for uri in metrics:
        metric = CATALOG.metric(uri)
        for time_anchor in anchors:
            if metric.additivity == "SEMI_ADDITIVE" and time_anchor.start_date != time_anchor.end_date:
                continue
            for dialect in ("doris", "mysql"):
                bundle = _compile_variant(uri, time_anchor, dialect=dialect)
                sqlglot.parse_one(bundle.sql, read=dialect)
                compiled += 1
    for offset in ("YOY", "MOM", "WOW", "DOD"):
        for dialect in ("doris", "mysql"):
            time_anchor = anchor(comparison=offset)
            bundle = _compile_variant(SALES, time_anchor, dialect=dialect)
            sqlglot.parse_one(bundle.sql, read=dialect)
            compiled += 1
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    for uri in (SALES, PAYMENT):
        for time_anchor in (anchor(),):
            for dialect in ("doris", "mysql"):
                candidates = [candidate(CATALOG, "mc_1", uri)]
                plan = metric_plan(
                    CATALOG, candidates=candidates, time_anchor=time_anchor, group_refs=("db_1",)
                )
                from services.core.semantic_compiler import CompileInput

                bundle = SemanticCompiler().compile(
                    CompileInput(
                        plan=plan,
                        security=all_scope_user(),
                        grounding=grounding(metrics=candidates, dims=dims),
                        anchors=(time_anchor,),
                    ),
                    dialect=dialect,
                )
                sqlglot.parse_one(bundle.sql, read=dialect)
                compiled += 1
    assert compiled >= 50


def test_sql_compiler_snapshot_regression() -> None:
    import hashlib
    import json

    from services.core.config import repo_root
    from services.core.semantic_compiler import SemanticCompiler

    from tests.compiler_cases import build_cases

    snapshots = json.loads(
        (repo_root() / "tests" / "fixtures" / "sql_compiler_snapshots.json").read_text(encoding="utf-8")
    )
    cases = build_cases()
    assert set(snapshots) == set(cases)
    for name, (compile_input, dialect) in cases.items():
        bundle = SemanticCompiler().compile(compile_input, dialect=dialect)
        digest = hashlib.sha256(bundle.sql.encode("utf-8")).hexdigest()
        assert digest == snapshots[name]["sql_sha256"], f"SQL snapshot 漂移: {name}"
        assert dialect == snapshots[name]["dialect"]


def test_harness_can_be_imported_standalone() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-c", "import services.core.verification_harness; print('ok')"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_health_filter_is_applied_and_brand_filter_rejected() -> None:
    from contracts.intent_dsl_v3 import PredicateComparison
    from services.core.semantic_compiler import CompileRejected

    health = [candidate(CATALOG, "mc_1", HEALTH)]
    industry_filter = filter_binding("fb_1", "dim://sales/industry_lvl1", value="IND_BEAUTY_04")
    where = PredicateComparison(
        node_type="COMPARISON",
        filter_binding_id="fb_1",
        dim_uri="dim://sales/industry_lvl1",
        operator="EQ",
        verified_values="IND_BEAUTY_04",
    )
    plan = metric_plan(CATALOG, candidates=health, time_anchor=anchor(), where=where)
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=health, filters=[industry_filter]),
        anchors=[anchor()],
    )
    assert "w.industry_lvl1_name" in bundle.sql
    assert "化妆品及个护" in bundle.parameters.values()

    brand_filter = filter_binding("fb_2", "dim://sales/brand", value="Apple Inc.")
    brand_where = PredicateComparison(
        node_type="COMPARISON",
        filter_binding_id="fb_2",
        dim_uri="dim://sales/brand",
        operator="EQ",
        verified_values="Apple Inc.",
    )
    brand_plan = metric_plan(CATALOG, candidates=health, time_anchor=anchor(), where=brand_where)
    with pytest.raises(CompileRejected) as excinfo:
        compile_plan(
            brand_plan,
            security=all_scope_user(),
            ground=grounding(metrics=health, filters=[brand_filter]),
            anchors=[anchor()],
        )
    assert excinfo.value.code == "ERR_DAG_FILTER_UNSUPPORTED"


def test_health_grouping_and_unregistered_month_fail_closed() -> None:
    from services.core.semantic_compiler import CompileRejected

    health = [candidate(CATALOG, "mc_1", HEALTH)]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    grouped = metric_plan(CATALOG, candidates=health, time_anchor=anchor(), group_refs=("db_1",))
    with pytest.raises(CompileRejected) as excinfo:
        compile_plan(
            grouped,
            security=all_scope_user(),
            ground=grounding(metrics=health, dims=dims),
            anchors=[anchor()],
        )
    assert excinfo.value.code == "ERR_DAG_GROUPING_UNSUPPORTED"

    november = anchor(start="2026-11-01", end="2026-11-30")
    plan = metric_plan(CATALOG, candidates=health, time_anchor=november)
    bundle = compile_plan(
        plan, security=all_scope_user(), ground=grounding(metrics=health), anchors=[november]
    )
    assert bundle.metric_readiness[HEALTH].status == "DATA_NOT_READY"
    assert "WHERE 1 = 0" in bundle.sql
    assert bundle.certification_level == "PARTIAL_NOT_READY"


def test_all_not_ready_grouped_query_returns_empty_not_crash() -> None:
    from services.core.semantic_compiler import PartitionState

    readiness = __import__(
        "services.core.semantic_compiler", fromlist=["seed_readiness_snapshot"]
    ).seed_readiness_snapshot().with_state(
        PartitionState("dws_sales_contract_daily", "2026-10", None, "FAILED", "LOCKED")
    )
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor(), group_refs=("db_1",))
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates, dims=dims),
        anchors=[anchor()],
        compiler=SemanticCompiler(readiness=readiness),
    )
    assert bundle.metric_readiness[SALES].status == "DATA_NOT_READY"
    assert "WHERE 1 = 0" in bundle.sql


def test_materialization_uses_base_table_rls_for_scoped_users() -> None:
    correct = CATALOG.metric_spec_hash(SALES)
    mv = MaterializationCandidate(
        materialization_id="dws.mv_sales_net_revenue_m",
        dataset_table="dws.dws_sales_contract_daily",
        spec_hash=correct,
        additivity="ADDITIVE",
        watermark="2026-11-01T02:30:00",
        dqc_status="PASSED",
        grain=("sign_date",),
    )
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor())
    bundle = compile_plan(
        plan,
        security=scoped_user(),
        ground=grounding(metrics=candidates),
        anchors=[anchor()],
        compiler=SemanticCompiler(materializations=[mv]),
    )
    assert "dws.mv_sales_net_revenue_m" in bundle.sql
    assert bundle.pruning[0].accepted is True


def test_additive_materialization_wrong_grain_falls_back() -> None:
    mv = MaterializationCandidate(
        materialization_id="dws.mv_wrong_grain_m",
        dataset_table="dws.dws_sales_contract_daily",
        spec_hash=CATALOG.metric_spec_hash(SALES),
        additivity="ADDITIVE",
        watermark="2026-11-01T02:30:00",
        dqc_status="PASSED",
        grain=("stat_month",),
    )
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor())
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates),
        anchors=[anchor()],
        compiler=SemanticCompiler(materializations=[mv]),
    )
    assert bundle.pruning[0].accepted is False
    assert bundle.pruning[0].gate_results["additivity_compatible"] is False
    assert "MV_PRUNE_FALLBACK" in bundle.degradations


def test_anti_join_correlation_key_injection_is_rejected() -> None:
    from contracts.intent_dsl_v3 import PredicateComparison, PredicateNotExists

    malicious = PredicateNotExists(
        node_type="NOT_EXISTS",
        filter_binding_id="fb_1",
        target_entity_uri="entity://executive_cross_domain/customer",
        event_dim_uri="dim://sales/anniversary_coupon_redemption",
        correlation_key="customer_id = f.customer_id OR 1 = 1 OR ev.customer_id",
        event_predicate=PredicateComparison(
            node_type="COMPARISON",
            filter_binding_id="fb_2",
            dim_uri="dim://sales/coupon_type",
            operator="EQ",
            verified_values="ANNIV",
        ),
    )
    filters = [
        filter_binding("fb_1", "dim://sales/anniversary_coupon_redemption", operator="NOT_EXISTS", value="周年"),
        filter_binding("fb_2", "dim://sales/coupon_type", value="ANNIV"),
    ]
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor(), where=malicious)
    with pytest.raises(CompileRejected) as excinfo:
        compile_plan(
            plan,
            security=scoped_user(),
            ground=grounding(metrics=candidates, filters=filters),
            anchors=[anchor()],
        )
    assert excinfo.value.code == "ERR_INVALID_CORRELATION_KEY"


def test_composite_scoped_bundle_marks_rls_applied() -> None:
    import asyncio
    from datetime import date

    from services.core.intent_engine import IntentEngine, IntentRequest

    result = asyncio.run(
        IntentEngine(use_llm=False).run(
            IntentRequest(
                trace_id="trace-composite",
                query="2026年10月净收入同比；以及2026年9月销售净收入",
                security=scoped_user(),
                reference_date=date(2026, 11, 15),
            )
        )
    )
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    assert bundle.plan_type == "COMPOSITE_SUBTASK_PLAN"
    assert bundle.rls_applied is True


def test_customer_dimension_on_non_customer_fact_is_rejected() -> None:
    inventory = [candidate(CATALOG, "mc_1", INVENTORY)]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    snapshot_day = anchor(start="2026-10-31", end="2026-10-31", grain="DAY")
    plan = metric_plan(
        CATALOG, candidates=inventory, time_anchor=snapshot_day, group_refs=("db_1",)
    )
    with pytest.raises(CompileRejected) as excinfo:
        compile_plan(
            plan,
            security=all_scope_user(),
            ground=grounding(metrics=inventory, dims=dims),
            anchors=[snapshot_day],
        )
    assert excinfo.value.code == "ERR_DIMENSION_UNSUPPORTED_FOR_DATASET"


def test_non_grouped_sensitive_metric_is_suppressed_below_k() -> None:
    bundle = _sales_plan()
    assert "_entity_count" in bundle.sql
    assert "WHERE _entity_count >=" in bundle.sql
    assert 5 in bundle.parameters.values()


def test_rt12_watermark_restatement_forces_mv_prune_fallback() -> None:
    stale_watermark = MaterializationCandidate(
        materialization_id="dws.mv_before_restatement_m",
        dataset_table="dws.dws_sales_contract_daily",
        spec_hash=CATALOG.metric_spec_hash(SALES),
        additivity="ADDITIVE",
        watermark="2026-09-01T00:00:00",
        dqc_status="PASSED",
        grain=("sign_date",),
    )
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor())
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates),
        anchors=[anchor()],
        compiler=SemanticCompiler(materializations=[stale_watermark]),
    )
    assert bundle.pruning[0].accepted is False
    assert bundle.pruning[0].gate_results["watermark_ok"] is False
    assert "MV_PRUNE_FALLBACK" in bundle.degradations
    # 重述后必须走 base table，确保返回最新 watermark 数据
    assert "dws.dws_sales_contract_daily" in bundle.sql


def test_health_empty_readiness_snapshot_fails_closed() -> None:
    from services.core.semantic_compiler import InMemoryReadiness

    health = [candidate(CATALOG, "mc_1", HEALTH)]
    plan = metric_plan(CATALOG, candidates=health, time_anchor=anchor())
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=health),
        anchors=[anchor()],
        compiler=SemanticCompiler(readiness=InMemoryReadiness()),
    )
    assert bundle.metric_readiness[HEALTH].status == "DATA_NOT_READY"
    assert "WHERE 1 = 0" in bundle.sql


def test_mom_shift_uses_full_prior_month_with_month_end_alignment() -> None:
    """回归：MOM 前期区间不得被 min(day, 28) 截断（11 月→10 月必须含 10/29–10/31）。"""

    from datetime import date

    from services.core.semantic_compiler.compiler import _shift_period

    assert _shift_period(date(2026, 11, 1), date(2026, 11, 30), "MOM") == (
        date(2026, 10, 1),
        date(2026, 10, 31),
    )
    assert _shift_period(date(2026, 10, 1), date(2026, 10, 31), "MOM") == (
        date(2026, 9, 1),
        date(2026, 9, 30),
    )
    assert _shift_period(date(2026, 3, 1), date(2026, 3, 31), "MOM") == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )
    # 非整月窗口保持相对日偏移
    assert _shift_period(date(2026, 11, 9), date(2026, 11, 15), "MOM") == (
        date(2026, 10, 9),
        date(2026, 10, 15),
    )
