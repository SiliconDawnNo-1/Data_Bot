"""M7 / L4 性能基线：50 并发 KPI 卡片、每日快照、L0 缓存与 L1 冷查 P95。

硬门禁（roadmap Milestone 7）：

- KPI 卡片（50 并发）P95 < 100ms
- 每日快照（50 并发）P95 < 120ms
- L0 缓存（50 并发）P95 < 200ms
- L1 冷查 P95 < 3.5s

所有测量都走真实 CambriX（PG / Redis / Doris），不做 Mock 自嗨。
"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import httpx
import pytest
from services.core.api.app import create_app
from services.core.semantic_compiler import CompileInput, SemanticCompiler, default_catalog
from services.runtime import build_services

from tests.support import all_scope_user, anchor, candidate, grounding, metric_plan

pytestmark = [pytest.mark.cambrix, pytest.mark.l4]

SALES = "metric://sales/net_revenue@v1"
CONCURRENCY = 50


def _headers(user: str, trace_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer dev:{user}",
        "X-Tenant-Id": "default",
        "X-Request-Id": trace_id,
        "Idempotency-Key": f"idem-{trace_id}",
    }


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def _card_dsl() -> dict[str, Any]:
    catalog = default_catalog()
    plan = metric_plan(
        catalog,
        candidates=[candidate(catalog, "mc_1", SALES, score=5.0)],
        time_anchor=anchor(),
    )
    return plan.model_dump(mode="json")


async def _concurrent_get(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], count: int = CONCURRENCY
) -> list[float]:
    latencies: list[float] = []

    async def one() -> None:
        started = time.perf_counter()
        response = await client.get(url, headers=headers)
        latencies.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text

    await asyncio.gather(*(one() for _ in range(count)))
    return latencies


@pytest.fixture
async def perf_runtime():
    services, gateway, pool, redis, flags, _ = await build_services(use_llm=False)
    await gateway.cache.clear_namespace()
    app = create_app(services)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=120) as client:
        yield client, gateway, services
    await gateway.aclose()
    await redis.aclose()
    await pool.close()


async def test_kpi_card_50_concurrent_p95_under_100ms(perf_runtime) -> None:
    client, _, _ = perf_runtime
    created = await client.post(
        "/api/v1/kpi-cards",
        headers=_headers("u_exec_ceo", "l4-kpi-create-001"),
        json={"title": "L4 净收入卡片", "metric_dsl": _card_dsl()},
    )
    assert created.status_code == 200, created.text
    card_id = created.json()["card_id"]
    refreshed = await client.post(
        f"/api/v1/kpi-cards/{card_id}/refresh",
        headers=_headers("u_exec_ceo", "l4-kpi-refresh-001"),
        json={},
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["metric_value"] == pytest.approx(12_500_000.0)

    # 预热连接池后再测 50 并发（P95 是对稳定态读路径的 SLA，不是冷启动）
    for _ in range(5):
        await client.get("/api/v1/kpi-cards", headers=_headers("u_exec_ceo", "l4-kpi-warm-001"))
    latencies = await _concurrent_get(
        client, "/api/v1/kpi-cards", _headers("u_exec_ceo", "l4-kpi-list-001")
    )
    p95 = _p95(latencies)
    print(f"\nKPI cards 50 concurrent P95={p95 * 1000:.1f}ms")
    assert p95 < 0.100


async def test_daily_snapshot_50_concurrent_p95_under_120ms(perf_runtime) -> None:
    client, _, _ = perf_runtime
    created = await client.post(
        "/api/v1/subscriptions/kpi",
        headers=_headers("u_exec_ceo", "l4-snap-sub-001"),
        json={
            "sub_name": "L4 每日快照",
            "domain_id": "sales",
            "subscribed_dsls": [_card_dsl()],
            "schedule_cron": "30 7 * * *",
        },
    )
    assert created.status_code == 200, created.text
    subscription_id = created.json()["subscription_id"]
    run = await client.post(
        f"/api/v1/subscriptions/kpi/{subscription_id}/run",
        headers=_headers("u_exec_ceo", "l4-snap-run-001"),
        json={"biz_date": "2026-10-31"},
    )
    assert run.status_code == 200, run.text
    assert run.json()["run_status"] == "SUCCESS", run.text

    url = f"/api/v1/subscriptions/kpi/{subscription_id}/snapshots?biz_date=2026-10-31"
    for _ in range(5):
        await client.get(url, headers=_headers("u_exec_ceo", "l4-snap-warm-001"))
    latencies = await _concurrent_get(client, url, _headers("u_exec_ceo", "l4-snap-read-001"))
    p95 = _p95(latencies)
    print(f"Daily snapshots 50 concurrent P95={p95 * 1000:.1f}ms")
    assert p95 < 0.120


async def test_l0_cache_50_concurrent_p95_under_200ms(perf_runtime) -> None:
    _, gateway, _ = perf_runtime
    catalog = default_catalog()
    user = all_scope_user()
    plan = metric_plan(
        catalog, candidates=[candidate(catalog, "mc_1", SALES)], time_anchor=anchor()
    )
    bundle = SemanticCompiler(catalog=catalog).compile(
        CompileInput(
            plan=plan,
            security=user,
            grounding=grounding(metrics=[candidate(catalog, "mc_1", SALES)]),
            anchors=(anchor(),),
        )
    )
    warm = await gateway.execute(bundle, security=user, trace_id="l4-l0-warm-0001")
    assert warm.rows

    latencies: list[float] = []

    async def one(index: int) -> None:
        started = time.perf_counter()
        result = await gateway.execute(bundle, security=user, trace_id=f"l4-l0-{index:03d}")
        latencies.append(time.perf_counter() - started)
        assert result.receipt.status == "DELIVERED"

    await asyncio.gather(*(one(index) for index in range(CONCURRENCY)))
    p95 = _p95(latencies)
    print(f"L0 cache 50 concurrent P95={p95 * 1000:.1f}ms")
    assert p95 < 0.200


async def test_l1_cold_query_p95_under_3500ms(perf_runtime) -> None:
    _, gateway, _ = perf_runtime
    catalog = default_catalog()
    compiler = SemanticCompiler(catalog=catalog)
    user = all_scope_user()
    latencies: list[float] = []
    for day in range(1, 13):
        date_value = f"2026-10-{day:02d}"
        time_anchor = anchor(start=date_value, end=date_value, grain="DAY")
        plan = metric_plan(
            catalog,
            candidates=[candidate(catalog, "mc_1", SALES)],
            time_anchor=time_anchor,
        )
        bundle = compiler.compile(
            CompileInput(
                plan=plan,
                security=user,
                grounding=grounding(metrics=[candidate(catalog, "mc_1", SALES)]),
                anchors=(time_anchor,),
            )
        )
        started = time.perf_counter()
        result = await gateway.execute(bundle, security=user, trace_id=f"l4-l1-{day:03d}")
        latencies.append(time.perf_counter() - started)
        assert result.receipt.status == "DELIVERED"
    p95 = _p95(latencies)
    print(f"L1 cold scan P95={p95 * 1000:.1f}ms (n={len(latencies)})")
    assert p95 < 3.5
