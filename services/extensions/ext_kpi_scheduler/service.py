"""[P6] ext_kpi_scheduler：每日 KPI 快照同步与转岗双期重验。

边界（SPI ``SnapshotScheduler``，ASYNC_ISOLATED）：

- **计算期重验**：每次跑批都从 ``sys_user_context`` 读取**实时**安全上下文；转岗后立即
  以新 ``rls_scope_hash`` 计算并落库，离职则自动挂起 ``SUSPENDED_AUTH_REVOKED``（RT-18）；
- **读取期重验**：读取历史快照时要求 ``stored.rls_scope_hash == requester.rls_scope_hash``，
  不匹配一律拒返（转岗后禁止看到旧大区快照，RT-18）；
- **30 天幂等回填**：快照自然键确定性生成，重跑覆盖而非写重；
- Doris ``ads.ads_user_kpi_snapshot_d`` 为派生同步（best-effort），PG 为权威账本。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Protocol

import asyncpg
from contracts.extension_dto import (
    DailyKpiSnapshotView,
    ExtensionQueryResult,
    KpiSubscriptionRecord,
    KpiSubscriptionRequest,
    SnapshotRunReceipt,
)
from contracts.intent_dsl_v3 import CanonicalQueryPlan, canonical_plan_hash
from contracts.receipt import to_jsonable
from contracts.security import UserSecurityContext
from fastapi import APIRouter, Request
from pydantic import TypeAdapter

from services.core.spi.protocols import QueryEngine, QueryEngineError, SecurityContextProvider
from services.extensions._http import (
    authenticate,
    disabled_response,
    error_response,
    extension_enabled,
    read_json,
    validate_body,
)

_PLAN_ADAPTER: TypeAdapter[CanonicalQueryPlan] = TypeAdapter(CanonicalQueryPlan)
_RUN_TO_DTO = {"SUCCEEDED": "SUCCESS", "PARTIAL_NOT_READY": "PARTIAL_NOT_READY", "FAILED": "FAILED"}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SnapshotAccessDenied(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 403) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status


class SnapshotNotFound(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(f"ERR_SNAPSHOT_NOT_FOUND: {message}")
        self.code = "ERR_SNAPSHOT_NOT_FOUND"
        self.message = message
        self.http_status = 404


@dataclass(frozen=True)
class SubscriptionRow:
    subscription_id: str
    tenant_id: str
    owner_user_id: str
    sub_name: str
    domain_id: str
    subscribed_dsls: tuple[dict[str, Any], ...]
    schedule_cron: str
    status: str
    attribution_enabled: bool = True
    attribution_top_k: int = 5


@dataclass(frozen=True)
class SnapshotRow:
    metric_uri: str
    rls_scope_hash: str
    clearance: int
    run_status: str
    dqc_status: str
    metric_value: float | None
    watermark: str | None


class SubscriptionRepository(Protocol):
    async def upsert(self, row: SubscriptionRow) -> None: ...

    async def get(self, subscription_id: str) -> SubscriptionRow | None: ...

    async def list_for_owner(self, *, tenant_id: str, owner_user_id: str) -> list[SubscriptionRow]: ...

    async def update_status(self, subscription_id: str, status: str) -> None: ...


class SnapshotRepository(Protocol):
    async def upsert(self, row: dict[str, Any]) -> None: ...

    async def list(
        self, *, tenant_id: str, subscription_id: str, biz_date: date
    ) -> list[SnapshotRow]: ...


class InMemorySubscriptionRepository:
    def __init__(self) -> None:
        self._rows: dict[str, SubscriptionRow] = {}

    async def upsert(self, row: SubscriptionRow) -> None:
        self._rows[row.subscription_id] = row

    async def get(self, subscription_id: str) -> SubscriptionRow | None:
        return self._rows.get(subscription_id)

    async def list_for_owner(self, *, tenant_id, owner_user_id):
        return [r for r in self._rows.values() if r.tenant_id == tenant_id and r.owner_user_id == owner_user_id]

    async def update_status(self, subscription_id: str, status: str) -> None:
        row = self._rows.get(subscription_id)
        if row is not None:
            self._rows[subscription_id] = replace(row, status=status)


class InMemorySnapshotRepository:
    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []

    async def upsert(self, row: dict[str, Any]) -> None:
        for index, existing in enumerate(self._rows):
            if (
                existing["tenant_id"] == row["tenant_id"]
                and existing["subscription_id"] == row["subscription_id"]
                and existing["biz_date"] == row["biz_date"]
                and existing["rls_scope_hash"] == row["rls_scope_hash"]
                and existing["clearance"] == row["clearance"]
                and existing["metric_uri"] == row["metric_uri"]
            ):
                self._rows[index] = row
                return
        self._rows.append(row)

    async def list(self, *, tenant_id, subscription_id, biz_date):
        rows = [
            r
            for r in self._rows
            if r["tenant_id"] == tenant_id
            and r["subscription_id"] == subscription_id
            and r["biz_date"] == biz_date
        ]
        rows.sort(key=lambda r: r["metric_uri"])
        return [
            SnapshotRow(
                metric_uri=r["metric_uri"],
                rls_scope_hash=r["rls_scope_hash"],
                clearance=r["clearance"],
                run_status=r["run_status"],
                dqc_status=r["dqc_status"],
                metric_value=r["metric_value"],
                watermark=r["data_watermark"],
            )
            for r in rows
        ]


_UPSERT_SUB_SQL = """
INSERT INTO data_agent_meta.sched_kpi_subscription
    (subscription_id, tenant_id, sub_name, sub_scope, owner_user_id, domain_id,
     subscribed_dsls_json, schedule_cron, attribution_enabled, attribution_top_k,
     notify_channels_json, status, created_at, updated_at)
