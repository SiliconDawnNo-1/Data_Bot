"""MySQL OLTP 点查执行器（只允许主键/RowKey 精确点查，禁止分析型 GroupBy / 大 join / 大扫描）。"""

from __future__ import annotations

import asyncio
from typing import Any

import aiomysql
import sqlglot
from sqlglot import exp

from services.core.config import guardrails
from services.core.runtime_settings import RuntimeSettings, runtime_settings
from services.core.semantic_compiler.builder import to_dbapi_sql

from .aiomysql_executor import AiomysqlExecutor
from .models import ExecGuardError, ExecutionOutcome, QueryEstimate

_KEY_COLUMN_SUFFIXES = ("_id", "_code")
_KEY_COLUMN_NAMES = {"id", "uuid", "rowkey", "code"}


def _max_joins() -> int:
    redline = guardrails().engine_redlines.get("mysql", {})
    return int(redline.get("max_join_tables", 1))


def _column_name(node: exp.Expression) -> str | None:
    if isinstance(node, exp.Column):
        return node.name.lower()
    return None


def _has_key_equality(ast: Any) -> bool:
    """只认主键/编码列的等值谓词；WHERE status='open' 不是点查。"""
    for node in ast.find_all(exp.EQ):
        for side in (node.this, node.expression):
            name = _column_name(side)
            if name is None:
                continue
            if name in _KEY_COLUMN_NAMES or name.endswith(_KEY_COLUMN_SUFFIXES):
                return True
    return False


def profile_mysql_sql(sql: str) -> tuple[bool, bool, bool]:
    """返回 ``(is_analytics_groupby, is_large_join, is_point_lookup)``。"""
    ast = sqlglot.parse_one(sql, read="mysql")
    analytics = bool(ast.find(exp.Group) or list(ast.find_all(exp.AggFunc)))
    large_join = len(list(ast.find_all(exp.Join))) > _max_joins()
    return analytics, large_join, _has_key_equality(ast)


def assert_mysql_point_lookup(sql: str) -> None:
    """执行前静态校验（纯函数）：违反 SSOT ``engine_redlines.mysql`` 即硬拒绝。"""
    analytics, large_join, point_lookup = profile_mysql_sql(sql)
    if analytics:
        raise ExecGuardError(
            "ERR_OLTP_ANALYTICS_FORBIDDEN",
            "MySQL OLTP 连接禁止分析型聚合/GroupBy，请走 Doris 车道",
            http_status=403,
        )
    if large_join:
        raise ExecGuardError(
            "ERR_OLTP_LARGE_JOIN_FORBIDDEN",
            "MySQL OLTP 禁止多表大 join",
            http_status=403,
        )
    if not point_lookup:
        raise ExecGuardError(
            "ERR_OLTP_NON_POINT_LOOKUP",
            "MySQL OLTP 仅允许主键/RowKey 精确点查",
            http_status=403,
        )


class MySqlExecutor(AiomysqlExecutor):
    engine_kind = "mysql"
    engine_id = "mysql_oltp_local"

    def __init__(self, settings: RuntimeSettings | None = None, *, kill_timeout_s: float | None = None) -> None:
        self._settings = settings or runtime_settings()
        super().__init__(connect_kwargs=self._connect_kwargs, kill_timeout_s=kill_timeout_s)
        self.explain_count = 0

    def _connect_kwargs(self) -> dict[str, Any]:
        s = self._settings
        return {
            "host": s.mysql_host,
            "port": s.mysql_port,
            "user": s.mysql_user,
            "password": s.mysql_password,
            "db": s.mysql_database,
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
        dbapi, args = to_dbapi_sql(sql, params or {})

        async def _probe() -> QueryEstimate | None:
            conn = await aiomysql.connect(**self._connect_kwargs())
            try:
                async with conn.cursor() as cur:
                    await cur.execute("EXPLAIN " + dbapi, args)
                    rows = await cur.fetchall()
                    names = [desc[0].lower() for desc in cur.description]
            finally:
                conn.close()
            if "rows" not in names:
                return None
            index = names.index("rows")
            values = [int(row[index]) for row in rows if row[index] is not None]
            return QueryEstimate(scan_rows=max(values) if values else 0, source="EXPLAIN")

        try:
            result = await asyncio.wait_for(_probe(), timeout=timeout_ms / 1000)
        except Exception:  # noqa: BLE001 - 估算失败走静态兜底
            return None
        if result is not None:
            self.explain_count += 1
        return result

    async def execute(
        self,
        sql: str,
        params: dict[str, Any] | None,
        **kwargs: Any,
    ) -> ExecutionOutcome:
        assert_mysql_point_lookup(sql)
        return await super().execute(sql, params, **kwargs)


__all__ = ["MySqlExecutor", "assert_mysql_point_lookup", "profile_mysql_sql"]
