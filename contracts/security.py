"""不可篡改安全上下文与三键合一（复合键）指纹。

真源：``config/guardrails.yaml`` → ``security_keys``；契约：DSL v3 ``UserSecurityContext``。

架构不变量（见 CLAUDE.md / 总蓝图 §一）::

    rls_scope_hash  = sha256(canonical_json_sorted_keys_and_arrays(rls_org_scope))
    safe_result_key = sha256(tenant_id ‖ canonical_dsl_hash ‖ rls_scope_hash ‖
                             clearance ‖ metric_spec_hash ‖ data_watermark ‖ engine_id)
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DomainId = Literal[
    "sales",
    "monetization",
    "finance",
    "supply_chain",
    "growth",
    "risk_control",
    "ops",
    "executive_cross_domain",
]

_SHA256_PATTERN = r"^[0-9a-f]{64}$"

#: safe_result_key 各分量的固定顺序（与 guardrails.yaml 的声明顺序保持一致）
SAFE_KEY_COMPONENT_ORDER: tuple[str, ...] = (
    "tenant_id",
    "canonical_dsl_hash",
    "rls_scope_hash",
    "sensitivity_clearance",
    "metric_spec_hash",
    "data_watermark",
    "engine_id",
)

_COMPONENT_SEPARATOR = "\x1f"


def _canon(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _canon(obj[k]) for k in sorted(obj)}
    if isinstance(obj, (list, tuple)):
        items = [_canon(item) for item in obj]
        if all(not isinstance(item, (dict, list)) for item in items):
            return sorted(items, key=lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True))
        return items
    return obj


def canonical_json(value: Any) -> str:
    """确定性 JSON 序列化：对象键升序，标量数组按规范字符串升序。

    该函数是 ``rls_scope_hash`` 的唯一定义，全系统（缓存 / SingleFlight / 记忆 / 卡片 / 快照）
    必须复用，严禁各自实现（DRY）。
    """
    return json.dumps(_canon(value), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def canonical_json_ordered(value: Any) -> str:
    """确定性 JSON 序列化：对象键升序，但**数组顺序保持原样**。

    用于 ``canonical_dsl_hash`` 与结果指纹：DSL 中 ``metric_candidate_refs`` /
    ``group_by_dim_refs`` 的顺序决定 SQL 的 ``value_N`` 与列顺序，若像
    :func:`canonical_json` 那样排序数组，会让"指标 A,B"与"指标 B,A"共享缓存键却
    返回错列结果。
    """

    def _ordered(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: _ordered(obj[k]) for k in sorted(obj)}
        if isinstance(obj, (list, tuple)):
            return [_ordered(item) for item in obj]
        return obj

    return json.dumps(_ordered(value), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _sha256_hex(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class RlsOrgScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scope_mode: Literal["ALL", "SCOPED"]
    region_codes: tuple[str, ...] = ()
    team_ids: tuple[str, ...] = ()
    org_unit_ids: tuple[str, ...] = ()
    merchant_ids: tuple[str, ...] = ()
    legal_entity_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check_scope_consistency(self) -> RlsOrgScope:
        any_restriction = any(
            (
                self.region_codes,
                self.team_ids,
                self.org_unit_ids,
                self.merchant_ids,
                self.legal_entity_ids,
            )
        )
        if self.scope_mode == "ALL" and any_restriction:
            raise ValueError("scope_mode=ALL 时不得携带任何机构范围限制")
        return self

    def to_scope_payload(self) -> dict[str, Any]:
        """仅包含非空限制项，避免空数组影响哈希。"""
        payload: dict[str, Any] = {"scope_mode": self.scope_mode}
        for field in ("region_codes", "team_ids", "org_unit_ids", "merchant_ids", "legal_entity_ids"):
            values = getattr(self, field)
            if values:
                payload[field] = list(values)
        return payload


class UserSecurityContext(BaseModel):
    """由网关验签并查询 ``sys_user_context`` 后组装的不可篡改上下文。

    严禁信任客户端透传的任何身份或权限字段（见 ADR-0003 §10.1）。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    primary_dept_id: str = Field(min_length=1)
    primary_domain_id: DomainId
    secondary_domains: tuple[DomainId, ...] = ()
    default_domain_override: DomainId | None = None
    sensitivity_clearance: int = Field(ge=1, le=4)
    rls_org_scope: RlsOrgScope
    rls_scope_hash: str = Field(pattern=_SHA256_PATTERN)

    @classmethod
    def build(
        cls,
        *,
        tenant_id: str,
        user_id: str,
        primary_dept_id: str,
        primary_domain_id: DomainId,
        sensitivity_clearance: int,
        rls_org_scope: RlsOrgScope,
        secondary_domains: tuple[DomainId, ...] = (),
        default_domain_override: DomainId | None = None,
    ) -> UserSecurityContext:
        """唯一合法构造路径：哈希由服务端计算，调用方无法自填。"""
        return cls(
            tenant_id=tenant_id,
            user_id=user_id,
            primary_dept_id=primary_dept_id,
            primary_domain_id=primary_domain_id,
            secondary_domains=secondary_domains,
            default_domain_override=default_domain_override,
            sensitivity_clearance=sensitivity_clearance,
            rls_org_scope=rls_org_scope,
            rls_scope_hash=compute_rls_scope_hash(rls_org_scope),
        )

    @model_validator(mode="after")
    def _hash_matches_scope(self) -> UserSecurityContext:
        expected = compute_rls_scope_hash(self.rls_org_scope)
        if self.rls_scope_hash != expected:
            raise ValueError("rls_scope_hash 与服务端计算的 rls_org_scope 哈希不一致")
        return self

    def can_inherit_from(self, previous: UserSecurityContext) -> bool:
        """Blackboard 上下文继承的唯一判定入口（RT-03 / RT-15 依赖此方法）。"""
        return (
            previous.user_id == self.user_id
            and previous.rls_scope_hash == self.rls_scope_hash
            and previous.tenant_id == self.tenant_id
        )


def compute_rls_scope_hash(scope: RlsOrgScope) -> str:
    return _sha256_hex(canonical_json(scope.to_scope_payload()))


def compute_safe_result_key(
    *,
    tenant_id: str,
    canonical_dsl_hash: str,
    rls_scope_hash: str,
    sensitivity_clearance: int,
    metric_spec_hash: str,
    data_watermark: str,
    engine_id: str,
) -> str:
    """三键合一安全复合键：缓存 / SingleFlight / 预热 / 卡片 / 快照共用。"""
    parts = {
        "tenant_id": tenant_id,
        "canonical_dsl_hash": canonical_dsl_hash,
        "rls_scope_hash": rls_scope_hash,
        "sensitivity_clearance": sensitivity_clearance,
        "metric_spec_hash": metric_spec_hash,
        "data_watermark": data_watermark,
        "engine_id": engine_id,
    }
    return _sha256_hex(_COMPONENT_SEPARATOR.join(str(parts[k]) for k in SAFE_KEY_COMPONENT_ORDER))


__all__ = [
    "SAFE_KEY_COMPONENT_ORDER",
    "DomainId",
    "RlsOrgScope",
    "UserSecurityContext",
    "canonical_json",
    "canonical_json_ordered",
    "compute_rls_scope_hash",
    "compute_safe_result_key",
]
