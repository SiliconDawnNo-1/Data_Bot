"""零信任 IAM 鉴权：Bearer Token → 服务端查询 ``sys_user_context`` → 不可篡改安全上下文。

铁律（ADR-0003 §10.1 / CLAUDE.md）：

- **绝不信任客户端透传的身份或权限字段**：请求体禁止出现 user/role/clearance，
  身份唯一来源是 Bearer Token 对应的 IAM 主体；
- ``X-Tenant-Id`` 必须存在且与数据库中该用户租户一致（防跨租户串读）；
- ``X-Request-Id`` 是 trace_id 的唯一来源（8~64 字符安全字符集）；
- 写接口必须携带 ``Idempotency-Key``（缺省直接 400，绝不由服务端代填）；
- ``rls_scope_hash`` 由服务端重算并与库中值比对，不一致即视为被篡改（401）。

Token 校验通过 ``TokenVerifier`` 协议注入：v1 本地开发用 ``dev:<user_id>`` 静态令牌，
生产替换为 IAM JWKS 验签实现，不改动本模块其余逻辑。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Protocol, cast

import asyncpg
from contracts.security import DomainId, RlsOrgScope, UserSecurityContext, compute_rls_scope_hash

from .errors import AuthError

_TRACE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,63}$")
_IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_TOKEN_PREFIX = "Bearer "


class TokenVerifier(Protocol):
    async def identify(self, token: str) -> str | None: ...


class DevPrefixTokenVerifier:
    """本地开发令牌：``Bearer dev:<user_id>``（仅 v1 本地栈，生产必须替换）。"""

    def __init__(self, prefix: str = "dev:") -> None:
        self._prefix = prefix

    async def identify(self, token: str) -> str | None:
        if not token.startswith(self._prefix):
            return None
        user_id = token[len(self._prefix) :].strip()
        return user_id or None


class UserDirectory(Protocol):
    async def load(self, *, tenant_id: str, user_id: str) -> UserSecurityContext | None: ...


class InMemoryUserDirectory:
    def __init__(self, users: dict[str, UserSecurityContext] | None = None) -> None:
        self._users = dict(users or {})

    def add(self, user: UserSecurityContext) -> None:
        self._users[user.user_id] = user

    async def load(self, *, tenant_id: str, user_id: str) -> UserSecurityContext | None:
        user = self._users.get(user_id)
        return user if user is not None and user.tenant_id == tenant_id else None


_USER_SQL = """
SELECT user_id, tenant_id, primary_dept_id, primary_domain_id, secondary_domains,
       default_domain_override, sensitivity_clearance, rls_org_scope, rls_scope_hash, is_active
