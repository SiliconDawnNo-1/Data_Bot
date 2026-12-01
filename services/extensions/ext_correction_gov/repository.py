"""[P7] 纠偏治理持久化：版本化规则 / 四眼审批流 / 安全审计日志（PG + 内存双实现）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import asyncpg


@dataclass(frozen=True)
class RuleRow:
    rule_id: str
    tenant_id: str
    owner_user_id: str
    scope: str
    rls_scope_hash: str | None
    domain_id: str
    correction_type: str
    trigger_phrase: str
    patch: dict[str, Any]
    rule_status: str
    rule_version: int
    rule_group_id: str
    source_trace_id: str
    source_step_id: str
    safety_verified: bool = True


@dataclass(frozen=True)
class ApprovalRow:
    approval_id: str
    tenant_id: str
    source_personal_rule_id: str
    candidate_rule_id: str | None
    published_rule_id: str | None
    rollback_target_rule_id: str | None
    target_scope: str
    target_domain_id: str
    approval_state: str
    submitter_id: str
    approver_id: str | None = None
    reviewer_id: str | None = None
    gates_passed: bool = False


class RuleRepository(Protocol):
    async def insert_rule(self, row: RuleRow) -> None: ...

    async def get_rule(self, rule_id: str) -> RuleRow | None: ...

    async def update_status(self, rule_id: str, status: str) -> None: ...

    async def list_active_personal(
        self, *, tenant_id: str, user_id: str, rls_scope_hash: str, domain_id: str
    ) -> list[RuleRow]: ...

    async def list_active_shared(
        self, *, tenant_id: str, domain_id: str
    ) -> list[RuleRow]: ...


class ApprovalRepository(Protocol):
    async def insert(self, row: ApprovalRow, *, idempotency_key: str) -> None: ...

    async def get(self, approval_id: str) -> ApprovalRow | None: ...

    async def update(
        self,
        approval_id: str,
        *,
        approval_state: str | None = None,
        gates_passed: bool | None = None,
        golden_pass_rate: float | None = None,
        shadow_diff_summary: dict[str, Any] | None = None,
        approver_id: str | None = None,
        published_rule_id: str | None = None,
        publish: bool = False,
        rollback: bool = False,
        rollback_target_rule_id: str | None = None,
    ) -> None: ...


class AuditRepository(Protocol):
    async def append(
        self,
        *,
        audit_id: str,
        tenant_id: str,
        user_id: str,
        trace_id: str,
        step_id: str,
        decision: str,
        violation_code: str | None,
        patch: dict[str, Any],
        rationale: str,
    ) -> None: ...


class InMemoryRuleRepository:
    def __init__(self) -> None:
        self._rules: dict[str, RuleRow] = {}

    async def insert_rule(self, row: RuleRow) -> None:
        self._rules[row.rule_id] = row

    async def get_rule(self, rule_id: str) -> RuleRow | None:
        return self._rules.get(rule_id)

    async def update_status(self, rule_id: str, status: str) -> None:
        row = self._rules.get(rule_id)
        if row is not None:
            self._rules[rule_id] = RuleRow(**{**row.__dict__, "rule_status": status})

    async def list_active_personal(self, *, tenant_id, user_id, rls_scope_hash, domain_id):
        return [
            r
            for r in self._rules.values()
            if r.tenant_id == tenant_id
            and r.owner_user_id == user_id
            and r.rls_scope_hash == rls_scope_hash
            and r.scope == "PERSONAL"
            and r.rule_status == "ACTIVE"
            and r.domain_id == domain_id
        ]

    async def list_active_shared(self, *, tenant_id, domain_id):
        return [
            r
            for r in self._rules.values()
            if r.tenant_id == tenant_id
            and r.domain_id == domain_id
            and r.scope in ("TEAM", "GLOBAL")
            and r.rule_status == "ACTIVE"
        ]


class InMemoryApprovalRepository:
    def __init__(self) -> None:
        self._rows: dict[str, ApprovalRow] = {}
        self._idem: dict[str, str] = {}

    async def insert(self, row: ApprovalRow, *, idempotency_key: str) -> None:
        self._rows[row.approval_id] = row
        self._idem[idempotency_key] = row.approval_id

    async def get(self, approval_id: str) -> ApprovalRow | None:
        return self._rows.get(approval_id)

    async def update(
        self, approval_id, *, approval_state=None, gates_passed=None, golden_pass_rate=None,
        shadow_diff_summary=None, approver_id=None, published_rule_id=None, publish=False,
        rollback=False, rollback_target_rule_id=None,
    ) -> None:
        row = self._rows.get(approval_id)
        if row is None:
            return
        new_state = approval_state
        if publish:
            new_state = "PUBLISHED"
        if rollback:
            new_state = "ROLLED_BACK"
        self._rows[approval_id] = ApprovalRow(
            **{
                **row.__dict__,
                "approval_state": new_state or row.approval_state,
                "gates_passed": row.gates_passed if gates_passed is None else gates_passed,
                "approver_id": approver_id or row.approver_id,
                "published_rule_id": published_rule_id or row.published_rule_id,
                "rollback_target_rule_id": rollback_target_rule_id or row.rollback_target_rule_id,
            }
        )


class InMemoryAuditRepository:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def append(self, **row: Any) -> None:
        self.records.append(dict(row))


_INSERT_RULE_SQL = """
INSERT INTO data_agent_meta.gov_correction_rule
    (rule_id, tenant_id, rule_group_id, rule_version, previous_rule_id, source_trace_id,
     source_trace_created_at, source_step_id, scope, owner_user_id, rls_scope_hash,
     target_domain_id, correction_type, trigger_phrase, structured_patch_ast,
     safety_verified, rule_status, rationale, created_at, updated_at)
