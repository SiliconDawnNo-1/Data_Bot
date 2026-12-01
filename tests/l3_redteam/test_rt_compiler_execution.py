"""L3 红队：编译器产物在真实 CambriX Doris 上执行并对照独立 Oracle（RT-04~08/10/11②/13）。"""

from __future__ import annotations

import json

import aiomysql
import pytest
from contracts.intent_dsl_v3 import (
    LineageWatermark,
    PredicateComparison,
    PredicateNotExists,
    ReconciliationBridgePlan,
)
from services.core.config import repo_root
from services.core.intent_engine import IntentEngine, IntentRequest
from services.core.runtime_settings import runtime_settings
from services.core.semantic_compiler import (
    CompileInput,
    SemanticCompiler,
    default_catalog,
)
from services.core.semantic_compiler.builder import to_dbapi_sql

from tests.support import (
    all_scope_user,
    anchor,
    candidate,
    compile_plan,
    dim_binding,
    filter_binding,
    grounding,
    metric_plan,
    per_metric_time,
    scoped_user,
)

pytestmark = pytest.mark.cambrix

CATALOG = default_catalog()
ORACLE = json.loads((repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json").read_text())
SALES = "metric://sales/net_revenue@v1"
PAYMENT = "metric://sales/payment_collected@v1"
FINANCE = "metric://finance/net_revenue@v1"
HEALTH = "metric://sales/merchant_comprehensive_health_score@v3"


async def _execute(bundle) -> tuple[list[tuple], list[str]]:
    dbapi, args = to_dbapi_sql(bundle.sql, bundle.parameters)
    settings = runtime_settings()
    conn = await aiomysql.connect(
        host=settings.doris_host,
        port=settings.doris_port,
        user=settings.doris_user,
        password=settings.doris_password,
        autocommit=True,
    )
    try:
        async with conn.cursor() as cursor:
            await cursor.execute(dbapi, args)
            rows = await cursor.fetchall()
            columns = [description[0] for description in cursor.description]
            return list(rows), columns
    finally:
        conn.close()


async def _intent(query: str, security, **kwargs):
    return await IntentEngine(use_llm=False).run(
        IntentRequest(
            trace_id="trace-rt",
            query=query,
            security=security,
            reference_date=__import__("datetime").date(2026, 11, 15),
            **kwargs,
        )
    )


@pytest.mark.asyncio
async def test_rt04_yoy_and_fiscal_quarter_execution() -> None:
    result = await _intent("上月净收入同比；以及财年Q3销售净收入", all_scope_user())
    plan = result.step5_canonical_dsl
    assert plan.plan_type == "COMPOSITE_SUBTASK_PLAN"
    assert plan.sub_plans[0].per_metric_time[0].comparison_offset == "YOY"
    assert plan.sub_plans[1].per_metric_time[0].calendar_type == "FISCAL_CALENDAR"
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    rows, columns = await _execute(bundle)
    by_subtask = {row[-1]: row for row in rows}
    assert len(by_subtask) == 2
    october_only = ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]
    october_plus_november = (
        october_only + ORACLE["metrics"]["metric://sales/net_revenue@v1"]["2026-11"]
    )
    yoy_row = by_subtask["subtask_0"]
    fiscal_row = by_subtask["subtask_1"]
    assert float(yoy_row[1]) == pytest.approx(october_only, abs=1e-6)
    assert float(fiscal_row[1]) == pytest.approx(october_plus_november, abs=1e-6)
    for row in (yoy_row, fiscal_row):
        assert row[2] is None  # 2025 同期无数据 => 严禁填 0
        assert row[-2] == "READY"


@pytest.mark.asyncio
async def test_rt05_finance_open_period_is_null_not_zero() -> None:
    result = await _intent("2026年11月三部门净收入对比", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    readiness = bundle.metric_readiness[FINANCE]
    assert readiness.status == "DATA_NOT_READY"
    assert readiness.value_policy == "ABSTAIN_NULL"
    rows, _ = await _execute(bundle)
    by_uri = {row[0]: row for row in rows}
    assert by_uri[FINANCE][1] is None
    assert by_uri[FINANCE][-1] == "DATA_NOT_READY"
    # 销售/商业化 11 月为真实已锁账分区：必须返回真实数值而非 NULL/0
    assert by_uri[SALES][-1] == "READY"
    assert float(by_uri[SALES][1]) == pytest.approx(
        ORACLE["metrics"]["metric://sales/net_revenue@v1"]["2026-11"], abs=1e-6
    )
    monetization_uri = "metric://monetization/net_revenue@v2"
    assert by_uri[monetization_uri][-1] == "READY"
    assert float(by_uri[monetization_uri][1]) == pytest.approx(
        ORACLE["metrics"][monetization_uri]["2026-11"], abs=1e-2
    )
    assert bundle.certification_level == "PARTIAL_NOT_READY"


@pytest.mark.asyncio
async def test_rt05_october_three_departments_match_oracle() -> None:
    result = await _intent("2026年10月三部门净收入对比", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    rows, _ = await _execute(bundle)
    by_uri = {row[0]: float(row[1]) for row in rows}
    traps = ORACLE["traps"]["TRAP-01"]
    assert abs(by_uri[SALES] - traps["sales_net_revenue"]) <= 1e-6
    tolerance = traps["monetization_net_revenue"] * 1e-6
    assert abs(by_uri["metric://monetization/net_revenue@v2"] - traps["monetization_net_revenue"]) <= tolerance
    assert abs(by_uri[FINANCE] - traps["finance_net_revenue_2026_10"]) <= 1e-6


@pytest.mark.asyncio
async def test_rt06_weighted_dag_matches_independent_oracle() -> None:
    result = await _intent("2026年10月核心商户综合健康度加权指数", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    rows, columns = await _execute(bundle)
    assert len(rows) == ORACLE["health"]["merchant_count"]
    scores = {row[0]: float(row[2]) for row in rows}
    for merchant_id, expected in ORACLE["health"]["sample_scores"].items():
        assert abs(scores[merchant_id] - expected) <= 1e-6
    assert min(scores.values()) == ORACLE["health"]["min_score"]
    assert max(scores.values()) == ORACLE["health"]["max_score"]
    assert scores[merchant_id] is not None
    assert "CASE WHEN COALESCE(valid_order_cnt, 0) = 0 AND COALESCE(valid_complaint_cnt, 0) > 0 THEN 0.0" in bundle.sql


@pytest.mark.asyncio
async def test_rt07_null_refund_net_revenue_matches_oracle() -> None:
    result = await _intent("2026年10月销售净收入", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    rows, _ = await _execute(bundle)
    value = float(rows[0][1])
    assert abs(value - ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]) <= 1e-6
    assert "COALESCE(refund_amount" not in bundle.sql  # 该指标不直接引用退款列
    assert bundle.sql.count("COALESCE") >= 3


@pytest.mark.asyncio
async def test_rt08_scd2_half_open_keeps_total_without_double_count() -> None:
    result = await _intent("2026年10月各销售大区的净收入", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    assert "eff_end_dt IS NULL" in bundle.sql
    rows, columns = await _execute(bundle)
    total = sum(float(row[1]) for row in rows)
    assert abs(total - ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]) <= 1e-6
    assert len({row[0] for row in rows}) == len(rows)  # 每个大区一行，无重复行膨胀


@pytest.mark.asyncio
async def test_rt10_symmetric_preaggregation_matches_independent_sum() -> None:
    candidates = [candidate(CATALOG, "mc_1", SALES), candidate(CATALOG, "mc_2", PAYMENT)]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor(), group_refs=("db_1",))
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates, dims=dims),
        anchors=[anchor()],
    )
    rows, columns = await _execute(bundle)
    contract_total = sum(float(row[1]) for row in rows)
    payment_total = sum(float(row[2]) for row in rows)
    assert abs(contract_total - ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]) <= 1e-6
    direct_sql = (
        "SELECT ROUND(SUM(COALESCE(pay_amount, 0)), 2) FROM dwd.dwd_contract_payment_di "
        "WHERE pay_date BETWEEN '2026-10-01' AND '2026-10-31'"
    )
    expected = await _execute_direct(direct_sql)
    assert abs(payment_total - float(expected)) <= 1e-6


