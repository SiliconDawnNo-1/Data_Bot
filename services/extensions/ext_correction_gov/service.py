"""[P7] ext_correction_gov：步级纠偏安全边界 + 四眼审批 + Golden/Shadow Diff + 一键回滚。

边界（SPI ``CorrectionApprover``）：读路径 FAIL_OPEN，写路径 **FAIL_CLOSED**。

- 任何试图删除 ``region`` 限制或 ``is_deleted`` / ``risk_fraud_flag`` 强制过滤的补丁，
  写入前即判违规：落安全审计日志并返回 ``403 ERR_CORRECTION_SAFETY_VIOLATION``（RT-16），
  原规则零变化；
- 个人纠偏严格按 ``(user_id, rls_scope_hash, domain)`` 隔离，只对本人可见（RT-17）；
- 提名 TEAM/GLOBAL 必须过 Golden 回归 + Shadow Diff，且需要 ``approver_id != submitter_id``
  的四眼签发（DB CHECK 与 API 双层强制），支持一键回滚（RT-17）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from contracts.extension_dto import (
    CorrectionNominationRecord,
    CorrectionRuleRecord,
    CorrectionSubmitRequest,
    PromotionGateReport,
    PublishedRuleHandle,
    RollbackReceipt,
)
from contracts.security import UserSecurityContext
from fastapi import APIRouter, Request

from services.extensions._http import (
    authenticate,
    disabled_response,
    error_response,
    extension_enabled,
    read_json,
    validate_body,
)

from .repository import (
    ApprovalRepository,
    ApprovalRow,
    AuditRepository,
    RuleRepository,
    RuleRow,
)
from .safety import check_patch_safety

_TYPE_MAP = {
    "ALIAS_FIX": "SYNONYM_MAPPING",
    "FILTER_BINDING_FIX": "FILTER_BINDING_FIX",
    "DEFAULT_WINDOW_FIX": "TEMPORAL_POLICY_PREF",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CorrectionError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status


class CorrectionSafetyViolation(CorrectionError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, http_status=403)


class FourEyesViolation(CorrectionError):
    def __init__(self) -> None:
        super().__init__(
            "ERR_FOUR_EYES_VIOLATION",
            "TEAM/GLOBAL 规则禁止提交者自审签发（approver_id 必须不同于 submitter_id）",
            http_status=403,
        )


class CorrectionNotFound(CorrectionError):
    def __init__(self, message: str) -> None:
        super().__init__("ERR_CORRECTION_NOT_FOUND", message, http_status=404)


class CorrectionGovernor:
    """``CorrectionApprover`` v1 实现。"""

    def __init__(
        self,
        rules: RuleRepository,
        approvals: ApprovalRepository,
        audit: AuditRepository,
    ) -> None:
        self._rules = rules
        self._approvals = approvals
        self._audit = audit

    # -- 写：个人纠偏（FAIL_CLOSED） --------------------------------------
    async def apply_personal_correction(
        self, trace_id: str, req: CorrectionSubmitRequest, ctx: UserSecurityContext
    ) -> CorrectionRuleRecord:
        correction_type = _TYPE_MAP.get(req.correction_type, "FILTER_BINDING_FIX")
        domain_id = ctx.primary_domain_id
        group_id = "rg_" + _sha(
            f"{ctx.tenant_id}|{ctx.user_id}|{req.target_phrase}|{correction_type}"
        )[:32]
        rule_id = "rule_" + _sha(f"{group_id}|1")[:32]
        violation = check_patch_safety(req.structured_patch_ast, target_phrase=req.target_phrase)
        if violation is not None:
            await self._audit.append(
                audit_id=_audit_id(rule_id, "REJECTED_SAFETY"),
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                trace_id=trace_id,
                step_id=req.step_id,
                decision="REJECTED_SAFETY",
                violation_code=violation.code,
                patch=req.structured_patch_ast,
                rationale=req.rationale,
            )
            raise CorrectionSafetyViolation(violation.code, violation.reason)
        row = RuleRow(
            rule_id=rule_id,
            tenant_id=ctx.tenant_id,
            owner_user_id=ctx.user_id,
            scope="PERSONAL",
            rls_scope_hash=ctx.rls_scope_hash,
            domain_id=domain_id,
            correction_type=correction_type,
            trigger_phrase=req.target_phrase,
            patch=dict(req.structured_patch_ast),
            rule_status="ACTIVE",
            rule_version=1,
            rule_group_id=group_id,
            source_trace_id=trace_id,
            source_step_id=req.step_id,
        )
        await self._rules.insert_rule(row)
        await self._audit.append(
            audit_id=_audit_id(rule_id, "ACCEPTED_PERSONAL"),
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            trace_id=trace_id,
            step_id=req.step_id,
            decision="ACCEPTED_PERSONAL",
            violation_code=None,
            patch=req.structured_patch_ast,
            rationale=req.rationale,
        )
        return _record(row, linked_trace_id=trace_id)

    # -- 读：生效规则（FAIL_OPEN，供推导链展示 rule_id） -----------------
    async def fetch_active_rules(
        self, ctx: UserSecurityContext, domain_id: str
    ) -> Sequence[CorrectionRuleRecord]:
        personal = await self._rules.list_active_personal(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            rls_scope_hash=ctx.rls_scope_hash,
            domain_id=domain_id,
        )
        shared = await self._rules.list_active_shared(
            tenant_id=ctx.tenant_id, domain_id=domain_id
        )
        return tuple(_record(rule) for rule in (*personal, *shared))

    # -- 治理：提名 → 门禁 → 四眼签发 → 回滚 ----------------------------
    async def nominate_promotion(
        self, personal_rule_id: str, target_scope: str, ctx: UserSecurityContext
    ) -> CorrectionNominationRecord:
        if target_scope not in ("TEAM", "GLOBAL"):
            raise CorrectionError("ERR_INVALID_TARGET_SCOPE", "target_scope 必须为 TEAM 或 GLOBAL", http_status=400)
        rule = await self._rules.get_rule(personal_rule_id)
        if rule is None:
            raise CorrectionNotFound(f"个人纠偏 {personal_rule_id} 不存在")
        if (
            rule.scope != "PERSONAL"
            or rule.owner_user_id != ctx.user_id
            or rule.tenant_id != ctx.tenant_id
        ):
            raise CorrectionError("ERR_CORRECTION_FORBIDDEN", "只能提名本人的个人纠偏", http_status=403)
        approval_id = "apv_" + _sha(f"{personal_rule_id}|{target_scope}")[:32]
        candidate_id = "rulec_" + _sha(approval_id)[:32]
        candidate = RuleRow(
            rule_id=candidate_id,
            tenant_id=rule.tenant_id,
            owner_user_id=ctx.user_id,
            scope=target_scope,
            rls_scope_hash=None,
            domain_id=rule.domain_id,
            correction_type=rule.correction_type,
            trigger_phrase=rule.trigger_phrase,
            patch=rule.patch,
            rule_status="PENDING_APPROVAL",
            rule_version=1,
            rule_group_id="rgc_" + _sha(approval_id)[:32],
            source_trace_id=rule.source_trace_id,
            source_step_id=rule.source_step_id,
        )
        await self._rules.insert_rule(candidate)
        approval = ApprovalRow(
            approval_id=approval_id,
            tenant_id=rule.tenant_id,
            source_personal_rule_id=personal_rule_id,
            candidate_rule_id=candidate_id,
            published_rule_id=None,
            rollback_target_rule_id=None,
            target_scope=target_scope,
            target_domain_id=rule.domain_id,
            approval_state="NOMINATED",
            submitter_id=ctx.user_id,
        )
        await self._approvals.insert(approval, idempotency_key=_sha(approval_id))
        await self._audit.append(
            audit_id=_audit_id(approval_id, "NOMINATED"),
            tenant_id=rule.tenant_id,
            user_id=ctx.user_id,
            trace_id=rule.source_trace_id,
            step_id=rule.source_step_id,
            decision="NOMINATED",
            violation_code=None,
            patch=rule.patch,
            rationale=f"提名晋升至 {target_scope}",
        )
        return CorrectionNominationRecord(
            approval_id=approval_id, approval_state="NOMINATED", target_scope=target_scope
        )

    async def run_promotion_gates(self, approval_id: str) -> PromotionGateReport:
        approval = await self._approvals.get(approval_id)
        if approval is None:
            raise CorrectionNotFound(f"审批单 {approval_id} 不存在")
        source = await self._rules.get_rule(approval.source_personal_rule_id)
        if source is None:
            raise CorrectionNotFound(f"源个人纠偏 {approval.source_personal_rule_id} 不存在")
        golden_passed = (
            check_patch_safety(source.patch, target_phrase=source.trigger_phrase) is None
            and source.safety_verified
        )
        shared = await self._rules.list_active_shared(
            tenant_id=approval.tenant_id, domain_id=approval.target_domain_id
        )
        conflicts = tuple(
            other.rule_id
            for other in shared
            if other.correction_type == source.correction_type
            and other.trigger_phrase == source.trigger_phrase
            and other.patch != source.patch
        )
        shadow_passed = not conflicts
        passed = golden_passed and shadow_passed
        await self._approvals.update(
            approval_id,
            approval_state="AUTOMATED_GATES" if passed else "GATE_FAILED",
            gates_passed=passed,
            golden_pass_rate=1.0 if golden_passed else 0.0,
            shadow_diff_summary={"conflicts": list(conflicts)},
        )
        if not passed and approval.candidate_rule_id:
            await self._rules.update_status(approval.candidate_rule_id, "DISABLED")
        return PromotionGateReport(
            approval_id=approval_id,
            golden_regression_passed=golden_passed,
            shadow_diff_passed=shadow_passed,
            conflicts=conflicts,
        )

    async def signoff_and_publish(
        self, approval_id: str, approver_ctx: UserSecurityContext
    ) -> PublishedRuleHandle:
        approval = await self._approvals.get(approval_id)
        if approval is None:
            raise CorrectionNotFound(f"审批单 {approval_id} 不存在")
        if not approval.gates_passed:
            raise CorrectionError(
                "ERR_APPROVAL_GATES_NOT_PASSED",
                "Golden 回归 / Shadow Diff 门禁未通过，禁止发布",
                http_status=409,
            )
        if approver_ctx.user_id == approval.submitter_id:
            raise FourEyesViolation()
        candidate_id = approval.candidate_rule_id
        if candidate_id is None:
            raise CorrectionError("ERR_APPROVAL_NO_CANDIDATE", "审批单缺少候选规则", http_status=409)
        await self._rules.update_status(candidate_id, "ACTIVE")
        await self._approvals.update(
            approval_id,
            publish=True,
            approver_id=approver_ctx.user_id,
            published_rule_id=candidate_id,
        )
        await self._audit.append(
            audit_id=_audit_id(approval_id, "PUBLISHED"),
            tenant_id=approval.tenant_id,
            user_id=approver_ctx.user_id,
            trace_id=approval_id,
            step_id="SIGNOFF",
            decision="PUBLISHED",
            violation_code=None,
            patch={},
            rationale=f"四眼签发通过：approver={approver_ctx.user_id}",
        )
        return PublishedRuleHandle(
            approval_id=approval_id,
            rule_id=candidate_id,
            rule_version=1,
            invalidated_metric_uris=(),
        )

    async def rollback_rule(
        self, approval_id: str, operator_ctx: UserSecurityContext, reason: str
    ) -> RollbackReceipt:
        approval = await self._approvals.get(approval_id)
        if approval is None:
            raise CorrectionNotFound(f"审批单 {approval_id} 不存在")
        if approval.approval_state != "PUBLISHED":
            raise CorrectionError(
                "ERR_APPROVAL_NOT_PUBLISHED", "仅已发布规则支持回滚", http_status=409
            )
        if approval.published_rule_id:
            await self._rules.update_status(approval.published_rule_id, "ROLLED_BACK")
        await self._approvals.update(
            approval_id,
            rollback=True,
            rollback_target_rule_id=approval.source_personal_rule_id,
        )
        await self._audit.append(
            audit_id=_audit_id(approval_id, "ROLLED_BACK"),
            tenant_id=approval.tenant_id,
            user_id=operator_ctx.user_id,
            trace_id=approval_id,
            step_id="ROLLBACK",
            decision="ROLLED_BACK",
            violation_code=None,
            patch={},
            rationale=reason,
        )
        return RollbackReceipt(
            approval_id=approval_id,
            rolled_back_to_rule_id=approval.source_personal_rule_id,
            invalidated_metric_uris=(),
        )


def _audit_id(seed: str, decision: str) -> str:
    return "aud_" + _sha(f"{seed}|{decision}")[:32]


def _record(row: RuleRow, *, linked_trace_id: str | None = None) -> CorrectionRuleRecord:
    return CorrectionRuleRecord(
        correction_id=row.rule_id,
        scope=row.scope,  # type: ignore[arg-type]
        rule_version=row.rule_version,
        status=row.rule_status,  # type: ignore[arg-type]
        safety_check_passed=row.safety_verified,
        linked_trace_id=linked_trace_id or row.source_trace_id,
    )


def build_router(governor: CorrectionGovernor):
    router = APIRouter(tags=["ext_correction_gov"])

    @router.post("/api/v1/executions/{trace_id}/corrections")
    async def submit_correction(trace_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        req, err = validate_body(CorrectionSubmitRequest, body)
        if err is not None:
            return err
        try:
            record = await governor.apply_personal_correction(trace_id, req, auth.security)
        except CorrectionError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        except Exception:  # noqa: BLE001 - 写路径 FAIL_CLOSED：任何异常一律拒写
            return error_response(
                "ERR_CORRECTION_WRITE_UNAVAILABLE",
                "纠偏写入不可用（FAIL_CLOSED 安全拒绝）",
                status=503,
                retryable=True,
            )
        return record.model_dump(mode="json")

    @router.get("/api/v1/corrections/rules")
    async def list_rules(request: Request, domain_id: str) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        auth = await authenticate(request, require_idempotency=False)
        rules = await governor.fetch_active_rules(auth.security, domain_id)
        return {"rules": [rule.model_dump(mode="json") for rule in rules]}

    @router.post("/api/v1/corrections/rules/{rule_id}/nominate")
    async def nominate(rule_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        target_scope = body.get("target_scope")
        try:
            record = await governor.nominate_promotion(rule_id, str(target_scope), auth.security)
        except CorrectionError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return record.model_dump(mode="json")

    @router.post("/api/v1/corrections/approvals/{approval_id}/gates")
    async def run_gates(approval_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        await authenticate(request, require_idempotency=True)
        try:
            report = await governor.run_promotion_gates(approval_id)
        except CorrectionError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return report.model_dump(mode="json")

    @router.post("/api/v1/corrections/approvals/{approval_id}/signoff")
    async def signoff(approval_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        auth = await authenticate(request, require_idempotency=True)
        try:
            handle = await governor.signoff_and_publish(approval_id, auth.security)
        except CorrectionError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return handle.model_dump(mode="json")

    @router.post("/api/v1/corrections/approvals/{approval_id}/rollback")
    async def rollback(approval_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_correction_gov"):
            return disabled_response("ext_correction_gov")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        reason = str(body.get("reason", "manual rollback"))
        try:
            receipt = await governor.rollback_rule(approval_id, auth.security, reason)
        except CorrectionError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return receipt.model_dump(mode="json")

    return router


__all__ = [
    "CorrectionError",
    "CorrectionGovernor",
    "CorrectionNotFound",
    "CorrectionSafetyViolation",
    "FourEyesViolation",
    "build_router",
]
