"""L1/L3 测试共用构造器（纯内存，无 DB / 无网络）。"""

from __future__ import annotations

from contracts.intent_dsl_v3 import (
    BoundDimension,
    BoundFilter,
    BoundSegment,
    BoundWeightOverride,
    LineageWatermark,
    MetricCandidate,
    MetricQueryPlan,
    PerMetricTimeBinding,
    ScoreBreakdown,
    Step3OntologyGrounding,
    TimeAnchor,
)
from contracts.receipt import PerMetricWatermarkInfo, VerifiableDataReceipt, make_receipt_id
from contracts.security import RlsOrgScope, UserSecurityContext
from services.core.semantic_compiler import CompileInput, SemanticCompiler, default_catalog


def scoped_user(
    user_id: str = "u_sales_east",
    *,
    domain: str = "sales",
    regions: tuple[str, ...] = ("CN_EAST",),
    clearance: int = 2,
    secondary: tuple[str, ...] = (),
) -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id=user_id,
        primary_dept_id=f"dept_{domain}",
        primary_domain_id=domain,
        sensitivity_clearance=clearance,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=regions),
        secondary_domains=secondary,
    )


def all_scope_user(
    user_id: str = "u_exec_ceo",
    *,
    domain: str = "executive_cross_domain",
    clearance: int = 4,
    secondary: tuple[str, ...] = ("sales", "monetization", "finance"),
) -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id=user_id,
        primary_dept_id=f"dept_{domain}",
        primary_domain_id=domain,
        sensitivity_clearance=clearance,
        rls_org_scope=RlsOrgScope(scope_mode="ALL"),
        secondary_domains=secondary,
    )


def anchor(
    *,
    anchor_id: str = "ta_1",
    start: str = "2026-10-01",
    end: str = "2026-10-31",
    grain: str = "MONTH",
    calendar: str = "NATURAL_CALENDAR",
    comparison: str = "NONE",
    mtd: bool = False,
) -> TimeAnchor:
    return TimeAnchor(
        anchor_id=anchor_id,
        raw_phrase=f"{start}..{end}",
        start_date=start,
        end_date=end,
        grain=grain,  # type: ignore[arg-type]
        calendar_type=calendar,  # type: ignore[arg-type]
        comparison_offset=comparison,  # type: ignore[arg-type]
        mtd_aligned=mtd,
        is_default_applied=False,
    )


def candidate(catalog, ref: str, metric_uri: str, *, score: float = 5.0, allowed: bool = True) -> MetricCandidate:
    return MetricCandidate(
        candidate_id=ref,
        raw_mention="测试指标",
        metric_uri=metric_uri,
        metric_spec_hash=catalog.metric_spec_hash(metric_uri),
        domain_id=(
            catalog.dag.domain_id if catalog.is_dag_metric(metric_uri) else catalog.metric(metric_uri).domain_id
        ),
        prior_score=score,
        score_breakdown=ScoreBreakdown(
            w1_dept_match=score,
            w2_explicit_hint=0.0,
            w3_dim_cooccurrence=0.0,
            mls_permission_allowed=allowed,
        ),
    )


def grounding(
    *,
    metrics=(),
    dims=(),
    segments=(),
    filters=(),
    weights=(),
) -> Step3OntologyGrounding:
    return Step3OntologyGrounding(
        metric_candidates=tuple(metrics),
        bound_dimensions=tuple(dims),
        bound_segments=tuple(segments),
        bound_filters=tuple(filters),
        bound_weight_overrides=tuple(weights),
    )


def dim_binding(ref: str, dim_uri: str, domain: str = "sales", mode: str = "AS_WAS") -> BoundDimension:
    return BoundDimension(
        dim_binding_id=ref,
        raw_mention=dim_uri.rsplit("/", 1)[-1],
        dim_uri=dim_uri,
        domain_id=domain,  # type: ignore[arg-type]
        temporal_join_mode=mode,  # type: ignore[arg-type]
    )


def segment_binding(ref: str, dim_uri: str, domain: str = "sales") -> BoundSegment:
    return BoundSegment(
        segment_binding_id=ref,
        raw_mention="核心客户",
        dim_uri=dim_uri,
        domain_id=domain,  # type: ignore[arg-type]
        snapshot_alignment_policy="AS_WAS_SCD2_HALF_OPEN",
    )


def filter_binding(
    ref: str,
    dim_uri: str,
    *,
    operator: str = "EQ",
    value="2026",
    value_type: str = "string",
    source: str = "EXACT_DICT_MATCH",
) -> BoundFilter:
    return BoundFilter(
        filter_binding_id=ref,
        dim_uri=dim_uri,
        operator=operator,  # type: ignore[arg-type]
        verified_values=value,
        value_type=value_type,  # type: ignore[arg-type]
        value_link_source=source,  # type: ignore[arg-type]
    )


