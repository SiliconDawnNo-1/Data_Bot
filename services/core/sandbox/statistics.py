"""无网白名单统计沙箱：四个经 TDD 审计的确定性归因纯函数（零 LLM 口算）。

约束（见 ``config/guardrails.yaml → lanes.L2_RCA_SKILL`` 与 ADR-0002 P0-4）：

- **纯函数**：无 I/O、无网络、无随机、无全局状态；相同输入永远得到相同输出；
- **单位纪律**：内部一律用原始比率/金额，向上层返回比率（百分比由调用方 ×100）；
- **零静默**：输入缺失、分组不一致、除零等一律抛 :class:`SandboxError`，
  绝不返回 0 或 ``NaN`` 冒充结果；
- **可加性残差**：Mix-vs-Rate 与 Waterfall 必须满足 ``残差 ≈ 0``，否则显式报错。

四个算子：

1. :func:`mix_vs_rate_shift` —— 结构效应 + 费率效应的精确两分解（TRAP-07）；
2. :func:`adtributor_surprise` —— JS 散度 Surprise + 解释力排序（营收异动诊断）；
3. :func:`cohort_curve_drift` —— 同期群留存斜率、断崖期与渠道剪刀差；
4. :func:`waterfall_bridge` —— 瀑布桥调节项逐项明细与残差校验。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from contracts.sandbox import (
    CohortCurve,
    CohortCurveStats,
    CohortDriftResult,
    MixRateShiftResult,
    SandboxError,
    SegmentShift,
    SurpriseItem,
    SurpriseRanking,
    WaterfallItem,
    WaterfallResult,
)

#: 对数/占比边界的数值保护（只用于把 0 概率抬离 log 奇点，不参与业务取整）。
EPSILON = 1e-12


# --------------------------------------------------------------------------
# 通用校验
# --------------------------------------------------------------------------


def _number(row: Mapping[str, Any], key: str, *, where: str) -> float:
    if key not in row:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where} 缺少字段 {key!r}")
    raw = row[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where}.{key} 必须是数值，收到 {raw!r}")
    value = float(raw)
    if not math.isfinite(value):
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where}.{key} 必须是有限数值")
    return value


def _label(row: Mapping[str, Any], key: str, *, where: str) -> str:
    if key not in row or row[key] is None:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where} 缺少分组字段 {key!r}")
    return str(row[key])


def _ratio(numerator: float, denominator: float, *, where: str) -> float:
    if denominator <= 0.0:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where} 分母必须为正数")
    return numerator / denominator


# --------------------------------------------------------------------------
# 1) Mix-vs-Rate 精确分解（TRAP-07）
# --------------------------------------------------------------------------


def mix_vs_rate_shift(
    baseline_rows: Sequence[Mapping[str, Any]],
    current_rows: Sequence[Mapping[str, Any]],
    *,
    group_key: str,
    revenue_key: str = "revenue_amt",
    profit_key: str = "gross_profit_amt",
    tolerance: float = 1e-9,
) -> MixRateShiftResult:
    """把总比率变化精确分解为「结构效应 + 费率效应」。

    对第 ``g`` 组：``w`` = 收入权重，``m`` = 毛利率（利润/收入）。

    - 结构效应 ``mix = Σ (w_cur - w_base) * m_base``（基期费率下的份额迁移）；
    - 费率效应 ``rate = Σ w_cur * (m_cur - m_base)``（现期结构下的费率变化）；
    - 恒等式 ``total = mix + rate`` 成立，残差必须 ``≈ 0``（否则输入或算法有误）。

    ``E[f(X)]`` 的 Paasche 费率 + Laspeyres 结构组合在不引入交叉项时仍精确，
    因此在 TRAP-07 埋点上必然得到 ``-2.40pp = -0.65pp + -1.75pp``。
    """

    base = _aggregate_groups(
        baseline_rows, group_key=group_key, revenue_key=revenue_key, profit_key=profit_key, where="baseline"
    )
    current = _aggregate_groups(
        current_rows, group_key=group_key, revenue_key=revenue_key, profit_key=profit_key, where="current"
    )

    if set(base) != set(current):
        missing_current = sorted(set(base) - set(current))
        missing_base = sorted(set(current) - set(base))
        raise SandboxError(
            "ERR_SANDBOX_GROUP_MISMATCH",
            f"两期分组必须一致；缺失于现期={missing_current}，缺失于基期={missing_base}",
        )

    base_total = sum(item[0] for item in base.values())
    current_total = sum(item[0] for item in current.values())

    segments: list[SegmentShift] = []
    mix_effect = 0.0
    rate_effect = 0.0
    for key in sorted(base):
        base_rev, base_profit = base[key]
        current_rev, current_profit = current[key]
        base_weight = _ratio(base_rev, base_total, where=f"baseline[{key}] 收入占比")
        current_weight = _ratio(current_rev, current_total, where=f"current[{key}] 收入占比")
        base_rate = _ratio(base_profit, base_rev, where=f"baseline[{key}] 毛利率")
        current_rate = _ratio(current_profit, current_rev, where=f"current[{key}] 毛利率")
        mix_component = (current_weight - base_weight) * base_rate
        rate_component = current_weight * (current_rate - base_rate)
        mix_effect += mix_component
        rate_effect += rate_component
        segments.append(
            SegmentShift(
                group_key=key,
                base_weight=base_weight,
                current_weight=current_weight,
                base_rate=base_rate,
                current_rate=current_rate,
                mix_component=mix_component,
                rate_component=rate_component,
            )
        )

    base_total_rate = _ratio(
        sum(item[1] for item in base.values()), base_total, where="baseline 总毛利率"
    )
    current_total_rate = _ratio(
        sum(item[1] for item in current.values()), current_total, where="current 总毛利率"
    )
    total_delta = current_total_rate - base_total_rate
    residual = total_delta - (mix_effect + rate_effect)
    balanced = abs(residual) <= tolerance
    if not balanced:
        raise SandboxError(
            "ERR_SANDBOX_DECOMPOSITION_RESIDUAL",
            f"结构/费率分解残差 {residual!r} 超出容差 {tolerance!r}",
        )

    ranked = tuple(
        sorted(segments, key=lambda item: (-abs(item.total_component), item.group_key))
    )
    return MixRateShiftResult(
        base_total=base_total_rate,
        current_total=current_total_rate,
        total_delta=total_delta,
        mix_effect=mix_effect,
        rate_effect=rate_effect,
        residual=residual,
        balanced=balanced,
        segments=ranked,
    )


def _aggregate_groups(
    rows: Sequence[Mapping[str, Any]],
    *,
    group_key: str,
    revenue_key: str,
    profit_key: str,
    where: str,
) -> dict[str, tuple[float, float]]:
    grouped: dict[str, tuple[float, float]] = {}
    for position, row in enumerate(rows):
        key = _label(row, group_key, where=f"{where}[{position}]")
        revenue = _number(row, revenue_key, where=f"{where}[{position}]")
        profit = _number(row, profit_key, where=f"{where}[{position}]")
        if revenue <= 0.0:
            raise SandboxError(
                "ERR_SANDBOX_INVALID_INPUT", f"{where}[{position}] 收入必须为正数，收到 {revenue!r}"
            )
        prior_rev, prior_profit = grouped.get(key, (0.0, 0.0))
        grouped[key] = (prior_rev + revenue, prior_profit + profit)
    if not grouped:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where} 不得为空")
    return grouped


# --------------------------------------------------------------------------
# 2) Adtributor Surprise（营收异动诊断 Top-K 根因切片）
# --------------------------------------------------------------------------


def adtributor_surprise(
    baseline_rows: Sequence[Mapping[str, Any]],
    current_rows: Sequence[Mapping[str, Any]],
    *,
    group_key: str,
    value_key: str = "value",
    top_k: int = 3,
) -> SurpriseRanking:
    """Adtributor 的 JS 散度 Surprise + 解释力（Explanatory Power）Top-K 排序。

    ``p_e`` 为现期占现期总额比例，``q_e`` 为基期占基期总额比例：

    ``surprise = p·ln(p/q) + (1-p)·ln((1-p)/(1-q))``，``EP = surprise × p``。

    缺失分组按 0 处理（0 概率以 ``EPSILON`` 抬离奇点），保证新增/消失切片
    也能被稳定排序而非静默丢弃。
    """

    if top_k < 1:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", "top_k 必须 ≥ 1")
    base = _aggregate_values(baseline_rows, group_key=group_key, value_key=value_key, where="baseline")
    current = _aggregate_values(current_rows, group_key=group_key, value_key=value_key, where="current")
    base_total = sum(base.values())
    current_total = sum(current.values())
    if base_total <= 0.0 or current_total <= 0.0:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", "两期总额必须为正数")

    items: list[tuple[SurpriseItem, float]] = []
    for key in sorted(set(base) | set(current)):
        base_value = base.get(key, 0.0)
        current_value = current.get(key, 0.0)
        q = base_value / base_total
        p_share = current_value / current_total
        surprise = _js_surprise(p_share, q)
        items.append(
            (
                SurpriseItem(
                    group_key=key,
                    baseline_value=base_value,
                    current_value=current_value,
                    baseline_share=q,
                    current_share=p_share,
                    surprise=surprise,
                    explanatory_power=surprise * p_share,
                    normalized_share=0.0,
                ),
                surprise * p_share,
            )
        )

    total_ep = sum(item[1] for item in items)
    ranked = sorted(items, key=lambda pair: (-pair[1], pair[0].group_key))[:top_k]
    result: list[SurpriseItem] = []
    for item, ep in ranked:
        result.append(
            SurpriseItem(
                group_key=item.group_key,
                baseline_value=item.baseline_value,
                current_value=item.current_value,
                baseline_share=item.baseline_share,
                current_share=item.current_share,
                surprise=item.surprise,
                explanatory_power=ep,
                normalized_share=(ep / total_ep) if total_ep > 0.0 else 0.0,
            )
        )
    return SurpriseRanking(
        baseline_total=base_total, current_total=current_total, items=tuple(result)
    )


def _js_surprise(p: float, q: float) -> float:
    """JS 散度的逐元素项；对 p/q 取 0 或 1 的边界用 ``EPSILON`` 处理。"""

    p_ = min(max(p, 0.0), 1.0)
    q_ = min(max(q, 0.0), 1.0)
    total = 0.0
    if p_ > 0.0:
        total += p_ * math.log(p_ / max(q_, EPSILON))
    if p_ < 1.0:
        total += (1.0 - p_) * math.log((1.0 - p_) / max(1.0 - q_, EPSILON))
    return total


def _aggregate_values(
    rows: Sequence[Mapping[str, Any]], *, group_key: str, value_key: str, where: str
) -> dict[str, float]:
    grouped: dict[str, float] = {}
    for position, row in enumerate(rows):
        key = _label(row, group_key, where=f"{where}[{position}]")
        value = _number(row, value_key, where=f"{where}[{position}]")
        if value < 0.0:
            raise SandboxError(
                "ERR_SANDBOX_INVALID_INPUT",
                f"{where}[{position}].{value_key} 不得为负（Adtributor 只接受非负流量）",
            )
        grouped[key] = grouped.get(key, 0.0) + value
    if not grouped:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"{where} 不得为空")
    return grouped


# --------------------------------------------------------------------------
# 3) 同期群留存曲线漂移
# --------------------------------------------------------------------------


def cohort_curve_drift(
    curves: Sequence[CohortCurve],
    *,
    cliff_drop_threshold: float = 0.10,
    min_points_for_slope: int = 3,
) -> CohortDriftResult:
    """计算同期群留存斜率、断崖期与跨渠道剪刀差。

    - 斜率：观测点对期序号的最小二乘斜率（< ``min_points_for_slope`` 记为 ``None``）；
    - 断崖：单期连续下降幅度 > ``cliff_drop_threshold`` 的第一个期；
    - 剪刀差：同一期各 segment 平均留存的极差，取最大者；
    - ``slope_drift`` = 最后一期群斜率 − 其余期群斜率中位数（负值代表留存恶化）。
    """

    if not curves:
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", "同期群曲线不得为空")
    stats: list[CohortCurveStats] = []
    slopes: list[tuple[str, float]] = []
    for curve in curves:
        observed = [(index, value) for index, value in enumerate(curve.retention) if value is not None]
        for index, value in observed:
            if not (0.0 <= float(value) <= 1.0):
                raise SandboxError(
                    "ERR_SANDBOX_INVALID_INPUT",
                    f"{curve.curve_id} 第 {index} 期留存 {value!r} 超出 [0, 1]",
                )
        slope = (
            _least_squares_slope([(float(i), float(v)) for i, v in observed])
            if len(observed) >= min_points_for_slope
            else None
        )
        if slope is not None:
            slopes.append((curve.curve_id, slope))
        cliff_period, cliff_drop = _first_cliff(observed, threshold=cliff_drop_threshold)
        stats.append(
            CohortCurveStats(
                curve_id=curve.curve_id,
                segment=curve.segment,
                observed_periods=len(observed),
                slope=slope,
                cliff_period=cliff_period,
                cliff_drop=cliff_drop,
                latest_retention=float(observed[-1][1]) if observed else None,
            )
        )

    latest_slope = stats[-1].slope if stats else None
    prior = [s.slope for s in stats[:-1] if s.slope is not None]
    baseline_slope = _median(prior) if prior else None
    slope_drift = (
        latest_slope - baseline_slope
        if latest_slope is not None and baseline_slope is not None
        else None
    )

    scissors_period, scissors_gap, segment_latest = _scissors(curves)
    return CohortDriftResult(
        curves=tuple(stats),
        baseline_slope=baseline_slope,
        latest_slope=latest_slope,
        slope_drift=slope_drift,
        cliff_curves=tuple(s.curve_id for s in stats if s.has_cliff),
        scissors_period=scissors_period,
        scissors_gap=scissors_gap,
        segment_latest=segment_latest,
    )


def _least_squares_slope(points: Sequence[tuple[float, float]]) -> float:
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    variance = sum((x - mean_x) ** 2 for x, _ in points)
    if variance == 0.0:
        return 0.0
    covariance = sum((x - mean_x) * (y - mean_y) for x, y in points)
    return covariance / variance


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _first_cliff(
    observed: Sequence[tuple[int, float]], *, threshold: float
) -> tuple[int | None, float | None]:
    for (_, previous), (index, value) in zip(observed, observed[1:], strict=False):
        drop = float(previous) - float(value)
        if drop > threshold:
            return index, drop
    return None, None


def _scissors(
    curves: Sequence[CohortCurve],
) -> tuple[int | None, float | None, dict[str, float]]:
    by_segment: dict[str, dict[int, list[float]]] = {}
    for curve in curves:
        if curve.segment is None:
            continue
        for index, value in enumerate(curve.retention):
            if value is None:
                continue
            by_segment.setdefault(curve.segment, {}).setdefault(index, []).append(float(value))
    if len(by_segment) < 2:
        return None, None, {}
    widest_period: int | None = None
    widest_gap = -1.0
    for index in sorted({index for periods in by_segment.values() for index in periods}):
        means = [
            sum(periods[index]) / len(periods[index])
            for periods in by_segment.values()
            if index in periods
        ]
        if len(means) < 2:
            continue
        gap = max(means) - min(means)
        if gap > widest_gap:
            widest_gap = gap
            widest_period = index
    latest: dict[str, float] = {}
    for segment, periods in by_segment.items():
        last_index = max(periods)
        latest[segment] = sum(periods[last_index]) / len(periods[last_index])
    return widest_period, (widest_gap if widest_period is not None else None), latest


# --------------------------------------------------------------------------
# 4) 瀑布桥分解
# --------------------------------------------------------------------------


def waterfall_bridge(
    baseline_total: float,
    current_total: float,
    adjustments: Sequence[tuple[str, float]],
    *,
    residual_tolerance: float = 1e-6,
) -> WaterfallResult:
    """瀑布桥：``baseline + Σ adjustments`` 必须还原 ``current``（残差 ≤ 容差）。

    调节项按调用方给定顺序保留（瀑布图的阅读顺序即业务解释顺序），占比以
    ``|total_delta|`` 为分母；``total_delta == 0`` 时占比统一为 0。
    """

    base = float(baseline_total)
    current = float(current_total)
    if not math.isfinite(base) or not math.isfinite(current):
        raise SandboxError("ERR_SANDBOX_INVALID_INPUT", "两端总额必须是有限数值")
    labels: set[str] = set()
    values: list[tuple[str, float]] = []
    for label, value in adjustments:
        if not label:
            raise SandboxError("ERR_SANDBOX_INVALID_INPUT", "调节项标签不得为空")
        if label in labels:
            raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"调节项标签重复: {label}")
        labels.add(label)
        amount = float(value)
        if not math.isfinite(amount):
            raise SandboxError("ERR_SANDBOX_INVALID_INPUT", f"调节项 {label} 必须是有限数值")
        values.append((label, amount))

    total_delta = current - base
    reconstructed = base + sum(amount for _, amount in values)
    residual = current - reconstructed
    scale = max(1.0, abs(current), abs(base))
    balanced = abs(residual) <= residual_tolerance * scale
    if not balanced:
        raise SandboxError(
            "ERR_SANDBOX_BRIDGE_RESIDUAL",
            f"瀑布桥残差 {residual!r} 超出容差 {residual_tolerance!r}×{scale!r}",
        )
    items = tuple(
        WaterfallItem(
            label=label,
            value=amount,
            share=(amount / total_delta) if total_delta != 0.0 else 0.0,
        )
        for label, amount in values
    )
    return WaterfallResult(
        baseline_total=base,
        current_total=current,
        total_delta=total_delta,
        reconstructed_total=reconstructed,
        residual=residual,
        balanced=balanced,
        items=items,
    )


__all__ = [
    "CohortCurve",
    "CohortCurveStats",
    "CohortDriftResult",
    "MixRateShiftResult",
    "SandboxError",
    "SegmentShift",
    "SurpriseItem",
    "SurpriseRanking",
    "WaterfallItem",
    "WaterfallResult",
    "adtributor_surprise",
    "cohort_curve_drift",
    "mix_vs_rate_shift",
    "waterfall_bridge",
]
