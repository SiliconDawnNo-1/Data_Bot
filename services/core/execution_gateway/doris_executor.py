"""Doris 物理可取消执行器 + ``EXPLAIN`` 灰区估算器（本地 CambriX 单 FE/BE）。"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import aiomysql

from services.core.runtime_settings import RuntimeSettings, runtime_settings
from services.core.semantic_compiler.builder import to_dbapi_sql

from .aiomysql_executor import AiomysqlExecutor
from .models import QueryEstimate

_CARDINALITY_RE = re.compile(r"cardinality=(\d+)")
_AVG_ROW_SIZE_RE = re.compile(r"avgRowSize=([\d.]+)")


class DorisExecutor(AiomysqlExecutor):
    engine_kind = "doris"
    engine_id = "doris_local_01"

    def __init__(self, settings: RuntimeSettings | None = None, *, kill_timeout_s: float = 5.0) -> None:
        s = settings or runtime_settings()
        self._settings = s
        super().__init__(connect_kwargs=self._connect_kwargs, kill_timeout_s=kill_timeout_s)
        self.explain_count = 0

    def _connect_kwargs(self) -> dict[str, Any]:
        s = self._settings
        return {
            "host": s.doris_host,
            "port": s.doris_port,
            "user": s.doris_user,
            "password": s.doris_password,
            "autocommit": True,
            "connect_timeout": 5,
        }

    async def estimate(
        self,
        sql: str,
        params: dict[str, Any] | None,
        *,
        timeout_ms: int,
    ) -> QueryEstimate | None:
        """灰区 ``EXPLAIN`` 估算（默认 200ms 超时）；解析失败返回 ``None`` 走 L1 兜底。"""
        dbapi, args = to_dbapi_sql(sql, params or {})

        async def _probe() -> QueryEstimate | None:
            conn = await aiomysql.connect(**self._connect_kwargs())
            try:
                async with conn.cursor() as cur:
                    await cur.execute("EXPLAIN " + dbapi, args)
                    rows = await cur.fetchall()
            finally:
                conn.close()
            text = "\n".join(str(row[0]) for row in rows)
            cardinalities = [int(match) for match in _CARDINALITY_RE.findall(text)]
            avg_sizes = [float(match) for match in _AVG_ROW_SIZE_RE.findall(text)]
            if not cardinalities:
                return None
            scan_rows = max(cardinalities)
            scan_bytes_gb = None
            if avg_sizes:
                scan_bytes_gb = scan_rows * max(avg_sizes) / 1_000_000_000
            return QueryEstimate(
                scan_rows=scan_rows,
                scan_bytes_gb=scan_bytes_gb,
                source="EXPLAIN",
            )

        try:
            result = await asyncio.wait_for(_probe(), timeout=timeout_ms / 1000)
        except Exception:  # noqa: BLE001 - 估算失败（含超时）走静态兜底
            return None
        if result is not None:
            self.explain_count += 1
        return result


__all__ = ["DorisExecutor"]
