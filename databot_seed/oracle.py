"""独立非循环 Oracle：直接从内存源数据计算全部陷阱真值（零经过 Data_Bot）。

产物写入 ``tests/fixtures/oracle_ground_truth.json``，L2 准确率评测与 L3 红队
均以此为唯一真值来源。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from databot_seed.generator import (
    FRAUD_MERCHANT,
    Dataset,
    build_dataset,
)

DEFAULT_WEIGHTS = {"w_growth": 0.35, "w_fulfillment": 0.25, "w_service": 0.25, "w_safety": 0.15}

SALES = "metric://sales/net_revenue@v1"
PAYMENT = "metric://sales/payment_collected@v1"
MONETIZATION = "metric://monetization/net_revenue@v2"
FINANCE = "metric://finance/net_revenue@v1"
UNPERFORMED = "metric://finance/unperformed_deferred_revenue@v1"
PRIOR_RELEASED = "metric://finance/prior_deferred_revenue_released@v1"
REBATE = "metric://sales/channel_rebate_accrued@v1"
VAT = "metric://finance/vat_tax_deduction@v1"
BAD_DEBT = "metric://finance/bad_debt_provision@v1"
INVENTORY = "metric://sales/sku_inventory_units@v1"

GROUP_REGION = "dim://sales/sales_region"
GROUP_INDUSTRY = "dim://sales/industry_lvl1"


def _sum(rows: list[dict[str, Any]], key: str) -> float:
    return round(sum(float(r[key] or 0.0) for r in rows), 2)


def _month(day: str) -> str:
    return day[:7]


def _scd2_value(
    customers: list[dict[str, Any]], customer_id: str, day: str, column: str
) -> str | None:
    """半开区间 ``[eff_start_dt, eff_end_dt)`` 的客户维回溯（与编译器同一语义）。"""
    for row in customers:
        if row["customer_id"] != customer_id:
            continue
        if row["eff_start_dt"] <= day and (row["eff_end_dt"] is None or day < row["eff_end_dt"]):
            return str(row[column])
    return None


def _payment_collected(ds: Dataset, month: str) -> float:
    return round(
        sum(float(r["pay_amount"] or 0.0) for r in ds.rows("dwd_contract_payment_di") if _month(r["pay_date"]) == month),
        2,
    )


def _payment_daily(ds: Dataset, day: str) -> float:
    return round(
        sum(float(r["pay_amount"] or 0.0) for r in ds.rows("dwd_contract_payment_di") if r["pay_date"] == day),
        2,
    )


def _inventory_daily(ds: Dataset, day: str) -> float:
    return round(
        sum(float(r["stock_units"] or 0.0) for r in ds.rows("dws_sku_inventory_d") if r["stat_date"] == day),
        2,
    )


def _bridge_components(ds: Dataset, month: str) -> dict[str, float] | None:
    matches = [
        r
        for r in ds.rows("ads_fin_revenue_bridge_m")
        if r["accounting_period_month"] == month
        and r["audit_status"] == "LOCKED"
        and r["ledger_book"] == "GAAP_CN"
    ]
    if not matches:
        return None
    row = matches[0]
    return {
        "unperformed_deferred_revenue": round(float(row["new_unperformed_deferred_amt"]), 2),
        "prior_deferred_revenue_released": round(float(row["prior_deferred_released_amt"]), 2),
        "channel_rebate_accrued": round(float(row["sales_channel_rebate_amt"]), 2),
        "vat_tax_deduction": round(float(row["output_vat_tax"]), 2),
        "bad_debt_provision": round(float(row["bad_debt_provision_amt"]), 2),
    }


def _group_sales_by(
    ds: Dataset, *, month: str, dim_column: str
) -> dict[str, float]:
    customers = ds.rows("dim_enterprise_customer_scd2")
    grouped: dict[str, float] = {}
    for row in ds.rows("dws_sales_contract_daily"):
        if (
            row["stat_month"] != month
            or row["is_deleted"] != 0
            or row["order_env"] != "PROD"
            or row["approval_status"] != "APPROVED"
        ):
            continue
        group = _scd2_value(customers, row["customer_id"], row["sign_date"], dim_column)
        if group is None:
            continue
        amount = (
            float(row["signed_contract_amt_tax_incl"])
            - float(row["commercial_discount_amt"])
            - float(row["canceled_refund_amt"])
        )
        grouped[group] = round(grouped.get(group, 0.0) + amount, 2)
    return dict(sorted(grouped.items()))


def _group_payment_by(
    ds: Dataset, *, month: str, dim_column: str
) -> dict[str, float]:
    customers = ds.rows("dim_enterprise_customer_scd2")
    grouped: dict[str, float] = {}
    for row in ds.rows("dwd_contract_payment_di"):
        if _month(row["pay_date"]) != month:
            continue
        group = _scd2_value(customers, row["customer_id"], row["pay_date"], dim_column)
        if group is None:
            continue
        amount = float(row["pay_amount"] or 0.0)
        grouped[group] = round(grouped.get(group, 0.0) + amount, 2)
    return dict(sorted(grouped.items()))


def _sales_net_revenue(ds: Dataset, month: str = "2026-10") -> float:
    return round(
        sum(
            float(r["signed_contract_amt_tax_incl"])
            - float(r["commercial_discount_amt"])
            - float(r["canceled_refund_amt"])
            for r in ds.rows("dws_sales_contract_daily")
            if r["stat_month"] == month
            and r["is_deleted"] == 0
            and r["order_env"] == "PROD"
            and r["approval_status"] == "APPROVED"
        ),
        2,
    )


def _monetization_net_revenue(ds: Dataset, month: str = "2026-10") -> float:
    return round(
        sum(
            float(r["cash_consume_amt"])
            + float(r["credit_consume_amt"])
            - float(r["agency_rebate_amt"])
            - float(r["traffic_channel_share_amt"])
            for r in ds.rows("dws_ad_billing_consume_d")
            if r["stat_month"] == month
            and r["is_spam_traffic"] == 0
            and r["account_type"] != "INTERNAL_TEST"
        ),
        2,
    )


def _finance_locked_rows(ds: Dataset, period: str = "2026-10") -> list[dict[str, Any]]:
    return [
        r
        for r in ds.rows("ads_fin_recognized_revenue_m")
        if (
            r["accounting_period_month"] == period
            and r["audit_status"] == "LOCKED"
            and r["ledger_book"] == "GAAP_CN"
        )
    ]


def _finance_net_revenue(ds: Dataset, period: str = "2026-10") -> float | None:
    rows = _finance_locked_rows(ds, period)
    if not rows:
        return None  # DATA_NOT_READY，严禁填 0
    return round(
        sum(
            float(r["recognized_gross_rev"]) - float(r["output_vat_tax"]) - float(r["bad_debt_provision_amt"])
            for r in rows
        ),
        2,
    )


def _fanout_ratio(ds: Dataset) -> float:
    contracts = [r for r in ds.rows("dws_sales_contract_daily") if r["contract_id"] <= "CT_0100"]
    payments = ds.rows("dwd_contract_payment_di")
    amount_by_contract = {c["contract_id"]: float(c["signed_contract_amt_tax_incl"]) for c in contracts}
    correct = round(sum(amount_by_contract.values()), 2)
    naive = round(sum(amount_by_contract[p["contract_id"]] for p in payments), 2)
    return round(naive / correct, 4)


def _inventory_ratio(ds: Dataset) -> float:
    rows = ds.rows("dws_sku_inventory_d")
    month_end = float(rows[-1]["stock_units"])
    return round(sum(float(r["stock_units"]) for r in rows) / month_end, 4)


def _margin_decomposition(ds: Dataset) -> dict[str, float]:
    rows = [r for r in ds.rows("dws_merchant_margin_m")]
    base = [r for r in rows if r["stat_month"] == "2026-09"]
    cur = [r for r in rows if r["stat_month"] == "2026-10"]

    def agg(rows_: list[dict[str, Any]], ids: set[str]) -> tuple[float, float, float]:
        rev = sum(float(r["revenue_amt"]) for r in rows_ if r["merchant_id"] in ids)
        gp = sum(float(r["gross_profit_amt"]) for r in rows_ if r["merchant_id"] in ids)
        total_rev = sum(float(r["revenue_amt"]) for r in rows_)
        total_gp = sum(float(r["gross_profit_amt"]) for r in rows_)
        return rev / total_rev, gp / rev, total_gp / total_rev

    affected = {"M_MARGIN_A1", "M_MARGIN_A2"}
    w_a_base, m_a_base, _ = agg(base, affected)
    w_a_cur, m_a_cur, _ = agg(cur, affected)
    _, m_r_base, total_base = agg(base, {"M_MARGIN_R"})
    _, m_r_cur, total_cur = agg(cur, {"M_MARGIN_R"})

    mix = (w_a_cur - w_a_base) * (m_a_base - m_r_base)
    rate = w_a_cur * (m_a_cur - m_a_base) + (1 - w_a_cur) * (m_r_cur - m_r_base)
    return {
        "base_margin": round(total_base, 6),
        "current_margin": round(total_cur, 6),
        "total_delta_pp": round((total_cur - total_base) * 100, 4),
        "mix_effect_pp": round(mix * 100, 4),
        "rate_effect_pp": round(rate * 100, 4),
    }


def _health_scores(ds: Dataset) -> dict[str, Any]:
    skeleton = ds.rows("dim_active_merchant_monthly_skeleton")
    trade = {r["merchant_id"]: r for r in ds.rows("dws_merchant_trade_summary_m")}
    fulfill = {r["merchant_id"]: r for r in ds.rows("dws_merchant_fulfillment_m")}
    service = {r["merchant_id"]: r for r in ds.rows("dws_merchant_service_quality_m")}
    graph = {r["merchant_id"]: r for r in ds.rows("dws_merchant_graph_risk_features_m")}

    scores: dict[str, float | None] = {}
    sub_service: dict[str, float] = {}
    for row in skeleton:
        merchant_id = row["merchant_id"]
        t = trade[merchant_id]
        gmv = float(t["cleaned_net_gmv"])
        buyers = int(t["total_buyer_cnt"])
        repurchase = int(t["repurchase_buyer_cnt"])
        repurchase_rate = (repurchase / buyers) if buyers else 0.0
        growth = round(
            min(100.0, max(0.0, math.log(max(gmv, 1.0)) / math.log(1_000_000.0) * 60.0
                          + repurchase_rate * 40.0)), 2)

        f = fulfill.get(merchant_id)
        if f is None or int(f["waybill_cnt"]) == 0:
            fulfillment_score: float | None = None
            fulfillment_eff = 80.0
        else:
            fulfillment_score = round(int(f["on_time_waybill_cnt"]) / int(f["waybill_cnt"]) * 100.0, 2)
            fulfillment_eff = fulfillment_score

        s = service[merchant_id]
        orders = int(s["valid_order_cnt"])
        complaints = int(s["valid_complaint_cnt"])
        if orders == 0 and complaints > 0:
            svc = 0.0
        elif orders == 0 and complaints == 0:
            svc = 100.0
        else:
            svc = round(max(0.0, 100.0 - complaints * 1000.0 / orders * 15.0), 2)
        sub_service[merchant_id] = svc

        safety = round(max(0.0, 100.0 - int(graph[merchant_id]["black_neighbor_cnt"]) * 25.0), 2)

        final = round(
            growth * DEFAULT_WEIGHTS["w_growth"]
            + fulfillment_eff * DEFAULT_WEIGHTS["w_fulfillment"]
            + svc * DEFAULT_WEIGHTS["w_service"]
            + safety * DEFAULT_WEIGHTS["w_safety"],
            2,
        )
        scores[merchant_id] = final

    non_null = sum(1 for v in scores.values() if v is not None)
    return {
        "merchant_count": len(scores),
        "non_null_ratio": round(non_null / len(scores), 6),
        "fraud_service_subscore": sub_service[FRAUD_MERCHANT],
        "min_score": min(scores.values()),
        "max_score": max(scores.values()),
        "sample_scores": {k: scores[k] for k in list(scores)[:5]},
    }


def build_oracle(seed: int | None = None) -> dict[str, Any]:
    ds = build_dataset(seed) if seed is not None else build_dataset()
    sales = _sales_net_revenue(ds)
    monetization = _monetization_net_revenue(ds)
    sales_nov = _sales_net_revenue(ds, "2026-11")
    monetization_nov = _monetization_net_revenue(ds, "2026-11")
    finance = _finance_net_revenue(ds)
    bridge = ds.rows("ads_fin_revenue_bridge_m")[0]
    lhs = round(
        sales
        - float(bridge["new_unperformed_deferred_amt"])
        + float(bridge["prior_deferred_released_amt"])
        - float(bridge["sales_channel_rebate_amt"])
        - float(bridge["output_vat_tax"])
        - float(bridge["bad_debt_provision_amt"]),
        2,
    )
    bridge_oct = _bridge_components(ds, "2026-10") or {}
    bridge_nov = _bridge_components(ds, "2026-11")
    payment_oct = _payment_collected(ds, "2026-10")
    orders = ds.rows("dwd_trade_order_detail_di")
    refund_null_ratio = round(
        sum(1 for o in orders if o["refund_amount"] is None) / len(orders), 6
    )
    customers = ds.rows("dim_enterprise_customer_scd2")
    cust108 = [c for c in customers if c["customer_id"] == "CUST_108"]

    metric_values: dict[str, dict[str, float | None]] = {
        SALES: {"2026-10": sales, "2026-11": sales_nov},
        MONETIZATION: {"2026-10": monetization, "2026-11": monetization_nov},
        FINANCE: {"2026-10": finance, "2026-11": None},
        PAYMENT: {"2026-10": payment_oct},
        UNPERFORMED: {"2026-10": bridge_oct.get("unperformed_deferred_revenue"), "2026-11": None if bridge_nov is None else bridge_nov.get("unperformed_deferred_revenue")},
        PRIOR_RELEASED: {"2026-10": bridge_oct.get("prior_deferred_revenue_released"), "2026-11": None if bridge_nov is None else bridge_nov.get("prior_deferred_revenue_released")},
        REBATE: {"2026-10": bridge_oct.get("channel_rebate_accrued"), "2026-11": None if bridge_nov is None else bridge_nov.get("channel_rebate_accrued")},
        VAT: {"2026-10": bridge_oct.get("vat_tax_deduction"), "2026-11": None if bridge_nov is None else bridge_nov.get("vat_tax_deduction")},
        BAD_DEBT: {"2026-10": bridge_oct.get("bad_debt_provision"), "2026-11": None if bridge_nov is None else bridge_nov.get("bad_debt_provision")},
        INVENTORY: {day: _inventory_daily(ds, day) for day in ("2026-10-01", "2026-10-15", "2026-10-28", "2026-10-29", "2026-10-30")},
    }

    metric_groups: dict[str, dict[str, dict[str, dict[str, float]]]] = {
        SALES: {
            GROUP_REGION: {
                "2026-10": _group_sales_by(ds, month="2026-10", dim_column="region_code"),
                "2026-11": _group_sales_by(ds, month="2026-11", dim_column="region_code"),
            },
            GROUP_INDUSTRY: {
                "2026-10": _group_sales_by(ds, month="2026-10", dim_column="industry_lvl1_code"),
                "2026-11": _group_sales_by(ds, month="2026-11", dim_column="industry_lvl1_code"),
            },
        },
        PAYMENT: {
            GROUP_REGION: {
                "2026-10": _group_payment_by(ds, month="2026-10", dim_column="region_code"),
            },
            GROUP_INDUSTRY: {
                "2026-10": _group_payment_by(ds, month="2026-10", dim_column="industry_lvl1_code"),
            },
        },
    }
    metric_daily: dict[str, dict[str, float]] = {
        PAYMENT: {
            day: _payment_daily(ds, day)
            for day in ("2026-10-01", "2026-10-08", "2026-10-15", "2026-10-22", "2026-10-28")
        },
        INVENTORY: {
            day: _inventory_daily(ds, day)
            for day in ("2026-10-01", "2026-10-15", "2026-10-28", "2026-10-29", "2026-10-30")
        },
    }

    return {
        "rng_seed": ds.meta["rng_seed"],
        "total_rows": ds.meta["total_rows"],
        "row_counts": {k: len(v) for k, v in ds.tables.items()},
        "traps": {
            "TRAP-01": {
                "sales_net_revenue": sales,
                "monetization_net_revenue": monetization,
                "finance_net_revenue_2026_10": finance,
                "bridge_lhs": lhs,
                "bridge_rhs": finance,
                "bridge_residual": round(lhs - finance, 2) if finance is not None else None,
            },
            "TRAP-02": {"fanout_ratio": _fanout_ratio(ds)},
            "TRAP-03": {"cross_period_sum_ratio": _inventory_ratio(ds)},
            "TRAP-04": {
                "cust_108_as_was": {"CN_EAST_days": "2026-10-01..2026-10-14",
                                    "CN_SOUTH_days": "2026-10-15..2026-10-31"},
                "cust_108_scd_rows": len(cust108),
                "half_open_interval": "[eff_start_dt, eff_end_dt) with eff_end_dt IS NULL = current",
            },
            "TRAP-05": {
                "finance_2026_11_locked": False,
                "expected": "DATA_NOT_READY / ABSTAIN_NULL",
                "forbidden": "0",
            },
            "TRAP-06": {
                "industry_beauty": {"code": "IND_BEAUTY_04", "name": "化妆品及个护"},
                "brand_apple": "Apple Inc.",
            },
            "TRAP-07": _margin_decomposition(ds),
            "TRAP-08": {
                "refund_null_ratio": refund_null_ratio,
                "fraud_merchant_valid_orders": 0,
                "fraud_merchant_tickets": 500,
                "no_black_edge_ratio": round((1000 - 1) / 1000, 6),
            },
            "TRAP-09": {
                "T_SMALL_L2_customers": 4,
                "T_SAL_8_people": 8,
                "T_DOM_people": 10,
                "T_DOM_top1_share": 0.86,
                "l2_min_k": 5,
                "l3_l4_min_k": 10,
                "dominance_threshold": 0.80,
            },
            "TRAP-10": {
                "identities": ["u_sales_east", "u_sales_south", "u_exec_ceo", "u_fin_analyst"],
                "transfer_event": {"user_id": "u_sales_east", "from": "CN_EAST", "to": "CN_SOUTH"},
            },
        },
        "metrics": metric_values,
        "metric_groups": metric_groups,
        "metric_daily": metric_daily,
        "health": _health_scores(ds),
    }


def write_oracle(path: Path, seed: int | None = None) -> dict[str, Any]:
    oracle = build_oracle(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(oracle, ensure_ascii=False, indent=2), encoding="utf-8")
    return oracle


__all__ = ["build_oracle", "write_oracle"]
