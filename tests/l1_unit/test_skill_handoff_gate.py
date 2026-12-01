"""L1：[P2] Hook_PostStep2 接管门控边界（防止可回答问题/受保护澄清被技能劫持）。"""

from __future__ import annotations

from types import SimpleNamespace

from services.core.api.orchestrator import _skill_handoff_allowed
from services.core.intent_engine.query_semantics import asks_cross_domain


def _pipeline(gate: str, *, reason: str | None = None, domain_intent: str = "SINGLE_DOMAIN"):
    payload = SimpleNamespace(reason_code=reason) if reason is not None else None
    return SimpleNamespace(
        step4_disambiguation_gate=SimpleNamespace(
            gate_decision=gate, clarification_card_payload=payload
        ),
        step2_intent_slots=SimpleNamespace(domain_intent=domain_intent),
    )


def test_auto_locked_and_hard_rejects_are_never_hijacked() -> None:
    assert _skill_handoff_allowed(_pipeline("AUTO_LOCKED")) is False
    assert _skill_handoff_allowed(_pipeline("HARD_REJECT_PERMISSION")) is False
    assert _skill_handoff_allowed(_pipeline("HARD_REJECT_GRAIN_MISMATCH")) is False


def test_only_missing_required_slot_clarification_can_be_taken_over() -> None:
    assert (
        _skill_handoff_allowed(
            _pipeline("REQUIRE_USER_CLARIFICATION", reason="MISSING_REQUIRED_SLOT")
        )
        is True
    )
    for protected in (
        "UNDEFINED_THRESHOLD_CONSTANT",
        "COMPANY_WIDE_SCOPE_CONFIRM",
        "CROSS_DOMAIN_AMBIGUITY",
    ):
        assert (
            _skill_handoff_allowed(_pipeline("REQUIRE_USER_CLARIFICATION", reason=protected))
            is False
        )


def test_out_of_scope_guided_allowed_but_company_wide_blocked() -> None:
    assert _skill_handoff_allowed(_pipeline("OUT_OF_SCOPE_GUIDED"), query="收入为什么下降") is True
    assert (
        _skill_handoff_allowed(
            _pipeline("OUT_OF_SCOPE_GUIDED", domain_intent="COMPANY_WIDE"), query="公司整体收入"
        )
        is False
    )


def test_multi_domain_compare_and_cross_domain_phrasing_are_blocked() -> None:
    assert (
        _skill_handoff_allowed(
            _pipeline("OUT_OF_SCOPE_GUIDED", domain_intent="MULTI_DOMAIN_COMPARE"),
            query="三部门收入为什么下降",
        )
        is False
    )
    for query in (
        "收入异常，帮我看下哪个部门",
        "各部门收入为什么下降",
        "跨部门收入对比",
        "各个部门收入为什么下降",
        "每个部门收入为什么下降",
        "全部部门收入为什么下降",
        "哪个事业部收入异常",
        "各团队收入为什么下降",
        " 各  个 部门，收入为什么下降？",
        "两部门收入为什么下降",
        "四个部门收入为什么下降",
        "多个部门收入为什么下降",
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
    ):
        assert (
            _skill_handoff_allowed(
                _pipeline("REQUIRE_USER_CLARIFICATION", reason="MISSING_REQUIRED_SLOT"),
                query=query,
            )
            is False
        ), query


def test_cross_domain_detector_does_not_over_block_single_domain_phrasing() -> None:
    for query in (
        "全部门店收入为什么下降",
        "2026年10月各销售大区的净收入",
        "各商户的销售",
        "销售部门的收入",
    ):
        assert asks_cross_domain(query) is False, query
