"""企业本体（NEOR）、跨层加权 DAG 与权重归一化契约。

真源：
- ``schemas/ontology/enterprise_domain_ontology_example.yaml``
- ``schemas/metrics/multi_stage_weighted_metric_dag.yaml``

其中 :func:`normalize_weights` 是 **What-If 权重覆盖的唯一实现**（纯函数，编译期调用）：
未知键 100% 拒绝、覆盖和 > 1 拒绝、未覆盖权重按剩余预算比例重归一化，结果满足 ``sum == 1 ± eps``。
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.core.config import repo_root

Additivity = Literal["ADDITIVE", "NON_ADDITIVE_COMPOSITE", "SEMI_ADDITIVE"]
CertificationTier = Literal["TIER_A_CERTIFIED", "EXPLORATORY"]
SemiAdditivePolicy = Literal["REQUIRE_PERIOD_END_SNAPSHOT", "REQUIRE_PERIOD_START_SNAPSHOT"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="allow")


class WeightOverrideError(ValueError):
    """权重覆盖非法：携带与 ``metrics/*.yaml`` 一致的错误码，供 API 层直接映射 HTTP 400。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class WeightContract(_Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allow_runtime_weight_override: bool
    allowed_weight_codes: tuple[str, ...]
    on_unknown_or_out_of_range_key: str
    on_override_sum_gt_one: str
    on_full_override_sum_neq_one: str
    normalization_mode: Literal["ROW_LEVEL_PROPORTIONAL_RENORMALIZE"]
    tolerance_epsilon: float = Field(gt=0.0)
    default_weights: dict[str, float]

    @model_validator(mode="after")
    def _check_defaults(self) -> WeightContract:
        if set(self.default_weights) != set(self.allowed_weight_codes):
            raise ValueError("default_weights 必须与 allowed_weight_codes 一一对应")
        total = sum(self.default_weights.values())
        if abs(total - 1.0) > self.tolerance_epsilon:
            raise ValueError(f"default_weights 之和必须为 1，实际 {total}")
        if any(v < 0.0 for v in self.default_weights.values()):
            raise ValueError("权重不得为负")
        return self


def normalize_weights(
    overrides: Mapping[str, float],
    base_weights: Mapping[str, float],
    *,
    allowed_codes: tuple[str, ...],
    tolerance_epsilon: float = 1.0e-9,
) -> dict[str, float]:
    """行级比例重归一化（纯函数）。

    规则（与 ``weight_contract`` 完全一致）：
    1. 任一键不在 ``allowed_codes`` 或值越界 ``[0, 1]`` → ``ERR_INVALID_WEIGHT_OVERRIDE``；
    2. ``sum(overrides) > 1 + eps`` → ``ERR_WEIGHT_SUM_EXCEEDS_ONE``；
    3. 全量覆盖（覆盖键 == 全部键）时 ``|sum - 1| > eps`` → ``ERR_WEIGHT_SUM_NOT_ONE``；
    4. 剩余键按 ``base_j / base_rest_sum × (1 - sum(overrides))`` 重归一化；
       ``base_rest_sum == 0`` 时退化为均分 ``rem / rest_cnt``；
    5. 结果 ``sum == 1 ± tolerance_epsilon``。
    """
    allowed = set(allowed_codes)
    unknown = set(overrides) - allowed
    if unknown:
        raise WeightOverrideError(
            "ERR_INVALID_WEIGHT_OVERRIDE", f"未知权重键 {sorted(unknown)}，合法键 {sorted(allowed)}"
        )
    if set(base_weights) != allowed:
        raise WeightOverrideError(
            "ERR_INVALID_WEIGHT_OVERRIDE", "base_weights 键集必须与 allowed_weight_codes 一致"
        )
    for code, value in overrides.items():
        if not 0.0 <= value <= 1.0:
            raise WeightOverrideError("ERR_INVALID_WEIGHT_OVERRIDE", f"{code}={value} 越界 [0,1]")
    for code, value in base_weights.items():
        if not 0.0 <= value <= 1.0:
            raise WeightOverrideError("ERR_INVALID_WEIGHT_OVERRIDE", f"基础权重 {code}={value} 越界 [0,1]")

    override_sum = sum(overrides.values())
    if override_sum > 1.0 + tolerance_epsilon:
        raise WeightOverrideError("ERR_WEIGHT_SUM_EXCEEDS_ONE", f"覆盖权重之和 {override_sum} > 1")

    if len(overrides) == len(allowed):
        if abs(override_sum - 1.0) > tolerance_epsilon:
            raise WeightOverrideError("ERR_WEIGHT_SUM_NOT_ONE", f"全量覆盖之和 {override_sum} != 1")
        return {code: overrides[code] for code in allowed_codes}

    rest = [code for code in allowed_codes if code not in overrides]
    base_rest_sum = sum(base_weights[code] for code in rest)
    remaining_budget = 1.0 - override_sum

    result: dict[str, float] = {}
    for code in allowed_codes:
        if code in overrides:
            result[code] = overrides[code]
        elif base_rest_sum > tolerance_epsilon:
            result[code] = base_weights[code] / base_rest_sum * remaining_budget
        else:
            result[code] = remaining_budget / len(rest)

    total = sum(result.values())
    if abs(total - 1.0) > tolerance_epsilon:
        raise WeightOverrideError("ERR_WEIGHT_SUM_NOT_ONE", f"归一化结果之和 {total} != 1")
    return result


# --------------------------------------------------------------------------
# 本体与 DAG 文档
# --------------------------------------------------------------------------

_URI_PREFIXES = ("metric://", "dim://", "entity://", "skill://", "bridge://")


class SanityBounds(_Model):
    allow_negative_adjustment: bool
    max_zscore_drift: float
    cold_start_min_points: int
    baseline_key: tuple[str, ...] = ()


class MetricDefinition(_Model):
    metric_uri: str
    metric_code: str
    cn_name: str
    domain_id: str
    certification_tier: CertificationTier
    additivity: Additivity
    source_dataset: str
    engine_id: str
    time_dimension: str
    partition_derivation_rule: str
    not_ready_policy: Literal["ABSTAIN_NULL", "FAIL_CLOSED_ALL"] | None = None
    semi_additive_policy: SemiAdditivePolicy | None = None
    privacy_class: Literal["L1", "L2", "L3", "L4"] = "L1"
    privacy_entity_key: str | None = None
    mandatory_filters_json: dict[str, Any]
    measure_expression: str
    business_formula_doc: str
    negative_evidence: tuple[str, ...] = ()
    sanity_bounds: SanityBounds | None = None
    readiness_check: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _uri_prefix(self) -> MetricDefinition:
        if not self.metric_uri.startswith("metric://"):
            raise ValueError(f"非法指标 URI: {self.metric_uri}")
        return self

    @model_validator(mode="after")
    def _not_ready_policy_declared(self) -> MetricDefinition:
        # 未锁账/分区未就绪必须显式声明 ABSTAIN_NULL（或在 readiness_check.on_not_ready 中声明）
        if self.not_ready_policy is None and not (self.readiness_check or {}).get("on_not_ready"):
            raise ValueError(f"{self.metric_uri} 未声明 not_ready_policy，存在静默填 0 风险")
        return self

    @model_validator(mode="after")
    def _semi_additive_policy_declared(self) -> MetricDefinition:
        # 半可加指标必须声明快照对齐策略，否则跨期 SUM 无法被 Gate 2 静态拦截
        if self.additivity == "SEMI_ADDITIVE" and self.semi_additive_policy is None:
            raise ValueError(f"{self.metric_uri} 为 SEMI_ADDITIVE 但未声明 semi_additive_policy")
        return self

    @property
    def effective_not_ready_policy(self) -> str:
        if self.not_ready_policy:
            return self.not_ready_policy
        return str((self.readiness_check or {}).get("on_not_ready", "FAIL_CLOSED_ALL"))

    @property
    def required_clearance(self) -> int:
        """指标密级对应的最小 clearance（L1=1, L2=2, L3=3, L4=4）。"""

        return {"L1": 1, "L2": 2, "L3": 3, "L4": 4}[self.privacy_class]


class DimensionDefinition(_Model):
    dim_uri: str
    dim_code: str
    cn_name: str
    domain_id: str
    dim_type: Literal["CATEGORICAL", "PREDEFINED_SEGMENT_FILTER", "GRANULARITY"]
    target_dataset: str
    entity_uri: str | None = None
    physical_expr: str | None = None
    snapshot_alignment_policy: str | None = None
    temporal_join_policy: str | None = None
    value_index_enabled: bool = False
    business_definition: str | None = None
    filter_expression_json: dict[str, Any] | None = None
    grain_columns: tuple[str, ...] = ()
    rls_protected_column: bool = False
    synonyms: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _uri_prefix(self) -> DimensionDefinition:
        if not self.dim_uri.startswith("dim://"):
            raise ValueError(f"非法维度 URI: {self.dim_uri}")
        return self


class ValueSynonymEntry(_Model):
    """枚举值零幻觉链接词典（Value Linker 的唯一真源）。"""

    field: Literal["industry_lvl1_code", "brand_name", "region_code", "merchant_tier"]
    value: str
    cn_name: str
    synonyms: tuple[str, ...] = ()
    domain_id: str = "sales"


class ValueDictionary(_Model):
    entries: tuple[ValueSynonymEntry, ...] = ()


class ReconciliationBridge(_Model):
    bridge_id: str
    concept_name: str
    left_metric: str
    right_metric: str
    diff_component_uris: tuple[dict[str, Any], ...] = ()
    bridge_equation: str
    residual_check: dict[str, Any]


class OntologyDocument(_Model):
    ontology_version: str
    gravitino_metalake: str
    primary_online_engine: str
    entities: tuple[dict[str, Any], ...]
    dimensions_and_segments: tuple[DimensionDefinition, ...]
    metrics: tuple[MetricDefinition, ...]
    reconciliation_bridges: tuple[ReconciliationBridge, ...] = ()
    value_dictionary: tuple[ValueSynonymEntry, ...] = ()

    @model_validator(mode="after")
    def _unique_and_closed(self) -> OntologyDocument:
        metric_uris = [m.metric_uri for m in self.metrics]
        if len(metric_uris) != len(set(metric_uris)):
            dupes = sorted({u for u in metric_uris if metric_uris.count(u) > 1})
            raise ValueError(f"metric_uri 重复: {dupes}")
        # 客群/维度 URI 允许跨域同名（core_customer 在三个域各有定义），但同域内必须唯一
        pairs = [(d.domain_id, d.dim_uri) for d in self.dimensions_and_segments]
        if len(pairs) != len(set(pairs)):
            raise ValueError("同一域内 dim_uri 重复")
        # 对账桥闭包：方程内所有 metric:// URI 必须已注册
        known = set(metric_uris)
        for bridge in self.reconciliation_bridges:
            referenced = {bridge.left_metric, bridge.right_metric}
            referenced.update(item["uri"] for item in bridge.diff_component_uris if "uri" in item)
            missing = referenced - known
            if missing:
                raise ValueError(f"对账桥 {bridge.bridge_id} 引用了未注册指标: {sorted(missing)}")
        return self


class DagSpec(_Model):
    dag_spec_version: str
    metric_uri: str
    cn_name: str
    domain_id: str
    certification_tier: CertificationTier
    additivity: Additivity
    output_grain: tuple[str, ...]
    time_dimension: str
    pruning_guardrails: dict[str, Any]
    schedule_policy: dict[str, Any]
    authoritative_skeleton: dict[str, Any]
    weight_contract: WeightContract
    stages: tuple[dict[str, Any], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _stage_graph_consistency(self) -> DagSpec:
        node_ids = [stage.get("node_id") for stage in self.stages]
        if None in node_ids or len(node_ids) != len(set(node_ids)):
            raise ValueError("DAG stage node_id 缺失或重复")
        known = set(node_ids)
        for stage in self.stages:
            unknown = set(stage.get("depends_on") or ()) - known
            if unknown:
                raise ValueError(f"stage {stage.get('node_id')} 依赖了不存在的节点 {sorted(unknown)}")
        if self.pruning_guardrails.get("require_dqc_status") != "PASSED":
            raise ValueError("DAG 剪枝必须要求 dqc_status=PASSED")
        if self.pruning_guardrails.get("forbid_cross_grain_non_additive_rollup") is not True:
            raise ValueError("DAG 必须禁止非可加指标跨粒度上卷")
        return self

    def defaults(self) -> dict[str, float]:
        return dict(self.weight_contract.default_weights)


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"YAML 真源必须是映射: {path}")
    return data


@lru_cache(maxsize=1)
def ontology() -> OntologyDocument:
    return OntologyDocument.model_validate(
        _load_yaml(repo_root() / "schemas" / "ontology" / "enterprise_domain_ontology_example.yaml")
    )


@lru_cache(maxsize=1)
def metric_dag() -> DagSpec:
    return DagSpec.model_validate(
        _load_yaml(repo_root() / "schemas" / "metrics" / "multi_stage_weighted_metric_dag.yaml")
    )


__all__ = [
    "DagSpec",
    "DimensionDefinition",
    "MetricDefinition",
    "OntologyDocument",
    "ValueDictionary",
    "ValueSynonymEntry",
    "WeightContract",
    "WeightOverrideError",
    "metric_dag",
    "normalize_weights",
    "ontology",
]
