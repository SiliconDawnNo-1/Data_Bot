"""M3 L3 红队：物理可取消执行器 1 秒内 KILL QUERY 生效且 0 僵尸查询。"""

from __future__ import annotations

import asyncio

import aiomysql
import pytest
from services.core.execution_gateway import DorisExecutor
from services.core.runtime_settings import runtime_settings

pytestmark = [pytest.mark.cambrix, pytest.mark.l3]

LONG_QUERY = "SELECT SLEEP(30)"


async def _query_still_running(connection_id: int) -> bool:
    s = runtime_settings()
    conn = await aiomysql.connect(
        host=s.doris_host,
        port=s.doris_port,
        user=s.doris_user,
        password=s.doris_password,
        autocommit=True,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SHOW PROCESSLIST")
            for row in await cur.fetchall():
                if int(row[1]) == connection_id and "SLEEP(30)" in str(row[11]):
                    return True
            return False
    finally:
        conn.close()


async def _await_no_zombie(connection_id: int, *, deadline_s: float = 1.5) -> bool:
    """在 deadline 内轮询进程列表，返回是否最终消失（True=无僵尸）。"""
    loop = asyncio.get_running_loop()
    end = loop.time() + deadline_s
    while loop.time() < end:
        if not await _query_still_running(connection_id):
            return True
        await asyncio.sleep(0.05)
    return False


async def test_user_cancel_kills_query_within_one_second() -> None:
    executor = DorisExecutor()
    try:
        cancel_event = asyncio.Event()

        async def trigger() -> None:
            await asyncio.sleep(0.3)
            cancel_event.set()

        trigger_task = asyncio.create_task(trigger())
        outcome = await executor.execute(
            LONG_QUERY,
            {},
            trace_id="trace-cancel-1",
            timeout_ms=15_000,
            cancel_event=cancel_event,
        )
        await trigger_task

        assert outcome.status == "CANCELLED"
        assert outcome.kill_ok is True
        assert outcome.kill_ack_ms is not None
        assert outcome.kill_ack_ms <= 1000, f"KILL ack {outcome.kill_ack_ms}ms 超过 1s SLA"
        assert outcome.latency_ms <= 3000
        assert outcome.engine_query_id is not None
        assert await _await_no_zombie(int(outcome.engine_query_id))
        assert executor.kill_count >= 1
    finally:
        await executor.aclose()


async def test_timeout_kills_query_within_one_second() -> None:
    executor = DorisExecutor()
    try:
        outcome = await executor.execute(
            LONG_QUERY,
            {},
            trace_id="trace-timeout-1",
            timeout_ms=500,
        )
        assert outcome.status == "TIMEOUT"
        assert outcome.kill_ok is True
        assert outcome.kill_ack_ms is not None and outcome.kill_ack_ms <= 1000
        assert outcome.latency_ms <= 3000
        assert await _await_no_zombie(int(outcome.engine_query_id))
        assert executor.kill_count >= 1
    finally:
        await executor.aclose()


async def test_executor_counts_only_physical_queries() -> None:
    executor = DorisExecutor()
    try:
        outcome = await executor.execute(
            "SELECT 1 AS one",
            {},
            trace_id="trace-count-1",
            timeout_ms=5000,
        )
        assert outcome.status == "DELIVERED"
        assert executor.physical_query_count == 1
        assert outcome.columns == ("one",)
        assert int(outcome.rows[0][0]) == 1
    finally:
        await executor.aclose()


async def _any_sleep_running() -> bool:
    s = runtime_settings()
    conn = await aiomysql.connect(
        host=s.doris_host,
        port=s.doris_port,
        user=s.doris_user,
        password=s.doris_password,
        autocommit=True,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SHOW PROCESSLIST")
            return any("SLEEP(30)" in str(row[11]) for row in await cur.fetchall())
    finally:
        conn.close()


async def test_caller_task_cancel_still_dispatches_physical_kill() -> None:
    """调用者任务被取消（如断连）也必须仍下发 KILL QUERY，不能留下僵尸查询。"""
    executor = DorisExecutor()
    try:
        task = asyncio.create_task(
            executor.execute(LONG_QUERY, {}, trace_id="trace-external-cancel", timeout_ms=15_000)
        )
        await asyncio.sleep(0.4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        loop = asyncio.get_running_loop()
        end = loop.time() + 1.5
        while loop.time() < end and await _any_sleep_running():  # noqa: ASYNC110 - 轮询外部 Doris 进程列表
            await asyncio.sleep(0.05)
        assert not await _any_sleep_running()
        assert executor.kill_count >= 1
    finally:
        await executor.aclose()
