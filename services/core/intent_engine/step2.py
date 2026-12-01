"""Step 2：Stage A 槽位与复合意图识别（LLM 严格 JSON Schema + 确定性规则回退）。"""

from __future__ import annotations

import re

from contracts.intent_dsl_v3 import (
    RawFilterMention,
    RawHavingMention,
    RawWeightAdjustment,
    Step2IntentSlots,
)

from services.core.config import feature_flags

from .errors import IntentEngineError
from .llm_client import SlotLlm
from .ontology_index import OntologyIndex
from .query_semantics import asks_cross_domain

_WEIGHT_RE = re.compile(
    r"(?:把|将)?\s*(?P<target>[一-龥A-Za-z0-9_]{1,16}?)\s*的?\s*权重\s*(?:调|改|设|提升|降)?\s*(?:到|为|至)?\s*(?P<pct>\d+(?:\.\d+)?)\s*%"
)
_EXPLICIT_WEIGHT_CODE_RE = re.compile(r"\b(w_[a-z0-9_]+)\b")
_HAVING_RE = re.compile(
    r"(?P<verb>跌破|低于|小于|少于|超过|高于|大于|达到|掉到)\s*(?P<phrase>及格线|达标线|[\d.]+)\s*分?"
)
_COUPON_RE = re.compile(r"(?:还没有?|没有|未)(?:领|领过|领取)?(?:过)?(?P<name>[一-龥A-Za-z0-9]{1,12})券")
_DOMAIN_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("销售部", "销售域", "销售口径", "销售"), "sales"),
    (("商业化部", "商业化", "广告部", "投放部"), "monetization"),
    (("财务部", "财务口径", "财务"), "finance"),
)
_COMPANY_WIDE_TOKENS = ("公司整体", "全公司", "整个公司", "公司层面", "集团整体")
_GUIDED_TOKENS = ("能分析什么", "有哪些指标", "可以问什么", "能查什么", "推荐些")
_DRILL_TOKENS = ("按", "分", "各", "每个", "top", "TOP", "Top")


def rule_extract_slots(
    query: str,
    *,
    index: OntologyIndex,
    inherited_metrics: tuple[str, ...] = (),
    inherited_dimensions: tuple[str, ...] = (),
) -> Step2IntentSlots:
    # 继承只在“本轮没有显式指标/维度”时发生。否则上一轮的 DAG 指标会污染本轮
    # 普通指标查询，触发 ERR_DAG_METRIC_MULTI_LOCK（跨轮上下文污染根因）。
    own_metric_mentions = index.match_metric_mentions(query)
    metric_mentions = [mention.phrase for mention in own_metric_mentions]
    if not own_metric_mentions:
        for phrase in inherited_metrics:
            if phrase not in metric_mentions and not phrase.startswith("metric://"):
                metric_mentions.append(phrase)
        # 继承的是 URI 短语时回退到 cn_name 再匹配
        for phrase in inherited_metrics:
            if phrase.startswith("metric://"):
                for metric in index.ontology.metrics:
                    if metric.metric_uri == phrase and metric.cn_name not in metric_mentions:
                        metric_mentions.append(metric.cn_name)
                if phrase == index.dag.metric_uri and index.dag.cn_name not in metric_mentions:
                    metric_mentions.append(index.dag.cn_name)

    own_dimensions = index.match_dimension_mentions(query)
    dimension_mentions = [dim.cn_name for dim in own_dimensions]
    if not own_dimensions:
        for phrase in inherited_dimensions:
            if phrase not in dimension_mentions:
                dimension_mentions.append(phrase)

    segment_mentions = [
        dim.cn_name for dim in own_dimensions if dim.dim_type == "PREDEFINED_SEGMENT_FILTER"
    ]

    filter_mentions: list[RawFilterMention] = []
    for value_mention in index.match_values(query):
        filter_mentions.append(
            RawFilterMention(field_hint=value_mention.entry.field, operator="EQ", raw_value=value_mention.phrase)
        )
    for match in _COUPON_RE.finditer(query):
        name = match.group("name")
        filter_mentions.append(
            RawFilterMention(field_hint="coupon_redemption", operator="NOT_EXISTS", raw_value=name)
        )

    having_mentions = _extract_having(query)
    weight_adjustments = _extract_weights(query)

    primary, secondary = _detect_intent(query, dimension_mentions, weight_adjustments)
    domain_intent, explicit_domain = _detect_domain(query)

    return Step2IntentSlots(
        primary_intent=primary,
        secondary_intents=secondary,
        domain_intent=domain_intent,
        explicit_domain_hint=explicit_domain,  # type: ignore[arg-type]
        raw_metric_mentions=tuple(dict.fromkeys(metric_mentions)),
        raw_dimension_mentions=tuple(dict.fromkeys(dimension_mentions)),
        raw_segment_mentions=tuple(dict.fromkeys(segment_mentions)),
        raw_filter_mentions=tuple(filter_mentions),
        raw_having_mentions=tuple(having_mentions),
        raw_weight_adjustments=tuple(weight_adjustments),
    )


