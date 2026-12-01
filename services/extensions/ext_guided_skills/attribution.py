"""认证技能的确定性归因适配层：唯一允许的统计算子是 ``core/sandbox`` 白名单函数。

严禁在此写任何业务公式：Revenue → ``adtributor_surprise``；Margin → ``mix_vs_rate_shift``
（并用 ``waterfall_bridge`` 校验残差）；Cohort → ``cohort_curve_drift``。
输出一律标记 ``EXPLORATORY``，绝不冒充 Core 认证数值。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from contracts.sandbox import CohortCurve, SandboxExecution

from services.core.spi.protocols import SandboxOperator

from .definitions import SkillDefinition


@dataclass(frozen=True)
class AttributionOutcome:
    skill_uri: str
    operator: str
    certification_level: str
    summary: str
    root_causes: tuple[dict[str, Any], ...]
    payload: dict[str, Any] = field(default_factory=dict)


def run_attribution(
    skill: SkillDefinition,
    runner: SandboxOperator,
    *,
    baseline_rows: Sequence[Mapping[str, Any]] = (),
    current_rows: Sequence[Mapping[str, Any]] = (),
    curves: Sequence[CohortCurve] = (),
    group_key: str | None = None,
    top_k: int = 3,
) -> AttributionOutcome:
    operator = skill.attribution_operator
    if operator == "mix_vs_rate_shift":
        return _margin_attribution(
            skill, runner, baseline_rows, current_rows, group_key=group_key, top_k=top_k
        )
    if operator == "adtributor_surprise":
        return _revenue_attribution(
            skill, runner, baseline_rows, current_rows, group_key=group_key, top_k=top_k
        )
    if operator == "cohort_curve_drift":
        return _cohort_attribution(skill, runner, curves)
    raise AssertionError(f"未覆盖的归因算子: {operator}")


def _revenue_attribution(
    skill: SkillDefinition,
    runner: SandboxOperator,
    baseline_rows: Sequence[Mapping[str, Any]],
    current_rows: Sequence[Mapping[str, Any]],
    *,
    group_key: str | None,
    top_k: int,
) -> AttributionOutcome:
    key = group_key or skill.attribution_keys.group_key or "dimension_value"
    value_key = skill.attribution_keys.value_key or "value"
    result: SandboxExecution = runner.run(
        "adtributor_surprise",
        baseline_rows,
        current_rows,
        group_key=key,
        value_key=value_key,
        top_k=top_k,
    )
    ranking = result.value
    root_causes = tuple(
        {
            "code": f"SLICE_SURPRISE:{item.group_key}",
            "label": f"{item.group_key} 切片贡献解释力 {item.normalized_share:.1%}",
            "impact": item.current_value - item.baseline_value,
            "explanatory_share": item.normalized_share,
        }
        for item in ranking.items
    )
    top = ranking.items[0] if ranking.items else None
    summary = (
        f"营收 {ranking.baseline_total:,.2f} → {ranking.current_total:,.2f}，"
        + (
            f"Top-1 根因切片为 {top.group_key}（解释力 {top.normalized_share:.1%}）"
            if top is not None
            else "未发现显著异动切片"
        )
    )
    payload = {
        "baseline_total": ranking.baseline_total,
        "current_total": ranking.current_total,
        "slices": [
            {
                "key": item.group_key,
                "baseline_value": item.baseline_value,
                "current_value": item.current_value,
                "surprise": item.surprise,
                "explanatory_power": item.explanatory_power,
                "share": item.normalized_share,
            }
            for item in ranking.items
        ],
    }
    return AttributionOutcome(
        skill_uri=skill.skill_uri,
        operator=skill.attribution_operator,
        certification_level=result.certification_level,
        summary=summary,
        root_causes=root_causes,
        payload=payload,
    )


def _margin_attribution(
    skill: SkillDefinition,
    runner: SandboxOperator,
    baseline_rows: Sequence[Mapping[str, Any]],
    current_rows: Sequence[Mapping[str, Any]],
    *,
    group_key: str | None,
    top_k: int,
) -> AttributionOutcome:
    key = group_key or skill.attribution_keys.group_key or "merchant_id"
    revenue_key = skill.attribution_keys.revenue_key or "revenue_amt"
    profit_key = skill.attribution_keys.profit_key or "gross_profit_amt"
    shift: SandboxExecution = runner.run(
        "mix_vs_rate_shift",
        baseline_rows,
        current_rows,
        group_key=key,
        revenue_key=revenue_key,
        profit_key=profit_key,
    )
    result = shift.value
    bridge: SandboxExecution = runner.run(
        "waterfall_bridge",
        result.base_total,
        result.current_total,
        [("结构效应", result.mix_effect), ("费率效应", result.rate_effect)],
    )

    macro_causes: list[dict[str, Any]] = [
        {
            "code": "RATE_EFFECT",
            "label": "费率效应（同结构下各组毛利率变化）",
            "impact_pp": result.rate_effect * 100,
        },
        {
            "code": "MIX_EFFECT",
            "label": "结构效应（收入在高/低毛利组之间迁移）",
            "impact_pp": result.mix_effect * 100,
        },
    ]
    macro_causes.sort(key=lambda item: (-abs(item["impact_pp"]), item["code"]))
    segment_causes: list[dict[str, Any]] = []
    for segment in result.segments:
        delta_rate = segment.current_rate - segment.base_rate
        if abs(delta_rate) <= 1e-12:
            continue
        segment_causes.append(
            {
                "code": f"SEGMENT_RATE_DROP:{segment.group_key}",
                "label": (
                    f"{segment.group_key} 毛利率 {segment.base_rate:.2%}→{segment.current_rate:.2%}"
                ),
                "impact_pp": delta_rate * segment.current_weight * 100,
            }
        )
    segment_causes.sort(key=lambda item: (-abs(item["impact_pp"]), item["code"]))
    # 两大主效应始终优先（Top-3 必须命中结构 + 费率主线），切片仅作下钻补充。
    root_causes = tuple((macro_causes + segment_causes)[:top_k])

    summary = (
        f"毛利率 {result.base_total:.2%}→{result.current_total:.2%}"
        f"（{result.total_delta * 100:+.2f}pp）：结构效应 {result.mix_effect * 100:+.2f}pp"
        f" + 费率效应 {result.rate_effect * 100:+.2f}pp，残差 {result.residual:.2e}"
    )
    payload = {
        "baseline_margin": result.base_total,
        "current_margin": result.current_total,
        "total_delta_pp": result.total_delta * 100,
        "mix_effect_pp": result.mix_effect * 100,
        "rate_effect_pp": result.rate_effect * 100,
        "residual": result.residual,
        "segments": [
            {
                "group_key": segment.group_key,
                "base_weight": segment.base_weight,
                "current_weight": segment.current_weight,
                "base_rate": segment.base_rate,
                "current_rate": segment.current_rate,
                "mix_component_pp": segment.mix_component * 100,
                "rate_component_pp": segment.rate_component * 100,
            }
            for segment in result.segments
        ],
        "waterfall": [
            {"label": item.label, "value": item.value, "share": item.share}
            for item in bridge.value.items
        ],
        "waterfall_balanced": bridge.value.balanced,
    }
    return AttributionOutcome(
        skill_uri=skill.skill_uri,
        operator=skill.attribution_operator,
        certification_level=shift.certification_level,
        summary=summary,
        root_causes=root_causes,
        payload=payload,
    )


def _cohort_attribution(
    skill: SkillDefinition,
    runner: SandboxOperator,
    curves: Sequence[CohortCurve],
) -> AttributionOutcome:
    result: SandboxExecution = runner.run("cohort_curve_drift", curves)
    drift = result.value
    causes: list[dict[str, Any]] = []
    for stat in drift.curves:
        if stat.cliff_period is not None and stat.cliff_drop is not None:
            causes.append(
                {
                    "code": f"COHORT_CLIFF:{stat.curve_id}",
                    "label": f"{stat.curve_id} 第 {stat.cliff_period} 期留存断崖 -{stat.cliff_drop:.2%}",
                    "impact_pp": -stat.cliff_drop * 100,
                }
            )
    if drift.scissors_gap is not None and drift.scissors_gap > 0.0:
        causes.append(
            {
                "code": "SEGMENT_SCISSORS",
                "label": f"渠道留存剪刀差 {drift.scissors_gap:.2%}（第 {drift.scissors_period} 期）",
                "impact_pp": -drift.scissors_gap * 100,
            }
        )
    causes.sort(key=lambda item: (-abs(item["impact_pp"]), item["code"]))
    root_causes = tuple(causes[:3])
    summary = (
        f"同期群斜率漂移 {drift.slope_drift:+.4f}"
        if drift.slope_drift is not None
        else "同期群观测点不足，无法估计斜率漂移"
    )
    payload = {
        "curves": [
            {
                "curve_id": stat.curve_id,
                "segment": stat.segment,
                "observed_periods": stat.observed_periods,
                "slope": stat.slope,
                "cliff_period": stat.cliff_period,
                "cliff_drop": stat.cliff_drop,
                "latest_retention": stat.latest_retention,
            }
            for stat in drift.curves
        ],
        "baseline_slope": drift.baseline_slope,
        "latest_slope": drift.latest_slope,
        "slope_drift": drift.slope_drift,
        "scissors_period": drift.scissors_period,
        "scissors_gap": drift.scissors_gap,
        "segment_latest": drift.segment_latest,
    }
    return AttributionOutcome(
        skill_uri=skill.skill_uri,
        operator=skill.attribution_operator,
        certification_level=result.certification_level,
        summary=summary,
        root_causes=root_causes,
        payload=payload,
    )


__all__ = ["AttributionOutcome", "run_attribution"]
