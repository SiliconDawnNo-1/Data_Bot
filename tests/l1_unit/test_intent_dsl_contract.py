"""DSL v3 封闭契约：结构校验、门控耦合与跨步引用闭包。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from contracts.intent_dsl_v3 import IntentPipelineResult
from contracts.security import RlsOrgScope, UserSecurityContext
from pydantic import ValidationError

METRIC_URI = "metric://sales/net_revenue@v1"


def _context() -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id="u_sales_east",
        primary_dept_id="dept_sales_east",
        primary_domain_id="sales",
        sensitivity_clearance=2,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",)),
    )


def _payload(step4: dict[str, Any] | None = None, step5: Any = "DEFAULT") -> dict[str, Any]:
    step4 = step4 or {
        "gate_decision": "AUTO_LOCKED",
        "locked_domain_id": "sales",
        "score_delta": 5.0,
        "grain_compatibility_status": "COMPATIBLE_DIRECT",
    }
    pipeline: dict[str, Any] = {
        "schema_version": "3.0",
        "trace_id": "tr_20261130_0001",
        "user_security_context": _context().model_dump(mode="json"),
        "step1_temporal_coref": {
            "raw_query": "上月华东净收入",
            "rewritten_query": "2026年10月华东区销售净收入",
            "is_follow_up": False,
            "inheritance_security_verified": True,
            "time_anchors": [
                {
                    "anchor_id": "ta_1",
                    "raw_phrase": "上月",
                    "start_date": "2026-10-01",
                    "end_date": "2026-10-31",
                    "grain": "MONTH",
                    "calendar_type": "NATURAL_CALENDAR",
                    "comparison_offset": "NONE",
                    "mtd_aligned": False,
                    "is_default_applied": False,
                }
            ],
        },
        "step2_intent_slots": {
            "primary_intent": "METRIC_QUERY",
            "secondary_intents": [],
            "domain_intent": "SINGLE_DOMAIN",
            "explicit_domain_hint": "sales",
            "raw_metric_mentions": ["净收入"],
            "raw_dimension_mentions": ["大区"],
            "raw_segment_mentions": [],
            "raw_filter_mentions": [],
            "raw_having_mentions": [],
        },
        "step3_ontology_grounding": {
            "metric_candidates": [
                {
                    "candidate_id": "mc_1",
                    "raw_mention": "净收入",
                    "metric_uri": METRIC_URI,
                    "metric_spec_hash": "a" * 64,
                    "domain_id": "sales",
                    "prior_score": 9.0,
                    "score_breakdown": {
                        "w1_dept_match": 5.0,
                        "w2_explicit_hint": 10.0,
                        "w3_dim_cooccurrence": 2.0,
                        "mls_permission_allowed": True,
                    },
                    "negative_evidence": ["非广告消耗口径"],
                }
            ],
            "bound_dimensions": [
                {
                    "dim_binding_id": "db_1",
                    "raw_mention": "大区",
                    "dim_uri": "dim://sales/sales_region",
                    "domain_id": "sales",
                    "temporal_join_mode": "AS_WAS",
                }
            ],
            "bound_segments": [],
            "bound_filters": [
                {
                    "filter_binding_id": "fb_1",
                    "dim_uri": "dim://sales/industry_lvl1",
                    "operator": "IN",
                    "verified_values": ["IND_BEAUTY_04"],
                    "value_type": "string[]",
                    "value_link_source": "EXACT_DICT_MATCH",
                }
            ],
            "bound_weight_overrides": [],
            "applied_memory_item_ids": [],
            "applied_correction_rule_ids": [],
        },
        "step4_disambiguation_gate": step4,
    }
    if step5 == "DEFAULT":
        pipeline["step5_canonical_dsl"] = {
            "plan_type": "METRIC_QUERY_PLAN",
            "dsl_version": "3.0",
            "metric_candidate_refs": ["mc_1"],
            "locked_metrics": [METRIC_URI],
            "group_by_dim_refs": ["db_1"],
            "segment_refs": [],
            "per_metric_time": [
                {
                    "metric_uri": METRIC_URI,
                    "time_anchor_id": "ta_1",
                    "time_dimension": "sign_date",
                    "start_date": "2026-10-01",
                    "end_date": "2026-10-31",
                    "grain": "MONTH",
                    "calendar_type": "NATURAL_CALENDAR",
                    "comparison_offset": "NONE",
                    "mtd_aligned": False,
                    "not_ready_policy": "ABSTAIN_NULL",
                }
            ],
            "where_predicates": {
                "node_type": "COMPARISON",
                "filter_binding_id": "fb_1",
                "dim_uri": "dim://sales/industry_lvl1",
                "operator": "IN",
                "verified_values": ["IND_BEAUTY_04"],
            },
            "having_predicates": [],
            "lineage_watermark": {
                "department_name": "销售部",
                "formula_summary": "签约额-折扣-撤单",
                "temporal_mode": "AS_WAS",
                "applied_effective_weights": {},
            },
        }
    else:
        pipeline["step5_canonical_dsl"] = step5
    return pipeline


def test_auto_locked_pipeline_roundtrips_and_matches_json_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    result = IntentPipelineResult.model_validate(_payload())
    assert result.step5_canonical_dsl is not None

    schema = json.loads(
        (__import__("pathlib").Path(__file__).resolve().parents[2]
         / "schemas" / "intent" / "canonical_metric_query_dsl_v3.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.Draft202012Validator(schema).validate(json.loads(result.model_dump_json()))


def test_clarification_gate_requires_null_step5() -> None:
    step4 = {
        "gate_decision": "REQUIRE_USER_CLARIFICATION",
        "locked_domain_id": None,
        "score_delta": 0.0,
        "grain_compatibility_status": "NOT_APPLICABLE",
        "clarification_card_payload": {
            "reason_code": "COMPANY_WIDE_SCOPE_CONFIRM",
            "prompt_title": "公司整体净收入按哪个部门口径？",
            "allow_multi_select": False,
            "allow_custom_input": False,
            "options": [
                {
                    "option_id": "opt_sales",
                    "label": "销售部口径",
                    "business_definition": "含税签约额-折扣-撤单",
                    "metric_uri": METRIC_URI,
                    "default_suggested": True,
                }
            ],
        },
    }
    result = IntentPipelineResult.model_validate(_payload(step4=step4, step5=None))
    assert result.step5_canonical_dsl is None


def test_gate_not_locked_with_plan_is_rejected() -> None:
    step4 = {
        "gate_decision": "OUT_OF_SCOPE_GUIDED",
        "locked_domain_id": None,
        "score_delta": 0.0,
        "grain_compatibility_status": "INCOMPATIBLE_CHASM_TRAP",
        "guided_fallback_payload": {
            "fallback_reason": "GRAIN_MISMATCH_GUIDED",
            "plain_explanation": "该问题超出已认证口径范围",
            "recommended_alternatives": [],
        },
    }
    with pytest.raises(ValidationError, match="step5_canonical_dsl 必须为 null"):
        IntentPipelineResult.model_validate(_payload(step4=step4))


def test_auto_locked_without_plan_is_rejected() -> None:
    with pytest.raises(ValidationError, match="AUTO_LOCKED 必须签发"):
        IntentPipelineResult.model_validate(_payload(step5=None))


def test_clarification_gate_without_card_is_rejected() -> None:
    step4 = {
        "gate_decision": "REQUIRE_USER_CLARIFICATION",
        "locked_domain_id": None,
        "score_delta": 0.0,
        "grain_compatibility_status": "NOT_APPLICABLE",
    }
    with pytest.raises(ValidationError, match="clarification_card_payload"):
        IntentPipelineResult.model_validate(_payload(step4=step4, step5=None))


def test_dangling_metric_reference_is_rejected() -> None:
    payload = _payload()
    payload["step5_canonical_dsl"]["metric_candidate_refs"] = ["mc_9"]
    with pytest.raises(ValidationError, match="metric_candidate_ref"):
        IntentPipelineResult.model_validate(payload)


def test_dangling_filter_reference_in_predicate_is_rejected() -> None:
    payload = _payload()
    payload["step5_canonical_dsl"]["where_predicates"]["filter_binding_id"] = "fb_9"
    with pytest.raises(ValidationError, match="filter_binding_ref"):
        IntentPipelineResult.model_validate(payload)


def test_dangling_time_anchor_reference_is_rejected() -> None:
    payload = _payload()
    payload["step5_canonical_dsl"]["per_metric_time"][0]["time_anchor_id"] = "ta_9"
    with pytest.raises(ValidationError, match="time_anchor_ref"):
        IntentPipelineResult.model_validate(payload)


def test_unsafe_inheritance_carrying_history_is_rejected() -> None:
    payload = _payload()
    payload["step1_temporal_coref"].update(
        {
            "inheritance_security_verified": False,
            "inherited_from_trace_id": "tr_prev_0001",
            "resolved_entities_from_history": ["东区"],
        }
    )
    with pytest.raises(ValidationError):
        IntentPipelineResult.model_validate(payload)


def test_metric_uri_pattern_is_enforced() -> None:
    payload = _payload()
    payload["step3_ontology_grounding"]["metric_candidates"][0]["metric_uri"] = "metric://sales/net-revenue"
    with pytest.raises(ValidationError):
        IntentPipelineResult.model_validate(payload)


def test_extra_fields_are_forbidden() -> None:
    payload = _payload()
    payload["step5_canonical_dsl"]["injected"] = {"x": 1}
    with pytest.raises(ValidationError):
        IntentPipelineResult.model_validate(payload)


# --------------------------------------------------------------------------
# 属性测试：gate_decision 与 step5 的耦合不变量（对应 L1「1,000 条随机 DSL 回溯」）
# --------------------------------------------------------------------------

GATE_PAYLOAD = {
    "REQUIRE_USER_CLARIFICATION": "clarification_card_payload",
    "GUIDED_SKILL_HANDOFF": "skill_handoff_payload",
    "OUT_OF_SCOPE_GUIDED": "guided_fallback_payload",
    "HARD_REJECT_GRAIN_MISMATCH": "guided_fallback_payload",
    "HARD_REJECT_PERMISSION": "guided_fallback_payload",
}


def _step4_for(gate: str) -> dict[str, Any]:
    base = {
        "gate_decision": gate,
        "locked_domain_id": "sales" if gate == "AUTO_LOCKED" else None,
        "score_delta": 0.0,
        "grain_compatibility_status": "COMPATIBLE_DIRECT" if gate == "AUTO_LOCKED" else "NOT_APPLICABLE",
    }
    if gate == "REQUIRE_USER_CLARIFICATION":
        base["clarification_card_payload"] = {
            "reason_code": "COMPANY_WIDE_SCOPE_CONFIRM",
            "prompt_title": "请确认口径",
            "allow_multi_select": False,
            "options": [{"option_id": "o1", "label": "销售部", "business_definition": "签约口径"}],
        }
    elif gate == "GUIDED_SKILL_HANDOFF":
        base["skill_handoff_payload"] = {
            "skill_uri": "skill://sales/revenue_anomaly@v1",
            "prefilled_slots": {},
            "missing_required_slots": ["time_window"],
        }
    elif gate != "AUTO_LOCKED":
        base["guided_fallback_payload"] = {
            "fallback_reason": "OUT_OF_SCOPE_INTENT",
            "plain_explanation": "超出认证口径范围",
            "recommended_alternatives": [],
        }
    return base


@pytest.mark.parametrize("gate", ["AUTO_LOCKED", *GATE_PAYLOAD])
def test_gate_step5_coupling_is_bidirectional(gate: str) -> None:
    locked = gate == "AUTO_LOCKED"
    ok_payload = _payload(step4=_step4_for(gate), step5="DEFAULT" if locked else None)
    result = IntentPipelineResult.model_validate(ok_payload)
    assert (result.step5_canonical_dsl is not None) is locked

    bad_payload = _payload(step4=_step4_for(gate), step5=None if locked else "DEFAULT")
    with pytest.raises(ValidationError):
        IntentPipelineResult.model_validate(bad_payload)


from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402


@settings(max_examples=300, deadline=None)
@given(
    gate=st.sampled_from(["AUTO_LOCKED", *GATE_PAYLOAD]),
    has_plan=st.booleans(),
    delta=st.floats(min_value=-100, max_value=100, allow_nan=False, allow_infinity=False),
)
def test_random_dsl_gate_combination_never_silently_passes(gate: str, has_plan: bool, delta: float) -> None:
    step4 = _step4_for(gate)
    step4["score_delta"] = delta
    locked = gate == "AUTO_LOCKED"
    payload = _payload(step4=step4, step5="DEFAULT" if has_plan else None)
    try:
        IntentPipelineResult.model_validate(payload)
    except ValidationError:
        assert has_plan != locked, "非法组合（gate 与 step5 不匹配）必须被拒绝"
    else:
        assert has_plan == locked, "合法组合必须与 gate 状态一致"
