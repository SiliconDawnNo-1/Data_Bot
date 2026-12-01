"""L1：[P3] ext_viz_trace 纯函数确定性 + FAIL_OPEN 降级语义。"""

from __future__ import annotations

import json

import pytest
from contracts.events_and_sse import TableColumn
from contracts.extension_dto import ArrowTableMeta, CompiledPresentationBundle
from contracts.intent_dsl_v3 import (
    LineageWatermark,
    MetricQueryPlan,
    PerMetricTimeBinding,
)
from services.core.config import feature_flags
from services.core.spi.registry import ExtensionRegistry
from services.extensions.ext_viz_trace import VizTraceCompiler

pytestmark = pytest.mark.l1

SALES = "metric://sales/net_revenue@v1"


def _columns(with_dim: bool) -> tuple[TableColumn, ...]:
    cols = [TableColumn(name="metric_uri", semantic_uri="semantic://result/metric_uri", data_type="string")]
    if with_dim:
        cols.append(TableColumn(name="dim://sales/sales_region", semantic_uri="dim://sales/sales_region", data_type="string"))
    cols.append(TableColumn(name="value_0", semantic_uri=SALES, data_type="decimal"))
    return tuple(cols)


def _plan() -> MetricQueryPlan:
    return MetricQueryPlan(
        plan_type="METRIC_QUERY_PLAN",
        dsl_version="3.0",
        metric_candidate_refs=("mc_1",),
        locked_metrics=(SALES,),
        group_by_dim_refs=("db_1",),
        per_metric_time=(
            PerMetricTimeBinding(
                metric_uri=SALES,
                time_anchor_id="ta_1",
                time_dimension="sign_date",
                start_date="2026-10-01",
                end_date="2026-10-31",
                grain="MONTH",
                calendar_type="NATURAL_CALENDAR",
                comparison_offset="NONE",
                mtd_aligned=False,
                not_ready_policy="ABSTAIN_NULL",
            ),
        ),
        lineage_watermark=LineageWatermark(
            department_name="sales", formula_summary="test", temporal_mode="AS_WAS", applied_effective_weights={}
        ),
    )


def test_compile_is_deterministic() -> None:
    plugin = VizTraceCompiler()
    meta = ArrowTableMeta(columns=_columns(with_dim=True), row_count=12)
    first = plugin.compile(_plan(), meta)
    second = plugin.compile(_plan(), meta)
    assert first == second
    assert json.dumps(first.chart_spec, sort_keys=True) == json.dumps(second.chart_spec, sort_keys=True)


def test_grouped_result_gets_bar_chart_with_data_binding() -> None:
    bundle = VizTraceCompiler().compile(
        _plan(), ArrowTableMeta(columns=_columns(with_dim=True), row_count=3)
    )
    assert bundle.chart_spec is not None
    assert bundle.chart_spec["dataBinding"]["category_column"] == "dim://sales/sales_region"
    assert bundle.chart_spec["dataBinding"]["series_columns"] == ["value_0"]
    assert bundle.chart_spec["series"][0]["type"] == "bar"


def test_scalar_result_has_no_chart_but_full_trace_chain() -> None:
    bundle = VizTraceCompiler().compile(
        _plan(), ArrowTableMeta(columns=_columns(with_dim=False), row_count=1)
    )
    assert bundle.chart_spec is None
    assert [step["step_code"] for step in bundle.trace_steps] == [
        "UNDERSTAND",
        "ONTOLOGY_LOCK",
        "FILTER_SECURITY",
        "PLAN_PRUNE",
        "VERIFY",
        "RECEIPT",
    ]
    assert bundle.fallback_table_only is False


class _ExplodingViz:
    def compile(self, dsl, result_meta, attribution=None) -> CompiledPresentationBundle:
        raise RuntimeError("boom")


def test_registry_fail_open_marks_degradation_and_falls_back_to_table() -> None:
    flags = feature_flags().reset_to_core_only()
    # 显式打开 P3 以验证其故障隔离语义
    viz_ext = flags.extension("ext_viz_trace").model_copy(update={"enabled": True})
    flags = flags.model_copy(update={"extensions": {**flags.extensions, "ext_viz_trace": viz_ext}})
    registry = ExtensionRegistry(flags)
    registry.register("ext_viz_trace", _ExplodingViz())

    import asyncio

    call = asyncio.run(registry.call("ext_viz_trace", "compile", _plan(), ArrowTableMeta(columns=(), row_count=0)))
    assert call.called is True
    assert call.degraded is True
    assert call.value is None
    assert call.degradation_code == "VIZ_FALLBACK_TABLE_ONLY"


def test_disabled_plugin_is_skipped_without_degradation() -> None:
    flags = feature_flags().reset_to_core_only()
    registry = ExtensionRegistry(flags)
    registry.register("ext_viz_trace", VizTraceCompiler())

    import asyncio

    call = asyncio.run(registry.call("ext_viz_trace", "compile", _plan(), ArrowTableMeta(columns=(), row_count=0)))
    assert call.called is False
    assert call.degraded is False
    assert call.value is None
