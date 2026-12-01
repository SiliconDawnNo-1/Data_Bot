"""Step 1：隔离指代 + 确定性企业日历（RT-03 / RT-04）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from contracts.intent_dsl_v3 import IntentPipelineResult, Step1TemporalCoref, TimeAnchor
from contracts.security import UserSecurityContext

from .calendar import CalendarResolver, ResolvedAnchor

_FOLLOW_UP_RE = re.compile(r"^\s*(那|那么|呢|还有|继续|再|同|另外)")
_COMPARISON_TOKENS = ("同比", "环比", "周同比", "周环比", "日环比")


@dataclass(frozen=True)
class Step1Result:
    step1: Step1TemporalCoref
    inherited_metric_mentions: tuple[str, ...] = ()
    inherited_dimension_mentions: tuple[str, ...] = ()


def run_step1(
    *,
    query: str,
    security: UserSecurityContext,
    resolver: CalendarResolver,
    reference_date: date,
    previous_result: IntentPipelineResult | None,
    previous_security: UserSecurityContext | None,
    inherited_metric_mentions: tuple[str, ...] = (),
    inherited_dimension_mentions: tuple[str, ...] = (),
) -> Step1Result:
    is_follow_up = previous_result is not None
    inheritance_verified = bool(
        previous_result is not None
        and previous_security is not None
        and security.can_inherit_from(previous_security)
    )

    resolved_entities: tuple[str, ...] = ()
    inherited_trace_id: str | None = None
    inherited_metric_phrases: tuple[str, ...] = ()
    inherited_dim_phrases: tuple[str, ...] = ()

    if is_follow_up and inheritance_verified:
        inherited_trace_id = previous_result.trace_id
        resolved_entities = tuple(
            dict.fromkeys(
                [
                    *(m.metric_uri for m in previous_result.step3_ontology_grounding.metric_candidates),
                    *(d.dim_uri for d in previous_result.step3_ontology_grounding.bound_dimensions),
                ]
            )
        )
        inherited_metric_phrases = inherited_metric_mentions or previous_result.step2_intent_slots.raw_metric_mentions
        inherited_dim_phrases = inherited_dimension_mentions or previous_result.step2_intent_slots.raw_dimension_mentions
        rewritten = query
    else:
        rewritten = query

    anchors = resolver.resolve(query, reference_date=reference_date, default_when_missing=False)
    if not anchors and is_follow_up and inheritance_verified and previous_result.step1_temporal_coref.time_anchors:
        anchors = tuple(
            ResolvedAnchor(
                anchor_id=anchor.anchor_id,
                raw_phrase=anchor.raw_phrase,
                start=date.fromisoformat(anchor.start_date),
                end=date.fromisoformat(anchor.end_date),
                grain=anchor.grain,
                calendar_type=anchor.calendar_type,
                comparison_offset=_override_comparison(anchor.comparison_offset, query),
                mtd_aligned=anchor.mtd_aligned,
                is_default_applied=False,
            )
            for anchor in previous_result.step1_temporal_coref.time_anchors
        )
    if not anchors:
        anchors = resolver.resolve(query, reference_date=reference_date, default_when_missing=True)

    contract_anchors: tuple[TimeAnchor, ...] = tuple(anchor.to_contract() for anchor in anchors)
    step1 = Step1TemporalCoref(
        raw_query=query,
        rewritten_query=rewritten,
        is_follow_up=is_follow_up,
        inherited_from_trace_id=inherited_trace_id,
        inheritance_security_verified=inheritance_verified,
        resolved_entities_from_history=resolved_entities,
        time_anchors=contract_anchors,
    )
    return Step1Result(
        step1=step1,
        inherited_metric_mentions=tuple(inherited_metric_phrases),
        inherited_dimension_mentions=tuple(inherited_dim_phrases),
    )


def _override_comparison(current: str, query: str) -> str:
    if "周同比" in query or "周环比" in query:
        return "WOW"
    if "日环比" in query:
        return "DOD"
    if "同比" in query:
        return "YOY"
    if "环比" in query:
        return "MOM"
    return current  # type: ignore[return-value]


__all__ = ["Step1Result", "run_step1"]
