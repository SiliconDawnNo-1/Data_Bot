"""[P1] ext_user_memory：异步用户记忆与背压受控预热。

设计边界（SPI ``MemoryProvider``，FAIL_OPEN，timeout 50ms）：

- **严格四维隔离**：所有记忆条目按 ``(tenant_id, user_id, rls_scope_hash, sensitivity_clearance)``
  隔离读取与写入；转岗（``rls_scope_hash`` 变化）后旧记忆自动失效（RT-15）；
- **预热不越权**：预热复用 Core ``QueryEngine``，以**该用户自己的**安全上下文编译执行，
  缓存键天然含 ``rls_scope_hash``，东区预热绝不可能被南区命中（RT-15）；
- **背压受控**：预热按配置并发上限运行，超限直接跳过，绝不与在线问数抢 OLAP 资源；
- 记忆只是增强：读取失败一律 FAIL_OPEN 返回空上下文包，绝不阻断主交付。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import asyncpg
from contracts.extension_dto import MemoryItem, PersonalContextPack
from contracts.intent_dsl_v3 import CanonicalQueryPlan
from contracts.security import UserSecurityContext
from fastapi import APIRouter, Request
from pydantic import TypeAdapter

from services.core.spi.protocols import QueryEngine
from services.extensions._http import (
    authenticate,
    disabled_response,
    extension_enabled,
)

_PLAN_ADAPTER: TypeAdapter[CanonicalQueryPlan] = TypeAdapter(CanonicalQueryPlan)

#: 契约 MemoryItem.kind ↔ 控制面 mem_user_profile_item.memory_kind
_KIND_TO_DB = {
    "WATCH_TEMPLATE": "HIGH_FREQ_WATCH_TEMPLATE",
    "RECENT_ENTITY": "METRIC_ENTITY_AFFINITY",
    "PREFERENCE": "DEFAULT_PREFERENCE",
    "ALIAS": "DEFAULT_PREFERENCE",
}
_DB_TO_KIND = {
    "HIGH_FREQ_WATCH_TEMPLATE": "WATCH_TEMPLATE",
    "METRIC_ENTITY_AFFINITY": "RECENT_ENTITY",
    "DEFAULT_PREFERENCE": "PREFERENCE",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class MemoryRow:
    item_id: str
    memory_kind: str
    item_key: str
    payload: dict[str, Any]
    decayed_score: float
    hit_count_14d: int
    last_hit_at: datetime


class MemoryRepository(Protocol):
    async def upsert_item(
        self,
        *,
        tenant_id: str,
        user_id: str,
        rls_scope_hash: str,
        clearance: int,
        kind: str,
        item_key: str,
        payload: dict[str, Any],
    ) -> None: ...

    async def list_items(
        self,
        *,
        tenant_id: str,
        user_id: str,
        rls_scope_hash: str,
        clearance: int,
        limit: int,
    ) -> list[MemoryRow]: ...

    async def deactivate_scope(
        self, *, user_id: str, old_rls_scope_hash: str
    ) -> int: ...

    async def eligible_prewarm(
        self,
        *,
        tenant_id: str,
        user_id: str,
        rls_scope_hash: str,
        clearance: int,
        min_hits: int,
        limit: int,
    ) -> list[MemoryRow]: ...

    async def log_prewarm_success(
        self,
        *,
        item_id: str,
        tenant_id: str,
        user_id: str,
        rls_scope_hash: str,
        clearance: int,
        spec_hash: str,
        data_watermark: str,
        safe_cache_key: str,
        latency_ms: int,
        idempotency_key: str,
        task_date: str,
    ) -> None: ...


def _item_id(*, tenant_id: str, user_id: str, rls_scope_hash: str, kind: str, item_key: str) -> str:
    return "mem_" + _sha(f"{tenant_id}|{user_id}|{rls_scope_hash}|{kind}|{item_key}")[:40]


class InMemoryMemoryRepository:
    """纯内存实现（L1 单测 / 无库环境）。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}

    async def upsert_item(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, kind, item_key, payload
    ) -> None:
        key = (tenant_id, user_id, rls_scope_hash, kind, item_key)
        existing = self._rows.get(key)
        now = datetime.now(UTC)
        if existing is None:
            self._rows[key] = {
                "item_id": _item_id(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    rls_scope_hash=rls_scope_hash,
                    kind=kind,
                    item_key=item_key,
                ),
                "tenant_id": tenant_id,
                "user_id": user_id,
                "rls_scope_hash": rls_scope_hash,
                "clearance": clearance,
                "kind": kind,
                "item_key": item_key,
                "payload": dict(payload),
                "score": 1.0,
                "hits": 1,
                "last_hit_at": now,
                "active": True,
            }
        else:
            existing["payload"] = dict(payload)
            existing["score"] += 1.0
            existing["hits"] += 1
            existing["last_hit_at"] = now
            existing["active"] = True
            existing["clearance"] = clearance

    async def list_items(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, limit
    ) -> list[MemoryRow]:
        rows = [
            row
            for row in self._rows.values()
            if row["tenant_id"] == tenant_id
            and row["user_id"] == user_id
            and row["rls_scope_hash"] == rls_scope_hash
            and row["clearance"] == clearance
            and row["active"]
        ]
        rows.sort(key=lambda r: (-r["score"], r["last_hit_at"]))
        return [_to_row(row) for row in rows[:limit]]

    async def deactivate_scope(self, *, user_id, old_rls_scope_hash) -> int:
        count = 0
        for row in self._rows.values():
            if row["user_id"] == user_id and row["rls_scope_hash"] == old_rls_scope_hash and row["active"]:
                row["active"] = False
                count += 1
        return count

    async def eligible_prewarm(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, min_hits, limit
    ) -> list[MemoryRow]:
        rows = [
            row
            for row in self._rows.values()
            if row["tenant_id"] == tenant_id
            and row["user_id"] == user_id
            and row["rls_scope_hash"] == rls_scope_hash
            and row["clearance"] == clearance
            and row["active"]
            and row["kind"] == "HIGH_FREQ_WATCH_TEMPLATE"
            and row["hits"] >= min_hits
        ]
        rows.sort(key=lambda r: -r["score"])
        return [_to_row(row) for row in rows[:limit]]

    async def log_prewarm_success(self, **_: Any) -> None:
        return None


