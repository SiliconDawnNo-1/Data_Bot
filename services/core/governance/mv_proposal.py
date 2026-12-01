"""C6 资产治理：周级 MPS 物化收益提案生成器。

红线（ADR-0002 P0-10 / 场景 01）：

- 统一评分公式 ``MPS = Freq_7d × AvgCost × UserSpread_HLL ÷ (StorageCost × RefreshFreq)``；
- 单底表 MV 上限（Doris 默认 10）来自 ``config/guardrails.yaml → engine_redlines``；
- 必须保留 RLS 列；MySQL JDBC 严禁建 Async MV；
- 产出仅为 **含 RLS 列的 SQL/PR 草案**，状态 ``PENDING_HUMAN_APPROVAL``，
  ``auto_apply = False`` —— 严禁无人审批自动建表/自动挂载；
- 30 天零命中只生成 **待审批 GC 指令**，绝不自动 DROP。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from services.core.config import guardrails

MvEngine = Literal["DORIS", "MYSQL"]


@dataclass(frozen=True)
class MvCandidate:
    candidate_id: str
    metric_uris: tuple[str, ...]
    base_table: str
    engine: MvEngine = "DORIS"
    freq_7d: float = 0.0
    avg_cost_ms: float = 0.0
    user_spread_hll: float = 0.0
    storage_cost_bytes: float = 1.0
    refresh_freq_per_day: float = 1.0
    rls_columns: tuple[str, ...] = ()
    required_rls_columns: tuple[str, ...] = ()
    select_sql: str = ""
    group_by_sql: str = ""


@dataclass(frozen=True)
class MvProposal:
    candidate_id: str
    metric_uris: tuple[str, ...]
    base_table: str
    mps_score: float
    sql_draft: str
    preserved_rls_columns: tuple[str, ...]
    status: Literal["PENDING_HUMAN_APPROVAL"] = "PENDING_HUMAN_APPROVAL"
    auto_apply: Literal[False] = False


@dataclass(frozen=True)
class RejectedProposal:
    candidate_id: str
    reason_code: str
    detail: str


@dataclass(frozen=True)
class MvProposalBatch:
    proposals: tuple[MvProposal, ...]
    rejected: tuple[RejectedProposal, ...]


@dataclass(frozen=True)
class MvUsage:
    mv_name: str
    base_table: str
    last_hit_at: str | None = None


@dataclass(frozen=True)
class GcCandidate:
    mv_name: str
    base_table: str
    idle_days: int
    action: Literal["DROP_MV_PENDING_APPROVAL"] = "DROP_MV_PENDING_APPROVAL"
    requires_human_approval: Literal[True] = True


def mps_score(candidate: MvCandidate) -> float:
    """统一 MPS 评分（唯一公式真源）。分母以 1 兜底，避免除零放大排序噪声。"""

    numerator = candidate.freq_7d * candidate.avg_cost_ms * candidate.user_spread_hll
    denominator = max(candidate.storage_cost_bytes, 1.0) * max(candidate.refresh_freq_per_day, 1.0)
    return numerator / denominator


class MpsProposalGenerator:
    def __init__(self, *, max_per_base_table: int | None = None, gc_zero_hit_days: int | None = None) -> None:
        doris = guardrails().engine_redlines["doris"]
        self._max_per_base_table = int(
            max_per_base_table if max_per_base_table is not None else doris["max_managed_mv_per_base_table"]
        )
        self._gc_days = int(
            gc_zero_hit_days if gc_zero_hit_days is not None else doris["mv_zero_hit_gc_days"]
        )
        self._forbid_mysql_mv = bool(doris["forbid_async_mv_on_mysql_jdbc"])
        self._require_rls = bool(doris["require_mv_preserve_rls_columns"])

    @property
    def max_per_base_table(self) -> int:
        return self._max_per_base_table

    def generate(
        self,
        candidates: Sequence[MvCandidate],
        *,
        existing_mv_counts: Mapping[str, int] | None = None,
    ) -> MvProposalBatch:
        existing = dict(existing_mv_counts or {})
        ranked = sorted(candidates, key=lambda candidate: (-mps_score(candidate), candidate.candidate_id))
        proposals: list[MvProposal] = []
        rejected: list[RejectedProposal] = []

        for candidate in ranked:
            reason = self._precheck(candidate)
            if reason is not None:
                rejected.append(
                    RejectedProposal(
                        candidate_id=candidate.candidate_id,
                        reason_code=reason[0],
                        detail=reason[1],
                    )
                )
                continue
            used = existing.get(candidate.base_table, 0) + sum(
                1 for proposal in proposals if proposal.base_table == candidate.base_table
            )
            if used >= self._max_per_base_table:
                rejected.append(
                    RejectedProposal(
                        candidate_id=candidate.candidate_id,
                        reason_code="MV_CAP_EXCEEDED",
                        detail=(
                            f"底表 {candidate.base_table} 的 MV 数已达上限 "
                            f"{self._max_per_base_table}"
                        ),
                    )
                )
                continue
            score = mps_score(candidate)
            proposals.append(
                MvProposal(
                    candidate_id=candidate.candidate_id,
                    metric_uris=candidate.metric_uris,
                    base_table=candidate.base_table,
                    mps_score=score,
                    sql_draft=self._sql_draft(candidate, score),
                    preserved_rls_columns=tuple(candidate.rls_columns),
                )
            )
        return MvProposalBatch(proposals=tuple(proposals), rejected=tuple(rejected))

    def gc_candidates(
        self, usages: Sequence[MvUsage], *, now: datetime
    ) -> tuple[GcCandidate, ...]:
        candidates: list[GcCandidate] = []
        for usage in usages:
            idle_days = self._idle_days(usage.last_hit_at, now)
            if idle_days is None:
                continue  # 脏时间戳：无法判定，排除在 GC 提案之外
            if idle_days >= self._gc_days:
                candidates.append(
                    GcCandidate(
                        mv_name=usage.mv_name,
                        base_table=usage.base_table,
                        idle_days=idle_days,
                    )
                )
        candidates.sort(key=lambda item: (-item.idle_days, item.mv_name))
        return tuple(candidates)

    # ------------------------------------------------------------------
    def _precheck(self, candidate: MvCandidate) -> tuple[str, str] | None:
        if candidate.engine == "MYSQL" and self._forbid_mysql_mv:
            return (
                "MV_ON_MYSQL_JDBC_FORBIDDEN",
                "MySQL JDBC 严禁创建 Async MV（会拉死生产从库）",
            )
        if self._require_rls:
            if not candidate.required_rls_columns:
                return (
                    "MV_RLS_COLUMNS_UNSPECIFIED",
                    "必须显式声明需保留的 RLS 列（禁止空校验绕过）",
                )
            missing = set(candidate.required_rls_columns) - set(candidate.rls_columns)
            if missing:
                return (
                    "MV_RLS_COLUMNS_MISSING",
                    f"物化视图必须保留 RLS 列，缺失 {sorted(missing)}",
                )
        if not candidate.select_sql.strip():
            return ("MV_SQL_DRAFT_MISSING", "提案必须携带 SELECT 草案体，避免生成空 SQL")
        if any(
            value < 0.0
            for value in (
                candidate.freq_7d,
                candidate.avg_cost_ms,
                candidate.user_spread_hll,
                candidate.storage_cost_bytes,
                candidate.refresh_freq_per_day,
            )
        ):
            return ("MV_INVALID_METRICS", "MPS 输入指标不得为负")
        return None

    @staticmethod
    def _sql_draft(candidate: MvCandidate, score: float) -> str:
        group_by = f"\nGROUP BY {candidate.group_by_sql}" if candidate.group_by_sql else ""
        return (
            f"-- MPS={score:.6f}; metrics={', '.join(candidate.metric_uris)}\n"
            f"-- 人工审批后方可执行；auto_apply=false；RLS columns={', '.join(candidate.rls_columns)}\n"
            f"CREATE ASYNC MATERIALIZED VIEW mv_{candidate.candidate_id} AS\n"
            f"SELECT {candidate.select_sql}\n"
            f"FROM {candidate.base_table}{group_by}\n;"
        )

    @staticmethod
    def _idle_days(last_hit_at: str | None, now: datetime) -> int | None:
        if not last_hit_at:
            return 10**9
        try:
            parsed = datetime.fromisoformat(last_hit_at)
        except ValueError:
            return None
        if parsed.tzinfo is None and now.tzinfo is not None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        elif parsed.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=parsed.tzinfo)
        return max(0, (now - parsed).days)


__all__ = [
    "GcCandidate",
    "MpsProposalGenerator",
    "MvCandidate",
    "MvProposal",
    "MvProposalBatch",
    "MvUsage",
    "RejectedProposal",
    "mps_score",
]
