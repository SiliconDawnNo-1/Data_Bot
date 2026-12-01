"""L1：[P2] ext_guided_skills — Top-1 路由 F1 / 槽位链接 / 剧本编译 / 沙箱归因。"""

from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest
from contracts.extension_dto import ExtensionQueryResult
from contracts.security import RlsOrgScope, UserSecurityContext
from databot_seed.generator import build_dataset
from services.core.config import repo_root
from services.core.sandbox import SandboxRunner
from services.core.semantic_compiler import default_catalog
from services.extensions.ext_guided_skills import (
    GuidedSkillsService,
    PlaybookError,
    PlaybookExecutor,
    SkillError,
    load_skills,
)

from tests.support import fake_receipt

EVAL = json.loads(
    (repo_root() / "tests" / "fixtures" / "skill_routing_eval.json").read_text(encoding="utf-8")
)
SKILLS = EVAL["skills"]
SALES = "metric://sales/net_revenue@v1"
PAYMENT = "metric://sales/payment_collected@v1"
MARGIN = "skill://finance/margin_bridge_review@v1"
REVENUE = "skill://sales/revenue_drop_diagnosis@v1"
COHORT = "skill://ops/cohort_retention_playbook@v1"


class _AllCertified:
    def is_certified(self, metric_uri: str) -> bool:
        return True


def _user(domain: str) -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id=f"u_{domain}_analyst",
        primary_dept_id=f"dept_{domain}",
        primary_domain_id=domain,
        sensitivity_clearance=2,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",)),
    )


USERS = {"sales": _user("sales"), "ops": _user("ops"), "finance": _user("finance")}


def _service() -> GuidedSkillsService:
    return GuidedSkillsService(
        runner=SandboxRunner(),
        metric_catalog=_AllCertified(),
        clock=lambda: date(2026, 11, 15),
    )


def test_skill_routing_top1_macro_f1_at_least_095() -> None:
    skills = load_skills().skills
    from services.extensions.ext_guided_skills.matcher import match_skills

    stats = {key: {"tp": 0, "fp": 0, "fn": 0} for key in SKILLS}
    threshold = 0.75
    for case in EVAL["cases"]:
        ctx = USERS[case["user"]]
        candidates = match_skills(skills, case["query"], ctx)
        routed = (
            candidates[0].skill_uri
            if candidates and candidates[0].match_score >= threshold
            else "CORE"
        )
        expected = SKILLS.get(case["expected"], "CORE")
        assert routed == expected, f"路由错误: {case['query']!r} → {routed}（期望 {expected}）"
        for key, uri in SKILLS.items():
            if routed == uri and expected == uri:
                stats[key]["tp"] += 1
            elif routed == uri and expected != uri:
                stats[key]["fp"] += 1
            elif routed != uri and expected == uri:
                stats[key]["fn"] += 1

    f1_scores: list[float] = []
    for key, counts in stats.items():
        tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        f1_scores.append(f1)
        assert counts["fn"] == 0, f"{key} 存在漏路由"
        assert counts["fp"] == 0, f"{key} 存在错路由"
    assert sum(f1_scores) / len(f1_scores) >= 0.95
    # 负例在上面的逐条断言中已要求必须回落 CORE（普通查数绝不被技能劫持）


async def test_slot_defaults_bind_metric_and_window() -> None:
    service = _service()
    user = USERS["sales"]
    result = await service.validate_slots(REVENUE, {}, user)
    assert result.valid is True
    assert result.normalized_slots == {
        "target_metric": SALES,
        "time_window": "LAST_7D_VS_PRIOR_WEEK",
    }


async def test_slot_rejects_invalid_metric_and_unknown_slot() -> None:
    service = _service()
    user = USERS["sales"]
    result = await service.validate_slots(REVENUE, {"target_metric": MARGIN}, user)
    assert result.valid is False
    assert any("ERR_SKILL_SLOT_INVALID" in error for error in result.errors)

    result = await service.validate_slots(REVENUE, {"drill_dims": ["region"]}, user)
    assert result.valid is False
    assert any("ERR_SKILL_UNKNOWN_SLOT" in error for error in result.errors)


async def test_margin_requires_explicit_accounting_period() -> None:
    service = _service()
    user = USERS["finance"]
    validation = await service.validate_slots(MARGIN, {}, user)
    assert validation.valid is False
    assert validation.missing_slots == ("time_window",)
    with pytest.raises(SkillError) as exc:
        await service.compile_playbook(MARGIN, {}, user)
    assert exc.value.code == "ERR_SKILL_MISSING_REQUIRED_SLOT"


async def test_compile_playbook_builds_bounded_parameterized_plans() -> None:
    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(REVENUE, {}, user)
    assert plan.skill_uri == REVENUE
    assert len(plan.sub_plans) == 2
    assert plan.max_subqueries == 8
    baseline, current = plan.sub_plans
    assert baseline.locked_metrics == (SALES,)
    assert baseline.per_metric_time[0].start_date == "2026-11-02"
    assert baseline.per_metric_time[0].end_date == "2026-11-08"
    assert current.per_metric_time[0].start_date == "2026-11-09"
    assert current.per_metric_time[0].end_date == "2026-11-15"
    assert current.per_metric_time[0].not_ready_policy == "ABSTAIN_NULL"
    # 剧本只声明参数化 DSL 骨架，零裸 SQL 字段
    assert "sql" not in current.model_dump(mode="json")