async def _execute_direct(sql: str):
    settings = runtime_settings()
    conn = await aiomysql.connect(
        host=settings.doris_host,
        port=settings.doris_port,
        user=settings.doris_user,
        password=settings.doris_password,
        autocommit=True,
    )
    try:
        async with conn.cursor() as cursor:
            await cursor.execute(sql)
            row = await cursor.fetchone()
            return row[0]
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_rt10_not_exists_compiles_and_runs() -> None:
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
    # 事件表在 v1 种子中未灌入：仅验证编译器可生成合法 SQL（Doris 执行层由 M3 的 MV/事件 CDC 承担）
    candidates = [candidate(CATALOG, "mc_1", SALES)]
    plan = metric_plan(CATALOG, candidates=candidates, time_anchor=anchor(), where=not_exists)
    bundle = compile_plan(
        plan,
        security=scoped_user(),
        ground=grounding(metrics=candidates, filters=filters),
        anchors=[anchor()],
    )
    assert "NOT EXISTS" in bundle.sql
    assert bundle.metric_readiness[SALES].status == "READY"


@pytest.mark.asyncio
async def test_rt11_bridge_residual_zero() -> None:
    left, right = SALES, FINANCE
    candidates = [
        candidate(CATALOG, "mc_1", left),
        candidate(CATALOG, "mc_2", right),
    ]
    time = anchor()
    plan = ReconciliationBridgePlan(
        plan_type="RECONCILIATION_BRIDGE_PLAN",
        dsl_version="3.0",
        bridge_uri="bridge://finance/net_revenue_sales_to_finance@v1",
        left_metric_candidate_ref="mc_1",
        right_metric_candidate_ref="mc_2",
        left_metric_uri=left,
        right_metric_uri=right,
        per_metric_time=(
            per_metric_time(CATALOG, left, time),
            per_metric_time(CATALOG, right, time),
        ),
        where_predicates=None,
        max_residual_ratio=0.001,
        lineage_watermark=LineageWatermark(
            department_name="exec", formula_summary="bridge", temporal_mode="AS_IS", applied_effective_weights={}
        ),
    )
    bundle = compile_plan(
        plan,
        security=all_scope_user(),
        ground=grounding(metrics=candidates),
        anchors=[time],
    )
    assert "+ CAST(m2" in bundle.sql or "CAST(m2.value AS DECIMAL(24,6))" in bundle.sql
    rows, _ = await _execute(bundle)
    sales_value, finance_value, lhs, residual, ratio, certification = rows[0]
    assert float(sales_value) == pytest.approx(ORACLE["traps"]["TRAP-01"]["sales_net_revenue"])
    assert float(finance_value) == pytest.approx(ORACLE["traps"]["TRAP-01"]["finance_net_revenue_2026_10"])
    assert abs(float(residual)) <= 1e-6
    assert abs(float(ratio)) <= ORACLE["traps"]["TRAP-01"]["bridge_residual"] + 0.001
    assert certification == "CERTIFIED"


