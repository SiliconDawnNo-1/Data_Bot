"""L0 语义缓存（三键合一 ``safe_result_key`` 为唯一键）。

- 真源：``contracts.security.compute_safe_result_key``（含 rls_scope_hash + clearance +
  spec_hash + watermark + engine_id），本模块**不**另起键算法；
- 缓存条目存放完整 :class:`VerifiableDataReceipt` + 结果集，命中后零重算；
- Redis 故障时 fail-open 返回 miss 并置 ``degraded``，由网关写入
  ``receipt.degradations``（``CACHE_AND_SF_BYPASSED``），绝不静默。
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from contracts.receipt import VerifiableDataReceipt, to_jsonable
from redis.asyncio import Redis
from redis.exceptions import RedisError

from services.core.config import guardrails

_KEY_PREFIX = "databot:l0:"


@dataclass(frozen=True)
class CachedPayload:
    receipt: VerifiableDataReceipt
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]


def encode_payload(payload: CachedPayload) -> str:
    body = {
        "receipt": payload.receipt.model_dump(mode="json"),
        "columns": list(payload.columns),
        "rows": to_jsonable(payload.rows),
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def decode_payload(raw: str | bytes) -> CachedPayload:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    body = json.loads(raw)
    return CachedPayload(
        receipt=VerifiableDataReceipt.model_validate(body["receipt"]),
        columns=tuple(body["columns"]),
        rows=tuple(tuple(row) for row in body["rows"]),
    )


class SemanticCache(Protocol):
    degraded: bool

    async def get(self, key: str) -> CachedPayload | None: ...

    async def set(self, key: str, payload: CachedPayload, ttl_seconds: int) -> None: ...

    async def clear_namespace(self) -> int: ...

    async def aclose(self) -> None: ...


class InMemorySemanticCache:
    """进程内兜底缓存（Redis 不可用或纯单元测试）。"""

    def __init__(self, *, ttl_seconds: int | None = None) -> None:
        self.degraded = False
        self._default_ttl = ttl_seconds if ttl_seconds is not None else int(guardrails().l0.cache_ttl_seconds or 0)
        self._store: dict[str, tuple[float, CachedPayload]] = {}

    async def get(self, key: str) -> CachedPayload | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, payload = entry
        if expires_at < time.monotonic():
            self._store.pop(key, None)
            return None
        return payload

    async def set(self, key: str, payload: CachedPayload, ttl_seconds: int) -> None:
        ttl = ttl_seconds or self._default_ttl
        self._store[key] = (time.monotonic() + ttl, payload)

    async def clear_namespace(self) -> int:
        count = len(self._store)
        self._store.clear()
        return count

    async def aclose(self) -> None:
        return None


class RedisSemanticCache:
    """Redis L0 语义缓存；任何 Redis 异常均降级为 miss 并置 ``degraded``。"""

    def __init__(
        self,
        url: str,
        *,
        socket_timeout_s: float = 1.0,
        socket_connect_timeout_s: float = 1.0,
        client: Redis | None = None,
    ) -> None:
        self.degraded = False
        self.last_error: str | None = None
        self._client = client or Redis.from_url(
            url,
            decode_responses=True,
            socket_timeout=socket_timeout_s,
            socket_connect_timeout=socket_connect_timeout_s,
        )

    @property
    def client(self) -> Redis:
        return self._client

    def _mark_degraded(self, exc: BaseException) -> None:
        self.degraded = True
        self.last_error = f"{type(exc).__name__}: {exc}"

    async def get(self, key: str) -> CachedPayload | None:
        try:
            raw = await self._client.get(_KEY_PREFIX + key)
        except (RedisError, OSError) as exc:
            self._mark_degraded(exc)
            return None
        if raw is None:
            return None
        try:
            return decode_payload(raw)
        except (ValueError, KeyError, TypeError) as exc:  # 脏值视为 miss，不阻断主链路
            self._mark_degraded(exc)
            return None

    async def set(self, key: str, payload: CachedPayload, ttl_seconds: int) -> None:
        try:
            await self._client.set(_KEY_PREFIX + key, encode_payload(payload), ex=ttl_seconds or None)
        except (RedisError, OSError) as exc:
            self._mark_degraded(exc)

    async def clear_namespace(self) -> int:
        removed = 0
        try:
            async for key in self._client.scan_iter(match=f"{_KEY_PREFIX}*", count=200):
                removed += int(await self._client.delete(key))
        except (RedisError, OSError) as exc:
            self._mark_degraded(exc)
        return removed

    async def aclose(self) -> None:
        with contextlib.suppress(RedisError, OSError):
            await self._client.aclose()


def payload_from_result(
    receipt: VerifiableDataReceipt,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> CachedPayload:
    return CachedPayload(
        receipt=receipt,
        columns=tuple(columns),
        rows=tuple(tuple(row) for row in rows),
    )


__all__ = [
    "CachedPayload",
    "InMemorySemanticCache",
    "RedisSemanticCache",
    "SemanticCache",
    "decode_payload",
    "encode_payload",
    "payload_from_result",
]
