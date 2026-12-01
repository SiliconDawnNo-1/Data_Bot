"""``harness_query_execution`` 分区表的 FSM 生命周期持久化（控制面唯一执行账本）。

- ``start`` 插入 RUNNING 行并**回传** ``created_at``（分区表主键之一）；
- ``finish`` 只更新本次 run 的行（``trace_id + tenant_id + created_at``），且仅当
  当前仍为 ``RUNNING``（终态不可再转移、不得覆盖他人记录）；
- ``abort`` 供流未开始消费时兜底置 ``CANCELLED``（幂等，仅作用于 RUNNING 行）；
- ``get_status`` 按租户隔离查询，供取消/反馈接口校验 trace 属主与终态；
- PostgreSQL 不可用时由编排层记录日志并降级，不阻断主干。

DDL CHECK：终态属于 ``DELIVERED_*/CLARIFYING/L3_ASYNC_OFFERED/SAFE_ABSTENTION_TICKET``
时 ``step4_disambiguation_state`` 必须非空且属于 6 个门控值，写库前先做同样校验。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import asyncpg

from .states import GATE_DECISIONS, HostFsmState, requires_step4


@dataclass(frozen=True)
class ExecutionStart:
    trace_id: str
    tenant_id: str
    session_id: str
    user_id: str
    active_domain_id: str
    rls_scope_hash: str
    sensitivity_clearance: int
    raw_user_query: str
    idempotency_key: str | None = None


@dataclass(frozen=True)
class ExecutionFinish:
    trace_id: str
    tenant_id: str
    created_at: datetime
    fsm_final_state: HostFsmState
    step4_disambiguation_state: str | None
    latency_ms: int
    step1_normalized_json: dict[str, Any] | None = None
    step2_intent_slots_json: dict[str, Any] | None = None
    step3_grounding_summary: dict[str, Any] | None = None
    step5_canonical_dsl: dict[str, Any] | None = None
    canonical_ast_hash: str | None = None
    safe_result_key: str | None = None
    metric_spec_hash: str | None = None
    data_watermark: str | None = None
    routed_lane: str | None = None
    gate1_dsl_schema_pass: bool | None = None
    gate2_static_algebra_pass: bool | None = None
    gate4_sanity_guard_pass: bool | None = None
    degradations: tuple[str, ...] = ()
    lineage_receipt_json: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if requires_step4(self.fsm_final_state) and not self.step4_disambiguation_state:
            raise ValueError(
                f"{self.fsm_final_state} 必须携带 step4_disambiguation_state（DDL CHECK 约束）"
            )
        if self.step4_disambiguation_state is not None and self.step4_disambiguation_state not in GATE_DECISIONS:
            raise ValueError(f"非法 step4_disambiguation_state: {self.step4_disambiguation_state}")


@dataclass(frozen=True)
class ExecutionStatusRow:
    trace_id: str
    tenant_id: str
    user_id: str
    fsm_final_state: str
    created_at: datetime
    raw_user_query: str | None = None
    execution_latency_ms: int | None = None
    routed_lane: str | None = None
    step4_disambiguation_state: str | None = None
    gate1_dsl_schema_pass: bool | None = None
    gate2_static_algebra_pass: bool | None = None
    gate3_backtrans_score: float | None = None
    gate4_sanity_guard_pass: bool | None = None
    degradations: tuple[str, ...] = ()
    lineage_receipt: dict[str, Any] | None = None
    heartbeat_at: datetime | None = None
    finished_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class ExecutionStore(Protocol):
    degraded: bool

    async def start(self, record: ExecutionStart) -> datetime: ...

    async def finish(self, record: ExecutionFinish) -> None: ...

    async def abort(self, trace_id: str, *, tenant_id: str, created_at: datetime) -> None: ...

    async def get_status(self, trace_id: str, *, tenant_id: str | None = None) -> ExecutionStatusRow | None: ...


class InMemoryExecutionStore:
    def __init__(self) -> None:
        self._starts: dict[tuple[str, str], ExecutionStart] = {}
        self._status: dict[tuple[str, str], ExecutionStatusRow] = {}
        self.degraded = False
        self._created: dict[str, datetime] = {}

    async def start(self, record: ExecutionStart) -> datetime:
        created_at = datetime.now(UTC)
        key = (record.tenant_id, record.trace_id)
        self._starts[key] = record
        self._status[key] = ExecutionStatusRow(
            trace_id=record.trace_id,
            tenant_id=record.tenant_id,
            user_id=record.user_id,
            fsm_final_state="RUNNING",
            created_at=created_at,
            raw_user_query=record.raw_user_query,
            heartbeat_at=created_at,
        )
        self._created[record.trace_id] = created_at
        return created_at

    async def finish(self, record: ExecutionFinish) -> None:
        key = (record.tenant_id, record.trace_id)
        start = self._starts.get(key)
        status = self._status.get(key)
        if start is None or status is None:
            raise KeyError(f"未登记的 trace: {record.trace_id}")
        if status.fsm_final_state != "RUNNING" or status.created_at != record.created_at:
            # 终态不可再转移；非本次 run 的行不得覆盖
            return
        self._status[key] = ExecutionStatusRow(
            trace_id=record.trace_id,
            tenant_id=record.tenant_id,
            user_id=start.user_id,
            fsm_final_state=record.fsm_final_state,
            created_at=status.created_at,
            raw_user_query=start.raw_user_query,
            execution_latency_ms=record.latency_ms,
            routed_lane=record.routed_lane,
            step4_disambiguation_state=record.step4_disambiguation_state,
            gate1_dsl_schema_pass=record.gate1_dsl_schema_pass,
            gate2_static_algebra_pass=record.gate2_static_algebra_pass,
            gate4_sanity_guard_pass=record.gate4_sanity_guard_pass,
            degradations=tuple(record.degradations),
            lineage_receipt=record.lineage_receipt_json,
            heartbeat_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            metadata={"latency_ms": record.latency_ms},
        )

    async def abort(self, trace_id: str, *, tenant_id: str, created_at: datetime) -> None:
        key = (tenant_id, trace_id)
        status = self._status.get(key)
        start = self._starts.get(key)
        if status is None or start is None:
            return
        if status.fsm_final_state != "RUNNING" or status.created_at != created_at:
            return
        self._status[key] = ExecutionStatusRow(
            trace_id=trace_id,
            tenant_id=tenant_id,
            user_id=start.user_id,
            fsm_final_state="CANCELLED",
            created_at=status.created_at,
            raw_user_query=start.raw_user_query,
            heartbeat_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )

    async def get_status(self, trace_id: str, *, tenant_id: str | None = None) -> ExecutionStatusRow | None:
        if tenant_id is not None:
            return self._status.get((tenant_id, trace_id))
        for (_row_tenant, row_trace), status in self._status.items():
            if row_trace == trace_id:
                return status
        return None


_START_SQL = """
INSERT INTO data_agent_meta.harness_query_execution
    (trace_id, tenant_id, idempotency_key, session_id, user_id, active_domain_id,
     rls_scope_hash, sensitivity_clearance, raw_user_query, fsm_final_state)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'RUNNING')
