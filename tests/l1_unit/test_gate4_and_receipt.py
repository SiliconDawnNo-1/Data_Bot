"""M3 L1：Gate 4 统计基线体检与三级凭证判定（纯函数）。"""

from __future__ import annotations

import pytest
from contracts.receipt import (
    Gate4Summary,
    derive_certification,
    make_receipt_id,
    result_fingerprint,
    to_jsonable,
)
from services.core.verification_harness import SanityBaseline, evaluate_gate4

pytestmark = pytest.mark.l1

METRIC = "metric://sales/net_revenue@v1"


def test_cold_start_is_exploratory_not_blocking() -> None:
    result = evaluate_gate4({METRIC: 1000.0}, baselines={}, max_zscore_by_metric={METRIC: 4.0})
    assert result.passed is False
    assert result.certification == "EXPLORATORY"
    assert result.reasons == (f"{METRIC}:COLD_START",)
    assert result.checked_metrics == (METRIC,)


def test_insufficient_history_points_is_cold_start() -> None:
    baseline = SanityBaseline(metric_uri=METRIC, history_point_count=29, mean_val=1000.0, stddev_val=10.0)
    result = evaluate_gate4({METRIC: 1000.0}, baselines={METRIC: baseline}, max_zscore_by_metric={METRIC: 4.0})
    assert result.certification == "EXPLORATORY"


def test_warm_baseline_within_zscore_is_certified() -> None:
    baseline = SanityBaseline(metric_uri=METRIC, history_point_count=40, mean_val=1000.0, stddev_val=10.0)
    result = evaluate_gate4({METRIC: 1020.0}, baselines={METRIC: baseline}, max_zscore_by_metric={METRIC: 4.0})
    assert result.passed is True
    assert result.certification == "CERTIFIED"


def test_warm_baseline_drift_downgrades_to_exploratory() -> None:
    baseline = SanityBaseline(metric_uri=METRIC, history_point_count=40, mean_val=1000.0, stddev_val=10.0)
    result = evaluate_gate4({METRIC: 1600.0}, baselines={METRIC: baseline}, max_zscore_by_metric={METRIC: 4.0})
    assert result.passed is False
    assert result.certification == "EXPLORATORY"
    assert any("ZSCORE_DRIFT" in reason for reason in result.reasons)


def test_p01_p99_fallback_without_stddev() -> None:
    baseline = SanityBaseline(metric_uri=METRIC, history_point_count=40, p01_val=100.0, p99_val=200.0)
    within = evaluate_gate4({METRIC: 150.0}, baselines={METRIC: baseline}, max_zscore_by_metric={METRIC: 4.0})
    outside = evaluate_gate4({METRIC: 250.0}, baselines={METRIC: baseline}, max_zscore_by_metric={METRIC: 4.0})
    assert within.certification == "CERTIFIED"
    assert outside.certification == "EXPLORATORY"
    assert any("OUT_OF_P01_P99" in reason for reason in outside.reasons)


def test_not_ready_metric_values_are_skipped() -> None:
    result = evaluate_gate4({METRIC: None}, baselines={}, max_zscore_by_metric={})
    assert result.checked_metrics == ()
    assert result.certification == "CERTIFIED"


def test_certification_derivation_precedence() -> None:
    exploratory = Gate4Summary(passed=False, certification="EXPLORATORY")
    certified = Gate4Summary(passed=True, certification="CERTIFIED")
    assert derive_certification(has_not_ready_metrics=True, gate4=certified, status="DELIVERED") == "PARTIAL_NOT_READY"
    assert derive_certification(has_not_ready_metrics=False, gate4=exploratory, status="DELIVERED") == "EXPLORATORY"
    assert derive_certification(has_not_ready_metrics=False, gate4=certified, status="DELIVERED") == "CERTIFIED"
    assert derive_certification(has_not_ready_metrics=True, gate4=certified, status="CANCELLED") == "EXPLORATORY"


def test_result_fingerprint_is_type_insensitive_and_deterministic() -> None:
    from decimal import Decimal

    first = result_fingerprint(((Decimal("123.450000"), None),))
    second = result_fingerprint(((123.45, None),))
    assert first == second
    assert first != result_fingerprint(((123.45, 0),))


def test_to_jsonable_handles_dates_and_bytes() -> None:
    from datetime import date

    assert to_jsonable(date(2026, 10, 1)) == "2026-10-01"
    assert to_jsonable(b"abc") == "YWJj"


def test_receipt_id_stable() -> None:
    args = {"trace_id": "trace-1", "safe_result_key": "k" * 64, "result_hash": "h" * 64}
    assert make_receipt_id(**args) == make_receipt_id(**args)
    assert len(make_receipt_id(**args)) == 32


def test_result_fingerprint_is_row_order_sensitive() -> None:
    assert result_fingerprint(((1.0, 2.0),)) != result_fingerprint(((2.0, 1.0),))


def test_dsl_hash_is_order_sensitive_for_metric_refs() -> None:
    from services.core.semantic_compiler import canonical_dsl_hash, default_catalog

    from tests.support import anchor, candidate, metric_plan

    catalog = default_catalog()
    first = candidate(catalog, "mc_1", "metric://sales/net_revenue@v1")
    second = candidate(catalog, "mc_2", "metric://sales/payment_collected@v1")
    time_anchor = anchor()
    plan_ab = metric_plan(catalog, candidates=[first, second], time_anchor=time_anchor)
    plan_ba = metric_plan(catalog, candidates=[second, first], time_anchor=time_anchor)
    assert canonical_dsl_hash(plan_ab) != canonical_dsl_hash(plan_ba)


def test_warm_baseline_without_threshold_is_not_falsely_certified() -> None:
    baseline = SanityBaseline(metric_uri=METRIC, history_point_count=40, mean_val=1000.0, stddev_val=10.0)
    result = evaluate_gate4({METRIC: 1000.0}, baselines={METRIC: baseline}, max_zscore_by_metric={})
    assert result.certification == "EXPLORATORY"
    assert any("NO_BASELINE_THRESHOLD" in reason for reason in result.reasons)
