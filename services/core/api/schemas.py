"""REST/SSE 请求与响应契约（封闭 Schema，禁止客户端透传身份/权限字段）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_Base = ConfigDict(frozen=True, extra="forbid")

_SESSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,63}$"
_CLARIFICATION_KEYS = frozenset({"threshold_value", "metric_uri", "domain_id"})

FeedbackReason = Literal[
    "WRONG_TIME",
    "WRONG_DEPT_METRIC",
    "MISSING_FILTER",
    "WRONG_NUMBER",
    "HARD_TO_UNDERSTAND",
]


class ChatQueryRequest(BaseModel):
    model_config = _Base

    query: str = Field(min_length=1, max_length=2000)
    # 必须与 harness_query_execution.session_id VARCHAR(64) 对齐，禁止超长触发控制面 503
    session_id: str = Field(min_length=8, max_length=64, pattern=_SESSION_PATTERN)
    clarification_answers: dict[str, Any] = Field(default_factory=dict)
    reference_date: date | None = None

    @field_validator("clarification_answers")
    @classmethod
    def _validate_clarification_answers(cls, value: dict[str, Any]) -> dict[str, Any]:
        unknown = set(value) - _CLARIFICATION_KEYS
        if unknown:
            raise ValueError(f"不支持的澄清答案键: {sorted(unknown)}")
        threshold = value.get("threshold_value")
        if "threshold_value" in value and (
            isinstance(threshold, bool) or not isinstance(threshold, (int, float))
        ):
            raise ValueError("threshold_value 必须是数值")
        for key in ("metric_uri", "domain_id"):
            if key in value and not isinstance(value[key], str):
                raise ValueError(f"{key} 必须是字符串")
        return value


class QueryFeedbackRequest(BaseModel):
    model_config = _Base

    rating: Literal[-1, 1]
    reason_code: FeedbackReason | None = None
    comment: str | None = Field(default=None, max_length=1000)


class BootstrapUser(BaseModel):
    model_config = _Base

    user_id: str
    tenant_id: str
    primary_dept_id: str
    primary_domain_id: str
    secondary_domains: tuple[str, ...] = ()
    sensitivity_clearance: int
    scope_mode: Literal["ALL", "SCOPED"]
    region_codes: tuple[str, ...] = ()


class BootstrapResponse(BaseModel):
    model_config = _Base

    user: BootstrapUser
    profile: str
    enabled_intents: tuple[str, ...]
    enabled_extensions: tuple[str, ...]
    receipt_levels: tuple[str, ...] = ("CERTIFIED", "EXPLORATORY", "PARTIAL_NOT_READY")
    suggested_queries: tuple[str, ...] = ()
    sse_events: tuple[str, ...] = ()


class CancelResponse(BaseModel):
    model_config = _Base

    trace_id: str
    cancellation_requested: bool


class ExecutionDetailResponse(BaseModel):
    """只读执行诊断视图（按 trace 属主隔离，供工作台/支持排障）。"""

    model_config = _Base

    trace_id: str
    tenant_id: str
    user_id: str
    fsm_final_state: str
    created_at: datetime
    raw_user_query: str | None = None
    execution_latency_ms: int | None = None
    routed_lane: str | None = None
    step4_disambiguation_state: str | None = None
    gate1_dsl_schema_pass: bool | None = None
    gate2_static_algebra_pass: bool | None = None
    gate3_backtrans_score: float | None = None
    gate4_sanity_guard_pass: bool | None = None
    degradations: tuple[str, ...] = ()
    lineage_receipt: dict[str, Any] | None = None
    heartbeat_at: datetime | None = None
    finished_at: datetime | None = None


class FeedbackAcceptedResponse(BaseModel):
    model_config = _Base

    feedback_id: str
    trace_id: str
    accepted: Literal[True] = True


__all__ = [
    "BootstrapResponse",
    "BootstrapUser",
    "CancelResponse",
    "ChatQueryRequest",
    "FeedbackAcceptedResponse",
    "QueryFeedbackRequest",
]
