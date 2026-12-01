"""Gate 1：编译前 DSL / 安全 / 血缘静态校验（纯函数，零 IO）。

一旦违反即抛 :class:`GateFailure`，由 API 层映射为 HTTP 400/403；
下游编译器不做任何"先编译再补救"的隐式修复。
"""

from __future__ import annotations

from contracts.intent_dsl_v3 import (
    CompositeSubtaskPlan,
    MetricQueryPlan,
    ReconciliationBridgePlan,
    WhatIfSimulationPlan,
)
from contracts.ontology_and_dag import normalize_weights
from contracts.security import UserSecurityContext

from services.core.semantic_compiler.catalog import CatalogError, SemanticCatalog
from services.core.semantic_compiler.models import CompileInput


class GateFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def gate1_check(inp: CompileInput, catalog: SemanticCatalog) -> None:
    plan = inp.plan
    if isinstance(plan, CompositeSubtaskPlan):
        for sub in plan.sub_plans:
            _check_leaf(inp, catalog, sub, security=inp.security)
        return
    _check_leaf(inp, catalog, plan, security=inp.security)


def _check_leaf(inp: CompileInput, catalog: SemanticCatalog, plan, *, security: UserSecurityContext) -> None:
    if isinstance(plan, MetricQueryPlan):
        metric_uris = [inp.metric_uri(ref) for ref in plan.metric_candidate_refs]
        _check_metrics(catalog, metric_uris, plan.per_metric_time, security)
        _check_refs(inp, plan.group_by_dim_refs, plan.segment_refs, plan.where_predicates)
        for metric_uri in metric_uris:
            if catalog.is_dag_metric(metric_uri):
                continue
            if not metric_uri.startswith("metric://"):
                raise GateFailure("ERR_INVALID_METRIC_URI", metric_uri)
    elif isinstance(plan, WhatIfSimulationPlan):
        if not catalog.is_dag_metric(plan.target_metric_uri):
            raise GateFailure(
                "ERR_WEIGHT_OVERRIDE_UNSUPPORTED_METRIC",
                "v1 权重覆盖只允许作用在加权 DAG 指标上",
            )
        _check_metrics(catalog, [plan.target_metric_uri], plan.per_metric_time, security)
        _check_refs(inp, plan.group_by_dim_refs, plan.segment_refs, plan.where_predicates)
        _check_weight_overrides(catalog, plan.target_metric_uri, plan.weight_overrides)
    elif isinstance(plan, ReconciliationBridgePlan):
        try:
            bridge = catalog.bridge(plan.bridge_uri)
        except CatalogError as exc:
            raise GateFailure("ERR_UNKNOWN_BRIDGE", str(exc)) from exc
        if bridge.left_metric != plan.left_metric_uri or bridge.right_metric != plan.right_metric_uri:
            raise GateFailure("ERR_BRIDGE_METRIC_MISMATCH", "对账桥左右指标与本体注册不一致")
        uris = [bridge.left_metric, bridge.right_metric]
        _check_metrics(catalog, uris, plan.per_metric_time, security)
        if plan.max_residual_ratio > 0.001:
            raise GateFailure("ERR_BRIDGE_RESIDUAL_TOO_LOOSE", "对账桥残差阈值不得超过 SSOT 的 0.1%")
    else:  # pragma: no cover - 判别联合体穷尽
        raise GateFailure("ERR_UNKNOWN_PLAN_TYPE", type(plan).__name__)


def _check_metrics(catalog, metric_uris, per_metric_time, security) -> None:
    for metric_uri in metric_uris:
        try:
            metric = None if catalog.is_dag_metric(metric_uri) else catalog.metric(metric_uri)
        except CatalogError as exc:
            raise GateFailure("ERR_UNKNOWN_METRIC", str(exc)) from exc
        table = (
            None
            if metric is None
            else catalog.physical_table(metric_uri)
        )
        if metric is not None and security.sensitivity_clearance < metric.required_clearance:
            raise GateFailure(
                "ERR_METRIC_CLEARANCE_DENIED",
                f"{metric_uri} 需要 clearance>={metric.required_clearance}，"
                f"当前账号为 {security.sensitivity_clearance}",
            )
        if table is not None and _scoped(security):
            binding = catalog.rls_binding(table)
            if binding.kind == "NONE":
                raise GateFailure(
                    "ERR_RLS_UNSUPPORTED_DATASET",
                    f"{table} 没有可用的机构维度，scoped 用户禁止查询",
                )
        if metric_uri not in {t.metric_uri for t in per_metric_time} and len(per_metric_time) > 1:
            raise GateFailure("ERR_MISSING_PER_METRIC_TIME", metric_uri)
    if not per_metric_time:
        raise GateFailure("ERR_MISSING_PER_METRIC_TIME", "per_metric_time 为空")


def _check_refs(inp: CompileInput, dim_refs, segment_refs, predicates) -> None:
    for ref in dim_refs:
        try:
            inp.dim_uri(ref)
        except KeyError as exc:
            raise GateFailure("ERR_UNBOUND_DIM_REF", str(exc)) from exc
    for ref in segment_refs:
        try:
            inp.segment_uri(ref)
        except KeyError as exc:
            raise GateFailure("ERR_UNBOUND_SEGMENT_REF", str(exc)) from exc
    for ref in _predicate_filter_refs(predicates):
        try:
            inp.filter_binding(ref)
        except KeyError as exc:
            raise GateFailure("ERR_UNBOUND_FILTER_REF", str(exc)) from exc


def _predicate_filter_refs(node) -> list[str]:
    if node is None:
        return []
    refs: list[str] = []
    for attr in ("children",):
        for child in getattr(node, attr, ()) or ():
            refs.extend(_predicate_filter_refs(child))
    if getattr(node, "child", None) is not None:
        refs.extend(_predicate_filter_refs(node.child))
    if getattr(node, "event_predicate", None) is not None:
        refs.extend(_predicate_filter_refs(node.event_predicate))
    if hasattr(node, "filter_binding_id"):
        refs.append(node.filter_binding_id)
    return refs


def _check_weight_overrides(catalog, metric_uri, overrides) -> None:
    dag = catalog.dag
    allowed = dag.weight_contract.allowed_weight_codes
    overrides_map: dict[str, float] = {}
    for override in overrides:
        if override.weight_code not in allowed:
            raise GateFailure(
                "ERR_INVALID_WEIGHT_OVERRIDE",
                f"非法权重键 {override.weight_code}，合法键 {sorted(allowed)}",
            )
        overrides_map[override.weight_code] = override.target_value
    try:
        normalize_weights(
            overrides_map,
            dag.weight_contract.default_weights,
            allowed_codes=allowed,
            tolerance_epsilon=dag.weight_contract.tolerance_epsilon,
        )
    except ValueError as exc:
        message = str(exc)
        code = message.split(":", 1)[0]
        raise GateFailure(code, message) from exc


def _scoped(security: UserSecurityContext) -> bool:
    return security.rls_org_scope.scope_mode == "SCOPED"


__all__ = ["GateFailure", "gate1_check"]
