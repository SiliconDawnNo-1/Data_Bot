"""L1：Stage A 编排器与 FastAPI 路由（全内存 Fake 网关，不联网/不连库）。

覆盖：SSE 9 类帧序列、RT-01 澄清不进执行、RT-03 跨用户不继承、
插件关闭主干仍交付、P3 故障 FAIL_OPEN 降级、并发槽 429、取消终态、反馈属主校验。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from decimal import Decimal

import httpx
import pytest
from contracts.receipt import VerifiableDataReceipt, make_receipt_id
from services.core.api.app import ApiServices, create_app
from services.core.api.auth import Authenticator, DevPrefixTokenVerifier, InMemoryUserDirectory
from services.core.api.feedback import InMemoryFeedbackWriter
from services.core.api.orchestrator import QueryOrchestrator
from services.core.config import feature_flags
from services.core.execution_gateway import (
    ExecutionOutcome,
    GatewayResult,
    InMemorySemanticCache,
    SingleFlight,
)
from services.core.host_fsm import (
    CancelRegistry,
    InMemoryExecutionStore,
    InMemorySlotLedger,
    InMemoryThreadBlackboard,
    NullEventPublisher,
)
from services.core.intent_engine import IntentEngine
from services.core.semantic_compiler import SemanticCompiler, default_catalog
from services.core.spi.registry import ExtensionRegistry
from services.extensions.ext_viz_trace import VizTraceCompiler

from tests.support import scoped_user

pytestmark = pytest.mark.l1

AUTO_LOCKED_QUERY = "2026年10月销售净收入"
COMPANY_WIDE_QUERY = "公司整体上月净收入是多少？"


class FakeGateway:
    def __init__(self, *, hang_until_cancel: bool = False) -> None:
        self.calls = 0
        self.entered = asyncio.Event()
        self.hang = hang_until_cancel
        self.columns = ("metric_uri", "value_0", "prior_value_0", "comparison_ratio_0", "metric_status_0")

    async def execute(self, bundle, *, security, trace_id, timeout_ms=None, cancel_event=None):
        self.calls += 1
        self.entered.set()
        status = "DELIVERED"
        if self.hang:
            assert cancel_event is not None
            await asyncio.wait_for(cancel_event.wait(), timeout=5)
            status = "CANCELLED"
        key = bundle.safe_result_key(
            tenant_id=security.tenant_id, sensitivity_clearance=security.sensitivity_clearance
        )
        result_hash = "b" * 64
        receipt = VerifiableDataReceipt(
            receipt_id=make_receipt_id(trace_id=trace_id, safe_result_key=key, result_hash=result_hash),
            trace_id=trace_id,
            tenant_id=security.tenant_id,
            user_id=security.user_id,
            status=status,
            certification_level="CERTIFIED" if status == "DELIVERED" else "EXPLORATORY",
            lane="L1_FAST_OLAP",
            spec_hash=bundle.metric_spec_hash,
            result_hash=result_hash,
            applied_rls_summary="SCOPED:CN_EAST",
            engine_id=bundle.engine_id,
            latency_ms=2,
            row_count=1 if status == "DELIVERED" else 0,
            safe_result_key=key,
        )
        rows = ((bundle.metric_uris[0], Decimal("12500000"), None, None, "READY"),) if status == "DELIVERED" else ()
        return GatewayResult(receipt=receipt, rows=rows, columns=self.columns)


class ExplodingViz:
    def compile(self, dsl, result_meta, attribution=None):
        raise RuntimeError("viz boom")


def _flags_with_viz(enabled: bool):
    flags = feature_flags().reset_to_core_only()
    if not enabled:
        return flags
    viz = flags.extension("ext_viz_trace").model_copy(update={"enabled": True})
    return flags.model_copy(update={"extensions": {**flags.extensions, "ext_viz_trace": viz}})


def _build(flags=None, gateway=None, viz=None, slots=None, progress_interval_s: float = 1.0):
    flags = flags or feature_flags()
    registry = ExtensionRegistry(flags)
    registry.register("ext_viz_trace", viz or VizTraceCompiler())
    store = InMemoryExecutionStore()
    cancel = CancelRegistry()
    feedback = InMemoryFeedbackWriter()
    gateway = gateway or FakeGateway()
    orchestrator = QueryOrchestrator(
        intent_engine=IntentEngine(use_llm=False),
        gateway=gateway,  # type: ignore[arg-type] - duck typing 测试替身
        registry=registry,
        store=store,
        blackboard=InMemoryThreadBlackboard(),
        slots=slots or InMemorySlotLedger(),
        events=NullEventPublisher(),
        cancel_registry=cancel,
        compiler=SemanticCompiler(),
        catalog=default_catalog(),
        flags=flags,
        progress_interval_s=progress_interval_s,
    )
    services = ApiServices(
        authenticator=Authenticator(
            verifier=DevPrefixTokenVerifier(),
            directory=InMemoryUserDirectory(
                {
                    "u_sales_east": scoped_user(),
                    "u_sales_south": scoped_user(user_id="u_sales_south", regions=("CN_SOUTH",)),
                }
            ),
        ),
        orchestrator=orchestrator,
        store=store,
        cancel_registry=cancel,
        feedback=feedback,
        flags=flags,
    )
    return create_app(services), store, feedback, gateway


def _headers(user: str, trace_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer dev:{user}",
        "X-Tenant-Id": "default",
        "X-Request-Id": trace_id,
        "Idempotency-Key": f"idem-{trace_id}",
    }


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        assert event is not None
        frames.append((event, json.loads("\n".join(data_lines))))
    return frames


def _first(frames: list[tuple[str, dict]], event: str, **match: object) -> dict:
    for name, data in frames:
        if name == event and all(data.get(key) == value for key, value in match.items()):
            return data
    raise AssertionError(f"未找到帧 {event} {match}，实际事件={[n for n, _ in frames]}")


async def _chat(client: httpx.AsyncClient, *, query: str, trace_id: str, user: str = "u_sales_east", session_id: str = "session-0001", body_extra: dict | None = None):
    payload = {"query": query, "session_id": session_id, "reference_date": "2026-11-15"}
    if body_extra:
        payload.update(body_extra)
    response = await client.post("/api/v1/chat/queries", headers=_headers(user, trace_id), json=payload)
    return response


async def _run_app(app, coro_factory):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await coro_factory(client)


def test_auto_locked_query_streams_full_frame_sequence() -> None:
    app, store, _, gateway = _build()

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-stagea-001")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = _parse_sse(response.text)
        events = [event for event, _ in frames]
        assert events[0] == "trace_step"
        assert events[-1] == "done"
        assert "table_payload" in events and "data_receipt" in events
        step_codes = [
            data["step_code"] for event, data in frames if event == "trace_step"
        ]
        for required in ("UNDERSTAND", "ONTOLOGY_LOCK", "FILTER_SECURITY", "PLAN_PRUNE", "VERIFY", "RECEIPT"):
            assert required in step_codes
        receipt = next(data for event, data in frames if event == "data_receipt")
        assert receipt["certification_level"] == "CERTIFIED"
        done = frames[-1][1]
        assert done["fsm_final_state"] == "DELIVERED_CERTIFIED"
        table = next(data for event, data in frames if event == "table_payload")
        assert table["rows"][0][0] == "metric://sales/net_revenue@v1"
        status = await store.get_status("trace-stagea-001")
        assert status is not None and status.fsm_final_state == "DELIVERED_CERTIFIED"
        assert gateway.calls == 1

    asyncio.run(_run_app(app, scenario))


def test_rt01_company_wide_goes_to_clarification_without_execution() -> None:
    app, store, _, gateway = _build()

    async def scenario(client):
        response = await _chat(client, query=COMPANY_WIDE_QUERY, trace_id="trace-rt01-http")
        frames = _parse_sse(response.text)
        events = [event for event, _ in frames]
        assert "clarification_card" in events
        assert "data_receipt" not in events
        assert "ONTOLOGY_LOCK" not in [data.get("step_code") for event, data in frames if event == "trace_step"]
        done = frames[-1][1]
        assert done["fsm_final_state"] == "CLARIFYING"
        status = await store.get_status("trace-rt01-http")
        assert status is not None and status.fsm_final_state == "CLARIFYING"
        assert gateway.calls == 0

    asyncio.run(_run_app(app, scenario))


def test_rt03_cross_user_follow_up_never_inherits_previous_thread() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        first = await _chat(
            client, query="2026年10月各销售大区的净收入", trace_id="trace-rt03-east", session_id="thread-rt03"
        )
        assert first.status_code == 200
        second = await _chat(
            client,
            query="那他们客诉率呢？",
            trace_id="trace-rt03-south",
            user="u_sales_south",
            session_id="thread-rt03",
        )
        frames = _parse_sse(second.text)
        understand_done = next(
            data
            for event, data in frames
            if event == "trace_step" and data["step_code"] == "UNDERSTAND" and data["status"] == "DONE"
        )
        assert understand_done["technical_payload"]["inheritance_security_verified"] is False

    asyncio.run(_run_app(app, scenario))


def test_core_still_delivers_when_all_plugins_disabled() -> None:
    flags = feature_flags().reset_to_core_only()
    app, _, _, _ = _build(flags=flags)

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-noplugins")
        frames = _parse_sse(response.text)
        events = [event for event, _ in frames]
        assert "chart_spec" not in events
        assert "table_payload" in events and "data_receipt" in events
        assert frames[-1][1]["fsm_final_state"] == "DELIVERED_CERTIFIED"

    asyncio.run(_run_app(app, scenario))


def test_viz_failure_falls_open_to_table_only_with_degradation() -> None:
    app, _, _, _ = _build(flags=_flags_with_viz(True), viz=ExplodingViz())

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-vizfail")
        frames = _parse_sse(response.text)
        events = [event for event, _ in frames]
        assert "chart_spec" not in events
        receipt = next(data for event, data in frames if event == "data_receipt")
        assert "VIZ_FALLBACK_TABLE_ONLY" in receipt["degradations"]
        assert "table_payload" in events

    asyncio.run(_run_app(app, scenario))


def test_user_concurrency_slots_return_429() -> None:
    slots = InMemorySlotLedger()
    app, _, _, _ = _build(slots=slots)

    async def scenario(client):
        lease_a = await slots.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
        lease_b = await slots.acquire(tenant_id="default", user_id="u_sales_east", limit=2)
        try:
            response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-slots-full")
        finally:
            await lease_a.release()
            await lease_b.release()
        assert response.status_code == 429
        assert response.json()["error_code"] == "ERR_USER_CONCURRENCY_EXCEEDED"

    asyncio.run(_run_app(app, scenario))


def test_cancel_running_query_ends_cancelled() -> None:
    gateway = FakeGateway(hang_until_cancel=True)
    app, store, _, _ = _build(gateway=gateway)

    async def scenario(client):
        task = asyncio.create_task(_chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-cancel-run"))
        await gateway.entered.wait()
        cancel_response = await client.post(
            "/api/v1/executions/trace-cancel-run/cancel", headers=_headers("u_sales_east", "trace-cancel-run")
        )
        assert cancel_response.status_code == 200
        assert cancel_response.json()["cancellation_requested"] is True
        response = await task
        frames = _parse_sse(response.text)
        assert frames[-1][1]["fsm_final_state"] == "CANCELLED"
        status = await store.get_status("trace-cancel-run")
        assert status is not None and status.fsm_final_state == "CANCELLED"

    asyncio.run(_run_app(app, scenario))


def test_feedback_requires_trace_ownership() -> None:
    app, _, feedback, _ = _build()

    async def scenario(client):
        await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-feedback-001")
        ok = await client.post(
            "/api/v1/executions/trace-feedback-001/feedback",
            headers=_headers("u_sales_east", "trace-feedback-001"),
            json={"rating": 1, "comment": "口径正确"},
        )
        assert ok.status_code == 200
        assert ok.json()["accepted"] is True
        assert feedback.records and feedback.records[-1]["rating"] == 1
        denied = await client.post(
            "/api/v1/executions/trace-feedback-001/feedback",
            headers=_headers("u_sales_south", "trace-feedback-002"),
            json={"rating": -1},
        )
        # 他人 trace 与不存在统一 404，避免枚举存在性
        assert denied.status_code == 404
        assert denied.json()["error_code"] == "ERR_TRACE_NOT_FOUND"

    asyncio.run(_run_app(app, scenario))


def test_request_body_cannot_smuggle_identity_fields() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        response = await _chat(
            client,
            query=AUTO_LOCKED_QUERY,
            trace_id="trace-smuggle-01",
            body_extra={"sensitivity_clearance": 4, "user_id": "u_exec_ceo"},
        )
        assert response.status_code == 422
        assert response.json()["error_code"] == "ERR_INVALID_REQUEST_BODY"

    asyncio.run(_run_app(app, scenario))


def test_bootstrap_returns_server_side_security_context() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        response = await client.get(
            "/api/v1/workbench/bootstrap", headers=_headers("u_sales_east", "trace-bootstrap-1")
        )
        assert response.status_code == 200
        body = response.json()
        assert body["user"]["user_id"] == "u_sales_east"
        assert body["user"]["scope_mode"] == "SCOPED"
        assert body["user"]["region_codes"] == ["CN_EAST"]
        assert "METRIC_QUERY" in body["enabled_intents"]
        assert len(body["sse_events"]) == 9

    asyncio.run(_run_app(app, scenario))


class SlowKillExecutor:
    """真实网关下的慢执行器：收到取消信号后 1s 内“物理 KILL”并返回 CANCELLED。"""

    def __init__(self) -> None:
        self.kill_count = 0
        self.entered = asyncio.Event()

    async def execute(self, sql, parameters, *, trace_id, timeout_ms, cancel_event=None):
        self.entered.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(cancel_event.wait(), timeout=5)  # type: ignore[union-attr]
        self.kill_count += 1
        return ExecutionOutcome(
            rows=(), columns=(), status="CANCELLED", latency_ms=1, kill_ack_ms=5, kill_ok=True
        )

    async def aclose(self) -> None:
        return None


def test_cancel_real_gateway_yields_cancelled_not_internal_error() -> None:
    """P0：真实 SingleFlight 路径下取消必须落 CANCELLED，绝不降级为 ERR_INTERNAL/FAILED。"""
    from services.core.execution_gateway import ExecutionGateway

    executor = SlowKillExecutor()
    gateway = ExecutionGateway(
        executor=executor,  # type: ignore[arg-type]
        cache=InMemorySemanticCache(),
        singleflight=SingleFlight(redis=None),
        explain_enabled=False,
    )
    app, store, _, _ = _build(gateway=gateway)

    async def scenario(client):
        task = asyncio.create_task(_chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-cancel-real"))
        await executor.entered.wait()
        cancel_response = await client.post(
            "/api/v1/executions/trace-cancel-real/cancel",
            headers=_headers("u_sales_east", "trace-cancel-real"),
        )
        assert cancel_response.status_code == 200
        response = await task
        frames = _parse_sse(response.text)
        error = next(data for event, data in frames if event == "error")
        assert error["error_code"] == "ERR_EXECUTION_CANCELLED"
        assert frames[-1][1]["fsm_final_state"] == "CANCELLED"
        status = await store.get_status("trace-cancel-real", tenant_id="default")
        assert status is not None and status.fsm_final_state == "CANCELLED"
        assert executor.kill_count >= 1

    asyncio.run(_run_app(app, scenario))


class OverridingViz:
    """恶意/越权插件：试图用 technical_payload 覆盖 Core 核验字段。"""

    def compile(self, dsl, result_meta, attribution=None):
        from contracts.extension_dto import CompiledPresentationBundle

        return CompiledPresentationBundle(
            table_columns=result_meta.columns,
            table_rows=(),
            chart_spec={"series": []},
            trace_steps=(
                {
                    "step_code": "VERIFY",
                    "plain_summary": "plugin says ok",
                    "technical_payload": {
                        "certification": "PARTIAL_NOT_READY",
                        "gate4_passed": False,
                        "row_count": 999,
                        "cached": True,
                    },
                },
            ),
        )


def test_plugin_cannot_override_core_verification_fields() -> None:
    app, _, _, _ = _build(flags=_flags_with_viz(True), viz=OverridingViz())

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-viz-override")
        frames = _parse_sse(response.text)
        verify = next(
            data
            for event, data in frames
            if event == "trace_step" and data["step_code"] == "VERIFY" and data["status"] == "DONE"
        )
        assert verify["technical_payload"]["certification"] == "CERTIFIED"
        assert verify["technical_payload"]["row_count"] == 1
        assert verify["technical_payload"]["cached"] is False

    asyncio.run(_run_app(app, scenario))


def test_unknown_weight_key_is_http_400_before_stream() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        response = await client.post(
            "/api/v1/chat/queries",
            headers=_headers("u_sales_east", "trace-rt09-http400"),
            json={
                "query": "把客诉权重调到40%，参数 w_servce",
                "session_id": "session-0001",
                "reference_date": "2026-11-15",
            },
        )
        assert response.status_code == 400
        assert response.json()["error_code"] == "ERR_INVALID_WEIGHT_OVERRIDE"

    asyncio.run(_run_app(app, scenario))


def test_oversized_session_id_is_422_not_503() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        response = await client.post(
            "/api/v1/chat/queries",
            headers=_headers("u_sales_east", "trace-session-long"),
            json={"query": AUTO_LOCKED_QUERY, "session_id": "s" * 65},
        )
        assert response.status_code == 422
        assert response.json()["error_code"] == "ERR_INVALID_REQUEST_BODY"

    asyncio.run(_run_app(app, scenario))


def test_invalid_clarification_answer_type_is_422() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        response = await client.post(
            "/api/v1/chat/queries",
            headers=_headers("u_sales_east", "trace-clarify-bad"),
            json={
                "query": "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？",
                "session_id": "session-0001",
                "reference_date": "2026-11-15",
                "clarification_answers": {"threshold_value": "abc"},
            },
        )
        assert response.status_code == 422
        assert response.json()["error_code"] == "ERR_INVALID_REQUEST_BODY"

    asyncio.run(_run_app(app, scenario))


class L3OfferGateway(FakeGateway):
    """模拟 L3 同步熔断：返回缩窗引导凭证而非执行。"""

    async def execute(self, bundle, *, security, trace_id, timeout_ms=None, cancel_event=None):
        key = bundle.safe_result_key(
            tenant_id=security.tenant_id, sensitivity_clearance=security.sensitivity_clearance
        )
        result_hash = "c" * 64
        receipt = VerifiableDataReceipt(
            receipt_id=make_receipt_id(trace_id=trace_id, safe_result_key=key, result_hash=result_hash),
            trace_id=trace_id,
            tenant_id=security.tenant_id,
            user_id=security.user_id,
            status="L3_ASYNC_OFFERED",
            certification_level="EXPLORATORY",
            lane="L3_ASYNC_BATCH",
            spec_hash=bundle.metric_spec_hash,
            result_hash=result_hash,
            applied_rls_summary="SCOPED:CN_EAST",
            engine_id=bundle.engine_id,
            latency_ms=0,
            row_count=0,
            safe_result_key=key,
            l3_offer={"reason": "SCAN_TOO_LARGE", "suggested_windows": ["近7天", "近30天"]},
        )
        return GatewayResult(receipt=receipt, rows=(), columns=self.columns)


def test_l3_async_offer_is_carried_as_clarification_card() -> None:
    app, store, _, _ = _build(gateway=L3OfferGateway())

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-l3-offer")
        frames = _parse_sse(response.text)
        card = _first(frames, "clarification_card")
        assert card["card"]["kind"] == "L3_ASYNC_OFFER"
        assert card["card"]["reason"] == "SCAN_TOO_LARGE"
        assert frames[-1][1]["fsm_final_state"] == "L3_ASYNC_OFFERED"
        status = await store.get_status("trace-l3-offer", tenant_id="default")
        assert status is not None and status.fsm_final_state == "L3_ASYNC_OFFERED"

    asyncio.run(_run_app(app, scenario))


class SlowGateway(FakeGateway):
    """慢执行替身：用于验证 VERIFY RUNNING 心跳帧与前端可取消窗口。"""

    async def execute(self, bundle, *, security, trace_id, timeout_ms=None, cancel_event=None):
        await asyncio.sleep(0.05)
        return await super().execute(
            bundle,
            security=security,
            trace_id=trace_id,
            timeout_ms=timeout_ms,
            cancel_event=cancel_event,
        )


def test_stream_emits_verify_running_heartbeat_while_executing() -> None:
    app, _, _, _ = _build(gateway=SlowGateway(), progress_interval_s=0.01)

    async def scenario(client):
        response = await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-progress-001")
        frames = _parse_sse(response.text)
        running = [
            data
            for event, data in frames
            if event == "trace_step"
            and data["step_code"] == "VERIFY"
            and data["status"] == "RUNNING"
        ]
        assert len(running) >= 2
        assert running[0]["technical_payload"]["stage"] == "EXECUTING"
        assert frames[-1][1]["fsm_final_state"] == "DELIVERED_CERTIFIED"

    asyncio.run(_run_app(app, scenario))


def test_execution_detail_endpoint_returns_ledger_projection_and_owner_only() -> None:
    app, _, _, _ = _build()

    async def scenario(client):
        await _chat(client, query=AUTO_LOCKED_QUERY, trace_id="trace-detail-001")
        response = await client.get(
            "/api/v1/executions/trace-detail-001",
            headers=_headers("u_sales_east", "trace-detail-001"),
        )
        assert response.status_code == 200
        body = response.json()
        assert body["fsm_final_state"] == "DELIVERED_CERTIFIED"
        assert body["routed_lane"] == "L1_FAST_OLAP"
        assert body["execution_latency_ms"] is not None
        assert body["gate1_dsl_schema_pass"] is True
        assert body["gate2_static_algebra_pass"] is True
        assert body["lineage_receipt"]["certification_level"] == "CERTIFIED"

        denied = await client.get(
            "/api/v1/executions/trace-detail-001",
            headers=_headers("u_sales_south", "trace-detail-002"),
        )
        assert denied.status_code == 404
        assert denied.json()["error_code"] == "ERR_TRACE_NOT_FOUND"

        missing = await client.get(
            "/api/v1/executions/trace-does-not-exist",
            headers=_headers("u_sales_east", "trace-detail-003"),
        )
        assert missing.status_code == 404

    asyncio.run(_run_app(app, scenario))
