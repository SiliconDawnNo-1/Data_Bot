"""语义目录（编译器的只读知识面）。

真源与优先级：
1. Git YAML（``schemas/ontology/*.yaml`` + ``schemas/metrics/*.yaml``）—— 语义 SSOT；
2. 本模块只补充 **本地物理定位与 RLS 列映射**（CambriX 物理表布局，属于部署事实而非业务口径），
   不复制任何阈值、公式或枚举值；
3. ``spec_hash`` 与 M1 种子写入 ``meta.metric_definition.spec_hash`` 的算法严格一致
   （``sha256(canonical_json(model_dump(mode="json")))``），保证编译期与运行账本可对账。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from contracts.ontology_and_dag import (
    DagSpec,
    DimensionDefinition,
    MetricDefinition,
    OntologyDocument,
    metric_dag,
    ontology,
)
from contracts.security import canonical_json

_HEALTH_METRIC_URI = "metric://sales/merchant_comprehensive_health_score@v3"

_PHYSICAL_TABLE_RE = re.compile(r"/([a-z]+)/([a-z0-9_]+)$")


def resolve_physical_table(dataset_uri: str) -> str:
    """``gravitino://.../<db>/<table>`` → ``<db>.<table>``（本地 Doris 三库同构）。"""
    match = _PHYSICAL_TABLE_RE.search(dataset_uri)
    if not match:
        raise ValueError(f"无法从 dataset_uri 解析物理表: {dataset_uri}")
    db, table = match.groups()
    if db not in ("dim", "dwd", "dws", "ads"):
        raise ValueError(f"非法物理库前缀: {dataset_uri}")
    return f"{db}.{table}"


def table_basename(dataset_uri: str) -> str:
    return resolve_physical_table(dataset_uri).split(".", 1)[1]


@dataclass(frozen=True)
class RlsBinding:
    """事实表 → RLS 注入方式（本地物理事实，非业务阈值）。"""

    kind: Literal["DIRECT", "VIA_CUSTOMER_SCD2", "VIA_MERCHANT_WEIGHT", "NONE"]
    column: str | None = None

    @property
    def target_scoped(self) -> bool:
        return self.kind == "NONE"


#: 本地 CambriX 物理表的 RLS 注入路径（scoped 用户遇到 NONE 必须 FAIL_CLOSED）
RLS_BINDINGS: dict[str, RlsBinding] = {
    "dim_enterprise_customer_scd2": RlsBinding("DIRECT", "region_code"),
    "dim_merchant_industry_weight_scd2": RlsBinding("DIRECT", "sales_region_code"),
    "dws_merchant_margin_m": RlsBinding("DIRECT", "region_code"),
    "dws_sales_contract_daily": RlsBinding("VIA_CUSTOMER_SCD2", "customer_id"),
    "dwd_contract_payment_di": RlsBinding("VIA_CUSTOMER_SCD2", "customer_id"),
    "dwd_trade_order_detail_di": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dwd_cs_complaint_ticket_di": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dim_active_merchant_monthly_skeleton": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dws_merchant_trade_summary_m": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dws_merchant_fulfillment_m": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dws_merchant_service_quality_m": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    "dws_merchant_graph_risk_features_m": RlsBinding("VIA_MERCHANT_WEIGHT", "merchant_id"),
    # 以下数据集在 v1 没有可用的机构维度：仅 ALL 权限用户可查询（scoped 必须 Gate 1 拒绝）
    "dws_ad_billing_consume_d": RlsBinding("NONE"),
    "dws_sku_inventory_d": RlsBinding("NONE"),
    "ads_fin_recognized_revenue_m": RlsBinding("NONE"),
    "ads_fin_revenue_bridge_m": RlsBinding("NONE"),
}

#: 事实表 → 客户主数据关联键（仅这些表可做 SCD2 客户维度 join）
CUSTOMER_JOIN_KEYS: dict[str, str] = {
    "dws_sales_contract_daily": "customer_id",
    "dwd_contract_payment_di": "customer_id",
}

