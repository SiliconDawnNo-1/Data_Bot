"""6 类领域事件信封与 9 类封闭 SSE 事件帧契约。

真源：ADR-0003 §10.2（SSE）与 §10.3（Domain Events）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from contracts.intent_dsl_v3 import MetricUri, NotReadyPolicy  # noqa: F401  (re-export 语义)
from contracts.security import DomainId


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------
# 领域事件（Redis Streams，统一信封）
# --------------------------------------------------------------------------

EventType = Literal[
    "QueryExecutedEvent",
    "PartitionReadyEvent",
    "OntologyOrRuleChangedEvent",
    "UserSecurityContextChangedEvent",
    "KpiSnapshotMaterializedEvent",
    "CorrectionGlobalPublishedEvent",
]


class EventEnvelope(_Model):
    event_id: str
    event_type: EventType
    schema_version: Literal["1.0"] = "1.0"
    tenant_id: str
    occurred_at: datetime
    trace_id: str | None = None
    idempotency_key: str
    payload: dict[str, Any]


class QueryExecutedPayload(_Model):
    """禁含原始明细行（只允许语义指纹与运行指标）。"""

    user_id: str
    domain_id: DomainId
    rls_scope_hash: str
    clearance: int
    canonical_dsl_hash: str
    metric_uris: tuple[MetricUri, ...] = ()
    dim_uris: tuple[str, ...] = ()
    lane: Literal["L0_CACHE_KV", "L1_FAST_OLAP", "L2_HEAVY_FEDERATED", "L2_RCA_SKILL", "L3_ASYNC_BATCH"]
    latency_ms: int
    fsm_final_state: str


class PartitionReadyPayload(_Model):
    dataset_uri: str
    metric_uris: tuple[MetricUri, ...] = ()
    partition_value: str
    watermark: str
    dqc_status: Literal["PASSED", "FAILED", "PENDING"]


class OntologyOrRuleChangedPayload(_Model):
    change_type: Literal["CORRECTION_PUBLISHED", "ONTOLOGY_RELOAD", "WEIGHT_CONTRACT_CHANGED"]
    affected_metric_uris: tuple[MetricUri, ...] = ()
    old_spec_hash: str | None = None
    new_spec_hash: str | None = None
    scope: Literal["PERSONAL", "TEAM", "GLOBAL"]
    target_user_id: str | None = None


class UserSecurityContextChangedPayload(_Model):
    user_id: str
    old_rls_scope_hash: str
    new_rls_scope_hash: str
    old_clearance: int
    new_clearance: int
    is_active: bool


class KpiSnapshotMaterializedPayload(_Model):
    subscription_id: str
    biz_date: str
    run_status: Literal["SUCCESS", "PARTIAL_NOT_READY", "FAILED"]
    snapshot_ids: tuple[str, ...] = ()


class CorrectionGlobalPublishedPayload(_Model):
    approval_id: str
    rule_id: str
    rule_version: int = Field(ge=1)
    scope: Literal["TEAM", "GLOBAL"]
    rollback_target_rule_id: str | None = None


# --------------------------------------------------------------------------
# SSE 事件帧（POST /api/v1/chat/queries 的 9 类封闭帧）
# --------------------------------------------------------------------------

CertificationLevel = Literal["CERTIFIED", "EXPLORATORY", "PARTIAL_NOT_READY"]


class PerMetricWatermark(_Model):
    metric_uri: MetricUri
    watermark: str
    dqc_status: Literal["PASSED", "FAILED", "PENDING"]


class TraceStepFrame(_Model):
    event: Literal["trace_step"] = "trace_step"
    trace_id: str
    step_id: str
    step_code: Literal[
        "UNDERSTAND",
        "ONTOLOGY_LOCK",
        "FILTER_SECURITY",
        "PLAN_PRUNE",
        "VERIFY",
        "RECEIPT",
    ]
    status: Literal["RUNNING", "DONE", "FAILED"]
    duration_ms: int
    editable_for_correction: bool
    plain_summary: str
    technical_payload: dict[str, Any] = Field(default_factory=dict)


class ClarificationCardFrame(_Model):
    event: Literal["clarification_card"] = "clarification_card"
    trace_id: str
    card: dict[str, Any]


class SkillSlotCardFrame(_Model):
    event: Literal["skill_slot_card"] = "skill_slot_card"
    trace_id: str
    skill_uri: str
    missing_slots: tuple[str, ...] = ()
    suggested_defaults: dict[str, Any] = Field(default_factory=dict)


class TableColumn(_Model):
    name: str
    semantic_uri: str
    data_type: Literal["string", "int", "decimal", "date", "bool"]
    format: str | None = None


class Pagination(_Model):
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_rows: int = Field(ge=0)
    cursor: str | None = None


class TablePayloadFrame(_Model):
    event: Literal["table_payload"] = "table_payload"
    trace_id: str
    columns: tuple[TableColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    pagination: Pagination
    spill_export_token: str | None = None
    next_best_actions: tuple[dict[str, Any], ...] = ()


class ChartSpecFrame(_Model):
    event: Literal["chart_spec"] = "chart_spec"
    trace_id: str
    engine: Literal["echarts_v5"] = "echarts_v5"
    query_shape: str
    spec: dict[str, Any]
    fallback_table_only: bool = False


class AttributionCardFrame(_Model):
    event: Literal["attribution_card"] = "attribution_card"
    trace_id: str
    method: Literal["ADTRIBUTOR_SURPRISE", "MIX_VS_RATE_SHIFT", "COHORT_CURVE_DRIFT", "WATERFALL_BRIDGE"]
    baseline_period: str
    current_period: str
    total_delta: float
    total_delta_pct: float
    top_contributors: tuple[dict[str, Any], ...] = ()


class DataReceiptFrame(_Model):
    event: Literal["data_receipt"] = "data_receipt"
    trace_id: str
    receipt_id: str
    certification_level: CertificationLevel
    spec_hash: str
    result_hash: str
    per_metric_watermarks: tuple[PerMetricWatermark, ...] = ()
    applied_rls_summary: str
    applied_correction_ids: tuple[str, ...] = ()
    degradations: tuple[str, ...] = ()


class DoneFrame(_Model):
    event: Literal["done"] = "done"
    trace_id: str
    fsm_final_state: str


class ErrorFrame(_Model):
    event: Literal["error"] = "error"
    trace_id: str
    error_code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


SseFrame = Annotated[
    TraceStepFrame | ClarificationCardFrame | SkillSlotCardFrame | TablePayloadFrame | ChartSpecFrame | AttributionCardFrame | DataReceiptFrame | DoneFrame | ErrorFrame,
    Field(discriminator="event"),
]


__all__ = [
    "AttributionCardFrame",
    "CertificationLevel",
    "ChartSpecFrame",
    "ClarificationCardFrame",
    "CorrectionGlobalPublishedPayload",
    "DataReceiptFrame",
    "DoneFrame",
    "ErrorFrame",
    "EventEnvelope",
    "KpiSnapshotMaterializedPayload",
    "OntologyOrRuleChangedPayload",
    "PartitionReadyPayload",
    "QueryExecutedPayload",
    "SkillSlotCardFrame",
    "SseFrame",
    "TablePayloadFrame",
    "TraceStepFrame",
    "UserSecurityContextChangedPayload",
]
