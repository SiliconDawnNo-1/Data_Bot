"""Core 查询引擎门面：把“存储的封闭 DSL”重新编译并执行（供增强环复用主核）。

设计边界（DIP）：

- 增强插件（[P1] 预热 / [P4] KPI 卡片 / [P6] 每日快照）只能依赖
  :class:`services.core.spi.protocols.QueryEngine` 与本模块产出的
  :class:`contracts.extension_dto.ExtensionQueryResult`，严禁 import 本模块；
- 本门面内部组合 C3 编译器与 C5 执行网关，**不绕过** Gate 1/2、三键合一缓存、
  SingleFlight 与 Gate 4 —— 与在线问数走完全相同的安全/正确性主干；
- 仅重放“自包含”的 DSL（时间口径已内嵌 ``per_metric_time``，不含需要 Step 3 绑定
  的维度/客群/谓词引用）。任何超出范围的情形都显式拒绝，绝不静默忽略过滤条件。
"""

from __future__ import annotations

from contracts.extension_dto import ExtensionQueryResult
from contracts.intent_dsl_v3 import (
    CanonicalQueryPlan,
    CompositeSubtaskPlan,
    MetricCandidate,
    MetricQueryPlan,
    PerMetricTimeBinding,
    ReconciliationBridgePlan,
    ScoreBreakdown,
    Step3OntologyGrounding,
    TimeAnchor,
    WhatIfSimulationPlan,
)
from contracts.security import UserSecurityContext

from .execution_gateway import ExecGuardError, ExecutionGateway
from .semantic_compiler import (
    CompileInput,
    CompileRejected,
    SemanticCatalog,
    SemanticCompiler,
    default_catalog,
)
from .spi.protocols import QueryEngineError
from .verification_harness import GateFailure


class CoreQueryEngine:
    """``QueryEngine`` 的唯一 v1 实现（组合编译器 + 执行网关，无可变状态）。"""

    def __init__(
        self,
        *,
        compiler: SemanticCompiler,
        gateway: ExecutionGateway,
        catalog: SemanticCatalog | None = None,
    ) -> None:
        self._compiler = compiler
        self._gateway = gateway
        self._catalog = catalog or default_catalog()

    async def compile_and_execute(
        self, *, plan: CanonicalQueryPlan, security: UserSecurityContext, trace_id: str
    ) -> ExtensionQueryResult:
        try:
            compile_input = self._build_compile_input(plan, security)
            bundle = self._compiler.compile(compile_input)
            result = await self._gateway.execute(bundle, security=security, trace_id=trace_id)
        except (CompileRejected, GateFailure) as exc:
            raise QueryEngineError(
                exc.code,
                str(exc),
                http_status=getattr(exc, "http_status", 400),
                guidance=getattr(exc, "guidance", {}),
            ) from exc
        except ExecGuardError as exc:
            guidance = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
            raise QueryEngineError(
                exc.code, exc.message, http_status=exc.http_status, guidance=guidance
            ) from exc
        return ExtensionQueryResult(
            receipt=result.receipt,
            columns=tuple(result.columns),
            rows=tuple(tuple(row) for row in result.rows),
        )

    # ------------------------------------------------------------------
    # 存储 DSL → CompileInput（仅支持自包含计划）
    # ------------------------------------------------------------------
    def _build_compile_input(
        self, plan: CanonicalQueryPlan, security: UserSecurityContext
    ) -> CompileInput:
        if isinstance(plan, CompositeSubtaskPlan):
            raise QueryEngineError(
                "ERR_QUERY_ENGINE_UNSUPPORTED_PLAN",
                "复合子任务 DSL 需要原始逐子计划绑定，增强环不支持直接重放",
            )
        anchors = self._anchors(plan.per_metric_time)
        if isinstance(plan, MetricQueryPlan):
            self._require_self_contained(plan.group_by_dim_refs, plan.segment_refs, plan.where_predicates, plan.having_predicates)
            candidates = self._candidates(plan.metric_candidate_refs, plan.locked_metrics)
        elif isinstance(plan, WhatIfSimulationPlan):
            self._require_self_contained(plan.group_by_dim_refs, plan.segment_refs, plan.where_predicates, plan.having_predicates)
            candidates = self._candidates(
                (plan.target_metric_candidate_ref,), (plan.target_metric_uri,)
            )
        elif isinstance(plan, ReconciliationBridgePlan):
            if plan.where_predicates is not None:
                raise QueryEngineError(
                    "ERR_QUERY_ENGINE_UNSUPPORTED_PLAN",
                    "对账桥重放暂不支持附加谓词",
                )
            candidates = ()
        else:  # pragma: no cover - 判别联合体穷尽
            raise QueryEngineError(
                "ERR_QUERY_ENGINE_UNSUPPORTED_PLAN", f"未支持的计划类型 {type(plan).__name__}"
            )
        return CompileInput(
            plan=plan,
            security=security,
            grounding=Step3OntologyGrounding(metric_candidates=candidates),
            anchors=anchors,
        )

    @staticmethod
    def _require_self_contained(dim_refs, segment_refs, predicates, having) -> None:
        if dim_refs or segment_refs or predicates is not None or having:
            raise QueryEngineError(
                "ERR_QUERY_ENGINE_UNSUPPORTED_PLAN",
                "增强环重放的 DSL 必须是自包含的单/多指标聚合（不含维度/客群/谓词引用）",
                guidance={"supported": "无 group_by_dim_refs / segment_refs / where_predicates / having_predicates"},
            )

    def _candidates(self, refs, uris) -> tuple[MetricCandidate, ...]:
        candidates: list[MetricCandidate] = []
        for ref, uri in zip(refs, uris, strict=False):
            if self._catalog.is_dag_metric(uri):
                domain_id = self._catalog.dag.domain_id
            else:
                domain_id = self._catalog.metric(uri).domain_id
            candidates.append(
                MetricCandidate(
                    candidate_id=ref,
                    raw_mention=uri,
                    metric_uri=uri,
                    metric_spec_hash=self._catalog.metric_spec_hash(uri),
                    domain_id=domain_id,
                    prior_score=0.0,
                    score_breakdown=ScoreBreakdown(
                        w1_dept_match=0.0,
                        w2_explicit_hint=0.0,
                        w3_dim_cooccurrence=0.0,
                        mls_permission_allowed=True,
                    ),
                )
            )
        return tuple(candidates)

    @staticmethod
    def _anchors(per_metric_time: tuple[PerMetricTimeBinding, ...]) -> tuple[TimeAnchor, ...]:
        anchors: dict[str, TimeAnchor] = {}
        for binding in per_metric_time:
            if binding.time_anchor_id in anchors:
                continue
            anchors[binding.time_anchor_id] = TimeAnchor(
                anchor_id=binding.time_anchor_id,
                raw_phrase=f"{binding.start_date}..{binding.end_date}",
                start_date=binding.start_date,
                end_date=binding.end_date,
                grain=binding.grain,
                calendar_type=binding.calendar_type,
                comparison_offset=binding.comparison_offset,
                mtd_aligned=binding.mtd_aligned,
                is_default_applied=False,
            )
        return tuple(anchors.values())


__all__ = ["CoreQueryEngine"]
