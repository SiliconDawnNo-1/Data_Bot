"""轻量 Web 引导工作台静态挂载契约（无 DB / 无网络）。"""

from __future__ import annotations

import httpx
import pytest
from services.core.api.app import create_app

pytestmark = pytest.mark.l1


async def test_console_is_served_and_root_redirects() -> None:
    app = create_app(None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index = await client.get("/console/")
        assert index.status_code == 200
        assert "Data_Bot" in index.text
        assert "app.js" in index.text

        script = await client.get("/console/app.js")
        assert script.status_code == 200
        assert "clarification_card" in script.text

        styles = await client.get("/console/styles.css")
        assert styles.status_code == 200

        root = await client.get("/", follow_redirects=False)
        assert root.status_code in (302, 307)
        assert root.headers["location"] == "/console/"