def _to_row(row: dict[str, Any]) -> MemoryRow:
    return MemoryRow(
        item_id=row["item_id"],
        memory_kind=row["kind"],
        item_key=row["item_key"],
        payload=dict(row["payload"]),
        decayed_score=float(row["score"]),
        hit_count_14d=int(row["hits"]),
        last_hit_at=row["last_hit_at"],
    )


_UPSERT_SQL = """
INSERT INTO data_agent_meta.mem_user_profile_item
    (item_id, tenant_id, user_id, rls_scope_hash, sensitivity_clearance, memory_kind,
     item_key, payload_json, decayed_score, hit_count_14d, is_pinned, is_active,
     last_hit_at, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, 1.0, 1, FALSE, TRUE, now(), now(), now())
ON CONFLICT (tenant_id, user_id, rls_scope_hash, memory_kind, item_key)
DO UPDATE SET
    payload_json = EXCLUDED.payload_json,
    sensitivity_clearance = EXCLUDED.sensitivity_clearance,
    decayed_score = mem_user_profile_item.decayed_score + 1.0,
    hit_count_14d = mem_user_profile_item.hit_count_14d + 1,
    is_active = TRUE,
    last_hit_at = now(),
    updated_at = now()
"""

_LIST_SQL = """
SELECT item_id, memory_kind, item_key, payload_json, decayed_score, hit_count_14d, last_hit_at
FROM data_agent_meta.mem_user_profile_item
WHERE tenant_id = $1 AND user_id = $2 AND rls_scope_hash = $3
  AND sensitivity_clearance = $4 AND is_active = TRUE
ORDER BY decayed_score DESC, last_hit_at DESC
LIMIT $5
"""

_DEACTIVATE_SQL = """
UPDATE data_agent_meta.mem_user_profile_item
SET is_active = FALSE, updated_at = now()
WHERE user_id = $1 AND rls_scope_hash = $2 AND is_active = TRUE
"""

_PREWARM_SQL = """
SELECT item_id, memory_kind, item_key, payload_json, decayed_score, hit_count_14d, last_hit_at
FROM data_agent_meta.mem_user_profile_item
WHERE tenant_id = $1 AND user_id = $2 AND rls_scope_hash = $3
  AND sensitivity_clearance = $4 AND is_active = TRUE
  AND memory_kind = 'HIGH_FREQ_WATCH_TEMPLATE' AND hit_count_14d >= $5
ORDER BY decayed_score DESC
LIMIT $6
"""

_PREWARM_LOG_SQL = """
INSERT INTO data_agent_meta.mem_prewarm_task_log
    (task_id, task_date, tenant_id, idempotency_key, user_id, rls_scope_hash,
     sensitivity_clearance, template_item_id, metric_spec_hash, data_watermark,
     safe_cache_key, task_status, attempt_no, latency_ms, finished_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 'SUCCEEDED', 1, $12, now())
ON CONFLICT (idempotency_key, task_date) DO NOTHING
"""


class PgMemoryRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def upsert_item(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, kind, item_key, payload
    ) -> None:
        item_id = _item_id(
            tenant_id=tenant_id, user_id=user_id, rls_scope_hash=rls_scope_hash, kind=kind, item_key=item_key
        )
        await self._pool.execute(
            _UPSERT_SQL,
            item_id,
            tenant_id,
            user_id,
            rls_scope_hash,
            clearance,
            kind,
            item_key,
            json.dumps(payload, ensure_ascii=False),
        )

    async def list_items(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, limit
    ) -> list[MemoryRow]:
        rows = await self._pool.fetch(_LIST_SQL, tenant_id, user_id, rls_scope_hash, clearance, limit)
        return [_pg_row(row) for row in rows]

    async def deactivate_scope(self, *, user_id, old_rls_scope_hash) -> int:
        result = await self._pool.execute(_DEACTIVATE_SQL, user_id, old_rls_scope_hash)
        return int(result.split()[-1]) if result.startswith("UPDATE") else 0

    async def eligible_prewarm(
        self, *, tenant_id, user_id, rls_scope_hash, clearance, min_hits, limit
    ) -> list[MemoryRow]:
        rows = await self._pool.fetch(
            _PREWARM_SQL, tenant_id, user_id, rls_scope_hash, clearance, min_hits, limit
        )
        return [_pg_row(row) for row in rows]

    async def log_prewarm_success(
        self,
        *,
        item_id,
        tenant_id,
        user_id,
        rls_scope_hash,
        clearance,
        spec_hash,
        data_watermark,
        safe_cache_key,
        latency_ms,
        idempotency_key,
        task_date,
    ) -> None:
        await self._pool.execute(
            _PREWARM_LOG_SQL,
            "pw_" + idempotency_key[:40],
            task_date,
            tenant_id,
            idempotency_key,
            user_id,
            rls_scope_hash,
            clearance,
            item_id,
            spec_hash,
            data_watermark,
            safe_cache_key,
            latency_ms,
        )


