"""引用计数 SingleFlight（同 ``safe_result_key`` 冷并发合并为一次物理查询）。

并发契约：
- 进程内用独立 ``exec_task`` + ``Future`` 合并同一 key 的并发调用：50 并发 → 1 次物理执行；
- **消费者引用计数**：leader/joiner 都是消费者；只有当最后一个消费者离开且结果未产生时
  才设置 ``cancel`` 触发物理 ``KILL QUERY``（``singleflight_refcount_cancel``）。
  因此一个 leader 请求取消不会误杀仍在等待的其它消费者；
- 执行体跑在后台任务里，与任一调用者的任务取消解耦，避免"调用者断连导致 key 永久悬挂"；
- Redis 引用计数为跨进程可见性（best-effort），Redis 故障自动降级，不影响进程内合并。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from services.core.config import guardrails

T = TypeVar("T")

_REFCOUNT_PREFIX = "databot:sf:refcount:"


class SingleFlightCancelled(Exception):
    """调用者自身被取消（共享执行仍在为其它消费者运行）。"""


@dataclass
class _Call:
    future: asyncio.Future[Any]
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    waiters: int = 0
    done: bool = False
    exec_task: asyncio.Task[Any] | None = None
    driver: asyncio.Task[None] | None = None


class SingleFlight:
    def __init__(
        self,
        *,
        redis: Redis | None = None,
        refcount_ttl_seconds: int | None = None,
    ) -> None:
        self._inflight: dict[str, _Call] = {}
        self._redis = redis
        self._refcount_ttl = (
            refcount_ttl_seconds
            if refcount_ttl_seconds is not None
            else int(guardrails().l0.singleflight_refcount_ttl_seconds or 0)
        )
        self.redis_degraded = False
        self.last_error: str | None = None

    async def run(
        self,
        key: str,
        leader_fn: Callable[[asyncio.Event], Awaitable[T]],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> T:
        loop = asyncio.get_running_loop()
        call = self._inflight.get(key)
        is_leader = call is None
        if call is None:
            call = _Call(future=loop.create_future())
            self._inflight[key] = call
        call.waiters += 1

        try:
            if is_leader:
                # 执行体独立成后台任务：调用者取消不会直接杀死共享查询
                async def _invoke() -> T:
                    return await leader_fn(call.cancel)

                call.exec_task = asyncio.create_task(_invoke())
                call.driver = asyncio.create_task(self._drive(key, call))
            await self._refcount_incr(key)
            return cast(T, await self._await_shared(call.future, cancel_event))
        finally:
            call.waiters -= 1
            await self._safe_decr(key)
            if call.waiters <= 0 and not call.done:
                # 最后一个消费者离开：取消物理执行，并摘除 inflight 允许新请求重新领跑
                call.cancel.set()
                if self._inflight.get(key) is call:
                    self._inflight.pop(key, None)
                if is_leader and call.exec_task is None:
                    self._resolve(key, call, exc=SingleFlightCancelled("leader aborted before execution"))

    async def _drive(self, key: str, call: _Call) -> None:
        """后台驱动执行体，并把结果/异常落到共享 Future（永不向无人等待处抛异常）。"""
        assert call.exec_task is not None
        try:
            result = await call.exec_task
        except BaseException as exc:  # noqa: BLE001 - 作为后台任务，必须自行收敛
            self._resolve(key, call, exc=exc)
        else:
            self._resolve(key, call, result=result)

    def _resolve(self, key: str, call: _Call, *, result: Any = None, exc: BaseException | None = None) -> None:
        if call.done:
            return
        call.done = True
        if self._inflight.get(key) is call:
            self._inflight.pop(key, None)
        future = call.future
        if future.done():
            return
        if call.waiters <= 0:
            # 无人等待：取消 Future，避免 "exception was never retrieved" 噪声
            future.cancel()
            return
        if exc is not None:
            future.set_exception(exc)
        else:
            future.set_result(result)

    @staticmethod
    async def _await_shared(future: asyncio.Future[Any], cancel_event: asyncio.Event | None) -> Any:
        if cancel_event is None:
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                if future.cancelled():
                    raise SingleFlightCancelled("共享执行已被取消") from None
                raise
        fut_task = asyncio.ensure_future(asyncio.shield(future))
        evt_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait({fut_task, evt_task}, return_when=asyncio.FIRST_COMPLETED)
            if fut_task in done:
                try:
                    return fut_task.result()
                except asyncio.CancelledError:
                    if future.cancelled():
                        raise SingleFlightCancelled("共享执行已被取消") from None
                    raise
            raise SingleFlightCancelled("等待期间请求被取消，共享执行仍在运行")
        finally:
            evt_task.cancel()
            if not fut_task.done():
                fut_task.cancel()

    async def _refcount_incr(self, key: str) -> None:
        if self._redis is None:
            return
        refkey = _REFCOUNT_PREFIX + key
        try:
            pipe = self._redis.pipeline()
            pipe.incr(refkey)
            pipe.expire(refkey, self._refcount_ttl)
            await pipe.execute()
        except (RedisError, OSError) as exc:
            self.redis_degraded = True
            self.last_error = f"{type(exc).__name__}: {exc}"

    async def _refcount_decr(self, key: str) -> None:
        if self._redis is None:
            return
        refkey = _REFCOUNT_PREFIX + key
        try:
            remaining = await self._redis.decr(refkey)
            if remaining <= 0:
                await self._redis.delete(refkey)
        except (RedisError, OSError) as exc:
            self.redis_degraded = True
            self.last_error = f"{type(exc).__name__}: {exc}"

    async def _safe_decr(self, key: str) -> None:
        # finally 内的清理必须完成，即使当前任务已被取消
        with contextlib.suppress(BaseException):
            await asyncio.shield(self._refcount_decr(key))

    async def aclose(self) -> None:
        tasks: list[asyncio.Task[Any]] = []
        for call in list(self._inflight.values()):
            if call.exec_task is not None:
                call.exec_task.cancel()
                tasks.append(call.exec_task)
            if call.driver is not None:
                call.driver.cancel()
                tasks.append(call.driver)
            if not call.future.done():
                call.future.cancel()
        self._inflight.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._redis is not None:
            with contextlib.suppress(RedisError, OSError):
                await self._redis.aclose()


__all__ = ["SingleFlight", "SingleFlightCancelled"]
