"""L1：[P1] ext_user_memory 记忆四维隔离、转岗失效与背压预热（纯内存）。"""

from __future__ import annotations

from contracts.extension_dto import ExtensionQueryResult
from contracts.intent_dsl_v3 import canonical_plan_hash
from services.core.semantic_compiler import default_catalog
from services.extensions.ext_user_memory import InMemoryMemoryRepository, UserMemoryProvider

from tests.support import all_scope_user, anchor, candidate, fake_receipt, metric_plan, scoped_user

SALES = "metric://sales/net_revenue@v1"


class FakeQueryEngine:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def compile_and_execute(self, *, plan, security, trace_id):
        self.calls.append(
            {"plan_type": plan.plan_type, "rls": security.rls_scope_hash, "trace_id": trace_id}
        )
        return ExtensionQueryResult(
            receipt=fake_receipt(trace_id=trace_id, user_id=security.user_id),
            columns=("metric_uri", "value_0"),
            rows=((SALES, 12_500_000.0),),
        )


def _plan_dict() -> dict:
    catalog = default_catalog()
    plan = metric_plan(
        catalog,
        candidates=[candidate(catalog, "mc_1", SALES)],
        time_anchor=anchor(),
    )
    return plan.model_dump(mode="json")


def _provider(engine: FakeQueryEngine | None = None, *, min_hits: int = 1) -> UserMemoryProvider:
    return UserMemoryProvider(
        InMemoryMemoryRepository(),
        engine or FakeQueryEngine(),
        half_life_days=14,
        max_context_tokens=400,
        watch_min_hits=min_hits,
        prewarm_max_templates=5,
        prewarm_concurrency=2,
    )


async def test_watch_template_recorded_and_scoped_to_user() -> None:
    provider = _provider()
    east = scoped_user()
    plan = _plan_dict()
    event = {
        "tenant_id": east.tenant_id,
        "user_id": east.user_id,
        "rls_scope_hash": east.rls_scope_hash,
        "clearance": east.sensitivity_clearance,
        "canonical_dsl": plan,
        "canonical_dsl_hash": canonical_plan_hash(_plan_adapter(plan)),
        "metric_uris": [SALES],
    }
    await provider.record_query_signal(event)

    pack = await provider.fetch_context_pack(east)
    assert pack.user_id == east.user_id
    assert pack.rls_scope_hash == east.rls_scope_hash
    assert len(pack.items) >= 1
    assert any(item.kind == "WATCH_TEMPLATE" for item in pack.items)

    # 同租户不同用户 / 不同大区：零记忆泄漏
    south = scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",))
    south_pack = await provider.fetch_context_pack(south)
    assert south_pack.items == ()
    ceo_pack = await provider.fetch_context_pack(all_scope_user())
    assert ceo_pack.items == ()


async def test_invalidate_user_scope_deactivates_after_transfer() -> None:
    provider = _provider()
    east = scoped_user()
    plan = _plan_dict()
    await provider.record_query_signal(
        {
            "tenant_id": east.tenant_id,
            "user_id": east.user_id,
            "rls_scope_hash": east.rls_scope_hash,
            "clearance": east.sensitivity_clearance,
            "canonical_dsl": plan,
            "canonical_dsl_hash": canonical_plan_hash(_plan_adapter(plan)),
            "metric_uris": [],
        }
    )
    assert (await provider.fetch_context_pack(east)).items

    removed = await provider.invalidate_user_scope(east.user_id, east.rls_scope_hash)
    assert removed >= 1
    assert (await provider.fetch_context_pack(east)).items == ()


async def test_prewarm_uses_owner_scope_and_never_leaks() -> None:
    engine = FakeQueryEngine()
    provider = _provider(engine, min_hits=1)
    east = scoped_user()
    plan = _plan_dict()
    await provider.record_query_signal(
        {
            "tenant_id": east.tenant_id,
            "user_id": east.user_id,
            "rls_scope_hash": east.rls_scope_hash,
            "clearance": east.sensitivity_clearance,
            "canonical_dsl": plan,
            "canonical_dsl_hash": canonical_plan_hash(_plan_adapter(plan)),
            "metric_uris": [],
        }
    )
    warmed = await provider.prewarm_templates(east)
    assert warmed == 1
    assert len(engine.calls) == 1
    # 预热以东区自己的安全上下文编译执行（缓存键含 rls_scope_hash → 南区天然 miss）
    assert engine.calls[0]["rls"] == east.rls_scope_hash


async def test_prewarm_respects_backpressure() -> None:
    provider = _provider(min_hits=1)
    # 模拟已有预热在途，达到并发上限直接跳过
    provider._prewarm_active = provider._prewarm_concurrency  # noqa: SLF001
    assert await provider.prewarm_templates(scoped_user()) == 0


def _plan_adapter(plan_dict: dict):
    from contracts.intent_dsl_v3 import CanonicalQueryPlan
    from pydantic import TypeAdapter

    return TypeAdapter(CanonicalQueryPlan).validate_python(plan_dict)
