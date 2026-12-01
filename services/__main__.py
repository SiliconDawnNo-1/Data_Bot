"""``databot-engine`` 进程入口：``uv run python -m services``（默认 127.0.0.1:8000）。

HTTP 服务只是 v1 的演示与联调入口；关闭全部 7 个插件时，同一条链路仍完整可用。
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import uvicorn
from fastapi import FastAPI

from services.core.api.app import create_app
from services.runtime import build_runtime

LifespanFactory = Callable[[FastAPI], AbstractAsyncContextManager[None]]


def create_lifespan() -> LifespanFactory:
    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        runtime = await build_runtime(app=app)
        app.state.runtime = runtime
        try:
            yield
        finally:
            await runtime.aclose()

    return _lifespan


def build_app() -> FastAPI:
    return create_app(lifespan=create_lifespan())


app = build_app()


def main() -> int:
    host = os.environ.get("DATABOT_API_HOST", "127.0.0.1")
    port = int(os.environ.get("DATABOT_API_PORT", "8000"))
    log_level = os.environ.get("DATABOT_LOG_LEVEL", "info").upper()
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )
    uvicorn.run(app, host=host, port=port, log_level=log_level.lower())
    return 0


if __name__ == "__main__":
    sys.exit(main())
