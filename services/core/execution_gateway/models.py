"""C5 执行网关公共模型（车道判定、执行产物、网关结果）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from contracts.receipt import ReceiptLane, VerifiableDataReceipt
from pydantic import BaseModel, ConfigDict

Lane = ReceiptLane
EngineKind = Literal["doris", "mysql", "clickhouse"]
ExecutionStatus = Literal["DELIVERED", "TIMEOUT", "CANCELLED"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QueryEstimate(_Model):
    """CBO 初始估算（内存基线 / Doris ``EXPLAIN`` 解析结果）。"""

    scan_rows: int | None = None
    scan_bytes_gb: float | None = None
    est_latency_sec: float | None = None
    source: Literal["EXPLAIN", "STATIC", "UNKNOWN"] = "UNKNOWN"


class LaneDecision(_Model):
    lane: Lane
    intercepted: bool = False
    reason: str
    guard_codes: tuple[str, ...] = ()
    offer_card: dict[str, Any] | None = None
    estimate: QueryEstimate = QueryEstimate()


class ExecGuardError(Exception):
    """执行前硬拒绝（OLTP 分析干扰、超阈值同步执行等），由 API 层映射为 400/403。"""

    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True)
class ExecutionOutcome:
    """物理执行结果（含取消耗时，供审计与红队断言）。"""

    rows: tuple[tuple[Any, ...], ...] = ()
    columns: tuple[str, ...] = ()
    engine_query_id: str | None = None
    status: ExecutionStatus = "DELIVERED"
    latency_ms: int = 0
    kill_ack_ms: int | None = None
    kill_ok: bool | None = None


@dataclass(frozen=True)
class GatewayResult:
    """网关对调用方的统一返回：凭证 + 只读结果集。"""

    receipt: VerifiableDataReceipt
    rows: tuple[tuple[Any, ...], ...] = ()
    columns: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "EngineKind",
    "ExecGuardError",
    "ExecutionOutcome",
    "ExecutionStatus",
    "GatewayResult",
    "Lane",
    "LaneDecision",
    "QueryEstimate",
]
