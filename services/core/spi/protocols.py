"""7 大可插拔增强插件的 SPI 契约（Python ``Protocol``，见 ADR-0003 §10.4）。

铁律（DIP）：本包是 Core 与 Extensions 之间的唯一依赖面；
``services/core/**`` 只允许依赖这里的 ``Protocol``，严禁 import ``services.extensions.*``。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from contracts.extension_dto import (
    ArrowTableMeta,
    CompiledPresentationBundle,
    CorrectionRuleRecord,
    CorrectionSubmitRequest,
    DailyKpiSnapshotView,
    DispatchSummary,
    InsightCandidate,
    KpiCardConfigRecord,
    KpiCardConfigRequest,
    KpiCardSnapshotView,
    PersonalContextPack,
    PlaybookExecutionPlan,
    PromotionGateReport,
    PublishedRuleHandle,
    RollbackReceipt,
    SlotValidationResult,
    SnapshotRunReceipt,
)
from contracts.intent_dsl_v3 import CanonicalQueryPlan, SkillMatchCandidate, Step2IntentSlots
from contracts.security import UserSecurityContext


@runtime_checkable
class MemoryProvider(Protocol):
    """[P1] 异步用户记忆与上下文包提供者 — FAIL_OPEN, timeout 50ms。"""

    async def fetch_context_pack(
        self, ctx: UserSecurityContext, *, max_tokens: int = 400
    ) -> PersonalContextPack: ...

    async def record_query_signal(self, event: dict) -> None: ...

    async def invalidate_user_scope(self, user_id: str, old_rls_scope_hash: str) -> int: ...


@runtime_checkable
class SkillRegistry(Protocol):
    """[P2] 认证分析技能注册与剧本编排 — FAIL_OPEN, timeout 150ms。"""

    async def match_skills(
        self, step2_slots: Step2IntentSlots, ctx: UserSecurityContext
    ) -> Sequence[SkillMatchCandidate]: ...

    async def validate_slots(
        self, skill_uri: str, filled_slots: dict, ctx: UserSecurityContext
    ) -> SlotValidationResult: ...

    async def compile_playbook(
        self, skill_uri: str, verified_slots: dict, ctx: UserSecurityContext
    ) -> PlaybookExecutionPlan: ...


@runtime_checkable
class VizCompiler(Protocol):
    """[P3] 确定性图表与交互表格编译器（纯函数）— FAIL_OPEN, timeout 100ms。"""

    def compile(
        self,
        dsl: CanonicalQueryPlan,
        result_meta: ArrowTableMeta,
        attribution: dict | None = None,
    ) -> CompiledPresentationBundle: ...


@runtime_checkable
class KpiLaunchpadService(Protocol):
    """[P4] 可配置一键预计算 KPI 卡片 — ISOLATED, timeout 100ms（读）。"""

    async def list_visible_cards_with_snapshots(
        self, ctx: UserSecurityContext
    ) -> Sequence[KpiCardSnapshotView]: ...

    async def upsert_card_config(
        self, req: KpiCardConfigRequest, ctx: UserSecurityContext
    ) -> KpiCardConfigRecord: ...

    async def refresh_card_snapshot(
        self, card_id: str, ctx: UserSecurityContext, *, idempotency_key: str
    ) -> KpiCardSnapshotView: ...


@runtime_checkable
class InsightClusterer(Protocol):
    """[P5] 离线行为聚类与反疲劳主动洞察 — ASYNC_ISOLATED。"""

    async def run_clustering_and_detection(
        self, tenant_id: str, domain_id: str, biz_date: str
    ) -> Sequence[InsightCandidate]: ...

    async def dispatch_with_throttling(
        self, candidates: Sequence[InsightCandidate]
    ) -> DispatchSummary: ...


@runtime_checkable
class SnapshotScheduler(Protocol):
    """[P6] 每日 KPI 同步物化与对齐归因调度 — ASYNC_ISOLATED。"""

    async def trigger_subscription_run(
        self, subscription_id: str, biz_date: str, idempotency_key: str
    ) -> SnapshotRunReceipt: ...

    async def query_snapshot(
        self, subscription_id: str, biz_date: str, requester_ctx: UserSecurityContext
    ) -> DailyKpiSnapshotView: ...


@runtime_checkable
class CorrectionApprover(Protocol):
    """[P7] 步级纠偏安全边界校验与双层治理审批 — 读 FAIL_OPEN / 写 FAIL_CLOSED。"""

    async def apply_personal_correction(
        self, trace_id: str, req: CorrectionSubmitRequest, ctx: UserSecurityContext
    ) -> CorrectionRuleRecord: ...

    async def fetch_active_rules(
        self, ctx: UserSecurityContext, domain_id: str
    ) -> Sequence[CorrectionRuleRecord]: ...

    async def run_promotion_gates(self, approval_id: str) -> PromotionGateReport: ...

    async def signoff_and_publish(
        self, approval_id: str, approver_ctx: UserSecurityContext
    ) -> PublishedRuleHandle: ...

    async def rollback_rule(
        self, approval_id: str, operator_ctx: UserSecurityContext, reason: str
    ) -> RollbackReceipt: ...


__all__ = [
    "CorrectionApprover",
    "InsightClusterer",
    "KpiLaunchpadService",
    "MemoryProvider",
    "SkillRegistry",
    "SnapshotScheduler",
    "VizCompiler",
]
