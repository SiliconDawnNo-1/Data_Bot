"""DSL v3 封闭契约（Pydantic v2 实现）。

唯一权威真源：``schemas/intent/canonical_metric_query_dsl_v3.schema.json``。
本模块与其保持 1:1 结构映射，并额外在模型层强制两条架构不变量（Gate 1 的前置防线）：

1. ``gate_decision != AUTO_LOCKED`` ⇒ ``step5_canonical_dsl is None``；
2. **跨步引用闭包**：Step 5 中出现的 ``mc_/db_/sb_/fb_/ta_`` 引用必须全部来自 Step 1 / Step 3 的校验产出。
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from contracts.security import DomainId, UserSecurityContext
from contracts.semantic_evidence import (
    CoverageReport,
    SemanticBinding,
    SemanticMention,
)

# --------------------------------------------------------------------------
# 标量枚举
# --------------------------------------------------------------------------

TimeGrain = Literal["MINUTE", "HOUR", "DAY", "WEEK", "MONTH", "QUARTER", "YEAR"]
CalendarType = Literal["NATURAL_CALENDAR", "FISCAL_CALENDAR", "PROMOTION_WINDOW"]
ComparisonOffset = Literal["NONE", "YOY", "MOM", "WOW", "DOD"]
IntentType = Literal[
    "METRIC_QUERY",
    "MULTI_DIM_DRILL_DOWN",
    "WHAT_IF_WEIGHT_SIMULATION",
    "GUIDED_DISCOVERY",
    "CROSS_DEPT_RECONCILIATION",
    "ANOMALY_ROOT_CAUSE",
    "FUNNEL_CONVERSION",
    "ENTITY_360_PROFILE",
    "GRAPH_RELATION_PENETRATION",
    "PIPELINE_ASSET_SUBSCRIPTION",
    "METADATA_LINEAGE_QA",
    "OUT_OF_SCOPE",
]
GateDecision = Literal[
    "AUTO_LOCKED",
    "REQUIRE_USER_CLARIFICATION",
    "GUIDED_SKILL_HANDOFF",
    "OUT_OF_SCOPE_GUIDED",
    "HARD_REJECT_GRAIN_MISMATCH",
    "HARD_REJECT_PERMISSION",
]
GrainCompatibility = Literal[
    "COMPATIBLE_DIRECT", "COMPATIBLE_VIA_BRIDGE", "INCOMPATIBLE_CHASM_TRAP", "NOT_APPLICABLE"
]
NotReadyPolicy = Literal["ABSTAIN_NULL", "FAIL_CLOSED_ALL"]
ThresholdSource = Literal["USER_EXPLICIT", "CERTIFIED_BUSINESS_CONSTANT", "CLARIFIED_BY_USER"]
ComparisonOperator = Literal[
    "EQ", "NEQ", "IN", "NOT_IN", "GT", "GTE", "LT", "LTE", "BETWEEN", "IS_NULL", "IS_NOT_NULL"
]

_METRIC_URI_PATTERN = (
    r"^metric://(sales|monetization|finance|supply_chain|growth|risk_control|ops|"
    r"executive_cross_domain)/[a-z0-9_]+@v[1-9][0-9]*$"
)
_DIM_URI_PATTERN = (
    r"^dim://(sales|monetization|finance|supply_chain|growth|risk_control|ops|"
    r"executive_cross_domain)/[a-z0-9_]+$"
)
_ENTITY_URI_PATTERN = (
    r"^entity://(sales|monetization|finance|supply_chain|growth|risk_control|ops|"
    r"executive_cross_domain)/[a-z0-9_]+$"
)
_SKILL_URI_PATTERN = (
    r"^skill://(sales|monetization|finance|supply_chain|growth|risk_control|ops|"
    r"executive_cross_domain)/[a-z0-9_]+@v[1-9][0-9]*$"
)
_BRIDGE_URI_PATTERN = (
    r"^bridge://(sales|monetization|finance|supply_chain|growth|risk_control|ops|"
    r"executive_cross_domain)/[a-z0-9_]+@v[1-9][0-9]*$"
)
_SHA256 = r"^[0-9a-f]{64}$"

MetricUri = Annotated[str, Field(pattern=_METRIC_URI_PATTERN)]
DimUri = Annotated[str, Field(pattern=_DIM_URI_PATTERN)]
EntityUri = Annotated[str, Field(pattern=_ENTITY_URI_PATTERN)]
SkillUri = Annotated[str, Field(pattern=_SKILL_URI_PATTERN)]
BridgeUri = Annotated[str, Field(pattern=_BRIDGE_URI_PATTERN)]
Sha256Hex = Annotated[str, Field(pattern=_SHA256)]

MetricRef = Annotated[str, Field(pattern=r"^mc_[0-9]+$")]
DimRef = Annotated[str, Field(pattern=r"^db_[0-9]+$")]
SegmentRef = Annotated[str, Field(pattern=r"^sb_[0-9]+$")]
FilterRef = Annotated[str, Field(pattern=r"^fb_[0-9]+$")]
AnchorRef = Annotated[str, Field(pattern=r"^ta_[0-9]+$")]
WeightCode = Annotated[str, Field(pattern=r"^w_[a-z0-9_]+$")]

ScalarValue = str | int | float | bool
ScalarOrArrayValue = ScalarValue | None | tuple[ScalarValue, ...]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------
# Step 1: 隔离指代 + 确定性企业日历
# --------------------------------------------------------------------------


class TimeAnchor(_Model):
    anchor_id: str
    raw_phrase: str
    start_date: str
    end_date: str
    grain: TimeGrain
    calendar_type: CalendarType
    comparison_offset: ComparisonOffset
    mtd_aligned: bool
    is_default_applied: bool


class Step1TemporalCoref(_Model):
    raw_query: str = Field(min_length=1)
    rewritten_query: str = Field(min_length=1)
    is_follow_up: bool
    inherited_from_trace_id: str | None = None
    inheritance_security_verified: bool
    resolved_entities_from_history: tuple[str, ...] = ()
    time_anchors: tuple[TimeAnchor, ...] = ()

    @model_validator(mode="after")
    def _no_cross_user_inheritance(self) -> Step1TemporalCoref:
        # RT-03: 安全校验失败时严禁携带任何继承 trace_id 或历史实体
        if not self.inheritance_security_verified:
            if self.inherited_from_trace_id is not None:
                raise ValueError("inheritance_security_verified=False 时 inherited_from_trace_id 必须为 null")
            if self.resolved_entities_from_history:
                raise ValueError("inheritance_security_verified=False 时不得携带历史实体")
        return self


# --------------------------------------------------------------------------
# Step 2: Stage A 槽位与意图抽取
# --------------------------------------------------------------------------


class RawFilterMention(_Model):
    field_hint: str
    operator: Literal[
        "EQ", "NEQ", "IN", "NOT_IN", "GT", "GTE", "LT", "LTE", "BETWEEN", "IS_NULL", "IS_NOT_NULL",
        "NOT_EXISTS",
    ]
    raw_value: ScalarOrArrayValue = None
    logical_group_hint: str | None = None


class RawHavingMention(_Model):
    metric_hint: str
    operator: Literal["GT", "GTE", "LT", "LTE", "EQ", "NEQ", "DROP_BELOW", "RISE_ABOVE"]
    raw_threshold_phrase: str
    is_defined_numeric_literal: bool
    numeric_literal: float | None = None


class RawWeightAdjustment(_Model):
    target_submetric_phrase: str
    target_value: float = Field(ge=0.0, le=1.0)


class Step2IntentSlots(_Model):
    primary_intent: IntentType
    secondary_intents: tuple[IntentType, ...] = ()
    domain_intent: Literal["SINGLE_DOMAIN", "COMPANY_WIDE", "MULTI_DOMAIN_COMPARE", "EXPLICIT_DOMAIN"]
    explicit_domain_hint: DomainId | None = None
    raw_metric_mentions: tuple[str, ...] = ()
    raw_dimension_mentions: tuple[str, ...] = ()
    raw_segment_mentions: tuple[str, ...] = ()
    raw_filter_mentions: tuple[RawFilterMention, ...] = ()
    raw_having_mentions: tuple[RawHavingMention, ...] = ()
    raw_weight_adjustments: tuple[RawWeightAdjustment, ...] = ()


# --------------------------------------------------------------------------
# Step 3: Stage B 本体召回与精绑
# --------------------------------------------------------------------------


class ScoreBreakdown(_Model):
    w1_dept_match: float
    w2_explicit_hint: float
    w3_dim_cooccurrence: float
    mls_permission_allowed: bool


class MetricCandidate(_Model):
    candidate_id: MetricRef
    raw_mention: str
    metric_uri: MetricUri
    metric_spec_hash: Sha256Hex
    domain_id: DomainId
    prior_score: float
    score_breakdown: ScoreBreakdown
    negative_evidence: tuple[str, ...] = ()


class BoundDimension(_Model):
    dim_binding_id: DimRef
    raw_mention: str
    dim_uri: DimUri
    domain_id: DomainId
    temporal_join_mode: Literal["AS_IS", "AS_WAS"]


class BoundSegment(_Model):
    segment_binding_id: SegmentRef
    raw_mention: str
    dim_uri: DimUri
    domain_id: DomainId
    snapshot_alignment_policy: Literal[
        "AS_WAS_SCD2_HALF_OPEN", "MATCH_QUERY_PERIOD_END_SNAPSHOT", "LATEST_AS_IS_SNAPSHOT"
    ]


class BoundFilter(_Model):
    filter_binding_id: FilterRef
    dim_uri: DimUri
    operator: Literal[
        "EQ", "NEQ", "IN", "NOT_IN", "GT", "GTE", "LT", "LTE", "BETWEEN", "IS_NULL", "IS_NOT_NULL",
        "NOT_EXISTS",
    ]
    verified_values: ScalarOrArrayValue = None
    value_type: Literal[
        "string", "string[]", "number", "number[]", "date", "date[]", "boolean", "null"
    ]
    value_link_source: Literal[
        "EXACT_DICT_MATCH",
        "SYNONYM_MAPPING",
        "RLS_SCOPED_PREFIX_LOOKUP",
        "TYPED_NUMERIC_OR_DATE_LITERAL",
        "CORRECTION_RULE_PATCH",
    ]


class BoundWeightOverride(_Model):
    target_metric_uri: MetricUri
    weight_code: WeightCode
    target_value: float = Field(ge=0.0, le=1.0)


class SkillMatchCandidate(_Model):
    skill_uri: SkillUri
    match_score: float = Field(ge=0.0, le=1.0)


class Step3OntologyGrounding(_Model):
    metric_candidates: tuple[MetricCandidate, ...] = ()
    bound_dimensions: tuple[BoundDimension, ...] = ()
    bound_segments: tuple[BoundSegment, ...] = ()
    bound_filters: tuple[BoundFilter, ...] = ()
    bound_weight_overrides: tuple[BoundWeightOverride, ...] = ()
    matched_skill_candidates: tuple[SkillMatchCandidate, ...] = ()
    applied_memory_item_ids: tuple[str, ...] = ()
    applied_correction_rule_ids: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# Step 4: 三态口径门控
# --------------------------------------------------------------------------


class ClarificationOption(_Model):
    option_id: str
    label: str
    business_definition: str
    metric_uri: MetricUri | None = None
    slot_value: ScalarOrArrayValue = None
    default_suggested: bool = False


class ClarificationCardPayload(_Model):
    reason_code: Literal[
        "CROSS_DOMAIN_AMBIGUITY",
        "COMPANY_WIDE_SCOPE_CONFIRM",
        "UNDEFINED_THRESHOLD_CONSTANT",
        "MISSING_REQUIRED_SLOT",
    ]
    prompt_title: str
    allow_multi_select: bool
    allow_custom_input: bool = False
    options: tuple[ClarificationOption, ...] = Field(min_length=1)


class GuidedFallbackPayload(_Model):
    fallback_reason: Literal[
        "OUT_OF_SCOPE_INTENT",
        "GRAIN_MISMATCH_GUIDED",
        "UNMODELED_METRIC_DISCOVERY",
        "PERMISSION_RESTRICTED_ALTERNATIVE",
        "DATA_NOT_READY_PARTIAL",
    ]
    plain_explanation: str
    recommended_alternatives: tuple[dict, ...] = ()


class SkillHandoffPayload(_Model):
    skill_uri: SkillUri
    prefilled_slots: dict = Field(default_factory=dict)
    missing_required_slots: tuple[str, ...] = ()


class Step4DisambiguationGate(_Model):
    gate_decision: GateDecision
    locked_domain_id: DomainId | None = None
    score_delta: float
    grain_compatibility_status: GrainCompatibility
    clarification_card_payload: ClarificationCardPayload | None = None
    guided_fallback_payload: GuidedFallbackPayload | None = None
    skill_handoff_payload: SkillHandoffPayload | None = None

    @model_validator(mode="after")
    def _payloads_match_gate(self) -> Step4DisambiguationGate:
        if self.gate_decision == "REQUIRE_USER_CLARIFICATION" and self.clarification_card_payload is None:
            raise ValueError("REQUIRE_USER_CLARIFICATION 必须携带 clarification_card_payload")
        if self.gate_decision == "GUIDED_SKILL_HANDOFF" and self.skill_handoff_payload is None:
            raise ValueError("GUIDED_SKILL_HANDOFF 必须携带 skill_handoff_payload")
        if self.gate_decision in (
            "OUT_OF_SCOPE_GUIDED",
            "HARD_REJECT_GRAIN_MISMATCH",
            "HARD_REJECT_PERMISSION",
        ) and self.guided_fallback_payload is None:
            raise ValueError(f"{self.gate_decision} 必须携带 guided_fallback_payload")
        return self


# --------------------------------------------------------------------------
# Predicate 递归判别联合（COMPARISON / AND-OR / NOT / NOT_EXISTS）
# --------------------------------------------------------------------------


class PredicateAndOr(_Model):
    node_type: Literal["AND", "OR"]
    children: tuple[PredicateNode, ...] = Field(min_length=1)


class PredicateNot(_Model):
    node_type: Literal["NOT"]
    child: PredicateNode


class PredicateComparison(_Model):
    node_type: Literal["COMPARISON"]
    filter_binding_id: FilterRef
    dim_uri: DimUri
    operator: ComparisonOperator
    verified_values: ScalarOrArrayValue = None


class PredicateNotExists(_Model):
    node_type: Literal["NOT_EXISTS"]
    filter_binding_id: FilterRef
    target_entity_uri: EntityUri
    event_dim_uri: DimUri
    correlation_key: str
    event_predicate: PredicateNode


PredicateNode = Annotated[
    PredicateAndOr | PredicateNot | PredicateComparison | PredicateNotExists,
    Field(discriminator="node_type"),
]


# --------------------------------------------------------------------------
# Step 5: 判别联合体执行计划
# --------------------------------------------------------------------------


class PerMetricTimeBinding(_Model):
    metric_uri: MetricUri
    time_anchor_id: AnchorRef
    time_dimension: str = Field(min_length=1)
    start_date: str
    end_date: str
    grain: TimeGrain
    calendar_type: CalendarType
    comparison_offset: ComparisonOffset
    mtd_aligned: bool
    not_ready_policy: NotReadyPolicy


class HavingPredicate(_Model):
    metric_uri: MetricUri
    operator: Literal["GT", "GTE", "LT", "LTE", "EQ", "NEQ"]
    threshold_value: float
    threshold_source: ThresholdSource


class LineageWatermark(_Model):
    department_name: str
    formula_summary: str
    temporal_mode: Literal["AS_IS", "AS_WAS"]
    applied_effective_weights: dict


class SortLimit(_Model):
    order_by: tuple[dict, ...] = Field(min_length=1)
    limit: int = Field(ge=1)


class MetricQueryPlan(_Model):
    plan_type: Literal["METRIC_QUERY_PLAN"]
    dsl_version: Literal["3.0"]
    metric_candidate_refs: tuple[MetricRef, ...] = Field(min_length=1)
    locked_metrics: tuple[MetricUri, ...] = Field(min_length=1)
    group_by_dim_refs: tuple[DimRef, ...] = ()
    segment_refs: tuple[SegmentRef, ...] = ()
    per_metric_time: tuple[PerMetricTimeBinding, ...] = Field(min_length=1)
    where_predicates: PredicateNode | None = None
    having_predicates: tuple[HavingPredicate, ...] = ()
    sort_limit: SortLimit | None = None
    lineage_watermark: LineageWatermark


class WeightOverride(_Model):
    weight_code: WeightCode
    target_value: float = Field(ge=0.0, le=1.0)


class CounterfactualBaselineVsSimulated(_Model):
    mode: Literal["BASELINE_VS_SIMULATED"]
    crossing_direction: Literal["NONE"]


class CounterfactualThresholdCrossing(_Model):
    mode: Literal["THRESHOLD_CROSSING"]
    crossing_direction: Literal["DROP_BELOW", "RISE_ABOVE"]
    threshold_value: float
    threshold_source: ThresholdSource


CounterfactualSpec = Annotated[
    CounterfactualBaselineVsSimulated | CounterfactualThresholdCrossing,
    Field(discriminator="mode"),
]


class WhatIfSimulationPlan(_Model):
    plan_type: Literal["WHAT_IF_SIMULATION_PLAN"]
    dsl_version: Literal["3.0"]
    target_metric_candidate_ref: MetricRef
    target_metric_uri: MetricUri
    group_by_dim_refs: tuple[DimRef, ...] = ()
    segment_refs: tuple[SegmentRef, ...] = ()
    per_metric_time: tuple[PerMetricTimeBinding, ...] = Field(min_length=1)
    where_predicates: PredicateNode | None = None
    weight_overrides: tuple[WeightOverride, ...] = Field(min_length=1)
    normalization_policy: Literal["PROPORTIONAL_RENORMALIZE"]
    counterfactual_spec: CounterfactualSpec | None = None
    having_predicates: tuple[HavingPredicate, ...] = ()
    sort_limit: SortLimit | None = None
    lineage_watermark: LineageWatermark


class ReconciliationBridgePlan(_Model):
    plan_type: Literal["RECONCILIATION_BRIDGE_PLAN"]
    dsl_version: Literal["3.0"]
    bridge_uri: BridgeUri
    left_metric_candidate_ref: MetricRef
    right_metric_candidate_ref: MetricRef
    left_metric_uri: MetricUri
    right_metric_uri: MetricUri
    per_metric_time: tuple[PerMetricTimeBinding, ...] = Field(min_length=1)
    where_predicates: PredicateNode | None = None
    max_residual_ratio: float = Field(gt=0.0, le=1.0)
    lineage_watermark: LineageWatermark


SubPlan = Annotated[
    MetricQueryPlan | WhatIfSimulationPlan | ReconciliationBridgePlan,
    Field(discriminator="plan_type"),
]


class CompositeSubtaskPlan(_Model):
    plan_type: Literal["COMPOSITE_SUBTASK_PLAN"]
    dsl_version: Literal["3.0"]
    sub_plans: tuple[SubPlan, ...] = Field(min_length=2, max_length=4)


CanonicalQueryPlan = Annotated[
    MetricQueryPlan | WhatIfSimulationPlan | ReconciliationBridgePlan | CompositeSubtaskPlan,
    Field(discriminator="plan_type"),
]


# --------------------------------------------------------------------------
# 根对象 + 两条架构不变量
# --------------------------------------------------------------------------


def _collect_predicate_refs(predicate: PredicateNode | None, out: set[str]) -> None:
    if predicate is None:
        return
    if isinstance(predicate, PredicateAndOr):
        for child in predicate.children:
            _collect_predicate_refs(child, out)
    elif isinstance(predicate, PredicateNot):
        _collect_predicate_refs(predicate.child, out)
    elif isinstance(predicate, PredicateComparison):
        out.add(predicate.filter_binding_id)
    elif isinstance(predicate, PredicateNotExists):
        out.add(predicate.filter_binding_id)
        _collect_predicate_refs(predicate.event_predicate, out)


def _iter_leaf_plans(plan: CanonicalQueryPlan) -> list[MetricQueryPlan | WhatIfSimulationPlan | ReconciliationBridgePlan]:
    if isinstance(plan, CompositeSubtaskPlan):
        return list(plan.sub_plans)
    return [plan]


class IntentPipelineResult(_Model):
    schema_version: Literal["3.0"]
    trace_id: str = Field(min_length=8, max_length=64)
    user_security_context: UserSecurityContext
    step1_temporal_coref: Step1TemporalCoref
    step2_intent_slots: Step2IntentSlots
    step3_ontology_grounding: Step3OntologyGrounding
    step4_disambiguation_gate: Step4DisambiguationGate
    step5_canonical_dsl: CanonicalQueryPlan | None = None
    semantic_mentions: tuple[SemanticMention, ...] = ()
    semantic_bindings: tuple[SemanticBinding, ...] = ()
    coverage_report: CoverageReport | None = None

    @model_validator(mode="after")
    def _no_autolock_with_incomplete_coverage(self) -> IntentPipelineResult:
        # 覆盖门是架构不变量：只要还有未绑定/不支持的语义元素，就不能 AUTO_LOCK。
        if (
            self.step4_disambiguation_gate.gate_decision == "AUTO_LOCKED"
            and self.coverage_report is not None
            and not self.coverage_report.complete
        ):
            raise ValueError("coverage_report 未完成时不得 AUTO_LOCKED")
        return self

    @model_validator(mode="after")
    def _gate_couples_to_step5(self) -> IntentPipelineResult:
        locked = self.step4_disambiguation_gate.gate_decision == "AUTO_LOCKED"
        if locked and self.step5_canonical_dsl is None:
            raise ValueError("AUTO_LOCKED 必须签发 step5_canonical_dsl")
        if not locked and self.step5_canonical_dsl is not None:
            raise ValueError("gate_decision != AUTO_LOCKED 时 step5_canonical_dsl 必须为 null")
        return self

    @model_validator(mode="after")
    def _cross_step_reference_closure(self) -> IntentPipelineResult:
        if self.step5_canonical_dsl is None:
            return self
        step3 = self.step3_ontology_grounding
        known_metrics = {c.candidate_id for c in step3.metric_candidates}
        known_dims = {d.dim_binding_id for d in step3.bound_dimensions}
        known_segments = {s.segment_binding_id for s in step3.bound_segments}
        known_filters = {f.filter_binding_id for f in step3.bound_filters}
        known_anchors = {a.anchor_id for a in self.step1_temporal_coref.time_anchors}

        def fail(kind: str, refs: set[str]) -> None:
            raise ValueError(f"Step 5 引用了 Step 3/1 未产出的 {kind}: {sorted(refs)}")

        for plan in _iter_leaf_plans(self.step5_canonical_dsl):
            if isinstance(plan, MetricQueryPlan):
                unknown = set(plan.metric_candidate_refs) - known_metrics
                if unknown:
                    fail("metric_candidate_ref", unknown)
            elif isinstance(plan, WhatIfSimulationPlan):
                if plan.target_metric_candidate_ref not in known_metrics:
                    fail("metric_candidate_ref", {plan.target_metric_candidate_ref})
            elif isinstance(plan, ReconciliationBridgePlan):
                unknown = {plan.left_metric_candidate_ref, plan.right_metric_candidate_ref} - known_metrics
                if unknown:
                    fail("metric_candidate_ref", unknown)
            else:  # pragma: no cover - 联合体穷尽
                raise AssertionError(f"未覆盖的计划类型: {type(plan)}")

            unknown_dims = set(plan.group_by_dim_refs) - known_dims
            if unknown_dims:
                fail("dim_binding_ref", unknown_dims)
            unknown_segs = set(plan.segment_refs) - known_segments
            if unknown_segs:
                fail("segment_binding_ref", unknown_segs)
            unknown_anchors = {t.time_anchor_id for t in plan.per_metric_time} - known_anchors
            if unknown_anchors:
                fail("time_anchor_ref", unknown_anchors)
            predicate_refs: set[str] = set()
            _collect_predicate_refs(plan.where_predicates, predicate_refs)
            unknown_filters = predicate_refs - known_filters
            if unknown_filters:
                fail("filter_binding_ref", unknown_filters)
        return self


PredicateAndOr.model_rebuild()
PredicateNot.model_rebuild()
PredicateNotExists.model_rebuild()


def canonical_plan_hash(plan: CanonicalQueryPlan) -> str:
    """封闭 DSL 的规范哈希（缓存键 / 事件 / 纠偏 / 卡片 / 快照共用同一实现）。

    使用保序序列化：指标/维度引用顺序决定 SQL 列序，绝不能被排序抹平（见
    :func:`contracts.security.canonical_json_ordered`）。
    """
    from contracts.security import canonical_json_ordered

    payload = plan.model_dump(mode="json") if hasattr(plan, "model_dump") else plan
    return hashlib.sha256(canonical_json_ordered(payload).encode("utf-8")).hexdigest()


__all__ = [
    "CanonicalQueryPlan",
    "ClarificationCardPayload",
    "CompositeSubtaskPlan",
    "CounterfactualSpec",
    "GuidedFallbackPayload",
    "IntentPipelineResult",
    "MetricQueryPlan",
    "PerMetricTimeBinding",
    "PredicateNode",
    "ReconciliationBridgePlan",
    "Step1TemporalCoref",
    "Step2IntentSlots",
    "Step3OntologyGrounding",
    "Step4DisambiguationGate",
    "TimeAnchor",
    "WhatIfSimulationPlan",
    "canonical_plan_hash",
]