def _pg_row(row: asyncpg.Record) -> MemoryRow:
    payload = row["payload_json"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return MemoryRow(
        item_id=str(row["item_id"]),
        memory_kind=str(row["memory_kind"]),
        item_key=str(row["item_key"]),
        payload=dict(payload or {}),
        decayed_score=float(row["decayed_score"]),
        hit_count_14d=int(row["hit_count_14d"]),
        last_hit_at=row["last_hit_at"],
    )


class UserMemoryProvider:
    """``MemoryProvider`` v1 实现 + 预热能力。"""

    def __init__(
        self,
        repository: MemoryRepository,
        query_engine: QueryEngine,
        *,
        half_life_days: int = 14,
        max_context_tokens: int = 400,
        watch_min_hits: int = 3,
        prewarm_max_templates: int = 5,
        prewarm_concurrency: int = 2,
    ) -> None:
        self._repo = repository
        self._query_engine = query_engine
        self._half_life_days = max(1, half_life_days)
        self._max_context_tokens = max(1, max_context_tokens)
        self._watch_min_hits = watch_min_hits
        self._prewarm_max_templates = prewarm_max_templates
        self._prewarm_concurrency = max(1, prewarm_concurrency)
        self._prewarm_active = 0

    # -- MemoryProvider ---------------------------------------------------
    async def fetch_context_pack(
        self, ctx: UserSecurityContext, *, max_tokens: int = 400
    ) -> PersonalContextPack:
        budget = min(max_tokens or self._max_context_tokens, self._max_context_tokens)
        rows = await self._repo.list_items(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            rls_scope_hash=ctx.rls_scope_hash,
            clearance=ctx.sensitivity_clearance,
            limit=64,
        )
        now = datetime.now(UTC)
        ranked = sorted(rows, key=lambda row: self._decayed_score(row, now), reverse=True)
        items: list[MemoryItem] = []
        used = 0
        for row in ranked:
            content = str(row.payload.get("content", row.item_key))
            cost = max(1, len(content) // 4)
            if used + cost > budget:
                break
            used += cost
            items.append(
                MemoryItem(
                    item_id=row.item_id,
                    kind=_DB_TO_KIND.get(row.memory_kind, "PREFERENCE"),  # type: ignore[arg-type]
                    content=content,
                    half_life_days=self._half_life_days,
                    last_hit_at=row.last_hit_at.isoformat() if row.last_hit_at else None,
                    hit_count_14d=row.hit_count_14d,
                )
            )
        return PersonalContextPack(
            user_id=ctx.user_id,
            rls_scope_hash=ctx.rls_scope_hash,
            items=tuple(items),
            token_estimate=used,
        )

    async def record_query_signal(self, event: dict) -> None:
        tenant_id = str(event.get("tenant_id") or "default")
        user_id = event.get("user_id")
        rls_scope_hash = event.get("rls_scope_hash")
        clearance = event.get("clearance")
        if not user_id or not rls_scope_hash or not isinstance(clearance, int):
            return
        dsl = event.get("canonical_dsl")
        dsl_hash = event.get("canonical_dsl_hash")
        if isinstance(dsl, dict) and isinstance(dsl_hash, str):
            await self._repo.upsert_item(
                tenant_id=tenant_id,
                user_id=str(user_id),
                rls_scope_hash=str(rls_scope_hash),
                clearance=clearance,
                kind=_KIND_TO_DB["WATCH_TEMPLATE"],
                item_key=dsl_hash,
                payload={
                    "content": f"watch:{dsl_hash[:12]}",
                    "canonical_dsl": dsl,
                },
            )
        for metric_uri in list(event.get("metric_uris") or ())[:5]:
            await self._repo.upsert_item(
                tenant_id=tenant_id,
                user_id=str(user_id),
                rls_scope_hash=str(rls_scope_hash),
                clearance=clearance,
                kind=_KIND_TO_DB["RECENT_ENTITY"],
                item_key=str(metric_uri),
                payload={"content": str(metric_uri)},
            )

    async def invalidate_user_scope(self, user_id: str, old_rls_scope_hash: str) -> int:
        return await self._repo.deactivate_scope(
            user_id=user_id, old_rls_scope_hash=old_rls_scope_hash
        )

    # -- 预热（背压受控） -------------------------------------------------
    async def prewarm_templates(self, ctx: UserSecurityContext) -> int:
        if self._prewarm_active >= self._prewarm_concurrency:
            return 0
        self._prewarm_active += 1
        try:
            rows = await self._repo.eligible_prewarm(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                rls_scope_hash=ctx.rls_scope_hash,
                clearance=ctx.sensitivity_clearance,
                min_hits=self._watch_min_hits,
                limit=self._prewarm_max_templates,
            )
            warmed = 0
            for row in rows:
                dsl = row.payload.get("canonical_dsl")
                if not isinstance(dsl, dict):
                    continue
                started = time.perf_counter()
                try:
                    plan = _PLAN_ADAPTER.validate_python(dsl)
                    result = await self._query_engine.compile_and_execute(
                        plan=plan, security=ctx, trace_id=f"prewarm-{row.item_id}"
                    )
                except Exception:  # noqa: BLE001 - 单个模板失败不阻断其余预热
                    continue
                warmed += 1
                latency_ms = int((time.perf_counter() - started) * 1000)
                watermark = (
                    result.receipt.per_metric_watermarks[0].watermark
                    if result.receipt.per_metric_watermarks
                    else "UNREGISTERED"
                )
                day = datetime.now(UTC).date().isoformat()
                idem = _sha(f"{row.item_id}|{day}")
                try:
                    await self._repo.log_prewarm_success(
                        item_id=row.item_id,
                        tenant_id=ctx.tenant_id,
                        user_id=ctx.user_id,
                        rls_scope_hash=ctx.rls_scope_hash,
                        clearance=ctx.sensitivity_clearance,
                        spec_hash=result.receipt.spec_hash,
                        data_watermark=watermark,
                        safe_cache_key=result.receipt.safe_result_key,
                        latency_ms=latency_ms,
                        idempotency_key=idem,
                        task_date=day,
                    )
                except Exception:  # noqa: BLE001 - 预热日志失败不影响预热结果
                    continue
            return warmed
        finally:
            self._prewarm_active -= 1

    def _decayed_score(self, row: MemoryRow, now: datetime) -> float:
        age_days = max(0.0, (now - row.last_hit_at).total_seconds() / 86400.0)
        return row.decayed_score * (0.5 ** (age_days / self._half_life_days))


def build_router(provider: UserMemoryProvider):
    """[P1] REST 路由（预热/上下文包查询）；开关关闭时统一返回 503。"""
    router = APIRouter(tags=["ext_user_memory"])

    @router.post("/api/v1/memory/prewarm")
    async def prewarm(request: Request) -> Any:
        if not extension_enabled(request, "ext_user_memory"):
            return disabled_response("ext_user_memory")
        auth = await authenticate(request, require_idempotency=True)
        warmed = await provider.prewarm_templates(auth.security)
        return {"warmed": warmed, "user_id": auth.security.user_id}

    @router.get("/api/v1/memory/context-pack")
    async def context_pack(request: Request) -> Any:
        if not extension_enabled(request, "ext_user_memory"):
            return disabled_response("ext_user_memory")
        auth = await authenticate(request, require_idempotency=False)
        pack = await provider.fetch_context_pack(auth.security)
        return pack.model_dump(mode="json")

    return router


__all__ = [
    "InMemoryMemoryRepository",
    "MemoryRepository",
    "MemoryRow",
    "PgMemoryRepository",
    "UserMemoryProvider",
    "build_router",
]
