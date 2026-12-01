"""[P2] ext_guided_skills：数据团队认证分析技能注册、槽位引导与剧本编译。

边界（SPI ``SkillRegistry``，FAIL_OPEN，timeout 150ms）：

- 路由 100% 确定性（主体词 × 诊断线索词），命中 ≥ ``match_min_score`` 才接管；
- 槽位校验只做认证指标绑定与时间窗规范化，**零 LLM、零裸 SQL**；
- 剧本编译产出参数化 ``CanonicalQueryPlan`` 骨架，后续 100% 复用 Core 编译器、
  Gate 1/2/4、结构化 RLS 与 QCRG（严禁旁路）；只声明编译期真实生效的槽位；
- 归因只调用 ``core/sandbox`` 白名单纯函数，输出强制 ``EXPLORATORY``。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from contracts.extension_dto import (
    ExtensionQueryResult,
    PlaybookExecutionPlan,
    SlotValidationResult,
)
from contracts.intent_dsl_v3 import (
    LineageWatermark,
    MetricQueryPlan,
    PerMetricTimeBinding,
    SkillMatchCandidate,
    Step2IntentSlots,
)
from contracts.sandbox import CohortCurve
from contracts.security import UserSecurityContext

from services.core.spi.protocols import (
    MetricCatalog,
    QueryEngineError,
    SandboxOperator,
)

from .attribution import AttributionOutcome, run_attribution
from .definitions import SkillCatalog, SkillDefinition, SlotDefinition, load_skills
from .executor import PlaybookError, PlaybookExecutor
from .matcher import match_skills as _match_skills

TIME_WINDOW_PRESETS = frozenset(
    {"LAST_7D_VS_PRIOR_WEEK", "LAST_30D_VS_PRIOR_30D", "LAST_MONTH"}
)


class SkillError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 400,
        guidance: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status
        self.guidance = guidance or {}


@dataclass(frozen=True)
class SkillSession:
    session_id: str
    skill_uri: str
    status: Literal["NEED_SLOTS", "READY"]
    missing_slots: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    prefilled_slots: dict[str, Any] = field(default_factory=dict)
    plan: PlaybookExecutionPlan | None = None


@dataclass(frozen=True)
class _SessionEntry:
    skill_uri: str
    created_at: float
    slots: dict[str, Any] = field(default_factory=dict)
    reference_date: date | None = None


class GuidedSkillsService:
    """``SkillRegistry`` v1 实现（无状态路由 + 进程内会话）。"""

    def __init__(
        self,
        *,
        catalog: SkillCatalog | None = None,
        runner: SandboxOperator,
        metric_catalog: MetricCatalog | None = None,
        executor: PlaybookExecutor | None = None,
        clock: Callable[[], date] | None = None,
        session_ttl_seconds: int = 1800,
    ) -> None:
        self._catalog = catalog or load_skills()
        self._runner = runner
        self._metric_catalog = metric_catalog
        self._executor = executor
        self._clock = clock or date.today
        self._session_ttl = session_ttl_seconds
        self._sessions: dict[tuple[str, str, str], _SessionEntry] = {}
        self._order = {skill.skill_uri: index for index, skill in enumerate(self._catalog.skills)}

    def is_executable(self, skill: SkillDefinition) -> bool:
        """剧本与可替换目标指标是否全部已认证（未注入目录时视为可执行）。

        与 ``_compile`` 共用同一口径：``target_metric`` 可在 ``allowed_metric_uris``
        内替换默认指标，因此这里要求 **全部可替换指标 + 剧本指标** 都已认证。
        """

        if self._metric_catalog is None:
            return True
        required = set(skill.allowed_metric_uris)
        for step in skill.playbook:
            required.update(step.metric_uris)
        return all(self._metric_catalog.is_certified(metric_uri) for metric_uri in required)

    # -- 查询 --------------------------------------------------------------
    @property
    def skills(self) -> tuple[SkillDefinition, ...]:
        return self._catalog.skills

    def get_skill(self, skill_uri: str) -> SkillDefinition | None:
        return self._catalog.get(skill_uri)

    def list_skills(self, ctx: UserSecurityContext) -> tuple[dict[str, Any], ...]:
        return tuple(
            {
                "skill_uri": skill.skill_uri,
                "skill_id": skill.skill_uri.split("://", 1)[-1],
                "display_name": skill.display_name,
                "domain_id": skill.domain_id,
                "summary": skill.summary,
                "attribution_operator": skill.attribution_operator,
                "max_subqueries": skill.max_subqueries,
                "executable": self.is_executable(skill),
            }
            for skill in self._visible_skills(ctx)
        )

    # -- SPI: SkillRegistry -------------------------------------------------
    async def match_skills(
        self, step2_slots: Step2IntentSlots, ctx: UserSecurityContext, *, query: str = ""
    ) -> Sequence[SkillMatchCandidate]:
        candidates = _match_skills(self._catalog.skills, query, ctx)
        if self._metric_catalog is None:
            return candidates
        # 不可执行的技能绝不进入引导（避免“弹出技能卡但会话必然 503”的死胡同）
        return tuple(
            candidate
            for candidate in candidates
            if (skill := self._catalog.get(candidate.skill_uri)) is not None
            and self.is_executable(skill)
        )

    async def validate_slots(
        self, skill_uri: str, filled_slots: Mapping[str, Any], ctx: UserSecurityContext
    ) -> SlotValidationResult:
        return self._validate(skill_uri, filled_slots, ctx)

    async def compile_playbook(
        self,
        skill_uri: str,
        verified_slots: dict,
        ctx: UserSecurityContext,
        *,
        reference_date: date | None = None,
    ) -> PlaybookExecutionPlan:
        return self._compile(
            skill_uri, verified_slots, ctx, reference_date=reference_date
        )

    # -- 归因（白名单沙箱） --------------------------------------------------
    def attribute(
        self,
        skill_uri: str,
        *,
        baseline_rows: Sequence[Mapping[str, Any]] = (),
        current_rows: Sequence[Mapping[str, Any]] = (),
        curves: Sequence[CohortCurve] = (),
        group_key: str | None = None,
        top_k: int = 3,
    ) -> AttributionOutcome:
        skill = self._skill_or_error(skill_uri)
        return run_attribution(
            skill,
            self._runner,
            baseline_rows=baseline_rows,
            current_rows=current_rows,
            curves=curves,
            group_key=group_key,
            top_k=top_k,
        )

    async def execute_playbook(
        self,
        skill_uri: str,
        verified_slots: dict,
        ctx: UserSecurityContext,
        *,
        trace_id: str,
        reference_date: date | None = None,
    ) -> tuple[ExtensionQueryResult, ...]:
        """编译并执行剧本：子查询按用户并发槽排队（默认 2），绝不预占 12 槽。"""

        if self._executor is None:
            raise SkillError(
                "ERR_SKILL_EXECUTOR_UNAVAILABLE", "剧本执行器未装配", http_status=503
            )
        plan = self._compile(skill_uri, verified_slots, ctx, reference_date=reference_date)
        try:
            return await self._executor.execute(plan, ctx, trace_id=trace_id)
        except QueryEngineError as exc:
            raise SkillError(
                exc.code, exc.message, http_status=exc.http_status, guidance=exc.guidance
            ) from exc
        except PlaybookError as exc:
            status = 504 if exc.code == "ERR_SKILL_DEADLINE_EXCEEDED" else 400
            raise SkillError(exc.code, exc.message, http_status=status) from exc

    async def execute_session(
        self,
        session_id: str,
        ctx: UserSecurityContext,
        *,
        trace_id: str,
        reference_date: date | None = None,
    ) -> tuple[ExtensionQueryResult, ...]:
        """执行已就绪会话：真实走 Core 编译器 + QCRG 子查询（绝不旁路）。"""
        entry = self._require_session(session_id, ctx)
        if not entry.slots:
            raise SkillError(
                "ERR_SKILL_SESSION_NOT_READY",
                "会话尚未提交完整槽位，无法执行",
                http_status=409,
            )
        return await self.execute_playbook(
            entry.skill_uri,
            entry.slots,
            ctx,
            trace_id=trace_id,
            reference_date=reference_date or entry.reference_date,
        )

    def attribute_session(
        self,
        session_id: str,
        ctx: UserSecurityContext,
        *,
        baseline_rows: Sequence[Mapping[str, Any]] = (),
        current_rows: Sequence[Mapping[str, Any]] = (),
        curves: Sequence[CohortCurve] = (),
        group_key: str | None = None,
        top_k: int = 3,
    ) -> AttributionOutcome:
        """对已就绪会话执行白名单沙箱归因（只读，不写执行账本）。"""
        entry = self._require_session(session_id, ctx)
        skill = self._skill_or_error(entry.skill_uri)
        self._require_visible(skill, ctx)
        return self.attribute(
            entry.skill_uri,
            baseline_rows=baseline_rows,
            current_rows=current_rows,
            curves=curves,
            group_key=group_key,
            top_k=top_k,
        )

    def _require_session(self, session_id: str, ctx: UserSecurityContext) -> _SessionEntry:
        entry = self._sessions.get((ctx.tenant_id, ctx.user_id, session_id))
        if entry is None:
            raise SkillError("ERR_SKILL_SESSION_NOT_FOUND", "技能会话不存在", http_status=404)
        if time.monotonic() - entry.created_at > self._session_ttl:
            del self._sessions[(ctx.tenant_id, ctx.user_id, session_id)]
            raise SkillError("ERR_SKILL_SESSION_EXPIRED", "技能会话已超时，请重新发起", http_status=410)
        return entry

    # -- 会话（REST 引导式表单） --------------------------------------------
    def start_session(self, skill_uri: str, ctx: UserSecurityContext) -> SkillSession:
        skill = self._skill_or_error(skill_uri)
        self._require_visible(skill, ctx)
        self._require_executable(skill)
        self._purge_expired_sessions()
        session_id = (
            "sks_"
            + hashlib.sha256(
                f"{ctx.tenant_id}|{ctx.user_id}|{skill_uri}|{time.time_ns()}".encode()
            ).hexdigest()[:24]
        )
        self._sessions[(ctx.tenant_id, ctx.user_id, session_id)] = _SessionEntry(
            skill_uri=skill_uri, created_at=time.monotonic()
        )
        prefilled = self._validate(skill_uri, {}, ctx)
        return SkillSession(
            session_id=session_id,
            skill_uri=skill_uri,
            status="NEED_SLOTS",
            missing_slots=prefilled.missing_slots,
            errors=prefilled.errors,
            prefilled_slots=prefilled.normalized_slots,
        )

    def submit_slots(
        self,
        session_id: str,
        slots: Mapping[str, Any],
        ctx: UserSecurityContext,
        *,
        reference_date: date | None = None,
    ) -> SkillSession:
        entry = self._require_session(session_id, ctx)
        skill = self._skill_or_error(entry.skill_uri)
        self._require_executable(skill)
        prefilled = self._validate(entry.skill_uri, {}, ctx).normalized_slots
        merged = {**prefilled, **slots}
        validation = self._validate(entry.skill_uri, merged, ctx)
        if not validation.valid:
            return SkillSession(
                session_id=session_id,
                skill_uri=entry.skill_uri,
                status="NEED_SLOTS",
                missing_slots=validation.missing_slots,
                errors=validation.errors,
                prefilled_slots=validation.normalized_slots,
            )
        plan = self._compile(
            entry.skill_uri, validation.normalized_slots, ctx, reference_date=reference_date
        )
        self._sessions[(ctx.tenant_id, ctx.user_id, session_id)] = _SessionEntry(
            skill_uri=entry.skill_uri,
            created_at=entry.created_at,
            slots=dict(validation.normalized_slots),
            reference_date=reference_date or entry.reference_date,
        )
        return SkillSession(
            session_id=session_id,
            skill_uri=entry.skill_uri,
            status="READY",
            prefilled_slots=validation.normalized_slots,
            plan=plan,
        )

    def _purge_expired_sessions(self) -> None:
        cutoff = time.monotonic() - self._session_ttl
        expired = [key for key, entry in self._sessions.items() if entry.created_at < cutoff]
        for key in expired:
            del self._sessions[key]

    def _require_executable(self, skill: SkillDefinition) -> None:
        if self.is_executable(skill):
            return
        raise SkillError(
            "ERR_SKILL_METRIC_NOT_CERTIFIED",
            f"技能 {skill.skill_uri} 引用的指标尚未进入认证语义层，剧本暂不可执行",
            http_status=503,
            guidance={"allowed_metric_uris": list(skill.allowed_metric_uris)},
        )

    # -- 内部 --------------------------------------------------------------
    def _visible_skills(self, ctx: UserSecurityContext) -> tuple[SkillDefinition, ...]:
        from .matcher import visible_skills

        return visible_skills(self._catalog.skills, ctx)

    def _skill_or_error(self, skill_uri: str) -> SkillDefinition:
        skill = self._catalog.get(skill_uri)
        if skill is None:
            raise SkillError("ERR_SKILL_NOT_FOUND", f"未注册技能 {skill_uri}", http_status=404)
        return skill

    def _require_visible(self, skill: SkillDefinition, ctx: UserSecurityContext) -> None:
        if any(item.skill_uri == skill.skill_uri for item in self._visible_skills(ctx)):
            return
        raise SkillError(
            "ERR_SKILL_FORBIDDEN",
            f"当前账号无权使用 {skill.display_name}（需 {skill.domain_id} 域权限）",
            http_status=403,
        )

    def _validate(
        self, skill_uri: str, filled_slots: Mapping[str, Any], ctx: UserSecurityContext
    ) -> SlotValidationResult:
        skill = self._skill_or_error(skill_uri)
        self._require_visible(skill, ctx)
        if not isinstance(filled_slots, Mapping):
            raise SkillError("ERR_SKILL_SLOT_INVALID", "槽位必须是 JSON 对象")
        known = {slot.name for slot in skill.slots}
        errors: list[str] = [
            f"ERR_SKILL_UNKNOWN_SLOT: 未定义槽位 {name}" for name in sorted(set(filled_slots) - known)
        ]
        missing: list[str] = []
        normalized: dict[str, Any] = {}
        for slot in skill.slots:
            raw = filled_slots.get(slot.name)
            if raw is None:
                raw = slot.default
            if raw is None and slot.name == "target_metric":
                raw = skill.default_metric_uri
            if raw is None or raw == {} or raw == []:
                if slot.required:
                    missing.append(slot.name)
                continue
            try:
                normalized[slot.name] = self._normalize_slot(skill, slot, raw)
            except SkillError as exc:
                errors.append(f"{exc.code}: {exc.message}")
        return SlotValidationResult(
            valid=not missing and not errors,
            missing_slots=tuple(missing),
            errors=tuple(errors),
            normalized_slots=normalized,
        )

    def _normalize_slot(self, skill: SkillDefinition, slot: SlotDefinition, raw: Any) -> Any:
        where = f"{skill.code}.{slot.name}"
        if slot.type == "metric_uri":
            if not isinstance(raw, str) or raw not in skill.allowed_metric_uris:
                raise SkillError(
                    "ERR_SKILL_SLOT_INVALID",
                    f"{where} 必须是本技能认证指标之一 {list(skill.allowed_metric_uris)}",
                )
            return raw
        if slot.type == "time_window":
            return self._normalize_time_window(raw, where=where)
        raise SkillError("ERR_SKILL_SLOT_INVALID", f"{where} 未知槽位类型 {slot.type}")

    def _normalize_time_window(self, raw: Any, *, where: str) -> Any:
        if isinstance(raw, str):
            if raw not in TIME_WINDOW_PRESETS:
                raise SkillError(
                    "ERR_SKILL_SLOT_INVALID",
                    f"{where} 预设必须是 {sorted(TIME_WINDOW_PRESETS)} 之一",
                )
            return raw
        if isinstance(raw, Mapping):
            required = ("start_date", "end_date", "comparison_start_date", "comparison_end_date")
            missing = [key for key in required if key not in raw]
            if missing:
                raise SkillError("ERR_SKILL_SLOT_INVALID", f"{where} 缺少日期字段 {missing}")
            parsed: dict[str, str] = {}
            for key in required:
                try:
                    parsed[key] = date.fromisoformat(str(raw[key])).isoformat()
                except ValueError as exc:
                    raise SkillError(
                        "ERR_SKILL_SLOT_INVALID", f"{where}.{key} 必须是 YYYY-MM-DD"
                    ) from exc
            if parsed["start_date"] > parsed["end_date"]:
                raise SkillError("ERR_SKILL_SLOT_INVALID", f"{where} 现期开始日晚于结束日")
            if parsed["comparison_start_date"] > parsed["comparison_end_date"]:
                raise SkillError("ERR_SKILL_SLOT_INVALID", f"{where} 基期开始日晚于结束日")
            return parsed
        raise SkillError("ERR_SKILL_SLOT_INVALID", f"{where} 必须是预设名或日期对象")

    def _compile(
        self,
        skill_uri: str,
        verified_slots: Mapping[str, Any],
        ctx: UserSecurityContext,
        *,
        reference_date: date | None = None,
    ) -> PlaybookExecutionPlan:
        skill = self._skill_or_error(skill_uri)
        self._require_visible(skill, ctx)
        validation = self._validate(skill_uri, verified_slots, ctx)
        if not validation.valid:
            raise SkillError(
                "ERR_SKILL_MISSING_REQUIRED_SLOT",
                "必填槽位未完成，无法编译剧本",
                guidance={
                    "missing_slots": list(validation.missing_slots),
                    "errors": list(validation.errors),
                },
            )
        benchmark_metric = validation.normalized_slots.get("target_metric")
        if benchmark_metric is None:
            benchmark_metric = skill.default_metric_uri
        if benchmark_metric is None:
            raise SkillError(
                "ERR_SKILL_MISSING_REQUIRED_SLOT", "技能未绑定目标指标", http_status=400
            )
        if self._metric_catalog is not None and not self._metric_catalog.is_certified(
            benchmark_metric
        ):
            raise SkillError(
                "ERR_SKILL_METRIC_NOT_CERTIFIED",
                f"指标 {benchmark_metric} 尚未进入认证语义层",
                http_status=503,
            )
        window = self._resolve_window(
            validation.normalized_slots["time_window"], reference_date=reference_date
        )
        periods = {
            "BASELINE": (window["comparison_start_date"], window["comparison_end_date"]),
            "CURRENT": (window["start_date"], window["end_date"]),
        }
        plans: list[MetricQueryPlan] = []
        for step in skill.playbook:
            effective_metrics = tuple(
                benchmark_metric
                if (skill.default_metric_uri is not None and metric_uri == skill.default_metric_uri)
                else metric_uri
                for metric_uri in step.metric_uris
            )
            start_date, end_date = periods[step.period]
            bindings = tuple(
                PerMetricTimeBinding(
                    metric_uri=metric_uri,
                    time_anchor_id=f"ta_{position}",
                    time_dimension="stat_date",
                    start_date=start_date,
                    end_date=end_date,
                    grain="DAY",
                    calendar_type="NATURAL_CALENDAR",
                    comparison_offset="NONE",
                    mtd_aligned=False,
                    not_ready_policy="ABSTAIN_NULL",
                )
                for position, metric_uri in enumerate(effective_metrics, start=1)
            )
            plans.append(
                MetricQueryPlan(
                    plan_type="METRIC_QUERY_PLAN",
                    dsl_version="3.0",
                    metric_candidate_refs=tuple(
                        f"mc_{position}" for position in range(1, len(effective_metrics) + 1)
                    ),
                    locked_metrics=effective_metrics,
                    group_by_dim_refs=(),
                    segment_refs=(),
                    per_metric_time=bindings,
                    where_predicates=None,
                    having_predicates=(),
                    sort_limit=None,
                    lineage_watermark=LineageWatermark(
                        department_name=skill.domain_id,
                        formula_summary=f"{skill.display_name}｜{step.step_id}",
                        temporal_mode="AS_IS",
                        applied_effective_weights={},
                    ),
                )
            )
        return PlaybookExecutionPlan(
            skill_uri=skill.skill_uri,
            sub_plans=tuple(plans),
            max_subqueries=skill.max_subqueries,
        )

    def _resolve_window(self, raw: Any, *, reference_date: date | None = None) -> dict[str, str]:
        if isinstance(raw, Mapping):
            return {str(key): str(value) for key, value in raw.items()}
        reference = reference_date or self._clock()
        if raw == "LAST_7D_VS_PRIOR_WEEK":
            return _window(reference - timedelta(days=6), reference, reference - timedelta(days=13), reference - timedelta(days=7))
        if raw == "LAST_30D_VS_PRIOR_30D":
            return _window(reference - timedelta(days=29), reference, reference - timedelta(days=59), reference - timedelta(days=30))
        if raw == "LAST_MONTH":
            current_start, current_end = _previous_month(reference)
            baseline_start, baseline_end = _previous_month(current_start - timedelta(days=1))
            return _window(current_start, current_end, baseline_start, baseline_end)
        raise SkillError("ERR_SKILL_SLOT_INVALID", f"未知时间窗 {raw!r}")


def _window(current_start: date, current_end: date, compare_start: date, compare_end: date) -> dict[str, str]:
    return {
        "start_date": current_start.isoformat(),
        "end_date": current_end.isoformat(),
        "comparison_start_date": compare_start.isoformat(),
        "comparison_end_date": compare_end.isoformat(),
    }


def _previous_month(day: date) -> tuple[date, date]:
    first_of_this = day.replace(day=1)
    previous_end = first_of_this - timedelta(days=1)
    return previous_end.replace(day=1), previous_end


__all__ = [
    "GuidedSkillsService",
    "SkillError",
    "SkillSession",
]
