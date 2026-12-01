"""L1：无网白名单统计沙箱 — 四个确定性归因纯函数 + 白名单/超时执行器。"""

from __future__ import annotations

import time

import pytest
from databot_seed.generator import build_dataset
from services.core.sandbox import (
    CohortCurve,
    SandboxError,
    SandboxExecutionError,
    SandboxPolicy,
    SandboxRunner,
    adtributor_surprise,
    cohort_curve_drift,
    mix_vs_rate_shift,
    sandbox_policy,
    waterfall_bridge,
)

# --------------------------------------------------------------------------
# 1) Mix-vs-Rate：TRAP-07 埋点必须精确复现 -2.40pp = -0.65pp + -1.75pp
# --------------------------------------------------------------------------


def _margin_rows(month: str):
    rows = build_dataset().rows("dws_merchant_margin_m")
    return [row for row in rows if row["stat_month"] == month]


def test_mix_vs_rate_reproduces_trap07_exactly() -> None:
    result = mix_vs_rate_shift(
        _margin_rows("2026-09"),
        _margin_rows("2026-10"),
        group_key="merchant_id",
        revenue_key="revenue_amt",
        profit_key="gross_profit_amt",
    )
    assert result.base_total == pytest.approx(0.3565, abs=1e-12)
    assert result.current_total == pytest.approx(0.3325, abs=1e-12)
    assert result.total_delta * 100 == pytest.approx(-2.40, abs=1e-6)
    assert result.mix_effect * 100 == pytest.approx(-0.65, abs=1e-6)
    assert result.rate_effect * 100 == pytest.approx(-1.75, abs=1e-6)
    assert result.residual == pytest.approx(0.0, abs=1e-12)
    assert result.balanced is True
    # 恒等式：mix + rate == total（机器可验证的可加性）
    assert (result.mix_effect + result.rate_effect) == pytest.approx(result.total_delta, abs=1e-12)


def test_mix_vs_rate_ranks_affected_segments_first() -> None:
    result = mix_vs_rate_shift(
        _margin_rows("2026-09"),
        _margin_rows("2026-10"),
        group_key="merchant_id",
    )
    assert len(result.segments) == 3
    affected = [segment for segment in result.segments if segment.group_key.startswith("M_MARGIN_A")]
    for segment in affected:
        assert segment.base_rate == pytest.approx(0.20, abs=1e-12)
        assert segment.current_rate == pytest.approx(0.13, abs=1e-12)


def test_mix_vs_rate_rejects_group_mismatch() -> None:
    baseline = [{"m": "A", "rev": 100.0, "gp": 20.0}, {"m": "B", "rev": 100.0, "gp": 40.0}]
    current = [{"m": "A", "rev": 100.0, "gp": 20.0}, {"m": "C", "rev": 100.0, "gp": 40.0}]
    with pytest.raises(SandboxError) as exc:
        mix_vs_rate_shift(baseline, current, group_key="m", revenue_key="rev", profit_key="gp")
    assert exc.value.code == "ERR_SANDBOX_GROUP_MISMATCH"


# --------------------------------------------------------------------------
# 2) Adtributor Surprise：Top-K 根因切片按解释力降序
# --------------------------------------------------------------------------


def test_adtributor_surprise_ranks_largest_shift() -> None:
    baseline = [{"dim": "A", "value": 60.0}, {"dim": "B", "value": 40.0}]
    current = [{"dim": "A", "value": 20.0}, {"dim": "B", "value": 80.0}]
    ranking = adtributor_surprise(baseline, current, group_key="dim", top_k=2)
    assert [item.group_key for item in ranking.items] == ["B", "A"]
    assert ranking.items[0].explanatory_power > ranking.items[1].explanatory_power > 0.0
    assert sum(item.normalized_share for item in ranking.items) == pytest.approx(1.0, abs=1e-12)


def test_adtributor_surprise_handles_new_slice_and_top_k() -> None:
    baseline = [{"dim": "A", "value": 100.0}, {"dim": "B", "value": 100.0}]
    current = [
        {"dim": "A", "value": 100.0},
        {"dim": "B", "value": 100.0},
        {"dim": "C", "value": 100.0},
    ]
    ranking = adtributor_surprise(baseline, current, group_key="dim", top_k=1)
    assert len(ranking.items) == 1
    assert ranking.items[0].group_key == "C"
    assert ranking.items[0].surprise > 0.0


# --------------------------------------------------------------------------
# 3) 同期群留存漂移：断崖期与渠道剪刀差
# --------------------------------------------------------------------------


