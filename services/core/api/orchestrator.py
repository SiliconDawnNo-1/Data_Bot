"""C1 问数编排器：意图 → 编译 → 执行 → 凭据 → 呈现（SSE 9 类封闭帧）。

生命周期（与 Host FSM 一一对应）::

    begin(ctx): 用户并发槽 → harness_query_execution 插入 RUNNING → 注册取消事件
    stream(run): BLACKBOARD 继承 → 5 步意图 → Gate 分支 → 编译(Gate1/2)
                 → QCRG 执行(Gate4) → [P3] 呈现 → RECEIPT/data_receipt → done
    finally:     账本收口 + 释放槽位 + 注销取消事件 + 发布 QueryExecutedEvent

纪律：

- 插件的任何失败都只影响呈现增强（``VIZ_FALLBACK_TABLE_ONLY`` 写入凭证），
  表格与数字凭证由 Core 永远提供（关闭全部 7 个插件时主干 100% 可用）；
- 流内所有异常都以 ``error`` 帧收口，绝不返回 500 裸栈；
- 取消信号在编译前后与执行中均被检查，执行中被取消时由 M3 物理 ``KILL QUERY``。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from contracts.events_and_sse import (
    ChartSpecFrame,
    ClarificationCardFrame,
    DataReceiptFrame,
    DoneFrame,
    ErrorFrame,
    PerMetricWatermark,
    SkillSlotCardFrame,
    SseFrame,
    TableColumn,
    TablePayloadFrame,
    TraceStepFrame,
)
from contracts.extension_dto import ArrowTableMeta
from contracts.intent_dsl_v3 import (
    IntentPipelineResult,
    SkillHandoffPayload,
    Step4DisambiguationGate,
)
from contracts.receipt import VerifiableDataReceipt, to_jsonable
from contracts.security import UserSecurityContext
from redis.exceptions import RedisError

from services.core.config import FeatureFlags, Guardrails, feature_flags, guardrails
from services.core.execution_gateway import (
    ExecGuardError,
    ExecutionGateway,
    GatewayResult,
    SingleFlightCancelled,
)
from services.core.host_fsm import (
    CancelRegistry,
    EventPublisher,
    ExecutionStore,
    SlotLease,
    SlotLedger,
    ThreadBlackboard,
)
from services.core.intent_engine import IntentEngine, IntentEngineError, IntentRequest
from services.core.intent_engine.query_semantics import asks_cross_domain
from services.core.semantic_compiler import (
    CompiledBundle,
    CompileInput,
    CompileRejected,
    SemanticCatalog,
    SemanticCompiler,
    default_catalog,
)
from services.core.spi.registry import ExtensionRegistry
from services.core.verification_harness import GateFailure, verify_semantics

from .errors import ApiError

_VIZ_EXTENSION = "ext_viz_trace"
_MEMORY_EXTENSION = "ext_user_memory"
_CORRECTION_EXTENSION = "ext_correction_gov"
_SKILLS_EXTENSION = "ext_guided_skills"
_WEIGHT_KEY_RE = re.compile(r"\b(w_[A-Za-z0-9_]+)\b")
ColumnDataType = Literal["string", "int", "decimal", "date", "bool"]
_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueryContext:
    trace_id: str
    security: UserSecurityContext
    session_id: str
    query: str
    idempotency_key: str | None = None
    clarification_answers: dict[str, Any] | None = None
    reference_date: date | None = None


@dataclass
class QueryRun:
    context: QueryContext
    lease: SlotLease
    cancel_event: asyncio.Event
    created_at: datetime
    cancel_token: str


def _trace_step(
    *,
    trace_id: str,
    step_code: str,
    status: str,
    duration_ms: int,
    plain_summary: str,
    technical_payload: dict[str, Any] | None = None,
    editable: bool = False,
) -> TraceStepFrame:
    return TraceStepFrame(
        trace_id=trace_id,
        step_id=f"{trace_id}-{step_code.lower()}",
        step_code=step_code,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        duration_ms=duration_ms,
        editable_for_correction=editable,
        plain_summary=plain_summary,
        technical_payload=technical_payload or {},
    )


def _error_frame(trace_id: str, exc: ApiError) -> ErrorFrame:
    return ErrorFrame(
        trace_id=trace_id,
        error_code=exc.code,
        message=exc.message,
        retryable=exc.retryable,
        details=exc.details,
    )


#: 跨部门问法与 Step 2 分类共用同一语义真源（见 ``intent_engine.query_semantics``）。



def _skill_handoff_allowed(pipeline: IntentPipelineResult, *, query: str = "") -> bool:
    """[P2] 技能接管的门控边界（纯函数，可单测）。"""

    gate = pipeline.step4_disambiguation_gate
    slots = pipeline.step2_intent_slots
    if gate.gate_decision in (
        "AUTO_LOCKED",
        "HARD_REJECT_PERMISSION",
        "HARD_REJECT_GRAIN_MISMATCH",
    ):
        return False
    if gate.gate_decision == "REQUIRE_USER_CLARIFICATION":
        payload = gate.clarification_card_payload
        if payload is None or payload.reason_code != "MISSING_REQUIRED_SLOT":
            return False
    elif gate.gate_decision != "OUT_OF_SCOPE_GUIDED":
        return False
    if slots.domain_intent in ("COMPANY_WIDE", "MULTI_DOMAIN_COMPARE"):
        return False
    return not asks_cross_domain(query)


class QueryOrchestrator:
    def __init__(
        self,
        *,
        intent_engine: IntentEngine,
        gateway: ExecutionGateway,
        registry: ExtensionRegistry,
        store: ExecutionStore,
        blackboard: ThreadBlackboard,
        slots: SlotLedger,
        events: EventPublisher,
        cancel_registry: CancelRegistry,
        compiler: SemanticCompiler | None = None,
        catalog: SemanticCatalog | None = None,
        flags: FeatureFlags | None = None,
        config: Guardrails | None = None,
        progress_interval_s: float = 1.0,
    ) -> None:
        self._intent = intent_engine
        self._gateway = gateway
        self._registry = registry
        self._store = store
        self._blackboard = blackboard
        self._slots = slots
        self._events = events
        self._cancel = cancel_registry
        self._compiler = compiler or SemanticCompiler()
        self._catalog = catalog or default_catalog()
        self._flags = flags or feature_flags()
        self._config = config or guardrails()
        self._progress_interval_s = max(0.01, float(progress_interval_s))

    # ------------------------------------------------------------------
    # 生命周期准备（HTTP 状态仍可映射 429/503）
    # ------------------------------------------------------------------
    async def begin(self, ctx: QueryContext) -> QueryRun:
        limit = self._config.loop_and_budget_caps.user_max_concurrent_slots
        try:
            lease = await self._slots.acquire(
                tenant_id=ctx.security.tenant_id, user_id=ctx.security.user_id, limit=limit
            )
        except Exception as exc:  # SlotExceededError（不 import 具体类以保持 SPI 宽松）
            if getattr(exc, "code", None) == "ERR_USER_CONCURRENCY_EXCEEDED":
                raise ApiError(
                    "ERR_USER_CONCURRENCY_EXCEEDED",
                    f"同一账号最多 {limit} 个在途问数，请等待当前查询完成",
                    http_status=429,
                    retryable=True,
                ) from exc
            raise

        from services.core.host_fsm.store import ExecutionStart

        try:
            created_at = await self._store.start(
                ExecutionStart(
                    trace_id=ctx.trace_id,
                    tenant_id=ctx.security.tenant_id,
                    session_id=ctx.session_id,
                    user_id=ctx.security.user_id,
                    active_domain_id=ctx.security.primary_domain_id,
                    rls_scope_hash=ctx.security.rls_scope_hash,
                    sensitivity_clearance=ctx.security.sensitivity_clearance,
                    raw_user_query=ctx.query,
                    idempotency_key=ctx.idempotency_key,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 控制面不可用必须显式失败而非静默
            await lease.release()
            raise ApiError(
                "ERR_CONTROL_PLANE_UNAVAILABLE",
                "执行账本不可用，请稍后重试",
                http_status=503,
                retryable=True,
            ) from exc

        cancel_token, cancel_event = self._cancel.register(
            tenant_id=ctx.security.tenant_id, trace_id=ctx.trace_id
        )
        _logger.info(
            "query.begin trace_id=%s tenant=%s user=%s session=%s",
            ctx.trace_id,
            ctx.security.tenant_id,
            ctx.security.user_id,
            ctx.session_id,
        )
        return QueryRun(
            context=ctx,
            lease=lease,
            cancel_event=cancel_event,
            created_at=created_at,
            cancel_token=cancel_token,
        )

    def precheck_weight_keys(self, query: str) -> None:
        """写路径前置校验：未知权重键在发起 SSE 之前直接 HTTP 400（RT-09 验收口径）。

        只匹配封闭的 ``w_*`` 权重键词形（确定性、零 LLM），不重新实现意图识别。
        """
        allowed = set(self._catalog.dag.weight_contract.allowed_weight_codes)
        for match in _WEIGHT_KEY_RE.finditer(query):
            code = match.group(1)
            if code not in allowed:
                raise ApiError(
                    "ERR_INVALID_WEIGHT_OVERRIDE",
                    f"未知权重键 {code}，允许的键为 {sorted(allowed)}",
                    http_status=400,
                    details={"allowed_weight_codes": sorted(allowed)},
                )

    async def reclaim(self, run: QueryRun) -> None:
        """流未开始消费时的兜底收口（幂等）：RUNNING 行置 CANCELLED + 释放槽位 + 注销句柄。"""
        ctx = run.context
        try:
            await self._store.abort(
                ctx.trace_id, tenant_id=ctx.security.tenant_id, created_at=run.created_at
            )
        except Exception:  # noqa: BLE001 - 兜底路径必须记录而非静默
            _logger.exception("Execution abort failed", extra={"trace_id": ctx.trace_id})
        try:
            await run.lease.release()
        except Exception:  # noqa: BLE001
            _logger.exception("Slot release failed", extra={"trace_id": ctx.trace_id})
        self._cancel.unregister(
            tenant_id=ctx.security.tenant_id, trace_id=ctx.trace_id, token=run.cancel_token
        )

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    async def stream(self, run: QueryRun) -> AsyncIterator[SseFrame]:
        ctx = run.context
        trace_id = ctx.trace_id
        started = time.perf_counter()
        pipeline: IntentPipelineResult | None = None
        bundle: CompiledBundle | None = None
        result: GatewayResult | None = None
        fsm_state = "RUNNING"
        step4_state: str | None = None
        gate1: bool | None = None
        gate2: bool | None = None
        gate3: bool | None = None
        gate4: bool | None = None
        extra_degradations: list[str] = []
        final_receipt: VerifiableDataReceipt | None = None

        try:
            # 1) Blackboard：只在安全上下文可继承时喂给意图引擎（RT-03）
            previous = await self._load_previous(ctx)
            memory_pack = await self._fetch_memory(ctx)
            begin = time.perf_counter()
            yield _trace_step(
                trace_id=trace_id,
                step_code="UNDERSTAND",
                status="RUNNING",
                duration_ms=0,
                plain_summary="正在理解问题与时间口径…",
            )

            try:
                pipeline = await self._intent.run(
                    IntentRequest(
                        trace_id=trace_id,
                        query=ctx.query,
                        security=ctx.security,
                        reference_date=ctx.reference_date,
                        previous_result=previous,
                        clarification_answers=ctx.clarification_answers or {},
                    )
                )
            except IntentEngineError as exc:
                yield _error_frame(
                    trace_id,
                    ApiError(exc.code, str(exc), http_status=exc.http_status, retryable=False),
                )
                fsm_state = "FAILED"
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return

            # 1.5) [P2] Hook_PostStep2 认证技能路由（FAIL_OPEN：失败/未命中一律回落核心主干）
            pipeline, skill_degradation = await self._maybe_skill_handoff(ctx, pipeline)
            if skill_degradation:
                extra_degradations.append(skill_degradation)
            gate = pipeline.step4_disambiguation_gate
            step4_state = gate.gate_decision
            understand_ms = int((time.perf_counter() - begin) * 1000)
            _logger.info(
                "query.intent trace_id=%s intent=%s gate=%s elapsed_ms=%d",
                trace_id,
                pipeline.step2_intent_slots.primary_intent,
                gate.gate_decision,
                understand_ms,
            )
            await self._save_blackboard(ctx, pipeline)
            yield _trace_step(
                trace_id=trace_id,
                step_code="UNDERSTAND",
                status="DONE",
                duration_ms=understand_ms,
                plain_summary=(
                    f"识别为 {pipeline.step2_intent_slots.primary_intent}"
                    f"（{pipeline.step2_intent_slots.domain_intent}），"
                    f"时间锚点 {len(pipeline.step1_temporal_coref.time_anchors)} 个"
                ),
                technical_payload={
                    "step1": pipeline.step1_temporal_coref.model_dump(mode="json"),
                    "step2": pipeline.step2_intent_slots.model_dump(mode="json"),
                    "step4_gate": gate.gate_decision,
                    "inheritance_security_verified": pipeline.step1_temporal_coref.inheritance_security_verified,
                    "personal_context": _memory_summary(memory_pack),
                },
                editable=True,
            )

            # 2) 非 AUTO_LOCKED：澄清 / 技能交接 / 引导 / 硬拒绝（绝不进入执行）
            if gate.gate_decision != "AUTO_LOCKED":
                fsm_state = self._gate_final_state(gate.gate_decision)
                for frame in self._gate_frames(trace_id, gate):
                    yield frame
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return

            # 3) 编译（Gate 1 / Gate 2 在编译器内部强制执行）
            plan = pipeline.step5_canonical_dsl
            assert plan is not None  # AUTO_LOCKED 契约保证
            yield _trace_step(
                trace_id=trace_id,
                step_code="ONTOLOGY_LOCK",
                status="DONE",
                duration_ms=0,
                plain_summary="锁定指标：" + "、".join(_metric_labels(plan)),
                technical_payload={
                    "locked_domain": gate.locked_domain_id,
                    "plan_type": plan.plan_type,
                },
            )
            yield _trace_step(
                trace_id=trace_id,
                step_code="FILTER_SECURITY",
                status="DONE",
                duration_ms=0,
                plain_summary=(
                    f"注入账号权限（clearance={ctx.security.sensitivity_clearance}，"
                    f"RLS={ctx.security.rls_org_scope.scope_mode}）"
                ),
                technical_payload={
                    "rls_scope_hash": ctx.security.rls_scope_hash,
                    "clearance": ctx.security.sensitivity_clearance,
                    "scope_mode": ctx.security.rls_org_scope.scope_mode,
                    "region_codes": list(ctx.security.rls_org_scope.region_codes),
                },
            )

            compile_started = time.perf_counter()
            try:
                bundle = self._compiler.compile(CompileInput.from_pipeline(pipeline))
                gate1 = gate2 = True
                semantic_report = verify_semantics(
                    pipeline.coverage_report, bundle.interpretation
                )
                gate3 = semantic_report.ok
                if not semantic_report.ok:
                    first = semantic_report.violations[0]
                    yield _error_frame(
                        trace_id,
                        ApiError(
                            "ERR_GATE3_SEMANTIC_MISMATCH",
                            f"{first.code}: {first.message}",
                            http_status=400,
                            details={
                                "gate": "Gate3",
                                "violations": [
                                    violation.model_dump(mode="json")
                                    for violation in semantic_report.violations
                                ],
                            },
                        ),
                    )
                    fsm_state = "FAILED"
                    yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                    return
            except (CompileRejected, GateFailure) as exc:
                gate1 = gate2 = gate3 = False
                yield _error_frame(
                    trace_id,
                    ApiError(
                        exc.code,
                        str(exc),
                        http_status=getattr(exc, "http_status", 403),
                        details=getattr(exc, "guidance", {}),
                    ),
                )
                fsm_state = "FAILED"
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return
            yield _trace_step(
                trace_id=trace_id,
                step_code="PLAN_PRUNE",
                status="DONE",
                duration_ms=int((time.perf_counter() - compile_started) * 1000),
                plain_summary=(
                    f"编译 {bundle.plan_type}（{bundle.dialect}），"
                    f"物化剪枝 {len(bundle.pruning)} 项"
                ),
                technical_payload={
                    "plan_type": bundle.plan_type,
                    "dialect": bundle.dialect,
                    "sql_chars": len(bundle.sql),
                    "degradations": list(bundle.degradations),
                    "pruning": [item.model_dump(mode="json") for item in bundle.pruning],
                },
                editable=True,
            )
            _logger.info(
                "query.compile trace_id=%s plan=%s dialect=%s elapsed_ms=%d",
                trace_id,
                bundle.plan_type,
                bundle.dialect,
                int((time.perf_counter() - compile_started) * 1000),
            )

            # 4) 取消已到达：不发起物理查询
            if run.cancel_event.is_set():
                yield _error_frame(
                    trace_id,
                    ApiError("ERR_EXECUTION_CANCELLED", "查询已按用户请求取消", http_status=409),
                )
                fsm_state = "CANCELLED"
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return

            # 5) QCRG 执行（缓存 / SingleFlight / 四级 CBO / 物理取消 / Gate 4 / 凭证）
            exec_started = time.perf_counter()
            yield _trace_step(
                trace_id=trace_id,
                step_code="VERIFY",
                status="RUNNING",
                duration_ms=0,
                plain_summary="正在执行查询…",
                technical_payload={"stage": "EXECUTING"},
            )
            exec_task = asyncio.create_task(
                self._gateway.execute(
                    bundle,
                    security=ctx.security,
                    trace_id=trace_id,
                    cancel_event=run.cancel_event,
                )
            )
            try:
                while True:
                    done, _ = await asyncio.wait(
                        {exec_task}, timeout=self._progress_interval_s
                    )
                    if done:
                        break
                    elapsed_ms = int((time.perf_counter() - exec_started) * 1000)
                    yield _trace_step(
                        trace_id=trace_id,
                        step_code="VERIFY",
                        status="RUNNING",
                        duration_ms=elapsed_ms,
                        plain_summary=f"正在执行查询… {elapsed_ms / 1000:.1f}s",
                        technical_payload={"stage": "EXECUTING", "elapsed_ms": elapsed_ms},
                    )
                result = await exec_task
            except SingleFlightCancelled:
                # 消费者取消（同 key 其它消费者仍在等待时，共享执行由引用计数决定是否 KILL）
                yield _error_frame(
                    trace_id,
                    ApiError("ERR_EXECUTION_CANCELLED", "查询已按用户请求取消", http_status=409),
                )
                fsm_state = "CANCELLED"
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return
            except ExecGuardError as exc:
                gate4 = False
                yield _error_frame(
                    trace_id,
                    ApiError(
                        exc.code,
                        exc.message,
                        http_status=exc.http_status,
                        details=exc.args[0] if exc.args else {},
                    ),
                )
                fsm_state = "FAILED"
                yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
                return
            finally:
                if not exec_task.done():
                    run.cancel_event.set()
                    exec_task.cancel()
                    with contextlib.suppress(BaseException):
                        await exec_task
            receipt = result.receipt
            gate4 = receipt.gate4.passed if receipt.gate4 is not None else None
            fsm_state = self._receipt_final_state(receipt)
            final_receipt = receipt
            _logger.info(
                "query.execute trace_id=%s lane=%s status=%s latency_ms=%d rows=%d",
                trace_id,
                receipt.lane,
                receipt.status,
                receipt.latency_ms,
                receipt.row_count,
            )

            # FSM 层 Redis 组件（并发槽 / 黑板书）降级：与网关缓存降级共用同一降级码
            redis_degradation = self._config.degradation_code("REDIS_UNAVAILABLE")
            if self._slots.degraded or self._blackboard.degraded:
                extra_degradations.append(redis_degradation)
                receipt = receipt.with_degradation(redis_degradation)
                final_receipt = receipt

            # 6) [P3] 呈现增强（FAIL_OPEN：失败只降级为纯表格）
            viz_steps: dict[str, dict[str, Any]] = {}
            table_columns = self._table_columns(pipeline, bundle, result)
            meta = ArrowTableMeta(columns=table_columns, row_count=len(result.rows))
            viz_degradation_code = self._flags.extension(_VIZ_EXTENSION).degradation_code
            viz = None
            try:
                viz = await self._registry.call(
                    _VIZ_EXTENSION, "compile", plan, meta, attribution=None, fallback=None
                )
            except (LookupError, AttributeError):
                # “已启用但未注册实现”：同样按 FAIL_OPEN 降级，绝不阻断主交付
                extra_degradations.append(viz_degradation_code)
                receipt = receipt.with_degradation(viz_degradation_code)
                final_receipt = receipt
            chart_spec: dict[str, Any] | None = None
            if viz is not None and viz.degraded:
                extra_degradations.append(viz.degradation_code or viz_degradation_code)
                receipt = receipt.with_degradation(viz.degradation_code or viz_degradation_code)
                final_receipt = receipt
            elif viz is not None and viz.value is not None:
                chart_spec = viz.value.chart_spec
                viz_steps = {
                    str(step.get("step_code")): step for step in viz.value.trace_steps if isinstance(step, dict)
                }

            # [P7] 生效纠偏规则（读 FAIL_OPEN）：仅让推导链可见 rule_id，绝不覆盖 Core 核验
            correction_ids = await self._fetch_correction_rule_ids(
                ctx, gate.locked_domain_id or ctx.security.primary_domain_id
            )
            if correction_ids:
                receipt = receipt.model_copy(update={"applied_correction_ids": correction_ids})
                final_receipt = receipt

            verify_payload: dict[str, Any] = {
                "gate3_semantic_pass": gate3,
                "gate4_passed": gate4,
                "certification": receipt.certification_level,
                "lane": receipt.lane,
                "row_count": receipt.row_count,
                "latency_ms": receipt.latency_ms,
                "cached": receipt.cached,
            }
            # 扩展只能补充白名单外的技术细节，核心核验字段永不被插件覆盖
            verify_payload = {**_viz_payload(viz_steps, "VERIFY"), **verify_payload}
            yield _trace_step(
                trace_id=trace_id,
                step_code="VERIFY",
                status="DONE",
                duration_ms=int((time.perf_counter() - exec_started) * 1000),
                plain_summary=(
                    f"返回 {receipt.row_count} 行，认证等级 {receipt.certification_level}"
                    + ("（缓存命中）" if receipt.cached else "")
                ),
                technical_payload=verify_payload,
            )

            # L3 异步引导卡：在 9 类封闭帧内用 clarification_card 承载缩窗建议
            if receipt.status == "L3_ASYNC_OFFERED" and receipt.l3_offer is not None:
                yield ClarificationCardFrame(
                    trace_id=trace_id,
                    card={"kind": "L3_ASYNC_OFFER", **receipt.l3_offer},
                )

            if chart_spec is not None:
                yield ChartSpecFrame(
                    trace_id=trace_id,
                    query_shape=plan.plan_type,
                    spec=chart_spec,
                    fallback_table_only=False,
                )

            yield TablePayloadFrame(
                trace_id=trace_id,
                columns=table_columns,
                rows=tuple(tuple(to_jsonable(cell) for cell in row) for row in result.rows),
                pagination=self._pagination(len(result.rows)),
                spill_export_token=None,
                next_best_actions=self._next_best_actions(plan),
            )

            receipt_ms = 0
            receipt_payload: dict[str, Any] = {
                "receipt_id": receipt.receipt_id,
                "safe_result_key": receipt.safe_result_key,
                "spec_hash": receipt.spec_hash,
                "result_hash": receipt.result_hash,
                "engine_id": receipt.engine_id,
                "applied_correction_ids": list(receipt.applied_correction_ids),
            }
            receipt_payload = {**_viz_payload(viz_steps, "RECEIPT"), **receipt_payload}
            yield _trace_step(
                trace_id=trace_id,
                step_code="RECEIPT",
                status="DONE",
                duration_ms=receipt_ms,
                plain_summary=f"签发凭证 {receipt.receipt_id[:12]}（{receipt.certification_level}）",
                technical_payload=receipt_payload,
            )

            # 领域事件是增强环输入（best-effort），在凭证帧之前发布以便降级可见
            await self._publish_event(ctx, pipeline, bundle, receipt)
            await self._record_memory_signal(ctx, pipeline, bundle, receipt)
            if self._events.degraded:
                extra_degradations.append(self._config.degradation_code("REDIS_UNAVAILABLE"))
                receipt = receipt.with_degradation(self._config.degradation_code("REDIS_UNAVAILABLE"))
                final_receipt = receipt

            yield DataReceiptFrame(
                trace_id=trace_id,
                receipt_id=receipt.receipt_id,
                certification_level=receipt.certification_level,
                spec_hash=receipt.spec_hash,
                result_hash=receipt.result_hash,
                per_metric_watermarks=tuple(
                    PerMetricWatermark(
                        metric_uri=item.metric_uri,
                        watermark=item.watermark,
                        dqc_status=item.dqc_status,
                    )
                    for item in receipt.per_metric_watermarks
                ),
                applied_rls_summary=receipt.applied_rls_summary,
                applied_correction_ids=receipt.applied_correction_ids,
                degradations=receipt.degradations,
            )

            fsm_state = self._receipt_final_state(receipt)
            yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
        except Exception:  # noqa: BLE001 - 流内未知异常必须以 error 帧收口
            _logger.exception("Query stream failed", extra={"trace_id": trace_id})
            fsm_state = "FAILED"
            yield _error_frame(
                trace_id,
                ApiError(
                    "ERR_INTERNAL",
                    "查询执行发生内部错误，请稍后重试",
                    http_status=500,
                ),
            )
            yield DoneFrame(trace_id=trace_id, fsm_final_state=fsm_state)
        finally:
            await self._finalize(
                run,
                started=started,
                pipeline=pipeline,
                bundle=bundle,
                receipt=final_receipt,
                fsm_state=fsm_state,
                step4_state=step4_state,
                gate1=gate1,
                gate2=gate2,
                gate4=gate4,
                extra_degradations=tuple(extra_degradations),
            )

    # ------------------------------------------------------------------
    # 收口
    # ------------------------------------------------------------------
    async def _finalize(
        self,
        run: QueryRun,
        *,
        started: float,
        pipeline: IntentPipelineResult | None,
        bundle: CompiledBundle | None,
        receipt: VerifiableDataReceipt | None,
        fsm_state: str,
        step4_state: str | None,
        gate1: bool | None,
        gate2: bool | None,
        gate4: bool | None,
        extra_degradations: tuple[str, ...],
    ) -> None:
        from services.core.host_fsm import ExecutionFinish

        ctx = run.context
        if fsm_state == "RUNNING":
            fsm_state = "CANCELLED"
        degradations = tuple(
            dict.fromkeys(
                (
                    *extra_degradations,
                    *(tuple(receipt.degradations) if receipt is not None else ()),
                )
            )
        )
        try:
            finish = ExecutionFinish(
                trace_id=ctx.trace_id,
                tenant_id=ctx.security.tenant_id,
                created_at=run.created_at,
                fsm_final_state=fsm_state,  # type: ignore[arg-type]
                step4_disambiguation_state=step4_state,
                latency_ms=int((time.perf_counter() - started) * 1000),
                step1_normalized_json=(
                    pipeline.step1_temporal_coref.model_dump(mode="json") if pipeline else None
                ),
                step2_intent_slots_json=(
                    pipeline.step2_intent_slots.model_dump(mode="json") if pipeline else None
                ),
                step3_grounding_summary=(
                    pipeline.step3_ontology_grounding.model_dump(mode="json") if pipeline else None
                ),
                step5_canonical_dsl=(
                    pipeline.step5_canonical_dsl.model_dump(mode="json")
                    if pipeline and pipeline.step5_canonical_dsl is not None
                    else None
                ),
                canonical_ast_hash=bundle.canonical_dsl_hash if bundle else None,
                safe_result_key=receipt.safe_result_key if receipt else None,
                metric_spec_hash=receipt.spec_hash if receipt else None,
                data_watermark=bundle.data_watermark if bundle else None,
                routed_lane=receipt.lane if receipt else None,
                gate1_dsl_schema_pass=gate1,
                gate2_static_algebra_pass=gate2,
                gate4_sanity_guard_pass=gate4,
                degradations=degradations,
                lineage_receipt_json=receipt.model_dump(mode="json") if receipt else None,
            )
        except ValueError:
            # 账本契约校验失败：记录但不阻断收口（凭证帧已交付）
            _logger.exception("Execution finish record invalid", extra={"trace_id": ctx.trace_id})
        else:
            _logger.info(
                "query.finish trace_id=%s state=%s elapsed_ms=%d degradations=%s",
                ctx.trace_id,
                fsm_state,
                int((time.perf_counter() - started) * 1000),
                list(degradations),
            )
            try:
                await self._store.finish(finish)
            except Exception:  # noqa: BLE001 - 账本故障不得覆盖已发出的数据帧
                self._store.degraded = True
                _logger.exception("Execution ledger write failed", extra={"trace_id": ctx.trace_id})
        # 槽位与取消句柄必须各自独立收口：任一失败都不得阻碍另一个
        try:
            await run.lease.release()
        except Exception:  # noqa: BLE001
            self._slots.degraded = True
            _logger.exception("Slot release failed", extra={"trace_id": ctx.trace_id})
        self._cancel.unregister(
            tenant_id=ctx.security.tenant_id, trace_id=ctx.trace_id, token=run.cancel_token
        )

    # ------------------------------------------------------------------
    # 黑板书 / 事件
    # ------------------------------------------------------------------
    async def _load_previous(self, ctx: QueryContext) -> IntentPipelineResult | None:
        try:
            entry = await self._blackboard.load(
                tenant_id=ctx.security.tenant_id, session_id=ctx.session_id
            )
        except (RedisError, OSError, ValueError, KeyError):
            return None
        if entry is None or entry.tenant_id != ctx.security.tenant_id:
            return None
        try:
            pipeline = entry.to_pipeline()
        except ValueError:
            return None
        # RT-03：跨用户/跨权限的追问绝不继承；意图引擎内部还会二次校验
        if not ctx.security.can_inherit_from(pipeline.user_security_context):
            return None
        return pipeline

    async def _save_blackboard(self, ctx: QueryContext, pipeline: IntentPipelineResult) -> None:
        from services.core.host_fsm.blackboard import BlackboardEntry

        entry = BlackboardEntry(
            trace_id=ctx.trace_id,
            tenant_id=ctx.security.tenant_id,
            user_id=ctx.security.user_id,
            session_id=ctx.session_id,
            rls_scope_hash=ctx.security.rls_scope_hash,
            pipeline_json=pipeline.model_dump(mode="json"),
        )
        try:
            await self._blackboard.save(entry)
        except (RedisError, OSError):
            self._blackboard.degraded = True
            _logger.exception("Blackboard save failed", extra={"trace_id": ctx.trace_id})

    async def _publish_event(
        self,
        ctx: QueryContext,
        pipeline: IntentPipelineResult,
        bundle: CompiledBundle,
        receipt: VerifiableDataReceipt,
    ) -> None:
        from contracts.events_and_sse import QueryExecutedPayload

        payload = QueryExecutedPayload(
            user_id=ctx.security.user_id,
            domain_id=pipeline.step4_disambiguation_gate.locked_domain_id
            or ctx.security.primary_domain_id,
            rls_scope_hash=ctx.security.rls_scope_hash,
            clearance=ctx.security.sensitivity_clearance,
            canonical_dsl_hash=bundle.canonical_dsl_hash,
            metric_uris=tuple(bundle.metric_uris),
            dim_uris=tuple(d.dim_uri for d in pipeline.step3_ontology_grounding.bound_dimensions),
            lane=receipt.lane,
            latency_ms=receipt.latency_ms,
            fsm_final_state=self._receipt_final_state(receipt),
        )
        # 事件是增强环输入（best-effort）；发布失败由事件层置 degraded，不阻断主干
        await self._events.publish_query_executed(
            payload, tenant_id=ctx.security.tenant_id, trace_id=ctx.trace_id
        )

    # ------------------------------------------------------------------
    # 增强环钩子（FAIL_OPEN：失败只降级，绝不阻断主干）
    # ------------------------------------------------------------------
    async def _maybe_skill_handoff(
        self, ctx: QueryContext, pipeline: IntentPipelineResult
    ) -> tuple[IntentPipelineResult, str | None]:
        """[P2] Hook_PostStep2：命中认证技能（≥ ``match_min_score``）时接管槽位引导。

        接管边界（POLA，防止把可回答问题降级成表单）：

        - ``AUTO_LOCKED`` / 两种 ``HARD_REJECT``：一律不接管（核心能答或安全拒绝）；
        - ``REQUIRE_USER_CLARIFICATION``：仅允许 ``MISSING_REQUIRED_SLOT``（确实未识别出
          可查询指标时，技能才是更好的引导），绝不覆盖 RT-01 口径确认 / RT-09 阈值 /
          跨域歧义三类受保护澄清；
        - ``OUT_OF_SCOPE_GUIDED``：允许诊断类问题交给认证技能；
        - ``COMPANY_WIDE`` 或无域权限叠加的高管泛问：不接管，先澄清口径；
        - 只通过 SPI 调用扩展，Core 不 import 任何扩展实现（DIP）。
        """

        if not _skill_handoff_allowed(pipeline, query=ctx.query):
            return pipeline, None
        try:
            matched = await self._registry.call(
                _SKILLS_EXTENSION,
                "match_skills",
                pipeline.step2_intent_slots,
                ctx.security,
                query=ctx.query,
                fallback=(),
            )
        except (LookupError, AttributeError):
            return pipeline, None
        if not matched.called:
            return pipeline, None
        if matched.degraded:
            return pipeline, matched.degradation_code
        candidates = tuple(matched.value or ())
        if not candidates:
            return pipeline, None
        top = max(candidates, key=lambda candidate: candidate.match_score)
        min_score = self._extension_limit_float(_SKILLS_EXTENSION, "match_min_score", 0.75)
        if top.match_score < min_score:
            return pipeline, None
        # 显式域提示必须与技能域一致；高管全域账号无明确线索时先澄清口径
        skill_domain = top.skill_uri.split("://", 1)[-1].split("/", 1)[0]
        explicit_hint = pipeline.step2_intent_slots.explicit_domain_hint
        if explicit_hint is not None and explicit_hint != skill_domain:
            return pipeline, None
        if (
            ctx.security.primary_domain_id == "executive_cross_domain"
            and explicit_hint is None
            and skill_domain != "executive_cross_domain"
        ):
            return pipeline, None

        try:
            validated = await self._registry.call(
                _SKILLS_EXTENSION,
                "validate_slots",
                top.skill_uri,
                {},
                ctx.security,
                fallback=None,
            )
        except (LookupError, AttributeError):
            return pipeline, None
        if validated.degraded:
            return pipeline, validated.degradation_code
        if validated.value is None:
            return pipeline, None

        handoff = SkillHandoffPayload(
            skill_uri=top.skill_uri,
            prefilled_slots=dict(validated.value.normalized_slots),
            missing_required_slots=tuple(validated.value.missing_slots),
        )
        current_gate = pipeline.step4_disambiguation_gate
        new_gate = Step4DisambiguationGate(
            gate_decision="GUIDED_SKILL_HANDOFF",
            locked_domain_id=None,
            score_delta=current_gate.score_delta,
            grain_compatibility_status="NOT_APPLICABLE",
            skill_handoff_payload=handoff,
        )
        updated = pipeline.model_copy(
            update={"step4_disambiguation_gate": new_gate, "step5_canonical_dsl": None}
        )
        return updated, None

    async def _fetch_memory(self, ctx: QueryContext) -> Any:
        max_tokens = self._extension_limit(_MEMORY_EXTENSION, "max_context_pack_tokens", 400)
        try:
            result = await self._registry.call(
                _MEMORY_EXTENSION,
                "fetch_context_pack",
                ctx.security,
                max_tokens=max_tokens,
                fallback=None,
            )
        except (LookupError, AttributeError):
            return None
        return result.value if result.called else None

    async def _fetch_correction_rule_ids(
        self, ctx: QueryContext, domain_id: str
    ) -> tuple[str, ...]:
        try:
            result = await self._registry.call(
                _CORRECTION_EXTENSION,
                "fetch_active_rules",
                ctx.security,
                domain_id,
                policy="read",
                fallback=(),
            )
        except (LookupError, AttributeError):
            return ()
        if not result.called or not result.value:
            return ()
        return tuple(str(rule.correction_id) for rule in result.value)

    async def _record_memory_signal(
        self,
        ctx: QueryContext,
        pipeline: IntentPipelineResult | None,
        bundle: CompiledBundle,
        receipt: VerifiableDataReceipt,
    ) -> None:
        if pipeline is None:
            return
        plan = pipeline.step5_canonical_dsl
        if plan is None:
            return
        domain_id = (
            pipeline.step4_disambiguation_gate.locked_domain_id
            or ctx.security.primary_domain_id
        )
        event = {
            "tenant_id": ctx.security.tenant_id,
            "user_id": ctx.security.user_id,
            "rls_scope_hash": ctx.security.rls_scope_hash,
            "clearance": ctx.security.sensitivity_clearance,
            "domain_id": domain_id,
            "canonical_dsl_hash": bundle.canonical_dsl_hash,
            "metric_uris": list(bundle.metric_uris),
            "canonical_dsl": plan.model_dump(mode="json"),
            "lane": receipt.lane,
            "latency_ms": receipt.latency_ms,
            "fsm_final_state": self._receipt_final_state(receipt),
        }
        try:
            await self._registry.call(
                _MEMORY_EXTENSION, "record_query_signal", event, fallback=None
            )
        except (LookupError, AttributeError):
            return

    def _extension_limit(self, name: str, key: str, default: int) -> int:
        try:
            extra = self._flags.extension(name).model_extra or {}
        except KeyError:
            return default
        limits = extra.get("limits") or {}
        value = limits.get(key, default)
        return int(value) if isinstance(value, (int, float)) else default

    def _extension_limit_float(self, name: str, key: str, default: float) -> float:
        try:
            extra = self._flags.extension(name).model_extra or {}
        except KeyError:
            return default
        limits = extra.get("limits") or {}
        value = limits.get(key, default)
        return float(value) if isinstance(value, (int, float)) else default

    # ------------------------------------------------------------------
    # FSM / 帧辅助
    # ------------------------------------------------------------------
    def _gate_final_state(self, gate_decision: str) -> str:
        from services.core.host_fsm.states import final_state_for_gate

        return final_state_for_gate(gate_decision)  # type: ignore[arg-type]

    def _receipt_final_state(self, receipt: VerifiableDataReceipt) -> str:
        from services.core.host_fsm.states import final_state_for_receipt

        return final_state_for_receipt(
            status=receipt.status, certification_level=receipt.certification_level
        )

    def _gate_frames(self, trace_id: str, gate: Any) -> list[SseFrame]:
        decision = gate.gate_decision
        if decision == "REQUIRE_USER_CLARIFICATION" and gate.clarification_card_payload is not None:
            return [
                ClarificationCardFrame(
                    trace_id=trace_id,
                    card={
                        "kind": "CLARIFICATION",
                        **gate.clarification_card_payload.model_dump(mode="json"),
                    },
                )
            ]
        if decision == "GUIDED_SKILL_HANDOFF" and gate.skill_handoff_payload is not None:
            handoff = gate.skill_handoff_payload
            return [
                SkillSlotCardFrame(
                    trace_id=trace_id,
                    skill_uri=handoff.skill_uri,
                    missing_slots=tuple(handoff.missing_required_slots),
                    suggested_defaults=dict(handoff.prefilled_slots),
                )
            ]
        fallback = gate.guided_fallback_payload
        code = fallback.fallback_reason if fallback is not None else decision
        message = fallback.plain_explanation if fallback is not None else "该问题超出 v1 支持范围"
        details: dict[str, Any] = {
            "gate_decision": decision,
            "recommended_alternatives": list(fallback.recommended_alternatives)
            if fallback is not None
            else [],
        }
        return [ErrorFrame(trace_id=trace_id, error_code=code, message=message, details=details)]

    # ------------------------------------------------------------------
    # 呈现（Core 永远提供表格；P3 只增强图表）
    # ------------------------------------------------------------------
    def _table_columns(
        self, pipeline: IntentPipelineResult, bundle: CompiledBundle, result: GatewayResult
    ) -> tuple[TableColumn, ...]:
        metrics = bundle.metric_uris
        dim_uris = {d.dim_uri.rsplit("/", 1)[-1]: d.dim_uri for d in pipeline.step3_ontology_grounding.bound_dimensions}
        columns: list[TableColumn] = []
        for position, name in enumerate(result.columns):
            columns.append(
                TableColumn(
                    name=name,
                    semantic_uri=self._semantic_uri(name, metrics, dim_uris),
                    data_type=_column_type(name, result.rows, position),
                    format=None,
                )
            )
        return tuple(columns)

    @staticmethod
    def _semantic_uri(name: str, metrics: tuple[str, ...], dim_uris: dict[str, str]) -> str:
        if name == "metric_uri":
            return "semantic://result/metric_uri"
        if name.startswith("value_") and name[6:].isdigit():
            index = int(name[6:])
            if index < len(metrics):
                return metrics[index]
        if name.startswith(("prior_value_", "comparison_ratio_", "metric_status_")):
            suffix_index = name.rsplit("_", 1)[-1]
            if suffix_index.isdigit() and int(suffix_index) < len(metrics):
                metric = metrics[int(suffix_index)]
                if name.startswith("prior_value_"):
                    return f"{metric}#prior"
                if name.startswith("comparison_ratio_"):
                    return f"{metric}#ratio"
                return "semantic://execution/status"
        if name in ("value", "prior_value", "comparison_ratio", "status", "metric_status"):
            return "semantic://execution/status" if "status" in name else f"semantic://result/{name}"
        if name in dim_uris:
            return dim_uris[name]
        return f"semantic://result/{name}"

    @staticmethod
    def _pagination(total_rows: int) -> Any:
        from contracts.events_and_sse import Pagination

        return Pagination(
            page=1,
            page_size=max(total_rows, 1),
            total_rows=total_rows,
            cursor=None,
        )

    @staticmethod
    def _next_best_actions(plan: Any) -> tuple[dict[str, Any], ...]:
        chips: list[dict[str, Any]] = []
        metrics = _metric_labels(plan)
        if metrics:
            label = metrics[0]
            chips.append({"label": "按大区拆开看", "query": f"{label}按销售大区拆分"})
            chips.append({"label": "对比上期", "query": f"{label}同比变化"})
            chips.append({"label": "只看 Top 10", "query": f"{label} Top 10"})
        return tuple(chips)


def _metric_labels(plan: Any) -> tuple[str, ...]:
    from contracts.intent_dsl_v3 import (
        CompositeSubtaskPlan,
        MetricQueryPlan,
        ReconciliationBridgePlan,
        WhatIfSimulationPlan,
    )

    if isinstance(plan, CompositeSubtaskPlan):
        return tuple(label for sub in plan.sub_plans for label in _metric_labels(sub))
    uris: tuple[str, ...]
    if isinstance(plan, ReconciliationBridgePlan):
        uris = (plan.left_metric_uri, plan.right_metric_uri)
    elif isinstance(plan, WhatIfSimulationPlan):
        uris = (plan.target_metric_uri,)
    elif isinstance(plan, MetricQueryPlan):
        uris = plan.locked_metrics
    else:
        return ()
    return tuple(uri.split("://", 1)[-1].split("@", 1)[0] for uri in uris)


def _column_type(name: str, rows: tuple[tuple[Any, ...], ...], position: int) -> ColumnDataType:
    if name == "crossed":
        return "bool"
    if name.endswith("_status") or "status" in name or name in ("metric_uri", "subtask"):
        return "string"
    if name.startswith(
        ("value", "prior_value", "comparison_ratio", "baseline_score", "sim_score", "delta")
    ):
        return "decimal"
    for row in rows:
        if position >= len(row):
            break
        value = row[position]
        if value is None:
            continue
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float) or hasattr(value, "as_tuple"):
            return "decimal"
        return "string"
    return "string"


def _viz_payload(viz_steps: dict[str, dict[str, Any]], step_code: str) -> dict[str, Any]:
    step = viz_steps.get(step_code)
    if step is None:
        return {}
    payload = step.get("technical_payload")
    return dict(payload) if isinstance(payload, dict) else {}


def _memory_summary(pack: Any) -> dict[str, Any]:
    """记忆上下文包的隔离可观测摘要（只暴露条目指纹，不外泄原始内容）。"""
    if pack is None:
        return {"items_count": 0, "kinds": [], "item_keys": []}
    items = tuple(pack.items)
    return {
        "items_count": len(items),
        "kinds": sorted({item.kind for item in items}),
        "item_keys": [item.item_id for item in items],
    }


def _consume_task(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()  # 主动取回异常，避免 "Task exception was never retrieved"


__all__ = ["QueryContext", "QueryOrchestrator", "QueryRun"]
