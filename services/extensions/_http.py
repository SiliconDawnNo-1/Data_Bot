"""扩展插件 REST 路由共用的轻量 HTTP 助手（严禁 import ``services.core`` 内部）。

鉴权与安全上下文由组合根注入的 ``Authenticator`` 提供；扩展通过
``request.app.state.services`` 鸭子类型访问，不依赖 Core 实现模块（DIP）。
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError


def app_services(request: Request) -> Any:
    return request.app.state.services  # type: ignore[no-any-return]


async def authenticate(request: Request, *, require_idempotency: bool) -> Any:
    """复用网关零信任鉴权；``AuthError`` 由 App 级异常处理器统一映射 401/403/400。"""
    services = app_services(request)
    return await services.authenticator.authenticate(
        authorization=request.headers.get("authorization"),
        tenant_header=request.headers.get("x-tenant-id"),
        request_id=request.headers.get("x-request-id"),
        idempotency_key=request.headers.get("idempotency-key"),
        require_idempotency=require_idempotency,
    )


def extension_enabled(request: Request, name: str) -> bool:
    return bool(app_services(request).flags.extension(name).enabled)


def error_response(
    code: str,
    message: str,
    *,
    status: int,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        {
            "error_code": code,
            "message": message,
            "retryable": retryable,
            "details": details or {},
        },
        status_code=status,
    )


def disabled_response(name: str) -> JSONResponse:
    return error_response(
        "ERR_EXTENSION_DISABLED",
        f"增强插件 {name} 未启用",
        status=503,
        retryable=True,
    )


async def read_json(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = await request.json()
    except ValueError:
        return None, error_response("ERR_INVALID_JSON", "请求体必须是合法 JSON", status=400)
    if not isinstance(body, dict):
        return None, error_response("ERR_INVALID_REQUEST_BODY", "请求体必须是 JSON 对象", status=422)
    return body, None


def validate_body[M: BaseModel](
    model_cls: type[M], payload: dict[str, Any]
) -> tuple[M | None, JSONResponse | None]:
    try:
        return model_cls.model_validate(payload), None
    except ValidationError as exc:
        return None, error_response(
            "ERR_INVALID_REQUEST_BODY",
            "请求体不符合契约",
            status=422,
            details={
                "errors": [
                    {"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]}
                    for error in exc.errors(include_url=False)
                ]
            },
        )


__all__ = [
    "app_services",
    "authenticate",
    "disabled_response",
    "error_response",
    "extension_enabled",
    "read_json",
    "validate_body",
]
