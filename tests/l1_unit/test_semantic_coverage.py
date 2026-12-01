"""语义覆盖门行为契约：不允许任何用户语义元素被静默丢弃。

这些测试全部通过公开入口（IntentEngine / SemanticCompiler）断言用户可观察的结果，
不直接断言内部辅助函数。
"""

from __future__ import annotations

from datetime import date

import pytest
from services.core.intent_engine import IntentEngine, IntentRequest
from services.core.semantic_compiler import CompileInput, SemanticCompiler

from tests.l2_oracle.l2_harness import load_eval_payload
from tests.support import all_scope_user, scoped_user

REF = date(2026, 12, 1)


def _engine() -> IntentEngine:
    return IntentEngine(use_llm=False)


async def _run(query: str, security, **kwargs):
    return await _engine().run(
        IntentRequest(
            trace_id="cov-0001-trace",
            query=query,
            security=security,
            reference_date=REF,
            **kwargs,
        )
    )


@pytest.mark.asyncio
async def test_unresolved_time_expression_clarifies_instead_of_widening_month() -> None:
    result = await _run("本月第一周销售净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert gate.clarification_card_payload is not None
    assert "第一周" in gate.clarification_card_payload.prompt_title
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_bare_comparison_without_anchor_clarifies_instead_of_losing_comparison() -> None:
    result = await _run("销售净收入同比", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert "同比" in gate.clarification_card_payload.prompt_title
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_top_n_is_out_of_scope_until_compiler_orders_by_metric() -> None:
    result = await _run("2026年10月销售口径Top 10行业净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert gate.guided_fallback_payload is not None
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_unregistered_filter_is_out_of_scope_not_dropped() -> None:
    result = await _run("2026年10月销售口径净收入剔除内部测试账号", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert "剔除" in gate.guided_fallback_payload.plain_explanation
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_unmodelled_entity_group_is_clarified_not_collapsed_to_total() -> None:
    result = await _run("2026年10月销售口径按商户看净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert "商户" in gate.clarification_card_payload.prompt_title
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_having_on_non_dag_metric_is_out_of_scope_not_dropped() -> None:
    result = await _run("2026年10月销售口径净收入超过100万的客户", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_same_dimension_multi_value_filter_compiles_to_in() -> None:
    result = await _run("2026年10月销售口径华东和华南净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "AUTO_LOCKED"
    region_filters = [
        bound
        for bound in result.step3_ontology_grounding.bound_filters
        if bound.dim_uri == "dim://sales/sales_region"
    ]
    assert len(region_filters) == 1
    bound = region_filters[0]
    assert bound.operator == "IN"
    assert set(bound.verified_values) == {"CN_EAST", "CN_SOUTH"}
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    assert " IN (" in bundle.sql
    assert "region_code =" not in bundle.sql


@pytest.mark.asyncio
async def test_bare_month_follow_up_resolves_to_requested_month() -> None:
    first = await _run("2026年10月销售净收入", scoped_user())
    second = await _run("那11月呢", scoped_user(), previous_result=first)
    gate = second.step4_disambiguation_gate
    assert gate.gate_decision == "AUTO_LOCKED"
    plan = second.step5_canonical_dsl
    assert plan is not None
    assert plan.per_metric_time[0].start_date == "2026-11-01"
    assert plan.per_metric_time[0].end_date == "2026-11-30"


@pytest.mark.asyncio
async def test_follow_up_inherits_locked_domain_for_all_scope_user() -> None:
    security = all_scope_user()
    first = await _run("2026年10月销售净收入", security)
    second = await _run("那11月呢", security, previous_result=first)
    gate = second.step4_disambiguation_gate
    assert gate.gate_decision == "AUTO_LOCKED"
    plan = second.step5_canonical_dsl
    assert plan is not None
    assert plan.locked_metrics == ("metric://sales/net_revenue@v1",)


@pytest.mark.asyncio
async def test_guided_discovery_after_metric_is_not_hijacked_by_inherited_metric() -> None:
    first = await _run("2026年10月销售净收入", scoped_user())
    second = await _run("能查什么指标", scoped_user(), previous_result=first)
    gate = second.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert second.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_unmapped_region_is_clarified_not_mapped_to_another_region() -> None:
    result = await _run("2026年10月华北大区销售净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert "华北" in gate.clarification_card_payload.prompt_title
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_ka_customer_filter_is_clarified_not_silently_dropped() -> None:
    result = await _run("2026年10月销售口径KA客户净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert "KA" in gate.clarification_card_payload.prompt_title or "merchant_tier" in gate.clarification_card_payload.prompt_title
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_pipeline_exposes_semantic_mentions_and_complete_coverage() -> None:
    result = await _run("2026年10月销售口径华东大区净收入", scoped_user())
    report = result.coverage_report
    assert report is not None
    assert report.complete is True
    assert result.semantic_mentions
    assert {binding.status for binding in report.bindings} == {"BOUND"}
    assert {mention.kind for mention in result.semantic_mentions} >= {"TIME", "METRIC", "FILTER"}


@pytest.mark.asyncio
async def test_coverage_report_marks_unresolved_time_as_unbound() -> None:
    result = await _run("本月第一周销售净收入", scoped_user())
    report = result.coverage_report
    assert report is not None
    assert report.complete is False
    unbound = [binding for binding in report.bindings if binding.status == "UNBOUND"]
    assert unbound
    assert any(issue.kind == "TIME" and issue.action == "CLARIFY" for issue in report.issues)


@pytest.mark.asyncio
async def test_coverage_report_marks_topn_as_unsupported() -> None:
    result = await _run("2026年10月销售口径Top 10行业净收入", scoped_user())
    report = result.coverage_report
    assert report is not None
    assert any(
        binding.status == "UNSUPPORTED" and issue.kind == "ORDER"
        for binding in report.bindings
        for issue in report.issues
        if issue.mention_id == binding.mention_id
    )


@pytest.mark.asyncio
async def test_health_dag_grouping_is_out_of_scope_not_deferred_to_compiler() -> None:
    result = await _run("2026年10月健康分按行业拆分", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert result.step5_canonical_dsl is None
    assert any(
        issue.kind == "DIMENSION" and issue.action == "OUT_OF_SCOPE"
        for issue in result.coverage_report.issues
    )


@pytest.mark.asyncio
async def test_ytd_accumulation_is_clarified_not_silently_full_year() -> None:
    result = await _run("今年累计销售净收入", scoped_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert any(
        issue.kind == "TIME" and "累计" in issue.raw_text
        for issue in result.coverage_report.issues
    )


@pytest.mark.asyncio
async def test_cross_domain_grouping_is_clarified_not_compiled() -> None:
    result = await _run("2026年10月财务口径按销售大区净收入", all_scope_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "REQUIRE_USER_CLARIFICATION"
    assert any(
        issue.kind == "DIMENSION" and issue.action == "CLARIFY"
        for issue in result.coverage_report.issues
    )


@pytest.mark.asyncio
async def test_segment_without_physical_join_is_out_of_scope() -> None:
    result = await _run("2026年10月财务口径核心客户净收入", all_scope_user())
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "OUT_OF_SCOPE_GUIDED"
    assert any(
        issue.kind == "SEGMENT" and issue.action == "OUT_OF_SCOPE"
        for issue in result.coverage_report.issues
    )


@pytest.mark.asyncio
async def test_low_clearance_cannot_query_higher_privacy_metric() -> None:
    result = await _run("2026年10月财务口径净收入", all_scope_user(clearance=1))
    gate = result.step4_disambiguation_gate
    assert gate.gate_decision == "HARD_REJECT_PERMISSION"
    assert result.step5_canonical_dsl is None


@pytest.mark.asyncio
async def test_l2_auto_locked_questions_are_not_blocked_by_coverage_gate(tmp_path) -> None:
    """覆盖门不得把现有 300 条 L2 中本可回答的问法误杀。"""

    payload = load_eval_payload(tmp_path / "l2_eval_questions.json")
    reference = date.fromisoformat(payload["reference_date"])
    engine = _engine()
    security = all_scope_user()
    blocked: list[tuple[str, str, str]] = []
    for question in payload["questions"]:
        if question["expected_gate"] != "AUTO_LOCKED":
            continue
        result = await engine.run(
            IntentRequest(
                trace_id=f"cov-{question['id']}-trace",
                query=question["query"],
                security=security,
                reference_date=reference,
                clarification_answers=question.get("clarification_answers") or {},
            )
        )
        actual = result.step4_disambiguation_gate.gate_decision
        if actual != "AUTO_LOCKED":
            blocked.append((question["id"], question["query"], actual))
    assert not blocked, f"coverage gate blocked L2 questions: {blocked[:10]}"
