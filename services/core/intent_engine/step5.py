"""Step 5：签发封闭判别联合体 DSL v3（仅引用 Step 1/3 已验 ID）。"""

from __future__ import annotations

from contracts.intent_dsl_v3 import (
    BoundFilter,
    CanonicalQueryPlan,
    CompositeSubtaskPlan,
    CounterfactualBaselineVsSimulated,
    CounterfactualThresholdCrossing,
    HavingPredicate,
    LineageWatermark,
    MetricQueryPlan,
    PerMetricTimeBinding,
    PredicateAndOr,
    PredicateComparison,
    PredicateNode,
    PredicateNotExists,
    SortLimit,
    Step2IntentSlots,
    Step3OntologyGrounding,
    Step4DisambiguationGate,
    WeightOverride,
    WhatIfSimulationPlan,
)
from contracts.ontology_and_dag import normalize_weights

from .errors import IntentEngineError
from .ontology_index import OntologyIndex

_COMPARISON_OPERATORS = {
    "EQ", "NEQ", "IN", "NOT_IN", "GT", "GTE", "LT", "LTE", "BETWEEN", "IS_NULL", "IS_NOT_NULL"
}
_COUPON_TYPE_DIM = "dim://sales/coupon_type"


def sign_plan(
    *,
    query: str,
    slots: Step2IntentSlots,
    grounding: Step3OntologyGrounding,
    gate: Step4DisambiguationGate,
    anchors,
    index: OntologyIndex,
) -> CanonicalQueryPlan | None:
    if gate.gate_decision != "AUTO_LOCKED":
        return None
    if not anchors:
        raise IntentEngineError("ERR_MISSING_TIME_ANCHOR", "AUTO_LOCKED 必须有时间锚点", http_status=400)

    allowed = [c for c in grounding.metric_candidates if c.score_breakdown.mls_permission_allowed]
    allowed.sort(key=lambda c: (-c.prior_score, c.candidate_id))
    if not allowed:
        return None

    where = _build_where(grounding)
    health_uri = index.dag.metric_uri

    if slots.primary_intent == "WHAT_IF_WEIGHT_SIMULATION":
        target = next((c for c in allowed if c.metric_uri == health_uri), None)
        if target is None:
            raise IntentEngineError(
                "ERR_WEIGHT_OVERRIDE_UNSUPPORTED_METRIC",
                "v1 权重模拟仅支持核心商户综合健康度指标",
                guidance={"supported_metric_uri": health_uri},
            )
        return _what_if_plan(
            query=query,
            slots=slots,
            grounding=grounding,
            anchor=anchors[0],
            target=target,
            where=where,
            index=index,
        )

    if slots.domain_intent == "MULTI_DOMAIN_COMPARE":
        selected = _one_per_domain(allowed)
    elif gate.locked_domain_id is not None:
        domain_candidates = [c for c in allowed if c.domain_id == gate.locked_domain_id]
        top_score = max(c.prior_score for c in domain_candidates)
        selected = [c for c in domain_candidates if c.prior_score == top_score]
    else:
        selected = allowed[:1]

    if not selected:
        return None

    if len(anchors) > 1 and slots.primary_intent != "GUIDED_DISCOVERY":
        sub_plans = tuple(
            _metric_plan(
                plan_metrics=_dedupe_metrics(selected),
                anchor=anchor,
                where=where,
                grounding=grounding,
                index=index,
                slots=slots,
                query=query,
            )
            for anchor in anchors[:4]
        )
        return CompositeSubtaskPlan(
            plan_type="COMPOSITE_SUBTASK_PLAN", dsl_version="3.0", sub_plans=sub_plans
        )

    return _metric_plan(
        plan_metrics=_dedupe_metrics(selected),
        anchor=anchors[0],
        where=where,
        grounding=grounding,
        index=index,
        slots=slots,
        query=query,
    )


# --------------------------------------------------------------------------


def _dedupe_metrics(candidates) -> list:
    seen: set[str] = set()
    selected = []
    for candidate in candidates:
        if candidate.metric_uri in seen:
            continue
        seen.add(candidate.metric_uri)
        selected.append(candidate)
    return selected


def _one_per_domain(candidates) -> list:
    selected = {}
    for candidate in candidates:
        selected.setdefault(candidate.domain_id, candidate)
    return list(selected.values())


