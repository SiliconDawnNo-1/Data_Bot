"""无网白名单统计沙箱（Core Kernel C5 附属能力，见 ADR-0002 P0-4）。

结果值对象定义在 ``contracts.sandbox``，本包只提供确定性实现与执行器。
"""

from contracts.sandbox import (
    CohortCurve,
    CohortCurveStats,
    CohortDriftResult,
    MixRateShiftResult,
    SandboxError,
    SandboxExecution,
    SegmentShift,
    SurpriseItem,
    SurpriseRanking,
    WaterfallItem,
    WaterfallResult,
)

from .executor import (
    SANDBOX_FUNCTIONS,
    SandboxExecutionError,
    SandboxPolicy,
    SandboxRunner,
    sandbox_policy,
)
from .statistics import (
    adtributor_surprise,
    cohort_curve_drift,
    mix_vs_rate_shift,
    waterfall_bridge,
)

#: 向后兼容别名（历史调用方使用 ``SandboxResult``）。
SandboxResult = SandboxExecution

__all__ = [
    "SANDBOX_FUNCTIONS",
    "CohortCurve",
    "CohortCurveStats",
    "CohortDriftResult",
    "MixRateShiftResult",
    "SandboxError",
    "SandboxExecution",
    "SandboxExecutionError",
    "SandboxPolicy",
    "SandboxResult",
    "SandboxRunner",
    "SegmentShift",
    "SurpriseItem",
    "SurpriseRanking",
    "WaterfallItem",
    "WaterfallResult",
    "adtributor_surprise",
    "cohort_curve_drift",
    "mix_vs_rate_shift",
    "sandbox_policy",
    "waterfall_bridge",
]
