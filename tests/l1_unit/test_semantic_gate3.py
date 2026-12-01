"""C3/C4 语义契约：编译器能力边界 + Gate 3 确定性回读。"""

from __future__ import annotations

from datetime import date

import pytest
from contracts.intent_dsl_v3 import HavingPredicate, SortLimit
from contracts.semantic_evidence import CoverageIssue
from services.core.intent_engine import IntentEngine, IntentRequest
from services.core.semantic_compiler import (
    CompileInput,
    CompileRejected,
    SemanticCompiler,
)
from services.core.verification_harness import verify_semantics

from tests.support import all_scope_user, scoped_user

REF = date(2026, 12, 1)


async def _pipeline(query: str, security=None):
    return await IntentEngine(use_llm=False).run(
        IntentRequest(
            trace_id="gate3-0001-trace",
            query=query,
            security=security or scoped_user(),
            reference_date=REF,
        )
    )


@pytest.mark.asyncio
async def test_compiler_rejects_unimplemented_sort_instead_of_ignoring_it() -> None:
    result = await _pipeline("2026年10月销售口径净收入")
    plan = result.step5_canonical_dsl
    assert plan is not None
    tampered = plan.model_copy(
        update={"sort_limit": SortLimit(order_by=({"field": "value", "direction": "DESC"},), limit=10)}
    )
    compiled_input = CompileInput(
        plan=tampered,
        security=result.user_security_context,
        grounding=result.step3_ontology_grounding,
        anchors=result.step1_temporal_coref.time_anchors,
    )
    with pytest.raises(CompileRejected, match="排序"):
        SemanticCompiler().compile(compiled_input)


@pytest.mark.asyncio
async def test_compiler_rejects_non_dag_having_instead_of_dropping_it() -> None:
    result = await _pipeline("2026年10月销售口径净收入")
    plan = result.step5_canonical_dsl
    assert plan is not None
    assert plan.locked_metrics == ("metric://sales/net_revenue@v1",)
    tampered = plan.model_copy(
        update={
            "having_predicates": (
                HavingPredicate(
                    metric_uri="metric://sales/net_revenue@v1",
                    operator="GT",
                    threshold_value=100.0,
                    threshold_source="USER_EXPLICIT",
                ),
            )
        }
    )
    compiled_input = CompileInput(
        plan=tampered,
        security=result.user_security_context,
        grounding=result.step3_ontology_grounding,
        anchors=result.step1_temporal_coref.time_anchors,
    )
    with pytest.raises(CompileRejected, match="HAVING"):
        SemanticCompiler().compile(compiled_input)


@pytest.mark.asyncio
async def test_gate3_passes_when_compiled_interpretation_matches_evidence() -> None:
    result = await _pipeline("2026年10月销售口径华东大区净收入")
    assert result.coverage_report is not None
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    report = verify_semantics(result.coverage_report, bundle.interpretation)
    assert report.ok is True, report.violations


@pytest.mark.asyncio
async def test_gate3_binds_ambiguous_metric_to_selected_domain() -> None:
    result = await _pipeline("2026年10月财务口径净收入", security=all_scope_user())
    assert result.coverage_report is not None
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    assert bundle.interpretation is not None
    assert bundle.interpretation.metrics == ("metric://finance/net_revenue@v1",)
    report = verify_semantics(result.coverage_report, bundle.interpretation)
    assert report.ok is True, report.violations


@pytest.mark.asyncio
async def test_gate3_rejects_interpretation_that_drops_bound_metric() -> None:
    result = await _pipeline("2026年10月销售口径净收入")
    assert result.coverage_report is not None
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    assert bundle.interpretation is not None
    tampered = bundle.interpretation.model_copy(update={"metrics": ()})
    report = verify_semantics(result.coverage_report, tampered)
    assert report.ok is False
    assert any(violation.code == "ERR_SEMANTIC_METRIC_MISSING" for violation in report.violations)


@pytest.mark.asyncio
async def test_gate3_requires_every_mention_to_have_a_binding() -> None:
    result = await _pipeline("2026年10月销售口径净收入")
    assert result.coverage_report is not None
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    tampered = result.coverage_report.model_copy(update={"bindings": ()})
    report = verify_semantics(tampered, bundle.interpretation)
    assert report.ok is False
    assert any(violation.code == "ERR_SEMANTIC_BINDING_MISSING" for violation in report.violations)


@pytest.mark.asyncio
async def test_gate3_rejects_incomplete_coverage_report() -> None:
    result = await _pipeline("2026年10月销售口径净收入")
    assert result.coverage_report is not None
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    issue = (
        result.coverage_report.issues[0]
        if result.coverage_report.issues
        else CoverageIssue(
            kind="FILTER",
            raw_text="测试",
            action="CLARIFY",
            detail="测试用未绑定元素",
        )
    )
    tampered = result.coverage_report.model_copy(update={"issues": (issue,)})
    report = verify_semantics(tampered, bundle.interpretation)
    assert report.ok is False
    assert any(violation.code == "ERR_SEMANTIC_UNBOUND_ELEMENT" for violation in report.violations)
