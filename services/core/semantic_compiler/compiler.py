"""C3 单趟 SQLGlot 语义编译器。

输入：Step 5 签发的封闭 DSL v3 + 用户安全上下文 + Step 1/3 的已验绑定 + 分区水位快照。
输出：目标方言 SQL、参数化 RLS、逐指标就绪态、物化剪枝决策与数字凭证等级。

覆盖的红队红线（编译层）：
- RT-04 双期对齐 / 财年窗口保真
- RT-05 财务未锁账 => ``NULL`` + ``DATA_NOT_READY``（严禁填 0）
- RT-06 加权 DAG 骨架 LEFT JOIN + 0 单高客诉 0 分 + 缺省子分
- RT-07 可空列加减法 100% COALESCE
- RT-08 SCD2 半开区间 ``[eff_start, eff_end)`` + ``eff_end IS NULL`` 当前态
- RT-10 对称预聚合 CTE / ``NOT EXISTS`` 反连接 / 半可加跨期 SUM 拦截
- RT-11② 会计对账桥（含 ``+ prior_deferred_released`` 与残差率）
- RT-12 四重物化剪枝
- RT-13 RLS 仅注入 FROM 内层子查询 + Gate 2 变体检测
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from contracts.intent_dsl_v3 import (
    CompositeSubtaskPlan,
    MetricQueryPlan,
    PerMetricTimeBinding,
    PredicateAndOr,
    PredicateComparison,
    PredicateNode,
    PredicateNot,
    PredicateNotExists,
    ReconciliationBridgePlan,
    SubPlan,
    WhatIfSimulationPlan,
)
from contracts.ontology_and_dag import DimensionDefinition, MetricDefinition, normalize_weights
from contracts.security import RlsOrgScope, UserSecurityContext
from contracts.semantic_evidence import (
    FilterInterpretation,
    HavingInterpretation,
    InterpretationContract,
    OrderLimitInterpretation,
    TimeWindowInterpretation,
)

from services.core.verification_harness.gate1 import GateFailure, gate1_check
from services.core.verification_harness.gate2 import Gate2Expectations, verify_compiled_sql

from .builder import (
    ParamBag,
    comparison_sql,
    conditional_aggregate,
    ontology_filter_sql,
    render_dialect,
)
from .catalog import (
    ALLOWED_CORRELATION_KEYS,
    CatalogError,
    RlsBinding,
    SemanticCatalog,
    default_catalog,
)
from .models import (
    CompiledBundle,
    CompileInput,
    MetricReadiness,
    PruningDecision,
    canonical_dsl_hash,
)
from .pruning import accepted_materialization, decide_materializations
from .readiness import (
    ReadinessSnapshot,
    check_metric_readiness,
    derive_partition_plan,
    seed_readiness_snapshot,
)


class CompileRejected(Exception):
    """编译期硬拒绝：携带稳定错误码与可点击引导（Gate 1/2 共用）。"""

    def __init__(self, code: str, message: str, *, http_status: int = 400, guidance: dict | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.http_status = http_status
        self.guidance = guidance or {}


@dataclass
class _Scope:
    params: ParamBag
    readiness: ReadinessSnapshot | None
    catalog: SemanticCatalog
    inp: CompileInput | None = None
    ctes: list[tuple[str, str]] = field(default_factory=list)
    degradations: list[str] = field(default_factory=list)
    pruning: list[PruningDecision] = field(default_factory=list)
    metric_readiness: dict[str, MetricReadiness] = field(default_factory=dict)
    mandatory_columns: set[str] = field(default_factory=set)
    partition_columns: set[str] = field(default_factory=set)
    anti_join_columns: set[str] = field(default_factory=set)
    anti_join_event_columns: set[str] = field(default_factory=set)
    semi_additive_columns: set[str] = field(default_factory=set)
    effective_weights: dict[str, float] | None = None

    def add_cte(self, name: str, sql: str) -> str:
        self.ctes.append((name, sql))
        return name


@dataclass(frozen=True)
class _MetricBinding:
    index: int
    metric: MetricDefinition
    time: PerMetricTimeBinding
    start: date
    end: date
    readiness: MetricReadiness


class SemanticCompiler:
    def __init__(
        self,
        *,
        catalog: SemanticCatalog | None = None,
        readiness: ReadinessSnapshot | None = None,
        materializations=(),
    ) -> None:
        self.catalog = catalog or default_catalog()
        self.readiness = readiness if readiness is not None else seed_readiness_snapshot()
        self.materializations = tuple(materializations)

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------

    def compile(self, inp: CompileInput, *, dialect: str = "doris") -> CompiledBundle:
        if dialect not in ("doris", "mysql", "clickhouse"):
            raise CompileRejected("ERR_UNSUPPORTED_DIALECT", f"不支持的方言 {dialect}")
        gate1_check(inp, self.catalog)
        self._assert_supported_features(inp)
        scope = _Scope(params=ParamBag(), readiness=self.readiness, catalog=self.catalog, inp=inp)
        plan = inp.plan

        if isinstance(plan, CompositeSubtaskPlan):
            sql, metric_uris = self._compile_composite(scope, inp)
            plan_type = "COMPOSITE_SUBTASK_PLAN"
        elif isinstance(plan, WhatIfSimulationPlan):
            sql, metric_uris = self._compile_what_if(scope, inp, plan)
            plan_type = "WHAT_IF_SIMULATION_PLAN"
        elif isinstance(plan, ReconciliationBridgePlan):
            sql, metric_uris = self._compile_bridge(scope, inp, plan)
            plan_type = "RECONCILIATION_BRIDGE_PLAN"
        else:
            sql, metric_uris = self._compile_metric_query(scope, inp, plan)
            plan_type = "METRIC_QUERY_PLAN"

        self._verify_gate2(scope, sql, dialect)
        rendered = render_dialect(sql, dialect) if dialect != "doris" else sql

        readiness_values = list(scope.metric_readiness.values())
        not_ready = [r for r in readiness_values if not r.is_ready]
        certification = "PARTIAL_NOT_READY" if not_ready else "CERTIFIED"
        watermarks = [r.watermark for r in readiness_values if r.watermark]
        data_watermark = min(watermarks) if watermarks else "UNREGISTERED"

        return CompiledBundle(
            plan_type=plan_type,
            dialect=dialect,  # type: ignore[arg-type]
            sql=rendered,
            parameters=dict(scope.params.params),
            metric_uris=metric_uris,
            metric_readiness=dict(scope.metric_readiness),
            certification_level=certification,
            pruning=tuple(scope.pruning),
            degradations=tuple(dict.fromkeys(scope.degradations)),
            rls_applied=any("rls" in name for name in scope.params.params),
            rls_scope_hash=inp.security.rls_scope_hash,
            effective_weights=scope.effective_weights,
            canonical_dsl_hash=canonical_dsl_hash(plan),
            metric_spec_hash=self.catalog.combined_spec_hash(metric_uris),
            data_watermark=data_watermark,
            engine_id=self._engine_id(metric_uris),
            interpretation=self._interpretation(inp),
        )

    # ------------------------------------------------------------------
    # METRIC_QUERY_PLAN
    # ------------------------------------------------------------------

    def _compile_metric_query(
        self, scope: _Scope, inp: CompileInput, plan: MetricQueryPlan
    ) -> tuple[str, tuple[str, ...]]:
        metric_uris = tuple(inp.metric_uri(ref) for ref in plan.metric_candidate_refs)
        if any(self.catalog.is_dag_metric(uri) for uri in metric_uris):
            if len(metric_uris) != 1:
                raise CompileRejected("ERR_DAG_METRIC_MULTI_LOCK", "v1 加权 DAG 指标只能单独查询")
            return self._compile_health(scope, inp, plan, overrides=())

        bindings = self._bind_metrics(scope, inp, list(metric_uris), plan.per_metric_time)
        domain_id = bindings[0].metric.domain_id
        try:
            dims = [
                self.catalog.dimension(inp.dim_uri(ref), domain_id=domain_id)
                for ref in plan.group_by_dim_refs
            ]
        except CatalogError as exc:
            raise CompileRejected("ERR_DIMENSION_DOMAIN_MISMATCH", str(exc)) from exc
        segment_filters = self._segment_filters(inp, plan.segment_refs, domain_id=domain_id)
        sql, _ = self._assemble_metric_select(
            scope,
            bindings,
            dims=dims,
            predicates=plan.where_predicates,
            segment_filters=segment_filters,
            scope_values=_scope_values(inp.security),
            security=inp.security,
            sort_limit=plan.sort_limit,
            dim_codes={ref: dim.dim_code for ref, dim in zip(plan.group_by_dim_refs, dims, strict=False)},
        )
        return sql, metric_uris

    def _assemble_metric_select(
        self,
        scope: _Scope,
        bindings: list[_MetricBinding],
        *,
        dims: list[DimensionDefinition],
        predicates: PredicateNode | None,
        segment_filters: list[dict],
        scope_values: tuple[str, ...] | None,
        security: UserSecurityContext,
        sort_limit=None,
        dim_codes: dict[str, str] | None = None,
    ) -> tuple[str, tuple[str, ...]]:
        cte_names: dict[int, str] = {}
        for binding in bindings:
            if binding.readiness.is_ready:
                cte_names[binding.index] = self._metric_cte(
                    scope,
                    binding,
                    dims=dims,
                    predicates=predicates,
                    segment_filters=segment_filters,
                    scope_values=scope_values,
                    security=security,
                )
        ready = [b for b in bindings if b.readiness.is_ready]

        if not dims:
            if sort_limit is not None:
                raise CompileRejected(
                    "ERR_UNSUPPORTED_PLAN_FEATURE",
                    "标量指标不支持 ORDER BY/LIMIT",
                )
            parts: list[str] = []
            for binding in bindings:
                idx = binding.index
                if not binding.readiness.is_ready:
                    parts.append(
                        f"SELECT '{binding.metric.metric_uri}' AS metric_uri, "
                        f"CAST(NULL AS DECIMAL(24,6)) AS value_{idx}, NULL AS prior_value_{idx}, "
                        f"NULL AS comparison_ratio_{idx}, 'DATA_NOT_READY' AS metric_status_{idx}"
                    )
                    continue
                privacy_filter = _privacy_filter_sql(scope, binding)
                if binding.time.comparison_offset != "NONE":
                    parts.append(
                        f"SELECT '{binding.metric.metric_uri}' AS metric_uri, value AS value_{idx}, "
                        f"prior_value AS prior_value_{idx}, comparison_ratio AS comparison_ratio_{idx}, "
                        f"'READY' AS metric_status_{idx} FROM {cte_names[idx]}"
                        f"{privacy_filter}"
                    )
                else:
                    parts.append(
                        f"SELECT '{binding.metric.metric_uri}' AS metric_uri, value AS value_{idx}, "
                        f"NULL AS prior_value_{idx}, NULL AS comparison_ratio_{idx}, "
                        f"'READY' AS metric_status_{idx} FROM {cte_names[idx]}"
                        f"{privacy_filter}"
                    )
            sql = " UNION ALL ".join(parts) if parts else "SELECT 1 WHERE 1 = 0"
            return self._with_ctes(scope, sql), tuple(b.metric.metric_uri for b in bindings)

        keys = [dim.dim_code for dim in dims]
        if not ready:
            columns = [f"CAST(NULL AS VARCHAR) AS {key}" for key in keys]
            columns.extend(
                f"CAST(NULL AS DECIMAL(24,6)) AS value_{binding.index}" for binding in bindings
            )
            return (
                f"SELECT {', '.join(columns)} WHERE 1 = 0",
                tuple(b.metric.metric_uri for b in bindings),
            )
        if len(ready) == 1:
            only = ready[0]
            columns = [f"t0.{key} AS {key}" for key in keys]
            columns.append(f"t0.value AS value_{only.index}")
            if only.time.comparison_offset != "NONE":
                columns.append(f"t0.prior_value AS prior_value_{only.index}")
                columns.append(f"t0.comparison_ratio AS comparison_ratio_{only.index}")
            columns.extend(
                f"CAST(NULL AS DECIMAL(24,6)) AS value_{binding.index}"
                for binding in bindings
                if not binding.readiness.is_ready
            )
            sql = f"SELECT {', '.join(columns)} FROM {cte_names[only.index]} AS t0"
            sql += self._sort_suffix(scope, sort_limit, dim_codes or {})
            return self._with_ctes(scope, sql), tuple(b.metric.metric_uri for b in bindings)

        first = ready[0]
        joined = [first.index]
        select_cols: list[str] = []
        for key in keys:
            select_cols.append(
                f"COALESCE({', '.join(f't{idx}.{key}' for idx in [first.index])}) AS {key}"
            )
        for binding in bindings:
            if binding.readiness.is_ready:
                select_cols.append(f"t{binding.index}.value AS value_{binding.index}")
            else:
                select_cols.append(f"CAST(NULL AS DECIMAL(24,6)) AS value_{binding.index}")
        from_clause = f"{cte_names[first.index]} AS t{first.index}"
        for binding in ready[1:]:
            condition = " AND ".join(f"t{first.index}.{key} = t{binding.index}.{key}" for key in keys)
            from_clause += f" FULL OUTER JOIN {cte_names[binding.index]} AS t{binding.index} ON {condition}"
            joined.append(binding.index)
        for item_index, key in enumerate(keys):
            if len(joined) > 1:
                expr = ", ".join(f"t{idx}.{key}" for idx in joined)
                select_cols[item_index] = f"COALESCE({expr}) AS {key}"
        sql = f"SELECT {', '.join(select_cols)} FROM {from_clause}"
        sql += self._sort_suffix(scope, sort_limit, dim_codes or {})
        return self._with_ctes(scope, sql), tuple(b.metric.metric_uri for b in bindings)

    def _sort_suffix(self, scope: _Scope, sort_limit, dim_codes: dict[str, str]) -> str:
        if sort_limit is None:
            return ""
        parts: list[str] = []
        for order in sort_limit.order_by:
            ref = order.get("dim_binding_id")
            if ref is None or ref not in dim_codes:
                raise CompileRejected(
                    "ERR_UNSUPPORTED_PLAN_FEATURE",
                    f"排序目标 {order!r} 不是已绑定的分组维度",
                )
            direction = str(order.get("direction", "ASC")).upper()
            if direction not in ("ASC", "DESC"):
                raise CompileRejected("ERR_INVALID_SORT_DIRECTION", direction)
            parts.append(f"{dim_codes[ref]} {direction}")
        return f" ORDER BY {', '.join(parts)} LIMIT {scope.params.lit(sort_limit.limit)}"

    def _metric_cte(
        self,
        scope: _Scope,
        binding: _MetricBinding,
        *,
        dims: list[DimensionDefinition],
        predicates: PredicateNode | None,
        segment_filters: list[dict],
        scope_values: tuple[str, ...] | None,
        security: UserSecurityContext,
    ) -> str:
        metric = binding.metric
        params = scope.params
        base_table = scope.catalog.physical_table(metric.metric_uri)
        table = self._metric_source_table(scope, metric, binding.readiness.watermark)
        # RLS 映射始终基于 base table：物化视图候选不能绕过机构维度
        rls_binding = scope.catalog.rls_binding(base_table)

        if scope_values is not None and rls_binding.kind == "NONE":
            raise GateFailure("ERR_RLS_UNSUPPORTED_DATASET", base_table)

        comparison_start, comparison_end = binding.start, binding.end
        prior = None
        if binding.time.comparison_offset != "NONE":
            prior = _shift_period(binding.start, binding.end, binding.time.comparison_offset)
            comparison_start, comparison_end = min(binding.start, prior[0]), max(binding.end, prior[1])

        if metric.additivity == "SEMI_ADDITIVE" and binding.start != binding.end:
            raise CompileRejected(
                "ERR_SEMI_ADDITIVE_CROSS_PERIOD_SUM",
                "半可加指标禁止跨期 SUM，请切换为期末快照口径",
                guidance={"recommended_mode": "PERIOD_END_SNAPSHOT", "metric_uri": metric.metric_uri},
            )

        partition = derive_partition_plan(
            metric.partition_derivation_rule,
            comparison_start,
            comparison_end,
            period_end_snapshot=metric.additivity == "SEMI_ADDITIVE",
        )
        scope.partition_columns.add(partition.column)
        if metric.additivity == "SEMI_ADDITIVE":
            for column in _measure_columns(metric.measure_expression):
                if scope.catalog.is_semi_additive(table, column):
                    scope.semi_additive_columns.add(column)

        from_sql, fact_alias = self._fact_source(
            scope,
            table,
            rls_binding,
            scope_values,
            period_month=binding.start.strftime("%Y-%m"),
        )
        joins: list[str] = []
        needs_customer_dim = (
            bool(dims)
            or bool(segment_filters)
            or any(
                "dim_enterprise_customer_scd2" in self._dim_target(scope, dim_uri)
                for dim_uri in _predicate_dim_uris(predicates)
            )
            or (rls_binding.kind == "VIA_CUSTOMER_SCD2" and scope_values is not None)
        )
        if needs_customer_dim:
            join_key = scope.catalog.customer_join_key(base_table)
            if join_key is None:
                raise CompileRejected(
                    "ERR_DIMENSION_UNSUPPORTED_FOR_DATASET",
                    f"{base_table} 没有客户主数据关联键，无法应用客户维度/客群过滤",
                    guidance={"supported_tables": ["dws_sales_contract_daily", "dwd_contract_payment_di"]},
                )
            joins.append(
                self._customer_dim_join(
                    scope,
                    binding,
                    dims=dims,
                    segment_filters=segment_filters,
                    scope_values=scope_values,
                    alias="d",
                    fact_alias=fact_alias,
                    join_key=join_key,
                )
            )

        where_parts: list[str] = [partition.predicate_sql(params)]
        if prior is None:
            where_parts.append(_time_predicate(metric.time_dimension, binding.start, binding.end, params))
        else:
            where_parts.append(_time_predicate(metric.time_dimension, comparison_start, comparison_end, params))
        mandatory = metric.mandatory_filters_json or {}
        where_parts.append(ontology_filter_sql(mandatory, lambda col: f"{fact_alias}.{col}", params))
        scope.mandatory_columns.update(_filter_columns(mandatory))
        where_parts.extend(
            self._predicate_fragments(
                scope, predicates, fact_alias=fact_alias, event_alias="ev"
            )
        )

        grain_exprs: list[str] = []
        group_exprs: list[str] = []
        for dim in dims:
            if dim.physical_expr is None:
                raise CompileRejected("ERR_DIMENSION_WITHOUT_PHYSICAL_EXPR", dim.dim_uri)
            group_exprs.append(f"d.{dim.physical_expr}")
            grain_exprs.append(f"d.{dim.physical_expr} AS {dim.dim_code}")

        if prior is None:
            select_list = [*grain_exprs, f"{metric.measure_expression} AS value"]
        else:
            current_cond = _time_predicate(metric.time_dimension, binding.start, binding.end, params)
            prior_cond = _time_predicate(metric.time_dimension, prior[0], prior[1], params)
            select_list = [
                *grain_exprs,
                f"{conditional_aggregate(metric.measure_expression, current_cond)} AS value",
                f"{conditional_aggregate(metric.measure_expression, prior_cond)} AS prior_value",
            ]

        group_sql = f" GROUP BY {', '.join(group_exprs)}" if group_exprs else ""
        privacy_k = _privacy_min_k(metric)
        if privacy_k is not None:
            entity_key = metric.privacy_entity_key or "customer_id"
            if grain_exprs:
                group_sql += (
                    f" HAVING COUNT(DISTINCT {fact_alias}.{entity_key}) >= {params.lit(privacy_k)}"
                )
            else:
                select_list.append(
                    f"COUNT(DISTINCT {fact_alias}.{entity_key}) AS _entity_count"
                )
        cte_sql = (
            f"SELECT {', '.join(select_list)} FROM {from_sql} AS {fact_alias} "
            + " ".join(joins)
            + " WHERE "
            + " AND ".join(f"({part})" for part in where_parts if part)
            + group_sql
        )
        if prior is not None:
            cte_sql = (
                "SELECT *, "
                "CASE WHEN prior_value IS NULL OR prior_value = 0 THEN NULL "
                "ELSE ROUND((value - prior_value) / ABS(prior_value), 6) END AS comparison_ratio "
                f"FROM ({cte_sql}) AS cmp"
            )
        name = f"metric_{binding.index}"
        scope.add_cte(name, cte_sql)
        return name

    # ------------------------------------------------------------------
    # 事实源 / 维度 join / RLS
    # ------------------------------------------------------------------

    def _metric_source_table(self, scope: _Scope, metric: MetricDefinition, watermark: str) -> str:
        decisions = decide_materializations(
            metric,
            metric_spec_hash=scope.catalog.metric_spec_hash(metric.metric_uri),
            watermark=watermark,
            candidates=self.materializations,
        )
        scope.pruning.extend(decisions)
        for decision in decisions:
            if decision.fallback_code:
                scope.degradations.append(decision.fallback_code)
        accepted = accepted_materialization(decisions)
        return accepted or scope.catalog.physical_table(metric.metric_uri)

    def _fact_source(
        self,
        scope: _Scope,
        table: str,
        rls_binding: RlsBinding,
        scope_values: tuple[str, ...] | None,
        *,
        period_month: str | None = None,
    ) -> tuple[str, str]:
        """事实源包装：DIRECT / VIA_CUSTOMER / VIA_MERCHANT 的 scoped 过滤全部落在 FROM 内层子查询。"""
        params = scope.params
        if scope_values is not None:
            if rls_binding.kind == "DIRECT":
                column = rls_binding.column or "region_code"
                inner = (
                    f"SELECT * FROM {table} WHERE {column} IN "
                    f"({params.literal_list(scope_values, rls=True)})"
                )
                return f"({inner})", "f"
            if rls_binding.kind == "VIA_CUSTOMER_SCD2" and scope.catalog.customer_join_key(table):
                key = scope.catalog.customer_join_key(table)
                inner = (
                    f"SELECT * FROM {table} WHERE {key} IN ("
                    "SELECT customer_id FROM dim.dim_enterprise_customer_scd2 WHERE region_code IN ("
                    f"{params.literal_list(scope_values, rls=True)}))"
                )
                return f"({inner})", "f"
            if rls_binding.kind == "VIA_MERCHANT_WEIGHT":
                key = rls_binding.column or "merchant_id"
                month_clause = ""
                if period_month is not None:
                    month_clause = (
                        f" AND {params.lit(period_month)} >= eff_start_month "
                        f"AND (eff_end_month IS NULL OR {params.lit(period_month)} < eff_end_month)"
                    )
                inner = (
                    f"SELECT * FROM {table} WHERE {key} IN ("
                    "SELECT DISTINCT merchant_id FROM dim.dim_merchant_industry_weight_scd2 "
                    f"WHERE sales_region_code IN ({params.literal_list(scope_values, rls=True)})"
                    f"{month_clause})"
                )
                return f"({inner})", "f"
        return table, "f"

    def _customer_dim_join(
        self,
        scope: _Scope,
        binding: _MetricBinding,
        *,
        dims: list[DimensionDefinition],
        segment_filters: list[dict],
        scope_values: tuple[str, ...] | None,
        alias: str,
        fact_alias: str,
        join_key: str,
    ) -> str:
        metric = binding.metric
        params = scope.params
        dim = scope.catalog.dimension("dim://sales/sales_region", domain_id="sales")
        dim_table = scope.catalog.physical_table_of_dataset(dim.target_dataset)
        where_parts: list[str] = []
        if scope_values is not None:
            where_parts.append(f"region_code IN ({params.literal_list(scope_values, rls=True)})")
        for segment in segment_filters:
            where_parts.append(ontology_filter_sql(segment, lambda col: col, params))
        inner = f"SELECT * FROM {dim_table}"
        if where_parts:
            inner += " WHERE " + " AND ".join(f"({part})" for part in where_parts)
        date_expr = f"{fact_alias}.{metric.time_dimension}"
        join_type = "INNER JOIN" if scope_values is not None else "LEFT JOIN"
        return (
            f"{join_type} ({inner}) AS {alias} ON {fact_alias}.{join_key} = {alias}.customer_id "
            f"AND {date_expr} >= {alias}.eff_start_dt "
            f"AND ({alias}.eff_end_dt IS NULL OR {date_expr} < {alias}.eff_end_dt)"
        )

    def _dim_target(self, scope: _Scope, dim_uri: str) -> str:
        try:
            return scope.catalog.dimension(dim_uri).target_dataset
        except CatalogError:
            return ""

    # ------------------------------------------------------------------
    # 谓词
    # ------------------------------------------------------------------

    def _predicate_fragments(
        self, scope: _Scope, node: PredicateNode | None, *, fact_alias: str, event_alias: str
    ) -> list[str]:
        if node is None:
            return []
        params = scope.params
        if isinstance(node, PredicateAndOr):
            joiner = " AND " if node.node_type == "AND" else " OR "
            inner = [
                frag
                for child in node.children
                for frag in self._predicate_fragments(scope, child, fact_alias=fact_alias, event_alias=event_alias)
            ]
            return [f"({joiner.join(inner)})"] if inner else []
        if isinstance(node, PredicateNot):
            inner = self._predicate_fragments(scope, node.child, fact_alias=fact_alias, event_alias=event_alias)
            return [f"NOT ({' AND '.join(inner)})"] if inner else []
        if isinstance(node, PredicateComparison):
            bound = scope.inp.filter_binding(node.filter_binding_id)  # type: ignore[union-attr]
            column = self._resolve_dim_column(scope, bound.dim_uri)
            return [comparison_sql(column, node.operator, bound.verified_values, params)]
        if isinstance(node, PredicateNotExists):
            event_table = scope.catalog.event_table(node.event_dim_uri)
            correlation = node.correlation_key or "customer_id"
            if correlation not in ALLOWED_CORRELATION_KEYS:
                raise CompileRejected(
                    "ERR_INVALID_CORRELATION_KEY",
                    f"反连接关联键 {correlation!r} 不在白名单 {sorted(ALLOWED_CORRELATION_KEYS)}",
                )
            predicate_sql = self._event_predicate(scope, node.event_predicate, event_alias=event_alias)
            scope.anti_join_columns.add(correlation)
            return [
                f"NOT EXISTS (SELECT 1 FROM {event_table} AS {event_alias} "
                f"WHERE {event_alias}.{correlation} = {fact_alias}.{correlation} AND {predicate_sql})"
            ]
        raise CompileRejected("ERR_UNSUPPORTED_PREDICATE", f"未覆盖谓词类型 {type(node)}")

    def _event_predicate(self, scope: _Scope, node: PredicateNode, *, event_alias: str) -> str:
        if isinstance(node, PredicateAndOr):
            joiner = " AND " if node.node_type == "AND" else " OR "
            children = [self._event_predicate(scope, child, event_alias=event_alias) for child in node.children]
            return f"({joiner.join(children)})"
        if isinstance(node, PredicateNot):
            return f"NOT ({self._event_predicate(scope, node.child, event_alias=event_alias)})"
        if isinstance(node, PredicateComparison):
            bound = scope.inp.filter_binding(node.filter_binding_id)  # type: ignore[union-attr]
            column = scope.catalog.event_column(bound.dim_uri)
            scope.anti_join_event_columns.add(column)
            return comparison_sql(f"{event_alias}.{column}", node.operator, bound.verified_values, scope.params)
        raise CompileRejected("ERR_UNSUPPORTED_EVENT_PREDICATE", "事件谓词仅支持比较/布尔组合")

    def _resolve_dim_column(self, scope: _Scope, dim_uri: str) -> str:
        definition = scope.catalog.dimension(dim_uri)
        if "dim_enterprise_customer_scd2" in definition.target_dataset:
            if definition.physical_expr is None:
                raise CompileRejected("ERR_DIMENSION_WITHOUT_PHYSICAL_EXPR", dim_uri)
            return f"d.{definition.physical_expr}"
        raise CompileRejected("ERR_UNRESOLVED_DIMENSION", f"{dim_uri} 无事实列映射")

    # ------------------------------------------------------------------
    # 加权 DAG（RT-06 / RT-09）
    # ------------------------------------------------------------------

    def _compile_health(
        self,
        scope: _Scope,
        inp: CompileInput,
        plan: MetricQueryPlan | WhatIfSimulationPlan,
        *,
        overrides,
    ) -> tuple[str, tuple[str, ...]]:
        catalog = scope.catalog
        params = scope.params
        dag = catalog.dag
        health_uri = dag.metric_uri
        binding = plan.per_metric_time[0]
        start = date.fromisoformat(binding.start_date)
        end = date.fromisoformat(binding.end_date)
        stat_month = start.strftime("%Y-%m")
        if stat_month != end.strftime("%Y-%m"):
            raise CompileRejected("ERR_DAG_CROSS_MONTH", "加权 DAG 指标仅支持单月粒度")
        readiness = self._health_readiness(scope, health_uri, stat_month)
        scope.metric_readiness[health_uri] = readiness
        if plan.group_by_dim_refs:
            raise CompileRejected(
                "ERR_DAG_GROUPING_UNSUPPORTED",
                "加权 DAG 指标输出粒度为 merchant_id；请按商户列出或在下游聚合",
                guidance={"supported_output_grain": ["merchant_id", "stat_month"]},
            )
        if not readiness.is_ready:
            columns = [
                "CAST(NULL AS VARCHAR) AS merchant_id",
                f"{params.lit(stat_month)} AS stat_month",
                "CAST(NULL AS DECIMAL(24,6)) AS baseline_score",
                "CAST(NULL AS DECIMAL(24,6)) AS sim_score",
                "CAST(NULL AS DECIMAL(24,6)) AS delta",
                "CAST(NULL AS TINYINT) AS crossed",
            ]
            return f"SELECT {', '.join(columns)} WHERE 1 = 0", (health_uri,)
        scope.partition_columns.add("stat_month")

        weights_default = dag.weight_contract.default_weights
        allowed = dag.weight_contract.allowed_weight_codes
        override_map: dict[str, float] = {o.weight_code: o.target_value for o in overrides}
        effective = normalize_weights(
            override_map,
            weights_default,
            allowed_codes=allowed,
            tolerance_epsilon=dag.weight_contract.tolerance_epsilon,
        )

        scope_values = _scope_values(inp.security)
        if scope_values is not None:
            weight_inner = (
                "SELECT * FROM dim.dim_merchant_industry_weight_scd2 WHERE sales_region_code IN "
                f"({params.literal_list(scope_values, rls=True)})"
            )
        else:
            weight_inner = "SELECT * FROM dim.dim_merchant_industry_weight_scd2"
        scope.add_cte(
            "weights_base",
            f"SELECT merchant_id, eff_start_month, eff_end_month, "
            f"industry_lvl1_name, sales_region_code, merchant_tier, "
            f"COALESCE(w_growth, {params.lit(weights_default['w_growth'])}) AS w_growth, "
            f"COALESCE(w_fulfillment, {params.lit(weights_default['w_fulfillment'])}) AS w_fulfillment, "
            f"COALESCE(w_service, {params.lit(weights_default['w_service'])}) AS w_service, "
            f"COALESCE(w_safety, {params.lit(weights_default['w_safety'])}) AS w_safety "
            f"FROM ({weight_inner}) AS w",
        )

        rest_codes = [code for code in allowed if code not in override_map]
        rest_sum = " + ".join(rest_codes)
        remaining = 1.0 - sum(override_map.values())
        eff_exprs: list[str] = []
        for code in allowed:
            if code in override_map:
                eff_exprs.append(f"{params.lit(override_map[code])} AS eff_{code}")
            elif rest_codes:
                expr = (
                    f"CASE WHEN ({rest_sum}) > 0 THEN {code} / ({rest_sum}) * {params.lit(remaining)} "
                    f"ELSE {params.lit(remaining / len(rest_codes))} END"
                )
                eff_exprs.append(f"{expr} AS eff_{code}")
        scope.add_cte(
            "weights",
            f"SELECT merchant_id, eff_start_month, eff_end_month, industry_lvl1_name, "
            f"sales_region_code, merchant_tier, {', '.join(eff_exprs)} FROM weights_base",
        )
        scope.add_cte(
            "skeleton",
            "SELECT merchant_id, stat_month FROM dim.dim_active_merchant_monthly_skeleton "
            f"WHERE stat_month = {params.lit(stat_month)} AND is_active_in_month = 1 AND is_test_merchant = 0",
        )
        scope.add_cte(
            "growth",
            "SELECT merchant_id, stat_month, "
            "COALESCE(repurchase_buyer_cnt * 1.0 / NULLIF(total_buyer_cnt, 0), 0.0) AS repurchase_user_rate, "
            "ROUND(LEAST(100.0, GREATEST(0.0, "
            "(LN(GREATEST(COALESCE(cleaned_net_gmv, 0.0), 1.0)) / LN(1000000.0)) * 60.0 "
            "+ COALESCE(repurchase_buyer_cnt * 1.0 / NULLIF(total_buyer_cnt, 0), 0.0) * 40.0)), 2) "
            "AS norm_growth_subscore "
            f"FROM dws.dws_merchant_trade_summary_m WHERE stat_month = {params.lit(stat_month)}",
        )
        scope.add_cte(
            "fulfill",
            "SELECT merchant_id, stat_month, "
            "CASE WHEN waybill_cnt = 0 THEN NULL "
            "ELSE ROUND(on_time_waybill_cnt * 1.0 / waybill_cnt * 100.0, 2) END "
            "AS norm_fulfillment_subscore "
            f"FROM dws.dws_merchant_fulfillment_m WHERE stat_month = {params.lit(stat_month)}",
        )
        scope.add_cte(
            "service",
            "SELECT merchant_id, stat_month, "
            "CASE WHEN COALESCE(valid_order_cnt, 0) = 0 AND COALESCE(valid_complaint_cnt, 0) > 0 THEN 0.0 "
            "WHEN COALESCE(valid_order_cnt, 0) = 0 AND COALESCE(valid_complaint_cnt, 0) = 0 THEN 100.0 "
            "ELSE ROUND(GREATEST(0.0, 100.0 - (COALESCE(valid_complaint_cnt, 0) * 1000.0 "
            "/ valid_order_cnt) * 15.0), 2) END AS norm_service_subscore "
            f"FROM dws.dws_merchant_service_quality_m WHERE stat_month = {params.lit(stat_month)}",
        )
        scope.add_cte(
            "safety",
            "SELECT merchant_id, stat_month, "
            "ROUND(GREATEST(0.0, 100.0 - COALESCE(MAX(black_neighbor_cnt), 0) * 25.0), 2) "
            "AS norm_graph_safety_subscore "
            f"FROM dws.dws_merchant_graph_risk_features_m WHERE stat_month = {params.lit(stat_month)} "
            "GROUP BY merchant_id, stat_month",
        )

        def score_expr(weights: dict[str, str]) -> str:
            return (
                "ROUND("
                f"COALESCE(g.norm_growth_subscore, 0.0) * {weights['w_growth']} + "
                f"COALESCE(fu.norm_fulfillment_subscore, 80.0) * {weights['w_fulfillment']} + "
                f"COALESCE(s.norm_service_subscore, 100.0) * {weights['w_service']} + "
                f"COALESCE(sf.norm_graph_safety_subscore, 100.0) * {weights['w_safety']}, 2)"
            )

        baseline_weights = {code: params.lit(value) for code, value in weights_default.items()}
        sim_weights = {code: f"w.eff_{code}" for code in allowed}
        baseline_expr = score_expr(baseline_weights)
        sim_expr = score_expr(sim_weights)

        counterfactual = getattr(plan, "counterfactual_spec", None)
        crossed_expr = "0"
        if counterfactual is not None and counterfactual.mode == "THRESHOLD_CROSSING":
            threshold = params.lit(counterfactual.threshold_value)
            if counterfactual.crossing_direction == "DROP_BELOW":
                crossed_expr = (
                    f"CASE WHEN ({baseline_expr}) >= {threshold} AND ({sim_expr}) < {threshold} "
                    "THEN 1 ELSE 0 END"
                )
            else:
                crossed_expr = (
                    f"CASE WHEN ({baseline_expr}) <= {threshold} AND ({sim_expr}) > {threshold} "
                    "THEN 1 ELSE 0 END"
                )

        filter_parts = self._health_filter_fragments(scope, inp, plan)
        score_for_having = sim_expr if isinstance(plan, WhatIfSimulationPlan) else baseline_expr
        operator_sql = {
            "GT": ">", "GTE": ">=", "LT": "<", "LTE": "<=", "EQ": "=", "NEQ": "<>",
        }
        for having in plan.having_predicates:
            threshold = params.lit(having.threshold_value)
            filter_parts.append(
                f"({score_for_having}) {operator_sql[having.operator]} {threshold}"
            )
        where_clause = (
            " WHERE " + " AND ".join(f"({part})" for part in filter_parts) if filter_parts else ""
        )

        join_type = "INNER JOIN" if scope_values is not None else "LEFT JOIN"
        limit = plan.sort_limit.limit if plan.sort_limit else 1000
        sql = (
            "SELECT sk.merchant_id AS merchant_id, sk.stat_month AS stat_month, "
            f"{baseline_expr} AS baseline_score, {sim_expr} AS sim_score, "
            f"ROUND(({sim_expr}) - ({baseline_expr}), 2) AS delta, {crossed_expr} AS crossed "
            "FROM skeleton AS sk "
            f"{join_type} weights AS w ON sk.merchant_id = w.merchant_id "
            "AND sk.stat_month >= w.eff_start_month "
            "AND (w.eff_end_month IS NULL OR sk.stat_month < w.eff_end_month) "
            "LEFT JOIN growth AS g ON sk.merchant_id = g.merchant_id AND sk.stat_month = g.stat_month "
            "LEFT JOIN fulfill AS fu ON sk.merchant_id = fu.merchant_id AND sk.stat_month = fu.stat_month "
            "LEFT JOIN service AS s ON sk.merchant_id = s.merchant_id AND sk.stat_month = s.stat_month "
            "LEFT JOIN safety AS sf ON sk.merchant_id = sf.merchant_id AND sk.stat_month = sf.stat_month "
            f"{where_clause} "
            f"ORDER BY crossed DESC, sk.merchant_id LIMIT {params.lit(limit)}"
        )
        scope.effective_weights = effective
        scope.mandatory_columns.update({"stat_month", "is_active_in_month", "is_test_merchant"})
        return self._with_ctes(scope, sql), (health_uri,)

    def _health_readiness(self, scope: _Scope, health_uri: str, stat_month: str) -> MetricReadiness:
        states = (
            scope.readiness.states("dim_active_merchant_monthly_skeleton")
            if scope.readiness is not None
            else {}
        )
        state = states.get(stat_month)
        if state is None:
            # 空快照（上游水位读取失败）同样视为未就绪：宁可 ABSTAIN，绝不静默返回空集
            return MetricReadiness(
                metric_uri=health_uri,
                status="DATA_NOT_READY",
                value_policy="ABSTAIN_NULL",
                partition_keys=(stat_month,),
                reason_code="PARTITION_UNREGISTERED",
            )
        if state is not None and (state.lock_status == "OPEN" or state.dqc_status != "PASSED"):
            return MetricReadiness(
                metric_uri=health_uri,
                status="DATA_NOT_READY",
                value_policy="ABSTAIN_NULL",
                partition_keys=(stat_month,),
                watermark=state.watermark,
                dqc_status=state.dqc_status,
                lock_status=state.lock_status,
                reason_code="PARTITION_NOT_READY",
            )
        return MetricReadiness(
            metric_uri=health_uri,
            status="READY",
            value_policy="RETURN_VALUE",
            partition_keys=(stat_month,),
            watermark=state.watermark if state and state.watermark else "UNREGISTERED",
            dqc_status=state.dqc_status if state else None,
            lock_status=state.lock_status if state else None,
        )

    def _health_filter_fragments(self, scope: _Scope, inp: CompileInput, plan) -> list[str]:
        fragments: list[str] = []
        params = scope.params
        for ref in plan.segment_refs:
            dim_uri = inp.segment_uri(ref)
            if dim_uri == "dim://sales/core_customer":
                # v1 本地健康度 DAG 的权威骨架是商户粒度；销售部“核心客户”在此映射为 KA 商户
                # （dim_merchant_industry_weight_scd2.merchant_tier='KA'），不静默忽略。
                fragments.append(f"w.merchant_tier = {params.lit('KA')}")
            else:
                raise CompileRejected(
                    "ERR_DAG_SEGMENT_UNSUPPORTED",
                    f"加权 DAG 指标不支持客群 {dim_uri}",
                    guidance={"supported_segments": ["dim://sales/core_customer"]},
                )
        if plan.where_predicates is not None:
            fragments.extend(self._health_predicate_fragments(scope, plan.where_predicates))
        return fragments

    def _health_predicate_fragments(self, scope: _Scope, node: PredicateNode) -> list[str]:
        params = scope.params
        if isinstance(node, PredicateAndOr):
            joiner = " AND " if node.node_type == "AND" else " OR "
            inner = [
                fragment
                for child in node.children
                for fragment in self._health_predicate_fragments(scope, child)
            ]
            return [f"({joiner.join(inner)})"] if inner else []
        if isinstance(node, PredicateNot):
            inner = self._health_predicate_fragments(scope, node.child)
            return [f"NOT ({' AND '.join(inner)})"] if inner else []
        if isinstance(node, PredicateComparison):
            bound = scope.inp.filter_binding(node.filter_binding_id)  # type: ignore[union-attr]
            if bound.dim_uri == "dim://sales/sales_region":
                return [comparison_sql("w.sales_region_code", node.operator, bound.verified_values, params)]
            if bound.dim_uri == "dim://sales/industry_lvl1":
                translated = _industry_names(scope, bound.verified_values)
                return [comparison_sql("w.industry_lvl1_name", node.operator, translated, params)]
            raise CompileRejected(
                "ERR_DAG_FILTER_UNSUPPORTED",
                f"加权 DAG 指标不支持维度过滤 {bound.dim_uri}",
                guidance={"supported_filters": ["dim://sales/sales_region", "dim://sales/industry_lvl1"]},
            )
        raise CompileRejected(
            "ERR_DAG_FILTER_UNSUPPORTED",
            "加权 DAG 指标不支持反连接/事件类过滤",
        )

    # ------------------------------------------------------------------
    # WHAT-IF
    # ------------------------------------------------------------------

    def _compile_what_if(
        self, scope: _Scope, inp: CompileInput, plan: WhatIfSimulationPlan
    ) -> tuple[str, tuple[str, ...]]:
        if not self.catalog.is_dag_metric(plan.target_metric_uri):
            raise CompileRejected(
                "ERR_WEIGHT_OVERRIDE_UNSUPPORTED_METRIC",
                "v1 权重模拟仅支持已注册的加权 DAG 指标",
                guidance={"supported_metric_uri": self.catalog.health_metric_uri},
            )
        return self._compile_health(scope, inp, plan, overrides=plan.weight_overrides)

    # ------------------------------------------------------------------
    # 对账桥（RT-11②）
    # ------------------------------------------------------------------

    def _compile_bridge(
        self, scope: _Scope, inp: CompileInput, plan: ReconciliationBridgePlan
    ) -> tuple[str, tuple[str, ...]]:
        catalog = scope.catalog
        bridge = catalog.bridge(plan.bridge_uri)
        if plan.where_predicates is not None:
            raise CompileRejected(
                "ERR_BRIDGE_FILTERS_UNSUPPORTED",
                "对账桥的附加维度过滤尚未支持，已拒绝编译以避免静默忽略过滤条件",
                guidance={"supported": "对账桥仅支持同账期全量对账"},
            )
        component_uris = [item["uri"] for item in bridge.diff_component_uris]
        ordered_uris = [bridge.left_metric, *component_uris, bridge.right_metric]
        for index, uri in enumerate(ordered_uris):
            self._bridge_value_cte(scope, inp, plan, uri, cte_name=f"m{index}")

        lhs_terms = ["CAST(m0.value AS DECIMAL(24,6))"]
        for idx, item in enumerate(bridge.diff_component_uris, start=1):
            sign = "+" if int(item.get("sign", -1)) > 0 else "-"
            lhs_terms.append(f"{sign} CAST(m{idx}.value AS DECIMAL(24,6))")
        lhs_sql = " ".join(lhs_terms)
        right_index = len(component_uris) + 1
        right_sql = f"CAST(m{right_index}.value AS DECIMAL(24,6))"
        residual_sql = f"CASE WHEN m{right_index}.value IS NULL THEN NULL ELSE ({lhs_sql}) - {right_sql} END"
        ratio_sql = (
            f"CASE WHEN m{right_index}.value IS NULL OR m{right_index}.value = 0 THEN NULL "
            f"ELSE ABS(({lhs_sql}) - {right_sql}) / ABS({right_sql}) END"
        )
        not_ready = any(not r.is_ready for r in scope.metric_readiness.values())
        certification = "PARTIAL_NOT_READY" if not_ready else "CERTIFIED"
        select_cols = [
            "CAST(m0.value AS DECIMAL(24,6)) AS sales_net_revenue",
            f"{right_sql} AS finance_net_revenue",
            f"CAST(({lhs_sql}) AS DECIMAL(24,6)) AS reconciled_lhs",
            f"{residual_sql} AS residual",
            f"{ratio_sql} AS residual_ratio",
            f"'{certification}' AS certification_level",
        ]
        from_clause = "m0"
        for idx in range(1, right_index + 1):
            from_clause += f" CROSS JOIN m{idx}"
        sql = f"SELECT {', '.join(select_cols)} FROM {from_clause}"
        return self._with_ctes(scope, sql), (bridge.left_metric, bridge.right_metric)

    def _bridge_value_cte(
        self, scope: _Scope, inp: CompileInput, plan: ReconciliationBridgePlan, metric_uri: str, *, cte_name: str
    ) -> None:
        metric = scope.catalog.metric(metric_uri)
        time = self._time_for_uri(metric_uri, plan.per_metric_time)
        start = date.fromisoformat(time.start_date)
        end = date.fromisoformat(time.end_date)
        readiness = check_metric_readiness(metric, start=start, end=end, snapshot=scope.readiness)
        scope.metric_readiness[metric_uri] = readiness
        if not readiness.is_ready:
            scope.add_cte(cte_name, "SELECT CAST(NULL AS DECIMAL(24,6)) AS value")
            return
        table = scope.catalog.physical_table(metric_uri)
        scope_values = _scope_values(inp.security)
        rls_binding = scope.catalog.rls_binding(table)
        if scope_values is not None and rls_binding.kind == "NONE":
            raise GateFailure("ERR_RLS_UNSUPPORTED_DATASET", table)
        from_sql, alias = self._fact_source(
            scope, table, rls_binding, scope_values, period_month=start.strftime("%Y-%m")
        )
        partition = derive_partition_plan(metric.partition_derivation_rule, start, end)
        where_parts = [
            partition.predicate_sql(scope.params),
            _time_predicate(metric.time_dimension, start, end, scope.params),
            ontology_filter_sql(metric.mandatory_filters_json, lambda col: f"{alias}.{col}", scope.params),
        ]
        scope.mandatory_columns.update(_filter_columns(metric.mandatory_filters_json))
        scope.partition_columns.add(partition.column)
        sql = (
            f"SELECT {metric.measure_expression} AS value FROM {from_sql} AS {alias} WHERE "
            + " AND ".join(f"({part})" for part in where_parts)
        )
        scope.add_cte(cte_name, sql)

    # ------------------------------------------------------------------
    # 复合任务
    # ------------------------------------------------------------------

    def _compile_composite(
        self, scope: _Scope, inp: CompileInput
    ) -> tuple[str, tuple[str, ...]]:
        plan = inp.plan
        assert isinstance(plan, CompositeSubtaskPlan)
        parts: list[str] = []
        metric_uris: list[str] = []
        for index, sub_plan in enumerate(plan.sub_plans):
            sub_scope = _Scope(
                params=ParamBag(prefix=f"sub{index}_"),
                readiness=self.readiness,
                catalog=self.catalog,
                inp=inp,
            )
            body, uris = self._compile_sub_plan_body(sub_scope, inp, sub_plan)
            self._verify_gate2(sub_scope, body, "doris")
            scope.params.params.update(sub_scope.params.params)
            scope.metric_readiness.update(sub_scope.metric_readiness)
            scope.degradations.extend(sub_scope.degradations)
            scope.pruning.extend(sub_scope.pruning)
            scope.mandatory_columns |= sub_scope.mandatory_columns
            scope.partition_columns |= sub_scope.partition_columns
            scope.anti_join_columns |= sub_scope.anti_join_columns
            metric_uris.extend(uris)
            parts.append(f"SELECT *, 'subtask_{index}' AS subtask_id FROM ({body}) AS q{index}")
        sql = " UNION ALL ".join(parts) if parts else "SELECT 1 WHERE 1 = 0"
        return sql, tuple(dict.fromkeys(metric_uris))

    def _compile_sub_plan_body(
        self, scope: _Scope, inp: CompileInput, sub_plan: SubPlan
    ) -> tuple[str, tuple[str, ...]]:
        if isinstance(sub_plan, MetricQueryPlan):
            uris = tuple(inp.metric_uri(ref) for ref in sub_plan.metric_candidate_refs)
            if any(self.catalog.is_dag_metric(uri) for uri in uris):
                return self._compile_health(scope, inp, sub_plan, overrides=())
            bindings = self._bind_metrics(scope, inp, list(uris), sub_plan.per_metric_time)
            domain_id = bindings[0].metric.domain_id
            try:
                dims = [
                    self.catalog.dimension(inp.dim_uri(ref), domain_id=domain_id)
                    for ref in sub_plan.group_by_dim_refs
                ]
            except CatalogError as exc:
                raise CompileRejected("ERR_DIMENSION_DOMAIN_MISMATCH", str(exc)) from exc
            sql, _ = self._assemble_metric_select(
                scope,
                bindings,
                dims=dims,
                predicates=sub_plan.where_predicates,
                segment_filters=self._segment_filters(inp, sub_plan.segment_refs, domain_id=domain_id),
                scope_values=_scope_values(inp.security),
                security=inp.security,
                sort_limit=sub_plan.sort_limit,
                dim_codes={
                    ref: dim.dim_code
                    for ref, dim in zip(sub_plan.group_by_dim_refs, dims, strict=False)
                },
            )
            return sql, uris
        raise CompileRejected("ERR_COMPOSITE_SUBPLAN_UNSUPPORTED", "复合任务仅支持指标查询子计划")

    # ------------------------------------------------------------------
    # 绑定 / 工具
    # ------------------------------------------------------------------

    def _bind_metrics(
        self,
        scope: _Scope,
        inp: CompileInput,
        metric_uris: list[str],
        per_metric_time: tuple[PerMetricTimeBinding, ...],
    ) -> list[_MetricBinding]:
        time_map = {binding.metric_uri: binding for binding in per_metric_time}
        bindings: list[_MetricBinding] = []
        for index, uri in enumerate(metric_uris):
            metric = scope.catalog.metric(uri)
            time = time_map.get(uri)
            if time is None and len(per_metric_time) == 1:
                time = per_metric_time[0]
            if time is None:
                raise GateFailure("ERR_MISSING_PER_METRIC_TIME", uri)
            start = date.fromisoformat(time.start_date)
            end = date.fromisoformat(time.end_date)
            readiness = check_metric_readiness(metric, start=start, end=end, snapshot=scope.readiness)
            scope.metric_readiness[uri] = readiness
            bindings.append(_MetricBinding(index, metric, time, start, end, readiness))
        return bindings

    def _time_for_uri(self, metric_uri: str, per_metric_time) -> PerMetricTimeBinding:
        for time in per_metric_time:
            if time.metric_uri == metric_uri:
                return time
        if per_metric_time:
            return per_metric_time[0]
        raise GateFailure("ERR_MISSING_PER_METRIC_TIME", metric_uri)

    def _segment_filters(self, inp: CompileInput, segment_refs, *, domain_id: str) -> list[dict]:
        filters: list[dict] = []
        for ref in segment_refs:
            dim_uri = inp.segment_uri(ref)
            try:
                definition = self.catalog.dimension(dim_uri, domain_id=domain_id)
            except CatalogError:
                continue
            if "dim_enterprise_customer_scd2" in definition.target_dataset and definition.filter_expression_json:
                filters.append(definition.filter_expression_json)
        return filters

    def _verify_gate2(self, scope: _Scope, sql: str, dialect: str) -> None:
        expectations = Gate2Expectations(
            rls_placeholder_names=tuple(name for name in scope.params.params if "rls" in name),
            mandatory_filter_columns=tuple(sorted(scope.mandatory_columns)),
            partition_columns=tuple(sorted(scope.partition_columns)),
            nullable_columns=scope.catalog.nullable_columns,
            anti_join_columns=tuple(sorted(scope.anti_join_columns)),
            anti_join_event_columns=tuple(sorted(scope.anti_join_event_columns)),
            semi_additive_columns=tuple(sorted(scope.semi_additive_columns)),
        )
        report = verify_compiled_sql(sql, dialect=dialect, expectations=expectations)
        if not report.ok:
            first = report.violations[0]
            raise CompileRejected("ERR_GATE2_STATIC_VERIFICATION", f"{first.code}: {first.message}")

    def _with_ctes(self, scope: _Scope, sql: str) -> str:
        if not scope.ctes:
            return sql
        cte_sql = ", ".join(f"{name} AS ({body})" for name, body in scope.ctes)
        return f"WITH {cte_sql} {sql}"

    def _assert_supported_features(self, inp: CompileInput) -> None:
        """DSL 中出现但编译器未实现的字段必须硬失败，禁止静默忽略。"""

        for plan in _iter_leaf_plans(inp.plan):
            if isinstance(plan, MetricQueryPlan):
                if plan.sort_limit is not None and not all(
                    "dim_binding_id" in order for order in plan.sort_limit.order_by
                ):
                    raise CompileRejected(
                        "ERR_UNSUPPORTED_PLAN_FEATURE",
                        "普通指标计划只支持按分组维度排序；按指标值排序尚未实现",
                    )
                if plan.having_predicates:
                    metric_uris = [inp.metric_uri(ref) for ref in plan.metric_candidate_refs]
                    if any(not self.catalog.is_dag_metric(uri) for uri in metric_uris):
                        raise CompileRejected(
                            "ERR_UNSUPPORTED_PLAN_FEATURE",
                            "非加权 DAG 指标的 HAVING 尚未实现，禁止静默丢弃",
                        )

    def _interpretation(self, inp: CompileInput) -> InterpretationContract:
        metrics: list[str] = []
        time_windows: list[TimeWindowInterpretation] = []
        filters: list[FilterInterpretation] = []
        group_by: list[str] = []
        segments: list[str] = []
        having: list[HavingInterpretation] = []
        order_limit: OrderLimitInterpretation | None = None
        weights: dict[str, float] = {}
        defaulted = {anchor.anchor_id: anchor.is_default_applied for anchor in inp.anchors}

        for plan in _iter_leaf_plans(inp.plan):
            if isinstance(plan, MetricQueryPlan):
                metrics.extend(plan.locked_metrics)
                for time in plan.per_metric_time:
                    time_windows.append(
                        TimeWindowInterpretation(
                            anchor_id=time.time_anchor_id,
                            metric_uri=time.metric_uri,
                            start_date=time.start_date,
                            end_date=time.end_date,
                            grain=time.grain,
                            comparison=time.comparison_offset,
                            calendar_type=time.calendar_type,
                            defaulted=defaulted.get(time.time_anchor_id, False),
                        )
                    )
                for ref in plan.group_by_dim_refs:
                    group_by.append(inp.dim_uri(ref))
                for ref in plan.segment_refs:
                    segments.append(inp.segment_uri(ref))
                filters.extend(_filter_interpretations(inp, plan.where_predicates))
                having.extend(
                    HavingInterpretation(
                        metric_uri=item.metric_uri,
                        operator=item.operator,
                        threshold_value=item.threshold_value,
                    )
                    for item in plan.having_predicates
                )
                order_limit = _order_limit(plan.sort_limit) or order_limit
            elif isinstance(plan, WhatIfSimulationPlan):
                metrics.append(plan.target_metric_uri)
                for time in plan.per_metric_time:
                    time_windows.append(
                        TimeWindowInterpretation(
                            anchor_id=time.time_anchor_id,
                            metric_uri=time.metric_uri,
                            start_date=time.start_date,
                            end_date=time.end_date,
                            grain=time.grain,
                            comparison=time.comparison_offset,
                            calendar_type=time.calendar_type,
                            defaulted=defaulted.get(time.time_anchor_id, False),
                        )
                    )
                for ref in plan.group_by_dim_refs:
                    group_by.append(inp.dim_uri(ref))
                for ref in plan.segment_refs:
                    segments.append(inp.segment_uri(ref))
                filters.extend(_filter_interpretations(inp, plan.where_predicates))
                having.extend(
                    HavingInterpretation(
                        metric_uri=item.metric_uri,
                        operator=item.operator,
                        threshold_value=item.threshold_value,
                    )
                    for item in plan.having_predicates
                )
                order_limit = _order_limit(plan.sort_limit) or order_limit
                weights = {override.weight_code: override.target_value for override in plan.weight_overrides}
            elif isinstance(plan, ReconciliationBridgePlan):
                metrics.extend((plan.left_metric_uri, plan.right_metric_uri))
                for time in plan.per_metric_time:
                    time_windows.append(
                        TimeWindowInterpretation(
                            anchor_id=time.time_anchor_id,
                            metric_uri=time.metric_uri,
                            start_date=time.start_date,
                            end_date=time.end_date,
                            grain=time.grain,
                            comparison=time.comparison_offset,
                            calendar_type=time.calendar_type,
                            defaulted=defaulted.get(time.time_anchor_id, False),
                        )
                    )
                filters.extend(_filter_interpretations(inp, plan.where_predicates))

        return InterpretationContract(
            metrics=tuple(dict.fromkeys(metrics)),
            time_windows=tuple(time_windows),
            filters=tuple(filters),
            group_by=tuple(dict.fromkeys(group_by)),
            segments=tuple(dict.fromkeys(segments)),
            having=tuple(having),
            order_limit=order_limit,
            weights=weights,
            rls_scope_hash=inp.security.rls_scope_hash,
        )

    def _engine_id(self, metric_uris: tuple[str, ...]) -> str:
        for uri in metric_uris:
            if self.catalog.is_dag_metric(uri):
                return "doris_local_01"
            return self.catalog.metric(uri).engine_id
        return "doris_local_01"


# --------------------------------------------------------------------------
# 纯函数工具
# --------------------------------------------------------------------------


def _iter_leaf_plans(plan):
    if isinstance(plan, CompositeSubtaskPlan):
        return list(plan.sub_plans)
    return [plan]


def _predicate_refs(node) -> list[str]:
    if node is None:
        return []
    refs: list[str] = []
    for child in getattr(node, "children", ()) or ():
        refs.extend(_predicate_refs(child))
    if getattr(node, "child", None) is not None:
        refs.extend(_predicate_refs(node.child))
    if getattr(node, "event_predicate", None) is not None:
        refs.extend(_predicate_refs(node.event_predicate))
    if hasattr(node, "filter_binding_id"):
        refs.append(node.filter_binding_id)
    return refs


def _as_tuple(value) -> tuple:
    if value is None:
        return ()
    if isinstance(value, (tuple, list)):
        return tuple(value)
    return (value,)


def _filter_interpretations(inp: CompileInput, predicates) -> list[FilterInterpretation]:
    filters: list[FilterInterpretation] = []
    for ref in _predicate_refs(predicates):
        bound = inp.filter_binding(ref)
        filters.append(
            FilterInterpretation(
                filter_binding_id=ref,
                dim_uri=bound.dim_uri,
                operator=bound.operator,
                values=_as_tuple(bound.verified_values),
            )
        )
    return filters


def _order_limit(sort_limit) -> OrderLimitInterpretation | None:
    if sort_limit is None or not sort_limit.order_by:
        return None
    first = sort_limit.order_by[0]
    target = next(
        (
            str(first[key])
            for key in ("metric_candidate_ref", "field", "dim_binding_id")
            if key in first
        ),
        "unknown",
    )
    return OrderLimitInterpretation(
        target=target,
        direction=str(first.get("direction", "ASC")),
        limit=sort_limit.limit,
    )


def _scope_values(security: UserSecurityContext) -> tuple[str, ...] | None:
    scope: RlsOrgScope = security.rls_org_scope
    if scope.scope_mode == "ALL":
        return None
    if not scope.region_codes:
        raise GateFailure("ERR_RLS_UNSUPPORTED_SCOPE", "v1 仅支持按 region_codes 的 SCOPED 作用域")
    return tuple(scope.region_codes)


def _time_predicate(column: str, start: date, end: date, params: ParamBag) -> str:
    if column.endswith("_month"):
        start_value, end_value = start.strftime("%Y-%m"), end.strftime("%Y-%m")
    else:
        start_value, end_value = start.isoformat(), end.isoformat()
    if start_value == end_value:
        return f"{column} = {params.lit(start_value)}"
    return f"{column} BETWEEN {params.lit(start_value)} AND {params.lit(end_value)}"


def _shift_period(start: date, end: date, offset: str) -> tuple[date, date]:
    if offset == "YOY":
        try:
            return start.replace(year=start.year - 1), end.replace(year=end.year - 1)
        except ValueError:
            return start.replace(year=start.year - 1, day=28), end.replace(year=end.year - 1, day=28)
    if offset == "MOM":
        return _add_months(start, -1), _add_months(end, -1, keep_month_end=True)
    if offset == "WOW":
        return start - timedelta(days=7), end - timedelta(days=7)
    if offset == "DOD":
        return start - timedelta(days=1), end - timedelta(days=1)
    return start, end


def _add_months(value: date, months: int, *, keep_month_end: bool = False) -> date:
    """月份平移；``keep_month_end`` 时把“月末”映射到目标月月末。

    MOM 环比必须用完整前期区间：11 月（30 天）回退到 10 月应是 10-31，
    而不是 ``min(day, 28)`` 得到的 10-28（会漏算 29–31 日的数据）。
    """
    total = value.year * 12 + (value.month - 1) + months
    year, month = divmod(total, 12)
    year, month = year, month + 1
    target_last = (date(year + (month // 12), month % 12 + 1, 1) - timedelta(days=1)).day
    source_last = (date(value.year + (value.month // 12), value.month % 12 + 1, 1) - timedelta(days=1)).day
    day = target_last if keep_month_end and value.day == source_last else min(value.day, target_last)
    return date(year, month, day)


def _filter_columns(node: dict) -> set[str]:
    if not isinstance(node, dict):
        return set()
    if node.get("node_type") == "COMPARISON":
        return {str(node["col"])}
    columns: set[str] = set()
    for child in node.get("children", []):
        columns |= _filter_columns(child)
    if "child" in node:
        columns |= _filter_columns(node["child"])
    return columns


def _predicate_dim_uris(node: PredicateNode | None) -> list[str]:
    if node is None:
        return []
    if isinstance(node, PredicateAndOr):
        return [uri for child in node.children for uri in _predicate_dim_uris(child)]
    if isinstance(node, PredicateNot):
        return _predicate_dim_uris(node.child)
    if isinstance(node, PredicateComparison):
        return [node.dim_uri]
    return []


def _industry_names(scope: _Scope, values) -> object:
    mapping = {
        entry.value: entry.cn_name
        for entry in scope.catalog.ontology.value_dictionary
        if entry.field == "industry_lvl1_code"
    }
    if isinstance(values, (list, tuple)):
        return tuple(mapping.get(str(value), value) for value in values)
    return mapping.get(str(values), values)


def _privacy_min_k(metric: MetricDefinition) -> int | None:
    if metric.privacy_class not in ("L2", "L3", "L4"):
        return None
    from services.core.config import guardrails

    privacy = guardrails().privacy_and_authz
    return (
        privacy.high_sensitivity_min_k_anonymity
        if metric.privacy_class in ("L3", "L4")
        else privacy.default_min_k_anonymity
    )


def _privacy_filter_sql(scope: _Scope, binding: _MetricBinding) -> str:
    min_k = _privacy_min_k(binding.metric)
    if min_k is None:
        return ""
    return f" WHERE _entity_count >= {scope.params.lit(min_k)}"


def _measure_columns(expression: str) -> list[str]:
    import sqlglot

    try:
        parsed = sqlglot.parse_one(expression, read="doris")
    except Exception:  # pragma: no cover
        return []
    return [column.name for column in parsed.find_all(sqlglot.exp.Column)]


__all__ = ["CompileRejected", "SemanticCompiler"]
