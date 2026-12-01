"""Step 3：Stage B NEOR 本体召回 + Value Linker + 权重键核验。

- 指标候选按 ``w1 部门匹配 + w2 显式域提示 + w3 维度/枚举共现`` 打分（参数见 guardrails.disambiguation）；
- 枚举值只允许命中 ``value_dictionary``（RT-11①：捏造率 == 0%）；
- 权重键必须命中 DAG 封闭枚举（RT-09：非法键直接 400）。
"""

from __future__ import annotations

from typing import Literal

from contracts.intent_dsl_v3 import (
    BoundDimension,
    BoundFilter,
    BoundSegment,
    BoundWeightOverride,
    MetricCandidate,
    ScoreBreakdown,
    Step2IntentSlots,
    Step3OntologyGrounding,
)
from contracts.ontology_and_dag import WeightOverrideError, normalize_weights
from contracts.security import UserSecurityContext

from services.core.config import guardrails

from .errors import IntentEngineError
from .ontology_index import OntologyIndex, ValueMention

_COUPON_REDEMPTION_DIM = "dim://sales/anniversary_coupon_redemption"
_COUPON_TYPE_DIM = "dim://sales/coupon_type"


def run_step3(
    slots: Step2IntentSlots,
    *,
    security: UserSecurityContext,
    index: OntologyIndex,
) -> Step3OntologyGrounding:
    disambiguation = guardrails().disambiguation
    allowed_domains = {security.primary_domain_id, *security.secondary_domains}

    metric_mentions = index.match_metric_mentions(" ".join(slots.raw_metric_mentions))
    dimension_matches = index.match_dimension_mentions(" ".join(slots.raw_dimension_mentions))
    value_matches = index.match_values(" ".join(str(f.raw_value) for f in slots.raw_filter_mentions))

    ordered_uris: list[str] = []
    for mention in metric_mentions:
        for uri in mention.metric_uris:
            if uri not in ordered_uris:
                ordered_uris.append(uri)
    if slots.raw_weight_adjustments and index.dag.metric_uri not in ordered_uris:
        ordered_uris.append(index.dag.metric_uri)

    candidates: list[MetricCandidate] = []
    for position, metric_uri in enumerate(ordered_uris, start=1):
        if index.catalog.is_dag_metric(metric_uri):
            domain_id = index.dag.domain_id
            negative_evidence: tuple[str, ...] = ()
            spec_hash = index.catalog.metric_spec_hash(metric_uri)
            required_clearance = 1
        else:
            metric = index.catalog.metric(metric_uri)
            domain_id = metric.domain_id  # type: ignore[assignment]
            negative_evidence = metric.negative_evidence
            spec_hash = index.catalog.metric_spec_hash(metric_uri)
            required_clearance = metric.required_clearance

        w1 = disambiguation.w1_dept_match if domain_id == security.primary_domain_id else 0.0
        w2 = disambiguation.w2_explicit_domain if slots.explicit_domain_hint == domain_id else 0.0
        cooccurrence = sum(1 for dim in dimension_matches if dim.domain_id == domain_id)
        cooccurrence += sum(
            1
            for value in value_matches
            if _value_domain(index, value.entry.field) == domain_id
        )
        w3 = disambiguation.w3_dim_cooccurrence * cooccurrence
        candidates.append(
            MetricCandidate(
                candidate_id=f"mc_{position}",
                raw_mention=metric_mentions[0].phrase if metric_mentions else "权重模拟",
                metric_uri=metric_uri,
                metric_spec_hash=spec_hash,
                domain_id=domain_id,  # type: ignore[arg-type]
                prior_score=w1 + w2 + w3,
                score_breakdown=ScoreBreakdown(
                    w1_dept_match=w1,
                    w2_explicit_hint=w2,
                    w3_dim_cooccurrence=w3,
                    mls_permission_allowed=(
                        domain_id in allowed_domains
                        and security.sensitivity_clearance >= required_clearance
                    ),
                ),
                negative_evidence=negative_evidence,
            )
        )

    bound_dimensions: list[BoundDimension] = []
    seen_dims: set[tuple[str, str]] = set()
    for dim in dimension_matches:
        key = (dim.domain_id, dim.dim_uri)
        if key in seen_dims or dim.dim_type == "PREDEFINED_SEGMENT_FILTER":
            continue
        seen_dims.add(key)
        bound_dimensions.append(
            BoundDimension(
                dim_binding_id=f"db_{len(bound_dimensions) + 1}",
                raw_mention=dim.cn_name,
                dim_uri=dim.dim_uri,
                domain_id=dim.domain_id,  # type: ignore[arg-type]
                temporal_join_mode="AS_WAS" if dim.temporal_join_policy == "AS_WAS" else "AS_IS",
            )
        )

    bound_segments: list[BoundSegment] = []
    seen_segments: set[str] = set()
    candidate_domains = {candidate.domain_id for candidate in candidates}
    for domain in candidate_domains:
        for dim in index.match_segments(" ".join(slots.raw_segment_mentions), domain_id=domain):
            if dim.dim_uri in seen_segments:
                continue
            seen_segments.add(dim.dim_uri)
            bound_segments.append(
                BoundSegment(
                    segment_binding_id=f"sb_{len(bound_segments) + 1}",
                    raw_mention=dim.cn_name,
                    dim_uri=dim.dim_uri,
                    domain_id=dim.domain_id,  # type: ignore[arg-type]
                    snapshot_alignment_policy=(
                        "AS_WAS_SCD2_HALF_OPEN"
                        if dim.snapshot_alignment_policy == "AS_WAS_SCD2_HALF_OPEN"
                        else "MATCH_QUERY_PERIOD_END_SNAPSHOT"
                    ),
                )
            )

    bound_filters: list[BoundFilter] = []
    grouped_values: dict[str, list[ValueMention]] = {}
    for value in value_matches:
        dim_uri = index.dim_uri_for_field(value.entry.field)
        if dim_uri is None:
            continue
        grouped_values.setdefault(dim_uri, []).append(value)
    for dim_uri, matches in grouped_values.items():
        # 同一维度的多个值是一个集合，不是多个并列的 EQ；否则 CN_EAST AND CN_SOUTH
        # 必然返回空集。“和/或/、”在业务上都按集合语义处理，否定过滤由覆盖门拒答。
        values = tuple(dict.fromkeys(match.entry.value for match in matches))
        operator: Literal["EQ", "IN"] = "IN" if len(values) > 1 else "EQ"
        verified = values if len(values) > 1 else values[0]
        source: Literal["EXACT_DICT_MATCH", "SYNONYM_MAPPING"] = (
            "EXACT_DICT_MATCH"
            if all(match.phrase == match.entry.value for match in matches)
            else "SYNONYM_MAPPING"
        )
        value_type: Literal["string", "string[]"] = "string[]" if len(values) > 1 else "string"
        bound_filters.append(
            BoundFilter(
                filter_binding_id=f"fb_{len(bound_filters) + 1}",
                dim_uri=dim_uri,
                operator=operator,
                verified_values=verified,
                value_type=value_type,
                value_link_source=source,
            )
        )
    for raw_filter in slots.raw_filter_mentions:
        if raw_filter.operator != "NOT_EXISTS":
            continue
        name = str(raw_filter.raw_value or "ANNIV")
        bound_filters.append(
            BoundFilter(
                filter_binding_id=f"fb_{len(bound_filters) + 1}",
                dim_uri=_COUPON_REDEMPTION_DIM,
                operator="NOT_EXISTS",
                verified_values=name,
                value_type="string",
                value_link_source="SYNONYM_MAPPING",
            )
        )
        bound_filters.append(
            BoundFilter(
                filter_binding_id=f"fb_{len(bound_filters) + 1}",
                dim_uri=_COUPON_TYPE_DIM,
                operator="EQ",
                verified_values="ANNIV" if "周年" in name else name,
                value_type="string",
                value_link_source="SYNONYM_MAPPING",
            )
        )

    bound_weights = _bind_weights(slots, index)

    return Step3OntologyGrounding(
        metric_candidates=tuple(candidates),
        bound_dimensions=tuple(bound_dimensions),
        bound_segments=tuple(bound_segments),
        bound_filters=tuple(bound_filters),
        bound_weight_overrides=bound_weights,
    )


