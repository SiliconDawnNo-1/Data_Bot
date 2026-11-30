"""L1：Host FSM 纯逻辑与运行态基础设施（无需 DB / Redis）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from contracts.security import RlsOrgScope, UserSecurityContext
from redis.exceptions import RedisError
from services.core.host_fsm import (
    CancelRegistry,
    ExecutionFinish,
    ExecutionStart,
    FsmTransitionError,
    InMemoryExecutionStore,
    InMemorySlotLedger,
    InMemoryThreadBlackboard,
    RedisSlotLedger,
    SlotExceededError,
    assert_transition,
    final_state_for_gate,
    final_state_for_receipt,
    is_terminal,
    requires_step4,
)
from services.core.host_fsm.blackboard import BlackboardEntry

pytestmark = pytest.mark.l1


def _user(user_id: str = "u_sales_east", regions: tuple[str, ...] = ("CN_EAST",)) -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id=user_id,
        primary_dept_id="dept_sales_east",
        primary_domain_id="sales",
        sensitivity_clearance=2,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=regions),
    )


def test_terminal_states_and_transitions() -> None:
    assert is_terminal("DELIVERED_CERTIFIED")
    assert not is_terminal("RUNNING")
    assert_transition("RUNNING", "CLARIFYING")
    with pytest.raises(FsmTransitionError):
        assert_transition("CLARIFYING", "DELIVERED_CERTIFIED")


def test_gate_and_receipt_final_state_mapping() -> None:
    assert final_state_for_gate("REQUIRE_USER_CLARIFICATION") == "CLARIFYING"
    assert final_state_for_gate("GUIDED_SKILL_HANDOFF") == "CLARIFYING"
    assert final_state_for_gate("OUT_OF_SCOPE_GUIDED") == "SAFE_ABSTENTION_TICKET"
    assert final_state_for_gate("HARD_REJECT_PERMISSION") == "FAILED"
    with pytest.raises(ValueError):
        final_state_for_gate("AUTO_LOCKED")

    assert (
        final_state_for_receipt(status="DELIVERED", certification_level="PARTIAL_NOT_READY")
        == "DELIVERED_PARTIAL"
    )
    assert final_state_for_receipt(status="DELIVERED", certification_level="CERTIFIED") == "DELIVERED_CERTIFIED"
    assert final_state_for_receipt(status="TIMEOUT", certification_level="EXPLORATORY") == "TIMEOUT"
    assert final_state_for_receipt(status="L3_ASYNC_OFFERED", certification_level="EXPLORATORY") == "L3_ASYNC_OFFERED"


def test_finish_requires_step4_state_for_delivered_terminal() -> None:
    with pytest.raises(ValueError):
        ExecutionFinish(
            trace_id="trace-12345678",
            tenant_id="default",
            created_at=datetime.now(UTC),
            fsm_final_state="DELIVERED_CERTIFIED",
            step4_disambiguation_state=None,
            latency_ms=10,
        )
    # FAILED 允许 step4 为空（DDL CHECK）
    ExecutionFinish(
        trace_id="trace-12345678",
        tenant_id="default",
        created_at=datetime.now(UTC),
        fsm_final_state="FAILED",
        step4_disambiguation_state=None,
        latency_ms=10,
    )
    assert requires_step4("CLARIFYING")
    assert not requires_step4("CANCELLED")


async def _store_roundtrip() -> None:
    store = InMemoryExecutionStore()
    created_at = await store.start(
        ExecutionStart(
            trace_id="trace-store-1",
            tenant_id="default",
            session_id="session-0001",
            user_id="u_sales_east",
            active_domain_id="sales",
            rls_scope_hash="a" * 64,
            sensitivity_clearance=2,
            raw_user_query="2026年10月销售净收入",
            idempotency_key="idem-1",
        )
    )
    running = await store.get_status("trace-store-1", tenant_id="default")
    assert running is not None and running.fsm_final_state == "RUNNING"
    await store.finish(
        ExecutionFinish(
            trace_id="trace-store-1",
            tenant_id="default",
            created_at=created_at,
            fsm_final_state="DELIVERED_CERTIFIED",
            step4_disambiguation_state="AUTO_LOCKED",
            latency_ms=12,
        )
    )
    done = await store.get_status("trace-store-1", tenant_id="default")
    assert done is not None and done.fsm_final_state == "DELIVERED_CERTIFIED"
    # 终态不可再转移：重复 finish 不得覆盖
    await store.finish(
        ExecutionFinish(
            trace_id="trace-store-1",
            tenant_id="default",
            created_at=created_at,
            fsm_final_state="FAILED",
            step4_disambiguation_state=None,
            latency_ms=99,
        )
    )
    still_done = await store.get_status("trace-store-1", tenant_id="default")
    assert still_done is not None and still_done.fsm_final_state == "DELIVERED_CERTIFIED"


def test_execution_store_roundtrip() -> None:
    asyncio.run(_store_roundtrip())


async def _slot_limits() -> None:
    ledger = InMemorySlotLedger()
    lease_a = await ledger.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
    lease_b = await ledger.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
    with pytest.raises(SlotExceededError):
        await ledger.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
    await lease_a.release()
    await lease_a.release()  # 幂等
    lease_c = await ledger.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
    await lease_b.release()
    await lease_c.release()
    # 不同用户互不影响
    other = await ledger.acquire(tenant_id="default", user_id="u_sales_south", limit=2)
    await other.release()


def test_slot_ledger_limits() -> None:
    asyncio.run(_slot_limits())


async def _blackboard_isolation() -> None:
    board = InMemoryThreadBlackboard()
    east = _user()
    entry = BlackboardEntry(
        trace_id="trace-bb-0001",
        tenant_id="default",
        user_id=east.user_id,
        session_id="session-0001",
        rls_scope_hash=east.rls_scope_hash,
        pipeline_json={},
    )
    await board.save(entry)
    loaded = await board.load(tenant_id="default", session_id="session-0001")
    assert loaded is not None and loaded.trace_id == "trace-bb-0001"
    assert await board.load(tenant_id="other", session_id="session-0001") is None
    await board.clear(tenant_id="default", session_id="session-0001")
    assert await board.load(tenant_id="default", session_id="session-0001") is None


def test_blackboard_isolation() -> None:
    asyncio.run(_blackboard_isolation())


def test_cancel_registry_registers_and_cancels() -> None:
    registry = CancelRegistry()
    token, event = registry.register(tenant_id="default", trace_id="trace-cancel-1")
    assert not event.is_set()
    assert registry.cancel(tenant_id="default", trace_id="trace-cancel-1")
    assert event.is_set()
    assert registry.cancel(tenant_id="default", trace_id="trace-missing") is False
    registry.unregister(tenant_id="default", trace_id="trace-cancel-1", token=token)
    assert registry.cancel(tenant_id="default", trace_id="trace-cancel-1") is False


def test_cancel_registry_duplicate_trace_uses_independent_tokens() -> None:
    registry = CancelRegistry()
    token_a, event_a = registry.register(tenant_id="default", trace_id="trace-dup-0001")
    token_b, event_b = registry.register(tenant_id="default", trace_id="trace-dup-0001")
    assert token_a != token_b
    registry.unregister(tenant_id="default", trace_id="trace-dup-0001", token=token_a)
    # 先结束者注销不得切断仍在运行的同类 trace
    assert registry.cancel(tenant_id="default", trace_id="trace-dup-0001") is True
    assert event_b.is_set()
    registry.unregister(tenant_id="default", trace_id="trace-dup-0001", token=token_b)
    assert registry.is_running(tenant_id="default", trace_id="trace-dup-0001") is False


class _FlakyRedis:
    """最小 Redis eval 替身：可切换故障，精确复刻 INCR/DECR 脚本语义。"""

    def __init__(self) -> None:
        self.down = False
        self.counts: dict[str, int] = {}

    async def eval(self, script: str, _numkeys: int, key: str, *args: object) -> int:
        if self.down:
            raise RedisError("connection refused")
        if "INCR" in script:
            limit = int(args[0])
            count = self.counts.get(key, 0) + 1
            if count > limit:
                return 0
            self.counts[key] = count
            return 1
        count = self.counts.get(key, 0) - 1
        if count <= 0:
            self.counts.pop(key, None)
        else:
            self.counts[key] = count
        return count


def test_redis_slot_ledger_release_always_returns_to_granting_backend() -> None:
    """P0：Redis 瞬断恢复后，Redis 授予的槽必须释放回 Redis，不得永久锁死 429。"""
    fake = _FlakyRedis()
    ledger = RedisSlotLedger(fake, ttl_seconds=60)  # type: ignore[arg-type]

    async def scenario() -> None:
        fake.down = True
        degraded_lease = await ledger.acquire(tenant_id="default", user_id="u1", limit=2)
        assert ledger.degraded is True
        await degraded_lease.release()  # 释放回 fallback

        fake.down = False
        lease = await ledger.acquire(tenant_id="default", user_id="u1", limit=2)
        assert fake.counts  # Redis 已授予并计数
        assert ledger.degraded is False
        await lease.release()
        assert fake.counts == {}  # 不得残留在 Redis

        # 恢复后仍可继续正常 acquire（无残留计数）
        l1 = await ledger.acquire(tenant_id="default", user_id="u1", limit=2)
        l2 = await ledger.acquire(tenant_id="default", user_id="u1", limit=2)
        with pytest.raises(SlotExceededError):
            await ledger.acquire(tenant_id="default", user_id="u1", limit=2)
        await l1.release()
        await l2.release()
        assert fake.counts == {}

    asyncio.run(scenario())


def test_execution_store_abort_is_idempotent() -> None:
    async def scenario() -> None:
        store = InMemoryExecutionStore()
        created = await store.start(
            ExecutionStart(
                trace_id="trace-abort-1",
                tenant_id="default",
                session_id="session-0001",
                user_id="u_sales_east",
                active_domain_id="sales",
                rls_scope_hash="a" * 64,
                sensitivity_clearance=2,
                raw_user_query="q",
            )
        )
        await store.abort("trace-abort-1", tenant_id="default", created_at=created)
        await store.abort("trace-abort-1", tenant_id="default", created_at=created)
        status = await store.get_status("trace-abort-1", tenant_id="default")
        assert status is not None and status.fsm_final_state == "CANCELLED"

    asyncio.run(scenario())
