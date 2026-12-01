"""组合根回归：lifespan 路径必须在 app 创建后补挂扩展路由。

``python -m services`` 先 ``create_app()``，再在 lifespan 里 ``build_runtime(app=app)``；
若只设置 ``app.state.services`` 而不 include_router，KPI/技能/纠偏等扩展 REST 在真实
运行时全部 404（单元测试通常直接 ``create_app(services)``，无法暴露）。
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import APIRouter
from services.core.api.app import create_app
from services.runtime import build_runtime

pytestmark = pytest.mark.l1


async def test_build_runtime_mounts_extension_routers_on_lifespan_app(monkeypatch) -> None:
    router = APIRouter()

    @router.get("/api/v1/_probe/extension-mounted")
    async def probe() -> dict[str, bool]:
        return {"mounted": True}

    services = SimpleNamespace(extension_routers=(router,))

    async def fake_build_services(**kwargs):  # noqa: ANN003, ARG001
        return services, object(), object(), object(), SimpleNamespace(), SimpleNamespace()

    monkeypatch.setattr("services.runtime.build_services", fake_build_services)
    app = create_app()
    runtime = await build_runtime(app=app)
    assert runtime.app is app
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/_probe/extension-mounted")
    assert response.status_code == 200
    assert response.json() == {"mounted": True}


async def test_lifespan_mount_is_idempotent(monkeypatch) -> None:
    router = APIRouter()

    @router.get("/api/v1/_probe/once")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    services = SimpleNamespace(extension_routers=(router,))

    async def fake_build_services(**kwargs):  # noqa: ANN003, ARG001
        return services, object(), object(), object(), SimpleNamespace(), SimpleNamespace()

    monkeypatch.setattr("services.runtime.build_services", fake_build_services)
    app = create_app()
    await build_runtime(app=app)
    await build_runtime(app=app)
    # FastAPI 对 include_router 采用惰性 _IncludedRouter 标记；重复 include 会产生两个标记
    markers = [route for route in app.routes if type(route).__name__ == "_IncludedRouter"]
    assert len(markers) == 1
    assert app.state.extension_routers_mounted is True
