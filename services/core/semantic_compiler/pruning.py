"""四重物化剪枝（RT-12）：``spec_hash_eq ∧ additivity_compatible ∧ watermark_ok ∧ dqc_status=PASSED``。

非可加/半可加聚合（COUNT DISTINCT / AVG / RATIO / PERCENTILE）严禁跨粒度上卷；
任一门禁未过统一返回 ``MV_PRUNE_FALLBACK``（写入 receipt.degradations）。
"""

from __future__ import annotations

from contracts.ontology_and_dag import MetricDefinition

from .models import MaterializationCandidate, PruningDecision


def decide_materializations(
    metric: MetricDefinition,
    *,
    metric_spec_hash: str,
    watermark: str,
    candidates: tuple[MaterializationCandidate, ...],
) -> tuple[PruningDecision, ...]:
    decisions: list[PruningDecision] = []
    for candidate in candidates:
        if candidate.dataset_table.split(".", 1)[-1] not in metric.source_dataset:
            # 只考虑该指标源表上的物化候选
            continue
        # 编译器当前不做跨粒度再聚合：候选粒度必须与指标时间粒度完全一致
        # （ADDITIVE 也不能放宽，否则细粒度 MV 无法覆盖查询时间列或被错粒度复用）。
        gates = {
            "spec_hash_eq": candidate.spec_hash == metric_spec_hash,
            "additivity_compatible": candidate.grain == tuple(_metric_grain(metric)),
            "watermark_ok": watermark in ("UNREGISTERED", "") or candidate.watermark >= watermark,
            "dqc_status_eq_PASSED": candidate.dqc_status == "PASSED",
        }
        accepted = all(gates.values())
        failed = [name for name, ok in gates.items() if not ok]
        decisions.append(
            PruningDecision(
                metric_uri=metric.metric_uri,
                materialization_id=candidate.materialization_id,
                accepted=accepted,
                gate_results=gates,
                fallback_code=None if accepted else "MV_PRUNE_FALLBACK",
                reason="四重门禁全部通过" if accepted else f"门禁未过: {failed}",
            )
        )
    return tuple(decisions)


def _metric_grain(metric: MetricDefinition) -> tuple[str, ...]:
    return (metric.time_dimension,)


def accepted_materialization(decisions: tuple[PruningDecision, ...]) -> str | None:
    for decision in decisions:
        if decision.accepted:
            return decision.materialization_id
    return None


__all__ = ["accepted_materialization", "decide_materializations"]
