"""[P4] ext_kpi_launchpad：可配置一键预计算 KPI 卡片（0 LLM，复用 Core 主核）。

边界（SPI ``KpiLaunchpadService``，ISOLATED，timeout 100ms）：

- 卡片只登记**单指标自包含** DSL，刷新时复用 Core ``QueryEngine.compile_and_execute``，
  与在线问数共享 Gate 1/2、三键合一缓存与可验证凭证；
- 快照按 ``(rls_scope_hash, clearance, spec_hash, watermark)`` 落库，读侧按当前权限匹配，
  ``DATA_NOT_READY``（未锁账/水位未就绪）时数值严格为 ``None``（严禁填 0）；
- 卡片是增强：刷新失败只影响该卡片，核心问数主干零阻断。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import asyncpg
from contracts.extension_dto import (
    ExtensionQueryResult,
    KpiCardConfigRecord,
    KpiCardConfigRequest,
    KpiCardSnapshotView,
)
from contracts.intent_dsl_v3 import CanonicalQueryPlan, MetricQueryPlan, canonical_plan_hash
from contracts.receipt import to_jsonable
from contracts.security import UserSecurityContext
from fastapi import APIRouter, Request
from pydantic import TypeAdapter

from services.core.spi.protocols import QueryEngine
from services.extensions._http import (
    authenticate,
    disabled_response,
    error_response,
    extension_enabled,
    read_json,
    validate_body,
)

_PLAN_ADAPTER: TypeAdapter[CanonicalQueryPlan] = TypeAdapter(CanonicalQueryPlan)


class KpiError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class KpiCardRow:
    card_id: str
    tenant_id: str
    owner_user_id: str
    title: str
    domain_id: str
    primary_metric_uri: str
    canonical_dsl: dict[str, Any]
    dsl_hash: str


@dataclass(frozen=True)
class KpiSnapshotRow:
    card_id: str
    certification_level: str
    metric_value: float | None
    computed_at: str
    watermark: str
    spec_hash: str


class KpiCardRepository(Protocol):
    async def resolve_metric_domain(self, *, tenant_id: str, metric_uri: str) -> str | None: ...

    async def upsert_card(self, row: KpiCardRow) -> None: ...

    async def get_card(self, *, tenant_id: str, card_id: str) -> KpiCardRow | None: ...

    async def list_cards(self, *, tenant_id: str, owner_user_id: str) -> list[KpiCardRow]: ...

    async def save_snapshot(
        self,
        *,
        card: KpiCardRow,
        rls_scope_hash: str,
        clearance: int,
        spec_hash: str,
        watermark: str,
        dqc_status: str,
        metric_value: float | None,
        payload: dict[str, Any],
        lineage_receipt: dict[str, Any],
    ) -> None: ...

    async def latest_snapshot(
        self, *, tenant_id: str, card_id: str, rls_scope_hash: str, clearance: int
    ) -> KpiSnapshotRow | None: ...


class InMemoryKpiCardRepository:
    def __init__(self, metric_domains: dict[str, str] | None = None) -> None:
        self._cards: dict[tuple[str, str], KpiCardRow] = {}
        self._snapshots: list[dict[str, Any]] = []
        self._metric_domains = dict(metric_domains or {})

    async def resolve_metric_domain(self, *, tenant_id, metric_uri):
        return self._metric_domains.get(metric_uri)

    async def upsert_card(self, row: KpiCardRow) -> None:
        self._cards[(row.tenant_id, row.card_id)] = row

    async def get_card(self, *, tenant_id, card_id):
        return self._cards.get((tenant_id, card_id))

    async def list_cards(self, *, tenant_id, owner_user_id):
        return [c for c in self._cards.values() if c.tenant_id == tenant_id and c.owner_user_id == owner_user_id]

    async def save_snapshot(
        self, *, card, rls_scope_hash, clearance, spec_hash, watermark, dqc_status, metric_value, payload, lineage_receipt
    ) -> None:
        self._snapshots.append(
            {
                "card_id": card.card_id,
                "tenant_id": card.tenant_id,
                "rls_scope_hash": rls_scope_hash,
                "clearance": clearance,
                "spec_hash": spec_hash,
                "watermark": watermark,
                "dqc_status": dqc_status,
                "metric_value": metric_value,
                "certification_level": payload.get("certification_level"),
                "computed_at": _now_iso(),
            }
        )

    async def latest_snapshot(self, *, tenant_id, card_id, rls_scope_hash, clearance):
        rows = [
            r
            for r in self._snapshots
            if r["tenant_id"] == tenant_id
            and r["card_id"] == card_id
            and r["rls_scope_hash"] == rls_scope_hash
            and r["clearance"] == clearance
        ]
        if not rows:
            return None
        latest = rows[-1]
        return KpiSnapshotRow(
            card_id=card_id,
            certification_level=str(latest["certification_level"] or "EXPLORATORY"),
            metric_value=latest["metric_value"],
            computed_at=str(latest["computed_at"]),
            watermark=str(latest["watermark"]),
            spec_hash=str(latest["spec_hash"]),
        )


_DOMAIN_SQL = """
SELECT domain_id FROM data_agent_meta.metric_definition
WHERE tenant_id = $1 AND metric_uri = $2
LIMIT 1
"""

_UPSERT_CARD_SQL = """
INSERT INTO data_agent_meta.ux_kpi_card_config
    (card_id, tenant_id, card_title, card_scope, owner_user_id, domain_id,
     primary_metric_uri, canonical_dsl_json, dsl_hash, refresh_cron, viz_hint_json,
     display_order, is_enabled, created_at, updated_at)
