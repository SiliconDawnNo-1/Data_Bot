"""分级 k-匿名与 Top-1 支配规则（RT-14）纯函数。

执行网关在聚合结果页级调用：编译器负责把 ``COUNT(DISTINCT entity) >= k`` 下推到 SQL；
本模块负责对返回的分组单元做 **支配规则抑制**（Top-1 占比 > 80%）。
"""

from __future__ import annotations

from dataclasses import dataclass

from services.core.config import guardrails


@dataclass(frozen=True)
class PrivacyGroup:
    group_key: str
    entity_values: tuple[float, ...]


@dataclass(frozen=True)
class PrivacyDecision:
    group_key: str
    allowed: bool
    reason: str | None
    entity_count: int
    top1_ratio: float


def min_k_for(privacy_class: str) -> int:
    privacy = guardrails().privacy_and_authz
    return (
        privacy.high_sensitivity_min_k_anonymity
        if privacy_class in ("L3", "L4")
        else privacy.default_min_k_anonymity
    )


def evaluate_privacy_groups(
    groups: list[PrivacyGroup],
    *,
    privacy_class: str,
    dominance_max_ratio: float | None = None,
) -> tuple[PrivacyDecision, ...]:
    """对每个分组执行 k-匿名与支配规则判定（纯确定性）。"""
    privacy = guardrails().privacy_and_authz
    threshold = dominance_max_ratio if dominance_max_ratio is not None else privacy.dominance_top1_max_ratio
    min_k = min_k_for(privacy_class)
    decisions: list[PrivacyDecision] = []
    for group in groups:
        count = len(group.entity_values)
        total = sum(group.entity_values)
        top1 = (max(group.entity_values) / total) if total > 0 and group.entity_values else 0.0
        reason: str | None = None
        if count < min_k:
            reason = f"K_ANONYMITY_VIOLATION(count={count} < k={min_k})"
        elif top1 > threshold:
            reason = f"DOMINANCE_RULE_VIOLATION(top1={top1:.4f} > {threshold})"
        decisions.append(
            PrivacyDecision(
                group_key=group.group_key,
                allowed=reason is None,
                reason=reason,
                entity_count=count,
                top1_ratio=round(top1, 6),
            )
        )
    return tuple(decisions)


__all__ = ["PrivacyDecision", "PrivacyGroup", "evaluate_privacy_groups", "min_k_for"]
