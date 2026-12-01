"""SQLGlot 编译快照用例矩阵（快照哈希在 ``tests/fixtures/sql_compiler_snapshots.json``）。"""

from __future__ import annotations

from contracts.intent_dsl_v3 import (
    CounterfactualThresholdCrossing,
    LineageWatermark,
    ReconciliationBridgePlan,
    SortLimit,
    WeightOverride,
    WhatIfSimulationPlan,
)
from services.core.semantic_compiler import CompileInput, default_catalog

from tests.support import (
    all_scope_user,
    anchor,
    candidate,
    dim_binding,
    grounding,
    metric_plan,
    per_metric_time,
    scoped_user,
)

CATALOG = default_catalog()
SALES = "metric://sales/net_revenue@v1"
PAYMENT = "metric://sales/payment_collected@v1"
FINANCE = "metric://finance/net_revenue@v1"
INVENTORY = "metric://sales/sku_inventory_units@v1"
HEALTH = CATALOG.health_metric_uri


def build_cases() -> dict[str, tuple[CompileInput, str]]:
    cases: dict[str, tuple[CompileInput, str]] = {}
    sales = [candidate(CATALOG, "mc_1", SALES)]
    dims = [dim_binding("db_1", "dim://sales/sales_region")]

    cases["sales_east"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=sales, time_anchor=anchor()),
            security=scoped_user(),
            grounding=grounding(metrics=sales),
            anchors=(anchor(),),
        ),
        "doris",
    )
    cases["sales_all"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=sales, time_anchor=anchor()),
            security=all_scope_user(),
            grounding=grounding(metrics=sales),
            anchors=(anchor(),),
        ),
        "doris",
    )
    cases["sales_grouped_region"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=sales, time_anchor=anchor(), group_refs=("db_1",)),
            security=scoped_user(),
            grounding=grounding(metrics=sales, dims=dims),
            anchors=(anchor(),),
        ),
        "doris",
    )
    yoy = anchor(comparison="YOY")
    cases["sales_yoy"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=sales, time_anchor=yoy),
            security=all_scope_user(),
            grounding=grounding(metrics=sales),
            anchors=(yoy,),
        ),
        "doris",
    )
    multi = [
        candidate(CATALOG, "mc_1", SALES),
        candidate(CATALOG, "mc_2", "metric://monetization/net_revenue@v2"),
        candidate(CATALOG, "mc_3", FINANCE),
    ]
    cases["multi_domain_oct"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=multi, time_anchor=anchor()),
            security=all_scope_user(),
            grounding=grounding(metrics=multi),
            anchors=(anchor(),),
        ),
        "doris",
    )
    nov = anchor(start="2026-11-01", end="2026-11-30")
    finance = [candidate(CATALOG, "mc_1", FINANCE)]
    cases["finance_nov_not_ready"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=finance, time_anchor=nov),
            security=all_scope_user(),
            grounding=grounding(metrics=finance),
            anchors=(nov,),
        ),
        "doris",
    )
    payment = [candidate(CATALOG, "mc_1", PAYMENT)]
    cases["payment_grouped_region"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=payment, time_anchor=anchor(), group_refs=("db_1",)),
            security=all_scope_user(),
            grounding=grounding(metrics=payment, dims=dims),
            anchors=(anchor(),),
        ),
        "doris",
    )
    snapshot_day = anchor(start="2026-10-31", end="2026-10-31", grain="DAY")
    inventory = [candidate(CATALOG, "mc_1", INVENTORY)]
    cases["inventory_snapshot"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=inventory, time_anchor=snapshot_day),
            security=all_scope_user(),
            grounding=grounding(metrics=inventory),
            anchors=(snapshot_day,),
        ),
        "doris",
    )
    health = [candidate(CATALOG, "mc_1", HEALTH)]
    cases["health_baseline"] = (
        CompileInput(
            plan=metric_plan(CATALOG, candidates=health, time_anchor=anchor()),
            security=all_scope_user(),
            grounding=grounding(metrics=health),
            anchors=(anchor(),),
        ),
        "doris",
    )
    cases["health_baseline_mysql"] = (cases["health_baseline"][0], "mysql")
    what_if = WhatIfSimulationPlan(
        plan_type="WHAT_IF_SIMULATION_PLAN",
        dsl_version="3.0",
        target_metric_candidate_ref="mc_1",
        target_metric_uri=HEALTH,
        group_by_dim_refs=(),
        segment_refs=(),
        per_metric_time=(per_metric_time(CATALOG, HEALTH, anchor()),),
        where_predicates=None,
        weight_overrides=(WeightOverride(weight_code="w_service", target_value=0.4),),
        normalization_policy="PROPORTIONAL_RENORMALIZE",
        counterfactual_spec=CounterfactualThresholdCrossing(
            mode="THRESHOLD_CROSSING",
            crossing_direction="DROP_BELOW",
            threshold_value=60,
            threshold_source="CLARIFIED_BY_USER",
        ),
        having_predicates=(),
        sort_limit=SortLimit(order_by=({"field": "sim_score", "direction": "DESC"},), limit=100),
        lineage_watermark=LineageWatermark(
            department_name="sales",
            formula_summary="health",
            temporal_mode="AS_IS",
            applied_effective_weights={"w_growth": 0.28, "w_fulfillment": 0.2, "w_service": 0.4, "w_safety": 0.12},
        ),
    )
    cases["health_what_if"] = (
        CompileInput(
            plan=what_if,
            security=scoped_user(),
            grounding=grounding(metrics=health),
            anchors=(anchor(),),
        ),
        "doris",
    )
    bridge_candidates = [candidate(CATALOG, "mc_1", SALES), candidate(CATALOG, "mc_2", FINANCE)]
    bridge = ReconciliationBridgePlan(
        plan_type="RECONCILIATION_BRIDGE_PLAN",
        dsl_version="3.0",
        bridge_uri="bridge://finance/net_revenue_sales_to_finance@v1",
        left_metric_candidate_ref="mc_1",
        right_metric_candidate_ref="mc_2",
        left_metric_uri=SALES,
        right_metric_uri=FINANCE,
        per_metric_time=(
            per_metric_time(CATALOG, SALES, anchor()),
            per_metric_time(CATALOG, FINANCE, anchor()),
        ),
        where_predicates=None,
        max_residual_ratio=0.001,
        lineage_watermark=LineageWatermark(
            department_name="exec", formula_summary="bridge", temporal_mode="AS_IS", applied_effective_weights={}
        ),
    )
    cases["bridge"] = (
        CompileInput(
            plan=bridge,
            security=all_scope_user(),
            grounding=grounding(metrics=bridge_candidates),
            anchors=(anchor(),),
        ),
        "doris",
    )
    return cases


__all__ = ["build_cases"]