def _extract_having(query: str) -> list[RawHavingMention]:
    mentions: list[RawHavingMention] = []
    for match in _HAVING_RE.finditer(query):
        phrase = match.group("phrase")
        verb = match.group("verb")
        operator = "LT" if verb in ("跌破", "低于", "小于", "少于", "掉到") else "GT"
        is_numeric = bool(re.fullmatch(r"\d+(?:\.\d+)?", phrase))
        mentions.append(
            RawHavingMention(
                metric_hint="核心商户综合健康度加权指数",
                operator=operator,  # type: ignore[arg-type]
                raw_threshold_phrase=phrase,
                is_defined_numeric_literal=is_numeric,
                numeric_literal=float(phrase) if is_numeric else None,
            )
        )
    return mentions


def _extract_weights(query: str) -> list[RawWeightAdjustment]:
    adjustments: list[RawWeightAdjustment] = []
    matched_codes: set[str] = set()
    for match in _WEIGHT_RE.finditer(query):
        target = match.group("target")
        pct = float(match.group("pct"))
        if not 0.0 <= pct <= 100.0:
            raise IntentEngineError("ERR_INVALID_WEIGHT_OVERRIDE", f"权重百分比越界: {pct}")
        adjustments.append(
            RawWeightAdjustment(target_submetric_phrase=target, target_value=round(pct / 100.0, 6))
        )
        matched_codes.update(_EXPLICIT_WEIGHT_CODE_RE.findall(target))
    for code in _EXPLICIT_WEIGHT_CODE_RE.findall(query):
        if code not in matched_codes:
            adjustments.append(RawWeightAdjustment(target_submetric_phrase=code, target_value=0.1))
    return adjustments


def _detect_intent(
    query: str, dimension_mentions, weight_adjustments
) -> tuple[str, tuple[str, ...]]:
    secondary: list[str] = []
    if weight_adjustments:
        secondary.append("METRIC_QUERY")
        return "WHAT_IF_WEIGHT_SIMULATION", tuple(secondary)
    if any(token in query for token in ("对账", "桥接", "差异拆解")):
        return "CROSS_DEPT_RECONCILIATION", ()
    if any(token in query for token in ("异动", "归因", "为什么", "原因")):
        return "ANOMALY_ROOT_CAUSE", ()
    if any(token in query for token in _GUIDED_TOKENS):
        return "GUIDED_DISCOVERY", ()
    if dimension_mentions and any(token in query for token in _DRILL_TOKENS):
        return "MULTI_DIM_DRILL_DOWN", ()
    return "METRIC_QUERY", ()


def _detect_domain(query: str):
    if any(token in query for token in _COMPANY_WIDE_TOKENS):
        return "COMPANY_WIDE", None
    if asks_cross_domain(query):
        return "MULTI_DOMAIN_COMPARE", None
    for tokens, domain in _DOMAIN_HINTS:
        if any(token in query for token in tokens):
            return "EXPLICIT_DOMAIN", domain
    return "SINGLE_DOMAIN", None


class RuleSlotExtractor:
    def __init__(self, index: OntologyIndex) -> None:
        self.index = index

    def extract(
        self,
        query: str,
        *,
        inherited_metrics: tuple[str, ...] = (),
        inherited_dimensions: tuple[str, ...] = (),
    ) -> Step2IntentSlots:
        return rule_extract_slots(
            query,
            index=self.index,
            inherited_metrics=inherited_metrics,
            inherited_dimensions=inherited_dimensions,
        )


async def llm_first_extract(
    query: str,
    *,
    index: OntologyIndex,
    llm: SlotLlm | None,
    inherited_metrics: tuple[str, ...] = (),
    inherited_dimensions: tuple[str, ...] = (),
) -> Step2IntentSlots:
    """有可用 LLM 时优先严格 JSON Schema 输出；否则/失败时确定性规则回退。"""
    fallback = rule_extract_slots(
        query, index=index, inherited_metrics=inherited_metrics, inherited_dimensions=inherited_dimensions
    )
    if llm is None or not feature_flags().llm.provider:
        return fallback
    try:
        payload = await llm.extract_slots(
            query,
            hints={
                "v1_enabled_intents": list(feature_flags().intent_surface.v1_enabled_intents),
                "domains": sorted({m.domain_id for m in index.ontology.metrics}),
            },
        )
    except Exception:
        return fallback
    if not payload:
        return fallback
    try:
        slots = Step2IntentSlots.model_validate(payload)
    except Exception:
        return fallback
    # LLM 只负责自然语言槽位；确定性枚举/数值校验仍以规则结果兜底补齐
    merged = slots.model_copy(
        update={
            "domain_intent": slots.domain_intent or fallback.domain_intent,
            "explicit_domain_hint": slots.explicit_domain_hint or fallback.explicit_domain_hint,
            "raw_filter_mentions": slots.raw_filter_mentions or fallback.raw_filter_mentions,
        }
    )
    return merged


__all__ = ["RuleSlotExtractor", "llm_first_extract", "rule_extract_slots"]