RETURNING created_at
"""

_FINISH_SQL = """
UPDATE data_agent_meta.harness_query_execution SET
    step1_normalized_json = $4::jsonb,
    step2_intent_slots_json = $5::jsonb,
    step3_grounding_summary = $6::jsonb,
    step4_disambiguation_state = $7,
    step5_canonical_dsl = $8::jsonb,
    canonical_ast_hash = $9,
    safe_result_key = $10,
    metric_spec_hash = $11,
    data_watermark = $12,
    routed_lane = $13,
    gate1_dsl_schema_pass = $14,
    gate2_static_algebra_pass = $15,
    gate4_sanity_guard_pass = $16,
    degradations_json = $17::jsonb,
    fsm_final_state = $18,
    execution_latency_ms = $19,
    lineage_receipt_json = $20::jsonb,
    heartbeat_at = CURRENT_TIMESTAMP,
    finished_at = CURRENT_TIMESTAMP
WHERE trace_id = $1
  AND tenant_id = $2
  AND created_at = $3
  AND fsm_final_state = 'RUNNING'
"""

_ABORT_SQL = """
UPDATE data_agent_meta.harness_query_execution SET
    fsm_final_state = 'CANCELLED',
    heartbeat_at = CURRENT_TIMESTAMP,
    finished_at = CURRENT_TIMESTAMP
