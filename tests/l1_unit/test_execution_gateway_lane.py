"""M3 L1：四级 CBO 车道判定与 MySQL OLTP 红线（纯函数，无 DB）。"""

from __future__ import annotations

import pytest
from services.core.execution_gateway import (
    ExecGuardError,
    ExecutionGateway,
    ExecutionOutcome,
    InMemorySemanticCache,
    QueryEstimate,
    SingleFlight,
    assert_mysql_point_lookup,
    classify_lane,
)

pytestmark = pytest.mark.l1


def test_unknown_estimate_defaults_to_l1() -> None:
    decision = classify_lane(QueryEstimate(), engine="doris")
    assert decision.lane == "L1_FAST_OLAP"
    assert decision.intercepted is False


def test_small_estimate_stays_l1() -> None:
    decision = classify_lane(QueryEstimate(scan_rows=1_000, scan_bytes_gb=0.0001, source="EXPLAIN"), engine="doris")
    assert decision.lane == "L1_FAST_OLAP"


def test_mid_estimate_routes_l2() -> None:
    decision = classify_lane(
        QueryEstimate(scan_rows=60_000_000, scan_bytes_gb=1.0, source="EXPLAIN"), engine="doris"
    )
    assert decision.lane == "L2_HEAVY_FEDERATED"
    assert decision.intercepted is False


def test_over_l3_threshold_is_intercepted_with_offer_card() -> None:
    decision = classify_lane(
        QueryEstimate(scan_rows=2_000_000_000, scan_bytes_gb=1.0, source="EXPLAIN"), engine="doris"
    )
    assert decision.lane == "L3_ASYNC_BATCH"
    assert decision.intercepted is True
    assert decision.guard_codes == ("L3_ASYNC_OFFERED",)
    assert decision.offer_card is not None
    assert decision.offer_card["action"] == "L3_ASYNC_OFFER"
    assert decision.offer_card["narrowing_guidance"]


def test_l3_latency_trigger() -> None:
    decision = classify_lane(
        QueryEstimate(est_latency_sec=61.0, source="EXPLAIN"), engine="doris"
    )
    assert decision.lane == "L3_ASYNC_BATCH" and decision.intercepted


def test_mysql_point_lookup_routes_l0() -> None:
    decision = classify_lane(QueryEstimate(scan_rows=1, source="EXPLAIN"), engine="mysql")
    assert decision.lane == "L0_CACHE_KV"
    assert decision.intercepted is False


def test_mysql_analytics_groupby_intercepted() -> None:
    decision = classify_lane(QueryEstimate(), engine="mysql", is_analytics_groupby=True)
    assert decision.intercepted is True
    assert decision.guard_codes == ("ERR_OLTP_ANALYTICS_FORBIDDEN",)


def test_mysql_scan_limit_intercepted() -> None:
    decision = classify_lane(QueryEstimate(scan_rows=250_000, source="EXPLAIN"), engine="mysql")
    assert decision.intercepted is True
    assert decision.guard_codes == ("ERR_OLTP_SCAN_LIMIT_EXCEEDED",)


def test_mysql_large_join_and_non_point_intercepted() -> None:
    large_join = classify_lane(QueryEstimate(), engine="mysql", is_large_join=True)
    assert large_join.guard_codes == ("ERR_OLTP_LARGE_JOIN_FORBIDDEN",)
    non_point = classify_lane(QueryEstimate(), engine="mysql", is_point_lookup=False)
    assert non_point.guard_codes == ("ERR_OLTP_NON_POINT_LOOKUP",)


def test_mysql_guard_rejects_analytics_sql() -> None:
    with pytest.raises(ExecGuardError) as exc:
        assert_mysql_point_lookup("SELECT region_code, COUNT(*) FROM contracts GROUP BY region_code")
    assert exc.value.code == "ERR_OLTP_ANALYTICS_FORBIDDEN"


def test_mysql_guard_accepts_point_lookup() -> None:
    assert_mysql_point_lookup("SELECT * FROM contract WHERE contract_id = :p0")


def test_mysql_guard_rejects_non_key_where() -> None:
    with pytest.raises(ExecGuardError) as exc:
        assert_mysql_point_lookup("SELECT * FROM contract WHERE status = 'open'")
    assert exc.value.code == "ERR_OLTP_NON_POINT_LOOKUP"


