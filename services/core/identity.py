"""计算期 IAM 重验：读取 ``sys_user_context`` 的**实时**安全上下文。

用于 [P6] 每日快照的计算期重验（转岗立刻切换 ``rls_scope_hash``，离职即挂起）。
与网关目录的短 TTL 缓存不同，本提供者**不缓存**，确保“次日转岗”当天即可见。
"""

from __future__ import annotations

import asyncpg
from contracts.security import UserSecurityContext

from .api.auth import build_security_context_from_row

_USER_SQL = """
SELECT user_id, tenant_id, primary_dept_id, primary_domain_id, secondary_domains,
       default_domain_override, sensitivity_clearance, rls_org_scope, rls_scope_hash, is_active
FROM data_agent_meta.sys_user_context
WHERE tenant_id = $1 AND user_id = $2
"""


class PgSecurityContextProvider:
    """PostgreSQL ``sys_user_context`` 实时安全上下文提供者（零缓存）。"""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def load_current(
        self, *, tenant_id: str, user_id: str
    ) -> UserSecurityContext | None:
        row = await self._pool.fetchrow(_USER_SQL, tenant_id, user_id)
        if row is None or not row["is_active"]:
            return None
        return build_security_context_from_row(row)


class InMemorySecurityContextProvider:
    """纯内存实现（L1 单测 / 无库环境）。"""

    def __init__(self, users: dict[str, UserSecurityContext] | None = None) -> None:
        self._users = dict(users or {})

    def set(self, user: UserSecurityContext) -> None:
        self._users[user.user_id] = user

    def remove(self, user_id: str) -> None:
        self._users.pop(user_id, None)

    async def load_current(
        self, *, tenant_id: str, user_id: str
    ) -> UserSecurityContext | None:
        user = self._users.get(user_id)
        return user if user is not None and user.tenant_id == tenant_id else None


__all__ = ["InMemorySecurityContextProvider", "PgSecurityContextProvider"]
