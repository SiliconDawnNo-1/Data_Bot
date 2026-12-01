"""C2/C3 语义证据契约：让“用户说了什么”成为一等数据，而不是 raw string。

设计不变量：

1. Step 2 抽取出的每个语义元素（时间/指标/维度/过滤/阈值/排序/分组）都必须落在
   :class:`SemanticMention` 上；
2. Step 3 必须给每个 mention 一个 :class:`SemanticBinding`，状态只能是
   ``BOUND / UNBOUND / UNSUPPORTED / DEFAULTED``，禁止“消失”；
3. Step 4 只消费 :class:`CoverageReport`，不再自己扫描 query；
4. C3 产出 :class:`InterpretationContract`，C4 Gate 3 用它与绑定结果做确定性 diff。

这些类型不依赖具体计划联合体，避免 C2/C3 循环 import。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MentionKind = Literal[
    "TIME",
    "METRIC",
    "DIMENSION",
    "SEGMENT",
    "FILTER",
    "HAVING",
    "ORDER",
    "GROUP",
]
BindingStatus = Literal["BOUND", "UNBOUND", "UNSUPPORTED", "DEFAULTED"]
MentionSource = Literal["RULE", "LLM", "SYSTEM"]
CoverageAction = Literal["CLARIFY", "OUT_OF_SCOPE"]

ScalarValue = str | int | float | bool


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SemanticMention(_Model):
    """一个用户语义元素的原始证据（带来源与可选字符区间）。"""

    mention_id: str
    kind: MentionKind
    raw_text: str = Field(min_length=1)
    normalized_text: str = Field(min_length=1)
    source: MentionSource = "RULE"
    start: int | None = None
    end: int | None = None
    payload: dict = Field(default_factory=dict)


class SemanticBinding(_Model):
    """一个 mention 在 Step 3 的归宿；禁止缺失。"""

    mention_id: str
    status: BindingStatus
    binding_ref: str | None = None
    reason: str | None = None


class CoverageIssue(_Model):
    mention_id: str | None = None
    kind: MentionKind
    raw_text: str
    action: CoverageAction
    detail: str


class CoverageReport(_Model):
    mentions: tuple[SemanticMention, ...] = ()
    bindings: tuple[SemanticBinding, ...] = ()
    issues: tuple[CoverageIssue, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.issues

    def binding_for(self, mention_id: str) -> SemanticBinding | None:
        return next((binding for binding in self.bindings if binding.mention_id == mention_id), None)


class TimeWindowInterpretation(_Model):
    anchor_id: str
    metric_uri: str | None = None
    start_date: str
    end_date: str
    grain: str
    comparison: str
    calendar_type: str
    defaulted: bool = False


class FilterInterpretation(_Model):
    filter_binding_id: str
    dim_uri: str
    operator: str
    values: tuple[ScalarValue, ...] = ()


class HavingInterpretation(_Model):
    metric_uri: str
    operator: str
    threshold_value: float


class OrderLimitInterpretation(_Model):
    target: str
    direction: str
    limit: int


class InterpretationContract(_Model):
    """C3 实际编译出的语义；必须与 CoverageReport 的 BOUND 证据一致。"""

    metrics: tuple[str, ...] = ()
    time_windows: tuple[TimeWindowInterpretation, ...] = ()
    filters: tuple[FilterInterpretation, ...] = ()
    group_by: tuple[str, ...] = ()
    segments: tuple[str, ...] = ()
    having: tuple[HavingInterpretation, ...] = ()
    order_limit: OrderLimitInterpretation | None = None
    weights: dict[str, float] = Field(default_factory=dict)
    rls_scope_hash: str


__all__ = [
    "BindingStatus",
    "CoverageAction",
    "CoverageIssue",
    "CoverageReport",
    "FilterInterpretation",
    "HavingInterpretation",
    "InterpretationContract",
    "MentionKind",
    "MentionSource",
    "OrderLimitInterpretation",
    "ScalarValue",
    "SemanticBinding",
    "SemanticMention",
    "TimeWindowInterpretation",
]