VALUES ($1, $2, $3, 'PERSONAL', $4, $5, $6::jsonb, $7, $8, $9, '["WEB"]'::jsonb, 'ACTIVE', now(), now())
ON CONFLICT (subscription_id) DO UPDATE SET
    sub_name = EXCLUDED.sub_name,
    domain_id = EXCLUDED.domain_id,
    subscribed_dsls_json = EXCLUDED.subscribed_dsls_json,
    schedule_cron = EXCLUDED.schedule_cron,
    attribution_enabled = EXCLUDED.attribution_enabled,
    attribution_top_k = EXCLUDED.attribution_top_k,
    updated_at = now()
"""

_GET_SUB_SQL = """
SELECT subscription_id, tenant_id, owner_user_id, sub_name, domain_id,
       subscribed_dsls_json, schedule_cron, status, attribution_enabled, attribution_top_k
FROM data_agent_meta.sched_kpi_subscription
WHERE subscription_id = $1
"""

_LIST_SUB_SQL = """
SELECT subscription_id, tenant_id, owner_user_id, sub_name, domain_id,
       subscribed_dsls_json, schedule_cron, status, attribution_enabled, attribution_top_k
FROM data_agent_meta.sched_kpi_subscription
WHERE tenant_id = $1 AND owner_user_id = $2 AND status <> 'PAUSED'
ORDER BY updated_at DESC
"""

_UPDATE_STATUS_SQL = """
UPDATE data_agent_meta.sched_kpi_subscription SET status = $2, updated_at = now()
WHERE subscription_id = $1
"""

_UPSERT_SNAP_SQL = """
INSERT INTO data_agent_meta.sched_kpi_snapshot_d
    (snapshot_row_id, biz_date, tenant_id, idempotency_key, subscription_id, owner_user_id,
     rls_scope_hash, sensitivity_clearance, metric_uri, metric_spec_hash, data_watermark,
     dqc_status, run_status, metric_value, comparisons_json, aligned_attribution_json,
     lineage_receipt_json, attempt_no, heartbeat_at, computed_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, '{}'::jsonb, NULL,
        $15::jsonb, 1, now(), now())
