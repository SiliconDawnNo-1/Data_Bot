"""API 层统一错误模型与 HTTP 映射。

所有错误都有稳定 ``error_code``（前端可直接分支），并在 SSE 流中降级为
:class:`contracts.events_and_sse.ErrorFrame`，严禁返回 500 裸栈。
"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 400,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable
        self.details = details or {}

    def payload(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


class AuthError(ApiError):
    """零信任鉴权失败（401/403/400 由具体错误码决定）。"""


__all__ = ["ApiError", "AuthError"]