async def test_margin_playbook_accepts_explicit_window() -> None:
    service = _service()
    user = USERS["finance"]
    slots = {
        "time_window": {
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "comparison_start_date": "2026-09-01",
            "comparison_end_date": "2026-09-30",
        }
    }
    plan = await service.compile_playbook(MARGIN, slots, user)
    assert len(plan.sub_plans) == 2
    assert plan.sub_plans[0].per_metric_time[0].start_date == "2026-09-01"


def test_margin_attribution_reproduces_trap07_top3() -> None:
    service = _service()
    rows = build_dataset().rows("dws_merchant_margin_m")
    outcome = service.attribute(
        MARGIN,
        baseline_rows=[row for row in rows if row["stat_month"] == "2026-09"],
        current_rows=[row for row in rows if row["stat_month"] == "2026-10"],
    )
    assert outcome.certification_level == "EXPLORATORY"
    assert outcome.payload["total_delta_pp"] == pytest.approx(-2.40, abs=1e-6)
    assert outcome.payload["mix_effect_pp"] == pytest.approx(-0.65, abs=1e-6)
    assert outcome.payload["rate_effect_pp"] == pytest.approx(-1.75, abs=1e-6)
    assert outcome.payload["residual"] == pytest.approx(0.0, abs=1e-12)
    assert outcome.payload["waterfall_balanced"] is True
    codes = [cause["code"] for cause in outcome.root_causes]
    # 埋点 Top-3 根因必须 100% 命中结构与费率两条主线 + 受影响商户费率下滑
    assert {"RATE_EFFECT", "MIX_EFFECT"} <= set(codes)
    assert any(code.startswith("SEGMENT_RATE_DROP:M_MARGIN_A") for code in codes)
    assert "-2.40pp" in outcome.summary


def test_revenue_attribution_uses_adtributor_surprise() -> None:
    service = _service()
    outcome = service.attribute(
        REVENUE,
        baseline_rows=[
            {"dimension_value": "CN_EAST", "value": 60.0},
            {"dimension_value": "CN_SOUTH", "value": 40.0},
        ],
        current_rows=[
            {"dimension_value": "CN_EAST", "value": 20.0},
            {"dimension_value": "CN_SOUTH", "value": 80.0},
        ],
    )
    assert outcome.certification_level == "EXPLORATORY"
    assert outcome.root_causes[0]["code"] == "SLICE_SURPRISE:CN_SOUTH"
    assert outcome.payload["baseline_total"] == pytest.approx(100.0)


def test_skill_visibility_enforces_domain_permission() -> None:
    service = _service()
    sales_user = USERS["sales"]
    assert [skill["skill_uri"] for skill in service.list_skills(sales_user)] == [REVENUE]
    with pytest.raises(SkillError) as exc:
        service.start_session(MARGIN, sales_user)
    assert exc.value.http_status == 403


def test_guided_session_fills_slots_then_compiles() -> None:
    service = _service()
    user = USERS["sales"]
    session = service.start_session(REVENUE, user)
    assert session.status == "NEED_SLOTS"
    assert session.missing_slots == ()
    assert session.prefilled_slots["target_metric"] == SALES

    ready = service.submit_slots(session.session_id, {}, user)
    assert ready.status == "READY"
    assert ready.plan is not None and len(ready.plan.sub_plans) == 2

    margin_session = service.start_session(MARGIN, USERS["finance"])
    assert margin_session.missing_slots == ("time_window",)
    still_waiting = service.submit_slots(margin_session.session_id, {}, USERS["finance"])
    assert still_waiting.status == "NEED_SLOTS"
    done = service.submit_slots(
        margin_session.session_id,
        {
            "time_window": {
                "start_date": "2026-10-01",
                "end_date": "2026-10-31",
                "comparison_start_date": "2026-09-01",
                "comparison_end_date": "2026-09-30",
            }
        },
        USERS["finance"],
    )
    assert done.status == "READY"


def test_cohort_attribution_detects_cliff() -> None:
    service = _service()
    from services.core.sandbox import CohortCurve

    outcome = service.attribute(
        COHORT,
        curves=[
            CohortCurve("2026-08", (1.0, 0.80, 0.55, 0.50), segment="CN_EAST"),
            CohortCurve("2026-09", (1.0, 0.60, 0.20, 0.18), segment="CN_SOUTH"),
        ],
    )
    assert outcome.certification_level == "EXPLORATORY"
    assert any(cause["code"].startswith("COHORT_CLIFF") for cause in outcome.root_causes)


# --------------------------------------------------------------------------
# 剧本执行器：用户并发槽（默认 2）排队，杜绝 12 槽预占死锁
# --------------------------------------------------------------------------


