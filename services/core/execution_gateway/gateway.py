"""C5 QCRG 执行网关：三键合一缓存 → SingleFlight 合并 → 四级 CBO → 物理可取消执行 → Gate 4 → 凭证。

一次 ``execute`` 的固定顺序（任何一步失败都按 guardrails §10 降级并写入凭证）：

1. ``safe_result_key`` L0 语义缓存命中 → 直接返回（``cached=True``，零物理查询）；
2. 未命中 → 同 key 引用计数 SingleFlight 合并（N 并发 → 1 次物理执行）；
3. leader 做灰区 ``EXPLAIN`` 估算并判定车道；命中 L3 同步阈值 → 返回异步缩窗引导，不执行；
4. 物理执行（超时/取消 1s 内 ``KILL QUERY``）；
5. Gate 4 统计基线体检（冷启动不阻断）；
6. 签发三级 ``VerifiableDataReceipt`` 并回填 L0 缓存。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Any

from contracts.receipt import (
    Gate4Summary,
    PerMetricWatermarkInfo,
    VerifiableDataReceipt,
    derive_certification,
    make_receipt_id,
    result_fingerprint,
)
from contracts.security import UserSecurityContext
from redis.asyncio import Redis

from services.core.config import Guardrails, guardrails
from services.core.runtime_settings import runtime_settings
from services.core.semantic_compiler import (
    CompiledBundle,
    SemanticCatalog,
    default_catalog,
)
from services.core.verification_harness.gate4 import (
    SanityBaseline,
    evaluate_gate4,
)

from .aiomysql_executor import AiomysqlExecutor
from .cache import (
    CachedPayload,
    RedisSemanticCache,
    SemanticCache,
    payload_from_result,
)
from .doris_executor import DorisExecutor
from .lane_router import classify_lane
from .models import (
    EngineKind,
    ExecGuardError,
    ExecutionOutcome,
    GatewayResult,
    LaneDecision,
    QueryEstimate,
)
from .mysql_executor import MySqlExecutor, profile_mysql_sql
from .singleflight import SingleFlight

EstimateProvider = Callable[[CompiledBundle], Awaitable[QueryEstimate | None]]


class ExecutionGateway:
    def __init__(
        self,
        *,
        executor: DorisExecutor | None = None,
        mysql_executor: MySqlExecutor | None = None,
        cache: SemanticCache | None = None,
        singleflight: SingleFlight | None = None,
        catalog: SemanticCatalog | None = None,
        config: Guardrails | None = None,
        sanity_baselines: Mapping[str, SanityBaseline] | None = None,
        estimate_provider: EstimateProvider | None = None,
        explain_enabled: bool = True,
    ) -> None:
        cfg = config or guardrails()
        self._cfg = cfg
        self.catalog = catalog or default_catalog()
        self.executor = executor or DorisExecutor()
        self.mysql_executor = mysql_executor or MySqlExecutor()
        self._sanity_baselines = dict(sanity_baselines or {})
        self._estimate_provider = estimate_provider
        self._explain_enabled = explain_enabled

        settings = runtime_settings()
        if cache is None:
            self.cache: SemanticCache = RedisSemanticCache(
                settings.redis_url,
                socket_timeout_s=settings.redis_socket_timeout_s,
                socket_connect_timeout_s=settings.redis_socket_connect_timeout_s,
            )
        else:
            self.cache = cache
        if singleflight is None:
            redis_client = Redis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_timeout=settings.redis_socket_timeout_s,
                socket_connect_timeout=settings.redis_socket_connect_timeout_s,
            )
            self.singleflight = SingleFlight(
                redis=redis_client,
                refcount_ttl_seconds=int(cfg.l0.singleflight_refcount_ttl_seconds or 0),
            )
        else:
            self.singleflight = singleflight

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------

    async def execute(
        self,
        bundle: CompiledBundle,
        *,
        security: UserSecurityContext,
        trace_id: str,
        timeout_ms: int | None = None,
        cancel_event: Any | None = None,
    ) -> GatewayResult:
        # 安全绑定：编译产物携带的 RLS 指纹必须与本次认证上下文一致，否则拒绝复用
        if bundle.rls_scope_hash != security.rls_scope_hash:
            raise ExecGuardError(
                "ERR_RLS_CONTEXT_MISMATCH",
                "编译产物与该用户 RLS 作用域不匹配，禁止跨权限复用/缓存",
                http_status=403,
            )
        key = bundle.safe_result_key(
            tenant_id=security.tenant_id,
            sensitivity_clearance=security.sensitivity_clearance,
        )

        cached = await self.cache.get(key)
        if cached is not None:
            return self._result_from_cache(cached, trace_id=trace_id, security=security)

        async def leader(_leader_cancel: asyncio.Event) -> GatewayResult:
            second = await self.cache.get(key)
            if second is not None:
                return self._result_from_cache(second, trace_id=trace_id, security=security)

            decision = await self._decide_lane(bundle)
            if decision.intercepted:
                return self._intercept_result(bundle, security=security, trace_id=trace_id, key=key, decision=decision)

            outcome = await self._run(bundle, decision, trace_id=trace_id, timeout_ms=timeout_ms, cancel_event=_leader_cancel)
            gate4 = self._gate4(bundle, outcome)
            receipt = self._build_receipt(
                bundle,
                security=security,
                trace_id=trace_id,
                key=key,
                lane=decision.lane,
                outcome=outcome,
                gate4=gate4,
            )
            result = GatewayResult(
                receipt=receipt,
                rows=outcome.rows,
                columns=outcome.columns,
                extra={"lane_reason": decision.reason, "estimate": decision.estimate},
            )
            if outcome.status == "DELIVERED":
                await self.cache.set(
                    key,
                    payload_from_result(receipt, outcome.columns, outcome.rows),
                    int(self._cfg.l0.cache_ttl_seconds or 0),
                )
            return result

        result = await self.singleflight.run(key, leader, cancel_event=cancel_event)
        # 合并执行共享同一结果集，但审计凭证必须逐调用者重建（防身份/追踪串号）
        result = self._reattribute(result, trace_id=trace_id, security=security)
        return self._apply_redis_degradation(result)

    async def aclose(self) -> None:
        await self.cache.aclose()
        await self.singleflight.aclose()
        await self.executor.aclose()
        await self.mysql_executor.aclose()

    # ------------------------------------------------------------------
    # 车道与执行
    # ------------------------------------------------------------------

    async def _decide_lane(self, bundle: CompiledBundle) -> LaneDecision:
        engine = self._engine_kind(bundle)
        if engine == "clickhouse":
            raise ExecGuardError(
                "ERR_ENGINE_UNSUPPORTED",
                "v1 不引入 ClickHouse，禁止把该方言发送到 Doris 执行",
                http_status=400,
            )
        if engine == "mysql":
            analytics, large_join, point = profile_mysql_sql(bundle.sql)
            if analytics or large_join or not point:
                return classify_lane(
                    None,
                    engine="mysql",
                    is_analytics_groupby=analytics,
                    is_large_join=large_join,
                    is_point_lookup=point,
                    config=self._cfg,
                )
            estimate = await self._estimate(bundle, engine="mysql")
            return classify_lane(estimate, engine="mysql", is_point_lookup=True, config=self._cfg)

        estimate = await self._estimate(bundle, engine="doris")
        if estimate is None and (self._explain_enabled or self._estimate_provider is not None):
            # 估算不可用时不得静默假设安全：保守降级 L2，禁止伪装成 L1 放行
            return LaneDecision(
                lane="L2_HEAVY_FEDERATED",
                reason="CBO 估算不可用，保守降级 L2 防同步超时",
                guard_codes=("CBO_ESTIMATE_UNAVAILABLE",),
                estimate=QueryEstimate(source="UNKNOWN"),
            )
        return classify_lane(estimate, engine="doris", config=self._cfg)

    async def _estimate(self, bundle: CompiledBundle, *, engine: EngineKind) -> QueryEstimate | None:
        if self._estimate_provider is not None:
            return await self._estimate_provider(bundle)
        if not self._explain_enabled:
            return None
        cbo = self._cfg.loop_and_budget_caps.cbo_estimation
        if not cbo.explain_gray_zone_enabled:
            return None
        if engine == "mysql":
            return await self.mysql_executor.estimate(
                bundle.sql, bundle.parameters, timeout_ms=cbo.explain_gray_zone_timeout_ms
            )
        if engine != "doris" or not isinstance(self.executor, DorisExecutor):
            return None
        return await self.executor.estimate(
            bundle.sql, bundle.parameters, timeout_ms=cbo.explain_gray_zone_timeout_ms
        )

    async def _run(
        self,
        bundle: CompiledBundle,
        decision: LaneDecision,
        *,
        trace_id: str,
        timeout_ms: int | None,
        cancel_event: Any | None,
    ) -> ExecutionOutcome:
        engine = self._engine_kind(bundle)
        if engine == "clickhouse":
            raise ExecGuardError("ERR_ENGINE_UNSUPPORTED", "v1 不引入 ClickHouse", http_status=400)
        lane_cfg = self._cfg.lanes[decision.lane]
        lane_limit = (
            lane_cfg.engine_query_timeout_ms
            or lane_cfg.global_sla_timeout_ms
            or lane_cfg.hard_timeout_ms
        )
        if lane_limit is None:  # pragma: no cover - config 保证存在
            raise RuntimeError(f"车道 {decision.lane} 缺少超时配置")
        # 调用方可缩短等待，绝不能放宽 SSOT 车道 SLA
        effective_timeout = min(timeout_ms, lane_limit) if timeout_ms is not None else lane_limit
        executor: AiomysqlExecutor = self.mysql_executor if engine == "mysql" else self.executor
        return await executor.execute(
            bundle.sql,
            bundle.parameters,
            trace_id=trace_id,
            timeout_ms=int(effective_timeout),
            cancel_event=cancel_event,
        )

    @staticmethod
    def _engine_kind(bundle: CompiledBundle) -> EngineKind:
        if bundle.dialect == "mysql":
            return "mysql"
        if bundle.dialect == "clickhouse":
            return "clickhouse"
        engine_id = bundle.engine_id or ""
        if "mysql" in engine_id:
            return "mysql"
        if "clickhouse" in engine_id:
            return "clickhouse"
        return "doris"

    # ------------------------------------------------------------------
    # Gate 4 与凭证
    # ------------------------------------------------------------------

    def _gate4(self, bundle: CompiledBundle, outcome: ExecutionOutcome) -> Gate4Summary:
        if outcome.status != "DELIVERED":
            return Gate4Summary(passed=False, certification="EXPLORATORY", reasons=("EXECUTION_ABORTED",))
        if len(outcome.rows) != 1:
            # 下钻/多行结果与单指标标量基线不可比，跳过而非误报漂移
            return Gate4Summary(
                passed=True,
                certification="CERTIFIED",
                reasons=("GATE4_SKIPPED_NON_SCALAR",),
            )
        totals = _metric_totals(bundle, outcome.rows, outcome.columns)
        max_z: dict[str, float] = {}
        for metric_uri in bundle.metric_uris:
            if self.catalog.is_dag_metric(metric_uri):
                continue
            try:
                metric = self.catalog.metric(metric_uri)
            except Exception:  # noqa: BLE001 - 未注册指标不应阻断交付
                continue
            if metric.sanity_bounds is not None:
                max_z[metric_uri] = metric.sanity_bounds.max_zscore_drift
        return evaluate_gate4(
            totals,
            baselines=self._sanity_baselines,
            max_zscore_by_metric=max_z,
        )

    def _build_receipt(
        self,
        bundle: CompiledBundle,
        *,
        security: UserSecurityContext,
        trace_id: str,
        key: str,
        lane: str,
        outcome: ExecutionOutcome,
        gate4: Gate4Summary | None,
    ) -> VerifiableDataReceipt:
        result_hash = result_fingerprint(outcome.rows)
        degradations = list(bundle.degradations)
        if bundle.has_not_ready_metrics:
            degradations.append(self._cfg.degradation_code("PARTITION_OR_FINANCE_PERIOD_NOT_READY"))
        if outcome.status != "DELIVERED":
            degradations.append(self._cfg.degradation_code("OLAP_QUERY_TIMEOUT_OR_USER_CANCEL"))
        certification = derive_certification(
            has_not_ready_metrics=bundle.has_not_ready_metrics,
            gate4=gate4,
            status="DELIVERED" if outcome.status == "DELIVERED" else outcome.status,
        )
        return VerifiableDataReceipt(
            receipt_id=make_receipt_id(trace_id=trace_id, safe_result_key=key, result_hash=result_hash),
            trace_id=trace_id,
            tenant_id=security.tenant_id,
            user_id=security.user_id,
            status="DELIVERED" if outcome.status == "DELIVERED" else outcome.status,
            certification_level=certification,
            lane=lane,  # type: ignore[arg-type]
            cached=False,
            spec_hash=bundle.metric_spec_hash,
            result_hash=result_hash,
            per_metric_watermarks=_watermarks(bundle),
            applied_rls_summary=_rls_summary(security),
            degradations=tuple(dict.fromkeys(degradations)),
            engine_id=bundle.engine_id,
            engine_query_id=outcome.engine_query_id,
            latency_ms=outcome.latency_ms,
            kill_ack_ms=outcome.kill_ack_ms,
            row_count=len(outcome.rows),
            safe_result_key=key,
            gate4=gate4,
        )

    def _intercept_result(
        self,
        bundle: CompiledBundle,
        *,
        security: UserSecurityContext,
        trace_id: str,
        key: str,
        decision: LaneDecision,
    ) -> GatewayResult:
        if decision.lane != "L3_ASYNC_BATCH" or decision.offer_card is None:
            # MySQL OLTP 红线等非 L3 拦截必须硬拒绝（映射 403），不能伪装成异步引导
            code = decision.guard_codes[0] if decision.guard_codes else "ERR_LANE_INTERCEPTED"
            raise ExecGuardError(code, decision.reason, http_status=403)
        result_hash = result_fingerprint(())
        receipt = VerifiableDataReceipt(
            receipt_id=make_receipt_id(trace_id=trace_id, safe_result_key=key, result_hash=result_hash),
            trace_id=trace_id,
            tenant_id=security.tenant_id,
            user_id=security.user_id,
            status="L3_ASYNC_OFFERED",
            certification_level="EXPLORATORY",
            lane="L3_ASYNC_BATCH",
            cached=False,
            spec_hash=bundle.metric_spec_hash,
            result_hash=result_hash,
            per_metric_watermarks=_watermarks(bundle),
            applied_rls_summary=_rls_summary(security),
            degradations=tuple(dict.fromkeys(bundle.degradations)),
            engine_id=bundle.engine_id,
            latency_ms=0,
            row_count=0,
            safe_result_key=key,
            l3_offer=decision.offer_card,
        )
        return GatewayResult(
            receipt=receipt,
            extra={"lane_reason": decision.reason, "estimate": decision.estimate, "guard_codes": decision.guard_codes},
        )

    # ------------------------------------------------------------------
    # 缓存与降级
    # ------------------------------------------------------------------

    def _result_from_cache(
        self, payload: CachedPayload, *, trace_id: str, security: UserSecurityContext
    ) -> GatewayResult:
        original = payload.receipt
        receipt = original.model_copy(
            update={
                "trace_id": trace_id,
                "tenant_id": security.tenant_id,
                "user_id": security.user_id,
                "receipt_id": make_receipt_id(
                    trace_id=trace_id,
                    safe_result_key=original.safe_result_key,
                    result_hash=original.result_hash,
                ),
                "cached": True,
                "latency_ms": 0,
                "engine_query_id": None,
                "kill_ack_ms": None,
            }
        )
        return GatewayResult(receipt=receipt, rows=payload.rows, columns=payload.columns)

    def _reattribute(self, result: GatewayResult, *, trace_id: str, security: UserSecurityContext) -> GatewayResult:
        original = result.receipt
        receipt = original.model_copy(
            update={
                "trace_id": trace_id,
                "tenant_id": security.tenant_id,
                "user_id": security.user_id,
                "receipt_id": make_receipt_id(
                    trace_id=trace_id,
                    safe_result_key=original.safe_result_key,
                    result_hash=original.result_hash,
                ),
            }
        )
        return GatewayResult(receipt=receipt, rows=result.rows, columns=result.columns, extra=result.extra)

    def _apply_redis_degradation(self, result: GatewayResult) -> GatewayResult:
        if not (self.cache.degraded or self.singleflight.redis_degraded):
            return result
        code = self._cfg.degradation_code("REDIS_UNAVAILABLE")
        return GatewayResult(
            receipt=result.receipt.with_degradation(code),
            rows=result.rows,
            columns=result.columns,
            extra=result.extra,
        )


# --------------------------------------------------------------------------
# 纯函数工具
# --------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _metric_totals(
    bundle: CompiledBundle, rows: tuple[tuple[Any, ...], ...], columns: tuple[str, ...]
) -> dict[str, float | None]:
    index = {name: position for position, name in enumerate(columns)}
    totals: dict[str, float | None] = {}
    for order, metric_uri in enumerate(bundle.metric_uris):
        column: str | None = None
        if f"value_{order}" in index:
            column = f"value_{order}"
        elif order == 0 and "sales_net_revenue" in index:
            column = "sales_net_revenue"
        elif order == 1 and "finance_net_revenue" in index:
            column = "finance_net_revenue"
        elif len(bundle.metric_uris) == 1 and "sim_score" in index:
            column = "sim_score"
        if column is None:
            totals[metric_uri] = None
            continue
        position = index[column]
        values = [v for v in (_as_float(row[position]) for row in rows) if v is not None]
        totals[metric_uri] = sum(values) if values else None
    return totals


def _watermarks(bundle: CompiledBundle) -> tuple[PerMetricWatermarkInfo, ...]:
    infos: list[PerMetricWatermarkInfo] = []
    for metric_uri, readiness in bundle.metric_readiness.items():
        dqc = readiness.dqc_status if readiness.dqc_status in ("PASSED", "FAILED", "PENDING") else "PENDING"
        infos.append(
            PerMetricWatermarkInfo(
                metric_uri=metric_uri,
                watermark=readiness.watermark or "UNREGISTERED",
                dqc_status=dqc,  # type: ignore[arg-type]
            )
        )
    return tuple(infos)


def _rls_summary(security: UserSecurityContext) -> str:
    scope = security.rls_org_scope
    detail = "ALL" if scope.scope_mode == "ALL" else ",".join(scope.region_codes) or "SCOPED"
    return f"{scope.scope_mode}:{detail} hash={security.rls_scope_hash[:12]}"


__all__ = ["ExecutionGateway", "EstimateProvider"]
