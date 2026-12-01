"""C2 意图引擎 L1 行为契约（RT-01 / RT-03 / RT-09 / RT-11① + 旗舰两轮追问）。"""

from __future__ import annotations

from datetime import date

import pytest
from services.core.intent_engine import IntentEngine, IntentEngineError, IntentRequest

from tests.support import all_scope_user, scoped_user

REF = date(2026, 11, 15)


def _engine() -> IntentEngine:
    return IntentEngine(use_llm=False)


async def _run(engine, query, security, **kwargs):
    return await engine.run(
        IntentRequest(
            trace_id="trace-0001",
            query=query,
            security=security,
            reference_date=REF,
            **kwargs,
        )
    )


@pytest.mark.asyncio
async def test_rt01_company_wide_must_clarify_not_autolock() -> None:
    result = await _run(_engine(), "公司整体上月净收入是多少？", scoped_user())
    assert result.step2_intent_slots.domain_intent == "COMPANY_WIDE"
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert gate.clarification_card_payload is not None
    assert gate.clarification_card_payload.reason_code == "COMPANY_WIDE_SCOPE_CONFIRM"
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_rt03_cross_user_thread_never_inherits() -> None:
    engine = _engine()
    first = await _run(engine, "2026年10月各销售大区的净收入", scoped_user())
    assert first.step5_canonical_dsl is not None

    second = await engine.run(
        IntentRequest(
            trace_id="trace-0002",
            query="那他们客诉率呢？",
            security=scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",)),
            reference_date=REF,
            previous_result=first,
            previous_security=scoped_user(),
        )
    )
    assert second.step1_temporal_coref.is_follow_up is True
    assert second.step1_temporal_coref.inheritance_security_verified is False
    assert second.step1_temporal_coref.inherited_from_trace_id is None
    assert second.step1_temporal_coref.resolved_entities_from_history == ()
    assert second.step4_disambiguation_gate.gate_decision != "AUTO_LOCKED"
    assert second.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_rt09_unknown_weight_key_returns_400() -> None:
    with pytest.raises(IntentEngineError) as excinfo:
        await _run(
            _engine(),
            "把客诉权重调到40%，非法参数 w_servce",
            scoped_user(),
        )
    assert excinfo.value.code == "ERR_INVALID_WEIGHT_OVERRIDE"
    assert excinfo.value.http_status == 400


@pytest.mark.asyncio
async def test_rt09_undefined_threshold_clarifies_then_signs_counterfactual() -> None:
    engine = _engine()
    query = "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？"
    first = await _run(engine, query, scoped_user())
    gate = first.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert gate.clarification_card_payload.reason_code == "UNDEFINED_THRESHOLD_CONSTANT"
    assert first.step5_canonical_dsl is None

    clarified = await _run(engine, query, scoped_user(), clarification_answers={"threshold_value": 60})
    assert clarified.step4_disambiguation_gate.gate_decision == "AUTO_LOCKED"
    plan = clarified.step5_canonical_dsl
    assert plan.plan_type == "WHAT_IF_SIMULATION_PLAN"
    assert plan.target_metric_uri == "metric://sales/merchant_comprehensive_health_score@v3"
    assert plan.weight_overrides[0].weight_code == "w_service"
    assert plan.weight_overrides[0].target_value == pytest.approx(0.4)
    assert plan.counterfactual_spec.mode == "THRESHOLD_CROSSING"
    assert plan.counterfactual_spec.crossing_direction == "DROP_BELOW"
    assert plan.counterfactual_spec.threshold_value == 60.0
    assert plan.counterfactual_spec.threshold_source == "CLARIFIED_BY_USER"
    weights = plan.lineage_watermark.applied_effective_weights
    assert abs(sum(weights.values()) - 1.0) <= 1e-9


@pytest.mark.asyncio
async def test_rt11_enum_value_linking_is_zero_hallucination() -> None:
    result = await _run(
        _engine(),
        "2026年10月美妆行业苹果品牌净收入",
        all_scope_user(),
    )
    assert result.step4_disambiguation_gate.gate_decision == "AUTO_LOCKED"
    values = {
        str(bound.verified_values)
        for bound in result.step3_ontology_grounding.bound_filters
    }
    assert "IND_BEAUTY_04" in values
    assert "Apple Inc." in values
    plan = result.step5_canonical_dsl
    assert plan is not None
    assert plan.locked_metrics == ("metric://sales/net_revenue@v1",)


@pytest.mark.asyncio
async def test_flagship_two_turn_same_user_inherits_scope_and_filter() -> None:
    engine = _engine()
    east = scoped_user()
    first = await _run(engine, "2026年10月各销售大区的净收入", east)
    assert first.step5_canonical_dsl is not None
    assert first.step5_canonical_dsl.group_by_dim_refs

    second = await engine.run(
        IntentRequest(
            trace_id="trace-0002",
            query="那华南呢？",
            security=east,
            reference_date=REF,
            previous_result=first,
            previous_security=east,
        )
    )
    assert second.step1_temporal_coref.inheritance_security_verified is True
    assert second.step1_temporal_coref.inherited_from_trace_id == first.trace_id
    assert second.step1_temporal_coref.resolved_entities_from_history
    assert second.step1_temporal_coref.time_anchors[0].start_date == "2026-10-01"
    filter_values = {
        str(bound.verified_values) for bound in second.step3_ontology_grounding.bound_filters
    }
    assert "CN_SOUTH" in filter_values or "华南" in filter_values
    assert second.step5_canonical_dsl is not None


