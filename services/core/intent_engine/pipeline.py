"""C2 因果 2-Stage 五步意图引擎（Step 1 → Step 5 编排）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from contracts.intent_dsl_v3 import (
    IntentPipelineResult,
    Step1TemporalCoref,
    Step2IntentSlots,
    Step3OntologyGrounding,
)
from contracts.security import UserSecurityContext

from .calendar import CalendarResolver
from .errors import IntentEngineError
from .llm_client import SlotLlm
from .ontology_index import OntologyIndex, default_index
from .semantic import bind_mentions, extract_mentions
from .step1 import run_step1
from .step2 import llm_first_extract, rule_extract_slots
from .step3 import run_step3
from .step4 import run_step4
from .step5 import sign_plan


@dataclass(frozen=True)
class IntentRequest:
    trace_id: str
    query: str
    security: UserSecurityContext
    reference_date: date | None = None
    previous_result: IntentPipelineResult | None = None
    previous_security: UserSecurityContext | None = None
    clarification_answers: Mapping[str, object] = field(default_factory=dict)


class IntentEngine:
    def __init__(
        self,
        *,
        index: OntologyIndex | None = None,
        resolver: CalendarResolver | None = None,
        slot_llm: SlotLlm | None = None,
        use_llm: bool = True,
    ) -> None:
        self.index = index or default_index()
        self.resolver = resolver or CalendarResolver.from_config()
        self.slot_llm = slot_llm
        self.use_llm = use_llm

    async def run(self, request: IntentRequest) -> IntentPipelineResult:
        if len(request.trace_id) < 8:
            raise IntentEngineError("ERR_INVALID_TRACE_ID", "trace_id 至少 8 个字符")
        reference = request.reference_date or date.today()
        security = request.security

        # 继承信任边界只认流水线结果内自身携带的安全上下文，绝不信调用方传入的 previous_security
        authoritative_previous_security = (
            request.previous_result.user_security_context if request.previous_result is not None else None
        )
        step1 = run_step1(
            query=request.query,
            security=security,
            resolver=self.resolver,
            reference_date=reference,
            previous_result=request.previous_result,
            previous_security=authoritative_previous_security,
        )
        slots = await llm_first_extract(
            request.query,
            index=self.index,
            llm=self.slot_llm if self.use_llm else None,
            inherited_metrics=step1.inherited_metric_mentions,
            inherited_dimensions=step1.inherited_dimension_mentions,
        )
        slots = _apply_clarification_answers(slots, request.clarification_answers or {})
        # 本轮显式提到指标或维度时，上一轮意图/客群不得继续粘附；否则“健康度后问
        # 大区净收入”会被上一轮 DAG 意图污染。
        has_explicit_grounding = bool(
            self.index.match_metric_mentions(request.query)
            or self.index.match_dimension_mentions(request.query)
        )
        # 元意图（能查什么）不得被上一轮的具体指标污染成一次指标查询。
        slots = _drop_inherited_metrics_for_discovery(slots, request.query, self.index)
        slots = _inherit_follow_up_intent(
            slots,
            step1.step1.is_follow_up,
            step1.step1.inheritance_security_verified,
            request.previous_result,
            allow_inheritance=not has_explicit_grounding,
        )

        grounding = run_step3(slots, security=security, index=self.index)
        grounding = _inherit_locked_domain(grounding, slots, step1.step1, request.previous_result)
        grounding, slots = _apply_scope_answer(grounding, slots, request.clarification_answers or {})

        allowed = [
            candidate
            for candidate in grounding.metric_candidates
            if candidate.score_breakdown.mls_permission_allowed
        ]
        mentions = extract_mentions(request.query, slots, self.index)
        coverage = bind_mentions(
            mentions,
            slots=slots,
            grounding=grounding,
            anchors=step1.step1.time_anchors,
            allowed_candidates=allowed,
            index=self.index,
        )

        gate = run_step4(
            slots,
            grounding,
            security=security,
            index=self.index,
            coverage_report=coverage,
        )
        plan = sign_plan(
            query=request.query,
            slots=slots,
            grounding=grounding,
            gate=gate,
            anchors=step1.step1.time_anchors,
            index=self.index,
        )

        return IntentPipelineResult(
            schema_version="3.0",
            trace_id=request.trace_id,
            user_security_context=security,
            step1_temporal_coref=step1.step1,
            step2_intent_slots=slots,
            step3_ontology_grounding=grounding,
            step4_disambiguation_gate=gate,
            step5_canonical_dsl=plan,
            semantic_mentions=mentions,
            semantic_bindings=coverage.bindings,
            coverage_report=coverage,
        )


def _drop_inherited_metrics_for_discovery(
    slots: Step2IntentSlots, query: str, index: OntologyIndex
) -> Step2IntentSlots:
    """元意图（能查什么）不得被上一轮的具体指标污染成一次指标查询。"""

    if slots.primary_intent != "GUIDED_DISCOVERY":
        return slots
    if rule_extract_slots(query, index=index).raw_metric_mentions:
        return slots
    return slots.model_copy(update={"raw_metric_mentions": ()})


def _inherit_locked_domain(
    grounding: Step3OntologyGrounding,
    slots: Step2IntentSlots,
    step1: Step1TemporalCoref,
    previous: IntentPipelineResult | None,
) -> Step3OntologyGrounding:
    """同一会话追问继承上一轮已锁定的业务域，但不继承指标/时间。

    只有在本轮没有显式域提示、且上一轮确实 AUTO_LOCK 过某个域时才收窄候选。
    如果本轮指标只存在于其它域，则保持原候选，避免把问题强行塞回旧域。
    """

    if previous is None or not (step1.is_follow_up and step1.inheritance_security_verified):
        return grounding
    if slots.explicit_domain_hint is not None or slots.domain_intent != "SINGLE_DOMAIN":
        return grounding
    locked = previous.step4_disambiguation_gate.locked_domain_id
    if locked is None:
        return grounding
    candidates = tuple(
        candidate
        for candidate in grounding.metric_candidates
        if candidate.domain_id == locked and candidate.score_breakdown.mls_permission_allowed
    )
    if not candidates:
        return grounding
    return grounding.model_copy(update={"metric_candidates": candidates})


def _apply_clarification_answers(
    slots: Step2IntentSlots, answers: Mapping[str, object]
) -> Step2IntentSlots:
    threshold = answers.get("threshold_value")
    if threshold is None or not slots.raw_having_mentions:
        return slots
    patched = tuple(
        having.model_copy(
            update={
                "raw_threshold_phrase": str(threshold),
                "is_defined_numeric_literal": True,
                "numeric_literal": float(threshold),  # type: ignore[arg-type]
            }
        )
        if not having.is_defined_numeric_literal
        else having
        for having in slots.raw_having_mentions
    )
    return slots.model_copy(update={"raw_having_mentions": patched})


def _inherit_follow_up_intent(
    slots: Step2IntentSlots,
    is_follow_up: bool,
    inheritance_verified: bool,
    previous: IntentPipelineResult | None,
    *,
    allow_inheritance: bool = True,
) -> Step2IntentSlots:
    if not (is_follow_up and inheritance_verified and previous is not None):
        return slots
    if not allow_inheritance:
        return slots
    if slots.raw_weight_adjustments:
        return slots
    previous_slots = previous.step2_intent_slots
    update: dict[str, object] = {}
    if slots.primary_intent == "METRIC_QUERY" and previous_slots.primary_intent in (
        "MULTI_DIM_DRILL_DOWN",
        "WHAT_IF_WEIGHT_SIMULATION",
    ):
        update["primary_intent"] = previous_slots.primary_intent
    if not slots.raw_segment_mentions and previous_slots.raw_segment_mentions:
        update["raw_segment_mentions"] = previous_slots.raw_segment_mentions
    return slots.model_copy(update=update) if update else slots


def _apply_scope_answer(grounding, slots: Step2IntentSlots, answers: Mapping[str, object]):
    metric_uri = answers.get("metric_uri")
    domain_id = answers.get("domain_id")
    if not metric_uri and not domain_id:
        return grounding, slots
    filtered = tuple(
        candidate
        for candidate in grounding.metric_candidates
        if (metric_uri is not None and candidate.metric_uri == metric_uri)
        or (domain_id is not None and candidate.domain_id == domain_id)
    )
    if not filtered:
        raise IntentEngineError("ERR_INVALID_CLARIFICATION_OPTION", "澄清选项未命中任何指标候选")
    new_grounding = grounding.model_copy(update={"metric_candidates": filtered})
    new_slots = slots.model_copy(
        update={
            "domain_intent": "EXPLICIT_DOMAIN",
            "explicit_domain_hint": filtered[0].domain_id,
        }
    )
    return new_grounding, new_slots


__all__ = ["IntentEngine", "IntentRequest"]
