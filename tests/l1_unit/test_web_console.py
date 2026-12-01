"""轻量 Web 引导工作台静态挂载契约（无 DB / 无网络）。"""

from __future__ import annotations

import httpx
import pytest
from services.core.api.app import create_app

pytestmark = pytest.mark.l1

_MODULES = ("app.js", "api.js", "store.js", "ui.js")


async def test_console_is_served_and_root_redirects() -> None:
    app = create_app(None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index = await client.get("/console/")
        assert index.status_code == 200
        assert "Data_Bot" in index.text
        assert "智能问数" in index.text
        assert "app.js" in index.text
        # 零构建、离线可用：不得依赖外部 CDN
        assert "cdn." not in index.text
        assert "./vendor/echarts.min.js" in index.text

        styles = await client.get("/console/styles.css")
        assert styles.status_code == 200
        assert "--accent" in styles.text

        for module in _MODULES:
            response = await client.get(f"/console/{module}")
            assert response.status_code == 200, module
            assert len(response.text) > 200, module

        store = await client.get("/console/store.js")
        for frame in (
            "trace_step",
            "clarification_card",
            "table_payload",
            "chart_spec",
            "attribution_card",
            "data_receipt",
            "done",
            "error",
        ):
            assert frame in store.text, frame

        app_js = await client.get("/console/app.js")
        assert "bootstrap" in app_js.text
        assert "createApi" in app_js.text

        api = await client.get("/console/api.js")
        assert "text/event-stream" in api.text

        root = await client.get("/", follow_redirects=False)
        assert root.status_code in (302, 307)
        assert root.headers["location"] == "/console/"
