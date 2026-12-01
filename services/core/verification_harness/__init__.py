"""C4 验证与静态栅栏（Gate 1 DSL / Gate 2 AST / Gate 3 语义 / Gate 4 统计基线）。"""

from .gate1 import GateFailure, gate1_check
from .gate2 import Gate2Expectations, GateReport, GateViolation, verify_compiled_sql
from .gate3 import verify_semantics
from .gate4 import Gate4Summary, SanityBaseline, evaluate_gate4
from .privacy import PrivacyDecision, PrivacyGroup, evaluate_privacy_groups, min_k_for

__all__ = [
    "Gate2Expectations",
    "Gate4Summary",
    "GateFailure",
    "GateReport",
    "GateViolation",
    "PrivacyDecision",
    "PrivacyGroup",
    "SanityBaseline",
    "evaluate_gate4",
    "evaluate_privacy_groups",
    "gate1_check",
    "min_k_for",
    "verify_compiled_sql",
    "verify_semantics",
]
