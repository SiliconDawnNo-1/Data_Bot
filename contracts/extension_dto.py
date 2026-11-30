"""7 大增强插件的跨边界 DTO（SPI 入参/出参类型）。

只放插件与 Core 之间传递的不可变值对象；插件内部状态严禁穿透本模块（DDD 限界上下文）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from contracts.events_and_sse import CertificationLevel, TableColumn
from contracts.intent_dsl_v3 import CanonicalQueryPlan, MetricUri


class _Dto(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------
# [P1] MemoryProvider
# --------------------------------------------------------------------------


class MemoryItem(_Dto):
    item_id: str
    kind: Literal["PREFERENCE", "ALIAS", "RECENT_ENTITY", "WATCH_TEMPLATE"]
    content: str
    half_life_days: int = Field(gt=0)
    last_hit_at: str | None = None
    hit_count_14d: int = Field(default=0, ge=0)


class PersonalContextPack(_Dto):
    user_id: str
    rls_scope_hash: str
    items: tuple[MemoryItem, ...] = ()
    token_estimate: int = Field(default=0, ge=0)


# --------------------------------------------------------------------------
# [P2] SkillRegistry
# --------------------------------------------------------------------------


class SlotValidationResult(_Dto):
    valid: bool
    missing_slots: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    normalized_slots: dict[str, Any] = Field(default_factory=dict)


class PlaybookExecutionPlan(_Dto):
    skill_uri: str
    sub_plans: tuple[CanonicalQueryPlan, ...] = Field(min_length=1)
    max_subqueries: int = Field(ge=1, le=12)


# --------------------------------------------------------------------------
# [P3] VizCompiler
# --------------------------------------------------------------------------


class ArrowTableMeta(_Dto):
    columns: tuple[TableColumn, ...]
    row_count: int = Field(ge=0)
    spill_export_token: str | None = None


class CompiledPresentationBundle(_Dto):
    table_columns: tuple[TableColumn, ...]
    table_rows: tuple[tuple[Any, ...], ...]
    chart_spec: dict[str, Any] | None = None
    trace_steps: tuple[dict[str, Any], ...] = ()
    fallback_table_only: bool = False


# --------------------------------------------------------------------------
# [P4] KpiLaunchpadService
# --------------------------------------------------------------------------


class KpiCardConfigRequest(_Dto):
    title: str
    metric_dsl: CanonicalQueryPlan
    refresh_cron: str | None = None


class KpiCardConfigRecord(_Dto):
    card_id: str
    owner_user_id: str
    title: str
    spec_hash: str


class KpiCardSnapshotView(_Dto):
    card_id: str
    certification_level: CertificationLevel
    metric_value: float | None = None  # DATA_NOT_READY 时必须为 None（严禁 0）
    computed_at: str
    watermark: str
    spec_hash: str


# --------------------------------------------------------------------------
# [P5] InsightClusterer
# --------------------------------------------------------------------------


class InsightCandidate(_Dto):
    insight_id: str
    domain_id: str
    biz_date: str
    history_point_count: int = Field(ge=0)
    root_cause_summary: str
    attribution: dict[str, Any]
    drill_down_dsl: dict[str, Any] | None = None


class DispatchSummary(_Dto):
    delivered: int = Field(ge=0)
    suppressed_by_fatigue: int = Field(ge=0)
    failed: int = Field(ge=0)


# --------------------------------------------------------------------------
# [P6] SnapshotScheduler
# --------------------------------------------------------------------------


class SnapshotRunReceipt(_Dto):
    subscription_id: str
    biz_date: str
    run_status: Literal["SUCCESS", "PARTIAL_NOT_READY", "FAILED"]
    snapshot_ids: tuple[str, ...] = ()


class DailyKpiSnapshotView(_Dto):
    subscription_id: str
    biz_date: str
    run_status: Literal["SUCCESS", "PARTIAL_NOT_READY", "FAILED"]
    metric_value: float | None = None  # PARTIAL_NOT_READY 时必须为 None
    watermark: str | None = None


# --------------------------------------------------------------------------
# [P7] CorrectionApprover
# --------------------------------------------------------------------------

CorrectionScope = Literal["PERSONAL", "TEAM", "GLOBAL"]


class CorrectionSubmitRequest(_Dto):
    step_id: str
    correction_type: Literal["FILTER_BINDING_FIX", "ALIAS_FIX", "DEFAULT_WINDOW_FIX"]
    target_phrase: str
    structured_patch_ast: dict[str, Any]
    rationale: str
    auto_rerun: bool = True


class CorrectionRuleRecord(_Dto):
    correction_id: str
    scope: CorrectionScope
    rule_version: int = Field(ge=1)
    status: Literal["ACTIVE", "DISABLED", "PENDING_APPROVAL", "ROLLED_BACK"]
    safety_check_passed: bool
    linked_trace_id: str | None = None


class PromotionGateReport(_Dto):
    approval_id: str
    golden_regression_passed: bool
    shadow_diff_passed: bool
    conflicts: tuple[str, ...] = ()


class PublishedRuleHandle(_Dto):
    approval_id: str
    rule_id: str
    rule_version: int = Field(ge=1)
    invalidated_metric_uris: tuple[MetricUri, ...] = ()


class RollbackReceipt(_Dto):
    approval_id: str
    rolled_back_to_rule_id: str
    invalidated_metric_uris: tuple[MetricUri, ...] = ()


__all__ = [
    "ArrowTableMeta",
    "CompiledPresentationBundle",
    "CorrectionRuleRecord",
    "CorrectionSubmitRequest",
    "DailyKpiSnapshotView",
    "DispatchSummary",
    "InsightCandidate",
    "KpiCardConfigRecord",
    "KpiCardConfigRequest",
    "KpiCardSnapshotView",
    "MemoryItem",
    "PersonalContextPack",
    "PlaybookExecutionPlan",
    "PromotionGateReport",
    "PublishedRuleHandle",
    "RollbackReceipt",
    "SlotValidationResult",
    "SnapshotRunReceipt",
]
