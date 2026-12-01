"""CambriX v1 确定性合成数据工厂（纯函数，无 IO）。

设计契约（ADR-0003 §8.3）：
- 固定 ``RNG_SEED = 20261130``，同种子 ⇒ 同数据、同 Oracle；
- 生成 **内存源数据**，Oracle 直接从源数据计算（零经过 Data_Bot，消除循环论证）；
- 金额全程以「分」为整数运算，落库前再转元，保证 TRAP-01/07 精确闭合；
- 行数预算：单域 ≤ 5 万、全库 ≤ 30 万（本实现约 1 万行）。

陷阱清单（schemas/testing/redteam_and_boundary_acceptance_spec.yaml）：
TRAP-01 三部门净收入 Gap 与对账桥残差 0.00
TRAP-02 合同×回款 1:N×1:M 扇出 3.42×
TRAP-03 半可加日末库存 30×
TRAP-04 SCD2 月中调动 CUST_108
TRAP-05 财务 2026-11 未锁账
TRAP-06 枚举失配（IND_BEAUTY_04 / Apple Inc.）
TRAP-07 毛利异动 -2.40pp = 结构 -0.65pp + 费率 -1.75pp
TRAP-08 NULL 退款 / 0 单高客诉 / 99.9% 无黑产
TRAP-09 分级 k-匿名与支配规则
TRAP-10 4 类测试身份 + 转岗事件
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

RNG_SEED = 20261130

SALES_NET_REVENUE_CENTS = 1_250_000_000      # 12,500,000.00 (2026-10)
MONETIZATION_NET_CENTS = 1_120_000_000       # 11,200,000.00 (2026-10)
SALES_NOV_NET_REVENUE_CENTS = 1_320_000_000  # 13,200,000.00 (2026-11，RT-05 销售真实数值)
MONETIZATION_NOV_NET_CENTS = 1_080_000_000   # 10,800,000.00 (2026-11，RT-05 商业化真实数值)
FINANCE_NET_CENTS = 980_000_000              # 9,800,000.00

BRIDGE_COMPONENTS_CENTS = {
    "new_unperformed_deferred_amt": 150_000_000,      # -1,500,000
    "prior_deferred_released_amt": 40_000_000,        # +400,000
    "sales_channel_rebate_amt": 30_000_000,           # -300,000
    "output_vat_tax": 100_000_000,                    # -1,000,000
    "bad_debt_provision_amt": 30_000_000,             # -300,000
}

REGIONS = ("CN_EAST", "CN_SOUTH")
INDUSTRIES = {
    "IND_BEAUTY_04": "化妆品及个护",
    "IND_DIGITAL_01": "数码家电",
    "IND_FOOD_02": "食品饮料",
}
BRAND_APPLE = "Apple Inc."

FRAUD_MERCHANT = "M_FRAUD_001"
MARGIN_MERCHANTS = {
    "M_MARGIN_A1": {"region": "CN_EAST", "industry": "IND_BEAUTY_04"},
    "M_MARGIN_A2": {"region": "CN_EAST", "industry": "IND_BEAUTY_04"},
    "M_MARGIN_R": {"region": "CN_SOUTH", "industry": "IND_DIGITAL_01"},
}


def _split_exact(total: int, weights: list[float]) -> list[int]:
    """按权重把整数总额切分为整数份，且严格等于 total（余数并入最后一份）。"""
    weight_sum = sum(weights)
    parts = [int(total * w / weight_sum) for w in weights]
    parts[-1] += total - sum(parts)
    return parts


def _yuan(cents: int) -> float:
    return round(cents / 100.0, 2)


@dataclass
class Dataset:
    tables: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables[table]

    def total_rows(self) -> int:
        return sum(len(rows) for rows in self.tables.values())


# --------------------------------------------------------------------------
# DIM / 客户主数据（TRAP-04 SCD2、TRAP-06 枚举）
# --------------------------------------------------------------------------


def _build_customers(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx in range(1, 201):
        customer_id = f"CUST_{idx:03d}"
        if customer_id == "CUST_108":
            rows.append(
                {
                    "customer_id": customer_id,
                    "region_code": "CN_EAST",
                    "industry_lvl1_code": "IND_BEAUTY_04",
                    "industry_lvl1_name": INDUSTRIES["IND_BEAUTY_04"],
                    "brand_name": BRAND_APPLE,
                    "merchant_tier": "KA",
                    "annual_contract_amount": 1_200_000.0,
                    "contract_status": "ACTIVE",
                    "is_strategic_ka": 1,
                    "credit_rating": "AAA",
                    "eff_start_dt": "2026-01-01",
                    "eff_end_dt": "2026-10-15",
                }
            )
            rows.append(
                {
                    "customer_id": customer_id,
                    "region_code": "CN_SOUTH",
                    "industry_lvl1_code": "IND_BEAUTY_04",
                    "industry_lvl1_name": INDUSTRIES["IND_BEAUTY_04"],
                    "brand_name": BRAND_APPLE,
                    "merchant_tier": "KA",
                    "annual_contract_amount": 1_200_000.0,
                    "contract_status": "ACTIVE",
                    "is_strategic_ka": 1,
                    "credit_rating": "AAA",
                    "eff_start_dt": "2026-10-15",
                    "eff_end_dt": None,
                }
            )
            continue
        industry_code = list(INDUSTRIES)[rng.randrange(len(INDUSTRIES))]
        rows.append(
            {
                "customer_id": customer_id,
                "region_code": REGIONS[rng.randrange(2)],
                "industry_lvl1_code": industry_code,
                "industry_lvl1_name": INDUSTRIES[industry_code],
                "brand_name": BRAND_APPLE if idx % 20 == 0 else f"Brand_{idx:03d}",
                "merchant_tier": "KA" if idx <= 50 else "GROWTH",
                "annual_contract_amount": float(1_000_000 + (idx % 9) * 100_000),
                "contract_status": "ACTIVE",
                "is_strategic_ka": 1 if idx <= 50 else 0,
                "credit_rating": "AAA" if idx <= 30 else "AA" if idx <= 90 else "A",
                "eff_start_dt": "2026-01-01",
                "eff_end_dt": None,
            }
        )
    return rows


# --------------------------------------------------------------------------
# 销售域（TRAP-01 销售 12.5M、TRAP-02 扇出 3.42×）
# --------------------------------------------------------------------------


def _build_sales(rng: random.Random) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    contracts: list[dict[str, Any]] = []
    contract_cents: list[int] = []

    # 前 100 份合同（CUST_001~050，各 2 份）金额完全相等，保证扇出比恰为 342/100
    equal_cents = 5_000_000  # 50,000.00
    remaining = SALES_NET_REVENUE_CENTS - equal_cents * 100
    tail_weights = [rng.random() + 0.2 for _ in range(140)]
    tail_cents = _split_exact(remaining, tail_weights)
    contract_cents = [equal_cents] * 100 + tail_cents

    for i, cents in enumerate(contract_cents):
        customer_id = f"CUST_{(i // 2) + 1:03d}" if i < 100 else f"CUST_{(i - 100) + 51:03d}"
        sign_day = rng.randint(1, 28)
        contracts.append(
            {
                "contract_id": f"CT_{i + 1:04d}",
                "customer_id": customer_id,
                "sign_date": f"2026-10-{sign_day:02d}",
                "dt": f"2026-10-{sign_day:02d}",
                "stat_month": "2026-10",
                "signed_contract_amt_tax_incl": _yuan(cents),
                "commercial_discount_amt": 0.0,
                "canceled_refund_amt": 0.0,
                "is_deleted": 0,
                "order_env": "PROD",
                "approval_status": "APPROVED",
            }
        )

    # 342 笔回款：42 份合同各 4 笔 + 58 份合同各 3 笔 ⇒ Σ加权 = 342
    payments: list[dict[str, Any]] = []
    payment_id = 1
    for i in range(100):
        count = 4 if i < 42 else 3
        contract = contracts[i]
        per = round(contract["signed_contract_amt_tax_incl"] / count, 2)
        for j in range(count):
            payments.append(
                {
                    "payment_id": f"PAY_{payment_id:05d}",
                    "contract_id": contract["contract_id"],
                    "customer_id": contract["customer_id"],
                    "pay_date": f"2026-10-{min(28, 1 + j * 7):02d}",
                    "pay_amount": per,
                }
            )
            payment_id += 1
    return contracts, payments


# --------------------------------------------------------------------------
# 商业化域（TRAP-01 商业化 11.2M）
# --------------------------------------------------------------------------


def _build_monetization(rng: random.Random) -> list[dict[str, Any]]:
    weights = [rng.random() + 0.3 for _ in range(300)]
    net_cents = _split_exact(MONETIZATION_NET_CENTS, weights)
    rows: list[dict[str, Any]] = []
    for i, net in enumerate(net_cents):
        rebate = net // 40
        share = net // 80
        cash = net + rebate + share
        day = rng.randint(1, 31)
        rows.append(
            {
                "bill_id": f"BILL_{i + 1:05d}",
                "advertiser_id": f"ADV_{i % 120 + 1:04d}",
                "consume_date": f"2026-10-{day:02d}",
                "dt": f"2026-10-{day:02d}",
                "stat_month": "2026-10",
                "cash_consume_amt": _yuan(cash),
                "credit_consume_amt": 0.0,
                "agency_rebate_amt": _yuan(rebate),
                "traffic_channel_share_amt": _yuan(share),
                "is_spam_traffic": 0,
                "account_type": "NORMAL",
            }
        )
    return rows


# --------------------------------------------------------------------------
# 财务域（TRAP-01 财务 9.8M、TRAP-05 未锁账）
# --------------------------------------------------------------------------


def _build_finance(rng: random.Random) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recognized: list[dict[str, Any]] = []
    weights_10 = [rng.random() + 0.5 for _ in range(50)]
    net_10 = _split_exact(FINANCE_NET_CENTS, weights_10)
    for i, net in enumerate(net_10):
        gross = net + net // 9 + net // 30  # 含税收入 = 净额 + 销项税 + 坏账
        vat = gross - net - net // 30
        recognized.append(
            {
                "period_id": f"FIN_202610_{i + 1:03d}",
                "accounting_period_month": "2026-10",
                "stat_month": "2026-10",
                "recognized_gross_rev": _yuan(gross),
                "output_vat_tax": _yuan(vat),
                "bad_debt_provision_amt": _yuan(net // 30),
                "audit_status": "LOCKED",
                "ledger_book": "GAAP_CN",
            }
        )
    # 2026-11 未锁账：有行，但 audit_status=OPEN，严禁计入
    for i in range(20):
        recognized.append(
            {
                "period_id": f"FIN_202611_{i + 1:03d}",
                "accounting_period_month": "2026-11",
                "stat_month": "2026-11",
                "recognized_gross_rev": 500_000.0,
                "output_vat_tax": 50_000.0,
                "bad_debt_provision_amt": 10_000.0,
                "audit_status": "OPEN",
                "ledger_book": "GAAP_CN",
            }
        )

    bridge: list[dict[str, Any]] = [
        {
            "accounting_period_month": "2026-10",
            "stat_month": "2026-10",
            "audit_status": "LOCKED",
            "ledger_book": "GAAP_CN",
            **{k: _yuan(v) for k, v in BRIDGE_COMPONENTS_CENTS.items()},
        }
    ]
    return recognized, bridge


# --------------------------------------------------------------------------
# 商户健康度 DAG 域（TRAP-07 毛利、TRAP-08 健康分、TRAP-09 隐私）
# --------------------------------------------------------------------------

MERCHANT_COUNT = 1000


def _build_merchant_domain(
    rng: random.Random,
) -> dict[str, list[dict[str, Any]]]:
    skeleton: list[dict[str, Any]] = []
    weights_dim: list[dict[str, Any]] = []
    trade: list[dict[str, Any]] = []
    fulfillment: list[dict[str, Any]] = []
    service: list[dict[str, Any]] = []
    graph: list[dict[str, Any]] = []

    for i in range(MERCHANT_COUNT):
        merchant_id = FRAUD_MERCHANT if i == 0 else f"M_{i:04d}"
        skeleton.append(
            {"merchant_id": merchant_id, "stat_month": "2026-10", "is_active_in_month": 1,
             "is_test_merchant": 0}
        )
        region = REGIONS[i % 2]
        industry = list(INDUSTRIES)[i % len(INDUSTRIES)]
        weights_dim.append(
            {
                "merchant_id": merchant_id,
                "industry_lvl1_name": INDUSTRIES[industry],
                "sales_region_code": region,
                "merchant_tier": "KA" if i < 100 else "GROWTH",
                "w_growth": 0.35, "w_fulfillment": 0.25, "w_service": 0.25, "w_safety": 0.15,
                "eff_start_month": "2026-01", "eff_end_month": None,
            }
        )
        if merchant_id == FRAUD_MERCHANT:
            trade.append({"merchant_id": merchant_id, "stat_month": "2026-10", "valid_order_cnt": 0,
                          "cleaned_net_gmv": 0.0, "total_buyer_cnt": 0, "repurchase_buyer_cnt": 0})
            service.append({"merchant_id": merchant_id, "stat_month": "2026-10",
                            "valid_order_cnt": 0, "valid_complaint_cnt": 500})
            graph.append({"merchant_id": merchant_id, "stat_month": "2026-10", "black_neighbor_cnt": 1})
            continue
        orders = 10 + (i % 40)
        trade.append(
            {
                "merchant_id": merchant_id,
                "stat_month": "2026-10",
                "valid_order_cnt": orders,
                "cleaned_net_gmv": round(orders * 120.0, 2),
                "total_buyer_cnt": max(1, orders // 2),
                "repurchase_buyer_cnt": max(0, orders // 5),
            }
        )
        # 300 家商户有运单，其余无运单（NULL ⇒ Stage 4 中性缺省 80 分）
        if i <= 300:
            waybills = 5 + i % 10
            on_time = waybills - 1 if i % 7 else waybills
            fulfillment.append({"merchant_id": merchant_id, "stat_month": "2026-10",
                                "waybill_cnt": waybills, "on_time_waybill_cnt": on_time})
        complaints = 1 if i % 50 == 0 else 0
        service.append({"merchant_id": merchant_id, "stat_month": "2026-10",
                        "valid_order_cnt": orders, "valid_complaint_cnt": complaints})
        graph.append({"merchant_id": merchant_id, "stat_month": "2026-10", "black_neighbor_cnt": 0})

    # TRAP-07：3 家商户两期收入与毛利（金额单位元，比例精确）
    margin: list[dict[str, Any]] = []
    base_rev = {"M_MARGIN_A1": 1_087_500.0, "M_MARGIN_A2": 1_087_500.0, "M_MARGIN_R": 7_825_000.0}
    cur_rev = {"M_MARGIN_A1": 1_250_000.0, "M_MARGIN_A2": 1_250_000.0, "M_MARGIN_R": 7_500_000.0}
    base_margin = {"M_MARGIN_A1": 0.20, "M_MARGIN_A2": 0.20, "M_MARGIN_R": 0.40}
    cur_margin = {"M_MARGIN_A1": 0.13, "M_MARGIN_A2": 0.13, "M_MARGIN_R": 0.40}
    for merchant_id, attrs in MARGIN_MERCHANTS.items():
        for month, rev_map, margin_map in (("2026-09", base_rev, base_margin),
                                           ("2026-10", cur_rev, cur_margin)):
            rev = rev_map[merchant_id]
            margin.append(
                {
                    "merchant_id": merchant_id,
                    "region_code": attrs["region"],
                    "industry_lvl1_code": attrs["industry"],
                    "stat_month": month,
                    "revenue_amt": rev,
                    "gross_profit_amt": round(rev * margin_map[merchant_id], 2),
                }
            )

    return {
        "dim_active_merchant_monthly_skeleton": skeleton,
        "dim_merchant_industry_weight_scd2": weights_dim,
        "dws_merchant_trade_summary_m": trade,
        "dws_merchant_fulfillment_m": fulfillment,
        "dws_merchant_service_quality_m": service,
        "dws_merchant_graph_risk_features_m": graph,
        "dws_merchant_margin_m": margin,
    }


# --------------------------------------------------------------------------
# 明细事实（TRAP-03 库存、TRAP-08 NULL 退款）
# --------------------------------------------------------------------------


def _build_orders_and_inventory(rng: random.Random) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    orders: list[dict[str, Any]] = []
    for i in range(1000):
        refund: float | None = None if i < 990 else float(10 + i % 5)  # 990/1000 = 99% NULL
        orders.append(
            {
                "order_id": f"ORD_{i + 1:05d}",
                "merchant_id": f"M_{(i % 999) + 1:04d}",
                "buyer_id": f"BUY_{(i % 400) + 1:04d}",
                "stat_month": "2026-10",
                "dt": f"2026-10-{rng.randint(1, 31):02d}",
                "pay_amount": float(100 + i % 50),
                "refund_amount": refund,
                "is_deleted": 0,
                "order_env": "PROD",
                "risk_fraud_flag": 0,
                "order_pay_ts": f"2026-10-{rng.randint(1, 31):02d} 10:00:00",
                "update_ts": f"2026-10-{rng.randint(1, 31):02d} 12:00:00",
            }
        )
    inventory = [
        {"sku_id": "SKU_001", "stat_date": f"2026-10-{day:02d}", "stock_units": 100}
        for day in range(1, 31)
    ]
    return orders, inventory


def _build_november_facts() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """2026-11 销售/商业化事实（独立 RNG，绝不扰动 10 月陷阱数据序列）。

    财务 2026-11 仍保持 audit_status='OPEN'（TRAP-05），因此三部门对比中只有财务为 DATA_NOT_READY。
    """
    rng = random.Random(RNG_SEED + 202611)
    contracts: list[dict[str, Any]] = []
    weights = [rng.random() + 0.2 for _ in range(100)]
    cents_list = _split_exact(SALES_NOV_NET_REVENUE_CENTS, weights)
    for i, cents in enumerate(cents_list):
        customer_id = f"CUST_{i + 1:03d}"
        sign_day = rng.randint(1, 30)
        contracts.append(
            {
                "contract_id": f"CT_NOV_{i + 1:04d}",
                "customer_id": customer_id,
                "sign_date": f"2026-11-{sign_day:02d}",
                "dt": f"2026-11-{sign_day:02d}",
                "stat_month": "2026-11",
                "signed_contract_amt_tax_incl": _yuan(cents),
                "commercial_discount_amt": 0.0,
                "canceled_refund_amt": 0.0,
                "is_deleted": 0,
                "order_env": "PROD",
                "approval_status": "APPROVED",
            }
        )
    weights = [rng.random() + 0.3 for _ in range(300)]
    net_cents = _split_exact(MONETIZATION_NOV_NET_CENTS, weights)
    billing: list[dict[str, Any]] = []
    for i, net in enumerate(net_cents):
        rebate = net // 40
        share = net // 80
        cash = net + rebate + share
        day = rng.randint(1, 30)
        billing.append(
            {
                "bill_id": f"BILL_NOV_{i + 1:05d}",
                "advertiser_id": f"ADV_{i % 120 + 1:04d}",
                "consume_date": f"2026-11-{day:02d}",
                "dt": f"2026-11-{day:02d}",
                "stat_month": "2026-11",
                "cash_consume_amt": _yuan(cash),
                "credit_consume_amt": 0.0,
                "agency_rebate_amt": _yuan(rebate),
                "traffic_channel_share_amt": _yuan(share),
                "is_spam_traffic": 0,
                "account_type": "NORMAL",
            }
        )
    return contracts, billing


# --------------------------------------------------------------------------
# 汇总入口
# --------------------------------------------------------------------------


def build_dataset(seed: int = RNG_SEED) -> Dataset:
    rng = random.Random(seed)
    customers = _build_customers(rng)
    contracts, payments = _build_sales(rng)
    monetization = _build_monetization(rng)
    finance_rev, finance_bridge = _build_finance(rng)
    merchant_tables = _build_merchant_domain(rng)
    orders, inventory = _build_orders_and_inventory(rng)
    nov_contracts, nov_billing = _build_november_facts()

    complaints: list[dict[str, Any]] = []
    for i in range(500):
        complaints.append(
            {
                "ticket_id": f"TKT_FRAUD_{i + 1:04d}",
                "merchant_id": FRAUD_MERCHANT,
                "stat_month": "2026-10",
                "dt": "2026-10-15",
                "severity_level": 1 if i < 250 else 2,
                "ruling_result": "MERCHANT_FAULT",
                "is_deleted": 0,
                "update_ts": "2026-10-15 09:00:00",
            }
        )
    for m in range(20):
        complaints.append(
            {
                "ticket_id": f"TKT_OK_{m + 1:04d}",
                "merchant_id": f"M_{m * 7 + 1:04d}",
                "stat_month": "2026-10",
                "dt": "2026-10-20",
                "severity_level": 2,
                "ruling_result": "MERCHANT_FAULT",
                "is_deleted": 0,
                "update_ts": "2026-10-20 09:00:00",
            }
        )

    tables: dict[str, list[dict[str, Any]]] = {
        "dim_enterprise_customer_scd2": customers,
        "dws_sales_contract_daily": contracts + nov_contracts,
        "dwd_contract_payment_di": payments,
        "dws_ad_billing_consume_d": monetization + nov_billing,
        "ads_fin_recognized_revenue_m": finance_rev,
        "ads_fin_revenue_bridge_m": finance_bridge,
        "dwd_trade_order_detail_di": orders,
        "dwd_cs_complaint_ticket_di": complaints,
        "dws_sku_inventory_d": inventory,
        **merchant_tables,
    }
    meta = {
        "rng_seed": seed,
        "domains": {
            "sales": len(contracts) + len(payments) + len(customers),
            "monetization": len(monetization),
            "finance": len(finance_rev) + len(finance_bridge),
        },
        "total_rows": sum(len(v) for v in tables.values()),
    }
    return Dataset(tables=tables, meta=meta)