VALUES ($1, $2, $3, 'PERSONAL', $4, $5, $6, $7::jsonb, $8, '30 7 * * *', '{}'::jsonb, 100, TRUE, now(), now())
ON CONFLICT (card_id) DO UPDATE SET
    card_title = EXCLUDED.card_title,
    domain_id = EXCLUDED.domain_id,
    primary_metric_uri = EXCLUDED.primary_metric_uri,
    canonical_dsl_json = EXCLUDED.canonical_dsl_json,
    dsl_hash = EXCLUDED.dsl_hash,
    updated_at = now()
"""

_GET_CARD_SQL = """
SELECT card_id, tenant_id, owner_user_id, card_title, domain_id,
       primary_metric_uri, canonical_dsl_json, dsl_hash
FROM data_agent_meta.ux_kpi_card_config
WHERE tenant_id = $1 AND card_id = $2 AND is_enabled = TRUE
"""

_LIST_CARDS_SQL = """
SELECT card_id, tenant_id, owner_user_id, card_title, domain_id,
       primary_metric_uri, canonical_dsl_json, dsl_hash
FROM data_agent_meta.ux_kpi_card_config
WHERE tenant_id = $1 AND owner_user_id = $2 AND is_enabled = TRUE
ORDER BY display_order, updated_at DESC
"""

_UPSERT_SNAPSHOT_SQL = """
INSERT INTO data_agent_meta.ux_kpi_card_snapshot
    (snapshot_id, tenant_id, card_id, rls_scope_hash, sensitivity_clearance,
     metric_spec_hash, data_watermark, dqc_status, payload_json, lineage_receipt_json,
     computed_at, expires_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, now(), now() + interval '15 minutes')
ON CONFLICT (tenant_id, card_id, rls_scope_hash, sensitivity_clearance, metric_spec_hash, data_watermark)
DO UPDATE SET
    dqc_status = EXCLUDED.dqc_status,
    payload_json = EXCLUDED.payload_json,
    lineage_receipt_json = EXCLUDED.lineage_receipt_json,
    computed_at = now(),
    expires_at = now() + interval '15 minutes'
