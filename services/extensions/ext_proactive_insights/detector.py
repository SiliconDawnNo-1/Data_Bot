"""主动洞察的确定性检测内核（纯函数，零 LLM、零随机）。

- 历史点 < ``min_history_points``（默认 30）一律不判异常（冷启动硬门禁）；
- 按星期相位（``period=7``）做扩展均值基线，残差用 MAD 稳健尺度，正态近似 p 值；
- 行为聚类用 Jaccard 贪心凝聚（确定性、无第三方依赖），识别"团队新兴关注热点"；
- 综合价值打分 ``Score = Impact × Significance × Novelty × Relevance``（ADR-0003 场景 4B）。
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal


@dataclass(frozen=True)
class AnomalyPoint:
    index: int
    value: float
    expected: float
    residual: float
    z_score: float
    p_value: float
    direction: Literal["UP", "DOWN"]


@dataclass(frozen=True)
class QuerySignature:
    signature_id: str
    metric_uris: tuple[str, ...]
    dim_uris: tuple[str, ...] = ()
    filter_sig: str | None = None
    observed_at: str = ""
    user_id: str | None = None

    def tokens(self) -> frozenset[str]:
        tokens = set(self.metric_uris) | set(self.dim_uris)
        if self.filter_sig:
            tokens.add(f"filter:{self.filter_sig}")
        return frozenset(tokens)


@dataclass(frozen=True)
class QueryCluster:
    cluster_id: str
    signature: tuple[str, ...]
    member_count: int
    recent_count: int
    user_count: int
    emerging: bool


def detect_trailing_anomaly(
    series: Sequence[float],
    *,
    period: int = 7,
    min_points: int = 30,
    max_p_value: float = 0.01,
) -> AnomalyPoint | None:
    """只检测**序列末端**是否发生显著异常（异步每日巡检的语义）。

    冷启动：点数 < ``min_points`` 直接返回 ``None``；
    常数序列（MAD=0）不判异常，避免把"没有波动"误报为"零方差异常"。
    """

    if period < 1:
        raise ValueError("period 必须 ≥ 1")
    values = [float(value) for value in series]
    if len(values) < min_points or len(values) < period + 2:
        return None
    if not all(math.isfinite(value) for value in values):
        raise ValueError("序列必须全部是有限数值")

    phase_history: dict[int, list[float]] = {}
    residuals: list[float] = []
    expected_last = 0.0
    for index, value in enumerate(values):
        phase = index % period
        prior = phase_history.setdefault(phase, [])
        if prior:
            expected = sum(prior) / len(prior)
            residuals.append(value - expected)
            if index == len(values) - 1:
                expected_last = expected
        prior.append(value)

    history = residuals[:-1]
    if len(history) < max(5, min_points // 2):
        return None
    median = _median(history)
    mad = _median([abs(residual - median) for residual in history])
    sigma = 1.4826 * mad
    if sigma <= 0.0:
        # 历史完全零波动时不能用 sigma=0 直接吞掉尖峰：退回 1% 相对尺度下限。
        sigma = max(abs(_median([abs(value) for value in values[:-1]])) * 0.01, 1e-9)
    residual_last = residuals[-1]
    z_score = residual_last / sigma
    p_value = math.erfc(abs(z_score) / math.sqrt(2.0))
    if p_value >= max_p_value:
        return None
    return AnomalyPoint(
        index=len(values) - 1,
        value=values[-1],
        expected=expected_last,
        residual=residual_last,
        z_score=z_score,
        p_value=p_value,
        direction="UP" if residual_last > 0 else "DOWN",
    )


def cluster_signatures(
    records: Sequence[QuerySignature],
    *,
    similarity: float = 0.6,
    min_size: int = 3,
    recent_window_days: int = 7,
    biz_date: str | None = None,
) -> tuple[QueryCluster, ...]:
    """Jaccard 贪心凝聚聚类：新兴关注热点 = 成员数 ≥ ``min_size`` 且近期成员 ≥ ``min_size``。"""

    if not records:
        return ()
    ordered = sorted(records, key=lambda record: (record.observed_at, record.signature_id))
    clusters: list[list[QuerySignature]] = []
    centroids: list[set[str]] = []
    for record in ordered:
        tokens = set(record.tokens())
        if not tokens:
            continue
        placed = False
        for index, centroid in enumerate(centroids):
            union = centroid | tokens
            intersection = centroid & tokens
            jaccard = len(intersection) / len(union) if union else 0.0
            if jaccard >= similarity:
                clusters[index].append(record)
                centroids[index] = union
                placed = True
                break
        if not placed:
            clusters.append([record])
            centroids.append(tokens)

    reference = _parse_date(biz_date) or _max_date(ordered)
    result: list[QueryCluster] = []
    for members, centroid in zip(clusters, centroids, strict=True):
        recent_count = 0
        for member in members:
            parsed = _parse_date(member.observed_at)
            if reference is not None and parsed is not None and (reference - parsed).days <= recent_window_days:
                recent_count += 1
        cluster_id = "clu_" + hashlib.sha256(
            "|".join(sorted(centroid)).encode("utf-8")
        ).hexdigest()[:20]
        result.append(
            QueryCluster(
                cluster_id=cluster_id,
                signature=tuple(sorted(centroid)),
                member_count=len(members),
                recent_count=recent_count,
                user_count=len({member.user_id for member in members if member.user_id}),
                emerging=len(members) >= min_size and recent_count >= min_size,
            )
        )
    result.sort(key=lambda cluster: (-cluster.member_count, -cluster.recent_count, cluster.cluster_id))
    return tuple(result)


def score_insight(
    *, impact: float, significance: float, novelty: float, relevance: float
) -> float:
    """综合价值打分（各项截断到 [0, 1]，乘积保证任何一项为 0 即整体为 0）。"""

    def clamp(value: float) -> float:
        return min(max(float(value), 0.0), 1.0)

    return round(clamp(impact) * clamp(significance) * clamp(novelty) * clamp(relevance), 6)


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _max_date(records: Sequence[QuerySignature]) -> date | None:
    parsed = [_parse_date(record.observed_at) for record in records]
    known = [item for item in parsed if item is not None]
    return max(known) if known else None


__all__ = [
    "AnomalyPoint",
    "QueryCluster",
    "QuerySignature",
    "cluster_signatures",
    "detect_trailing_anomaly",
    "score_insight",
]
