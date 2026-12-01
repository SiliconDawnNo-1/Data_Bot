"""[P3] ext_viz_trace：确定性白盒推导链与 ECharts v5 图表编译器。

设计边界（SPI ``VizCompiler``，FAIL_OPEN，timeout 100ms）：

- **纯函数**：不连库、不调 LLM、无随机数；同样输入必得同样输出（可快照测试）；
- **只做增强**：表格数据与值都由 Core 交付；本插件只产出 6 步推导链摘要与
  图表 spec。插件关闭或失败时 Core 仍返回纯表格 + 数值凭证（VIZ_FALLBACK_TABLE_ONLY）；
- **数据绑定而非数据拷贝**：``chart_spec.dataBinding`` 指明分类列与系列列，
  前端从 ``table_payload`` 填充，避免同一份数据在 SSE 中重复传输。
"""

from __future__ import annotations

from typing import Any

from contracts.events_and_sse import TableColumn
from contracts.extension_dto import ArrowTableMeta, CompiledPresentationBundle
from contracts.intent_dsl_v3 import (
    CanonicalQueryPlan,
    CompositeSubtaskPlan,
    PerMetricTimeBinding,
    ReconciliationBridgePlan,
    WhatIfSimulationPlan,
)

#: 固定调色板（ECharts 默认色板），确保图表样式跨会话一致。
_PALETTE = (
    "#5470c6",
    "#91cc75",
    "#fac858",
    "#ee6666",
    "#73c0de",
    "#3ba272",
    "#fc8452",
    "#9a60b4",
)

_DIM_PREFIXES = ("dim://", "segment://", "semantic://result/grain")
_METRIC_PREFIX = "metric://"


def _time_bindings(dsl: CanonicalQueryPlan) -> tuple[PerMetricTimeBinding, ...]:
    if isinstance(dsl, CompositeSubtaskPlan):
        return dsl.sub_plans[0].per_metric_time
    return dsl.per_metric_time


def _metric_uris(dsl: CanonicalQueryPlan) -> tuple[str, ...]:
    if isinstance(dsl, CompositeSubtaskPlan):
        out: list[str] = []
        for sub in dsl.sub_plans:
            out.extend(_metric_uris(sub))
        return tuple(dict.fromkeys(out))
    if isinstance(dsl, ReconciliationBridgePlan):
        return (dsl.left_metric_uri, dsl.right_metric_uri)
    if isinstance(dsl, WhatIfSimulationPlan):
        return (dsl.target_metric_uri,)
    return dsl.locked_metrics


def _short_uri(uri: str) -> str:
    """``metric://sales/net_revenue@v1`` → ``sales/net_revenue``（去掉协议与版本）。"""
    body = uri.split("://", 1)[-1]
    return body.split("@", 1)[0]


def _plan_label(dsl: CanonicalQueryPlan) -> str:
    labels = {
        "METRIC_QUERY_PLAN": "指标查询",
        "WHAT_IF_SIMULATION_PLAN": "What-If 权重模拟",
        "RECONCILIATION_BRIDGE_PLAN": "会计对账桥",
        "COMPOSITE_SUBTASK_PLAN": "复合子任务",
    }
    return labels.get(dsl.plan_type, dsl.plan_type)


def _window(dsl: CanonicalQueryPlan) -> tuple[str | None, str | None]:
    bindings = _time_bindings(dsl)
    if not bindings:
        return None, None
    return bindings[0].start_date, bindings[0].end_date


def _dimension_columns(columns: tuple[TableColumn, ...]) -> tuple[TableColumn, ...]:
    return tuple(
        column
        for column in columns
        if column.semantic_uri.startswith(_DIM_PREFIXES)
    )


def _metric_columns(columns: tuple[TableColumn, ...]) -> tuple[TableColumn, ...]:
    return tuple(
        column
        for column in columns
        if column.semantic_uri.startswith(_METRIC_PREFIX) or column.name.startswith(("value", "sim_score"))
    )


