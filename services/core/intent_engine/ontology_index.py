"""NEOR 本体召回索引（Git YAML 真源的只读编译产物）。

本索引只做 **确定性字符串/词典匹配**，不做嵌入检索或 LLM 猜测：
- 指标 / 维度 / 客群召回 → 精确同义词字典（枚举捏造率 0%）；
- 枚举值链接 → ``value_dictionary``（"美妆" → IND_BEAUTY_04，"苹果" → Apple Inc.）。
"""

from __future__ import annotations

from dataclasses import dataclass

from contracts.ontology_and_dag import (
    DagSpec,
    DimensionDefinition,
    MetricDefinition,
    OntologyDocument,
    ValueSynonymEntry,
    metric_dag,
)

from services.core.semantic_compiler.catalog import SemanticCatalog, default_catalog

_HEALTH_ALIASES = ("健康分", "健康指数", "综合健康度", "商户健康度")
_VALUE_TO_DIM_URI: dict[str, str] = {
    "industry_lvl1_code": "dim://sales/industry_lvl1",
    "brand_name": "dim://sales/brand",
    "region_code": "dim://sales/sales_region",
}

_WEIGHT_PHRASES: tuple[tuple[str, str], ...] = (
    ("客诉", "w_service"),
    ("服务", "w_service"),
    ("履约", "w_fulfillment"),
    ("物流", "w_fulfillment"),
    ("增长", "w_growth"),
    ("交易", "w_growth"),
    ("安全", "w_safety"),
    ("风控", "w_safety"),
)


@dataclass(frozen=True)
class MetricMention:
    phrase: str
    metric_uris: tuple[str, ...]


@dataclass(frozen=True)
class ValueMention:
    phrase: str
    entry: ValueSynonymEntry


class OntologyIndex:
    def __init__(
        self,
        *,
        ontology_doc: OntologyDocument | None = None,
        dag: DagSpec | None = None,
        catalog: SemanticCatalog | None = None,
    ) -> None:
        self.catalog = catalog or default_catalog()
        self.ontology = ontology_doc or self.catalog.ontology
        self.dag = dag or self.catalog.dag or metric_dag()
        self._metrics: dict[str, MetricDefinition] = {m.metric_uri: m for m in self.ontology.metrics}
        self._metric_aliases: list[tuple[str, str]] = []
        for metric in self.ontology.metrics:
            self._metric_aliases.append((metric.cn_name, metric.metric_uri))
            self._metric_aliases.append((metric.metric_code, metric.metric_uri))
        self._metric_aliases.append((self.dag.cn_name, self.dag.metric_uri))
        for alias in _HEALTH_ALIASES:
            self._metric_aliases.append((alias, self.dag.metric_uri))
        self._metric_aliases.sort(key=lambda item: len(item[0]), reverse=True)

        self._dimension_aliases: list[tuple[str, DimensionDefinition]] = []
        for dim in self.ontology.dimensions_and_segments:
            aliases = {dim.cn_name, dim.dim_code, *dim.synonyms}
            for alias in aliases:
                if alias:
                    self._dimension_aliases.append((alias, dim))
        self._dimension_aliases.sort(key=lambda item: len(item[0]), reverse=True)
        self._value_entries = sorted(
            self.ontology.value_dictionary, key=lambda entry: max(
                [len(entry.cn_name), *(len(s) for s in entry.synonyms)]
            ), reverse=True
        )

    # ------------------------------------------------------------------
    # 指标 / 维度 / 客群 / 数值枚举
    # ------------------------------------------------------------------

    def match_metric_mentions(self, text: str) -> list[MetricMention]:
        remaining = text
        mentions: list[MetricMention] = []
        for alias, _uri in self._metric_aliases:
            if alias and alias in remaining:
                uris = tuple(
                    dict.fromkeys(uri for candidate, uri in self._metric_aliases if candidate == alias)
                )
                mentions.append(MetricMention(phrase=alias, metric_uris=uris))
                remaining = remaining.replace(alias, "\x00" * len(alias))
        return mentions

    def match_dimension_mentions(self, text: str) -> list[DimensionDefinition]:
        matched: list[DimensionDefinition] = []
        seen: set[str] = set()
        for alias, dim in self._dimension_aliases:
            if alias and alias in text:
                key = f"{dim.domain_id}|{dim.dim_uri}"
                if key not in seen:
                    seen.add(key)
                    matched.append(dim)
        return matched

    def match_segments(self, text: str, *, domain_id: str) -> list[DimensionDefinition]:
        return [
            dim
            for dim in self.match_dimension_mentions(text)
            if dim.dim_type == "PREDEFINED_SEGMENT_FILTER" and dim.domain_id == domain_id
        ]

    def match_values(self, text: str) -> list[ValueMention]:
        remaining = text
        mentions: list[ValueMention] = []
        for entry in self._value_entries:
            aliases = [entry.cn_name, entry.value, *entry.synonyms]
            aliases.sort(key=len, reverse=True)
            for alias in aliases:
                if alias and alias in remaining:
                    mentions.append(ValueMention(phrase=alias, entry=entry))
                    remaining = remaining.replace(alias, "\x00" * len(alias))
                    break
        return mentions

    def dim_uri_for_field(self, field: str) -> str | None:
        return _VALUE_TO_DIM_URI.get(field)

    def filterable_fields(self) -> frozenset[str]:
        """LLM 槽位可新增的过滤字段白名单（本体真源，零猜测）。

        只包含枚举词典字段、维度编码/名称/同义词、物理表达式末段与粒度列；
        时间字段由 Step 1 的时间锚点承载，不在 ``where_predicates`` 里重复。
        """
        fields: set[str] = {entry.field for entry in self.ontology.value_dictionary}
        fields.add("coupon_redemption")
        for dim in self.ontology.dimensions_and_segments:
            fields.add(dim.dim_code)
            fields.add(dim.cn_name)
            fields.update(dim.synonyms)
            fields.update(dim.grain_columns)
            if dim.physical_expr:
                fields.add(dim.physical_expr.split(".")[-1].strip())
        return frozenset(field.lower() for field in fields if field)

    def weight_code_for_phrase(self, phrase: str) -> str | None:
        if phrase.startswith("w_"):
            return phrase
        for needle, code in _WEIGHT_PHRASES:
            if needle in phrase:
                return code
        return None

    # ------------------------------------------------------------------
    # 便捷查询
    # ------------------------------------------------------------------

    def metric_uri_for_domain_net_revenue(self) -> dict[str, str]:
        by_domain: dict[str, str] = {}
        for metric in self.ontology.metrics:
            if metric.metric_code == "net_revenue":
                by_domain[metric.domain_id] = metric.metric_uri
        return by_domain

    def guided_alternatives(self) -> tuple[dict, ...]:
        return tuple(
            {
                "metric_uri": metric.metric_uri,
                "cn_name": metric.cn_name,
                "domain_id": metric.domain_id,
                "business_definition": metric.business_formula_doc,
            }
            for metric in self.ontology.metrics
            if metric.certification_tier == "TIER_A_CERTIFIED"
        ) + (
            {
                "metric_uri": self.dag.metric_uri,
                "cn_name": self.dag.cn_name,
                "domain_id": self.dag.domain_id,
                "business_definition": "权威骨架 LEFT JOIN + 缺省子分 + 权重比例重归一化加权合成",
            },
        )

    @property
    def weight_contract(self):
        return self.dag.weight_contract


def default_index() -> OntologyIndex:
    return OntologyIndex()


__all__ = [
    "MetricMention",
    "OntologyIndex",
    "ValueMention",
    "default_index",
]