#: 反连接允许的关联键白名单（标识符绝不接受任意输入）
ALLOWED_CORRELATION_KEYS: frozenset[str] = frozenset({"customer_id", "merchant_id", "advertiser_id"})

#: 可空事实列：Gate 2 强制任何出现都必须被 COALESCE 包裹（RT-07 / TRAP-08）
NULLABLE_COLUMNS: frozenset[str] = frozenset(
    {
        "refund_amount",
        "commercial_discount_amt",
        "canceled_refund_amt",
        "agency_rebate_amt",
        "traffic_channel_share_amt",
        "cash_consume_amt",
        "credit_consume_amt",
        "recognized_gross_rev",
        "output_vat_tax",
        "bad_debt_provision_amt",
        "new_unperformed_deferred_amt",
        "prior_deferred_released_amt",
        "sales_channel_rebate_amt",
        "stock_units",
    }
)

#: 半可加指标物理列 → 必须末日期末快照（RT-10③）
SEMI_ADDITIVE_COLUMNS: dict[str, str] = {"dws_sku_inventory_d": "stock_units"}

#: 事件维度 → 反连接物理表（RT-10②；本地 v1 编译期契约，不要求数据已灌入）
EVENT_TABLES: dict[str, str] = {
    "dim://sales/anniversary_coupon_redemption": "dwd.dwd_coupon_redemption_di",
    "dim://sales/coupon_redemption": "dwd.dwd_coupon_redemption_di",
}

#: 事件表列定位（dim_uri 不在本体维度表内时使用）
EVENT_COLUMNS: dict[str, str] = {
    "dim://sales/coupon_type": "coupon_type",
    "dim://sales/coupon_id": "coupon_id",
    "dim://sales/customer_id": "customer_id",
}