VALUES ($1, $2, $3, $4, NULL, $5, now(), $6, $7, $8, $9, $10, $11, $12, $13::jsonb,
        $14, $15, $16, now(), now())
ON CONFLICT (rule_id) DO UPDATE SET
    rule_status = EXCLUDED.rule_status,
    structured_patch_ast = EXCLUDED.structured_patch_ast,
    trigger_phrase = EXCLUDED.trigger_phrase,
    safety_verified = EXCLUDED.safety_verified,
    updated_at = now()
"""

_GET_RULE_SQL = """
SELECT rule_id, tenant_id, owner_user_id, scope, rls_scope_hash, target_domain_id,
       correction_type, trigger_phrase, structured_patch_ast, rule_status, rule_version,
       rule_group_id, source_trace_id, source_step_id, safety_verified
FROM data_agent_meta.gov_correction_rule
WHERE rule_id = $1
"""

_LIST_PERSONAL_SQL = """
SELECT rule_id, tenant_id, owner_user_id, scope, rls_scope_hash, target_domain_id,
       correction_type, trigger_phrase, structured_patch_ast, rule_status, rule_version,
       rule_group_id, source_trace_id, source_step_id, safety_verified
FROM data_agent_meta.gov_correction_rule
WHERE tenant_id = $1 AND owner_user_id = $2 AND rls_scope_hash = $3
  AND scope = 'PERSONAL' AND rule_status = 'ACTIVE' AND target_domain_id = $4
ORDER BY created_at DESC
"""

_LIST_SHARED_SQL = """
SELECT rule_id, tenant_id, owner_user_id, scope, rls_scope_hash, target_domain_id,
       correction_type, trigger_phrase, structured_patch_ast, rule_status, rule_version,
       rule_group_id, source_trace_id, source_step_id, safety_verified
FROM data_agent_meta.gov_correction_rule
WHERE tenant_id = $1 AND target_domain_id = $2 AND scope IN ('TEAM', 'GLOBAL')
  AND rule_status = 'ACTIVE'
