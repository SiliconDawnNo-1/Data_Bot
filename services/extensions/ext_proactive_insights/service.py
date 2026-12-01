"""[P5] ext_proactive_insights：离线聚类、分层异常检测、确定性归因与反疲劳触达。

边界（SPI ``InsightClusterer``，ASYNC_ISOLATED）：

- 历史点 < 30 的冷启动序列不产洞察（硬门禁）；
- 每条洞察必须携带确定性归因（``root_causes`` 非空），裸告警一律丢弃；
- 频控：每日 ≤1 条 Digest、每周 ≤3 条主动推送、同根因 72h 去重、尊重 Mute；
- 触达按租户 × 域严格分桶，宁缺毋滥。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from contracts.extension_dto import DispatchSummary, InsightCandidate

from .detector import (
    AnomalyPoint,
    QueryCluster,
    QuerySignature,
    cluster_signatures,
    detect_trailing_anomaly,
    score_insight,
)

DeliveryStatus = Literal["DELIVERED", "SUPPRESSED_FATIGUE", "SUPPRESSED_MUTED"]


class InsightError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class MetricSeries:
    metric_uri: str
    points: tuple[float, ...]


@dataclass(frozen=True)
class DeliveryCounts:
    daily: int = 0
    weekly: int = 0


class SeriesRepository(Protocol):
    async def load_domain_series(
        self, *, tenant_id: str, domain_id: str
    ) -> Sequence[MetricSeries]: ...


class UsageRepository(Protocol):
    async def recent_signatures(
        self, *, tenant_id: str, domain_id: str, days: int
    ) -> Sequence[QuerySignature]: ...


class DeliveryLedger(Protocol):
    async def counts(self, *, tenant_id: str, user_id: str, at: datetime) -> DeliveryCounts: ...

    async def same_root_within(
        self, *, tenant_id: str, user_id: str, root_key: str, at: datetime, hours: int
    ) -> bool: ...

    async def is_muted(self, *, tenant_id: str, user_id: str) -> bool: ...

    async def record(
        self,
        *,
        tenant_id: str,
        user_id: str,
        insight_id: str,
        root_key: str,
        at: datetime,
        status: DeliveryStatus,
    ) -> None: ...


AttributionFn = Callable[[str, Sequence[float]], dict[str, Any] | None]
AudienceFn = Callable[[str, str], Sequence[str]]


@dataclass(frozen=True)
class AntiFatigueConfig:
    min_history_points: int = 30
    max_p_value: float = 0.01
    max_daily_digest: int = 1
    max_weekly_push: int = 3
    dedup_hours: int = 72
    cluster_similarity: float = 0.6
    cluster_min_size: int = 3
    cluster_recent_window_days: int = 7


def _config_from_flags() -> AntiFatigueConfig:
    """默认反疲劳参数（与 ``config/feature_flags.yaml → ext_proactive_insights.anti_fatigue`` 对齐）。

    组合根会按 feature flags 构造显式 ``AntiFatigueConfig`` 注入；扩展本身不 import
    ``services.core.config``（DIP：只依赖 SPI / contracts）。
    """

    return AntiFatigueConfig()


class ProactiveInsights:
    """``InsightClusterer`` v1 实现（异步 worker 语义，纯内存 DTO + 可插拔仓储）。"""

    def __init__(
        self,
        *,
        series: SeriesRepository,
        usage: UsageRepository,
        ledger: DeliveryLedger,
        attribution: AttributionFn,
        audience: AudienceFn,
        config: AntiFatigueConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._series = series
        self._usage = usage
        self._ledger = ledger
        self._attribution = attribution
        self._audience = audience
        self._config = config or _config_from_flags()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def run_clustering_and_detection(
        self, tenant_id: str, domain_id: str, biz_date: str
    ) -> Sequence[InsightCandidate]:
        candidates: list[tuple[float, InsightCandidate]] = []

        for series in await self._series.load_domain_series(
            tenant_id=tenant_id, domain_id=domain_id
        ):
            anomaly = detect_trailing_anomaly(
                series.points,
                period=7,
                min_points=self._config.min_history_points,
                max_p_value=self._config.max_p_value,
            )
            if anomaly is None:
                continue
            attribution = self._attribution(series.metric_uri, series.points)
            if not attribution or not attribution.get("root_causes"):
                # 硬门禁：无确定性 Top-K 根因的裸告警一律丢弃
                continue
            candidate, score = self._anomaly_candidate(
                tenant_id, domain_id, biz_date, series, anomaly, attribution
            )
            candidates.append((score, candidate))

        records = await self._usage.recent_signatures(
            tenant_id=tenant_id, domain_id=domain_id, days=30
        )
        clusters = cluster_signatures(
            records,
            similarity=self._config.cluster_similarity,
            min_size=self._config.cluster_min_size,
            recent_window_days=self._config.cluster_recent_window_days,
            biz_date=biz_date,
        )
        for cluster in clusters:
            if not cluster.emerging:
                continue
            candidate, score = self._cluster_candidate(
                tenant_id, domain_id, biz_date, cluster
            )
            candidates.append((score, candidate))

        candidates.sort(key=lambda item: (-item[0], item[1].insight_id))
        return tuple(candidate for _, candidate in candidates)

    async def dispatch_with_throttling(
        self,
        candidates: Sequence[InsightCandidate],
        *,
        tenant_id: str,
        domain_id: str,
    ) -> DispatchSummary:
        """按显式租户/域触达：禁止依赖实例状态，防止跨租户 run/dispatch 交错串写。"""

        audience = tuple(dict.fromkeys(self._audience(tenant_id, domain_id)))
        delivered = suppressed = failed = 0
        now = self._clock()

        for candidate in candidates:
            root_key = str(candidate.attribution.get("dedup_root_hash") or candidate.insight_id)
            for user_id in audience:
                try:
                    status = await self._decide(tenant_id, user_id, root_key, now)
                    await self._ledger.record(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        insight_id=candidate.insight_id,
                        root_key=root_key,
                        at=now,
                        status=status,
                    )
                    if status == "DELIVERED":
                        delivered += 1
                    else:
                        suppressed += 1
                except Exception:  # noqa: BLE001 - 单条触达失败不阻断整批
                    failed += 1
        return DispatchSummary(
            delivered=delivered, suppressed_by_fatigue=suppressed, failed=failed
        )

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    async def _decide(
        self, tenant_id: str, user_id: str, root_key: str, now: datetime
    ) -> DeliveryStatus:
        if await self._ledger.is_muted(tenant_id=tenant_id, user_id=user_id):
            return "SUPPRESSED_MUTED"
        counts = await self._ledger.counts(tenant_id=tenant_id, user_id=user_id, at=now)
        if counts.daily >= self._config.max_daily_digest:
            return "SUPPRESSED_FATIGUE"
        if counts.weekly >= self._config.max_weekly_push:
            return "SUPPRESSED_FATIGUE"
        if await self._ledger.same_root_within(
            tenant_id=tenant_id,
            user_id=user_id,
            root_key=root_key,
            at=now,
            hours=self._config.dedup_hours,
        ):
            return "SUPPRESSED_FATIGUE"
        return "DELIVERED"

    def _anomaly_candidate(
        self,
        tenant_id: str,
        domain_id: str,
        biz_date: str,
        series: MetricSeries,
        anomaly: AnomalyPoint,
        attribution: dict[str, Any],
    ) -> tuple[InsightCandidate, float]:
        impact = abs(anomaly.residual) / max(abs(anomaly.expected), 1e-9)
        score = score_insight(
            impact=impact,
            significance=1.0 - anomaly.p_value,
            novelty=1.0,
            relevance=1.0,
        )
        root_key = _root_key(series.metric_uri, attribution.get("root_causes") or ())
        insight_id = _insight_id(tenant_id, domain_id, biz_date, "ANOMALY", root_key)
        payload = dict(attribution)
        payload.update(
            {
                "insight_type": "ANOMALY_WITH_RCA",
                "metric_uri": series.metric_uri,
                "dedup_root_hash": root_key,
                "p_value": anomaly.p_value,
                "z_score": anomaly.z_score,
                "direction": anomaly.direction,
                "score": score,
            }
        )
        summary = str(
            attribution.get("summary")
            or attribution["root_causes"][0].get("label")
            or "检测到显著异常"
        )
        return (
            InsightCandidate(
                insight_id=insight_id,
                domain_id=domain_id,
                biz_date=biz_date,
                history_point_count=len(series.points),
                root_cause_summary=summary,
                attribution=payload,
                drill_down_dsl=None,
            ),
            score,
        )

    def _cluster_candidate(
        self, tenant_id: str, domain_id: str, biz_date: str, cluster: QueryCluster
    ) -> tuple[InsightCandidate, float]:
        root_causes = tuple(
            {
                "code": f"EMERGING_HOTSPOT:{token}",
                "label": f"近期高频查询焦点：{token}",
                "impact": cluster.recent_count,
            }
            for token in cluster.signature[:3]
        )
        root_key = _root_key("query_cluster", root_causes)
        insight_id = _insight_id(tenant_id, domain_id, biz_date, "HOTSPOT", root_key)
        score = score_insight(
            impact=min(1.0, cluster.recent_count / 10),
            significance=1.0,
            novelty=1.0,
            relevance=min(1.0, cluster.user_count / 3) if cluster.user_count else 1.0,
        )
        summary = (
            f"近 {self._config.cluster_recent_window_days} 天有 {cluster.recent_count} 次查询集中在"
            f" {'、'.join(cluster.signature[:3])}"
        )
        return (
            InsightCandidate(
                insight_id=insight_id,
                domain_id=domain_id,
                biz_date=biz_date,
                history_point_count=cluster.member_count,
                root_cause_summary=summary,
                attribution={
                    "insight_type": "EMERGING_TEAM_HOTSPOT",
                    "root_causes": root_causes,
                    "summary": summary,
                    "member_count": cluster.member_count,
                    "recent_count": cluster.recent_count,
                    "user_count": cluster.user_count,
                    "dedup_root_hash": root_key,
                    "score": score,
                },
                drill_down_dsl=None,
            ),
            score,
        )


def _root_key(seed: str, root_causes: Sequence[dict[str, Any]]) -> str:
    codes = sorted(str(cause.get("code", "")) for cause in root_causes)
    return hashlib.sha256(f"{seed}|{'|'.join(codes)}".encode()).hexdigest()[:32]


def _insight_id(tenant_id: str, domain_id: str, biz_date: str, kind: str, root_key: str) -> str:
    digest = hashlib.sha256(
        f"{tenant_id}|{domain_id}|{biz_date}|{kind}|{root_key}".encode()
    ).hexdigest()[:24]
    return f"ins_{digest}"


class InMemorySeriesRepository:
    def __init__(
        self, series_by_scope: dict[tuple[str, str], Sequence[MetricSeries]] | None = None
    ) -> None:
        self._series = {key: list(value) for key, value in (series_by_scope or {}).items()}

    async def load_domain_series(self, *, tenant_id, domain_id):
        return list(self._series.get((tenant_id, domain_id), ()))


class InMemoryUsageRepository:
    def __init__(
        self, records_by_scope: dict[tuple[str, str], Sequence[QuerySignature]] | None = None
    ) -> None:
        self._records = {key: list(value) for key, value in (records_by_scope or {}).items()}

    async def recent_signatures(self, *, tenant_id, domain_id, days):
        return list(self._records.get((tenant_id, domain_id), ()))


class InMemoryDeliveryLedger:
    """进程内反疲劳账本（测试与本地演示；生产由组合根注入 PG 实现）。

    日频控按业务时区切日（默认 ``Asia/Shanghai``），与 ``guardrails.calendar`` 一致。
    """

    def __init__(self, *, business_timezone: str = "Asia/Shanghai") -> None:
        self._records: list[dict[str, Any]] = []
        self._muted: set[tuple[str, str]] = set()
        self._timezone = ZoneInfo(business_timezone)

    def mute(self, tenant_id: str, user_id: str) -> None:
        self._muted.add((tenant_id, user_id))

    def _business_date(self, moment: datetime) -> date:
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(self._timezone).date()

    async def counts(self, *, tenant_id, user_id, at):
        delivered = [
            record
            for record in self._records
            if record["tenant_id"] == tenant_id
            and record["user_id"] == user_id
            and record["status"] == "DELIVERED"
        ]
        business_day = self._business_date(at)
        daily = sum(1 for record in delivered if self._business_date(record["at"]) == business_day)
        weekly_cutoff = at - timedelta(days=7)
        weekly = sum(1 for record in delivered if record["at"] >= weekly_cutoff)
        return DeliveryCounts(daily=daily, weekly=weekly)

    async def same_root_within(self, *, tenant_id, user_id, root_key, at, hours):
        cutoff = at - timedelta(hours=hours)
        return any(
            record["tenant_id"] == tenant_id
            and record["user_id"] == user_id
            and record["status"] == "DELIVERED"
            and record["root_key"] == root_key
            and record["at"] >= cutoff
            for record in self._records
        )

    async def is_muted(self, *, tenant_id, user_id):
        return (tenant_id, user_id) in self._muted

    async def record(self, *, tenant_id, user_id, insight_id, root_key, at, status):
        self._records.append(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "insight_id": insight_id,
                "root_key": root_key,
                "at": at,
                "status": status,
            }
        )


__all__ = [
    "AntiFatigueConfig",
    "DeliveryCounts",
    "DeliveryLedger",
    "InMemoryDeliveryLedger",
    "InMemorySeriesRepository",
    "InMemoryUsageRepository",
    "InsightError",
    "MetricSeries",
    "ProactiveInsights",
    "SeriesRepository",
    "UsageRepository",
]