def weight_binding(code: str, value: float, metric_uri: str | None = None) -> BoundWeightOverride:
    catalog = default_catalog()
    return BoundWeightOverride(
        target_metric_uri=metric_uri or catalog.health_metric_uri,
        weight_code=code,
        target_value=value,
    )


def per_metric_time(catalog, metric_uri: str, time_anchor: TimeAnchor) -> PerMetricTimeBinding:
    metric = None if catalog.is_dag_metric(metric_uri) else catalog.metric(metric_uri)
    return PerMetricTimeBinding(
        metric_uri=metric_uri,
        time_anchor_id=time_anchor.anchor_id,
        time_dimension=(
            catalog.dag.time_dimension if metric is None else metric.time_dimension
        ),
        start_date=time_anchor.start_date,
        end_date=time_anchor.end_date,
        grain=time_anchor.grain,
        calendar_type=time_anchor.calendar_type,
        comparison_offset=time_anchor.comparison_offset,
        mtd_aligned=time_anchor.mtd_aligned,
        not_ready_policy="ABSTAIN_NULL",
    )


def metric_plan(
    catalog,
    *,
    candidates,
    time_anchor: TimeAnchor,
    group_refs: tuple[str, ...] = (),
    segment_refs: tuple[str, ...] = (),
    where=None,
    sort_limit=None,
) -> MetricQueryPlan:
    return MetricQueryPlan(
        plan_type="METRIC_QUERY_PLAN",
        dsl_version="3.0",
        metric_candidate_refs=tuple(c.candidate_id for c in candidates),
        locked_metrics=tuple(c.metric_uri for c in candidates),
        group_by_dim_refs=group_refs,
        segment_refs=segment_refs,
        per_metric_time=tuple(
            per_metric_time(catalog, c.metric_uri, time_anchor) for c in candidates
        ),
        where_predicates=where,
        having_predicates=(),
        sort_limit=sort_limit,
        lineage_watermark=LineageWatermark(
            department_name="sales",
            formula_summary="test",
            temporal_mode="AS_WAS",
            applied_effective_weights={},
        ),
    )


def compile_plan(plan, *, security, ground: Step3OntologyGrounding, anchors, compiler=None):
    compiler = compiler or SemanticCompiler()
    return compiler.compile(
        CompileInput(plan=plan, security=security, grounding=ground, anchors=tuple(anchors))
    )


def fake_receipt(
    *,
    trace_id: str = "trace-fake",
    certification: str = "CERTIFIED",
    status: str = "DELIVERED",
    metric_uri: str = "metric://sales/net_revenue@v1",
    spec_hash: str = "a" * 64,
    safe_result_key: str = "b" * 64,
    watermark: str = "2026-11-01T02:30:00+08:00",
    tenant_id: str = "default",
    user_id: str = "u_sales_east",
) -> VerifiableDataReceipt:
    """插件单测用的最小可验证凭证（字段合法，便于断言）。"""
    result_hash = "c" * 64
    return VerifiableDataReceipt(
        receipt_id=make_receipt_id(
            trace_id=trace_id, safe_result_key=safe_result_key, result_hash=result_hash
        ),
        trace_id=trace_id,
        tenant_id=tenant_id,
        user_id=user_id,
        status=status,  # type: ignore[arg-type]
        certification_level=certification,  # type: ignore[arg-type]
        lane="L1_FAST_OLAP",
        spec_hash=spec_hash,
        result_hash=result_hash,
        per_metric_watermarks=(
            PerMetricWatermarkInfo(metric_uri=metric_uri, watermark=watermark, dqc_status="PASSED"),
        ),
        applied_rls_summary="SCOPED:CN_EAST",
        engine_id="doris_local_01",
        latency_ms=1,
        row_count=1,
        safe_result_key=safe_result_key,
    )


def sse_headers(user_id: str, trace_id: str, *, tenant_id: str = "default") -> dict[str, str]:
    """标准零信任请求头（Bearer dev 令牌 + 租户 + 追踪 + 幂等键）。"""
    return {
        "Authorization": f"Bearer dev:{user_id}",
        "X-Tenant-Id": tenant_id,
        "X-Request-Id": trace_id,
        "Idempotency-Key": f"idem-{trace_id}",
    }


def parse_sse_frames(text: str) -> list[tuple[str, dict]]:
    """解析 ``text/event-stream`` 响应为 ``(event, data)`` 序列。"""
    import json

    frames: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        if event is not None:
            frames.append((event, json.loads("\n".join(data_lines))))
    return frames


__all__ = [
    "all_scope_user",
    "anchor",
    "candidate",
    "compile_plan",
    "dim_binding",
    "fake_receipt",
    "filter_binding",
    "grounding",
    "metric_plan",
    "parse_sse_frames",
    "per_metric_time",
    "scoped_user",
    "segment_binding",
    "sse_headers",
    "weight_binding",
]
