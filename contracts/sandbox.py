"""无网白名单统计沙箱的跨边界值对象（Core 实现 ↔ 增强插件消费）。

插件（[P2] 认证技能 / [P5] 主动洞察）只允许通过 ``services.core.spi.SandboxOperator``
调用白名单函数，并消费本模块的不可变结果；严禁 import ``services.core.sandbox`` 实现。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


class SandboxError(ValueError):
    """沙箱纯函数的稳定错误（调用方按 ``code`` 映射 HTTP / 降级）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SandboxExecution:
    """一次白名单函数执行的可审计结果（探索型输出强制 ``EXPLORATORY``）。"""

    function_name: str
    value: Any
    elapsed_ms: int = 0
    certification_level: Literal["EXPLORATORY"] = "EXPLORATORY"


# --------------------------------------------------------------------------
# Mix-vs-Rate
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SegmentShift:
    group_key: str
    base_weight: float
    current_weight: float
    base_rate: float
    current_rate: float
    mix_component: float
    rate_component: float

    @property
    def total_component(self) -> float:
        return self.mix_component + self.rate_component


@dataclass(frozen=True)
class MixRateShiftResult:
    base_total: float
    current_total: float
    total_delta: float
    mix_effect: float
    rate_effect: float
    residual: float
    balanced: bool
    segments: tuple[SegmentShift, ...]


# --------------------------------------------------------------------------
# Adtributor Surprise
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SurpriseItem:
    group_key: str
    baseline_value: float
    current_value: float
    baseline_share: float
    current_share: float
    surprise: float
    explanatory_power: float
    normalized_share: float


@dataclass(frozen=True)
class SurpriseRanking:
    baseline_total: float
    current_total: float
    items: tuple[SurpriseItem, ...]


# --------------------------------------------------------------------------
# Cohort Drift
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CohortCurve:
    curve_id: str
    retention: tuple[float | None, ...]
    segment: str | None = None


@dataclass(frozen=True)
class CohortCurveStats:
    curve_id: str
    segment: str | None
    observed_periods: int
    slope: float | None
    cliff_period: int | None
    cliff_drop: float | None
    latest_retention: float | None

    @property
    def has_cliff(self) -> bool:
        return self.cliff_period is not None


@dataclass(frozen=True)
class CohortDriftResult:
    curves: tuple[CohortCurveStats, ...]
    baseline_slope: float | None
    latest_slope: float | None
    slope_drift: float | None
    cliff_curves: tuple[str, ...]
    scissors_period: int | None
    scissors_gap: float | None
    segment_latest: dict[str, float] = field(default_factory=dict)


# --------------------------------------------------------------------------
# Waterfall Bridge
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class WaterfallItem:
    label: str
    value: float
    share: float


@dataclass(frozen=True)
class WaterfallResult:
    baseline_total: float
    current_total: float
    total_delta: float
    reconstructed_total: float
    residual: float
    balanced: bool
    items: tuple[WaterfallItem, ...]


__all__ = [
    "CohortCurve",
    "CohortCurveStats",
    "CohortDriftResult",
    "MixRateShiftResult",
    "SandboxError",
    "SandboxExecution",
    "SegmentShift",
    "SurpriseItem",
    "SurpriseRanking",
    "WaterfallItem",
    "WaterfallResult",
]
