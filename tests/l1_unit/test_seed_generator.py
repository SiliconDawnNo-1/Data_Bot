"""种子工厂与独立 Oracle 的陷阱真值断言（纯内存，无 DB / 无 LLM）。"""

from __future__ import annotations

import json

import pytest
from databot_seed.generator import (
    FINANCE_NET_CENTS,
    MONETIZATION_NET_CENTS,
    SALES_NET_REVENUE_CENTS,
    build_dataset,
)
from databot_seed.oracle import build_oracle


@pytest.fixture(scope="module")
def oracle() -> dict:
    return build_oracle()


def test_dataset_is_deterministic() -> None:
    assert json.dumps(build_oracle(), sort_keys=True) == json.dumps(build_oracle(), sort_keys=True)


def test_row_budget_respected() -> None:
    ds = build_dataset()
    assert ds.total_rows() < 300_000
    for domain, rows in ds.meta["domains"].items():
        assert rows < 50_000, f"{domain} 超出单域 5 万行预算"


def test_trap01_department_gap_and_bridge_closure(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-01"]
    assert trap["sales_net_revenue"] == SALES_NET_REVENUE_CENTS / 100
    assert trap["monetization_net_revenue"] == MONETIZATION_NET_CENTS / 100
    assert trap["finance_net_revenue_2026_10"] == FINANCE_NET_CENTS / 100
    assert trap["bridge_residual"] == 0.0


def test_trap02_fanout_ratio_is_exactly_3_42(oracle: dict) -> None:
    assert oracle["traps"]["TRAP-02"]["fanout_ratio"] == 3.42


def test_trap03_semi_additive_inventory(oracle: dict) -> None:
    assert oracle["traps"]["TRAP-03"]["cross_period_sum_ratio"] == 30.0


def test_trap04_scd2_mid_month_transfer(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-04"]
    assert trap["cust_108_scd_rows"] == 2
    assert "2026-10-15" in trap["cust_108_as_was"]["CN_SOUTH_days"]


def test_trap05_finance_period_not_ready(oracle: dict) -> None:
    assert oracle["traps"]["TRAP-05"]["finance_2026_11_locked"] is False
    assert oracle["metrics"]["metric://finance/net_revenue@v1"]["2026-11"] is None


def test_trap06_zero_hallucination_enums(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-06"]
    assert trap["industry_beauty"]["code"] == "IND_BEAUTY_04"
    assert trap["brand_apple"] == "Apple Inc."


def test_trap07_margin_decomposition_exact(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-07"]
    assert trap["total_delta_pp"] == pytest.approx(-2.40, abs=1e-4)
    assert trap["mix_effect_pp"] == pytest.approx(-0.65, abs=1e-4)
    assert trap["rate_effect_pp"] == pytest.approx(-1.75, abs=1e-4)
    assert trap["mix_effect_pp"] + trap["rate_effect_pp"] == pytest.approx(trap["total_delta_pp"], abs=1e-6)


def test_trap08_null_refund_fraud_and_health(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-08"]
    assert trap["refund_null_ratio"] == 0.99
    assert trap["no_black_edge_ratio"] == 0.999
    health = oracle["health"]
    assert health["fraud_service_subscore"] == 0.0  # 0 单高客诉严禁拿满分
    assert health["non_null_ratio"] == 1.0          # 99.9% 无黑产商户零 NULL 湮灭
    assert 0.0 <= health["min_score"] <= health["max_score"] <= 100.0


def test_trap09_privacy_constants(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-09"]
    assert trap["T_SMALL_L2_customers"] == 4
    assert trap["T_SAL_8_people"] == 8
    assert trap["T_DOM_people"] == 10
    assert trap["T_DOM_top1_share"] == 0.86
    assert trap["l3_l4_min_k"] == 10


def test_trap10_identities(oracle: dict) -> None:
    trap = oracle["traps"]["TRAP-10"]
    assert len(trap["identities"]) == 4
    assert trap["transfer_event"] == {"user_id": "u_sales_east", "from": "CN_EAST", "to": "CN_SOUTH"}
