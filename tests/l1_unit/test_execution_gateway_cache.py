"""M3 L1：三键合一缓存编解码与引用计数 SingleFlight 合并语义（无 DB）。"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from contracts.receipt import (
    Gate4Summary,
    PerMetricWatermarkInfo,
    VerifiableDataReceipt,
)
from services.core.execution_gateway import (
    CachedPayload,
    InMemorySemanticCache,
    SingleFlight,
    SingleFlightCancelled,
    decode_payload,
    encode_payload,
    payload_from_result,
)

pytestmark = pytest.mark.l1


def _receipt() -> VerifiableDataReceipt:
    return VerifiableDataReceipt(
        receipt_id="r" * 32,
        trace_id="trace-cache",
        tenant_id="default",
        user_id="u_sales_east",
        status="DELIVERED",
        certification_level="CERTIFIED",
        lane="L1_FAST_OLAP",
        spec_hash="s" * 64,
        result_hash="h" * 64,
        per_metric_watermarks=(
            PerMetricWatermarkInfo(metric_uri="metric://sales/net_revenue@v1", watermark="2026-11-01", dqc_status="PASSED"),
        ),
        applied_rls_summary="SCOPED:CN_EAST",
        degradations=("MV_PRUNE_FALLBACK",),
        engine_id="doris_local_01",
        latency_ms=12,
        row_count=1,
        safe_result_key="k" * 64,
        gate4=Gate4Summary(passed=True, certification="CERTIFIED"),
    )


def test_payload_roundtrip_preserves_types_and_receipt() -> None:
    payload = payload_from_result(
        _receipt(),
        ("metric_uri", "value_0"),
        (("metric://sales/net_revenue@v1", Decimal("123.450000")),),
    )
    decoded = decode_payload(encode_payload(payload))
    assert decoded.receipt == payload.receipt
    assert decoded.columns == ("metric_uri", "value_0")
    assert decoded.rows[0][1] == pytest.approx(123.45)


@pytest.mark.asyncio
async def test_inmemory_cache_get_set_and_miss() -> None:
    cache = InMemorySemanticCache()
    payload = payload_from_result(_receipt(), ("v",), ((1.0,),))
    assert await cache.get("missing") is None
    await cache.set("k", payload, 60)
    assert (await cache.get("k")) is payload
    assert await cache.clear_namespace() == 1
    assert await cache.get("k") is None


@pytest.mark.asyncio
async def test_singleflight_coalesces_50_concurrent_calls() -> None:
    sf = SingleFlight()
    calls = 0
    started = asyncio.Event()

    async def leader(_cancel: asyncio.Event) -> str:
        nonlocal calls
        calls += 1
        started.set()
        await asyncio.sleep(0.05)
        return "result"

    tasks = [asyncio.create_task(sf.run("same-key", leader)) for _ in range(50)]
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert set(results) == {"result"}


@pytest.mark.asyncio
async def test_singleflight_distinct_keys_not_coalesced() -> None:
    sf = SingleFlight()
    calls = 0

    async def leader(_cancel: asyncio.Event) -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return "x"

    await asyncio.gather(sf.run("k1", leader), sf.run("k2", leader))
    assert calls == 2


@pytest.mark.asyncio
async def test_cancelled_sole_waiter_signals_execution_cancel() -> None:
    sf = SingleFlight()
    observed = asyncio.Event()

    async def leader(cancel: asyncio.Event) -> str:
        await cancel.wait()
        observed.set()
        return "aborted"

    caller_cancel = asyncio.Event()
    task = asyncio.create_task(sf.run("cancel-key", leader, cancel_event=caller_cancel))
    await asyncio.sleep(0.05)
    caller_cancel.set()
    with pytest.raises(SingleFlightCancelled):
        await task
    # 最后一个消费者离开才触发物理取消
    await asyncio.wait_for(observed.wait(), timeout=2)


@pytest.mark.asyncio
async def test_leader_cancel_with_joiner_keeps_shared_execution() -> None:
    sf = SingleFlight()
    release = asyncio.Event()

    async def leader(_cancel: asyncio.Event) -> str:
        await release.wait()
        return "ok"

    leader_cancel = asyncio.Event()
    leader_task = asyncio.create_task(sf.run("shared-key", leader, cancel_event=leader_cancel))
    await asyncio.sleep(0.01)
    joiner_task = asyncio.create_task(sf.run("shared-key", leader))
    await asyncio.sleep(0.01)
    leader_cancel.set()
    with pytest.raises(SingleFlightCancelled):
        await leader_task
    release.set()
    assert await asyncio.wait_for(joiner_task, timeout=2) == "ok"


@pytest.mark.asyncio
async def test_joiner_cancel_does_not_kill_leader() -> None:
    sf = SingleFlight()
    release = asyncio.Event()

    async def leader(_cancel: asyncio.Event) -> str:
        await release.wait()
        return "done"

    leader_task = asyncio.create_task(sf.run("join-key", leader))
    await asyncio.sleep(0.01)
    joiner_cancel = asyncio.Event()
    joiner = asyncio.create_task(sf.run("join-key", leader, cancel_event=joiner_cancel))
    await asyncio.sleep(0.01)
    joiner_cancel.set()
    with pytest.raises(SingleFlightCancelled):
        await joiner
    release.set()
    assert await asyncio.wait_for(leader_task, timeout=2) == "done"


def test_ambiguous_rows_roundtrip_as_json_safe() -> None:
    payload = CachedPayload(
        receipt=_receipt(),
        columns=("d", "n", "b"),
        rows=((date(2026, 10, 1), Decimal("1.5"), None),),
    )
    decoded = decode_payload(encode_payload(payload))
    assert decoded.rows[0][0] == "2026-10-01"
    assert decoded.rows[0][1] == pytest.approx(1.5)
    assert decoded.rows[0][2] is None


def test_safe_result_key_includes_resolved_dimension_identity() -> None:
    """回归：同一 DSL 骨架按不同维度分组时，safe_result_key 必须不同。

    计划里的 ``group_by_dim_refs`` 只是 ``db_1`` 引用，维度身份在 Step 3 grounding；
    若缓存键只看 ``canonical_plan_hash``，"按大区"与"按行业"会串结果（L2 实测抓获）。
    """

    from services.core.semantic_compiler import default_catalog

    from tests.support import (
        all_scope_user,
        anchor,
        candidate,
        compile_plan,
        dim_binding,
        grounding,
        metric_plan,
    )

    catalog = default_catalog()
    sales = "metric://sales/net_revenue@v1"
    candidates = [candidate(catalog, "mc_1", sales)]
    plan = metric_plan(catalog, candidates=candidates, time_anchor=anchor(), group_refs=("db_1",))
    user = all_scope_user()
    region = compile_plan(
        plan,
        security=user,
        ground=grounding(metrics=candidates, dims=[dim_binding("db_1", "dim://sales/sales_region")]),
        anchors=(anchor(),),
    )
    industry = compile_plan(
        plan,
        security=user,
        ground=grounding(metrics=candidates, dims=[dim_binding("db_1", "dim://sales/industry_lvl1")]),
        anchors=(anchor(),),
    )
    assert region.canonical_dsl_hash == industry.canonical_dsl_hash  # 骨架相同
    assert region.safe_result_key(tenant_id="default", sensitivity_clearance=4) != industry.safe_result_key(
        tenant_id="default", sensitivity_clearance=4
    )
    same = compile_plan(
        plan,
        security=user,
        ground=grounding(metrics=candidates, dims=[dim_binding("db_1", "dim://sales/sales_region")]),
        anchors=(anchor(),),
    )
    assert same.safe_result_key(tenant_id="default", sensitivity_clearance=4) == region.safe_result_key(
        tenant_id="default", sensitivity_clearance=4
    )
