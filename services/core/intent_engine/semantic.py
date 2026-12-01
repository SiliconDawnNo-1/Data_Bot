"""C2 语义证据抽取与绑定：把“用户说了什么”显性化为 mention + binding。

职责边界：

- :func:`extract_mentions` 只负责 **识别** 语义元素，不判断能否执行；
- :func:`bind_mentions` 只负责 **绑定** 到 Step 1/3 的已验证产物，并给出状态；
- Step 4 消费 :class:`CoverageReport`，不再自己扫描 query；
- 任何 ``UNBOUND`` / ``UNSUPPORTED`` 都会成为 ``CoverageIssue``，禁止静默丢弃。

这是一个纯函数模块，不依赖 LLM、DB 或框架。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from contracts.intent_dsl_v3 import Step2IntentSlots, Step3OntologyGrounding
from contracts.semantic_evidence import (
    CoverageIssue,
    CoverageReport,
    SemanticBinding,
    SemanticMention,
)

from .calendar import find_time_mentions, normalize_time_mention
from .ontology_index import OntologyIndex

_FILTER_NEGATION_RE = re.compile(r"剔除|排除|去掉|移除|排除掉")
_FILTER_POSITIVE_RE = re.compile(r"只看|仅看|仅限|只查|限定")
_ENTITY_GROUP_RE = re.compile(
    r"(?:按|分|各|每个|每一个|逐)\s*(?P<noun>商户|客户|门店|商品|SKU|sku|渠道|店铺)"
)
_ORDER_RE = re.compile(r"(?:top|前)\s*\d+|排名|排序", re.IGNORECASE)
_REGION_RE = re.compile(r"华北|华东|华南|华中|西南|西北|东北")
_COMPARISON_TOKENS = {"同比", "环比", "周同比", "周环比", "日环比", "同期"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text)).replace("份", "")


def _span(query: str, text: str) -> tuple[int | None, int | None]:
    index = query.find(text)
    if index < 0:
        return None, None
    return index, index + len(text)


def extract_mentions(
    query: str,
    slots: Step2IntentSlots,
    index: OntologyIndex,
) -> tuple[SemanticMention, ...]:
    mentions: list[SemanticMention] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, raw_text: str, payload: dict | None = None) -> None:
        normalized = _norm(raw_text)
        if not normalized:
            return
        key = (kind, normalized)
        if key in seen:
            return
        seen.add(key)
        start, end = _span(query, raw_text)
        mentions.append(
            SemanticMention(
                mention_id=f"sm_{len(mentions) + 1}",
                kind=kind,  # type: ignore[arg-type]
                raw_text=raw_text,
                normalized_text=normalized,
                start=start,
                end=end,
                payload=payload or {},
            )
        )

    for phrase in find_time_mentions(query):
        add("TIME", phrase)
    for phrase in slots.raw_metric_mentions:
        add("METRIC", phrase)
    for phrase in slots.raw_dimension_mentions:
        matched = index.match_dimension_mentions(phrase)
        if matched and all(dim.dim_type == "PREDEFINED_SEGMENT_FILTER" for dim in matched):
            # 客群已经由 SEGMENT mention 承载，不能再生成一个永远绑不上的 DIMENSION。
            continue
        add("DIMENSION", phrase)
    for phrase in slots.raw_segment_mentions:
        add("SEGMENT", phrase)

    for raw_filter in slots.raw_filter_mentions:
        add(
            "FILTER",
            str(raw_filter.raw_value if raw_filter.raw_value is not None else raw_filter.field_hint),
            {
                "field_hint": raw_filter.field_hint,
                "operator": raw_filter.operator,
                "raw_value": raw_filter.raw_value,
            },
        )
    for match in _FILTER_NEGATION_RE.finditer(query):
        add("FILTER", match.group(0), {"negation": True})
    if _FILTER_POSITIVE_RE.search(query):
        add("FILTER", _FILTER_POSITIVE_RE.search(query).group(0), {"positive": True})  # type: ignore[union-attr]
    for match in _REGION_RE.finditer(query):
        add("FILTER", match.group(0), {"region": match.group(0)})

    for having in slots.raw_having_mentions:
        add(
            "HAVING",
            having.raw_threshold_phrase,
            {
                "metric_hint": having.metric_hint,
                "operator": having.operator,
                "numeric_literal": having.numeric_literal,
                "is_defined": having.is_defined_numeric_literal,
            },
        )
    order_match = _ORDER_RE.search(query)
    if order_match:
        add("ORDER", order_match.group(0))

    for match in _ENTITY_GROUP_RE.finditer(query):
        noun = match.group("noun")
        # 已建模维度（品牌/大区/行业）走 DIMENSION；这里只标记未建模的实体分组。
        if not index.match_dimension_mentions(noun):
            add("GROUP", noun, {"noun": noun})

    return tuple(mentions)


def bind_mentions(
    mentions: tuple[SemanticMention, ...],
    *,
    slots: Step2IntentSlots,
    grounding: Step3OntologyGrounding,
    anchors,
    allowed_candidates: Sequence,
    index: OntologyIndex,
) -> CoverageReport:
    bindings: list[SemanticBinding] = []
    issues: list[CoverageIssue] = []
    ordered_allowed = sorted(
        allowed_candidates,
        key=lambda candidate: (-candidate.prior_score, candidate.candidate_id),
    )
    top = ordered_allowed[0] if ordered_allowed else None
    bound_dims = {dim.dim_uri: dim.dim_binding_id for dim in grounding.bound_dimensions}
    bound_segments = {seg.dim_uri: seg.segment_binding_id for seg in grounding.bound_segments}
    bound_filters = {filter_.filter_binding_id: filter_ for filter_ in grounding.bound_filters}

    for mention in mentions:
        status, binding_ref, reason = _bind_one(
            mention,
            anchors=anchors,
            top=top,
            bound_dims=bound_dims,
            bound_segments=bound_segments,
            bound_filters=bound_filters,
            index=index,
        )
        bindings.append(
            SemanticBinding(
                mention_id=mention.mention_id,
                status=status,
                binding_ref=binding_ref,
                reason=reason,
            )
        )
        if status == "BOUND":
            continue
        action = "CLARIFY" if status == "UNBOUND" else "OUT_OF_SCOPE"
        detail = reason or f"{mention.kind}“{mention.raw_text}”没有完成绑定"
        issues.append(
            CoverageIssue(
                mention_id=mention.mention_id,
                kind=mention.kind,
                raw_text=mention.raw_text,
                action=action,
                detail=detail,
            )
        )

    return CoverageReport(mentions=mentions, bindings=tuple(bindings), issues=tuple(issues))


def _bind_one(
    mention: SemanticMention,
    *,
    anchors,
    top,
    bound_dims: dict[str, str],
    bound_segments: dict[str, str],
    bound_filters: dict,
    index: OntologyIndex,
) -> tuple[str, str | None, str | None]:
    if mention.kind == "TIME":
        normalized = normalize_time_mention(mention.raw_text)
        if normalized in _COMPARISON_TOKENS:
            for anchor in anchors:
                if anchor.comparison_offset != "NONE":
                    return "BOUND", anchor.anchor_id, None
            return "UNBOUND", None, f"对比词“{mention.raw_text}”没有对应的时间锚点"
        for anchor in anchors:
            anchor_text = normalize_time_mention(anchor.raw_phrase)
            if normalized in anchor_text:
                return "BOUND", anchor.anchor_id, None
        return "UNBOUND", None, f"时间表达“{mention.raw_text}”没有被识别为明确窗口"

    if mention.kind == "METRIC":
        matched = index.match_metric_mentions(mention.raw_text)
        matched_uris = {uri for item in matched for uri in item.metric_uris}
        if top is not None and top.metric_uri in matched_uris:
            return "BOUND", top.metric_uri, None
        for candidate in index.ontology.metrics:
            if candidate.metric_uri in matched_uris:
                return "BOUND", candidate.metric_uri, None
        if index.dag.metric_uri in matched_uris:
            return "BOUND", index.dag.metric_uri, None
        return "UNBOUND", None, f"指标“{mention.raw_text}”没有匹配到已认证指标"

    if mention.kind == "DIMENSION":
        if top is not None and index.catalog.is_dag_metric(top.metric_uri):
            return "UNSUPPORTED", None, "健康度 DAG 暂不支持按维度分组"
        matched = index.match_dimension_mentions(mention.raw_text)
        top_domain = top.domain_id if top is not None else None
        for dim in matched:
            if dim.dim_uri in bound_dims and (
                top_domain is None or dim.domain_id == top_domain
            ):
                return "BOUND", dim.dim_uri, None
        if matched:
            return "UNBOUND", None, f"维度“{mention.raw_text}”不属于当前指标的业务域"
        return "UNBOUND", None, f"维度“{mention.raw_text}”没有被绑定到分组"

    if mention.kind == "SEGMENT":
        matched = index.match_dimension_mentions(mention.raw_text)
        top_domain = top.domain_id if top is not None else None
        for dim in matched:
            if dim.dim_uri not in bound_segments:
                continue
            if top_domain is not None and dim.domain_id != top_domain:
                continue
            if not _segment_applicable(index, dim, top):
                return "UNSUPPORTED", None, "客群在当前指标的物理数据集上不可用"
            return "BOUND", dim.dim_uri, None
        if matched:
            return "UNBOUND", None, f"客群“{mention.raw_text}”不属于当前指标的业务域"
        return "UNBOUND", None, f"客群“{mention.raw_text}”没有被绑定"

    if mention.kind == "FILTER":
        payload = mention.payload
        if payload.get("negation"):
            return "UNSUPPORTED", None, "当前版本尚不支持“剔除/排除”这类否定过滤"
        if payload.get("region"):
            if top is not None and top.domain_id != "sales":
                return "UNSUPPORTED", None, "区域过滤不属于当前指标的业务域"
            expected = {item.entry.value for item in index.match_values(str(payload["region"]))}
            for filter_id, bound in bound_filters.items():
                if bound.dim_uri != "dim://sales/sales_region":
                    continue
                values = bound.verified_values
                actual = set(values) if isinstance(values, tuple) else {values}
                if expected & {str(value) for value in actual}:
                    return "BOUND", filter_id, None
            return "UNBOUND", None, f"区域“{mention.raw_text}”没有绑定到可查询的销售大区"
        if payload.get("positive"):
            if bound_filters:
                return "BOUND", next(iter(bound_filters)), None
            return "UNBOUND", None, "限定了范围，但没有识别出可执行的过滤条件"
        field_hint = str(payload.get("field_hint") or "")
        if payload.get("operator") == "NOT_EXISTS":
            if top is not None and top.domain_id != "sales":
                return "UNSUPPORTED", None, "反连接过滤不属于当前指标的业务域"
            if top is not None and index.catalog.is_dag_metric(top.metric_uri):
                return "UNSUPPORTED", None, "健康度 DAG 不支持反连接/事件类过滤"
            for filter_id, bound in bound_filters.items():
                if "coupon" in bound.dim_uri:
                    return "BOUND", filter_id, None
            return "UNBOUND", None, "反连接过滤没有被绑定"
        dim_uri = index.dim_uri_for_field(field_hint)
        if dim_uri is None:
            return "UNBOUND", None, f"过滤字段“{field_hint}”没有绑定到可查询维度"
        if (
            top is not None
            and _dim_domain(index, dim_uri) is not None
            and _dim_domain(index, dim_uri) != top.domain_id
        ):
            return "UNSUPPORTED", None, "过滤维度不属于当前指标的业务域"
        if (
            top is not None
            and index.catalog.is_dag_metric(top.metric_uri)
            and dim_uri not in ("dim://sales/sales_region", "dim://sales/industry_lvl1")
        ):
            return "UNSUPPORTED", None, "健康度 DAG 仅支持销售大区/一级行业过滤"
        for filter_id, bound in bound_filters.items():
            if bound.dim_uri == dim_uri:
                return "BOUND", filter_id, None
        return "UNBOUND", None, "过滤条件没有进入最终查询"

    if mention.kind == "HAVING":
        if top is not None and index.catalog.is_dag_metric(top.metric_uri):
            return "BOUND", top.candidate_id, None
        return "UNSUPPORTED", None, "当前版本只支持核心商户健康度指标的阈值条件"

    if mention.kind == "ORDER":
        return "UNSUPPORTED", None, "当前版本尚不支持按指标值排序或 TopN"

    if mention.kind == "GROUP":
        noun = str(mention.payload.get("noun") or mention.raw_text)
        for dim in index.match_dimension_mentions(noun):
            if dim.dim_uri in bound_dims:
                return "BOUND", dim.dim_uri, None
        return "UNBOUND", None, f"“按{noun}”没有对应的已建模分组维度"

    return "UNSUPPORTED", None, f"未覆盖的语义类型 {mention.kind}"


def _dim_domain(index: OntologyIndex, dim_uri: str) -> str | None:
    for dim in index.ontology.dimensions_and_segments:
        if dim.dim_uri == dim_uri:
            return dim.domain_id
    return None


def _segment_applicable(index: OntologyIndex, dim, top) -> bool:
    if top is None:
        return True
    if index.catalog.is_dag_metric(top.metric_uri):
        return dim.dim_uri == "dim://sales/core_customer"
    try:
        definition = index.catalog.dimension(dim.dim_uri, domain_id=top.domain_id)
    except Exception:
        return False
    return "dim_enterprise_customer_scd2" in (definition.target_dataset or "")


def describe_coverage(report: CoverageReport) -> str:
    parts = [issue.detail for issue in report.issues[:3]]
    return "；".join(parts) + "。请补充明确口径，或改用已认证问法。"


__all__ = ["bind_mentions", "describe_coverage", "extract_mentions"]
