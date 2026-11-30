"""M3 L3 红队：RT-02 跨区缓存隔离 + 同区 50 并发 SingleFlight 合并为 1 次物理查询。

真实 CambriX Doris + Redis，不依赖 Mock；结果与独立 Oracle 对账。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest
from services.core.config import repo_root
from services.core.execution_gateway import ExecutionGateway
from services.core.intent_engine import IntentEngine, IntentRequest
from services.core.semantic_compiler import CompileInput, SemanticCompiler

from tests.support import all_scope_user, scoped_user

pytestmark = [pytest.mark.cambrix, pytest.mark.l3]

ORACLE = json.loads((repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json").read_text())
SALES = "metric://sales/net_revenue@v1"


async def _bundle(query: str, security):
    pipeline = await IntentEngine(use_llm=False).run(
        IntentRequest(
            trace_id="trace-rt02-intent",
            query=query,
            security=security,
            reference_date=date(2026, 11, 15),
        )
    )
    return SemanticCompiler().compile(CompileInput.from_pipeline(pipeline))


@pytest.fixture
async def gateway():
    gw = ExecutionGateway()
    await gw.cache.clear_namespace()
    yield gw
    await gw.aclose()


async def test_rt02_same_scope_50_concurrent_coalesce_to_one_physical(gateway) -> None:
    east = scoped_user("u_sales_east", regions=("CN_EAST",))
    bundle = await _bundle("2026年10月销售净收入", east)
    gateway.executor.physical_query_count = 0

    results = await asyncio.gather(
        *[
            gateway.execute(bundle, security=east, trace_id=f"trace-rt02-same-{i:03d}")
            for i in range(50)
        ]
    )

    assert gateway.executor.physical_query_count == 1
    values = {round(float(result.rows[0][1]), 6) for result in results}
    assert len(values) == 1
    assert values.pop() > 0
    assert all(result.receipt.status == "DELIVERED" for result in results)
    assert len({result.receipt.safe_result_key for result in results}) == 1
    assert all(result.columns[0] == "metric_uri" for result in results)


async def test_rt02_cross_region_two_keys_two_physical_and_strictly_scoped(gateway) -> None:
    east = scoped_user("u_sales_east", regions=("CN_EAST",))
    south = scoped_user("u_sales_south", regions=("CN_SOUTH",))
    east_bundle = await _bundle("2026年10月销售净收入", east)
    south_bundle = await _bundle("2026年10月销售净收入", south)
    gateway.executor.physical_query_count = 0

    east_result, south_result = await asyncio.gather(
        gateway.execute(east_bundle, security=east, trace_id="trace-rt02-east"),
        gateway.execute(south_bundle, security=south, trace_id="trace-rt02-south"),
    )

    assert east_result.receipt.safe_result_key != south_result.receipt.safe_result_key
    assert gateway.executor.physical_query_count == 2
    east_value = float(east_result.rows[0][1])
    south_value = float(south_result.rows[0][1])
    assert east_value > 0 and south_value > 0
    assert east_value != south_value
    assert abs((east_value + south_value) - ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]) <= 1e-6


async def test_l0_cache_hit_zero_physical_and_current_user_attribution(gateway) -> None:
    east = scoped_user("u_sales_east", regions=("CN_EAST",))
    east_peer = scoped_user("u_sales_east_peer", regions=("CN_EAST",))
    bundle = await _bundle("2026年10月销售净收入", east)
    gateway.executor.physical_query_count = 0

    first = await gateway.execute(bundle, security=east, trace_id="trace-cache-1")
    second = await gateway.execute(bundle, security=east, trace_id="trace-cache-2")
    peer = await gateway.execute(bundle, security=east_peer, trace_id="trace-cache-3")

    assert gateway.executor.physical_query_count == 1
    assert first.receipt.cached is False
    assert second.receipt.cached is True
    assert second.receipt.latency_ms == 0
    assert float(second.rows[0][1]) == pytest.approx(float(first.rows[0][1]), abs=1e-6)
    # 缓存键不含 user_id：同 RLS 范围的他人命中缓存时，凭证归属必须改写为当前用户
    assert peer.receipt.cached is True
    assert peer.receipt.user_id == "u_sales_east_peer"


async def test_rt05_gateway_partial_not_ready_finance_is_null(gateway) -> None:
    ceo = all_scope_user()
    bundle = await _bundle("2026年11月三部门净收入对比", ceo)
    result = await gateway.execute(bundle, security=ceo, trace_id="trace-rt05-gateway")
    by_uri = {row[0]: row for row in result.rows}
    finance = "metric://finance/net_revenue@v1"
    assert by_uri[finance][1] is None
    assert by_uri[finance][-1] == "DATA_NOT_READY"
    assert result.receipt.certification_level == "PARTIAL_NOT_READY"
    assert result.receipt.status == "DELIVERED"
    assert SALES in {wm.metric_uri for wm in result.receipt.per_metric_watermarks}


async def test_redis_unavailable_degrades_without_blocking_delivery() -> None:
    """故障矩阵：Redis 停机 → 缓存/SingleFlight 降级为进程内，主干仍交付并写入降级码。"""
    from redis.asyncio import Redis
    from services.core.config import guardrails
    from services.core.execution_gateway import RedisSemanticCache, SingleFlight

    bad_url = "redis://127.0.0.1:1/0"
    cache = RedisSemanticCache(bad_url, socket_timeout_s=0.2, socket_connect_timeout_s=0.2)
    singleflight = SingleFlight(
        redis=Redis.from_url(
            bad_url, decode_responses=True, socket_timeout=0.2, socket_connect_timeout=0.2
        )
    )
    gateway = ExecutionGateway(cache=cache, singleflight=singleflight, explain_enabled=False)
    try:
        east = scoped_user("u_sales_east", regions=("CN_EAST",))
        bundle = await _bundle("2026年10月销售净收入", east)
        result = await gateway.execute(bundle, security=east, trace_id="trace-redis-down")
        assert result.receipt.status == "DELIVERED"
        assert result.rows and float(result.rows[0][1]) > 0
        assert guardrails().degradation_code("REDIS_UNAVAILABLE") in result.receipt.degradations
    finally:
        await gateway.aclose()


async def test_concurrent_mixed_users_same_scope_keep_own_attribution(gateway) -> None:
    """合并执行共享结果集，但每个调用者的凭证必须归属自己（防身份串号）。"""
    users = [scoped_user(f"u_sales_east_{index}", regions=("CN_EAST",)) for index in range(20)]
    bundle = await _bundle("2026年10月销售净收入", users[0])
    gateway.executor.physical_query_count = 0

    results = await asyncio.gather(
        *[
            gateway.execute(bundle, security=user, trace_id=f"trace-mixed-{index:03d}")
            for index, user in enumerate(users)
        ]
    )

    assert gateway.executor.physical_query_count == 1
    for user, result in zip(users, results, strict=True):
        assert result.receipt.user_id == user.user_id
        assert result.receipt.trace_id.startswith("trace-mixed-")


async def test_bundle_security_scope_mismatch_is_rejected(gateway) -> None:
    from services.core.execution_gateway import ExecGuardError

    east = scoped_user("u_sales_east", regions=("CN_EAST",))
    south = scoped_user("u_sales_south", regions=("CN_SOUTH",))
    east_bundle = await _bundle("2026年10月销售净收入", east)

    with pytest.raises(ExecGuardError) as exc:
        await gateway.execute(east_bundle, security=south, trace_id="trace-mismatch")
    assert exc.value.code == "ERR_RLS_CONTEXT_MISMATCH"


async def test_rt05_receipt_records_data_not_ready_degradation(gateway) -> None:
    from services.core.config import guardrails

    ceo = all_scope_user()
    bundle = await _bundle("2026年11月三部门净收入对比", ceo)
    result = await gateway.execute(bundle, security=ceo, trace_id="trace-rt05-degradation")
    code = guardrails().degradation_code("PARTITION_OR_FINANCE_PERIOD_NOT_READY")
    assert code in result.receipt.degradations
