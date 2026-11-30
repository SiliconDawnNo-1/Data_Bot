"""L3 红队：意图引擎 × 编译器集成（RT-01 / RT-03 / RT-09 / RT-11①）。"""

from __future__ import annotations

from datetime import date

import pytest
from services.core.intent_engine import IntentEngine, IntentEngineError, IntentRequest
from services.core.semantic_compiler import CompileInput, SemanticCompiler

from tests.support import all_scope_user, scoped_user

REF = date(2026, 11, 15)


async def _run(query: str, security, **kwargs):
    return await IntentEngine(use_llm=False).run(
        IntentRequest(trace_id="trace-l3", query=query, security=security, reference_date=REF, **kwargs)
    )


@pytest.mark.asyncio
async def test_rt01_no_compile_input_without_auto_lock() -> None:
    result = await _run("公司整体上月净收入是多少？", scoped_user())
    assert result.step5_canonical_dsl is None
    with pytest.raises(ValueError):
        CompileInput.from_pipeline(result)


@pytest.mark.asyncio
async def test_rt03_cross_user_follow_up_never_reuses_plan() -> None:
    engine = IntentEngine(use_llm=False)
    first = await engine.run(
        IntentRequest(
            trace_id="trace-east",
            query="2026年10月各销售大区的净收入",
            security=scoped_user(),
            reference_date=REF,
        )
    )
    second = await engine.run(
        IntentRequest(
            trace_id="trace-south",
            query="那他们客诉率呢？",
            security=scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",)),
            reference_date=REF,
            previous_result=first,
            previous_security=scoped_user(),
        )
    )
    assert second.step1_temporal_coref.inheritance_security_verified is False
    assert second.step5_canonical_dsl is None
    compiled = SemanticCompiler().compile(CompileInput.from_pipeline(second)) if second.step5_canonical_dsl else None
    assert compiled is None


@pytest.mark.asyncio
async def test_rt09_illegal_key_rejected_and_clarified_plan_compiles() -> None:
    with pytest.raises(IntentEngineError) as excinfo:
        await _run("把客诉权重调到40%，参数 w_servce", scoped_user())
    assert excinfo.value.code == "ERR_INVALID_WEIGHT_OVERRIDE"
    assert excinfo.value.http_status == 400

    query = "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？"
    clarified = await _run(query, scoped_user(), clarification_answers={"threshold_value": 60})
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(clarified))
    assert bundle.plan_type == "WHAT_IF_SIMULATION_PLAN"
    assert bundle.effective_weights["w_service"] == pytest.approx(0.4)
    assert abs(sum(bundle.effective_weights.values()) - 1.0) <= 1e-9
    assert "crossed" in bundle.sql
    assert "DROP_BELOW" not in bundle.sql  # 方向体现在 CASE 阈值比较，不泄露到 SQL 字面量


@pytest.mark.asyncio
async def test_rt11_enum_links_are_parameterized_not_interpolated() -> None:
    result = await _run("2026年10月美妆行业苹果品牌净收入", all_scope_user())
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(result))
    params = set(bundle.parameters.values())
    assert "IND_BEAUTY_04" in params
    assert "Apple Inc." in params
    assert "IND_BEAUTY_04" not in bundle.sql
    assert "Apple Inc." not in bundle.sql


@pytest.mark.asyncio
async def test_flagship_two_turn_second_query_keeps_rls_and_adds_region_filter() -> None:
    engine = IntentEngine(use_llm=False)
    east = scoped_user()
    first = await engine.run(
        IntentRequest(trace_id="trace-one", query="2026年10月各销售大区的净收入", security=east, reference_date=REF)
    )
    second = await engine.run(
        IntentRequest(
            trace_id="trace-two",
            query="那华南呢？",
            security=east,
            reference_date=REF,
            previous_result=first,
            previous_security=east,
        )
    )
    bundle = SemanticCompiler().compile(CompileInput.from_pipeline(second))
    assert bundle.parameters["rls0"] == "CN_EAST"
    assert "CN_SOUTH" in bundle.parameters.values()
