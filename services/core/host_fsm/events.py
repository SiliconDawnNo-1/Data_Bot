"""领域事件发布（Redis Streams，best-effort）。

``QueryExecutedEvent`` 只携带语义指纹与运行指标，**严禁包含原始明细行**
（契约见 ``contracts.events_and_sse.QueryExecutedPayload``）。

事件是增强环的输入（记忆/洞察），发布失败绝不阻断主干；失败只置 ``degraded``。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Protocol

from contracts.events_and_sse import EventEnvelope, QueryExecutedPayload
from redis.asyncio import Redis
from redis.exceptions import RedisError

_QUERY_EXECUTED_STREAM = "databot:events:query_executed"
_STREAM_MAXLEN = 10000


class EventPublisher(Protocol):
    degraded: bool

    async def publish_query_executed(
        self, payload: QueryExecutedPayload, *, tenant_id: str, trace_id: str
    ) -> None: ...


class NullEventPublisher:
    degraded = False

    async def publish_query_executed(
        self, payload: QueryExecutedPayload, *, tenant_id: str, trace_id: str
    ) -> None:
        return None


class RedisStreamPublisher:
    def __init__(self, redis: Redis, *, stream: str = _QUERY_EXECUTED_STREAM) -> None:
        self._redis = redis
        self._stream = stream
        self.degraded = False

    async def publish_query_executed(
        self, payload: QueryExecutedPayload, *, tenant_id: str, trace_id: str
    ) -> None:
        envelope = EventEnvelope(
            event_id=uuid.uuid4().hex,
            event_type="QueryExecutedEvent",
            tenant_id=tenant_id,
            occurred_at=datetime.now(UTC),
            trace_id=trace_id,
            idempotency_key=trace_id,
            payload=payload.model_dump(mode="json"),
        )
        try:
            await self._redis.xadd(
                self._stream,
                {"event": json.dumps(envelope.model_dump(mode="json"), ensure_ascii=False)},
                maxlen=_STREAM_MAXLEN,
                approximate=True,
            )
        except (RedisError, OSError):
            self.degraded = True


__all__ = ["EventPublisher", "NullEventPublisher", "RedisStreamPublisher"]
