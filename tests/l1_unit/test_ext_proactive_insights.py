"""L1：[P5] ext_proactive_insights — 冷启动门禁 / 异常检测 / 聚类 / 归因硬门禁 / 反疲劳。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from services.extensions.ext_proactive_insights import (
    AntiFatigueConfig,
    InMemoryDeliveryLedger,
    InMemorySeriesRepository,
    InMemoryUsageRepository,
    MetricSeries,
    ProactiveInsights,
    QuerySignature,
    cluster_signatures,
    detect_trailing_anomaly,
    score_insight,
)

TENANT = "default"
DOMAIN = "sales"


def _series(*, length: int = 40, spike: float = 200.0):
    base = [100.0 + (index % 5) for index in range(length - 1)]
    return tuple(base + [spike])


def _attribution(metric_uri: str, points):
    return {
        "summary": f"{metric_uri} 末端出现显著上冲",
        "root_causes": [
            {"code": "SLICE_SURPRISE:CN_EAST", "label": "华东切片解释力最高", "impact": 1.0}
        ],
    }


def _service(
    series_repo=None,
    usage_repo=None,
    ledger=None,
    attribution=_attribution,
    audience=None,
    clock=None,
    config=None,
):
    return ProactiveInsights(
        series=series_repo or InMemorySeriesRepository(),
        usage=usage_repo or InMemoryUsageRepository(),
        ledger=ledger or InMemoryDeliveryLedger(),
        attribution=attribution,
        audience=audience or (lambda tenant, domain: ("u_sales_east",)),
        config=config,
        clock=clock or (lambda: datetime(2026, 11, 15, 8, 0, tzinfo=UTC)),
    )


# --------------------------------------------------------------------------
# 检测内核
# --------------------------------------------------------------------------


def test_detects_trailing_spike() -> None:
    anomaly = detect_trailing_anomaly(_series(), period=7, min_points=30, max_p_value=0.01)
    assert anomaly is not None
    assert anomaly.direction == "UP"
    assert anomaly.p_value < 0.01
    assert anomaly.value == 200.0


def test_cold_start_under_30_points_never_alerts() -> None:
    assert detect_trailing_anomaly(_series(length=20), min_points=30) is None


def test_constant_series_never_alerts() -> None:
    assert detect_trailing_anomaly([100.0] * 40, min_points=30) is None


def test_clustering_flags_only_recent_emerging_hotspot() -> None:
    recent = [
        QuerySignature(
            signature_id=f"q{i}",
            metric_uris=("metric://sales/net_revenue@v1",),
            dim_uris=("dim://sales/sales_region",),
            observed_at=f"2026-11-{12 + i}",
            user_id=f"u{i}",
        )
        for i in range(4)
    ]
    stale = [
        QuerySignature(
            signature_id=f"s{i}",
            metric_uris=("metric://finance/net_revenue@v1",),
            dim_uris=("dim://finance/accounting_period",),
            observed_at=f"2026-01-0{i + 1}",
            user_id="u_sales_east",
        )
        for i in range(3)
    ]
    clusters = cluster_signatures(recent + stale, similarity=0.6, min_size=3, biz_date="2026-11-15")
    assert len(clusters) == 2
    emerging = [cluster for cluster in clusters if cluster.emerging]
    assert len(emerging) == 1
    assert emerging[0].member_count == 4
    assert emerging[0].recent_count == 4


def test_score_is_multiplicative_and_bounded() -> None:
    assert score_insight(impact=0.5, significance=0.5, novelty=0.5, relevance=0.5) == 0.0625
    assert score_insight(impact=2.0, significance=1.0, novelty=1.0, relevance=1.0) == 1.0
    assert score_insight(impact=1.0, significance=1.0, novelty=0.0, relevance=1.0) == 0.0


# --------------------------------------------------------------------------
# 服务：归因硬门禁 + 反疲劳
# --------------------------------------------------------------------------


async def test_run_requires_deterministic_attribution() -> None:
    series_repo = InMemorySeriesRepository(
        {
            (TENANT, DOMAIN): [
                MetricSeries("metric://sales/net_revenue@v1", _series()),
                MetricSeries("metric://sales/payment_collected@v1", _series(spike=210.0)),
            ]
        }
    )

    def only_first(metric_uri, points):
        return _attribution(metric_uri, points) if "net_revenue" in metric_uri else None

    service = _service(series_repo=series_repo, attribution=only_first)
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    assert len(candidates) == 1
    assert candidates[0].attribution["metric_uri"] == "metric://sales/net_revenue@v1"
    assert candidates[0].history_point_count == 40
    assert candidates[0].attribution["insight_type"] == "ANOMALY_WITH_RCA"


async def test_cluster_hotspot_produces_candidate() -> None:
    usage_repo = InMemoryUsageRepository(
        {
            (TENANT, DOMAIN): [
                QuerySignature(
                    signature_id=f"q{i}",
                    metric_uris=("metric://sales/net_revenue@v1",),
                    dim_uris=("dim://sales/sales_region",),
                    observed_at="2026-11-14",
                    user_id=f"u{i}",
                )
                for i in range(4)
            ]
        }
    )
    service = _service(usage_repo=usage_repo)
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    assert len(candidates) == 1
    assert candidates[0].attribution["insight_type"] == "EMERGING_TEAM_HOTSPOT"
    assert candidates[0].attribution["root_causes"]


def _three_anomaly_service(clock, *, ledger=None, config=None):
    series_repo = InMemorySeriesRepository(
        {
            (TENANT, DOMAIN): [
                MetricSeries("metric://sales/net_revenue@v1", _series()),
                MetricSeries("metric://sales/payment_collected@v1", _series(spike=210.0)),
                MetricSeries("metric://sales/channel_rebate_accrued@v1", _series(spike=220.0)),
            ]
        }
    )

    def attribution(metric_uri, points):
        return {
            "summary": f"{metric_uri} 异常",
            "root_causes": [{"code": f"ROOT:{metric_uri}", "label": metric_uri, "impact": 1.0}],
        }

    return _service(
        series_repo=series_repo,
        attribution=attribution,
        ledger=ledger,
        config=config,
        clock=clock,
    )


async def test_daily_and_weekly_fatigue_limits_with_dedup() -> None:
    now = [datetime(2026, 11, 15, 8, 0, tzinfo=UTC)]
    service = _three_anomaly_service(lambda: now[0])
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    assert len(candidates) == 3

    day1 = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert (day1.delivered, day1.suppressed_by_fatigue) == (1, 2)

    now[0] += timedelta(days=1)
    day2 = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert (day2.delivered, day2.suppressed_by_fatigue) == (1, 2)

    now[0] += timedelta(days=1)
    day3 = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert (day3.delivered, day3.suppressed_by_fatigue) == (1, 2)

    # 第 4 天：三条根因都仍在 72h 去重窗口内
    now[0] += timedelta(days=1)
    day4 = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert (day4.delivered, day4.suppressed_by_fatigue) == (0, 3)

    # 第 5 天：最早根因刚出 72h，但本周已触达 3 条 → 周频控压制
    now[0] += timedelta(days=1)
    day5 = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert (day5.delivered, day5.suppressed_by_fatigue) == (0, 3)


async def test_muted_user_is_suppressed() -> None:
    ledger = InMemoryDeliveryLedger()
    ledger.mute(TENANT, "u_sales_east")
    service = _three_anomaly_service(
        lambda: datetime(2026, 11, 15, 8, 0, tzinfo=UTC), ledger=ledger
    )
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    summary = await service.dispatch_with_throttling(candidates, tenant_id=TENANT, domain_id=DOMAIN)
    assert summary.delivered == 0
    assert summary.suppressed_by_fatigue == len(candidates)


def test_zero_variance_history_spike_still_alerts() -> None:
    anomaly = detect_trailing_anomaly([100.0] * 39 + [200.0], min_points=30)
    assert anomaly is not None
    assert anomaly.direction == "UP"
    assert anomaly.p_value < 0.01


async def test_same_root_dedup_is_independent_of_weekly_cap() -> None:
    now = [datetime(2026, 11, 15, 8, 0, tzinfo=UTC)]
    config = AntiFatigueConfig(max_daily_digest=10, max_weekly_push=10, dedup_hours=72)
    service = _three_anomaly_service(lambda: now[0], config=config)
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    target = candidates[0]

    first = await service.dispatch_with_throttling(
        [target], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert first.delivered == 1

    now[0] += timedelta(hours=48)
    within = await service.dispatch_with_throttling(
        [target], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert (within.delivered, within.suppressed_by_fatigue) == (0, 1)

    now[0] += timedelta(hours=25)  # 距首次投递 73h，已超出 72h 去重窗口
    after = await service.dispatch_with_throttling(
        [target], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert after.delivered == 1


async def test_dispatch_is_tenant_isolated() -> None:
    service = _three_anomaly_service(lambda: datetime(2026, 11, 15, 8, 0, tzinfo=UTC))
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    target = candidates[0]

    first = await service.dispatch_with_throttling(
        [target], tenant_id="tenant_a", domain_id=DOMAIN
    )
    second = await service.dispatch_with_throttling(
        [target], tenant_id="tenant_b", domain_id=DOMAIN
    )
    assert first.delivered == 1
    assert second.delivered == 1


async def test_daily_quota_uses_asia_shanghai_business_day() -> None:
    now = [datetime(2026, 11, 15, 15, 0, tzinfo=UTC)]  # CST 11-15 23:00
    config = AntiFatigueConfig(max_daily_digest=1, max_weekly_push=50, dedup_hours=1)
    service = _three_anomaly_service(lambda: now[0], config=config)
    candidates = await service.run_clustering_and_detection(TENANT, DOMAIN, "2026-11-15")
    first, second = candidates[0], candidates[1]

    day = await service.dispatch_with_throttling(
        [first], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert day.delivered == 1

    now[0] = datetime(2026, 11, 15, 15, 30, tzinfo=UTC)  # CST 11-15 23:30，同一业务日
    same_day = await service.dispatch_with_throttling(
        [second], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert (same_day.delivered, same_day.suppressed_by_fatigue) == (0, 1)

    now[0] = datetime(2026, 11, 15, 16, 30, tzinfo=UTC)  # CST 11-16 00:30，新业务日
    next_day = await service.dispatch_with_throttling(
        [second], tenant_id=TENANT, domain_id=DOMAIN
    )
    assert next_day.delivered == 1
