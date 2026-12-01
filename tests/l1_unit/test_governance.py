"""L1：C6 治理 — Schema Drift 哨兵与 MPS 物化收益提案（人工审批红线）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from services.core.governance import (
    ColumnDef,
    MetricDependency,
    MpsProposalGenerator,
    MvCandidate,
    MvUsage,
    SchemaDriftSentinel,
    TableSchema,
    detect_schema_drift,
    mps_score,
)

DETECTED_AT = "2026-11-15T02:00:00+00:00"


def _table(database: str, table: str, columns: dict[str, str]) -> TableSchema:
    return TableSchema(
        database=database,
        table=table,
        columns=tuple(ColumnDef(name=name, data_type=kind) for name, kind in columns.items()),
    )


BASELINE = (
    _table("dws", "sales_contract", {"contract_id": "string", "amount": "decimal", "region_code": "string"}),
    _table("ads", "finance_revenue", {"period": "string", "revenue": "decimal"}),
)
CURRENT = (
    _table(
        "dws",
        "sales_contract",
        {"contract_id": "string", "amount": "double", "region_code": "string", "new_col": "string"},
    ),
    # ads.finance_revenue 整表消失
)
DEPENDENCIES = (
    MetricDependency(
        metric_uri="metric://sales/net_revenue@v1",
        table="dws.sales_contract",
        columns=("amount",),
        owner_user_id="u_sales_east",
    ),
    MetricDependency(
        metric_uri="metric://sales/payment_collected@v1",
        table="dws.sales_contract",
        columns=("contract_id",),
        owner_user_id="u_sales_east",
    ),
    MetricDependency(
        metric_uri="metric://finance/net_revenue@v1",
        table="ads.finance_revenue",
        columns=("revenue",),
        owner_user_id="u_fin_analyst",
    ),
)


def test_detects_column_and_table_drift_with_metric_impact() -> None:
    report = detect_schema_drift(BASELINE, CURRENT, DEPENDENCIES, detected_at=DETECTED_AT)
    assert {change.change_type for change in report.changes} == {
        "TYPE_CHANGED",
        "COLUMN_ADDED",
        "TABLE_MISSING",
    }
    # 新增列 new_col 未被任何指标依赖 → 不挂起指标
    assert report.suspended_metric_uris == (
        "metric://finance/net_revenue@v1",
        "metric://sales/net_revenue@v1",
    )
    assert {alert["owner_user_id"] for alert in report.alerts} == {"u_fin_analyst", "u_sales_east"}
    assert report.action == "SUSPEND_METRICS_AND_ALERT_OWNER"


def test_no_drift_is_noop() -> None:
    report = detect_schema_drift(BASELINE, BASELINE, DEPENDENCIES, detected_at=DETECTED_AT)
    assert report.changes == ()
    assert report.suspended_metric_uris == ()
    assert report.action == "NONE"


class FakeSnapshotRepository:
    def __init__(self) -> None:
        self.suspended: tuple[str, ...] = ()
        self.reason: str | None = None
        self.alerts: tuple[dict, ...] = ()

    async def load_baseline(self):
        return BASELINE

    async def load_current(self):
        return CURRENT

    async def suspend_metrics(self, *, metric_uris, reason):
        self.suspended = tuple(metric_uris)
        self.reason = reason

    async def notify_owners(self, *, alerts):
        self.alerts = tuple(alerts)


async def test_sentinel_suspends_and_alerts_but_never_alters_schema() -> None:
    repository = FakeSnapshotRepository()
    sentinel = SchemaDriftSentinel(repository, DEPENDENCIES)
    report = await sentinel.run(detected_at=DETECTED_AT)
    assert report.action == "SUSPEND_METRICS_AND_ALERT_OWNER"
    assert repository.suspended == report.suspended_metric_uris
    assert repository.reason == "SCHEMA_DRIFT_SUSPENDED"
    assert len(repository.alerts) == 2


# --------------------------------------------------------------------------
# MPS 物化收益提案
# --------------------------------------------------------------------------


def _candidate(candidate_id: str, **overrides) -> MvCandidate:
    defaults = dict(
        candidate_id=candidate_id,
        metric_uris=("metric://sales/net_revenue@v1",),
        base_table="dws.sales_contract",
        engine="DORIS",
        freq_7d=10.0,
        avg_cost_ms=200.0,
        user_spread_hll=5.0,
        storage_cost_bytes=1000.0,
        refresh_freq_per_day=2.0,
        rls_columns=("region_code",),
        required_rls_columns=("region_code",),
        select_sql="region_code, SUM(amount) AS net_revenue",
        group_by_sql="region_code",
    )
    defaults.update(overrides)
    return MvCandidate(**defaults)


def test_mps_formula_is_the_single_source() -> None:
    candidate = _candidate("c1")
    assert mps_score(candidate) == pytest.approx((10 * 200 * 5) / (1000 * 2))


def test_proposals_require_human_approval_and_preserve_rls_columns() -> None:
    batch = MpsProposalGenerator().generate([_candidate("c1")])
    assert len(batch.proposals) == 1 and not batch.rejected
    proposal = batch.proposals[0]
    assert proposal.status == "PENDING_HUMAN_APPROVAL"
    assert proposal.auto_apply is False
    assert proposal.preserved_rls_columns == ("region_code",)
    assert "CREATE ASYNC MATERIALIZED VIEW" in proposal.sql_draft
    assert "region_code" in proposal.sql_draft
    assert "auto_apply=false" in proposal.sql_draft


def test_rls_missing_and_mysql_mv_are_rejected() -> None:
    batch = MpsProposalGenerator().generate(
        [
            _candidate("missing_rls", rls_columns=(), required_rls_columns=("region_code",)),
            _candidate("unspecified_rls", rls_columns=("region_code",), required_rls_columns=()),
            _candidate("mysql_mv", engine="MYSQL"),
        ]
    )
    reasons = {item.candidate_id: item.reason_code for item in batch.rejected}
    assert reasons == {
        "missing_rls": "MV_RLS_COLUMNS_MISSING",
        "unspecified_rls": "MV_RLS_COLUMNS_UNSPECIFIED",
        "mysql_mv": "MV_ON_MYSQL_JDBC_FORBIDDEN",
    }
    assert batch.proposals == ()


def test_per_base_table_cap_enforced() -> None:
    generator = MpsProposalGenerator(max_per_base_table=1)
    batch = generator.generate(
        [
            _candidate("high", freq_7d=20.0),
            _candidate("low", freq_7d=5.0),
        ]
    )
    assert [proposal.candidate_id for proposal in batch.proposals] == ["high"]
    assert [item.reason_code for item in batch.rejected] == ["MV_CAP_EXCEEDED"]


def test_gc_candidates_are_pending_approval_only() -> None:
    generator = MpsProposalGenerator(gc_zero_hit_days=30)
    now = datetime(2026, 11, 15, tzinfo=UTC)
    candidates = generator.gc_candidates(
        [
            MvUsage("mv_stale", "dws.a", last_hit_at="2026-10-01T00:00:00+00:00"),
            MvUsage("mv_hot", "dws.a", last_hit_at="2026-11-05T00:00:00+00:00"),
            MvUsage("mv_never", "dws.b", last_hit_at=None),
            MvUsage("mv_dirty", "dws.c", last_hit_at="not-a-timestamp"),
        ],
        now=now,
    )
    assert [item.mv_name for item in candidates] == ["mv_never", "mv_stale"]
    assert all(item.mv_name != "mv_dirty" for item in candidates)
    assert all(item.action == "DROP_MV_PENDING_APPROVAL" for item in candidates)
    assert all(item.requires_human_approval is True for item in candidates)


def test_unused_new_column_is_recorded_but_does_not_suspend() -> None:
    current = (
        _table(
            "dws",
            "sales_contract",
            {"contract_id": "string", "amount": "decimal", "region_code": "string", "brand_new": "string"},
        ),
        BASELINE[1],
    )
    report = detect_schema_drift(BASELINE, current, DEPENDENCIES, detected_at=DETECTED_AT)
    assert [change.change_type for change in report.changes] == ["COLUMN_ADDED"]
    assert report.suspended_metric_uris == ()
    assert report.action == "NONE"
