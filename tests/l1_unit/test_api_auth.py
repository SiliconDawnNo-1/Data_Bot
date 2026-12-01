"""L1：零信任鉴权（Token → 服务端上下文），无需 DB。"""

from __future__ import annotations

import asyncio

import pytest
from contracts.security import RlsOrgScope, UserSecurityContext
from services.core.api.auth import (
    Authenticator,
    AuthError,
    DevPrefixTokenVerifier,
    InMemoryUserDirectory,
)

from tests.support import scoped_user

pytestmark = pytest.mark.l1


class _IgnoringTenantDirectory:
    """故意不按租户过滤，用于验证 Authenticator 自身的租户一致性校验。"""

    def __init__(self, user: UserSecurityContext) -> None:
        self._user = user

    async def load(self, *, tenant_id: str, user_id: str) -> UserSecurityContext | None:
        return self._user if user_id == self._user.user_id else None


def _auth(directory=None) -> Authenticator:
    return Authenticator(
        verifier=DevPrefixTokenVerifier(),
        directory=directory or InMemoryUserDirectory({"u_sales_east": scoped_user()}),
    )


def _headers(**overrides):
    values = {
        "authorization": "Bearer dev:u_sales_east",
        "tenant_header": "default",
        "request_id": "trace-auth-0001",
        "idempotency_key": "idem-0001",
    }
    values.update(overrides)
    return values


def _run(coro):
    return asyncio.run(coro)


def test_valid_token_resolves_server_side_context() -> None:
    result = _run(_auth().authenticate(**_headers()))
    assert result.security.user_id == "u_sales_east"
    assert result.security.rls_scope_hash
    assert result.trace_id == "trace-auth-0001"
    assert result.idempotency_key == "idem-0001"


def test_missing_or_invalid_token_is_401() -> None:
    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(authorization=None)))
    assert exc.value.code == "ERR_UNAUTHENTICATED" and exc.value.http_status == 401

    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(authorization="Bearer wrong-token")))
    assert exc.value.code == "ERR_INVALID_TOKEN" and exc.value.http_status == 401


def test_missing_request_id_is_400_and_malformed_is_400() -> None:
    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(request_id=None)))
    assert exc.value.code == "ERR_MISSING_REQUEST_ID" and exc.value.http_status == 400

    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(request_id="bad id!")))
    assert exc.value.code == "ERR_INVALID_REQUEST_ID" and exc.value.http_status == 400


def test_write_path_requires_idempotency_key() -> None:
    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(idempotency_key=None), require_idempotency=True))
    assert exc.value.code == "ERR_MISSING_IDEMPOTENCY_KEY" and exc.value.http_status == 400


def test_missing_tenant_header_is_400() -> None:
    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(tenant_header=None)))
    assert exc.value.code == "ERR_MISSING_TENANT_HEADER" and exc.value.http_status == 400


def test_unknown_or_inactive_user_is_401() -> None:
    with pytest.raises(AuthError) as exc:
        _run(_auth().authenticate(**_headers(authorization="Bearer dev:u_nobody")))
    assert exc.value.code == "ERR_USER_NOT_RESOLVED" and exc.value.http_status == 401


def test_tenant_mismatch_is_403_even_if_directory_ignores_tenant() -> None:
    directory = _IgnoringTenantDirectory(scoped_user())
    with pytest.raises(AuthError) as exc:
        _run(_auth(directory).authenticate(**_headers(tenant_header="other-tenant")))
    assert exc.value.code == "ERR_TENANT_MISMATCH" and exc.value.http_status == 403


def test_directory_returns_none_for_other_tenant() -> None:
    directory = InMemoryUserDirectory({"u_sales_east": scoped_user()})
    with pytest.raises(AuthError) as exc:
        _run(_auth(directory).authenticate(**_headers(tenant_header="other-tenant")))
    assert exc.value.code == "ERR_USER_NOT_RESOLVED"


def test_security_context_hash_is_server_recomputed() -> None:
    # 客户端无法自填 rls_scope_hash；构造一个与 scope 不一致的上下文必须被拒。
    scope = RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",))
    with pytest.raises(ValueError):
        UserSecurityContext(
            tenant_id="default",
            user_id="u_sales_east",
            primary_dept_id="dept_sales_east",
            primary_domain_id="sales",
            secondary_domains=(),
            default_domain_override=None,
            sensitivity_clearance=2,
            rls_org_scope=scope,
            rls_scope_hash="0" * 64,
        )


def test_idempotency_key_format_is_validated() -> None:
    with pytest.raises(AuthError) as exc:
        _run(
            _auth().authenticate(
                **_headers(idempotency_key="bad key!"), require_idempotency=True
            )
        )
    assert exc.value.code == "ERR_INVALID_IDEMPOTENCY_KEY" and exc.value.http_status == 400


def test_dev_token_verifier_is_forbidden_outside_local_profiles() -> None:
    from services.runtime import select_token_verifier

    assert isinstance(select_token_verifier(profile="local_lite"), DevPrefixTokenVerifier)
    assert isinstance(select_token_verifier(profile="local_doris"), DevPrefixTokenVerifier)
    with pytest.raises(RuntimeError):
        select_token_verifier(profile="prod_doris_first")

    class _IamVerifier:
        async def identify(self, token: str) -> str | None:
            return None

    custom = _IamVerifier()
    assert select_token_verifier(profile="prod_doris_first", override=custom) is custom
