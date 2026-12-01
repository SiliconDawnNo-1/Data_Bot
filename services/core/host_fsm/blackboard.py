"""Typed Blackboard：会话线程级上下文（跨轮追问的唯一记忆载体）。

安全铁律（RT-03 / guardrails ``require_blackboard_inheritance_match``）：

- 加载结果只作为**候选**，是否可继承由 :meth:`UserSecurityContext.can_inherit_from`
  判定；不匹配时调用方必须传 ``previous_result=None``，绝不把他人上下文喂给意图引擎；
- 键按 ``tenant_id + session_id`` 隔离，同一线程内东区/南区用户互不可见对方缓存；
- Redis 故障自动降级为进程内字典（本机单进程），并标记 ``degraded`` 供凭证降级码汇总。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from contracts.intent_dsl_v3 import IntentPipelineResult
from redis.asyncio import Redis
from redis.exceptions import RedisError

_BLACKBOARD_PREFIX = "databot:bb"
_BLACKBOARD_TTL_SECONDS = 1800


@dataclass(frozen=True)
class BlackboardEntry:
    trace_id: str
    tenant_id: str
    user_id: str
    session_id: str
    rls_scope_hash: str
    pipeline_json: dict[str, Any]

    def to_pipeline(self) -> IntentPipelineResult:
        return IntentPipelineResult.model_validate(self.pipeline_json)


class ThreadBlackboard(Protocol):
    degraded: bool

    async def load(self, *, tenant_id: str, session_id: str) -> BlackboardEntry | None: ...

    async def save(self, entry: BlackboardEntry) -> None: ...

    async def clear(self, *, tenant_id: str, session_id: str) -> None: ...


def _key(tenant_id: str, session_id: str) -> str:
    return f"{_BLACKBOARD_PREFIX}:{tenant_id}:{session_id}"


class InMemoryThreadBlackboard:
    def __init__(self) -> None:
        self._entries: dict[str, BlackboardEntry] = {}
        self.degraded = False

    async def load(self, *, tenant_id: str, session_id: str) -> BlackboardEntry | None:
        return self._entries.get(_key(tenant_id, session_id))

    async def save(self, entry: BlackboardEntry) -> None:
        self._entries[_key(entry.tenant_id, entry.session_id)] = entry

    async def clear(self, *, tenant_id: str, session_id: str) -> None:
        self._entries.pop(_key(tenant_id, session_id), None)


class RedisThreadBlackboard:
    def __init__(self, redis: Redis, *, ttl_seconds: int = _BLACKBOARD_TTL_SECONDS) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._fallback = InMemoryThreadBlackboard()
        self.degraded = False

    async def load(self, *, tenant_id: str, session_id: str) -> BlackboardEntry | None:
        try:
            raw = await self._redis.get(_key(tenant_id, session_id))
        except (RedisError, OSError):
            self.degraded = True
            return await self._fallback.load(tenant_id=tenant_id, session_id=session_id)
        if raw is None:
            return None
        payload = json.loads(raw)
        return BlackboardEntry(
            trace_id=payload["trace_id"],
            tenant_id=payload["tenant_id"],
            user_id=payload["user_id"],
            session_id=payload["session_id"],
            rls_scope_hash=payload["rls_scope_hash"],
            pipeline_json=payload["pipeline"],
        )

    async def save(self, entry: BlackboardEntry) -> None:
        payload = {
            "trace_id": entry.trace_id,
            "tenant_id": entry.tenant_id,
            "user_id": entry.user_id,
            "session_id": entry.session_id,
            "rls_scope_hash": entry.rls_scope_hash,
            "pipeline": entry.pipeline_json,
        }
        try:
            await self._redis.set(
                _key(entry.tenant_id, entry.session_id),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ex=self._ttl,
            )
        except (RedisError, OSError):
            self.degraded = True
            await self._fallback.save(entry)

    async def clear(self, *, tenant_id: str, session_id: str) -> None:
        try:
            await self._redis.delete(_key(tenant_id, session_id))
        except (RedisError, OSError):
            self.degraded = True
        await self._fallback.clear(tenant_id=tenant_id, session_id=session_id)


__all__ = [
    "BlackboardEntry",
    "InMemoryThreadBlackboard",
    "RedisThreadBlackboard",
    "ThreadBlackboard",
]