"""

_LATEST_SNAPSHOT_SQL = """
SELECT card_id, metric_spec_hash, data_watermark, dqc_status, payload_json, computed_at
FROM data_agent_meta.ux_kpi_card_snapshot
WHERE tenant_id = $1 AND card_id = $2 AND rls_scope_hash = $3 AND sensitivity_clearance = $4
ORDER BY computed_at DESC
LIMIT 1
"""


class PgKpiCardRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def resolve_metric_domain(self, *, tenant_id, metric_uri):
        value = await self._pool.fetchval(_DOMAIN_SQL, tenant_id, metric_uri)
        return str(value) if value is not None else None

    async def upsert_card(self, row: KpiCardRow) -> None:
        await self._pool.execute(
            _UPSERT_CARD_SQL,
            row.card_id,
            row.tenant_id,
            row.title,
            row.owner_user_id,
            row.domain_id,
            row.primary_metric_uri,
            json.dumps(row.canonical_dsl, ensure_ascii=False),
            row.dsl_hash,
        )

    async def get_card(self, *, tenant_id, card_id):
        row = await self._pool.fetchrow(_GET_CARD_SQL, tenant_id, card_id)
        return _card_row(row) if row is not None else None

    async def list_cards(self, *, tenant_id, owner_user_id):
        rows = await self._pool.fetch(_LIST_CARDS_SQL, tenant_id, owner_user_id)
        return [_card_row(row) for row in rows]

    async def save_snapshot(
        self, *, card, rls_scope_hash, clearance, spec_hash, watermark, dqc_status, metric_value, payload, lineage_receipt
    ) -> None:
        snapshot_id = "ks_" + _sha(
            f"{card.tenant_id}|{card.card_id}|{rls_scope_hash}|{clearance}|{spec_hash}|{watermark}"
        )[:32]
        await self._pool.execute(
            _UPSERT_SNAPSHOT_SQL,
            snapshot_id,
            card.tenant_id,
            card.card_id,
            rls_scope_hash,
            clearance,
            spec_hash,
            watermark,
            dqc_status,
            json.dumps(payload, ensure_ascii=False),
            json.dumps(lineage_receipt, ensure_ascii=False),
        )

    async def latest_snapshot(self, *, tenant_id, card_id, rls_scope_hash, clearance):
        row = await self._pool.fetchrow(
            _LATEST_SNAPSHOT_SQL, tenant_id, card_id, rls_scope_hash, clearance
        )
        if row is None:
            return None
        payload = row["payload_json"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        raw_value = (payload or {}).get("metric_value")
        return KpiSnapshotRow(
            card_id=str(row["card_id"]),
            certification_level=str((payload or {}).get("certification_level") or "EXPLORATORY"),
            metric_value=None if raw_value is None else float(raw_value),
            computed_at=row["computed_at"].isoformat() if row["computed_at"] else _now_iso(),
            watermark=str(row["data_watermark"]),
            spec_hash=str(row["metric_spec_hash"]),
        )


def _card_row(row: asyncpg.Record) -> KpiCardRow:
    dsl = row["canonical_dsl_json"]
    if isinstance(dsl, str):
        dsl = json.loads(dsl)
    return KpiCardRow(
        card_id=str(row["card_id"]),
        tenant_id=str(row["tenant_id"]),
        owner_user_id=str(row["owner_user_id"]),
        title=str(row["card_title"]),
        domain_id=str(row["domain_id"]),
        primary_metric_uri=str(row["primary_metric_uri"]),
        canonical_dsl=dict(dsl or {}),
        dsl_hash=str(row["dsl_hash"]),
    )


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


class KpiLaunchpad:
    """``KpiLaunchpadService`` v1 实现。"""

    def __init__(self, repository: KpiCardRepository, query_engine: QueryEngine) -> None:
        self._repo = repository
        self._query_engine = query_engine

    async def upsert_card_config(
        self, req: KpiCardConfigRequest, ctx: UserSecurityContext
    ) -> KpiCardConfigRecord:
        plan = req.metric_dsl
        if not isinstance(plan, MetricQueryPlan) or len(plan.locked_metrics) != 1:
            raise KpiError(
                "ERR_KPI_CARD_UNSUPPORTED_DSL",
                "KPI 卡片 v1 仅支持单指标自包含 DSL（MetricQueryPlan，无维度/客群/谓词）",
            )
        if plan.group_by_dim_refs or plan.segment_refs or plan.where_predicates is not None:
            raise KpiError(
                "ERR_KPI_CARD_UNSUPPORTED_DSL",
                "KPI 卡片 DSL 不得携带维度/客群/谓词引用",
            )
        metric_uri = plan.locked_metrics[0]
        domain_id = await self._repo.resolve_metric_domain(
            tenant_id=ctx.tenant_id, metric_uri=metric_uri
        )
        if domain_id is None:
            raise KpiError("ERR_UNKNOWN_METRIC", f"未注册指标 {metric_uri}")
        dsl_hash = canonical_plan_hash(plan)
        card_id = "kpi_" + _sha(
            f"{ctx.tenant_id}|{ctx.user_id}|{dsl_hash}|{req.title}"
        )[:20]
        row = KpiCardRow(
            card_id=card_id,
            tenant_id=ctx.tenant_id,
            owner_user_id=ctx.user_id,
            title=req.title,
            domain_id=domain_id,
            primary_metric_uri=metric_uri,
            canonical_dsl=plan.model_dump(mode="json"),
            dsl_hash=dsl_hash,
        )
        await self._repo.upsert_card(row)
        return KpiCardConfigRecord(
            card_id=card_id,
            owner_user_id=ctx.user_id,
            title=req.title,
            spec_hash=dsl_hash,
        )

    async def refresh_card_snapshot(
        self, card_id: str, ctx: UserSecurityContext, *, idempotency_key: str
    ) -> KpiCardSnapshotView:
        card = await self._repo.get_card(tenant_id=ctx.tenant_id, card_id=card_id)
        if card is None:
            raise KpiError("ERR_KPI_CARD_NOT_FOUND", f"KPI 卡片 {card_id} 不存在", http_status=404)
        if card.owner_user_id != ctx.user_id:
            raise KpiError("ERR_KPI_CARD_FORBIDDEN", "只能刷新本人创建的 KPI 卡片", http_status=403)
        plan = _PLAN_ADAPTER.validate_python(card.canonical_dsl)
        result = await self._query_engine.compile_and_execute(
            plan=plan, security=ctx, trace_id=f"kpi-{card_id}-{idempotency_key}"
        )
        receipt = result.receipt
        ready = receipt.status == "DELIVERED" and receipt.certification_level != "PARTIAL_NOT_READY"
        metric_value = _scalar_value(result) if ready else None
        watermark = receipt.per_metric_watermarks[0].watermark if receipt.per_metric_watermarks else "UNREGISTERED"
        dqc_status = "PASSED" if ready else "NOT_READY"
        await self._repo.save_snapshot(
            card=card,
            rls_scope_hash=ctx.rls_scope_hash,
            clearance=ctx.sensitivity_clearance,
            spec_hash=receipt.spec_hash,
            watermark=watermark,
            dqc_status=dqc_status,
            metric_value=metric_value,
            payload={
                "metric_value": metric_value,
                "certification_level": receipt.certification_level,
                "columns": list(result.columns),
                "rows": to_jsonable(result.rows),
            },
            lineage_receipt=receipt.model_dump(mode="json"),
        )
        return KpiCardSnapshotView(
            card_id=card_id,
            title=card.title,
            metric_uri=card.primary_metric_uri,
            domain_id=card.domain_id,
            certification_level=receipt.certification_level,
            metric_value=metric_value,
            computed_at=_now_iso(),
            watermark=watermark,
            spec_hash=receipt.spec_hash,
        )

    async def list_visible_cards_with_snapshots(
        self, ctx: UserSecurityContext
    ) -> Sequence[KpiCardSnapshotView]:
        cards = await self._repo.list_cards(tenant_id=ctx.tenant_id, owner_user_id=ctx.user_id)
        views: list[KpiCardSnapshotView] = []
        for card in cards:
            snapshot = await self._repo.latest_snapshot(
                tenant_id=ctx.tenant_id,
                card_id=card.card_id,
                rls_scope_hash=ctx.rls_scope_hash,
                clearance=ctx.sensitivity_clearance,
            )
            if snapshot is None:
                views.append(
                    KpiCardSnapshotView(
                        card_id=card.card_id,
                        title=card.title,
                        metric_uri=card.primary_metric_uri,
                        domain_id=card.domain_id,
                        certification_level="EXPLORATORY",  # type: ignore[arg-type]
                        metric_value=None,
                        computed_at="",
                        watermark="UNREGISTERED",
                        spec_hash=card.dsl_hash,
                    )
                )
                continue
            views.append(
                KpiCardSnapshotView(
                    card_id=snapshot.card_id,
                    title=card.title,
                    metric_uri=card.primary_metric_uri,
                    domain_id=card.domain_id,
                    certification_level=snapshot.certification_level,  # type: ignore[arg-type]
                    metric_value=snapshot.metric_value,
                    computed_at=snapshot.computed_at,
                    watermark=snapshot.watermark,
                    spec_hash=snapshot.spec_hash,
                )
            )
        return tuple(views)


def build_router(launchpad: KpiLaunchpad):
    router = APIRouter(tags=["ext_kpi_launchpad"])

    @router.get("/api/v1/kpi-cards")
    async def list_cards(request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_launchpad"):
            return disabled_response("ext_kpi_launchpad")
        auth = await authenticate(request, require_idempotency=False)
        views = await launchpad.list_visible_cards_with_snapshots(auth.security)
        return {"cards": [view.model_dump(mode="json") for view in views]}

    @router.post("/api/v1/kpi-cards")
    async def upsert_card(request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_launchpad"):
            return disabled_response("ext_kpi_launchpad")
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        req, err = validate_body(KpiCardConfigRequest, body)
        if err is not None:
            return err
        try:
            record = await launchpad.upsert_card_config(req, auth.security)
        except KpiError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return record.model_dump(mode="json")

    @router.post("/api/v1/kpi-cards/{card_id}/refresh")
    async def refresh_card(card_id: str, request: Request) -> Any:
        if not extension_enabled(request, "ext_kpi_launchpad"):
            return disabled_response("ext_kpi_launchpad")
        auth = await authenticate(request, require_idempotency=True)
        try:
            view = await launchpad.refresh_card_snapshot(
                card_id, auth.security, idempotency_key=auth.idempotency_key or "refresh"
            )
        except KpiError as exc:
            return error_response(exc.code, exc.message, status=exc.http_status)
        return view.model_dump(mode="json")

    return router


__all__ = [
    "InMemoryKpiCardRepository",
    "KpiCardRepository",
    "KpiCardRow",
    "KpiError",
    "KpiLaunchpad",
    "KpiSnapshotRow",
    "PgKpiCardRepository",
    "build_router",
]
