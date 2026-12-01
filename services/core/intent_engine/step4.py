"""Step 4：三态口径消歧门控（RT-01 / RT-09）。

打分权重一律来自 ``config/guardrails.yaml → disambiguation``；
``COMPANY_WIDE`` 场景严禁仅凭 w1 部门匹配自动锁死口径。
"""

from __future__ import annotations

from contracts.intent_dsl_v3 import (
    ClarificationCardPayload,
    ClarificationOption,
    GuidedFallbackPayload,
    Step2IntentSlots,
    Step3OntologyGrounding,
    Step4DisambiguationGate,
)
from contracts.security import UserSecurityContext
from contracts.semantic_evidence import CoverageReport

from services.core.config import feature_flags, guardrails

from .ontology_index import OntologyIndex
from .semantic import describe_coverage


def run_step4(
    slots: Step2IntentSlots,
    grounding: Step3OntologyGrounding,
    *,
    security: UserSecurityContext,
    index: OntologyIndex,
    coverage_report: CoverageReport | None = None,
) -> Step4DisambiguationGate:
    config = guardrails().disambiguation
    allowed = [c for c in grounding.metric_candidates if c.score_breakdown.mls_permission_allowed]
    allowed.sort(key=lambda candidate: (-candidate.prior_score, candidate.candidate_id))
    denied = [c for c in grounding.metric_candidates if not c.score_breakdown.mls_permission_allowed]
    top = allowed[0] if allowed else None
    second = allowed[1] if len(allowed) > 1 else None
    delta = (top.prior_score - second.prior_score) if top and second else (top.prior_score if top else 0.0)

    # 显式指定了部门口径时，绝不能因为该域无权限就静默换成另一个域的可答指标。
    if slots.explicit_domain_hint is not None:
        requested = [
            candidate
            for candidate in grounding.metric_candidates
            if candidate.domain_id == slots.explicit_domain_hint
        ]
        if requested and not any(
            candidate.score_breakdown.mls_permission_allowed for candidate in requested
        ):
            return _hard_reject_permission(index, requested, delta)

    undefined_having = [h for h in slots.raw_having_mentions if not h.is_defined_numeric_literal]
    if undefined_having:
        return _clarify(
            reason="UNDEFINED_THRESHOLD_CONSTANT",
            title=f"“{undefined_having[0].raw_threshold_phrase}”没有认证业务常量定义，请选择阈值",
            options=[
                ClarificationOption(
                    option_id="th_60",
                    label="60 分",
                    business_definition="以 60 分作为及格线（常规业务惯例，可自定义输入）",
                    slot_value=60.0,
                    default_suggested=True,
                ),
                ClarificationOption(
                    option_id="th_70",
                    label="70 分",
                    business_definition="以 70 分作为健康度警戒线",
                    slot_value=70.0,
                ),
            ],
            allow_custom_input=True,
            score_delta=delta,
        )

    enabled = set(feature_flags().intent_surface.v1_enabled_intents)
    if slots.primary_intent not in enabled:
        return _out_of_scope(
            code="OUT_OF_SCOPE_INTENT",
            explanation=f"v1 尚未开放 {slots.primary_intent} 意图，可先使用已认证指标问数。",
            alternatives=index.guided_alternatives(),
            score_delta=delta,
        )

    if slots.primary_intent == "GUIDED_DISCOVERY" and not grounding.metric_candidates:
        return _out_of_scope(
            code="UNMODELED_METRIC_DISCOVERY",
            explanation="可以这样问：某域已认证指标的月度值、同比环比、按大区/行业钻取。",
            alternatives=index.guided_alternatives(),
            score_delta=0.0,
        )

    if not allowed:
        if denied:
            return _hard_reject_permission(index, denied, delta)
        return _clarify(
            reason="MISSING_REQUIRED_SLOT",
            title="未能识别可查询的认证指标，请选择要查询的指标",
            options=[
                ClarificationOption(
                    option_id=f"alt_{position}",
                    label=item["cn_name"],
                    business_definition=item["business_definition"],
                    metric_uri=item["metric_uri"],
                )
                for position, item in enumerate(index.guided_alternatives()[:3], start=1)
            ],
            score_delta=delta,
        )

    # 覆盖门只消费 Step 2/3 产出的语义证据，不再自己扫描原始 query。
    if coverage_report is not None and coverage_report.issues:
        explanation = describe_coverage(coverage_report)
        if any(issue.action == "OUT_OF_SCOPE" for issue in coverage_report.issues):
            return _out_of_scope(
                code="OUT_OF_SCOPE_INTENT",
                explanation=explanation,
                alternatives=index.guided_alternatives(),
                score_delta=delta,
            )
        return _clarify(
            reason="MISSING_REQUIRED_SLOT",
            title=explanation,
            options=[
                ClarificationOption(
                    option_id="coverage_rephrase",
                    label="改用可回答的问法",
                    business_definition="请补充明确的时间范围、过滤条件或分组维度，或从已认证指标中选择。",
                    default_suggested=True,
                )
            ],
            allow_custom_input=True,
            score_delta=delta,
        )

    if slots.domain_intent == "COMPANY_WIDE":
        return _clarify(
            reason="COMPANY_WIDE_SCOPE_CONFIRM",
            title="“公司整体”涉及多个部门同名指标，请先确认采用哪个口径",
            options=[
                ClarificationOption(
                    option_id=f"domain_{candidate.domain_id}",
                    label=f"{candidate.domain_id} 口径",
                    business_definition=_business_definition(index, candidate.metric_uri),
                    metric_uri=candidate.metric_uri,
                )
                for candidate in allowed[:4]
            ],
            score_delta=delta,
        )

    if slots.domain_intent == "MULTI_DOMAIN_COMPARE":
        domains = {candidate.domain_id for candidate in allowed}
        if len(domains) >= 2:
            return Step4DisambiguationGate(
                gate_decision="AUTO_LOCKED",
                locked_domain_id=None,
                score_delta=delta,
                grain_compatibility_status=_grain_status(grounding),
            )
        return _clarify(
            reason="MISSING_REQUIRED_SLOT",
            title="当前权限下仅能匹配到一个部门口径，请选择要对比的其他口径",
            options=_metric_options(index, allowed),
            score_delta=delta,
        )

    if len(allowed) == 1:
        return Step4DisambiguationGate(
            gate_decision="AUTO_LOCKED",
            locked_domain_id=allowed[0].domain_id,
            score_delta=delta,
            grain_compatibility_status=_grain_status(grounding),
        )

    explicit_top = top is not None and slots.explicit_domain_hint == top.domain_id
    if top is not None and (delta >= config.auto_lock_min_delta or explicit_top):
        return Step4DisambiguationGate(
            gate_decision="AUTO_LOCKED",
            locked_domain_id=top.domain_id,
            score_delta=delta,
            grain_compatibility_status=_grain_status(grounding),
        )

    return _clarify(
        reason="CROSS_DOMAIN_AMBIGUITY",
        title="该指标在多个部门存在同名异义口径，请选择业务口径",
        options=_metric_options(index, allowed),
        score_delta=delta,
    )


