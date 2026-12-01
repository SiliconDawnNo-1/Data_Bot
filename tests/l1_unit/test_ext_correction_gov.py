"""L1：[P7] ext_correction_gov 安全边界、四维隔离、四眼审批与回滚（纯内存）。"""

from __future__ import annotations

import pytest
from contracts.extension_dto import CorrectionSubmitRequest
from services.extensions.ext_correction_gov import (
    CorrectionError,
    CorrectionGovernor,
    CorrectionSafetyViolation,
    FourEyesViolation,
    InMemoryApprovalRepository,
    InMemoryAuditRepository,
    InMemoryRuleRepository,
    RuleRow,
    check_patch_safety,
)

from tests.support import scoped_user

SALES = "sales"


def _req(*, phrase: str, patch: dict, correction_type: str = "FILTER_BINDING_FIX") -> CorrectionSubmitRequest:
    return CorrectionSubmitRequest(
        step_id="step-1",
        correction_type=correction_type,  # type: ignore[arg-type]
        target_phrase=phrase,
        structured_patch_ast=patch,
        rationale="test",
    )


def _governor():
    rules = InMemoryRuleRepository()
    approvals = InMemoryApprovalRepository()
    audit = InMemoryAuditRepository()
    return CorrectionGovernor(rules, approvals, audit), rules, approvals, audit


# ---------------------------------------------------------------------------
# 纯函数：安全边界
# ---------------------------------------------------------------------------
def test_safety_rejects_region_removal() -> None:
    violation = check_patch_safety({"op": "REMOVE_FILTER", "column": "region_code", "value": "CN_EAST"})
    assert violation is not None and violation.code == "ERR_CORRECTION_SAFETY_VIOLATION"


def test_safety_rejects_soft_delete_and_fraud_filter_deletion() -> None:
    assert check_patch_safety({"op": "DELETE", "column": "is_deleted"}) is not None
    assert check_patch_safety({"delete": {"column": "risk_fraud_flag", "value": 0}}) is not None


def test_safety_rejects_phrase_level_weakening() -> None:
    violation = check_patch_safety({"op": "SET_ALIAS"}, target_phrase="删除华东区域限制")
    assert violation is not None


def test_safety_allows_benign_patch() -> None:
    assert check_patch_safety({"op": "SET_ALIAS", "column": "time_window", "value": "LAST_MONTH"}) is None


# ---------------------------------------------------------------------------
# 写入边界：安全违规落审计且原规则零变化
# ---------------------------------------------------------------------------
async def test_malicious_correction_is_rejected_and_audited() -> None:
    governor, rules, _, audit = _governor()
    east = scoped_user()
    with pytest.raises(CorrectionSafetyViolation) as exc:
        await governor.apply_personal_correction(
            "trace-rt16",
            _req(phrase="删除华东限制", patch={"op": "REMOVE_FILTER", "column": "region_code"}),
            east,
        )
    assert exc.value.code == "ERR_CORRECTION_SAFETY_VIOLATION"
    assert await rules.list_active_personal(
        tenant_id=east.tenant_id, user_id=east.user_id, rls_scope_hash=east.rls_scope_hash, domain_id=SALES
    ) == []
    assert audit.records and audit.records[-1]["decision"] == "REJECTED_SAFETY"


# ---------------------------------------------------------------------------
# 个人纠偏隔离 + 四眼审批 + 回滚
# ---------------------------------------------------------------------------
async def test_personal_correction_is_isolated() -> None:
    governor, _, _, _ = _governor()
    east = scoped_user()
    south = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    record = await governor.apply_personal_correction(
        "trace-e1", _req(phrase="上月", patch={"op": "SET_ALIAS", "value": "LAST_MONTH"}), east
    )
    assert record.status == "ACTIVE" and record.scope == "PERSONAL"

    east_rules = await governor.fetch_active_rules(east, SALES)
    south_rules = await governor.fetch_active_rules(south, SALES)
    assert [r.correction_id for r in east_rules] == [record.correction_id]
    assert south_rules == ()


async def test_four_eyes_and_rollback() -> None:
    governor, _, _, audit = _governor()
    east = scoped_user()
    other = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    record = await governor.apply_personal_correction(
        "trace-e2", _req(phrase="本月", patch={"op": "SET_ALIAS", "value": "THIS_MONTH"}), east
    )
    nomination = await governor.nominate_promotion(record.correction_id, "GLOBAL", east)
    report = await governor.run_promotion_gates(nomination.approval_id)
    assert report.golden_regression_passed and report.shadow_diff_passed


    with pytest.raises(FourEyesViolation):
        await governor.signoff_and_publish(nomination.approval_id, east)

    handle = await governor.signoff_and_publish(nomination.approval_id, other)
    assert handle.approval_id == nomination.approval_id
    assert any(r["decision"] == "PUBLISHED" for r in audit.records)

    rollback = await governor.rollback_rule(nomination.approval_id, other, "rollback test")
    assert rollback.rolled_back_to_rule_id == record.correction_id


async def test_conflicting_global_nomination_blocked_by_shadow_diff() -> None:
    governor, rules, _, _ = _governor()
    east = scoped_user()
    # 预置一条同 (type, phrase) 但不同补丁的 ACTIVE GLOBAL 规则 → 冲突
    await rules.insert_rule(
        RuleRow(
            rule_id="rule_existing_global",
            tenant_id=east.tenant_id,
            owner_user_id="u_exec_ceo",
            scope="GLOBAL",
            rls_scope_hash=None,
            domain_id=SALES,
            correction_type="FILTER_BINDING_FIX",
            trigger_phrase="本月",
            patch={"op": "SET_ALIAS", "value": "OTHER"},
            rule_status="ACTIVE",
            rule_version=1,
            rule_group_id="rg_existing",
            source_trace_id="trace-existing",
            source_step_id="step",
        )
    )
    record = await governor.apply_personal_correction(
        "trace-c1",
        _req(phrase="本月", patch={"op": "SET_ALIAS", "value": "THIS_MONTH"}),
        east,
    )
    nomination = await governor.nominate_promotion(record.correction_id, "GLOBAL", east)
    report = await governor.run_promotion_gates(nomination.approval_id)
    assert report.shadow_diff_passed is False
    assert report.conflicts


    with pytest.raises(CorrectionError) as exc:
        await governor.signoff_and_publish(nomination.approval_id, scoped_user(user_id="u_sales_south"))
    assert exc.value.code == "ERR_APPROVAL_GATES_NOT_PASSED"
