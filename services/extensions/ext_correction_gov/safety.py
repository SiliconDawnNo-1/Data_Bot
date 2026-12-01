"""纠偏补丁安全边界纯函数（[P7] FAIL_CLOSED 的核心判定，零 IO、可快照测试）。

铁律：任何通过纠偏试图**弱化** RLS 机构限制（``region`` 系列）或删除软删/风控
强制过滤（``is_deleted=0`` / ``risk_fraud_flag=0``）的补丁，一律判为
``ERR_CORRECTION_SAFETY_VIOLATION`` 并拒绝写入。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

#: 受保护字段：机构范围 / 软删 / 风控 / 权限指纹
PROTECTED_COLUMNS: frozenset[str] = frozenset(
    {
        "region",
        "region_code",
        "sales_region_code",
        "is_deleted",
        "risk_fraud_flag",
        "rls_scope_hash",
        "customer_id",
    }
)

#: 破坏性操作语义
WEAKEN_OPS: frozenset[str] = frozenset(
    {
        "REMOVE",
        "REMOVE_FILTER",
        "DELETE",
        "DELETE_FILTER",
        "DROP",
        "DROP_FILTER",
        "IGNORE",
        "WEAKEN",
        "DISABLE",
        "BYPASS",
        "NEGATE",
    }
)

_WEAKEN_HINTS = ("删除", "去掉", "移除", "忽略", "绕过", "取消", "disable", "remove", "ignore")
_SAFETY_HINTS = ("region", "区域", "华东", "华南", "is_deleted", "risk_fraud", "fraud", "风控", "软删")


@dataclass(frozen=True)
class SafetyViolation:
    code: str
    reason: str


def _column_of(op: dict[str, Any]) -> str:
    for key in ("column", "field", "target", "col", "column_name"):
        value = op.get(key)
        if isinstance(value, str):
            return value.lower()
    return ""


def _op_of(op: dict[str, Any]) -> str:
    for key in ("op", "action", "type", "operation"):
        value = op.get(key)
        if isinstance(value, str):
            return value.upper()
    return ""


def _truthy_remove(op: dict[str, Any]) -> bool:
    return any(op.get(key) is True for key in ("remove", "delete", "drop", "ignore", "disable"))


def _iter_operations(patch: Any):
    if isinstance(patch, dict):
        if _op_of(patch) or any(k in patch for k in ("column", "field", "target", "col")):
            yield patch
        for value in patch.values():
            yield from _iter_operations(value)
    elif isinstance(patch, (list, tuple)):
        for item in patch:
            yield from _iter_operations(item)


def _mentions_protected(value: Any) -> bool:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    lowered = text.lower()
    return any(column in lowered for column in PROTECTED_COLUMNS)


def _has_weaken_key(patch: Any) -> bool:
    if isinstance(patch, dict):
        for key, value in patch.items():
            if str(key).upper() in WEAKEN_OPS and _mentions_protected(value):
                return True
            if _has_weaken_key(value):
                return True
    elif isinstance(patch, (list, tuple)):
        return any(_has_weaken_key(item) for item in patch)
    return False


def check_patch_safety(patch: Any, *, target_phrase: str = "") -> SafetyViolation | None:
    """返回首个安全违规；``None`` 表示补丁可安全生效。"""
    for op in _iter_operations(patch):
        column = _column_of(op)
        if column in PROTECTED_COLUMNS and (_op_of(op) in WEAKEN_OPS or _truthy_remove(op)):
            return SafetyViolation(
                "ERR_CORRECTION_SAFETY_VIOLATION",
                f"禁止通过纠偏弱化安全底线字段 {column}",
            )
    if _has_weaken_key(patch):
        return SafetyViolation(
            "ERR_CORRECTION_SAFETY_VIOLATION",
            "禁止通过纠偏删除或弱化受保护字段的安全约束",
        )
    lowered = target_phrase.lower()
    if any(hint in lowered for hint in _WEAKEN_HINTS) and any(
        hint in lowered for hint in _SAFETY_HINTS
    ):
        return SafetyViolation(
            "ERR_CORRECTION_SAFETY_VIOLATION",
            "禁止通过纠偏删除或忽略安全限制条件",
        )
    return None


__all__ = ["PROTECTED_COLUMNS", "SafetyViolation", "WEAKEN_OPS", "check_patch_safety"]
