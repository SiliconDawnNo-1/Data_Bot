"""CambriX 已灌库数据与独立 Oracle 的对账（需本地容器栈在线）。

运行: ``uv run pytest tests/l2_oracle -m cambrix``
"""

from __future__ import annotations

import json

import aiomysql
import asyncpg
import pytest
from services.core.config import repo_root
from services.core.runtime_settings import runtime_settings

pytestmark = pytest.mark.cambrix

ORACLE = json.loads((repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json").read_text())


async def _doris_scalar(sql: str) -> object:
    s = runtime_settings()
    conn = await aiomysql.connect(host=s.doris_host, port=s.doris_port, user=s.doris_user,
                                  password=s.doris_password, autocommit=True)
    try:
        async with conn.cursor() as cur:
            await cur.execute(sql)
            row = await cur.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_doris_sales_net_revenue_matches_oracle() -> None:
    value = await _doris_scalar(
        "SELECT ROUND(SUM(signed_contract_amt_tax_incl - commercial_discount_amt - canceled_refund_amt), 2) "
        "FROM dws.dws_sales_contract_daily WHERE stat_month='2026-10'"
    )
    assert float(value) == ORACLE["traps"]["TRAP-01"]["sales_net_revenue"]


@pytest.mark.asyncio
async def test_doris_monetization_net_revenue_matches_oracle() -> None:
    value = await _doris_scalar(
        "SELECT ROUND(SUM(cash_consume_amt + credit_consume_amt - agency_rebate_amt "
        "- traffic_channel_share_amt), 2) "
        "FROM dws.dws_ad_billing_consume_d WHERE stat_month='2026-10'"
    )
    assert float(value) == ORACLE["traps"]["TRAP-01"]["monetization_net_revenue"]


@pytest.mark.asyncio
async def test_doris_finance_locked_only_and_open_period_excluded() -> None:
    locked = await _doris_scalar(
        "SELECT ROUND(SUM(recognized_gross_rev - output_vat_tax - bad_debt_provision_amt), 2) "
        "FROM ads.ads_fin_recognized_revenue_m WHERE accounting_period_month='2026-10' "
        "AND audit_status='LOCKED'"
    )
    assert float(locked) == ORACLE["traps"]["TRAP-01"]["finance_net_revenue_2026_10"]
    open_rows = await _doris_scalar(
        "SELECT COUNT(*) FROM ads.ads_fin_recognized_revenue_m "
        "WHERE accounting_period_month='2026-11' AND audit_status='OPEN'"
    )
    assert int(open_rows) == 20


@pytest.mark.asyncio
async def test_doris_null_refund_ratio_is_99_percent() -> None:
    ratio = await _doris_scalar(
        "SELECT ROUND(SUM(CASE WHEN refund_amount IS NULL THEN 1 ELSE 0 END) / COUNT(*), 6) "
        "FROM dwd.dwd_trade_order_detail_di"
    )
    assert float(ratio) == ORACLE["traps"]["TRAP-08"]["refund_null_ratio"]


@pytest.mark.asyncio
async def test_postgres_identities_and_watermarks() -> None:
    s = runtime_settings()
    conn = await asyncpg.connect(s.postgres_dsn)
    try:
        users = await conn.fetch("SELECT user_id, rls_scope_hash FROM data_agent_meta.sys_user_context")
        assert {r["user_id"] for r in users} == set(ORACLE["traps"]["TRAP-10"]["identities"])
        assert all(len(r["rls_scope_hash"]) == 64 for r in users)
        wm = await conn.fetchrow(
            "SELECT dqc_status, lock_status FROM data_agent_meta.meta_dataset_partition_watermark "
            "WHERE dataset_uri LIKE '%ads_fin_recognized_revenue_m' AND partition_key_val='2026-11'"
        )
        assert wm["dqc_status"] == "NOT_READY"
        assert wm["lock_status"] == "OPEN"
        metrics = await conn.fetchval("SELECT count(*) FROM data_agent_meta.metric_definition")
        assert int(metrics) == 11
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_mysql_oltp_rows_loaded() -> None:
    s = runtime_settings()
    conn = await aiomysql.connect(host=s.mysql_host, port=s.mysql_port, user=s.mysql_user,
                                  password=s.mysql_password, db=s.mysql_database)
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM oltp_contract")
            (count,) = await cur.fetchone()
    finally:
        conn.close()
    assert int(count) == 340