def test_cohort_curve_detects_cliff_and_scissors() -> None:
    curves = [
        CohortCurve("2026-08", (1.0, 0.62, 0.40, 0.34, None), segment="CN_EAST"),
        CohortCurve("2026-09", (1.0, 0.80, 0.35, 0.30, None), segment="CN_SOUTH"),
        CohortCurve("2026-10", (1.0, 0.60, 0.52, 0.48, None), segment="CN_EAST"),
    ]
    result = cohort_curve_drift(curves, cliff_drop_threshold=0.40)
    assert result.cliff_curves == ("2026-09",)
    cliff = next(stat for stat in result.curves if stat.curve_id == "2026-09")
    assert cliff.cliff_period == 2
    assert cliff.cliff_drop == pytest.approx(0.45, abs=1e-12)
    assert result.scissors_period is not None
    assert result.scissors_gap is not None and result.scissors_gap > 0.0
    assert result.slope_drift is not None and result.slope_drift > 0.0


def test_cohort_curve_rejects_out_of_range_retention() -> None:
    with pytest.raises(SandboxError):
        cohort_curve_drift([CohortCurve("bad", (1.0, 1.4))])


# --------------------------------------------------------------------------
# 4) 瀑布桥：残差校验
# --------------------------------------------------------------------------


def test_waterfall_bridge_balances_trap07_margin() -> None:
    result = waterfall_bridge(
        0.3565,
        0.3325,
        [("结构效应", -0.0065), ("费率效应", -0.0175)],
    )
    assert result.total_delta * 100 == pytest.approx(-2.40, abs=1e-9)
    assert result.residual == pytest.approx(0.0, abs=1e-12)
    assert result.balanced is True
    assert [item.label for item in result.items] == ["结构效应", "费率效应"]
    assert sum(item.share for item in result.items) == pytest.approx(1.0, abs=1e-12)


def test_waterfall_bridge_rejects_unbalanced_adjustments() -> None:
    with pytest.raises(SandboxError) as exc:
        waterfall_bridge(100.0, 80.0, [("漏项", -10.0)])
    assert exc.value.code == "ERR_SANDBOX_BRIDGE_RESIDUAL"


# --------------------------------------------------------------------------
# 执行器：白名单 + 无网策略 + 超时
# --------------------------------------------------------------------------


def test_sandbox_policy_reads_guardrails() -> None:
    policy = sandbox_policy()
    assert policy.timeout_ms == 3000
    assert policy.network_disabled is True
    assert policy.whitelist == {
        "adtributor_surprise",
        "mix_vs_rate_shift",
        "cohort_curve_drift",
        "waterfall_bridge",
    }


def test_runner_marks_output_exploratory() -> None:
    runner = SandboxRunner()
    result = runner.run(
        "waterfall_bridge",
        0.3565,
        0.3325,
        [("结构效应", -0.0065), ("费率效应", -0.0175)],
    )
    assert result.certification_level == "EXPLORATORY"
    assert result.value.balanced is True


def test_runner_rejects_non_whitelisted_function() -> None:
    runner = SandboxRunner()
    with pytest.raises(SandboxExecutionError) as exc:
        runner.run("eval")
    assert exc.value.code == "ERR_SANDBOX_FUNCTION_NOT_WHITELISTED"


def test_runner_enforces_network_policy() -> None:
    runner = SandboxRunner(
        policy=SandboxPolicy(
            whitelist=frozenset({"waterfall_bridge"}), timeout_ms=1000, network_disabled=False
        )
    )
    with pytest.raises(SandboxExecutionError) as exc:
        runner.run("waterfall_bridge", 1.0, 1.0, [])
    assert exc.value.code == "ERR_SANDBOX_NETWORK_POLICY_INVALID"


def test_runner_times_out_slow_function() -> None:
    def slow() -> None:
        time.sleep(0.5)

    runner = SandboxRunner(
        policy=SandboxPolicy(whitelist=frozenset({"slow"}), timeout_ms=50, network_disabled=True),
        functions={"slow": slow},
    )
    with pytest.raises(SandboxExecutionError) as exc:
        runner.run("slow")
    assert exc.value.code == "ERR_SANDBOX_TIMEOUT"


def test_timeout_does_not_poison_subsequent_calls() -> None:
    def slow() -> None:
        time.sleep(0.2)

    runner = SandboxRunner(
        policy=SandboxPolicy(
            whitelist=frozenset({"slow", "waterfall_bridge"}), timeout_ms=30, network_disabled=True
        ),
        functions={"slow": slow, "waterfall_bridge": waterfall_bridge},
    )
    with pytest.raises(SandboxExecutionError) as exc:
        runner.run("slow")
    assert exc.value.code == "ERR_SANDBOX_TIMEOUT"
    # 超时线程不得污染后续毫秒级调用
    result = runner.run("waterfall_bridge", 0.3565, 0.3325, [("结构", -0.0065), ("费率", -0.0175)])
    assert result.value.balanced is True