class CatalogError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class SemanticCatalog:
    """不可变语义目录：指标 / 维度 / 对账桥 / DAG / 物理定位 / RLS 列映射。"""

    def __init__(
        self,
        *,
        ontology_doc: OntologyDocument | None = None,
        dag: DagSpec | None = None,
        rls_bindings: dict[str, RlsBinding] | None = None,
        nullable_columns: frozenset[str] | None = None,
        semi_additive_columns: dict[str, str] | None = None,
        event_tables: dict[str, str] | None = None,
        event_columns: dict[str, str] | None = None,
    ) -> None:
        self.ontology = ontology_doc or ontology()
        self.dag = dag or metric_dag()
        self._metrics = {m.metric_uri: m for m in self.ontology.metrics}
        self._dims = {(d.domain_id, d.dim_uri): d for d in self.ontology.dimensions_and_segments}
        self._dims_by_uri: dict[str, list[DimensionDefinition]] = {}
        for dim in self.ontology.dimensions_and_segments:
            self._dims_by_uri.setdefault(dim.dim_uri, []).append(dim)
        self._bridges = {b.bridge_id: b for b in self.ontology.reconciliation_bridges}
        self.rls_bindings = dict(rls_bindings or RLS_BINDINGS)
        self.nullable_columns = nullable_columns if nullable_columns is not None else NULLABLE_COLUMNS
        self.semi_additive_columns = (
            semi_additive_columns if semi_additive_columns is not None else SEMI_ADDITIVE_COLUMNS
        )
        self.event_tables = dict(event_tables or EVENT_TABLES)
        self.event_columns = dict(event_columns or EVENT_COLUMNS)
        self._spec_hashes = {uri: _spec_hash(m) for uri, m in self._metrics.items()}
        self._spec_hashes[self.health_metric_uri] = _spec_hash(self.dag)

    # ---------------- 指标 ----------------

    @property
    def health_metric_uri(self) -> str:
        return self.dag.metric_uri or _HEALTH_METRIC_URI

    def metric(self, metric_uri: str) -> MetricDefinition:
        try:
            return self._metrics[metric_uri]
        except KeyError as exc:
            raise CatalogError("ERR_UNKNOWN_METRIC", f"未注册指标 {metric_uri}") from exc

    def is_dag_metric(self, metric_uri: str) -> bool:
        return metric_uri == self.health_metric_uri

    def is_certified(self, metric_uri: str) -> bool:
        """指标是否已进入认证语义层（供 [P2] 编译剧本前 fail-fast 核验）。"""

        return metric_uri in self._spec_hashes

    def metric_uris(self) -> tuple[str, ...]:
        return tuple(self._metrics) + (self.health_metric_uri,)

    def metric_spec_hash(self, metric_uri: str) -> str:
        try:
            return self._spec_hashes[metric_uri]
        except KeyError as exc:
            raise CatalogError("ERR_UNKNOWN_METRIC", f"未注册指标 {metric_uri}") from exc

    def combined_spec_hash(self, metric_uris: tuple[str, ...]) -> str:
        joined = "\x1f".join(sorted(self.metric_spec_hash(uri) for uri in metric_uris))
        return hashlib.sha256(joined.encode("utf-8")).hexdigest()

    # ---------------- 维度 ----------------

    def dimension(self, dim_uri: str, *, domain_id: str | None = None) -> DimensionDefinition:
        candidates = self._dims_by_uri.get(dim_uri, [])
        if domain_id is not None:
            candidates = [d for d in candidates if d.domain_id == domain_id]
        if not candidates:
            raise CatalogError("ERR_UNKNOWN_DIMENSION", f"未注册维度 {dim_uri}（domain={domain_id}）")
        return candidates[0]

    def dimensions_for(self, domain_id: str) -> tuple[DimensionDefinition, ...]:
        return tuple(d for d in self.ontology.dimensions_and_segments if d.domain_id == domain_id)

    def event_table(self, dim_uri: str) -> str:
        try:
            return self.event_tables[dim_uri]
        except KeyError as exc:
            raise CatalogError("ERR_UNKNOWN_EVENT_TABLE", f"未注册事件维度 {dim_uri}") from exc

    def event_column(self, dim_uri: str) -> str:
        try:
            return self.event_columns[dim_uri]
        except KeyError as exc:
            raise CatalogError("ERR_UNKNOWN_EVENT_COLUMN", f"未注册事件列 {dim_uri}") from exc

    # ---------------- 对账桥 ----------------

    def bridge(self, bridge_uri: str):
        try:
            return self._bridges[bridge_uri]
        except KeyError as exc:
            raise CatalogError("ERR_UNKNOWN_BRIDGE", f"未注册对账桥 {bridge_uri}") from exc

    # ---------------- 物理 / RLS ----------------

    def physical_table(self, metric_uri: str) -> str:
        return resolve_physical_table(self.metric(metric_uri).source_dataset)

    def physical_table_of_dataset(self, dataset_uri: str) -> str:
        return resolve_physical_table(dataset_uri)

    def rls_binding(self, table: str) -> RlsBinding:
        return self.rls_bindings.get(table.split(".", 1)[-1], RlsBinding("NONE"))

    def customer_join_key(self, table: str) -> str | None:
        return CUSTOMER_JOIN_KEYS.get(table.split(".", 1)[-1])

    def is_semi_additive(self, table: str, column: str | None = None) -> bool:
        base = table.split(".", 1)[-1]
        expected = self.semi_additive_columns.get(base)
        if expected is None:
            return False
        return column is None or column == expected


def _spec_hash(model: MetricDefinition | DagSpec) -> str:
    return hashlib.sha256(
        canonical_json(model.model_dump(mode="json")).encode("utf-8")
    ).hexdigest()


@lru_cache(maxsize=1)
def default_catalog() -> SemanticCatalog:
    return SemanticCatalog()


__all__ = [
    "CatalogError",
    "EVENT_COLUMNS",
    "EVENT_TABLES",
    "NULLABLE_COLUMNS",
    "RLS_BINDINGS",
    "RlsBinding",
    "SEMI_ADDITIVE_COLUMNS",
    "SemanticCatalog",
    "default_catalog",
    "resolve_physical_table",
    "table_basename",
]
