"""L2 评测集与 Wilson 统计的纯函数契约（无 DB / 无网络）。"""

from __future__ import annotations

import pytest
from databot_seed.l2_eval import build_l2_eval

from tests.l2_oracle.l2_harness import wilson_lower_bound

pytestmark = pytest.mark.l1


def test_l2_eval_is_deterministic_and_stratified() -> None:
    first = build_l2_eval()
    second = build_l2_eval()
    assert first["questions"] == second["questions"]
    assert first["total"] == 300
    assert len(first["metric_counts"]) == 10
    assert set(first["metric_counts"].values()) == {30}
    ids = [question["id"] for question in first["questions"]]
    assert len(ids) == len(set(ids)) == 300
    queries = [question["query"] for question in first["questions"]]
    assert len(queries) == len(set(queries)) == 300


def test_l2_eval_covers_intents_and_trap_boundaries() -> None:
    payload = build_l2_eval()
    categories = {question["category"] for question in payload["questions"]}
    assert {
        "BASELINE",
        "TIME_COMPARISON",
        "DRILL_DOWN",
        "WHAT_IF",
        "GUIDED",
        "SAME_WORD_AMBIGUITY",
    } <= categories
    intents = {question["expected_intent"] for question in payload["questions"]}
    assert {
        "METRIC_QUERY",
        "MULTI_DIM_DRILL_DOWN",
        "WHAT_IF_WEIGHT_SIMULATION",
        "GUIDED_DISCOVERY",
    } <= intents
    unlocked = [q for q in payload["questions"] if q["expected_status"] == "DATA_NOT_READY"]
    assert unlocked
    assert all(q["expected_value"] is None for q in unlocked)
    assert all(q["expected_metric"] for q in unlocked)
    assert all(q["expected_comparison"] == "MOM" for q in payload["questions"] if q["category"] == "TIME_COMPARISON")
    drill = [q for q in payload["questions"] if q["category"] == "DRILL_DOWN"]
    assert len(drill) >= 8
    for question in drill:
        assert question["expected_group_dim"].startswith("dim://sales/")
        assert sum(question["expected_group_values"].values()) > 0


@pytest.mark.parametrize(
    ("successes", "total", "expected"),
    [
        (300, 300, 0.987357),
        (294, 300, 0.957060),
        (285, 300, 0.919153),
        (0, 0, 1.0),
    ],
)
def test_wilson_lower_bound_reference_values(successes: int, total: int, expected: float) -> None:
    assert wilson_lower_bound(successes, total) == pytest.approx(expected, abs=2e-5)