class _SlowEngine:
    def __init__(self) -> None:
        self.calls = 0
        self.active = 0
        self.peak = 0

    async def compile_and_execute(self, *, plan, security, trace_id):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0.01)
            return ExtensionQueryResult(
                receipt=fake_receipt(
                    trace_id=trace_id, certification="CERTIFIED", user_id=security.user_id
                ),
                columns=("value_0",),
                rows=((float(self.calls),),),
            )
        finally:
            self.active -= 1


async def test_playbook_executor_caps_user_concurrency() -> None:
    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(REVENUE, {}, user)
    six = plan.model_copy(update={"sub_plans": tuple(plan.sub_plans * 3)})
    engine = _SlowEngine()
    executor = PlaybookExecutor(engine, max_user_concurrency=2)
    results = await executor.execute(six, user, trace_id="skill-exec-0001")
    assert len(results) == 6
    assert engine.calls == 6
    assert engine.peak <= 2


async def test_playbook_executor_rejects_oversized_plan() -> None:
    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(REVENUE, {}, user)
    six = plan.model_copy(update={"sub_plans": tuple(plan.sub_plans * 3)})
    executor = PlaybookExecutor(_SlowEngine(), max_user_concurrency=2, max_subqueries=3)
    with pytest.raises(PlaybookError) as exc:
        await executor.execute(six, user, trace_id="skill-exec-0002")
    assert exc.value.code == "ERR_SKILL_PLAYBOOK_TOO_LARGE"


async def test_service_executes_playbook_through_injected_executor() -> None:
    engine = _SlowEngine()
    service = GuidedSkillsService(
        runner=SandboxRunner(),
        executor=PlaybookExecutor(engine),
        clock=lambda: date(2026, 11, 15),
    )
    results = await service.execute_playbook(
        REVENUE, {}, USERS["sales"], trace_id="skill-exec-0003"
    )
    assert len(results) == 2
    assert engine.calls == 2


async def test_compile_honors_selected_target_metric() -> None:
    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(REVENUE, {"target_metric": PAYMENT}, user)
    assert all(sub.locked_metrics == (PAYMENT,) for sub in plan.sub_plans)
    assert all(binding.metric_uri == PAYMENT for sub in plan.sub_plans for binding in sub.per_metric_time)


async def test_compile_uses_reference_date_for_relative_window() -> None:
    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(
        REVENUE, {}, user, reference_date=date(2026, 9, 10)
    )
    assert plan.sub_plans[1].per_metric_time[0].start_date == "2026-09-04"
    assert plan.sub_plans[1].per_metric_time[0].end_date == "2026-09-10"


def test_uncertified_skill_is_marked_and_rejected() -> None:
    service = GuidedSkillsService(
        runner=SandboxRunner(),
        metric_catalog=default_catalog(),
        clock=lambda: date(2026, 11, 15),
    )
    finance = USERS["finance"]
    listing = service.list_skills(finance)
    assert listing[0]["executable"] is False
    with pytest.raises(SkillError) as exc:
        service.start_session(MARGIN, finance)
    assert exc.value.code == "ERR_SKILL_METRIC_NOT_CERTIFIED"
    assert exc.value.http_status == 503

    sales = USERS["sales"]
    assert service.list_skills(sales)[0]["executable"] is True


class _FailingEngine:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def compile_and_execute(self, *, plan, security, trace_id):
        raise self._error


async def test_executor_maps_query_engine_error_and_deadline() -> None:
    from services.core.spi.protocols import QueryEngineError

    service = _service()
    user = USERS["sales"]
    plan = await service.compile_playbook(REVENUE, {}, user)
    engine_error = QueryEngineError("ERR_GATE2_REJECTED", "被 Gate 2 拒绝", http_status=403)
    executor = PlaybookExecutor(_FailingEngine(engine_error))
    with pytest.raises(QueryEngineError) as exc:
        await executor.execute(plan, user, trace_id="skill-exec-err")
    assert exc.value.code == "ERR_GATE2_REJECTED"

    class _SlowEngine:
        async def compile_and_execute(self, *, plan, security, trace_id):
            await asyncio.sleep(0.2)
            return None

    deadline_executor = PlaybookExecutor(_SlowEngine(), deadline_ms=20)
    with pytest.raises(PlaybookError) as deadline:
        await deadline_executor.execute(plan, user, trace_id="skill-exec-deadline")
    assert deadline.value.code == "ERR_SKILL_DEADLINE_EXCEEDED"


async def test_unexecutable_skill_never_routes_users_into_dead_end() -> None:
    from contracts.intent_dsl_v3 import Step2IntentSlots

    service = GuidedSkillsService(
        runner=SandboxRunner(),
        metric_catalog=default_catalog(),
        clock=lambda: date(2026, 11, 15),
    )
    slots = Step2IntentSlots(
        primary_intent="ANOMALY_ROOT_CAUSE",
        domain_intent="SINGLE_DOMAIN",
    )
    candidates = await service.match_skills(
        slots, USERS["finance"], query="毛利率为什么下降了？"
    )
    assert candidates == ()

    sales_candidates = await service.match_skills(
        slots, USERS["sales"], query="华东最近营收怎么掉了？"
    )
    assert [candidate.skill_uri for candidate in sales_candidates] == [REVENUE]
