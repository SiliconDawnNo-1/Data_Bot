"""L1：[P6] ext_kpi_scheduler 计算期/读取期双期重验与幂等回填（纯内存）。"""

from __future__ import annotations

from datetime import date

import pytest
from contracts.extension_dto import ExtensionQueryResult, KpiSubscriptionRequest
from contracts.security import RlsOrgScope, UserSecurityContext
from services.core.identity import InMemorySecurityContextProvider
from services.core.semantic_compiler import default_catalog
from services.extensions.ext_kpi_scheduler import (
    InMemorySnapshotRepository,
    InMemorySubscriptionRepository,
    KpiScheduler,
    SnapshotAccessDenied,
)

from tests.support import anchor, candidate, fake_receipt, metric_plan, scoped_user

SALES = "metric://sales/net_revenue@v1"


class FakeQueryEngine:
    def __init__(self) -> None:
        self.calls = 0

    async def compile_and_execute(self, *, plan, security, trace_id):
        self.calls += 1
        return ExtensionQueryResult(
            receipt=fake_receipt(trace_id=trace_id, user_id=security.user_id),
            columns=("metric_uri", "value_0"),
            rows=((SALES, 9_800_000.0),),
        )


def _plan_dict() -> dict:
    catalog = default_catalog()
    plan = metric_plan(
        catalog, candidates=[candidate(catalog, "mc_1", SALES)], time_anchor=anchor()
    )
    return plan.model_dump(mode="json")


def _request() -> KpiSubscriptionRequest:
    return KpiSubscriptionRequest(
        sub_name="每日销售净收入",
        domain_id="sales",
        subscribed_dsls=(_plan_dict(),),
    )


def _scheduler(users):
    subs = InMemorySubscriptionRepository()
    snaps = InMemorySnapshotRepository()
    provider = InMemorySecurityContextProvider(users)
    return KpiScheduler(subs, snaps, FakeQueryEngine(), provider), subs, snaps, provider


def _south_transfer() -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id="u_sales_east",
        primary_dept_id="dept_sales_south",
        primary_domain_id="sales",
        sensitivity_clearance=2,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_SOUTH",)),
    )


async def test_run_and_read_snapshot_as_owner() -> None:
    east = scoped_user()
    scheduler, subs, _, _ = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)

    receipt = await scheduler.trigger_subscription_run(record.subscription_id, "2026-10-31", "idem-1")
    assert receipt.run_status == "SUCCESS"

    view = await scheduler.query_snapshot(record.subscription_id, "2026-10-31", east)
    assert view.metric_value == pytest.approx(9_800_000.0)
    assert view.metric_uri == SALES


async def test_read_period_rls_mismatch_refused_after_transfer() -> None:
    east = scoped_user()
    scheduler, _, _, provider = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)
    await scheduler.trigger_subscription_run(record.subscription_id, "2026-10-31", "idem-2")

    # 次日转岗到华南：同一 user_id，不同 rls_scope_hash
    south = _south_transfer()
    provider.set(south)
    with pytest.raises(SnapshotAccessDenied) as exc:
        await scheduler.query_snapshot(record.subscription_id, "2026-10-31", south)
    assert exc.value.code == "ERR_SNAPSHOT_RLS_MISMATCH"


async def test_compute_period_reverify_suspends_departed_user() -> None:
    east = scoped_user()
    scheduler, subs, _, provider = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)

    provider.remove(east.user_id)  # 离职：load_current 返回 None
    receipt = await scheduler.trigger_subscription_run(record.subscription_id, "2026-10-31", "idem-3")
    assert receipt.run_status == "FAILED"
    stored = await subs.get(record.subscription_id)
    assert stored is not None and stored.status == "SUSPENDED_AUTH_REVOKED"


async def test_compute_period_reverify_uses_new_scope_after_transfer() -> None:
    east = scoped_user()
    scheduler, _, snaps, provider = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)
    south = _south_transfer()
    provider.set(south)

    receipt = await scheduler.trigger_subscription_run(record.subscription_id, "2026-11-01", "idem-4")
    assert receipt.run_status == "SUCCESS"
    views = await scheduler.list_snapshots(record.subscription_id, "2026-11-01", south)
    assert views and views[0].metric_value == pytest.approx(9_800_000.0)


async def test_backfill_is_idempotent() -> None:
    east = scoped_user()
    scheduler, _, snaps, _ = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)
    await scheduler.backfill_subscription(record.subscription_id, "2026-10-31", east, max_days=1)
    await scheduler.backfill_subscription(record.subscription_id, "2026-10-31", east, max_days=1)
    rows = await snaps.list(
        tenant_id=east.tenant_id,
        subscription_id=record.subscription_id,
        biz_date=date(2026, 10, 31),
    )
    assert len(rows) == 1  # 重跑覆盖而非写重


async def test_other_user_cannot_read_subscription() -> None:
    east = scoped_user()
    scheduler, _, _, _ = _scheduler({east.user_id: east})
    record = await scheduler.upsert_subscription(_request(), east)
    await scheduler.trigger_subscription_run(record.subscription_id, "2026-10-31", "idem-5")
    other = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    with pytest.raises(SnapshotAccessDenied) as exc:
        await scheduler.query_snapshot(record.subscription_id, "2026-10-31", other)
    assert exc.value.code == "ERR_SUBSCRIPTION_FORBIDDEN"
