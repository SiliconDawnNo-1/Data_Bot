"""Gate 4：分层统计基线 Z-Score 体检（非阻断，``MAX_BACKTRACK=0``）。

设计约束：
- 冷启动（历史点 < ``gate4_cold_start_min_history_points``）标 ``EXPLORATORY``，**不阻断**交付；
- 漂移判定优先用 ``mean/stddev`` 的 Z-Score，缺失时退化为 ``p01/p99`` 区间；
- 命中漂移只把凭证降级为 ``EXPLORATORY``，严禁触发隐藏回溯重查（guardrails §3）。
"""

from __future__ import annotations

from collections.abc import Mapping

from contracts.receipt import Gate4Summary
from pydantic import BaseModel, ConfigDict

from services.core.config import guardrails


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SanityBaseline(_Model):
    """``meta_metric_sanity_baseline`` 的只读投影。"""

    metric_uri: str
    history_point_count: int
    mean_val: float | None = None
    stddev_val: float | None = None
    p01_val: float | None = None
    p99_val: float | None = None


def evaluate_gate4(
    values: Mapping[str, float | None],
    *,
    baselines: Mapping[str, SanityBaseline | None],
    max_zscore_by_metric: Mapping[str, float],
    cold_start_min_points: int | None = None,
) -> Gate4Summary:
    """对每个指标的代表值执行统计体检；任何一项冷启动/漂移即整体 ``EXPLORATORY``。"""
    cold = cold_start_min_points or guardrails().verification_and_accuracy.gate4_cold_start_min_history_points
    checked: list[str] = []
    reasons: list[str] = []
    exploratory = False

    for metric_uri, value in values.items():
        if value is None:
            continue
        checked.append(metric_uri)
        baseline = baselines.get(metric_uri)
        if baseline is None or baseline.history_point_count < cold:
            exploratory = True
            reasons.append(f"{metric_uri}:COLD_START")
            continue

        evaluated = False
        if baseline.stddev_val is not None and baseline.stddev_val > 0 and baseline.mean_val is not None:
            limit = max_zscore_by_metric.get(metric_uri)
            if limit is not None:
                evaluated = True
                zscore = abs(value - baseline.mean_val) / baseline.stddev_val
                if zscore > limit:
                    exploratory = True
                    reasons.append(f"{metric_uri}:ZSCORE_DRIFT(z={zscore:.2f}>{limit:g})")
        if not evaluated:
            if baseline.p01_val is not None and baseline.p99_val is not None:
                evaluated = True
                if value < baseline.p01_val or value > baseline.p99_val:
                    exploratory = True
                    reasons.append(f"{metric_uri}:OUT_OF_P01_P99")
            else:
                # 基线已热但既无 Z 阈值也无分位区间：不得伪称已校验
                exploratory = True
                reasons.append(f"{metric_uri}:NO_BASELINE_THRESHOLD")

    return Gate4Summary(
        passed=not exploratory,
        certification="EXPLORATORY" if exploratory else "CERTIFIED",
        checked_metrics=tuple(checked),
        reasons=tuple(reasons),
    )


__all__ = ["Gate4Summary", "SanityBaseline", "evaluate_gate4"]
