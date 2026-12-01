"""基于 ``aiomysql`` 的可取消执行器基类（Doris 与 MySQL OLTP 共用）。

取消语义（guardrails §3 ``cancellation``）：
- 每个物理查询独占一条数据连接并登记 ``CONNECTION_ID``；
- 超时或用户取消时，经**独立控制连接**下发 ``KILL QUERY <conn_id>``（只杀查询、连接存活）；
- ``kill_ack_ms`` / ``kill_ok`` 如实上报：KILL 失败绝不伪称已取消；
- 调用者任务被取消时仍强制调度一次 KILL，杜绝僵尸查询。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import aiomysql

from services.core.config import guardrails
from services.core.semantic_compiler.builder import to_dbapi_sql

from .models import ExecutionOutcome


@dataclass(frozen=True)
class KillReport:
    ack_ms: int
    ok: bool


def _safe_marker(trace_id: str) -> str:
    return "".join(ch for ch in trace_id if ch.isalnum() or ch in "-_")[:64] or "unknown"


class AiomysqlExecutor:
    engine_kind = "doris"

    def __init__(
        self,
        *,
        connect_kwargs: Callable[[], dict[str, Any]],
        kill_timeout_s: float | None = None,
    ) -> None:
        self._connect_kwargs = connect_kwargs
        self._kill_timeout_s = (
            kill_timeout_s
            if kill_timeout_s is not None
            else guardrails().loop_and_budget_caps.cancellation.kill_ack_sla_ms / 1000
        )
        self._control: aiomysql.Connection | None = None
        self._control_lock = asyncio.Lock()
        self._active: set[int] = set()
        self._kill_tasks: set[asyncio.Task[Any]] = set()
        self.physical_query_count = 0
        self.kill_count = 0

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------

    async def execute(
        self,
        sql: str,
        params: dict[str, Any] | None,
        *,
        trace_id: str,
        timeout_ms: int,
        cancel_event: asyncio.Event | None = None,
    ) -> ExecutionOutcome:
        dbapi, args = to_dbapi_sql(sql, params or {})
        marked = f"/* databot trace_id={_safe_marker(trace_id)} */ {dbapi}"
        conn = await aiomysql.connect(**self._connect_kwargs())
        connection_id: int | None = None
        started = time.monotonic()
        status = "DELIVERED"
        kill_ack_ms: int | None = None
        kill_ok: bool | None = None
        rows: tuple[tuple[Any, ...], ...] = ()
        columns: tuple[str, ...] = ()
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT CONNECTION_ID()")
                fetched = await cur.fetchone()
                connection_id = int(fetched[0])
            self._active.add(connection_id)
            self.physical_query_count += 1

            query_task = asyncio.create_task(self._run_query(conn, marked, args))
            try:
                if cancel_event is None:
                    rows, columns = await asyncio.wait_for(query_task, timeout_ms / 1000)
                else:
                    cancel_wait = asyncio.create_task(cancel_event.wait())
                    done, _ = await asyncio.wait(
                        {query_task, cancel_wait},
                        timeout=timeout_ms / 1000,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if query_task in done:
                        rows, columns = query_task.result()
                    else:
                        status = "CANCELLED" if cancel_event.is_set() else "TIMEOUT"
                        report = await self.kill(connection_id)
                        kill_ack_ms, kill_ok = (report.ack_ms, True) if report.ok else (None, False)
                        await self._drain(query_task)
                    cancel_wait.cancel()
            except TimeoutError:
                status = "TIMEOUT"
                report = await self.kill(connection_id)
                kill_ack_ms, kill_ok = (report.ack_ms, True) if report.ok else (None, False)
                await self._drain(query_task)
            except asyncio.CancelledError:
                # 调用者断连/被取消：必须仍尝试物理 KILL，且不阻塞取消传播
                if connection_id is not None:
                    task = asyncio.create_task(self.kill(connection_id))
                    self._kill_tasks.add(task)
                    task.add_done_callback(self._kill_tasks.discard)
                raise

            return ExecutionOutcome(
                rows=rows,
                columns=columns,
                engine_query_id=str(connection_id) if connection_id is not None else None,
                status=status,  # type: ignore[arg-type]
                latency_ms=int((time.monotonic() - started) * 1000),
                kill_ack_ms=kill_ack_ms,
                kill_ok=kill_ok,
            )
        finally:
            if connection_id is not None:
                self._active.discard(connection_id)
            with contextlib.suppress(Exception):
                conn.close()

    async def kill(self, connection_id: int) -> KillReport:
        """经独立控制连接物理取消查询；串行持有控制连接，ack 从实际下发时刻计时。"""
        async with self._control_lock:
            started = time.monotonic()
            for attempt in (1, 2):
                try:
                    if self._control is None or self._control.closed:
                        self._control = await aiomysql.connect(**self._connect_kwargs())
                    async with self._control.cursor() as cur:
                        await asyncio.wait_for(
                            cur.execute(f"KILL QUERY {int(connection_id)}"),
                            timeout=self._kill_timeout_s,
                        )
                        await cur.fetchall()
                    self.kill_count += 1
                    return KillReport(int((time.monotonic() - started) * 1000), True)
                except Exception:  # noqa: BLE001 - 控制连接失效时重建重试一次
                    with contextlib.suppress(Exception):
                        if self._control is not None:
                            self._control.close()
                    self._control = None
                    if attempt == 2:
                        break
            return KillReport(int((time.monotonic() - started) * 1000), False)

    @property
    def active_connection_ids(self) -> frozenset[int]:
        return frozenset(self._active)

    async def aclose(self) -> None:
        if self._kill_tasks:
            await asyncio.gather(*self._kill_tasks, return_exceptions=True)
        async with self._control_lock:
            if self._control is not None:
                try:
                    self._control.close()
                finally:
                    self._control = None

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    async def _run_query(
        self, conn: aiomysql.Connection, sql: str, args: tuple[Any, ...]
    ) -> tuple[tuple[tuple[Any, ...], ...], tuple[str, ...]]:
        async with conn.cursor() as cur:
            await cur.execute(sql, args)
            rows = await cur.fetchall()
            columns = tuple(desc[0] for desc in cur.description) if cur.description else ()
            return tuple(rows), columns

    @staticmethod
    async def _drain(task: asyncio.Task[Any]) -> None:
        # 被 KILL 的查询会抛错，属预期
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(task, timeout=5.0)
        if not task.done():
            task.cancel()


__all__ = ["AiomysqlExecutor", "KillReport"]
