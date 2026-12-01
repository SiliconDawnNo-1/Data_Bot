"""CambriX 种子数据物理 DDL（Doris 4.1 单副本 + MySQL 8.4 OLTP）。

列顺序与 ``databot_seed.generator`` 的行键严格一致；Doris 全部单副本（replication_num=1）。
"""

from __future__ import annotations

# (db, [(col, type)], key_col)
DORIS_TABLES: dict[str, tuple[str, list[tuple[str, str]], str]] = {
    "dim_enterprise_customer_scd2": (
        "dim",
        [
            ("customer_id", "VARCHAR(64)"),
            ("region_code", "VARCHAR(16)"),
            ("industry_lvl1_code", "VARCHAR(32)"),
            ("industry_lvl1_name", "VARCHAR(64)"),
            ("brand_name", "VARCHAR(128)"),
            ("merchant_tier", "VARCHAR(16)"),
            ("annual_contract_amount", "DECIMAL(18,2)"),
            ("contract_status", "VARCHAR(16)"),
            ("is_strategic_ka", "TINYINT"),
            ("credit_rating", "VARCHAR(8)"),
            ("eff_start_dt", "DATE"),
            ("eff_end_dt", "DATE"),
        ],
        "customer_id",
    ),
    "dim_active_merchant_monthly_skeleton": (
        "dim",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("is_active_in_month", "TINYINT"),
            ("is_test_merchant", "TINYINT"),
        ],
        "merchant_id",
    ),
    "dim_merchant_industry_weight_scd2": (
        "dim",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("industry_lvl1_name", "VARCHAR(64)"),
            ("sales_region_code", "VARCHAR(16)"),
            ("merchant_tier", "VARCHAR(16)"),
            ("w_growth", "DECIMAL(9,6)"),
            ("w_fulfillment", "DECIMAL(9,6)"),
            ("w_service", "DECIMAL(9,6)"),
            ("w_safety", "DECIMAL(9,6)"),
            ("eff_start_month", "VARCHAR(7)"),
            ("eff_end_month", "VARCHAR(7)"),
        ],
        "merchant_id",
    ),
    "dwd_trade_order_detail_di": (
        "dwd",
        [
            ("order_id", "VARCHAR(64)"),
            ("merchant_id", "VARCHAR(64)"),
            ("buyer_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("dt", "DATE"),
            ("pay_amount", "DECIMAL(18,2)"),
            ("refund_amount", "DECIMAL(18,2)"),
            ("is_deleted", "TINYINT"),
            ("order_env", "VARCHAR(16)"),
            ("risk_fraud_flag", "TINYINT"),
            ("order_pay_ts", "DATETIME"),
            ("update_ts", "DATETIME"),
        ],
        "order_id",
    ),
    "dwd_cs_complaint_ticket_di": (
        "dwd",
        [
            ("ticket_id", "VARCHAR(64)"),
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("dt", "DATE"),
            ("severity_level", "TINYINT"),
            ("ruling_result", "VARCHAR(32)"),
            ("is_deleted", "TINYINT"),
            ("update_ts", "DATETIME"),
        ],
        "ticket_id",
    ),
    "dwd_contract_payment_di": (
        "dwd",
        [
            ("payment_id", "VARCHAR(64)"),
            ("contract_id", "VARCHAR(64)"),
            ("customer_id", "VARCHAR(64)"),
            ("pay_date", "DATE"),
            ("pay_amount", "DECIMAL(18,2)"),
        ],
        "payment_id",
    ),
    "dws_sales_contract_daily": (
        "dws",
        [
            ("contract_id", "VARCHAR(64)"),
            ("customer_id", "VARCHAR(64)"),
            ("sign_date", "DATE"),
            ("dt", "DATE"),
            ("stat_month", "VARCHAR(7)"),
            ("signed_contract_amt_tax_incl", "DECIMAL(18,2)"),
            ("commercial_discount_amt", "DECIMAL(18,2)"),
            ("canceled_refund_amt", "DECIMAL(18,2)"),
            ("is_deleted", "TINYINT"),
            ("order_env", "VARCHAR(16)"),
            ("approval_status", "VARCHAR(16)"),
        ],
        "contract_id",
    ),
    "dws_ad_billing_consume_d": (
        "dws",
        [
            ("bill_id", "VARCHAR(64)"),
            ("advertiser_id", "VARCHAR(64)"),
            ("consume_date", "DATE"),
            ("dt", "DATE"),
            ("stat_month", "VARCHAR(7)"),
            ("cash_consume_amt", "DECIMAL(18,2)"),
            ("credit_consume_amt", "DECIMAL(18,2)"),
            ("agency_rebate_amt", "DECIMAL(18,2)"),
            ("traffic_channel_share_amt", "DECIMAL(18,2)"),
            ("is_spam_traffic", "TINYINT"),
            ("account_type", "VARCHAR(16)"),
        ],
        "bill_id",
    ),
    "dws_merchant_trade_summary_m": (
        "dws",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("valid_order_cnt", "INT"),
            ("cleaned_net_gmv", "DECIMAL(18,2)"),
            ("total_buyer_cnt", "INT"),
            ("repurchase_buyer_cnt", "INT"),
        ],
        "merchant_id",
    ),
    "dws_merchant_fulfillment_m": (
        "dws",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("waybill_cnt", "INT"),
            ("on_time_waybill_cnt", "INT"),
        ],
        "merchant_id",
    ),
    "dws_merchant_service_quality_m": (
        "dws",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("valid_order_cnt", "INT"),
            ("valid_complaint_cnt", "INT"),
        ],
        "merchant_id",
    ),
    "dws_merchant_graph_risk_features_m": (
        "dws",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("stat_month", "VARCHAR(7)"),
            ("black_neighbor_cnt", "INT"),
        ],
        "merchant_id",
    ),
    "dws_merchant_margin_m": (
        "dws",
        [
            ("merchant_id", "VARCHAR(64)"),
            ("region_code", "VARCHAR(16)"),
            ("industry_lvl1_code", "VARCHAR(32)"),
            ("stat_month", "VARCHAR(7)"),
            ("revenue_amt", "DECIMAL(18,2)"),
            ("gross_profit_amt", "DECIMAL(18,2)"),
        ],
        "merchant_id",
    ),
    "dws_sku_inventory_d": (
        "dws",
        [
            ("sku_id", "VARCHAR(64)"),
            ("stat_date", "DATE"),
            ("stock_units", "INT"),
        ],
        "sku_id",
    ),
    "ads_fin_recognized_revenue_m": (
        "ads",
        [
            ("period_id", "VARCHAR(64)"),
            ("accounting_period_month", "VARCHAR(7)"),
            ("stat_month", "VARCHAR(7)"),
            ("recognized_gross_rev", "DECIMAL(18,2)"),
            ("output_vat_tax", "DECIMAL(18,2)"),
            ("bad_debt_provision_amt", "DECIMAL(18,2)"),
            ("audit_status", "VARCHAR(16)"),
            ("ledger_book", "VARCHAR(16)"),
        ],
        "period_id",
    ),
    "ads_fin_revenue_bridge_m": (
        "ads",
        [
            ("accounting_period_month", "VARCHAR(7)"),
            ("stat_month", "VARCHAR(7)"),
            ("new_unperformed_deferred_amt", "DECIMAL(18,2)"),
            ("prior_deferred_released_amt", "DECIMAL(18,2)"),
            ("sales_channel_rebate_amt", "DECIMAL(18,2)"),
            ("output_vat_tax", "DECIMAL(18,2)"),
            ("bad_debt_provision_amt", "DECIMAL(18,2)"),
            ("audit_status", "VARCHAR(16)"),
            ("ledger_book", "VARCHAR(16)"),
        ],
        "accounting_period_month",
    ),
}

