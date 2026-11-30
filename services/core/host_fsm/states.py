"""Host FSM 状态机（纯逻辑，无 IO）。

状态集合严格对齐控制面 ``harness_query_execution.fsm_final_state`` 的 CHECK 约束
（``schemas/sql_ddl/01_data_agent_control_plane_ddl.sql``）：

- ``RUNNING`` 为唯一运行态；
- 终态包括三级交付态、澄清态、异步引导态、弃权工单态与失败/超时/取消；
- 终态不可再转移（幂等收口），重复 finish 只做校验不做副作用。

Red line：``fsm_final_state`` 非 ``RUNNING/FAILED/TIMEOUT/CANCELLED`` 时
``step4_disambiguation_state`` 必须非空（DDL CHECK），因此澄清/交付态必须携带 gate 决策。
"""

from __future__ import annotations

from typing import Literal

from contracts.intent_dsl_v3 import GateDecision

HostFsmState = Literal[
    "RUNNING",
    "DELIVERED_CERTIFIED",
    "DELIVERED_EXPLORATORY",
    "DELIVERED_PARTIAL",
    "CLARIFYING",
    "L3_ASYNC_OFFERED",
    "SAFE_ABSTENTION_TICKET",
    "FAILED",
    "TIMEOUT",
    "CANCELLED",
]

#: 步骤 4 门控决策唯一真源（复用 DSL v3 契约，禁止本地另定义）。
GateDecisionState = GateDecision

GATE_DECISIONS: frozenset[str] = frozenset(
    {
        "AUTO_LOCKED",
        "REQUIRE_USER_CLARIFICATION",
        "GUIDED_SKILL_HANDOFF",
        "OUT_OF_SCOPE_GUIDED",
        "HARD_REJECT_GRAIN_MISMATCH",
        "HARD_REJECT_PERMISSION",
    }
)

TERMINAL_STATES: frozenset[HostFsmState] = frozenset(
    {
        "DELIVERED_CERTIFIED",
        "DELIVERED_EXPLORATORY",
        "DELIVERED_PARTIAL",
        "CLARIFYING",
        "L3_ASYNC_OFFERED",
        "SAFE_ABSTENTION_TICKET",
        "FAILED",
        "TIMEOUT",
        "CANCELLED",
    }
)

#: RUNNING 可以进入任意终态；终态集合为空表示不可再转移。
ALLOWED_TRANSITIONS: dict[HostFsmState, frozenset[HostFsmState]] = {
    "RUNNING": TERMINAL_STATES,
    **{state: frozenset() for state in TERMINAL_STATES},
}

#: DDL CHECK 要求这些终态必须写 step4_disambiguation_state。
STATES_REQUIRING_STEP4: frozenset[HostFsmState] = frozenset(
    {
        "DELIVERED_CERTIFIED",
        "DELIVERED_EXPLORATORY",
        "DELIVERED_PARTIAL",
        "CLARIFYING",
        "L3_ASYNC_OFFERED",
        "SAFE_ABSTENTION_TICKET",
    }
)


class FsmTransitionError(ValueError):
    """非法状态转移（例如终态再次转移，或缺少 step4 决策）。"""


def is_terminal(state: HostFsmState) -> bool:
    return state in TERMINAL_STATES


def assert_transition(current: HostFsmState, target: HostFsmState) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise FsmTransitionError(f"非法 FSM 转移: {current} -> {target}")


def requires_step4(state: HostFsmState) -> bool:
    return state in STATES_REQUIRING_STEP4


def final_state_for_gate(gate_decision: GateDecisionState) -> HostFsmState:
    """非 AUTO_LOCKED 门控的唯一终态映射（澄清 ≠ 失败）。"""
    if gate_decision == "AUTO_LOCKED":
        raise ValueError("AUTO_LOCKED 不是终态，必须继续编译执行")
    if gate_decision in ("REQUIRE_USER_CLARIFICATION", "GUIDED_SKILL_HANDOFF"):
        return "CLARIFYING"
    if gate_decision == "OUT_OF_SCOPE_GUIDED":
        return "SAFE_ABSTENTION_TICKET"
    return "FAILED"


def final_state_for_receipt(
    *,
    status: Literal["DELIVERED", "TIMEOUT", "CANCELLED", "L3_ASYNC_OFFERED"],
    certification_level: Literal["CERTIFIED", "EXPLORATORY", "PARTIAL_NOT_READY"],
) -> HostFsmState:
    """执行凭证到 FSM 终态的确定性映射（凭证是唯一事实来源）。"""
    if status == "TIMEOUT":
        return "TIMEOUT"
    if status == "CANCELLED":
        return "CANCELLED"
    if status == "L3_ASYNC_OFFERED":
        return "L3_ASYNC_OFFERED"
    if certification_level == "PARTIAL_NOT_READY":
        return "DELIVERED_PARTIAL"
    if certification_level == "EXPLORATORY":
        return "DELIVERED_EXPLORATORY"
    return "DELIVERED_CERTIFIED"


__all__ = [
    "ALLOWED_TRANSITIONS",
    "GateDecisionState",
    "HostFsmState",
    "FsmTransitionError",
    "STATES_REQUIRING_STEP4",
    "TERMINAL_STATES",
    "assert_transition",
    "final_state_for_gate",
    "final_state_for_receipt",
    "is_terminal",
    "requires_step4",
]
