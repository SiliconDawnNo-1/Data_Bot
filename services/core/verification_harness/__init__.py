"""C4 验证与静态栅栏（Gate 1 DSL 校验 / Gate 2 AST 校验）。"""

from .gate1 import GateFailure, gate1_check
from .gate2 import Gate2Expectations, GateReport, GateViolation, verify_compiled_sql
from .privacy import PrivacyDecision, PrivacyGroup, evaluate_privacy_groups, min_k_for

__all__ = [
    "Gate2Expectations",
    "GateFailure",
    "GateReport",
    "GateViolation",
    "PrivacyDecision",
    "PrivacyGroup",
    "evaluate_privacy_groups",
    "gate1_check",
    "min_k_for",
    "verify_compiled_sql",
]