BUSINESS_DATABASES: tuple[str, ...] = ("dim", "dwd", "dws", "ads")

ADS_KPI_SNAPSHOT_DDL = """
CREATE TABLE IF NOT EXISTS ads.ads_user_kpi_snapshot_d (
    subscription_id   VARCHAR(64),
    biz_date          DATE,
    metric_uri        VARCHAR(128),
    metric_value      DECIMAL(24,6),
    rls_scope_hash    CHAR(64),
    clearance         INT,
    spec_hash         CHAR(64),
    watermark         VARCHAR(32)
) ENGINE=OLAP
DUPLICATE KEY(subscription_id)
DISTRIBUTED BY HASH(subscription_id) BUCKETS 4
PROPERTIES ("replication_num" = "1");
"""

MYSQL_TABLES: dict[str, str] = {
    "oltp_merchant": """
        CREATE TABLE IF NOT EXISTS oltp_merchant (
            merchant_id VARCHAR(64) PRIMARY KEY,
            merchant_name VARCHAR(128) NOT NULL,
            status VARCHAR(32) NOT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """,
    "oltp_contract": """
        CREATE TABLE IF NOT EXISTS oltp_contract (
            contract_id VARCHAR(64) PRIMARY KEY,
            customer_id VARCHAR(64) NOT NULL,
            amount DECIMAL(18,2) NOT NULL,
            sign_date DATE NOT NULL,
            KEY idx_otlp_contract_customer (customer_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """,
    "oltp_ticket": """
        CREATE TABLE IF NOT EXISTS oltp_ticket (
            ticket_id VARCHAR(64) PRIMARY KEY,
            merchant_id VARCHAR(64) NOT NULL,
            severity INT NOT NULL,
            created_at DATETIME NOT NULL,
            KEY idx_oltp_ticket_merchant (merchant_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
    """,
}


def doris_create_sql(table: str) -> str:
    db, columns, key = DORIS_TABLES[table]
    col_sql = ",\n    ".join(f"{name} {dtype}" for name, dtype in columns)
    return (
        f"CREATE TABLE IF NOT EXISTS {db}.{table} (\n    {col_sql}\n) ENGINE=OLAP\n"
        f"DUPLICATE KEY({key})\nDISTRIBUTED BY HASH({key}) BUCKETS 4\n"
        'PROPERTIES ("replication_num" = "1");'
    )


def dataset_uri(table: str) -> str:
    db = DORIS_TABLES[table][0]
    return f"gravitino://local_dev_metalake/doris_olap/{db}/{table}"


def columns_of(table: str) -> list[str]:
    return [name for name, _ in DORIS_TABLES[table][1]]


__all__ = [
    "ADS_KPI_SNAPSHOT_DDL",
    "BUSINESS_DATABASES",
    "DORIS_TABLES",
    "MYSQL_TABLES",
    "columns_of",
    "dataset_uri",
    "doris_create_sql",
]