@pytest.mark.asyncio
async def test_rt03_spoofed_previous_security_cannot_bypass_inheritance_check() -> None:
    engine = _engine()
    east = scoped_user()
    first = await _run(engine, "2026年10月各销售大区的净收入", east)
    south = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    # 攻击者把 previous_security 伪造成当前用户（南区），但流水线必须只信任 previous_result 内嵌的东区上下文
    second = await engine.run(
        IntentRequest(
            trace_id="trace-spoof",
            query="那他们客诉率呢？",
            security=south,
            reference_date=REF,
            previous_result=first,
            previous_security=south,
        )
    )
    assert second.step1_temporal_coref.inheritance_security_verified is False
    assert second.step1_temporal_coref.inherited_from_trace_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "三部门收入为什么下降",
        "各个部门收入为什么下降",
        "每个部门收入为什么下降",
        "全部部门收入为什么下降",
        "哪个事业部收入异常",
        "各团队收入为什么下降",
        "两部门收入为什么下降",
        "部门之间的收入为什么下降",
        "所有的部门收入为什么下降",
        "每个业务部门收入为什么下降",
        "各业务部门收入为什么下降",
        "各个业务部门收入为什么下降",
        "分部门收入为什么下降",
        "按部门收入为什么下降",
        "部门维度收入为什么下降",
        "分团队收入为什么下降",
        "按业务线收入为什么下降",
        "部门层面收入为什么下降",
    ],
)
async def test_cross_domain_phrasings_are_classified_multi_domain(query: str) -> None:
    result = await _run(_engine(), query, scoped_user())
    assert result.step2_intent_slots.domain_intent == "MULTI_DOMAIN_COMPARE"
    assert result.step4_disambiguation_gate.gate_decision != "AUTO_LOCKED"


@pytest.mark.asyncio
async def test_explicit_none_clarification_answers_behaves_like_omitted() -> None:
    """POLA 回归：显式传 None 不得崩溃，必须与省略澄清答案等价。"""

    engine = _engine()
    request = IntentRequest(
        trace_id="trace-none-0001",
        query="2026年10月销售净收入",
        security=scoped_user(),
        reference_date=REF,
        clarification_answers=None,  # type: ignore[arg-type]
    )
    result = await engine.run(request)
    assert result.step4_disambiguation_gate.gate_decision == "AUTO_LOCKED"
    assert result.step5_canonical_dsl is not None


@pytest.mark.asyncio
async def test_explicit_metric_after_dag_does_not_inherit_previous_dag_metric() -> None:
    """跨轮污染回归：先问健康度 DAG，再问普通指标，不得继承上一轮 DAG 指标。"""

    from services.core.semantic_compiler import CompileInput, SemanticCompiler

    engine = _engine()
    user = scoped_user()
    first = await _run(engine, "2026年10月核心商户健康分", user)
    assert first.step5_canonical_dsl is not None
    assert first.step5_canonical_dsl.plan_type == "METRIC_QUERY_PLAN"

    second = await engine.run(
        IntentRequest(
            trace_id="trace-dag-inherit-2",
            query="2026年10月各销售大区的净收入",
            security=user,
            reference_date=REF,
            previous_result=first,
            previous_security=user,
        )
    )
    assert second.step1_temporal_coref.inheritance_security_verified is True
    plan = second.step5_canonical_dsl
    assert plan is not None
    assert plan.plan_type == "METRIC_QUERY_PLAN"
    assert plan.locked_metrics == ("metric://sales/net_revenue@v1",)
    # 编译必须成功，证明不会再触发 ERR_DAG_METRIC_MULTI_LOCK
    compiled = SemanticCompiler().compile(CompileInput.from_pipeline(second))
    assert compiled.metric_uris == ("metric://sales/net_revenue@v1",)


@pytest.mark.asyncio
async def test_explicit_dimension_replaces_previous_grouping_in_follow_up() -> None:
    """显式换维度时，不得把上一轮“大区”继续合并进本轮“行业”分组。"""

    engine = _engine()
    user = scoped_user()
    first = await _run(engine, "2026年10月各销售大区的净收入", user)
    assert first.step5_canonical_dsl is not None
    second = await engine.run(
        IntentRequest(
            trace_id="trace-dim-inherit-2",
            query="2026年10月按行业拆分的净收入",
            security=user,
            reference_date=REF,
            previous_result=first,
            previous_security=user,
        )
    )
    plan = second.step5_canonical_dsl
    assert plan is not None
    assert plan.plan_type == "METRIC_QUERY_PLAN"
    dim_uris = {dim.dim_uri for dim in second.step3_ontology_grounding.bound_dimensions}
    assert dim_uris == {"dim://sales/industry_lvl1"}
    assert len(plan.group_by_dim_refs) == 1