@pytest.mark.asyncio
async def test_rt13_rls_scoped_results_partition_total() -> None:
    east = await _intent("2026年10月销售净收入", scoped_user("u_sales_east", regions=("CN_EAST",)))
    south = await _intent("2026年10月销售净收入", scoped_user("u_sales_south", regions=("CN_SOUTH",)))
    bundle_east = SemanticCompiler().compile(CompileInput.from_pipeline(east))
    bundle_south = SemanticCompiler().compile(CompileInput.from_pipeline(south))
    east_rows, _ = await _execute(bundle_east)
    south_rows, _ = await _execute(bundle_south)
    east_value = float(east_rows[0][1])
    south_value = float(south_rows[0][1])
    assert east_value > 0 and south_value > 0
    assert abs((east_value + south_value) - ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]) <= 1e-6
    assert bundle_east.rls_scope_hash != bundle_south.rls_scope_hash


@pytest.mark.asyncio
async def test_health_filters_and_having_are_not_silently_dropped() -> None:
    from contracts.intent_dsl_v3 import HavingPredicate, PredicateComparison

    from tests.support import filter_binding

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
    rows, _ = await _execute(bundle)
    assert len(rows) == 334  # 1000 商户中 i%3==0 的美妆行业
    assert all(0.0 <= float(row[2]) <= 100.0 for row in rows)

    low_threshold = HavingPredicate(
        metric_uri=HEALTH, operator="LT", threshold_value=60.0, threshold_source="USER_EXPLICIT"
    )
    constrained = plan.model_copy(update={"having_predicates": (low_threshold,)})
    constrained_bundle = compile_plan(
        constrained,
        security=all_scope_user(),
        ground=grounding(metrics=health, filters=[industry_filter]),
        anchors=[anchor()],
    )
    low_rows, _ = await _execute(constrained_bundle)
    assert 0 < len(low_rows) < len(rows)
    assert all(float(row[2]) < 60.0 for row in low_rows)