# --------------------------------------------------------------------------


def _clarify(
    *,
    reason: str,
    title: str,
    options: list[ClarificationOption],
    score_delta: float,
    allow_custom_input: bool = False,
) -> Step4DisambiguationGate:
    return Step4DisambiguationGate(
        gate_decision="REQUIRE_USER_CLARIFICATION",
        locked_domain_id=None,
        score_delta=score_delta,
        grain_compatibility_status="NOT_APPLICABLE",
        clarification_card_payload=ClarificationCardPayload(
            reason_code=reason,  # type: ignore[arg-type]
            prompt_title=title,
            allow_multi_select=False,
            allow_custom_input=allow_custom_input,
            options=tuple(options),
        ),
    )


def _metric_options(index: OntologyIndex, candidates) -> list[ClarificationOption]:
    options: list[ClarificationOption] = []
    for candidate in candidates[:4]:
        options.append(
            ClarificationOption(
                option_id=f"opt_{candidate.candidate_id}",
                label=f"{candidate.domain_id} · {_metric_cn_name(index, candidate.metric_uri)}",
                business_definition=_business_definition(index, candidate.metric_uri),
                metric_uri=candidate.metric_uri,
            )
        )
    return options


def _out_of_scope(*, code: str, explanation: str, alternatives, score_delta: float) -> Step4DisambiguationGate:
    return Step4DisambiguationGate(
        gate_decision="OUT_OF_SCOPE_GUIDED",
        locked_domain_id=None,
        score_delta=score_delta,
        grain_compatibility_status="NOT_APPLICABLE",
        guided_fallback_payload=GuidedFallbackPayload(
            fallback_reason=code,  # type: ignore[arg-type]
            plain_explanation=explanation,
            recommended_alternatives=tuple(alternatives[:5]),
        ),
    )


def _hard_reject_permission(index: OntologyIndex, denied, score_delta: float) -> Step4DisambiguationGate:
    return Step4DisambiguationGate(
        gate_decision="HARD_REJECT_PERMISSION",
        locked_domain_id=None,
        score_delta=score_delta,
        grain_compatibility_status="NOT_APPLICABLE",
        guided_fallback_payload=GuidedFallbackPayload(
            fallback_reason="PERMISSION_RESTRICTED_ALTERNATIVE",
            plain_explanation="当前账号没有该域指标的访问权限，可改用本部门已认证指标。",
            recommended_alternatives=tuple(
                {
                    "metric_uri": candidate.metric_uri,
                    "domain_id": candidate.domain_id,
                    "business_definition": _business_definition(index, candidate.metric_uri),
                }
                for candidate in denied[:3]
            ),
        ),
    )


def _business_definition(index: OntologyIndex, metric_uri: str) -> str:
    if index.catalog.is_dag_metric(metric_uri):
        return "核心商户综合健康度加权指数（权威骨架 + 缺省子分 + 权重归一化）"
    return index.catalog.metric(metric_uri).business_formula_doc


def _metric_cn_name(index: OntologyIndex, metric_uri: str) -> str:
    if index.catalog.is_dag_metric(metric_uri):
        return index.dag.cn_name
    return index.catalog.metric(metric_uri).cn_name


def _grain_status(grounding: Step3OntologyGrounding) -> str:
    return "COMPATIBLE_DIRECT" if grounding.bound_dimensions else "NOT_APPLICABLE"


__all__ = ["run_step4"]