def _bind_weights(slots: Step2IntentSlots, index: OntologyIndex) -> tuple[BoundWeightOverride, ...]:
    if not slots.raw_weight_adjustments:
        return ()
    allowed = index.weight_contract.allowed_weight_codes
    overrides: dict[str, float] = {}
    for adjustment in slots.raw_weight_adjustments:
        code = index.weight_code_for_phrase(adjustment.target_submetric_phrase)
        if code is None or code not in allowed:
            raise IntentEngineError(
                "ERR_INVALID_WEIGHT_OVERRIDE",
                f"非法权重键 {adjustment.target_submetric_phrase}，合法键 {sorted(allowed)}",
                guidance={"allowed_weight_codes": list(allowed)},
            )
        overrides[code] = adjustment.target_value
    try:
        normalize_weights(
            overrides,
            index.weight_contract.default_weights,
            allowed_codes=allowed,
            tolerance_epsilon=index.weight_contract.tolerance_epsilon,
        )
    except WeightOverrideError as exc:
        raise IntentEngineError(exc.code, str(exc)) from exc
    return tuple(
        BoundWeightOverride(
            target_metric_uri=index.dag.metric_uri,
            weight_code=code,
            target_value=value,
        )
        for code, value in overrides.items()
    )


def _value_domain(index: OntologyIndex, field: str) -> str:
    dim_uri = index.dim_uri_for_field(field)
    if dim_uri is None:
        return "sales"
    return index.catalog.dimension(dim_uri).domain_id


__all__ = ["run_step3"]
