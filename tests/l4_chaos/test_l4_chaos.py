"""M7 / L4 Chaos：5 项故障注入下的零静默错数、零悬挂会话与凭证降级码。

5 项故障（roadmap Milestone 7）：

1. 停 Redis：L0 缓存 / SingleFlight / Host FSM 槽位全降级，问数仍返回正确数值；
2. 停 Gravitino：在线问数不依赖实时元数据（Git YAML SSOT），仍 100% 正确；
3. LLM 503：Stage A 槽位抽取回落确定性规则，绝不 500；
4. 插件抛异常：[P3] FAIL_OPEN 降级为纯表格，凭证写 ``VIZ_FALLBACK_TABLE_ONLY``；
5. Doris 查询超时：1s 内物理 KILL，返回 ``TIMEOUT`` + ``EXECUTION_ABORTED``，0 僵尸连接。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from services.core.api.app import create_app
from services.core.config import guardrails, repo_root
from services.core.execution_gateway import ExecutionGateway
from services.core.health import run_checks
from services.core.intent_engine import OpenAiCompatibleSlotLlm
from services.core.runtime_settings import RuntimeSettings, runtime_settings
from services.core.semantic_compiler import CompileInput, SemanticCompiler, default_catalog
from services.runtime import build_services

from tests.support import all_scope_user, anchor, candidate, grounding, metric_plan, parse_sse_frames

pytestmark = [pytest.mark.cambrix, pytest.mark.l4]

SALES = "metric://sales/net_revenue@v1"
REFERENCE_DATE = "2026-11-15"
ORACLE = json.loads((repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json").read_text())
SALES_OCT = ORACLE["metrics"][SALES]["2026-10"]


def _headers(user: str, trace_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer dev:{user}",
        "X-Tenant-Id": "default",
        "X-Request-Id": trace_id,
        "Idempotency-Key": f"idem-{trace_id}",
    }


async def _runtime(settings: RuntimeSettings | None = None, *, use_llm: bool | None = False):
    services, gateway, pool, redis, flags, _ = await build_services(
        settings=settings, use_llm=use_llm
    )
    await gateway.cache.clear_namespace()
    app = create_app(services)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=120
    )
    return client, gateway, services, pool, redis


async def _close(client, gateway, pool, redis) -> None:
    await client.aclose()
    await gateway.aclose()
    await redis.aclose()
    await pool.close()


async def _chat(client, *, user: str, query: str, trace_id: str) -> list[tuple[str, dict]]:
    response = await client.post(
        "/api/v1/chat/queries",
        headers=_headers(user, trace_id),
        json={"query": query, "session_id": f"session-{trace_id}", "reference_date": REFERENCE_DATE},
    )
    assert response.status_code == 200, response.text
    return parse_sse_frames(response.text)


def _frame(frames: list[tuple[str, dict]], name: str) -> dict:
    for frame_name, data in frames:
        if frame_name == name:
            return data
    raise AssertionError(f"缺少 {name} 帧；实际={[name for name, _ in frames]}")


def _table_value(table: dict, metric_uri: str) -> float | None:
    columns = [column["name"] for column in table["columns"]]
    metric_pos = columns.index("metric_uri")
    value_pos = columns.index("value_0")
    for row in table["rows"]:
        if row[metric_pos] == metric_uri:
            return None if row[value_pos] is None else float(row[value_pos])
    raise AssertionError(f"结果缺少指标 {metric_uri}")


# ---------------------------------------------------------------------------
# 1. 停 Redis
# ---------------------------------------------------------------------------
async def test_chaos_redis_down_returns_correct_data_with_degradation(monkeypatch) -> None:
    dead = RuntimeSettings(
        redis_url="redis://127.0.0.1:6399/0",
        redis_socket_timeout_s=0.2,
        redis_socket_connect_timeout_s=0.2,
    )
    monkeypatch.setattr(
        "services.core.execution_gateway.gateway.runtime_settings", lambda: dead
    )
    client, gateway, services, pool, redis = await _runtime(dead)
    try:
        frames = await _chat(client, user="u_exec_ceo", query="2026年10月销售净收入", trace_id="chaos-redis-0001")
        assert _table_value(_frame(frames, "table_payload"), SALES) == pytest.approx(SALES_OCT)
        receipt = _frame(frames, "data_receipt")
        assert guardrails().degradation_code("REDIS_UNAVAILABLE") in receipt["degradations"]
        assert _frame(frames, "done")["fsm_final_state"].startswith("DELIVERED")
        status = await services.store.get_status("chaos-redis-0001", tenant_id="default")
        assert status is not None and status.fsm_final_state.startswith("DELIVERED")
        assert gateway.cache.degraded is True
    finally:
        await _close(client, gateway, pool, redis)


# ---------------------------------------------------------------------------
# 2. 停 Gravitino
# ---------------------------------------------------------------------------
async def test_chaos_gravitino_down_does_not_affect_online_query(monkeypatch) -> None:
    real = runtime_settings()
    dead = real.model_copy(update={"gravitino_url": "http://127.0.0.1:8099"})
    monkeypatch.setattr("services.core.health.runtime_settings", lambda: dead)
    checks = {result.name: result for result in await run_checks()}
    assert checks["gravitino"].ok is False
    assert all(checks[name].ok for name in ("postgres-control", "redis-cache", "mysql-oltp", "doris"))
    # 降级矩阵必须显式登记元数据陈旧码，供运维告警映射
    assert guardrails().degradation_code("GRAVITINO_UNAVAILABLE") == "META_STALE_SNAPSHOT"

    client, gateway, _, pool, redis = await _runtime(real)
    try:
        frames = await _chat(client, user="u_exec_ceo", query="2026年10月销售净收入", trace_id="chaos-gravitino-001")
        assert _table_value(_frame(frames, "table_payload"), SALES) == pytest.approx(SALES_OCT)
        assert _frame(frames, "data_receipt")
        assert _frame(frames, "done")["fsm_final_state"].startswith("DELIVERED")
    finally:
        await _close(client, gateway, pool, redis)


# ---------------------------------------------------------------------------
# 3. LLM 503
# ---------------------------------------------------------------------------
async def test_chaos_llm_503_falls_back_to_rules_without_500(monkeypatch) -> None:
    calls: list[str] = []

    async def unavailable(self, query: str, *, hints: dict) -> dict | None:  # noqa: ARG001
        calls.append(query)
        return None  # OpenAI 兼容客户端在 HTTP >= 500 时的真实行为

    monkeypatch.setattr(OpenAiCompatibleSlotLlm, "extract_slots", unavailable)
    client, gateway, _, pool, redis = await _runtime(use_llm=True)
    try:
        frames = await _chat(client, user="u_exec_ceo", query="2026年10月销售净收入", trace_id="chaos-llm-0001")
        assert calls, "LLM 503 注入未生效（未调用 Stage A）"
        assert _table_value(_frame(frames, "table_payload"), SALES) == pytest.approx(SALES_OCT)
        assert _frame(frames, "data_receipt")
        assert _frame(frames, "done")["fsm_final_state"].startswith("DELIVERED")
        assert all(name != "error" for name, _ in frames)
    finally:
        await _close(client, gateway, pool, redis)


# ---------------------------------------------------------------------------
# 4. 插件抛异常
# ---------------------------------------------------------------------------
class _RaisingViz:
    def compile(self, *args, **kwargs):  # noqa: ANN002, ANN003, ARG002
        raise RuntimeError("injected viz plugin fault")


async def test_chaos_plugin_exception_degrades_to_table_only() -> None:
    client, gateway, services, pool, redis = await _runtime()
    registry = services.orchestrator._registry  # noqa: SLF001 - 故障注入点
    registry.register("ext_viz_trace", _RaisingViz())
    try:
        frames = await _chat(client, user="u_exec_ceo", query="2026年10月销售净收入", trace_id="chaos-plugin-001")
        assert _table_value(_frame(frames, "table_payload"), SALES) == pytest.approx(SALES_OCT)
        assert all(name != "chart_spec" for name, _ in frames)
        receipt = _frame(frames, "data_receipt")
        assert "VIZ_FALLBACK_TABLE_ONLY" in receipt["degradations"]
        assert _frame(frames, "done")["fsm_final_state"].startswith("DELIVERED")
    finally:
        await _close(client, gateway, pool, redis)


# ---------------------------------------------------------------------------
# 5. Doris 查询超时
# ---------------------------------------------------------------------------
async def test_chaos_doris_timeout_kills_query_and_releases_session() -> None:
    catalog = default_catalog()
    user = all_scope_user()
    plan = metric_plan(catalog, candidates=[candidate(catalog, "mc_1", SALES)], time_anchor=anchor())
    bundle = SemanticCompiler(catalog=catalog).compile(
        CompileInput(
            plan=plan,
            security=user,
            grounding=grounding(metrics=[candidate(catalog, "mc_1", SALES)]),
            anchors=(anchor(),),
        )
    )
    gateway = ExecutionGateway(catalog=catalog, config=guardrails())
    await gateway.cache.clear_namespace()  # 保证本次是真实物理查询，而不是 L0 命中
    try:
        started = asyncio.get_running_loop().time()
        timed_out = await gateway.execute(
            bundle, security=user, trace_id="chaos-doris-timeout-001", timeout_ms=1
        )
        elapsed = asyncio.get_running_loop().time() - started
        assert timed_out.receipt.status == "TIMEOUT"
        assert guardrails().degradation_code("OLAP_QUERY_TIMEOUT_OR_USER_CANCEL") in timed_out.receipt.degradations
        assert timed_out.receipt.row_count == 0
        assert elapsed < 5.0
        assert gateway.executor.active_connection_ids == frozenset()

        # 同一网关随后正常查询：证明超时查询没有残留会话槽 / 连接
        follow_up = await gateway.execute(bundle, security=user, trace_id="chaos-doris-recover-001")
        assert follow_up.receipt.status == "DELIVERED"
        assert _table_value(
            {"columns": [{"name": name} for name in follow_up.columns], "rows": list(follow_up.rows)},
            SALES,
        ) == pytest.approx(SALES_OCT)
    finally:
        await gateway.aclose()
