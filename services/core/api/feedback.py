"""用户问数反馈（``ux_query_feedback``）：Watchdog 点踩抽检闭环的写入口。

- 只允许 trace 属主提交（跨用户 403，杜绝篡改他人审计）；
- 唯一键 ``(tenant_id, trace_id, user_id)``：重复提交按最新值更新（幂等）；
- trace 必须存在于执行账本，且租户一致。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal, Protocol

import asyncpg


class FeedbackWriter(Protocol):
    async def write(
        self,
        *,
        tenant_id: str,
        trace_id: str,
        trace_created_at: datetime,
        user_id: str,
        rating: int,
        reason_code: str | None,
        comment: str | None,
    ) -> str: ...


def feedback_id_for(*, tenant_id: str, trace_id: str, user_id: str) -> str:
    payload = f"{tenant_id}\x1f{trace_id}\x1f{user_id}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


_PG_FEEDBACK_SQL = """
INSERT INTO data_agent_meta.ux_query_feedback
    (feedback_id, tenant_id, trace_id, trace_created_at, user_id, rating, reason_code, comment)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (tenant_id, trace_id, user_id) DO UPDATE SET
    rating = EXCLUDED.rating,
    reason_code = EXCLUDED.reason_code,
    comment = EXCLUDED.comment
"""


class InMemoryFeedbackWriter:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

    async def write(
        self,
        *,
        tenant_id: str,
        trace_id: str,
        trace_created_at: datetime,
        user_id: str,
        rating: Literal[-1, 1] | int,
        reason_code: str | None,
        comment: str | None,
    ) -> str:
        feedback_id = feedback_id_for(tenant_id=tenant_id, trace_id=trace_id, user_id=user_id)
        record = {
            "feedback_id": feedback_id,
            "tenant_id": tenant_id,
            "trace_id": trace_id,
            "trace_created_at": trace_created_at,
            "user_id": user_id,
            "rating": rating,
            "reason_code": reason_code,
            "comment": comment,
        }
        # 与 PgFeedbackWriter 的 ON CONFLICT 语义一致：同 (tenant, trace, user) 覆盖
        for index, existing in enumerate(self.records):
            if (
                existing["tenant_id"] == tenant_id
                and existing["trace_id"] == trace_id
                and existing["user_id"] == user_id
            ):
                self.records[index] = record
                return feedback_id
        self.records.append(record)
        return feedback_id


class PgFeedbackWriter:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def write(
        self,
        *,
        tenant_id: str,
        trace_id: str,
        trace_created_at: datetime,
        user_id: str,
        rating: Literal[-1, 1] | int,
        reason_code: str | None,
        comment: str | None,
    ) -> str:
        feedback_id = feedback_id_for(tenant_id=tenant_id, trace_id=trace_id, user_id=user_id)
        await self._pool.execute(
            _PG_FEEDBACK_SQL,
            feedback_id,
            tenant_id,
            trace_id,
            trace_created_at,
            user_id,
            int(rating),
            reason_code,
            comment,
        )
        return feedback_id


__all__ = ["FeedbackWriter", "InMemoryFeedbackWriter", "PgFeedbackWriter", "feedback_id_for"]