WHERE trace_id = $1 AND tenant_id = $2 AND created_at = $3 AND fsm_final_state = 'RUNNING'
"""

_STATUS_SQL = """
SELECT trace_id, tenant_id, user_id, fsm_final_state, created_at, raw_user_query,
       execution_latency_ms, routed_lane, step4_disambiguation_state,
       gate1_dsl_schema_pass, gate2_static_algebra_pass, gate3_backtrans_score,
       gate4_sanity_guard_pass, degradations_json, lineage_receipt_json,
       heartbeat_at, finished_at
FROM data_agent_meta.harness_query_execution
WHERE trace_id = $1 AND ($2::text IS NULL OR tenant_id = $2)
ORDER BY created_at DESC
LIMIT 1
"""


def _json_or_none(value: dict[str, Any] | None) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return None


class PgExecutionStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool
        self.degraded = False

    async def start(self, record: ExecutionStart) -> datetime:
        created_at = await self._pool.fetchval(
            _START_SQL,
            record.trace_id,
            record.tenant_id,
            record.idempotency_key,
            record.session_id,
            record.user_id,
            record.active_domain_id,
            record.rls_scope_hash,
            record.sensitivity_clearance,
            record.raw_user_query,
        )
        return created_at  # type: ignore[no-any-return]

    async def finish(self, record: ExecutionFinish) -> None:
        await self._pool.execute(
            _FINISH_SQL,
            record.trace_id,
            record.tenant_id,
            record.created_at,
            _json_or_none(record.step1_normalized_json),
            _json_or_none(record.step2_intent_slots_json),
            _json_or_none(record.step3_grounding_summary),
            record.step4_disambiguation_state,
            _json_or_none(record.step5_canonical_dsl),
            record.canonical_ast_hash,
            record.safe_result_key,
            record.metric_spec_hash,
            record.data_watermark,
            record.routed_lane,
            record.gate1_dsl_schema_pass,
            record.gate2_static_algebra_pass,
            record.gate4_sanity_guard_pass,
            json.dumps(list(record.degradations), ensure_ascii=False),
            record.fsm_final_state,
            record.latency_ms,
            _json_or_none(record.lineage_receipt_json),
        )

    async def abort(self, trace_id: str, *, tenant_id: str, created_at: datetime) -> None:
        await self._pool.execute(_ABORT_SQL, trace_id, tenant_id, created_at)

    async def get_status(self, trace_id: str, *, tenant_id: str | None = None) -> ExecutionStatusRow | None:
        row = await self._pool.fetchrow(_STATUS_SQL, trace_id, tenant_id)
        if row is None:
            return None
        degradations = _json_value(row["degradations_json"]) or []
        lineage = _json_value(row["lineage_receipt_json"])
        return ExecutionStatusRow(
            trace_id=row["trace_id"],
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            fsm_final_state=row["fsm_final_state"],
            created_at=row["created_at"],
            raw_user_query=row["raw_user_query"],
            execution_latency_ms=row["execution_latency_ms"],
            routed_lane=row["routed_lane"],
            step4_disambiguation_state=row["step4_disambiguation_state"],
            gate1_dsl_schema_pass=row["gate1_dsl_schema_pass"],
            gate2_static_algebra_pass=row["gate2_static_algebra_pass"],
            gate3_backtrans_score=(
                float(row["gate3_backtrans_score"])
                if row["gate3_backtrans_score"] is not None
                else None
            ),
            gate4_sanity_guard_pass=row["gate4_sanity_guard_pass"],
            degradations=tuple(str(item) for item in degradations),
            lineage_receipt=lineage if isinstance(lineage, dict) else None,
            heartbeat_at=row["heartbeat_at"],
            finished_at=row["finished_at"],
        )


__all__ = [
    "ExecutionFinish",
    "ExecutionStart",
    "ExecutionStatusRow",
    "ExecutionStore",
    "InMemoryExecutionStore",
    "PgExecutionStore",
]
