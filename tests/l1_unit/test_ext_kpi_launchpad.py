"""L1：[P4] ext_kpi_launchpad KPI 卡片登记与 0-LLM 快照刷新（纯内存）。"""

from __future__ import annotations

import pytest
from contracts.extension_dto import ExtensionQueryResult, KpiCardConfigRequest
from services.core.semantic_compiler import default_catalog
from services.extensions.ext_kpi_launchpad import (
    InMemoryKpiCardRepository,
    KpiError,
    KpiLaunchpad,
)

from tests.support import anchor, candidate, fake_receipt, metric_plan, scoped_user

SALES = "metric://sales/net_revenue@v1"


class FakeQueryEngine:
    def __init__(self, *, value: float | None = 12_500_000.0, certification: str = "CERTIFIED") -> None:
        self.calls = 0
        self._value = value
        self._certification = certification

    async def compile_and_execute(self, *, plan, security, trace_id):
        self.calls += 1
        return ExtensionQueryResult(
            receipt=fake_receipt(
                trace_id=trace_id, certification=self._certification, user_id=security.user_id
            ),
            columns=("metric_uri", "value_0"),
            rows=((SALES, self._value),),
        )


def _plan(group_refs: tuple[str, ...] = ()):
    catalog = default_catalog()
    plan = metric_plan(
        catalog,
        candidates=[candidate(catalog, "mc_1", SALES)],
        time_anchor=anchor(),
        group_refs=group_refs,
    )
    return plan


def _request(plan) -> KpiCardConfigRequest:
    return KpiCardConfigRequest(title="销售净收入卡片", metric_dsl=plan.model_dump(mode="json"))


def _launchpad(engine: FakeQueryEngine) -> KpiLaunchpad:
    return KpiLaunchpad(InMemoryKpiCardRepository(metric_domains={SALES: "sales"}), engine)


async def test_upsert_and_refresh_snapshot() -> None:
    engine = FakeQueryEngine()
    launchpad = _launchpad(engine)
    east = scoped_user()

    record = await launchpad.upsert_card_config(_request(_plan()), east)
    assert record.card_id.startswith("kpi_")
    assert record.owner_user_id == east.user_id

    view = await launchpad.refresh_card_snapshot(record.card_id, east, idempotency_key="idem-1")
    assert view.metric_value == pytest.approx(12_500_000.0)
    assert view.certification_level == "CERTIFIED"
    assert engine.calls == 1

    cards = await launchpad.list_visible_cards_with_snapshots(east)
    assert len(cards) == 1 and cards[0].card_id == record.card_id
    assert cards[0].metric_value == pytest.approx(12_500_000.0)


async def test_not_ready_snapshot_has_null_value_never_zero() -> None:
    engine = FakeQueryEngine(value=None, certification="PARTIAL_NOT_READY")
    launchpad = _launchpad(engine)
    east = scoped_user()
    record = await launchpad.upsert_card_config(_request(_plan()), east)
    view = await launchpad.refresh_card_snapshot(record.card_id, east, idempotency_key="idem-2")
    assert view.metric_value is None
    assert view.certification_level == "PARTIAL_NOT_READY"


async def test_unsupported_dsl_rejected() -> None:
    launchpad = _launchpad(FakeQueryEngine())
    with pytest.raises(KpiError) as exc:
        await launchpad.upsert_card_config(_request(_plan(group_refs=("db_1",))), scoped_user())
    assert exc.value.code == "ERR_KPI_CARD_UNSUPPORTED_DSL"


async def test_refresh_only_by_owner() -> None:
    launchpad = _launchpad(FakeQueryEngine())
    east = scoped_user()
    record = await launchpad.upsert_card_config(_request(_plan()), east)
    other = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    with pytest.raises(KpiError) as exc:
        await launchpad.refresh_card_snapshot(record.card_id, other, idempotency_key="idem-3")
    assert exc.value.http_status == 403
