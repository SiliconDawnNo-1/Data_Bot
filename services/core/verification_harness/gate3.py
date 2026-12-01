"""Gate 3：语义证据与 C3 解释契约的确定性 diff。

Gate 3 不调用 LLM。它只回答一个问题：**C3 实际编译出的语义，是否覆盖了 C2 认为
用户说过的全部语义元素？** 任何未绑定/不支持的元素，或解释契约里缺失的 metric /
time / filter / group / having / order，都直接拒绝交付。
"""

from __future__ import annotations

from contracts.semantic_evidence import CoverageReport, InterpretationContract

from .gate2 import GateReport, GateViolation


def verify_semantics(
    coverage: CoverageReport | None,
    interpretation: InterpretationContract | None,
) -> GateReport:
    violations: list[GateViolation] = []
    if coverage is None or interpretation is None:
        return GateReport(
            ok=False,
            violations=(
                GateViolation(
                    code="ERR_SEMANTIC_EVIDENCE_MISSING",
                    message="缺少 CoverageReport 或 InterpretationContract，禁止交付",
                ),
            ),
        )

    for issue in coverage.issues:
        violations.append(
            GateViolation(
                code=(
                    "ERR_SEMANTIC_UNSUPPORTED_ELEMENT"
                    if issue.action == "OUT_OF_SCOPE"
                    else "ERR_SEMANTIC_UNBOUND_ELEMENT"
                ),
                message=f"{issue.kind}:{issue.raw_text} {issue.detail}",
            )
        )

    mentions = {mention.mention_id: mention for mention in coverage.mentions}
    binding_ids = {binding.mention_id for binding in coverage.bindings}
    missing_bindings = set(mentions) - binding_ids
    if missing_bindings:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_BINDING_MISSING",
                message=f"语义元素缺少绑定状态: {sorted(missing_bindings)}",
            )
        )
    unknown_bindings = binding_ids - set(mentions)
    if unknown_bindings:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_BINDING_UNKNOWN",
                message=f"绑定引用了不存在的语义元素: {sorted(unknown_bindings)}",
            )
        )

    bound: dict[str, set[str]] = {}
    for binding in coverage.bindings:
        mention = mentions.get(binding.mention_id)
        if mention is None or binding.status != "BOUND" or binding.binding_ref is None:
            continue
        bound.setdefault(mention.kind, set()).add(binding.binding_ref)

    contract_metrics = set(interpretation.metrics)
    missing_metrics = bound.get("METRIC", set()) - contract_metrics
    if missing_metrics:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_METRIC_MISSING",
                message=f"解释契约缺少已绑定指标: {sorted(missing_metrics)}",
            )
        )

    contract_anchors = {window.anchor_id for window in interpretation.time_windows}
    missing_anchors = bound.get("TIME", set()) - contract_anchors
    if missing_anchors:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_TIME_MISSING",
                message=f"解释契约缺少已绑定时间锚点: {sorted(missing_anchors)}",
            )
        )

    contract_filters = {item.filter_binding_id for item in interpretation.filters}
    missing_filters = bound.get("FILTER", set()) - contract_filters
    if missing_filters:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_FILTER_MISSING",
                message=f"解释契约缺少已绑定过滤: {sorted(missing_filters)}",
            )
        )

    contract_groups = set(interpretation.group_by)
    missing_groups = bound.get("DIMENSION", set()) - contract_groups
    if missing_groups:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_GROUP_MISSING",
                message=f"解释契约缺少已绑定分组维度: {sorted(missing_groups)}",
            )
        )

    contract_segments = set(interpretation.segments)
    missing_segments = bound.get("SEGMENT", set()) - contract_segments
    if missing_segments:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_SEGMENT_MISSING",
                message=f"解释契约缺少已绑定客群: {sorted(missing_segments)}",
            )
        )

    if bound.get("HAVING") and not interpretation.having:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_HAVING_MISSING",
                message="解释契约缺少已绑定的 HAVING 阈值",
            )
        )
    if bound.get("ORDER") and interpretation.order_limit is None:
        violations.append(
            GateViolation(
                code="ERR_SEMANTIC_ORDER_MISSING",
                message="解释契约缺少已绑定的排序/限行",
            )
        )

    return GateReport(ok=not violations, violations=tuple(violations))


__all__ = ["verify_semantics"]