ON CONFLICT (idempotency_key, biz_date) DO UPDATE SET
    run_status = EXCLUDED.run_status,
    dqc_status = EXCLUDED.dqc_status,
    metric_value = EXCLUDED.metric_value,
    data_watermark = EXCLUDED.data_watermark,
    metric_spec_hash = EXCLUDED.metric_spec_hash,
    lineage_receipt_json = EXCLUDED.lineage_receipt_json,
    attempt_no = sched_kpi_snapshot_d.attempt_no + 1,
    heartbeat_at = now(),
    computed_at = now()
"""

_LIST_SNAP_SQL = """
SELECT metric_uri, rls_scope_hash, sensitivity_clearance, run_status, dqc_status,
       metric_value, data_watermark
FROM data_agent_meta.sched_kpi_snapshot_d
WHERE tenant_id = $1 AND subscription_id = $2 AND biz_date = $3
ORDER BY metric_uri
"""


class PgSubscriptionRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def upsert(self, row: SubscriptionRow) -> None:
        await self._pool.execute(
            _UPSERT_SUB_SQL,
            row.subscription_id,
            row.tenant_id,
            row.sub_name,
            row.owner_user_id,
            row.domain_id,
            json.dumps(list(row.subscribed_dsls), ensure_ascii=False),
            row.schedule_cron,
            row.attribution_enabled,
            row.attribution_top_k,
        )

    async def get(self, subscription_id: str) -> SubscriptionRow | None:
        row = await self._pool.fetchrow(_GET_SUB_SQL, subscription_id)
        return _sub_row(row) if row is not None else None

    async def list_for_owner(self, *, tenant_id, owner_user_id):
        rows = await self._pool.fetch(_LIST_SUB_SQL, tenant_id, owner_user_id)
        return [_sub_row(row) for row in rows]

    async def update_status(self, subscription_id: str, status: str) -> None:
        await self._pool.execute(_UPDATE_STATUS_SQL, subscription_id, status)


class PgSnapshotRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def upsert(self, row: dict[str, Any]) -> None:
        await self._pool.execute(
            _UPSERT_SNAP_SQL,
            row["snapshot_row_id"],
            row["biz_date"],
            row["tenant_id"],
            row["idempotency_key"],
            row["subscription_id"],
            row["owner_user_id"],
            row["rls_scope_hash"],
            row["clearance"],
            row["metric_uri"],
            row["spec_hash"],
            row["data_watermark"],
            row["dqc_status"],
            row["run_status"],
            row["metric_value"],
            json.dumps(row["lineage_receipt"], ensure_ascii=False),
        )

    async def list(self, *, tenant_id, subscription_id, biz_date):
        rows = await self._pool.fetch(_LIST_SNAP_SQL, tenant_id, subscription_id, biz_date)
        return [
            SnapshotRow(
                metric_uri=str(row["metric_uri"]),
                rls_scope_hash=str(row["rls_scope_hash"]),
                clearance=int(row["sensitivity_clearance"]),
                run_status=str(row["run_status"]),
                dqc_status=str(row["dqc_status"]),
                metric_value=None if row["metric_value"] is None else float(row["metric_value"]),
                watermark=None if row["data_watermark"] is None else str(row["data_watermark"]),
            )
            for row in rows
        ]


def _sub_row(row: asyncpg.Record) -> SubscriptionRow:
    dsls = row["subscribed_dsls_json"]
    if isinstance(dsls, str):
        dsls = json.loads(dsls)
    return SubscriptionRow(
        subscription_id=str(row["subscription_id"]),
        tenant_id=str(row["tenant_id"]),
        owner_user_id=str(row["owner_user_id"]),
        sub_name=str(row["sub_name"]),
        domain_id=str(row["domain_id"]),
        subscribed_dsls=tuple(dict(d) for d in (dsls or ())),
        schedule_cron=str(row["schedule_cron"]),
        status=str(row["status"]),
        attribution_enabled=bool(row["attribution_enabled"]),
        attribution_top_k=int(row["attribution_top_k"]),
    )


class SnapshotSink(Protocol):
    async def write(self, rows: Sequence[dict[str, Any]]) -> None: ...


class NullSnapshotSink:
    async def write(self, rows: Sequence[dict[str, Any]]) -> None:
        return None


class AiomysqlDorisSnapshotSink:
    """派生同步到 Doris ``ads.ads_user_kpi_snapshot_d``（best-effort，失败不阻断 PG 权威账本）。"""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str = "ads",
    ) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._database = database

    async def write(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        import aiomysql

        conn = await aiomysql.connect(
            host=self._host,
            port=self._port,
            user=self._user,
            password=self._password,
            db=self._database,
            autocommit=True,
            connect_timeout=5,
        )
        try:
            sql = (
                "INSERT INTO ads.ads_user_kpi_snapshot_d "
                "(subscription_id, biz_date, metric_uri, metric_value, rls_scope_hash, clearance, spec_hash, watermark) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            )
            async with conn.cursor() as cur:
                await cur.executemany(
                    sql,
                    [
                        (
                            r["subscription_id"],
                            r["biz_date"],
                            r["metric_uri"],
                            r["metric_value"],
                            r["rls_scope_hash"],
                            r["clearance"],
                            r["spec_hash"],
                            r["data_watermark"],
                        )
                        for r in rows
                    ],
                )
        finally:
            conn.close()


def _scalar_value(result: ExtensionQueryResult) -> float | None:
    columns = [str(name) for name in result.columns]
    if not result.rows:
        return None
    row = result.rows[0]
    for column in ("value_0", "value", "sim_score"):
        if column in columns:
            raw = row[columns.index(column)]
            return None if raw is None else float(raw)
    return None


class KpiScheduler:
    """``SnapshotScheduler`` v1 实现。"""

    def __init__(
        self,
        subscriptions: SubscriptionRepository,
        snapshots: SnapshotRepository,
        query_engine: QueryEngine,
        security_provider: SecurityContextProvider,
        *,
        sink: SnapshotSink | None = None,
        max_backfill_days: int = 30,
    ) -> None:
        self._subs = subscriptions
        self._snaps = snapshots
        self._query_engine = query_engine
        self._security = security_provider
        self._sink = sink or NullSnapshotSink()
        self._max_backfill_days = max_backfill_days
        self.degraded = False

    # -- 订阅 CRUD --------------------------------------------------------
    async def upsert_subscription(
        self, req: KpiSubscriptionRequest, ctx: UserSecurityContext
    ) -> KpiSubscriptionRecord:
        dsl_hash = _sha("\x1f".join(canonical_plan_hash(d) for d in req.subscribed_dsls))
        subscription_id = "sub_" + _sha(
            f"{ctx.tenant_id}|{ctx.user_id}|{dsl_hash}|{req.sub_name}"
        )[:20]
        row = SubscriptionRow(
            subscription_id=subscription_id,
            tenant_id=ctx.tenant_id,
            owner_user_id=ctx.user_id,
            sub_name=req.sub_name,
            domain_id=req.domain_id,
            subscribed_dsls=tuple(d.model_dump(mode="json") for d in req.subscribed_dsls),
            schedule_cron=req.schedule_cron,
            status="ACTIVE",
            attribution_enabled=req.attribution_enabled,
            attribution_top_k=req.attribution_top_k,
        )
        await self._subs.upsert(row)
        return _record(row)

    async def list_subscriptions(
        self, ctx: UserSecurityContext
    ) -> Sequence[KpiSubscriptionRecord]:
        rows = await self._subs.list_for_owner(
            tenant_id=ctx.tenant_id, owner_user_id=ctx.user_id
        )
        return tuple(_record(row) for row in rows)

    # -- 跑批（计算期重验） ----------------------------------------------
    async def trigger_subscription_run(
        self, subscription_id: str, biz_date: str, idempotency_key: str
    ) -> SnapshotRunReceipt:
        sub = await self._subs.get(subscription_id)
        if sub is None:
            return SnapshotRunReceipt(
                subscription_id=subscription_id, biz_date=biz_date, run_status="FAILED"
            )
        current = await self._security.load_current(
            tenant_id=sub.tenant_id, user_id=sub.owner_user_id
        )
        if current is None:
            await self._subs.update_status(subscription_id, "SUSPENDED_AUTH_REVOKED")
            return SnapshotRunReceipt(
                subscription_id=subscription_id, biz_date=biz_date, run_status="FAILED"
            )
        day = date.fromisoformat(biz_date)
        snapshot_ids: list[str] = []
        overall = "SUCCEEDED"
        doris_rows: list[dict[str, Any]] = []
        for index, dsl in enumerate(sub.subscribed_dsls):
            plan = _PLAN_ADAPTER.validate_python(dsl)
            metric_uri = _metric_uri(plan)
            snapshot_id = "snap_" + _sha(
                f"{sub.tenant_id}|{subscription_id}|{biz_date}|{index}|{current.rls_scope_hash}"
            )[:32]
            idem = _sha(
                f"{subscription_id}|{biz_date}|{metric_uri}|{current.rls_scope_hash}"
            )
            try:
                result = await self._query_engine.compile_and_execute(
                    plan=plan,
                    security=current,
                    trace_id=f"sched-{subscription_id}-{biz_date}-{index}",
                )
            except QueryEngineError:
                await self._snaps.upsert(
                    _snapshot_row(
                        snapshot_id=snapshot_id,
                        idem=idem,
                        day=day,
                        sub=sub,
                        ctx=current,
                        metric_uri=metric_uri,
                        spec_hash=idem,
                        data_watermark="UNAVAILABLE",
                        dqc_status="FAILED",
                        run_status="FAILED",
                        metric_value=None,
                        lineage={"degradation": "QUERY_ENGINE_ERROR"},
                    )
                )
                snapshot_ids.append(snapshot_id)
                overall = "FAILED"
                continue
            receipt = result.receipt
            ready = receipt.status == "DELIVERED" and receipt.certification_level != "PARTIAL_NOT_READY"
            value = _scalar_value(result) if ready else None
            watermark = (
                receipt.per_metric_watermarks[0].watermark
                if receipt.per_metric_watermarks
                else "UNREGISTERED"
            )
            dqc_status = "PASSED" if ready else "NOT_READY"
            row_status = "SUCCEEDED" if ready else "PARTIAL_NOT_READY"
            if row_status == "PARTIAL_NOT_READY" and overall == "SUCCEEDED":
                overall = "PARTIAL_NOT_READY"
            await self._snaps.upsert(
                _snapshot_row(
                    snapshot_id=snapshot_id,
                    idem=idem,
                    day=day,
                    sub=sub,
                    ctx=current,
                    metric_uri=metric_uri,
                    spec_hash=receipt.spec_hash,
                    data_watermark=watermark,
                    dqc_status=dqc_status,
                    run_status=row_status,
                    metric_value=value,
                    lineage=receipt.model_dump(mode="json"),
                )
            )
            snapshot_ids.append(snapshot_id)
            doris_rows.append(
                {
                    "subscription_id": subscription_id,
                    "biz_date": biz_date,
                    "metric_uri": metric_uri,
                    "metric_value": value,
                    "rls_scope_hash": current.rls_scope_hash,
                    "clearance": current.sensitivity_clearance,
                    "spec_hash": receipt.spec_hash,
                    "data_watermark": watermark,
                }
            )
        if doris_rows:
            try:
                await self._sink.write(doris_rows)
            except Exception:  # noqa: BLE001 - 派生同步失败不阻断 PG 权威账本
                self.degraded = True
        return SnapshotRunReceipt(
            subscription_id=subscription_id,
            biz_date=biz_date,
            run_status=_RUN_TO_DTO[overall],  # type: ignore[misc]
            snapshot_ids=tuple(snapshot_ids),
        )

    async def backfill_subscription(
        self,
        subscription_id: str,
        up_to_biz_date: str,
        requester_ctx: UserSecurityContext,
        *,
        max_days: int = 30,
    ) -> tuple[SnapshotRunReceipt, ...]:
        sub = await self._subs.get(subscription_id)
        if sub is None:
            raise SnapshotNotFound(f"订阅 {subscription_id} 不存在")
        if sub.owner_user_id != requester_ctx.user_id or sub.tenant_id != requester_ctx.tenant_id:
            raise SnapshotAccessDenied("ERR_SUBSCRIPTION_FORBIDDEN", "只能回填本人的订阅")
        days = max(1, min(max_days, self._max_backfill_days))
        end = date.fromisoformat(up_to_biz_date)
        receipts: list[SnapshotRunReceipt] = []
        for offset in range(days):
            biz_date = (end - timedelta(days=offset)).isoformat()
            receipts.append(
                await self.trigger_subscription_run(
                    subscription_id, biz_date, f"backfill-{subscription_id}-{biz_date}"
                )
            )
        return tuple(receipts)

    # -- 读取（读取期重验） ----------------------------------------------
    async def query_snapshot(
        self, subscription_id: str, biz_date: str, requester_ctx: UserSecurityContext
    ) -> DailyKpiSnapshotView:
        views = await self.list_snapshots(subscription_id, biz_date, requester_ctx)
        return views[0]

    async def list_snapshots(
        self, subscription_id: str, biz_date: str, requester_ctx: UserSecurityContext
    ) -> Sequence[DailyKpiSnapshotView]:
        sub = await self._subs.get(subscription_id)
        if sub is None:
            raise SnapshotNotFound(f"订阅 {subscription_id} 不存在")
        if sub.owner_user_id != requester_ctx.user_id or sub.tenant_id != requester_ctx.tenant_id:
            raise SnapshotAccessDenied("ERR_SUBSCRIPTION_FORBIDDEN", "只能读取本人的订阅快照")
        rows = await self._snaps.list(
            tenant_id=sub.tenant_id,
            subscription_id=subscription_id,
            biz_date=date.fromisoformat(biz_date),
        )
        if not rows:
            raise SnapshotNotFound(f"{subscription_id} 在 {biz_date} 无快照")
        for row in rows:
            if row.rls_scope_hash != requester_ctx.rls_scope_hash:
                raise SnapshotAccessDenied(
                    "ERR_SNAPSHOT_RLS_MISMATCH",
                    "当前账号权限范围与快照计算期不一致，拒绝返回历史大区快照",
                )
        return tuple(
            DailyKpiSnapshotView(
                subscription_id=subscription_id,
                biz_date=biz_date,
                run_status=_RUN_TO_DTO.get(row.run_status, "FAILED"),  # type: ignore[arg-type]
                metric_uri=row.metric_uri,
                metric_value=row.metric_value,
                watermark=row.watermark,
            )
            for row in rows
        )


def _record(row: SubscriptionRow) -> KpiSubscriptionRecord:
    return KpiSubscriptionRecord(
        subscription_id=row.subscription_id,
        owner_user_id=row.owner_user_id,
        sub_name=row.sub_name,
        domain_id=row.domain_id,
        status=row.status,  # type: ignore[arg-type]
        schedule_cron=row.schedule_cron,
    )


def _metric_uri(plan: CanonicalQueryPlan) -> str:
    from contracts.intent_dsl_v3 import (
        MetricQueryPlan,
        ReconciliationBridgePlan,
        WhatIfSimulationPlan,
    )

    if isinstance(plan, ReconciliationBridgePlan):
        return plan.right_metric_uri
    if isinstance(plan, WhatIfSimulationPlan):
        return plan.target_metric_uri
    if isinstance(plan, MetricQueryPlan):
        return plan.locked_metrics[0]
    return "metric://executive_cross_domain/unknown@v1"


def _snapshot_row(
    *,
    snapshot_id: str,
    idem: str,
    day: date,
    sub: SubscriptionRow,
    ctx: UserSecurityContext,
    metric_uri: str,
    spec_hash: str,
    data_watermark: str,
    dqc_status: str,
    run_status: str,
    metric_value: float | None,
    lineage: dict[str, Any],
) -> dict[str, Any]:
    return {
        "snapshot_row_id": snapshot_id,
        "biz_date": day,
        "tenant_id": sub.tenant_id,
        "idempotency_key": idem,
        "subscription_id": sub.subscription_id,
        "owner_user_id": sub.owner_user_id,
        "rls_scope_hash": ctx.rls_scope_hash,
        "clearance": ctx.sensitivity_clearance,
        "metric_uri": metric_uri,
        "spec_hash": spec_hash,
        "data_watermark": data_watermark,
        "dqc_status": dqc_status,
        "run_status": run_status,
        "metric_value": metric_value,
        "lineage_receipt": to_jsonable(lineage),
    }


def build_router(scheduler: KpiScheduler):
    router = APIRouter(tags=["ext_kpi_scheduler"])

    @router.get("/api/v1/subscriptions/kpi")
    async def list_subscriptions(request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_scheduler"):
            return disabled_response("ext_kpi_scheduler")
        auth = await authenticate(request, require_idempotency=False)
        records = await scheduler.list_subscriptions(auth.security)
        return {"subscriptions": [r.model_dump(mode="json") for r in records]}

    @router.post("/api/v1/subscriptions/kpi")
    async def upsert_subscription(request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_scheduler"):
            return disabled_response("ext_kpi_scheduler")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        req, err = validate_body(KpiSubscriptionRequest, body)
        if err is not None:
            return err
        record = await scheduler.upsert_subscription(req, auth.security)
        return record.model_dump(mode="json")

    @router.post("/api/v1/subscriptions/kpi/{subscription_id}/run")
    async def run_subscription(subscription_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_scheduler"):
            return disabled_response("ext_kpi_scheduler")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        biz_date = body.get("biz_date")
        if not isinstance(biz_date, str):
            return error_response("ERR_INVALID_REQUEST_BODY", "缺少 biz_date", status=422)
        sub = await scheduler._subs.get(subscription_id)  # noqa: SLF001 - 路由与实现同包
        if sub is not None and (
            sub.owner_user_id != auth.security.user_id
            or sub.tenant_id != auth.security.tenant_id
        ):
            return error_response("ERR_SUBSCRIPTION_FORBIDDEN", "只能运行本人的订阅", status=403)
        receipt = await scheduler.trigger_subscription_run(
            subscription_id, biz_date, auth.idempotency_key or "run"
        )
        return receipt.model_dump(mode="json")

    @router.post("/api/v1/subscriptions/kpi/{subscription_id}/backfill")
    async def backfill_subscription(subscription_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_scheduler"):
            return disabled_response("ext_kpi_scheduler")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        up_to = body.get("up_to_biz_date")
        if not isinstance(up_to, str):
            return error_response("ERR_INVALID_REQUEST_BODY", "缺少 up_to_biz_date", status=422)
        max_days = body.get("max_days", 30)
        try:
            receipts = await scheduler.backfill_subscription(
                subscription_id, up_to, auth.security, max_days=int(max_days)
            )
        except SnapshotAccessDenied as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        except SnapshotNotFound as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return {"receipts": [r.model_dump(mode="json") for r in receipts]}

    @router.get("/api/v1/subscriptions/kpi/{subscription_id}/snapshots")
    async def list_snapshots(subscription_id: str, request: Request, biz_date: str) -> Any:
        if not extension_enabled(request, "ext_kpi_scheduler"):
            return disabled_response("ext_kpi_scheduler")
        auth = await authenticate(request, require_idempotency=False)
        try:
            views = await scheduler.list_snapshots(subscription_id, biz_date, auth.security)
        except SnapshotAccessDenied as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        except SnapshotNotFound as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return {"snapshots": [v.model_dump(mode="json") for v in views]}

    return router


__all__ = [
    "AiomysqlDorisSnapshotSink",
    "InMemorySnapshotRepository",
    "InMemorySubscriptionRepository",
    "KpiScheduler",
    "NullSnapshotSink",
    "PgSnapshotRepository",
    "PgSubscriptionRepository",
    "SnapshotAccessDenied",
    "SnapshotNotFound",
    "SnapshotRepository",
    "SnapshotRow",
    "SnapshotSink",
    "SubscriptionRepository",
    "SubscriptionRow",
    "build_router",
]
