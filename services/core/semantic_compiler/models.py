"""SEMANTIC COMPILER 公共模型：编译输入、逐指标就绪态与编译产物。

设计约束（CLAUDE.md v3.0 红线段）：
- 编译器是**纯函数**：分区水位/物化候选由调用方以只读快照注入，编译器不自行连库；
- 所有产物携带 ``safe_result_key`` 的组成因子（spec_hash / watermark / engine_id），
  确保 M3 缓存层无需二次推导；
- ``DATA_NOT_READY`` 指标的数值一律编译为 SQL ``NULL`` 字面量，严禁被 COUNT/SUM 静默填 0。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from contracts.intent_dsl_v3 import (
    CanonicalQueryPlan,
    IntentPipelineResult,
    Step3OntologyGrounding,
    TimeAnchor,
)
from contracts.security import UserSecurityContext, compute_safe_result_key
from contracts.semantic_evidence import InterpretationContract
from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


@dataclass(frozen=True)
class CompileInput:
    """一次编译所需的全部不可变输入（由编排器从 Step 1/3/5 与安全上下文汇总）。"""

    plan: CanonicalQueryPlan
    security: UserSecurityContext
    grounding: Step3OntologyGrounding
    anchors: tuple[TimeAnchor, ...]

    @classmethod
    def from_pipeline(cls, result: IntentPipelineResult) -> CompileInput:
        if result.step5_canonical_dsl is None:
            raise ValueError("gate_decision != AUTO_LOCKED 的流水线结果没有可编译的 DSL")
        return cls(
            plan=result.step5_canonical_dsl,
            security=result.user_security_context,
            grounding=result.step3_ontology_grounding,
            anchors=result.step1_temporal_coref.time_anchors,
        )

    def metric_uri(self, candidate_ref: str) -> str:
        for candidate in self.grounding.metric_candidates:
            if candidate.candidate_id == candidate_ref:
                return candidate.metric_uri
        raise KeyError(f"未找到指标候选引用: {candidate_ref}")

    def dim_uri(self, dim_ref: str) -> str:
        for dim in self.grounding.bound_dimensions:
            if dim.dim_binding_id == dim_ref:
                return dim.dim_uri
        raise KeyError(f"未找到维度绑定引用: {dim_ref}")

    def segment_uri(self, segment_ref: str) -> str:
        for seg in self.grounding.bound_segments:
            if seg.segment_binding_id == segment_ref:
                return seg.dim_uri
        raise KeyError(f"未找到客群绑定引用: {segment_ref}")

    def filter_binding(self, filter_ref: str):
        for bound in self.grounding.bound_filters:
            if bound.filter_binding_id == filter_ref:
                return bound
        raise KeyError(f"未找到过滤绑定引用: {filter_ref}")

    def anchor(self, anchor_ref: str) -> TimeAnchor:
        for anchor in self.anchors:
            if anchor.anchor_id == anchor_ref:
                return anchor
        raise KeyError(f"未找到时间锚点引用: {anchor_ref}")


class MetricReadiness(_Model):
    """逐指标分区水位 + 财务锁账核验结果（RT-05 的唯一判定载体）。"""

    metric_uri: str
    status: Literal["READY", "DATA_NOT_READY"]
    value_policy: Literal["RETURN_VALUE", "ABSTAIN_NULL"]
    partition_keys: tuple[str, ...]
    watermark: str | None = None
    dqc_status: str | None = None
    lock_status: str | None = None
    reason_code: str | None = None

    @property
    def is_ready(self) -> bool:
        return self.status == "READY"


class PruningDecision(_Model):
    metric_uri: str
    materialization_id: str
    accepted: bool
    gate_results: dict[str, bool]
    fallback_code: str | None = None
    reason: str


@dataclass(frozen=True)
class MaterializationCandidate:
    """物理物化视图候选（M2 由调用方注入；M3/M6 由 Doris MPS 元数据提供）。"""

    materialization_id: str
    dataset_table: str
    spec_hash: str
    additivity: str
    watermark: str
    dqc_status: str
    grain: tuple[str, ...]


class CompiledBundle(_Model):
    """一次编译的确定性产物（AST 不随模型导出，统一以 SQL + 方言重现）。"""

    plan_type: str
    dialect: Literal["doris", "mysql", "clickhouse"]
    sql: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    metric_uris: tuple[str, ...]
    metric_readiness: dict[str, MetricReadiness]
    certification_level: Literal["CERTIFIED", "PARTIAL_NOT_READY", "EXPLORATORY"]
    pruning: tuple[PruningDecision, ...] = ()
    degradations: tuple[str, ...] = ()
    rls_applied: bool
    rls_scope_hash: str
    effective_weights: dict[str, float] | None = None
    canonical_dsl_hash: str
    metric_spec_hash: str
    data_watermark: str
    engine_id: str
    interpretation: InterpretationContract | None = None

    def safe_result_key(self, *, tenant_id: str, sensitivity_clearance: int) -> str:
        """M3 缓存 / SingleFlight / 卡片 / 快照共用的三键合一复合键。

        ``canonical_dsl_hash`` 只覆盖 DSL 骨架，维度/谓词身份由 Step 3 grounding
        的 ``dim_binding_id`` 间接引用（不同维度可能复用同一个 ``db_1``）。
        因此键必须再叠加**解析后的 SQL + 参数**，否则"按大区"与"按行业"会共用
        缓存键返回错误切片（L2 评测实测捕获）。
        """
        resolved_query_hash = hashlib.sha256(
            (
                self.canonical_dsl_hash
                + "\x1f"
                + self.sql
                + "\x1f"
                + json.dumps(self.parameters, sort_keys=True, default=str, ensure_ascii=False)
            ).encode()
        ).hexdigest()
        return compute_safe_result_key(
            tenant_id=tenant_id,
            canonical_dsl_hash=resolved_query_hash,
            rls_scope_hash=self.rls_scope_hash,
            sensitivity_clearance=sensitivity_clearance,
            metric_spec_hash=self.metric_spec_hash,
            data_watermark=self.data_watermark,
            engine_id=self.engine_id,
        )

    @property
    def has_not_ready_metrics(self) -> bool:
        return any(not r.is_ready for r in self.metric_readiness.values())


def canonical_dsl_hash(plan: CanonicalQueryPlan) -> str:
    """DSL 规范哈希：与缓存键 / 事件 Payload / 审计日志共用同一实现（DRY）。"""
    from contracts.intent_dsl_v3 import canonical_plan_hash

    return canonical_plan_hash(plan)


__all__ = [
    "CompileInput",
    "CompiledBundle",
    "MaterializationCandidate",
    "MetricReadiness",
    "PruningDecision",
    "canonical_dsl_hash",
]
