"""[P5] ext_proactive_insights：反疲劳低频主动洞察（Wave 3）。"""

from .detector import (
    AnomalyPoint,
    QueryCluster,
    QuerySignature,
    cluster_signatures,
    detect_trailing_anomaly,
    score_insight,
)
from .service import (
    AntiFatigueConfig,
    DeliveryCounts,
    DeliveryLedger,
    InMemoryDeliveryLedger,
    InMemorySeriesRepository,
    InMemoryUsageRepository,
    InsightError,
    MetricSeries,
    ProactiveInsights,
    SeriesRepository,
    UsageRepository,
)

__all__ = [
    "AnomalyPoint",
    "AntiFatigueConfig",
    "DeliveryCounts",
    "DeliveryLedger",
    "InMemoryDeliveryLedger",
    "InMemorySeriesRepository",
    "InMemoryUsageRepository",
    "InsightError",
    "MetricSeries",
    "ProactiveInsights",
    "QueryCluster",
    "QuerySignature",
    "SeriesRepository",
    "UsageRepository",
    "cluster_signatures",
    "detect_trailing_anomaly",
    "score_insight",
]