def _metric_plan(
    *,
    plan_metrics: list,
    anchor,
    where: PredicateNode | None,
    grounding: Step3OntologyGrounding,
    index: OntologyIndex,
    slots: Step2IntentSlots,
    query: str,
) -> MetricQueryPlan:
    metric_uris = tuple(candidate.metric_uri for candidate in plan_metrics)
    per_metric_time = tuple(
        _per_metric_time(index, metric_uri, anchor) for metric_uri in metric_uris
    )
    domain = plan_metrics[0].domain_id
    group_dims = tuple(
        dim.dim_binding_id for dim in grounding.bound_dimensions if dim.domain_id == domain
    )
    segments = tuple(
        seg.segment_binding_id for seg in grounding.bound_segments if seg.domain_id == domain
    )
    sort_limit = None
    if slots.primary_intent == "MULTI_DIM_DRILL_DOWN" and group_dims:
        sort_limit = SortLimit(
            order_by=(
                {
                    "dim_binding_id": group_dims[0],
                    "direction": "ASC",
                },
            ),
            limit=50,
        )
    having = _having_predicates(slots, query, index)
    return MetricQueryPlan(
        plan_type="METRIC_QUERY_PLAN",
        dsl_version="3.0",
        metric_candidate_refs=tuple(candidate.candidate_id for candidate in plan_metrics),
        locked_metrics=metric_uris,
        group_by_dim_refs=group_dims,
        segment_refs=segments,
        per_metric_time=per_metric_time,
        where_predicates=where,
        having_predicates=having,
        sort_limit=sort_limit,
        lineage_watermark=_lineage(index, metric_uris, grounding),
    )


def _what_if_plan(
    *,
    query: str,
    slots: Step2IntentSlots,
    grounding: Step3OntologyGrounding,
    anchor,
    target,
    where: PredicateNode | None,
    index: OntologyIndex,
) -> WhatIfSimulationPlan:
    contract = index.weight_contract
    overrides = {
        override.weight_code: override.target_value
        for override in grounding.bound_weight_overrides
    }
    if not overrides:
        raise IntentEngineError("ERR_WEIGHT_OVERRIDE_REQUIRED", "权重模拟至少需要一个合法覆盖键")
    effective = normalize_weights(
        overrides,
        contract.default_weights,
        allowed_codes=contract.allowed_weight_codes,
        tolerance_epsilon=contract.tolerance_epsilon,
    )
    domain = target.domain_id
    group_dims = tuple(
        dim.dim_binding_id for dim in grounding.bound_dimensions if dim.domain_id == domain
    )
    segments = tuple(
        seg.segment_binding_id for seg in grounding.bound_segments if seg.domain_id == domain
    )
    defined_having = [h for h in slots.raw_having_mentions if h.is_defined_numeric_literal]
    counterfactual = None
    having_predicates: tuple[HavingPredicate, ...] = ()
    if defined_having:
        item = defined_having[0]
        threshold = float(item.numeric_literal or 0.0)
        source = "USER_EXPLICIT" if item.raw_threshold_phrase in query else "CLARIFIED_BY_USER"
        direction = "DROP_BELOW" if item.operator in ("LT", "LTE", "DROP_BELOW") else "RISE_ABOVE"
        counterfactual = CounterfactualThresholdCrossing(
            mode="THRESHOLD_CROSSING",
            crossing_direction=direction,
            threshold_value=threshold,
            threshold_source=source,
        )
        having_predicates = (
            HavingPredicate(
                metric_uri=target.metric_uri,
                operator="LT" if direction == "DROP_BELOW" else "GT",
                threshold_value=threshold,
                threshold_source=source,
            ),
        )
    else:
        counterfactual = CounterfactualBaselineVsSimulated(
            mode="BASELINE_VS_SIMULATED", crossing_direction="NONE"
        )
    return WhatIfSimulationPlan(
        plan_type="WHAT_IF_SIMULATION_PLAN",
        dsl_version="3.0",
        target_metric_candidate_ref=target.candidate_id,
        target_metric_uri=target.metric_uri,
        group_by_dim_refs=group_dims,
        segment_refs=segments,
        per_metric_time=(_per_metric_time(index, target.metric_uri, anchor),),
        where_predicates=where,
        weight_overrides=tuple(
            WeightOverride(weight_code=code, target_value=value) for code, value in overrides.items()
        ),
        normalization_policy="PROPORTIONAL_RENORMALIZE",
        counterfactual_spec=counterfactual,
        having_predicates=having_predicates,
        sort_limit=SortLimit(order_by=({"field": "sim_score", "direction": "DESC"},), limit=100),
        lineage_watermark=_lineage(
            index,
            (target.metric_uri,),
            grounding,
            applied_weights=effective,
        ),
    )


