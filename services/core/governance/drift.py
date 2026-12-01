"""C6 资产治理：Schema Drift 哨兵。

每晚对比 Gravitino/``information_schema`` 的物理列快照与控制面基线：

- 发现**新增列**：若未被任何指标依赖，仅记录、不挂起；
- 发现**删除列 / 类型变更 / 整表消失**：把依赖该列的全部指标挂起为
  ``SCHEMA_DRIFT_SUSPENDED``，并告警唯一 Owner；
- 哨兵只做「挂起 + 告警」两件事，**严禁**自动改表、自动重写指标或自动建 MV。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

ChangeType = Literal["COLUMN_ADDED", "COLUMN_REMOVED", "TYPE_CHANGED", "TABLE_MISSING"]
DriftAction = Literal["NONE", "SUSPEND_METRICS_AND_ALERT_OWNER"]


@dataclass(frozen=True)
class ColumnDef:
    name: str
    data_type: str


@dataclass(frozen=True)
class TableSchema:
    database: str
    table: str
    columns: tuple[ColumnDef, ...]

    @property
    def key(self) -> str:
        return f"{self.database}.{self.table}"


@dataclass(frozen=True)
class SchemaChange:
    table: str
    change_type: ChangeType
    column: str | None
    before: str | None = None
    after: str | None = None

    @property
    def signature(self) -> str:
        return f"{self.table}|{self.change_type}|{self.column or ''}|{self.before or ''}|{self.after or ''}"


@dataclass(frozen=True)
class MetricDependency:
    metric_uri: str
    table: str
    columns: tuple[str, ...]
    owner_user_id: str


@dataclass(frozen=True)
class MetricImpact:
    metric_uri: str
    owner_user_id: str
    changes: tuple[SchemaChange, ...]


@dataclass(frozen=True)
class DriftReport:
    change_id: str
    detected_at: str
    changes: tuple[SchemaChange, ...]
    impacts: tuple[MetricImpact, ...]
    suspended_metric_uris: tuple[str, ...]
    alerts: tuple[dict[str, object], ...]
    action: DriftAction


class SchemaSnapshotRepository(Protocol):
    async def load_baseline(self) -> Sequence[TableSchema]: ...

    async def load_current(self) -> Sequence[TableSchema]: ...

    async def suspend_metrics(self, *, metric_uris: Sequence[str], reason: str) -> None: ...

    async def notify_owners(self, *, alerts: Sequence[dict[str, object]]) -> None: ...


def detect_schema_drift(
    baseline: Sequence[TableSchema],
    current: Sequence[TableSchema],
    dependencies: Sequence[MetricDependency],
    *,
    detected_at: str,
) -> DriftReport:
    """纯函数：对比两期列快照并计算受影响指标（不产生任何副作用）。"""

    base_tables = {table.key: table for table in baseline}
    current_tables = {table.key: table for table in current}
    changes: list[SchemaChange] = []

    for key, base_table in base_tables.items():
        current_table = current_tables.get(key)
        if current_table is None:
            changes.append(SchemaChange(table=key, change_type="TABLE_MISSING", column=None))
            continue
        base_columns = {column.name: column for column in base_table.columns}
        current_columns = {column.name: column for column in current_table.columns}
        for name, column in current_columns.items():
            if name not in base_columns:
                changes.append(
                    SchemaChange(
                        table=key, change_type="COLUMN_ADDED", column=name, after=column.data_type
                    )
                )
            elif base_columns[name].data_type != column.data_type:
                changes.append(
                    SchemaChange(
                        table=key,
                        change_type="TYPE_CHANGED",
                        column=name,
                        before=base_columns[name].data_type,
                        after=column.data_type,
                    )
                )
        for name, column in base_columns.items():
            if name not in current_columns:
                changes.append(
                    SchemaChange(
                        table=key, change_type="COLUMN_REMOVED", column=name, before=column.data_type
                    )
                )

    impacts: list[MetricImpact] = []
    for dependency in dependencies:
        affecting = tuple(
            change
            for change in changes
            if _affects(change, dependency)
        )
        if affecting:
            impacts.append(
                MetricImpact(
                    metric_uri=dependency.metric_uri,
                    owner_user_id=dependency.owner_user_id,
                    changes=affecting,
                )
            )

    suspended = tuple(sorted({impact.metric_uri for impact in impacts}))
    alerts: list[dict[str, object]] = [
        {
            "owner_user_id": impact.owner_user_id,
            "metric_uri": impact.metric_uri,
            "reason": "SCHEMA_DRIFT_SUSPENDED",
            "changes": [change.signature for change in impact.changes],
        }
        for impact in impacts
    ]
    signature = "\x1f".join(sorted(change.signature for change in changes))
    change_id = "drift_" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:24]
    return DriftReport(
        change_id=change_id,
        detected_at=detected_at,
        changes=tuple(changes),
        impacts=tuple(impacts),
        suspended_metric_uris=suspended,
        alerts=tuple(alerts),
        action="SUSPEND_METRICS_AND_ALERT_OWNER" if suspended else "NONE",
    )


def _affects(change: SchemaChange, dependency: MetricDependency) -> bool:
    if change.table != dependency.table:
        return False
    if change.change_type == "TABLE_MISSING":
        return True
    # 新增列只有在指标已经依赖它时才可能造成影响（正常不会发生）
    return change.column in dependency.columns


class SchemaDriftSentinel:
    """每晚巡检编排：读快照 → 计算漂移 → 挂起受影响指标 → 告警 Owner。"""

    def __init__(self, repository: SchemaSnapshotRepository, dependencies: Sequence[MetricDependency]) -> None:
        self._repository = repository
        self._dependencies = tuple(dependencies)

    async def run(self, *, detected_at: str) -> DriftReport:
        baseline = await self._repository.load_baseline()
        current = await self._repository.load_current()
        report = detect_schema_drift(
            baseline, current, self._dependencies, detected_at=detected_at
        )
        if report.action != "NONE":
            if report.suspended_metric_uris:
                await self._repository.suspend_metrics(
                    metric_uris=report.suspended_metric_uris,
                    reason="SCHEMA_DRIFT_SUSPENDED",
                )
            if report.alerts:
                await self._repository.notify_owners(alerts=report.alerts)
        return report


__all__ = [
    "ColumnDef",
    "DriftReport",
    "MetricDependency",
    "MetricImpact",
    "SchemaChange",
    "SchemaDriftSentinel",
    "SchemaSnapshotRepository",
    "TableSchema",
    "detect_schema_drift",
]