def _chart_spec(dsl: CanonicalQueryPlan, result_meta: ArrowTableMeta) -> dict[str, Any] | None:
    """确定性图表 spec；无法从结果形状得到有意义的图时返回 None（只给表格）。"""
    if result_meta.row_count <= 1:
        return None
    dims = _dimension_columns(result_meta.columns)
    metrics = _metric_columns(result_meta.columns)
    if not dims or not metrics:
        return None
    category = dims[0]
    start, end = _window(dsl)
    title = " / ".join(_short_uri(uri) for uri in _metric_uris(dsl))
    if start and end:
        title = f"{title}（{start} ~ {end}）"
    chart_type = "line" if _is_temporal(dsl) else "bar"
    series = [
        {
            "name": _short_uri(column.semantic_uri) if column.semantic_uri.startswith(_METRIC_PREFIX) else column.name,
            "type": chart_type,
            "encode": {"x": category.name, "y": column.name},
        }
        for column in metrics
    ]
    return {
        "title": {"text": title},
        "tooltip": {"trigger": "axis"},
        "legend": {"top": 0},
        "grid": {"left": 48, "right": 24, "top": 48, "bottom": 48},
        "xAxis": {"type": "category", "name": category.name},
        "yAxis": {"type": "value"},
        "color": list(_PALETTE),
        "series": series,
        "dataBinding": {
            "category_column": category.name,
            "series_columns": [column.name for column in metrics],
        },
    }


def _is_temporal(dsl: CanonicalQueryPlan) -> bool:
    bindings = _time_bindings(dsl)
    return bool(bindings and bindings[0].comparison_offset != "NONE")


def _trace_steps(dsl: CanonicalQueryPlan, result_meta: ArrowTableMeta) -> tuple[dict[str, Any], ...]:
    start, end = _window(dsl)
    metrics = _metric_uris(dsl)
    dims = _dimension_columns(result_meta.columns)
    weights: dict[str, float] = {}
    if isinstance(dsl, WhatIfSimulationPlan):
        weights = {override.weight_code: override.target_value for override in dsl.weight_overrides}
    return (
        {
            "step_code": "UNDERSTAND",
            "plain_summary": f"识别为{_plan_label(dsl)}，时间窗 {start or '未指定'} ~ {end or '未指定'}",
            "technical_payload": {"plan_type": dsl.plan_type, "metric_count": len(metrics)},
        },
        {
            "step_code": "ONTOLOGY_LOCK",
            "plain_summary": "锁定指标：" + ("、".join(_short_uri(uri) for uri in metrics) or "无"),
            "technical_payload": {"metric_uris": list(metrics)},
        },
        {
            "step_code": "FILTER_SECURITY",
            "plain_summary": f"按账号权限注入 {len(dims)} 个维度粒度",
            "technical_payload": {"dimension_columns": [column.name for column in dims]},
        },
        {
            "step_code": "PLAN_PRUNE",
            "plain_summary": "确定性编译执行计划并核验物化剪枝",
            "technical_payload": {"weight_overrides": weights},
        },
        {
            "step_code": "VERIFY",
            "plain_summary": f"结果集共 {result_meta.row_count} 行（统计基线核验由 Core 完成）",
            "technical_payload": {"row_count": result_meta.row_count},
        },
        {
            "step_code": "RECEIPT",
            "plain_summary": "数值凭证由 Core 签发（插件不掌握凭证状态）",
            "technical_payload": {"spill_export_token": result_meta.spill_export_token},
        },
    )


class VizTraceCompiler:
    """``VizCompiler`` 的唯一 v1 实现（无状态，可并发复用）。"""

    def compile(
        self,
        dsl: CanonicalQueryPlan,
        result_meta: ArrowTableMeta,
        attribution: dict[str, Any] | None = None,  # noqa: ARG002 - v1 归因卡由 M6 使用
    ) -> CompiledPresentationBundle:
        return CompiledPresentationBundle(
            table_columns=result_meta.columns,
            table_rows=(),
            chart_spec=_chart_spec(dsl, result_meta),
            trace_steps=_trace_steps(dsl, result_meta),
            fallback_table_only=False,
        )


__all__ = ["VizTraceCompiler"]
