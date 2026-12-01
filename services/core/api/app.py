"""C1 FastAPI 零信任网关：Bootstrap / 问数 SSE / 取消 / 反馈。

路由只做三件事：鉴权（``Authenticator``）→ 契约校验（Pydantic 封闭 Schema）
→ 委托编排器（``QueryOrchestrator``）。所有业务分支、降级与凭证都在编排器内，
保证「关闭全部 7 个插件时主干 100% 正常返回结果与数字凭证」。

SSE 头显式关闭代理缓冲（``X-Accel-Buffering: no``），否则本地反向代理会把流攒成一坨。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.background import BackgroundTask

from services.core.config import FeatureFlags, feature_flags, repo_root

from .auth import Authenticator, AuthResult
from .errors import ApiError
from .feedback import FeedbackWriter
from .orchestrator import QueryContext, QueryOrchestrator
from .schemas import (
    BootstrapResponse,
    BootstrapUser,
    CancelResponse,
    ChatQueryRequest,
    ExecutionDetailResponse,
    FeedbackAcceptedResponse,
    QueryFeedbackRequest,
)
from .sse import sse_stream

_SSE_EVENTS = (
    "trace_step",
    "clarification_card",
    "skill_slot_card",
    "table_payload",
    "chart_spec",
    "attribution_card",
    "data_receipt",
    "done",
    "error",
)

_SUGGESTED_QUERIES = (
    "销售部2026年10月各销售大区净收入",
    "2026年11月财务口径净收入",
    "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？",
)


@dataclass
class ApiServices:
    authenticator: Authenticator
    orchestrator: QueryOrchestrator
    store: Any
    cancel_registry: Any
    feedback: FeedbackWriter
    flags: FeatureFlags | None = None
    profile: str = "local_lite"
    #: 增强插件自带的 APIRouter（由组合根装配并注入，Core 不 import 扩展实现）
    extension_routers: tuple[Any, ...] = ()


def _services(request: Request) -> ApiServices:
    return request.app.state.services  # type: ignore[no-any-return]


async def _authenticate(request: Request, *, require_idempotency: bool) -> AuthResult:
    services = _services(request)
    return await services.authenticator.authenticate(
        authorization=request.headers.get("authorization"),
        tenant_header=request.headers.get("x-tenant-id"),
        request_id=request.headers.get("x-request-id"),
        idempotency_key=request.headers.get("idempotency-key"),
        require_idempotency=require_idempotency,
    )


def _validation_error(exc: ValidationError) -> ApiError:
    return ApiError(
        "ERR_INVALID_REQUEST_BODY",
        "请求体不符合契约（禁止透传身份/权限字段）",
        http_status=422,
        details={
            "errors": [
                {"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]}
                for error in exc.errors(include_url=False)
            ]
        },
    )


def _parse_chat_body(body: Any) -> ChatQueryRequest:
    try:
        return ChatQueryRequest.model_validate(body)
    except ValidationError as exc:
        raise _validation_error(exc) from exc


def _parse_feedback_body(body: Any) -> QueryFeedbackRequest:
    try:
        return QueryFeedbackRequest.model_validate(body)
    except ValidationError as exc:
        raise _validation_error(exc) from exc


def create_app(
    services: ApiServices | None = None,
    *,
    lifespan: Any = None,
) -> FastAPI:
    if lifespan is None:

        @asynccontextmanager
        async def _noop(app: FastAPI) -> AsyncIterator[None]:
            yield

        lifespan = _noop
    app = FastAPI(title="Data_Bot Engine", version="0.1.0", lifespan=lifespan)

    if services is not None:
        app.state.services = services
        for router in services.extension_routers:
            app.include_router(router)
        app.state.extension_routers_mounted = True

    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(exc.payload(), status_code=exc.http_status)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/workbench/bootstrap", response_model=BootstrapResponse)
    async def bootstrap(request: Request) -> BootstrapResponse:
        auth = await _authenticate(request, require_idempotency=False)
        services = _services(request)
        flags = services.flags or feature_flags()
        user = auth.security
        scope = user.rls_org_scope
        return BootstrapResponse(
            user=BootstrapUser(
                user_id=user.user_id,
                tenant_id=user.tenant_id,
                primary_dept_id=user.primary_dept_id,
                primary_domain_id=user.primary_domain_id,
                secondary_domains=user.secondary_domains,
                sensitivity_clearance=user.sensitivity_clearance,
                scope_mode=scope.scope_mode,
                region_codes=tuple(scope.region_codes),
            ),
            profile=services.profile,
            enabled_intents=tuple(flags.intent_surface.v1_enabled_intents),
            enabled_extensions=tuple(
                name for name, ext in flags.extensions.items() if ext.enabled
            ),
            suggested_queries=_SUGGESTED_QUERIES,
            sse_events=_SSE_EVENTS,
        )

    @app.post("/api/v1/chat/queries")
    async def chat_queries(request: Request) -> StreamingResponse:
        auth = await _authenticate(request, require_idempotency=True)
        try:
            body = await request.json()
        except ValueError as exc:
            raise ApiError("ERR_INVALID_JSON", "请求体必须是合法 JSON", http_status=400) from exc
        payload = _parse_chat_body(body)
        services = _services(request)
        # RT-09：未知权重键属于请求契约错误，必须在建立 SSE 之前返回 HTTP 400
        services.orchestrator.precheck_weight_keys(payload.query)
        ctx = QueryContext(
            trace_id=auth.trace_id,
            security=auth.security,
            session_id=payload.session_id,
            query=payload.query,
            idempotency_key=auth.idempotency_key,
            clarification_answers=payload.clarification_answers,
            reference_date=payload.reference_date,
        )
        run = await services.orchestrator.begin(ctx)
        return StreamingResponse(
            sse_stream(services.orchestrator.stream(run)),
            media_type="text/event-stream",
            background=BackgroundTask(services.orchestrator.reclaim, run),
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/executions/{trace_id}", response_model=ExecutionDetailResponse)
    async def get_execution(trace_id: str, request: Request) -> ExecutionDetailResponse:
        """只读执行诊断：状态、车道、Gate 结果、降级码与凭证（仅 trace 属主可见）。"""
        auth = await _authenticate(request, require_idempotency=False)
        services = _services(request)
        status = await services.store.get_status(trace_id, tenant_id=auth.tenant_id)
        if status is None or status.user_id != auth.security.user_id:
            raise ApiError("ERR_TRACE_NOT_FOUND", "执行记录不存在", http_status=404)
        return ExecutionDetailResponse(
            trace_id=status.trace_id,
            tenant_id=status.tenant_id,
            user_id=status.user_id,
            fsm_final_state=status.fsm_final_state,
            created_at=status.created_at,
            raw_user_query=status.raw_user_query,
            execution_latency_ms=status.execution_latency_ms,
            routed_lane=status.routed_lane,
            step4_disambiguation_state=status.step4_disambiguation_state,
            gate1_dsl_schema_pass=status.gate1_dsl_schema_pass,
            gate2_static_algebra_pass=status.gate2_static_algebra_pass,
            gate3_backtrans_score=status.gate3_backtrans_score,
            gate4_sanity_guard_pass=status.gate4_sanity_guard_pass,
            degradations=status.degradations,
            lineage_receipt=status.lineage_receipt,
            heartbeat_at=status.heartbeat_at,
            finished_at=status.finished_at,
        )

    @app.post("/api/v1/executions/{trace_id}/cancel", response_model=CancelResponse)
    async def cancel_execution(trace_id: str, request: Request) -> CancelResponse:
        auth = await _authenticate(request, require_idempotency=True)
        services = _services(request)
        status = await services.store.get_status(trace_id, tenant_id=auth.tenant_id)
        if status is None or status.user_id != auth.security.user_id:
            # 他人 trace 与不存在统一 404，避免枚举存在性
            raise ApiError("ERR_TRACE_NOT_FOUND", "执行记录不存在", http_status=404)
        if services.cancel_registry.cancel(tenant_id=auth.tenant_id, trace_id=trace_id):
            return CancelResponse(trace_id=trace_id, cancellation_requested=True)
        raise ApiError(
            "ERR_TRACE_NOT_RUNNING",
            f"执行已处于终态 {status.fsm_final_state}，无需取消",
            http_status=409,
        )

    @app.post("/api/v1/executions/{trace_id}/feedback", response_model=FeedbackAcceptedResponse)
    async def submit_feedback(trace_id: str, request: Request) -> FeedbackAcceptedResponse:
        auth = await _authenticate(request, require_idempotency=True)
        try:
            body = await request.json()
        except ValueError as exc:
            raise ApiError("ERR_INVALID_JSON", "请求体必须是合法 JSON", http_status=400) from exc
        payload = _parse_feedback_body(body)
        services = _services(request)
        status = await services.store.get_status(trace_id, tenant_id=auth.tenant_id)
        if status is None or status.user_id != auth.security.user_id:
            # 他人 trace 与不存在统一 404，避免枚举存在性
            raise ApiError("ERR_TRACE_NOT_FOUND", "执行记录不存在", http_status=404)
        feedback_id = await services.feedback.write(
            tenant_id=auth.tenant_id,
            trace_id=trace_id,
            trace_created_at=status.created_at,
            user_id=auth.security.user_id,
            rating=payload.rating,
            reason_code=payload.reason_code,
            comment=payload.comment,
        )
        return FeedbackAcceptedResponse(feedback_id=feedback_id, trace_id=trace_id)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
        return JSONResponse(
            {
                "error_code": "ERR_INTERNAL",
                "message": "服务内部错误",
                "retryable": False,
                "details": {},
            },
            status_code=500,
        )

    console_dir = repo_root() / "web_console"
    if console_dir.is_dir():
        app.mount("/console", StaticFiles(directory=console_dir, html=True), name="console")

        @app.get("/", include_in_schema=False)
        async def _console_redirect() -> RedirectResponse:
            return RedirectResponse(url="/console/")

    return app


__all__ = ["ApiServices", "create_app"]