FROM data_agent_meta.sys_user_context
WHERE tenant_id = $1 AND user_id = $2
"""


class PgUserDirectory:
    """控制面 ``sys_user_context`` 只读目录（进程内短 TTL 缓存，减少每请求往返）。"""

    def __init__(self, pool: asyncpg.Pool, *, ttl_seconds: float = 30.0) -> None:
        self._pool = pool
        self._ttl = ttl_seconds
        self._cache: dict[tuple[str, str], tuple[float, UserSecurityContext | None]] = {}

    async def load(self, *, tenant_id: str, user_id: str) -> UserSecurityContext | None:
        key = (tenant_id, user_id)
        cached = self._cache.get(key)
        now = time.monotonic()
        if cached is not None and now - cached[0] < self._ttl:
            return cached[1]
        row = await self._pool.fetchrow(_USER_SQL, tenant_id, user_id)
        user = self._row_to_context(row) if row is not None and row["is_active"] else None
        self._cache[key] = (now, user)
        return user

    @staticmethod
    def _row_to_context(row: asyncpg.Record) -> UserSecurityContext:
        return build_security_context_from_row(row)


def build_security_context_from_row(row: asyncpg.Record) -> UserSecurityContext:
    """``sys_user_context`` 行 → 不可篡改安全上下文（网关与计算期重验共用，DRY）。"""
    scope = RlsOrgScope.model_validate(_as_json(row["rls_org_scope"]))
    expected_hash = compute_rls_scope_hash(scope)
    if str(row["rls_scope_hash"]) != expected_hash:
        raise AuthError(
            "ERR_SECURITY_CONTEXT_TAMPERED",
            "服务端安全上下文哈希与机构范围不一致，拒绝建立会话",
            http_status=401,
        )
    secondary = _secondary_domains(_as_json(row["secondary_domains"]))
    override = row["default_domain_override"]
    return UserSecurityContext.build(
        tenant_id=str(row["tenant_id"]),
        user_id=str(row["user_id"]),
        primary_dept_id=str(row["primary_dept_id"]),
        primary_domain_id=cast(DomainId, str(row["primary_domain_id"])),
        secondary_domains=secondary,
        default_domain_override=cast(DomainId, str(override)) if override is not None else None,
        sensitivity_clearance=int(row["sensitivity_clearance"]),
        rls_org_scope=scope,
    )


def _secondary_domains(raw: object) -> tuple[DomainId, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(cast(DomainId, str(item)) for item in raw)


def _as_json(value: object) -> object:
    if isinstance(value, str):
        return json.loads(value)
    return value


@dataclass(frozen=True)
class AuthResult:
    security: UserSecurityContext
    trace_id: str
    idempotency_key: str | None
    tenant_id: str


class Authenticator:
    def __init__(
        self,
        *,
        verifier: TokenVerifier,
        directory: UserDirectory,
        default_tenant_id: str = "default",
    ) -> None:
        self._verifier = verifier
        self._directory = directory
        self._default_tenant = default_tenant_id

    async def authenticate(
        self,
        *,
        authorization: str | None,
        tenant_header: str | None,
        request_id: str | None,
        idempotency_key: str | None = None,
        require_idempotency: bool = False,
    ) -> AuthResult:
        if not authorization or not authorization.startswith(_TOKEN_PREFIX):
            raise AuthError("ERR_UNAUTHENTICATED", "缺少 Bearer 认证令牌", http_status=401)
        user_id = await self._verifier.identify(authorization[len(_TOKEN_PREFIX) :].strip())
        if user_id is None:
            raise AuthError("ERR_INVALID_TOKEN", "认证令牌无效或已过期", http_status=401)

        trace_id = (request_id or "").strip()
        if not trace_id:
            raise AuthError("ERR_MISSING_REQUEST_ID", "缺少 X-Request-Id 请求追踪头", http_status=400)
        if not _TRACE_PATTERN.match(trace_id):
            raise AuthError(
                "ERR_INVALID_REQUEST_ID",
                "X-Request-Id 必须为 8~64 位安全字符（字母/数字/._:-）",
                http_status=400,
            )

        idem = (idempotency_key or "").strip() or None
        if require_idempotency and idem is None:
            raise AuthError("ERR_MISSING_IDEMPOTENCY_KEY", "写接口必须携带 Idempotency-Key", http_status=400)
        if idem is not None and not _IDEMPOTENCY_PATTERN.match(idem):
            raise AuthError(
                "ERR_INVALID_IDEMPOTENCY_KEY",
                "Idempotency-Key 必须为 1~64 位安全字符（字母/数字/._:-）",
                http_status=400,
            )

        tenant = (tenant_header or "").strip()
        if not tenant:
            raise AuthError("ERR_MISSING_TENANT_HEADER", "缺少 X-Tenant-Id 租户头", http_status=400)

        security = await self._directory.load(tenant_id=tenant, user_id=user_id)
        if security is None:
            # 区分“租户不匹配”与“用户不存在”都会泄露账号存在性；统一 401 但给出稳定码。
            raise AuthError("ERR_USER_NOT_RESOLVED", "租户下不存在该用户或账号已停用", http_status=401)
        if security.tenant_id != tenant:
            raise AuthError("ERR_TENANT_MISMATCH", "令牌主体与租户头不一致", http_status=403)
        return AuthResult(
            security=security,
            trace_id=trace_id,
            idempotency_key=idem,
            tenant_id=tenant,
        )


__all__ = [
    "AuthResult",
    "Authenticator",
    "DevPrefixTokenVerifier",
    "InMemoryUserDirectory",
    "PgUserDirectory",
    "TokenVerifier",
    "UserDirectory",
]