async def _sales_bundle():
    from datetime import date

    from services.core.intent_engine import IntentEngine, IntentRequest
    from services.core.semantic_compiler import CompileInput, SemanticCompiler

    from tests.support import all_scope_user

    security = all_scope_user()
    pipeline = await IntentEngine(use_llm=False).run(
        IntentRequest(
            trace_id="trace-l1-bundle",
            query="2026年10月销售净收入",
            security=security,
            reference_date=date(2026, 11, 15),
        )
    )
    return security, SemanticCompiler().compile(CompileInput.from_pipeline(pipeline))


class _TimeoutExecutor:
    physical_query_count = 0

    async def execute(self, *args, **kwargs) -> ExecutionOutcome:
        return ExecutionOutcome(
            status="TIMEOUT",
            latency_ms=350,
            kill_ack_ms=42,
            engine_query_id="42",
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_gateway_intercepts_l3_without_physical_execution() -> None:
    async def huge_estimate(_bundle):
        return QueryEstimate(scan_rows=5_000_000_000, source="STATIC")

    gateway = ExecutionGateway(
        cache=InMemorySemanticCache(),
        singleflight=SingleFlight(),
        estimate_provider=huge_estimate,
        explain_enabled=False,
    )
    try:
        security, bundle = await _sales_bundle()
        result = await gateway.execute(bundle, security=security, trace_id="trace-l3-intercept")
        assert result.receipt.status == "L3_ASYNC_OFFERED"
        assert result.receipt.lane == "L3_ASYNC_BATCH"
        assert result.receipt.l3_offer is not None
        assert result.rows == ()
        assert gateway.executor.physical_query_count == 0
    finally:
        await gateway.aclose()


@pytest.mark.asyncio
async def test_gateway_timeout_records_execution_aborted_degradation() -> None:
    async def small_estimate(_bundle):
        return QueryEstimate(scan_rows=100, source="STATIC")

    gateway = ExecutionGateway(
        executor=_TimeoutExecutor(),  # type: ignore[arg-type]
        cache=InMemorySemanticCache(),
        singleflight=SingleFlight(),
        estimate_provider=small_estimate,
        explain_enabled=False,
    )
    try:
        security, bundle = await _sales_bundle()
        result = await gateway.execute(bundle, security=security, trace_id="trace-timeout-receipt")
        assert result.receipt.status == "TIMEOUT"
        assert result.receipt.certification_level == "EXPLORATORY"
        assert "EXECUTION_ABORTED" in result.receipt.degradations
        assert result.receipt.kill_ack_ms == 42
    finally:
        await gateway.aclose()


class _DeliveredExecutor:
    physical_query_count = 0

    async def execute(self, *args, **kwargs) -> ExecutionOutcome:
        return ExecutionOutcome(status="DELIVERED", latency_ms=1)

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_gateway_mysql_scan_limit_raises_403() -> None:
    async def estimate(_bundle):
        return QueryEstimate(scan_rows=250_000, source="EXPLAIN")

    gateway = ExecutionGateway(
        cache=InMemorySemanticCache(),
        singleflight=SingleFlight(),
        estimate_provider=estimate,
        explain_enabled=False,
    )
    try:
        security, bundle = await _sales_bundle()
        mysql_bundle = bundle.model_copy(
            update={
                "sql": "SELECT * FROM contract WHERE contract_id = :p0",
                "parameters": {"p0": "C1"},
                "dialect": "mysql",
                "engine_id": "mysql_oltp_local",
            }
        )
        with pytest.raises(ExecGuardError) as exc:
            await gateway.execute(mysql_bundle, security=security, trace_id="trace-mysql-reject")
        assert exc.value.code == "ERR_OLTP_SCAN_LIMIT_EXCEEDED"
    finally:
        await gateway.aclose()


@pytest.mark.asyncio
async def test_estimate_unavailable_routes_l2_not_l1() -> None:
    async def none_estimate(_bundle):
        return None

    gateway = ExecutionGateway(
        executor=_DeliveredExecutor(),  # type: ignore[arg-type]
        cache=InMemorySemanticCache(),
        singleflight=SingleFlight(),
        estimate_provider=none_estimate,
        explain_enabled=True,
    )
    try:
        security, bundle = await _sales_bundle()
        result = await gateway.execute(bundle, security=security, trace_id="trace-no-estimate")
        assert result.receipt.lane == "L2_HEAVY_FEDERATED"
    finally:
        await gateway.aclose()
