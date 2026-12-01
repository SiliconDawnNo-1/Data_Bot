"""认证技能剧本执行器：≤12 条子查询按**用户级并发槽**排队（默认 2），防槽位死锁。

关键并发语义（见 ``config/guardrails.yaml → lanes.L2_RCA_SKILL``）：

- 严禁一次性预占 12 个 ``sys_user_quota_ledger`` 槽位（会与单用户上限 2 死锁）；
- 每个用户独立 ``asyncio.Semaphore(user_max_concurrent_slots)``，子查询在信号量内
  逐条进入 Core ``QueryEngine.compile_and_execute``（100% 复用 Gate/RLS/QCRG）；
- 整批受 ``v1_local_deadline_ms`` 总预算约束；任一子查询失败由 ``TaskGroup``
  取消同批兄弟任务并向上抛出，绝不静默返回部分结果。
"""

from __future__ import annotations

import asyncio

from contracts.extension_dto import ExtensionQueryResult, PlaybookExecutionPlan
from contracts.security import UserSecurityContext

from services.core.spi.protocols import QueryEngine, QueryEngineError


class PlaybookError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class PlaybookExecutor:
    def __init__(
        self,
        query_engine: QueryEngine,
        *,
        max_user_concurrency: int = 2,
        max_subqueries: int = 12,
        deadline_ms: int | None = None,
    ) -> None:
        if max_user_concurrency < 1 or max_subqueries < 1:
            raise ValueError("并发槽与子查询上限必须为正整数")
        if deadline_ms is not None and deadline_ms < 1:
            raise ValueError("剧本总预算必须为正整数")
        self._engine = query_engine
        self._max_user_concurrency = max_user_concurrency
        self._max_subqueries = max_subqueries
        self._deadline_ms = deadline_ms
        self._semaphores: dict[tuple[str, str], asyncio.Semaphore] = {}

    @property
    def max_user_concurrency(self) -> int:
        return self._max_user_concurrency

    async def execute(
        self,
        plan: PlaybookExecutionPlan,
        ctx: UserSecurityContext,
        *,
        trace_id: str,
    ) -> tuple[ExtensionQueryResult, ...]:
        count = len(plan.sub_plans)
        if count > self._max_subqueries or count > plan.max_subqueries:
            raise PlaybookError(
                "ERR_SKILL_PLAYBOOK_TOO_LARGE",
                f"剧本子查询 {count} 条超过上限 "
                f"{min(self._max_subqueries, plan.max_subqueries)}",
            )
        semaphore = self._semaphores.setdefault(
            (ctx.tenant_id, ctx.user_id), asyncio.Semaphore(self._max_user_concurrency)
        )
        results: dict[int, ExtensionQueryResult] = {}

        async def run_one(index: int) -> None:
            async with semaphore:
                results[index] = await self._engine.compile_and_execute(
                    plan=plan.sub_plans[index],
                    security=ctx,
                    trace_id=f"{trace_id}-{index}",
                )

        timeout = self._deadline_ms / 1000 if self._deadline_ms else None
        try:
            async with asyncio.timeout(timeout):
                async with asyncio.TaskGroup() as group:
                    for index in range(count):
                        group.create_task(run_one(index))
        except TimeoutError as exc:
            raise PlaybookError(
                "ERR_SKILL_DEADLINE_EXCEEDED",
                f"剧本执行超过 {self._deadline_ms}ms 总预算",
            ) from exc
        except BaseExceptionGroup as group:
            for error in _flatten(group):
                if isinstance(error, QueryEngineError):
                    raise error from None
                if isinstance(error, asyncio.CancelledError):
                    raise
            raise PlaybookError("ERR_SKILL_SUBQUERY_FAILED", str(group)) from group
        return tuple(results[index] for index in range(count))


def _flatten(group: BaseExceptionGroup) -> list[BaseException]:
    flattened: list[BaseException] = []
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            flattened.extend(_flatten(error))
        else:
            flattened.append(error)
    return flattened


__all__ = ["PlaybookError", "PlaybookExecutor"]
