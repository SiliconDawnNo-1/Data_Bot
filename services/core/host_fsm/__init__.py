"""Host FSM 与运行时基础设施（状态机 / Blackboard / 并发槽 / 执行账本 / 事件）。"""

from .blackboard import (
    BlackboardEntry,
    InMemoryThreadBlackboard,
    RedisThreadBlackboard,
    ThreadBlackboard,
)
from .cancel_registry import CancelRegistry
from .events import EventPublisher, NullEventPublisher, RedisStreamPublisher
from .slot_ledger import (
    InMemorySlotLedger,
    RedisSlotLedger,
    SlotExceededError,
    SlotLease,
    SlotLedger,
)
from .states import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    FsmTransitionError,
    GateDecisionState,
    HostFsmState,
    assert_transition,
    final_state_for_gate,
    final_state_for_receipt,
    is_terminal,
    requires_step4,
)
from .store import (
    ExecutionFinish,
    ExecutionStart,
    ExecutionStatusRow,
    ExecutionStore,
    InMemoryExecutionStore,
    PgExecutionStore,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "TERMINAL_STATES",
    "BlackboardEntry",
    "CancelRegistry",
    "EventPublisher",
    "ExecutionFinish",
    "ExecutionStart",
    "ExecutionStatusRow",
    "ExecutionStore",
    "FsmTransitionError",
    "GateDecisionState",
    "HostFsmState",
    "InMemoryExecutionStore",
    "InMemorySlotLedger",
    "InMemoryThreadBlackboard",
    "NullEventPublisher",
    "PgExecutionStore",
    "RedisSlotLedger",
    "RedisStreamPublisher",
    "RedisThreadBlackboard",
    "SlotExceededError",
    "SlotLedger",
    "SlotLease",
    "ThreadBlackboard",
    "assert_transition",
    "final_state_for_gate",
    "final_state_for_receipt",
    "is_terminal",
    "requires_step4",
]