def _per_metric_time(index: OntologyIndex, metric_uri: str, anchor) -> PerMetricTimeBinding:
    if index.catalog.is_dag_metric(metric_uri):
        time_dimension = index.dag.time_dimension
        not_ready_policy = "ABSTAIN_NULL"
    else:
        metric = index.catalog.metric(metric_uri)
        time_dimension = metric.time_dimension
        not_ready_policy = metric.effective_not_ready_policy
    return PerMetricTimeBinding(
        metric_uri=metric_uri,
        time_anchor_id=anchor.anchor_id,
        time_dimension=time_dimension,
        start_date=anchor.start_date,
        end_date=anchor.end_date,
        grain=anchor.grain,
        calendar_type=anchor.calendar_type,
        comparison_offset=anchor.comparison_offset,
        mtd_aligned=anchor.mtd_aligned,
        not_ready_policy=not_ready_policy,  # type: ignore[arg-type]
    )


def _build_where(grounding: Step3OntologyGrounding) -> PredicateNode | None:
    comparisons: list[PredicateNode] = []
    not_exists_filters = [
        bound for bound in grounding.bound_filters if bound.operator == "NOT_EXISTS"
    ]
    auxiliary = {
        bound.filter_binding_id: bound
        for bound in grounding.bound_filters
        if bound.dim_uri == _COUPON_TYPE_DIM
    }
    for bound in grounding.bound_filters:
        if bound.operator == "NOT_EXISTS" or bound.dim_uri == _COUPON_TYPE_DIM:
            continue
        if bound.operator in _COMPARISON_OPERATORS:
            comparisons.append(_comparison_node(bound))
    for bound in not_exists_filters:
        coupon = next(iter(auxiliary.values()), None)
        event_predicate = (
            _comparison_node(coupon) if coupon is not None else _comparison_node(bound)
        )
        comparisons.append(
            PredicateNotExists(
                node_type="NOT_EXISTS",
                filter_binding_id=bound.filter_binding_id,
                target_entity_uri="entity://executive_cross_domain/customer",
                event_dim_uri=bound.dim_uri,
                correlation_key="customer_id",
                event_predicate=event_predicate,
            )
        )
    if not comparisons:
        return None
    if len(comparisons) == 1:
        return comparisons[0]
    return PredicateAndOr(node_type="AND", children=tuple(comparisons))  # type: ignore[arg-type]


def _comparison_node(bound: BoundFilter) -> PredicateComparison:
    return PredicateComparison(
        node_type="COMPARISON",
        filter_binding_id=bound.filter_binding_id,
        dim_uri=bound.dim_uri,
        operator=bound.operator,
        verified_values=bound.verified_values,
    )


def _having_predicates(
    slots: Step2IntentSlots, query: str, index: OntologyIndex
) -> tuple[HavingPredicate, ...]:
    predicates: list[HavingPredicate] = []
    for having in slots.raw_having_mentions:
        if not having.is_defined_numeric_literal or having.numeric_literal is None:
            continue
        operator = having.operator if having.operator in ("GT", "GTE", "LT", "LTE", "EQ", "NEQ") else "LT"
        source = "USER_EXPLICIT" if having.raw_threshold_phrase in query else "CLARIFIED_BY_USER"
        predicates.append(
            HavingPredicate(
                metric_uri=index.dag.metric_uri,
                operator=operator,  # type: ignore[arg-type]
                threshold_value=float(having.numeric_literal),
                threshold_source=source,  # type: ignore[arg-type]
            )
        )
    return tuple(predicates)


def _lineage(
    index: OntologyIndex,
    metric_uris: tuple[str, ...],
    grounding: Step3OntologyGrounding,
    *,
    applied_weights: dict[str, float] | None = None,
) -> LineageWatermark:
    formulas: list[str] = []
    departments: list[str] = []
    for metric_uri in metric_uris:
        if index.catalog.is_dag_metric(metric_uri):
            formulas.append("权威骨架 LEFT JOIN + 缺省子分 + 权重比例重归一化")
            departments.append(index.dag.domain_id)
        else:
            metric = index.catalog.metric(metric_uri)
            formulas.append(metric.business_formula_doc)
            departments.append(metric.domain_id)
    temporal_mode = "AS_WAS" if grounding.bound_dimensions or grounding.bound_segments else "AS_IS"
    return LineageWatermark(
        department_name=" / ".join(dict.fromkeys(departments)),
        formula_summary="；".join(formulas),
        temporal_mode=temporal_mode,
        applied_effective_weights=applied_weights or {},
    )


__all__ = ["sign_plan"]
