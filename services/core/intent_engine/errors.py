"""意图引擎稳定错误码（API 层直接映射 HTTP 状态码）。"""

from __future__ import annotations


class IntentEngineError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 400,
        guidance: dict | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status
        self.guidance = guidance or {}


__all__ = ["IntentEngineError"]
