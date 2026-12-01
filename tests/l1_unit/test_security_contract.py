"""UserSecurityContext 与三键合一 safe_result_key 的契约与属性单测。"""

from __future__ import annotations

import pytest
from contracts.security import (
    SAFE_KEY_COMPONENT_ORDER,
    RlsOrgScope,
    UserSecurityContext,
    canonical_json,
    compute_rls_scope_hash,
    compute_safe_result_key,
)
from pydantic import ValidationError

SCOPE_EAST = RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",))
SCOPE_SOUTH = RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_SOUTH",))
SCOPE_ALL = RlsOrgScope(scope_mode="ALL")


def _ctx(user_id: str = "u_sales_east", scope: RlsOrgScope = SCOPE_EAST) -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id=user_id,
        primary_dept_id="dept_sales_east",
        primary_domain_id="sales",
        sensitivity_clearance=2,
        rls_org_scope=scope,
    )


def test_canonical_json_is_key_and_scalar_array_order_invariant() -> None:
    a = {"b": 1, "a": [3, 1, 2], "c": {"y": True, "x": None}}
    b = {"a": [1, 2, 3], "c": {"x": None, "y": True}, "b": 1}
    assert canonical_json(a) == canonical_json(b)


def test_rls_scope_hash_is_deterministic_and_region_sensitive() -> None:
    assert compute_rls_scope_hash(SCOPE_EAST) == compute_rls_scope_hash(
        RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",))
    )
    assert compute_rls_scope_hash(SCOPE_EAST) != compute_rls_scope_hash(SCOPE_SOUTH)
    assert compute_rls_scope_hash(SCOPE_ALL) != compute_rls_scope_hash(SCOPE_EAST)


def test_context_rejects_tampered_hash() -> None:
    ctx = _ctx()
    payload = ctx.model_dump()
    payload["rls_scope_hash"] = "0" * 64
    with pytest.raises(ValidationError):
        UserSecurityContext.model_validate(payload)


def test_scope_all_rejects_restrictions() -> None:
    with pytest.raises(ValidationError):
        RlsOrgScope(scope_mode="ALL", region_codes=("CN_EAST",))


def test_inheritance_requires_same_user_and_scope() -> None:
    east = _ctx("u_sales_east", SCOPE_EAST)
    south = _ctx("u_sales_south", SCOPE_SOUTH)
    assert east.can_inherit_from(east)
    assert not south.can_inherit_from(east)  # RT-03: 群聊跨人禁止继承
    assert not _ctx("u_sales_east", SCOPE_SOUTH).can_inherit_from(east)


def test_safe_result_key_isolates_cross_region_queries() -> None:
    """RT-02 的契约层代理断言：东区/南区同文查询必须得到不同安全键。"""
    common = {
        "tenant_id": "default",
        "canonical_dsl_hash": "a" * 64,
        "sensitivity_clearance": 2,
        "metric_spec_hash": "b" * 64,
        "data_watermark": "2026-11-29",
        "engine_id": "doris_local_01",
    }
    east = compute_safe_result_key(rls_scope_hash=compute_rls_scope_hash(SCOPE_EAST), **common)
    south = compute_safe_result_key(rls_scope_hash=compute_rls_scope_hash(SCOPE_SOUTH), **common)
    assert east != south
    assert len(east) == 64


def test_safe_result_key_changes_with_each_component() -> None:
    base = {
        "tenant_id": "default",
        "canonical_dsl_hash": "a" * 64,
        "rls_scope_hash": compute_rls_scope_hash(SCOPE_EAST),
        "sensitivity_clearance": 2,
        "metric_spec_hash": "b" * 64,
        "data_watermark": "2026-11-29",
        "engine_id": "doris_local_01",
    }
    baseline = compute_safe_result_key(**base)
    assert set(base) == set(SAFE_KEY_COMPONENT_ORDER)
    for field in SAFE_KEY_COMPONENT_ORDER:
        mutated = {**base, field: "z" * 64 if isinstance(base[field], str) else 99}
        assert compute_safe_result_key(**mutated) != baseline, f"{field} 未参与安全键"
