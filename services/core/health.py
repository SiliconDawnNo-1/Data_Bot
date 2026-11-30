"""CambriX 连通性自检：以服务真实使用的驱动直连五大组件。

用法::

    uv run python -m services.core.health

与 ``deploy/orbstack/scripts/verify-stack.sh``（容器级 16 项检查）互补：
本脚本验证的是 **databot-engine 进程视角**的连通性（驱动、方言协议、认证凭据）。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import aiomysql
import asyncpg
import httpx
from redis.asyncio import Redis

from services.core.runtime_settings import RuntimeSettings, runtime_settings

CHECK_TIMEOUT_SEC = 5.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


async def _check_postgres(s: RuntimeSettings) -> CheckResult:
    conn = await asyncpg.connect(s.postgres_dsn, timeout=CHECK_TIMEOUT_SEC)
    try:
        tables = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'data_agent_meta'"
        )
    finally:
        await conn.close()
    return CheckResult("postgres-control", True, f"data_agent_meta tables={tables}")


async def _check_redis(s: RuntimeSettings) -> CheckResult:
    client: Redis = Redis.from_url(s.redis_url, socket_timeout=CHECK_TIMEOUT_SEC)
    try:
        pong = await client.ping()
        modules = await client.module_list()
    finally:
        await client.aclose()
    names: list[str] = []
    for module in modules:
        if not isinstance(module, dict):
            continue
        raw = module.get(b"name") or module.get("name") or ""
        names.append(raw.decode() if isinstance(raw, bytes) else raw)
    names.sort()
    return CheckResult("redis-cache", bool(pong), f"PONG modules={names}")


async def _check_mysql(s: RuntimeSettings) -> CheckResult:
    conn = await aiomysql.connect(
        host=s.mysql_host,
        port=s.mysql_port,
        user=s.mysql_user,
        password=s.mysql_password,
        db=s.mysql_database,
        connect_timeout=int(CHECK_TIMEOUT_SEC),
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            row = await cur.fetchone()
    finally:
        conn.close()
    return CheckResult("mysql-oltp", row == (1,), f"SELECT 1 -> {row}")


async def _check_doris(s: RuntimeSettings) -> CheckResult:
    conn = await aiomysql.connect(
        host=s.doris_host,
        port=s.doris_port,
        user=s.doris_user,
        password=s.doris_password,
        connect_timeout=int(CHECK_TIMEOUT_SEC),
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SHOW BACKENDS")
            rows = await cur.fetchall()
    finally:
        conn.close()
    alive = any("true" in [str(cell).lower() for cell in row] for row in rows)
    return CheckResult("doris", alive, f"backends={len(rows)} alive={alive}")


async def _check_gravitino(s: RuntimeSettings) -> CheckResult:
    # 本地栈访问必须绕过系统代理（否则 127.0.0.1 会被 SOCKS 代理接管）
    async with httpx.AsyncClient(timeout=CHECK_TIMEOUT_SEC, trust_env=False) as client:
        version = await client.get(f"{s.gravitino_url}/api/version")
        version.raise_for_status()
        catalogs = await client.get(
            f"{s.gravitino_url}/api/metalakes/{s.gravitino_metalake}/catalogs"
        )
        catalogs.raise_for_status()
    payload = catalogs.json()
    names = sorted(c.get("name", "") for c in payload.get("identifiers", payload.get("catalogs", [])))
    return CheckResult("gravitino", True, f"version={version.text.strip()} catalogs={names}")


CHECKS: tuple[tuple[str, Callable[[RuntimeSettings], Awaitable[CheckResult]]], ...] = (
    ("postgres-control", _check_postgres),
    ("redis-cache", _check_redis),
    ("mysql-oltp", _check_mysql),
    ("doris", _check_doris),
    ("gravitino", _check_gravitino),
)


async def run_checks() -> list[CheckResult]:
    settings = runtime_settings()
    results: list[CheckResult] = []
    for name, check in CHECKS:
        try:
            results.append(await asyncio.wait_for(check(settings), timeout=CHECK_TIMEOUT_SEC * 2))
        except Exception as exc:  # noqa: BLE001 - 自检需要汇总所有失败
            results.append(CheckResult(name, False, f"{type(exc).__name__}: {exc}"))
    return results


def main() -> int:
    results = asyncio.run(run_checks())
    failed = 0
    for r in results:
        mark = "OK  " if r.ok else "FAIL"
        if not r.ok:
            failed += 1
        print(f"[{mark}] {r.name:<18} {r.detail}")
    print(f"\nRESULT: {len(results) - failed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