ORDER BY created_at DESC
"""

_UPDATE_RULE_STATUS_SQL = """
UPDATE data_agent_meta.gov_correction_rule SET rule_status = $2, updated_at = now()
WHERE rule_id = $1
"""


class PgRuleRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def insert_rule(self, row: RuleRow) -> None:
        await self._pool.execute(
            _INSERT_RULE_SQL,
            row.rule_id,
            row.tenant_id,
            row.rule_group_id,
            row.rule_version,
            row.source_trace_id,
            row.source_step_id,
            row.scope,
            row.owner_user_id,
            row.rls_scope_hash,
            row.domain_id,
            row.correction_type,
            row.trigger_phrase,
            json.dumps(row.patch, ensure_ascii=False),
            row.safety_verified,
            row.rule_status,
            f"{row.scope} 纠偏：{row.trigger_phrase}",
        )

    async def get_rule(self, rule_id: str) -> RuleRow | None:
        row = await self._pool.fetchrow(_GET_RULE_SQL, rule_id)
        return _rule_row(row) if row is not None else None

    async def update_status(self, rule_id: str, status: str) -> None:
        await self._pool.execute(_UPDATE_RULE_STATUS_SQL, rule_id, status)

    async def list_active_personal(self, *, tenant_id, user_id, rls_scope_hash, domain_id):
        rows = await self._pool.fetch(
            _LIST_PERSONAL_SQL, tenant_id, user_id, rls_scope_hash, domain_id
        )
        return [_rule_row(row) for row in rows]

    async def list_active_shared(self, *, tenant_id, domain_id):
        rows = await self._pool.fetch(_LIST_SHARED_SQL, tenant_id, domain_id)
        return [_rule_row(row) for row in rows]


def _rule_row(row: asyncpg.Record) -> RuleRow:
    patch = row["structured_patch_ast"]
    if isinstance(patch, str):
        patch = json.loads(patch)
    return RuleRow(
        rule_id=str(row["rule_id"]),
        tenant_id=str(row["tenant_id"]),
        owner_user_id=str(row["owner_user_id"]),
        scope=str(row["scope"]),
        rls_scope_hash=row["rls_scope_hash"],
        domain_id=str(row["target_domain_id"]),
        correction_type=str(row["correction_type"]),
        trigger_phrase=str(row["trigger_phrase"]),
        patch=dict(patch or {}),
        rule_status=str(row["rule_status"]),
        rule_version=int(row["rule_version"]),
        rule_group_id=str(row["rule_group_id"]),
        source_trace_id=str(row["source_trace_id"]),
        source_step_id=str(row["source_step_id"]),
        safety_verified=bool(row["safety_verified"]),
    )


_INSERT_APPROVAL_SQL = """
INSERT INTO data_agent_meta.gov_correction_approval_flow
    (approval_id, tenant_id, idempotency_key, source_personal_rule_id, candidate_rule_id,
     published_rule_id, rollback_target_rule_id, target_scope, target_domain_id,
     approval_state, submitter_id, reviewer_id, approver_id, gates_passed, created_at)
VALUES ($1, $2, $3, $4, $5, NULL, NULL, $6, $7, 'NOMINATED', $8, NULL, NULL, FALSE, now())
ON CONFLICT (approval_id) DO UPDATE SET
    approval_state = 'NOMINATED',
    gates_passed = FALSE,
    approver_id = NULL,
    published_rule_id = NULL,
    rollback_target_rule_id = NULL,
    published_at = NULL,
    rolled_back_at = NULL
"""

_GET_APPROVAL_SQL = """
SELECT approval_id, tenant_id, source_personal_rule_id, candidate_rule_id, published_rule_id,
       rollback_target_rule_id, target_scope, target_domain_id, approval_state,
       submitter_id, approver_id, reviewer_id, gates_passed
FROM data_agent_meta.gov_correction_approval_flow
WHERE approval_id = $1
"""

_UPDATE_APPROVAL_SQL = """
UPDATE data_agent_meta.gov_correction_approval_flow SET
    approval_state = COALESCE($2, approval_state),
    gates_passed = COALESCE($3, gates_passed),
    golden_pass_rate = COALESCE($4, golden_pass_rate),
    shadow_diff_summary = COALESCE($5::jsonb, shadow_diff_summary),
    approver_id = COALESCE($6, approver_id),
    published_rule_id = COALESCE($7, published_rule_id)
