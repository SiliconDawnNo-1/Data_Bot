"""权重归一化纯函数与本体/DAG 文档契约测试。"""

from __future__ import annotations

import pytest
from contracts.ontology_and_dag import (
    WeightOverrideError,
    metric_dag,
    normalize_weights,
    ontology,
)
from hypothesis import given, settings
from hypothesis import strategies as st

CODES = ("w_growth", "w_fulfillment", "w_service", "w_safety")
BASE = {"w_growth": 0.35, "w_fulfillment": 0.25, "w_service": 0.25, "w_safety": 0.15}
EPS = 1.0e-9


def test_no_override_returns_base() -> None:
    assert normalize_weights({}, BASE, allowed_codes=CODES) == pytest.approx(BASE)


def test_single_override_renormalizes_rest_proportionally() -> None:
    result = normalize_weights({"w_service": 0.40}, BASE, allowed_codes=CODES)
    assert result["w_service"] == 0.40
    assert sum(result.values()) == pytest.approx(1.0, abs=EPS)
    # 其余三项保持原始比例 (0.35 : 0.25 : 0.15)
    rest_total = 0.60
    assert result["w_growth"] / result["w_fulfillment"] == pytest.approx(0.35 / 0.25)
    assert sum(result[c] for c in ("w_growth", "w_fulfillment", "w_safety")) == pytest.approx(rest_total)


def test_unknown_key_is_rejected_with_stable_code() -> None:
    with pytest.raises(WeightOverrideError) as exc:
        normalize_weights({"w_servce": 0.4}, BASE, allowed_codes=CODES)
    assert exc.value.code == "ERR_INVALID_WEIGHT_OVERRIDE"


def test_out_of_range_value_is_rejected() -> None:
    with pytest.raises(WeightOverrideError) as exc:
        normalize_weights({"w_service": 1.2}, BASE, allowed_codes=CODES)
    assert exc.value.code == "ERR_INVALID_WEIGHT_OVERRIDE"


def test_override_sum_gt_one_is_rejected() -> None:
    with pytest.raises(WeightOverrideError) as exc:
        normalize_weights({"w_service": 0.6, "w_safety": 0.5}, BASE, allowed_codes=CODES)
    assert exc.value.code == "ERR_WEIGHT_SUM_EXCEEDS_ONE"


def test_full_override_sum_not_one_is_rejected() -> None:
    # 全量覆盖但和 < 1（如 0.9）：必须报 NOT_ONE 而不是“按比例补齐”
    with pytest.raises(WeightOverrideError) as exc:
        normalize_weights({"w_growth": 0.3, "w_fulfillment": 0.2, "w_service": 0.2, "w_safety": 0.2}, BASE,
                          allowed_codes=CODES)
    assert exc.value.code == "ERR_WEIGHT_SUM_NOT_ONE"


def test_full_override_sum_gt_one_is_rejected_as_exceeds() -> None:
    with pytest.raises(WeightOverrideError) as exc:
        normalize_weights({"w_growth": 0.3, "w_fulfillment": 0.3, "w_service": 0.3, "w_safety": 0.3}, BASE,
                          allowed_codes=CODES)
    assert exc.value.code == "ERR_WEIGHT_SUM_EXCEEDS_ONE"


def test_full_override_sum_one_is_accepted() -> None:
    overrides = {"w_growth": 0.4, "w_fulfillment": 0.2, "w_service": 0.3, "w_safety": 0.1}
    assert normalize_weights(overrides, BASE, allowed_codes=CODES) == pytest.approx(overrides)


def test_zero_base_rest_degrades_to_equal_split() -> None:
    base = {"w_growth": 1.0, "w_fulfillment": 0.0, "w_service": 0.0, "w_safety": 0.0}
    result = normalize_weights({"w_growth": 0.4}, base, allowed_codes=CODES)
    assert result["w_growth"] == 0.4
    assert result["w_fulfillment"] == pytest.approx(0.2)
    assert result["w_service"] == pytest.approx(0.2)
    assert result["w_safety"] == pytest.approx(0.2)


@settings(max_examples=500, deadline=None)
@given(
    raw=st.lists(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
                 min_size=4, max_size=4),
    picks=st.lists(st.booleans(), min_size=4, max_size=4),
    values=st.lists(st.floats(min_value=0.0, max_value=0.3, allow_nan=False, allow_infinity=False),
                    min_size=4, max_size=4),
)
def test_property_sum_is_one_and_bounds(raw: list[float], picks: list[bool], values: list[float]) -> None:
    total = sum(raw)
    if total <= 0:
        raw = [0.25, 0.25, 0.25, 0.25]
        total = 1.0
    base = {code: value / total for code, value in zip(CODES, raw, strict=True)}
    overrides = {code: value for code, pick, value in zip(CODES, picks, values, strict=True) if pick}
    if sum(overrides.values()) > 1.0:
        return
    if len(overrides) == len(CODES) and abs(sum(overrides.values()) - 1.0) > EPS:
        # 全量覆盖：和必须恰为 1，否则应被拒绝
        with pytest.raises(WeightOverrideError):
            normalize_weights(overrides, base, allowed_codes=CODES)
        return
    result = normalize_weights(overrides, base, allowed_codes=CODES)
    assert sum(result.values()) == pytest.approx(1.0, abs=EPS)
    assert all(-EPS <= v <= 1.0 + EPS for v in result.values())
    for code, value in overrides.items():
        assert result[code] == value


def test_ontology_registers_expected_metrics_and_bridge_closure() -> None:
    doc = ontology()
    uris = {m.metric_uri for m in doc.metrics}
    assert len(uris) == 10
    assert "metric://sales/net_revenue@v1" in uris
    assert "metric://finance/net_revenue@v1" in uris
    bridge = doc.reconciliation_bridges[0]
    assert bridge.left_metric == "metric://sales/net_revenue@v1"
    assert any(item["uri"] == "metric://finance/prior_deferred_revenue_released@v1" for item in
               bridge.diff_component_uris)


def test_metric_dag_weights_and_defaults() -> None:
    dag = metric_dag()
    assert dag.metric_uri == "metric://sales/merchant_comprehensive_health_score@v3"
    assert dag.additivity == "NON_ADDITIVE_COMPOSITE"
    assert dag.defaults() == pytest.approx(BASE)
    assert dag.weight_contract.allowed_weight_codes == CODES
    assert dag.pruning_guardrails["require_dqc_status"] == "PASSED"
    # Stage 4 必须从权威骨架 LEFT JOIN 出发
    assert dag.stages[-1]["join_strategy"] == "SKELETON_LEFT_JOIN_ON_GRAIN"
