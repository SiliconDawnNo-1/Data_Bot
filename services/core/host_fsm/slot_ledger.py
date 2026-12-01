"""用户并发槽账本（Redis Lua 原子扣减，单用户 ``user_max_concurrent_slots=2``）。

语义（guardrails ``loop_and_budget_caps.user_max_concurrent_slots``）：

- 每个用户最多 2 个在途问数；超限返回 ``ERR_USER_CONCURRENCY_EXCEEDED``（HTTP 429，可重试）；
- 槽位必须在 ``finally`` 中释放，释放幂等（重复释放只减到 0 为止）；
- Redis 故障时降级为进程内计数（本机单进程语义等价），并通过 ``degraded`` 暴露。
"""

from __future__ import annotations

from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

_SLOT_PREFIX = "databot:slots"
# KEYS[1]=槽键 ARGV[1]=上限 ARGV[2]=TTL 毫秒；返回 1 成功 / 0 超限
_ACQUIRE_LUA = """
local n = redis.call('INCR', KEYS[1])
redis.call('PEXPIRE', KEYS[1], ARGV[2])
if n > tonumber(ARGV[1]) then
  redis.call('DECR', KEYS[1])
  return 0
end
return 1
"""

_RELEASE_LUA = """
local n = redis.call('DECR', KEYS[1])
if n <= 0 then redis.call('DEL', KEYS[1]) end
return n
"""


class SlotExceededError(RuntimeError):
    code = "ERR_USER_CONCURRENCY_EXCEEDED"

    def __init__(self, *, user_id: str, limit: int) -> None:
        super().__init__(f"用户 {user_id} 在途查询已达上限 {limit}")
        self.user_id = user_id
        self.limit = limit


class SlotLease:
    """一次问数持有的槽位租约（幂等释放）。"""

    def __init__(self, ledger: SlotLedger, *, tenant_id: str, user_id: str) -> None:
        self._ledger = ledger
        self.tenant_id = tenant_id
        self.user_id = user_id
        self._released = False

    async def release(self) -> None:
        if self._released:
            return
        self._released = True
        await self._ledger._release(tenant_id=self.tenant_id, user_id=self.user_id)


class SlotLedger(Protocol):
    degraded: bool

    async def acquire(self, *, tenant_id: str, user_id: str, limit: int) -> SlotLease: ...

    async def _release(self, *, tenant_id: str, user_id: str) -> None: ...


def _key(tenant_id: str, user_id: str) -> str:
    return f"{_SLOT_PREFIX}:{tenant_id}:{user_id}"


class InMemorySlotLedger:
    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self.degraded = False

    async def acquire(self, *, tenant_id: str, user_id: str, limit: int) -> SlotLease:
        key = _key(tenant_id, user_id)
        count = self._counts.get(key, 0)
        if count >= limit:
            raise SlotExceededError(user_id=user_id, limit=limit)
        self._counts[key] = count + 1
        return SlotLease(self, tenant_id=tenant_id, user_id=user_id)

    async def _release(self, *, tenant_id: str, user_id: str) -> None:
        key = _key(tenant_id, user_id)
        count = self._counts.get(key, 0) - 1
        if count <= 0:
            self._counts.pop(key, None)
        else:
            self._counts[key] = count


class RedisSlotLedger:
    def __init__(self, redis: Redis, *, ttl_seconds: int = 900) -> None:
        self._redis = redis
        self._ttl_ms = ttl_seconds * 1000
        self._fallback = InMemorySlotLedger()
        self.degraded = False

    async def acquire(self, *, tenant_id: str, user_id: str, limit: int) -> SlotLease:
        try:
            granted = await self._redis.eval(
                _ACQUIRE_LUA, 1, _key(tenant_id, user_id), limit, self._ttl_ms
            )
            self.degraded = False
        except (RedisError, OSError):
            self.degraded = True
            return await self._fallback.acquire(tenant_id=tenant_id, user_id=user_id, limit=limit)
        if int(granted) != 1:
            raise SlotExceededError(user_id=user_id, limit=limit)
        return SlotLease(self, tenant_id=tenant_id, user_id=user_id)

    async def _release(self, *, tenant_id: str, user_id: str) -> None:
        # 租约绑定授予它的后端：Redis 授予的槽必须释放回 Redis（TTL 兜底），
        # 绝不能因瞬时降级标志而永远改走内存计数（否则恢复后计数只增不减 → 永久 429）。
        try:
            await self._redis.eval(_RELEASE_LUA, 1, _key(tenant_id, user_id))
        except (RedisError, OSError):
            self.degraded = True


__all__ = [
    "InMemorySlotLedger",
    "RedisSlotLedger",
    "SlotExceededError",
    "SlotLease",
    "SlotLedger",
]