WHERE approval_id = $1
"""

_PUBLISH_SQL = """
UPDATE data_agent_meta.gov_correction_approval_flow SET
    approval_state = 'PUBLISHED', approver_id = $2, published_rule_id = $3,
    published_at = now()
WHERE approval_id = $1
"""

_ROLLBACK_SQL = """
UPDATE data_agent_meta.gov_correction_approval_flow SET
    approval_state = 'ROLLED_BACK', rollback_target_rule_id = $2, rolled_back_at = now()
WHERE approval_id = $1
"""

_INSERT_AUDIT_SQL = """
INSERT INTO data_agent_meta.gov_correction_audit_log
    (audit_id, tenant_id, user_id, trace_id, step_id, decision, violation_code,
     patch_json, rationale, created_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, now())
ON CONFLICT (audit_id) DO NOTHING
"""


class PgApprovalRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def insert(self, row: ApprovalRow, *, idempotency_key: str) -> None:
        await self._pool.execute(
            _INSERT_APPROVAL_SQL,
            row.approval_id,
            row.tenant_id,
            idempotency_key,
            row.source_personal_rule_id,
            row.candidate_rule_id,
            row.target_scope,
            row.target_domain_id,
            row.submitter_id,
        )

    async def get(self, approval_id: str) -> ApprovalRow | None:
        row = await self._pool.fetchrow(_GET_APPROVAL_SQL, approval_id)
        if row is None:
            return None
        return ApprovalRow(
            approval_id=str(row["approval_id"]),
            tenant_id=str(row["tenant_id"]),
            source_personal_rule_id=str(row["source_personal_rule_id"]),
            candidate_rule_id=row["candidate_rule_id"],
            published_rule_id=row["published_rule_id"],
            rollback_target_rule_id=row["rollback_target_rule_id"],
            target_scope=str(row["target_scope"]),
            target_domain_id=str(row["target_domain_id"]),
            approval_state=str(row["approval_state"]),
            submitter_id=str(row["submitter_id"]),
            approver_id=row["approver_id"],
            reviewer_id=row["reviewer_id"],
            gates_passed=bool(row["gates_passed"]),
        )

    async def update(
        self, approval_id, *, approval_state=None, gates_passed=None, golden_pass_rate=None,
        shadow_diff_summary=None, approver_id=None, published_rule_id=None, publish=False,
        rollback=False, rollback_target_rule_id=None,
    ) -> None:
        if publish and approver_id is not None and published_rule_id is not None:
            await self._pool.execute(_PUBLISH_SQL, approval_id, approver_id, published_rule_id)
            return
        if rollback:
            await self._pool.execute(_ROLLBACK_SQL, approval_id, rollback_target_rule_id)
            return
        await self._pool.execute(
            _UPDATE_APPROVAL_SQL,
            approval_id,
            approval_state,
            gates_passed,
            golden_pass_rate,
            json.dumps(shadow_diff_summary, ensure_ascii=False) if shadow_diff_summary is not None else None,
            approver_id,
            published_rule_id,
        )


class PgAuditRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def append(
        self,
        *,
        audit_id,
        tenant_id,
        user_id,
        trace_id,
        step_id,
        decision,
        violation_code,
        patch,
        rationale,
    ) -> None:
        await self._pool.execute(
            _INSERT_AUDIT_SQL,
            audit_id,
            tenant_id,
            user_id,
            trace_id,
            step_id,
            decision,
            violation_code,
            json.dumps(patch, ensure_ascii=False),
            rationale,
        )


__all__ = [
    "ApprovalRepository",
    "ApprovalRow",
    "AuditRepository",
    "InMemoryApprovalRepository",
    "InMemoryAuditRepository",
    "InMemoryRuleRepository",
    "PgApprovalRepository",
    "PgAuditRepository",
    "PgRuleRepository",
    "RuleRepository",
    "RuleRow",
]
