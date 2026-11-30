"""逐指标分区水位 + 财务锁账核验（RT-05 的确定性判定）。

编译期只读快照（纯函数）：调用方注入 ``ReadinessSnapshot``；
生产由 M3 从 ``meta.meta_dataset_partition_watermark`` 加载，测试用
:func:`seed_readiness_snapshot` 精确复刻 CambriX 种子状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal, Protocol

from contracts.ontology_and_dag import MetricDefinition

from .catalog import CatalogError, table_basename
from .models import MetricReadiness

_PASSED = "PASSED"
_LOCKED = "LOCKED"


@dataclass(frozen=True)
class PartitionState:
    table: str
    partition_key: str
    watermark: str | None
    dqc_status: str
    lock_status: str


class ReadinessSnapshot(Protocol):
    def states(self, table_basename_: str) -> dict[str, PartitionState]: ...


class InMemoryReadiness:
    def __init__(self, states: dict[tuple[str, str], PartitionState] | None = None) -> None:
        self._by_table: dict[str, dict[str, PartitionState]] = {}
        for (table, key), state in (states or {}).items():
            self._by_table.setdefault(table, {})[key] = state

    def states(self, table: str) -> dict[str, PartitionState]:
        return dict(self._by_table.get(table, {}))

    def with_state(self, state: PartitionState) -> InMemoryReadiness:
        states = {(t, k): s for t, m in self._by_table.items() for k, s in m.items()}
        states[(state.table, state.partition_key)] = state
        return InMemoryReadiness(states)


@dataclass(frozen=True)
class PartitionPlan:
    """本 metric 的时间窗口对应的分区谓词与水位键集合。"""

    column: str
    kind: Literal["DATE_RANGE", "MONTH_RANGE"]
    start_value: str
    end_value: str
    keys: tuple[str, ...]

    def predicate_sql(self, params) -> str:
        left = params.lit(self.start_value)
        right = params.lit(self.end_value)
        if self.start_value == self.end_value:
            return f"{self.column} = {left}"
        return f"{self.column} BETWEEN {left} AND {right}"


def _months_between(start: date, end: date) -> list[str]:
    months: list[str] = []
    cursor = date(start.year, start.month, 1)
    last = date(end.year, end.month, 1)
    while cursor <= last:
        months.append(f"{cursor.year:04d}-{cursor.month:02d}")
        cursor = date(cursor.year + (cursor.month // 12), cursor.month % 12 + 1, 1)
    return months


def _days_between(start: date, end: date) -> list[str]:
    days: list[str] = []
    cursor = start
    while cursor <= end:
        days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return days


def derive_partition_plan(
    rule: str, start: date, end: date, *, period_end_snapshot: bool = False
) -> PartitionPlan:
    """把 ``partition_derivation_rule`` 编译为分区谓词（未知规则 = 硬失败，绝不猜测）。"""
    if rule.startswith("dt = DATE("):
        if period_end_snapshot:
            return PartitionPlan("dt", "DATE_RANGE", end.isoformat(), end.isoformat(), ())
        return PartitionPlan("dt", "DATE_RANGE", start.isoformat(), end.isoformat(), tuple(_months_between(start, end)))
    if rule == "stat_month = accounting_period_month":
        months = tuple(_months_between(start, end))
        if period_end_snapshot:
            return PartitionPlan("stat_month", "MONTH_RANGE", months[-1], months[-1], (months[-1],))
        return PartitionPlan("stat_month", "MONTH_RANGE", months[0], months[-1], months)
    if rule == "stat_date = stat_date":
        if period_end_snapshot:
            return PartitionPlan("stat_date", "DATE_RANGE", end.isoformat(), end.isoformat(), (end.isoformat(),))
        return PartitionPlan("stat_date", "DATE_RANGE", start.isoformat(), end.isoformat(), tuple(_days_between(start, end)))
    import re

    alias_match = re.fullmatch(r"(?P<col>[a-z_]+) = (?P=col)", rule)
    if alias_match:
        column = alias_match.group("col")
        if period_end_snapshot:
            return PartitionPlan(column, "DATE_RANGE", end.isoformat(), end.isoformat(), (end.isoformat(),))
        return PartitionPlan(column, "DATE_RANGE", start.isoformat(), end.isoformat(), tuple(_days_between(start, end)))
    raise CatalogError("ERR_UNKNOWN_PARTITION_RULE", f"未实现的分区派生规则: {rule}")


def check_metric_readiness(
    metric: MetricDefinition,
    *,
    start: date,
    end: date,
    snapshot: ReadinessSnapshot | None,
    period_end_snapshot: bool = False,
) -> MetricReadiness:
    plan = derive_partition_plan(
        metric.partition_derivation_rule, start, end, period_end_snapshot=period_end_snapshot
    )
    table = table_basename(metric.source_dataset)
    states = snapshot.states(table) if snapshot is not None else {}
    require_lock = (metric.readiness_check or {}).get("require_partition_lock_status") == _LOCKED

    relevant = [states[key] for key in plan.keys if key in states]
    missing = [key for key in plan.keys if key not in states]

    def not_ready(reason: str, state: PartitionState | None) -> MetricReadiness:
        return MetricReadiness(
            metric_uri=metric.metric_uri,
            status="DATA_NOT_READY",
            value_policy="ABSTAIN_NULL",
            partition_keys=plan.keys,
            watermark=state.watermark if state else None,
            dqc_status=state.dqc_status if state else None,
            lock_status=state.lock_status if state else None,
            reason_code=reason,
        )

    for state in relevant:
        if state.lock_status == "OPEN":
            return not_ready("FINANCE_PERIOD_OPEN", state)
        if state.dqc_status != _PASSED:
            return not_ready("DQC_NOT_PASSED", state)
        if state.lock_status not in (_LOCKED, "READY", "NOT_REQUIRED"):
            return not_ready(f"LOCK_STATUS_{state.lock_status}", state)

    if require_lock and missing:
        return not_ready("PARTITION_UNREGISTERED", None)
    if require_lock and len(relevant) != len(plan.keys):
        return not_ready("PARTITION_UNREGISTERED", None)

    latest = max(
        (s for s in relevant if s.watermark),
        key=lambda s: s.watermark or "",
        default=None,
    )
    return MetricReadiness(
        metric_uri=metric.metric_uri,
        status="READY",
        value_policy="RETURN_VALUE",
        partition_keys=plan.keys,
        watermark=latest.watermark if latest else "UNREGISTERED",
        dqc_status=latest.dqc_status if latest else None,
        lock_status=latest.lock_status if latest else None,
    )


def _iso(month: str, day: int = 1) -> str:
    year, mon = month.split("-")
    return f"{year}-{mon}-{day:02d}"


def seed_readiness_snapshot() -> InMemoryReadiness:
    """精确复刻 ``databot_seed.loaders`` 的 PostgreSQL 水位状态（开发/CI 可重放）。"""
    watermark = datetime(2026, 11, 1, 2, 30).isoformat()
    states: dict[tuple[str, str], PartitionState] = {}
    approved = (
        "dws_sales_contract_daily",
        "dws_ad_billing_consume_d",
        "ads_fin_recognized_revenue_m",
        "ads_fin_revenue_bridge_m",
        "dwd_trade_order_detail_di",
        "dwd_cs_complaint_ticket_di",
        "dws_merchant_trade_summary_m",
        "dim_enterprise_customer_scd2",
        "dim_active_merchant_monthly_skeleton",
        "dws_merchant_fulfillment_m",
        "dws_merchant_service_quality_m",
        "dws_merchant_graph_risk_features_m",
    )
    for table in approved:
        states[(table, "2026-10")] = PartitionState(table, "2026-10", watermark, _PASSED, _LOCKED)
    for table in ("dws_sales_contract_daily", "dws_ad_billing_consume_d"):
        states[(table, "2026-11")] = PartitionState(table, "2026-11", "2026-12-01T02:30:00", _PASSED, _LOCKED)
    states[("ads_fin_recognized_revenue_m", "2026-11")] = PartitionState(
        "ads_fin_recognized_revenue_m", "2026-11", "2026-12-01T02:30:00", "NOT_READY", "OPEN"
    )
    # TRAP-07 毛利两期均视为已锁账（仅用于归因场景）
    for month in ("2026-09", "2026-10"):
        states[("dws_merchant_margin_m", month)] = PartitionState(
            "dws_merchant_margin_m", month, watermark, _PASSED, _LOCKED
        )
    for day in range(1, 31):
        key = _iso("2026-10", day)
        states[("dws_sku_inventory_d", key)] = PartitionState(
            "dws_sku_inventory_d", key, watermark, _PASSED, _LOCKED
        )
    return InMemoryReadiness(states)


__all__ = [
    "InMemoryReadiness",
    "PartitionPlan",
    "PartitionState",
    "ReadinessSnapshot",
    "check_metric_readiness",
    "derive_partition_plan",
    "seed_readiness_snapshot",
]
