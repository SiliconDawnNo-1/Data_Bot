"""L2 300 条分层独立 Oracle 评测集生成器（纯 seed 真值，零经过 Data_Bot）。

设计约束（roadmap Milestone 7）：

- **10 个 TIER_A 认证指标 × 30 条问法 = 300 条**，每条显式标注期望意图、口径、
  时间锚点、数值/分组真值与未锁账状态；
- 覆盖 4 类 v1 意图（``METRIC_QUERY`` / ``MULTI_DIM_DRILL_DOWN`` /
  ``WHAT_IF_WEIGHT_SIMULATION`` / ``GUIDED_DISCOVERY``）、同词异义、时间对比、
  未锁账与 What-If；
- 期望值只来自 :func:`databot_seed.oracle.build_oracle` 的内存源数据计算，
  绝不调用 Data_Bot 运行时，消除循环论证。

产物：``tests/fixtures/l2_eval_questions.json``（由 ``python -m databot_seed.l2_eval`` 生成）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from databot_seed.oracle import (
    BAD_DEBT,
    FINANCE,
    GROUP_INDUSTRY,
    GROUP_REGION,
    INVENTORY,
    MONETIZATION,
    PAYMENT,
    PRIOR_RELEASED,
    REBATE,
    SALES,
    UNPERFORMED,
    VAT,
    build_oracle,
)

HEALTH = "metric://sales/merchant_comprehensive_health_score@v3"
REFERENCE_DATE = "2026-11-15"

_OCT_START, _OCT_END = "2026-10-01", "2026-10-31"
_NOV_START, _NOV_END = "2026-11-01", "2026-11-30"


def _day_anchor(day: str) -> tuple[str, str]:
    return day, day


def _period(period: str) -> tuple[str, str]:
    if period == "2026-10":
        return _OCT_START, _OCT_END
    if period == "2026-11":
        return _NOV_START, _NOV_END
    return _day_anchor(period)


_OCT_FORMS = ("2026年10月", "2026-10", "2026年10月份", "上月", "上个月")
_NOV_FORMS = ("2026年11月", "2026-11", "本月", "这个月")
_PAYMENT_DAYS = ("2026-10-01", "2026-10-08", "2026-10-15", "2026-10-22")
_INVENTORY_DAYS = ("2026-10-01", "2026-10-15", "2026-10-28", "2026-10-29", "2026-10-30")
_DAY_FORMS = {
    "2026-10-01": ("2026年10月1日", "2026-10-01"),
    "2026-10-08": ("2026年10月8日", "2026-10-08"),
    "2026-10-15": ("2026年10月15日", "2026-10-15"),
    "2026-10-22": ("2026年10月22日", "2026-10-22"),
    "2026-10-28": ("2026年10月28日", "2026-10-28"),
    "2026-10-29": ("2026年10月29日", "2026-10-29"),
    "2026-10-30": ("2026年10月30日", "2026-10-30"),
}

_WRAPPERS = (
    "{t}{name}",
    "{name}{t}",
    "查询{t}{name}",
    "请给我{t}{name}",
    "{t}{name}是多少？",
    "汇总{t}{name}",
    "{t}的{name}",
    "统计一下{t}{name}",
    "帮我查{t}{name}",
    "{t}{name}金额",
    "看一下{t}{name}",
    "{t}{name}合计",
)

_GUIDED_QUESTIONS = (
    "销售部能分析什么",
    "财务部可以问什么",
    "商业化部能查什么",
    "有哪些指标可以问",
    "能分析什么指标",
    "销售域有哪些指标",
    "财务域可以问什么",
    "商业化域能查什么",
    "推荐些可以问的指标",
    "我能查什么认证指标",
)

_WHAT_IF_QUESTIONS = (
    "把客诉权重调到40%，哪些核心客户健康分会跌破及格线？",
    "将服务权重设为40%，哪些商户健康分低于及格线？",
    "如果客诉权重改为40%，哪些核心客户健康分会掉到及格线以下？",
    "把履约权重调到40%，哪些核心客户健康分低于及格线？",
    "将安全权重设为40%，哪些商户健康分跌破及格线？",
    "如果增长权重改为40%，哪些核心客户健康分低于及格线？",
    "把服务权重调到40%，哪些核心商户健康分会跌破及格线？",
    "将客诉权重设为40%，哪些商户健康分低于及格线？",
    "如果履约权重改为40%，哪些核心客户健康分会掉到及格线以下？",
    "把安全权重调到40%，哪些核心客户健康分低于及格线？",
)

_SAME_WORD_QUERIES = {
    SALES: ("2026年10月净收入", "2026年11月净收入"),
    FINANCE: ("查询2026年10月净收入", "查询2026年11月净收入"),
    MONETIZATION: ("2026年10月净收入是多少", "2026年11月净收入是多少"),
}


def _wrap(form: str, name: str, index: int) -> str:
    return _WRAPPERS[index % len(_WRAPPERS)].format(t=form, name=name)


class _Builder:
    def __init__(self, oracle: dict[str, Any]) -> None:
        self.oracle = oracle
        self.questions: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def add(
        self,
        *,
        block_metric: str,
        category: str,
        query: str,
        expected_intent: str,
        expected_gate: str = "AUTO_LOCKED",
        expected_reason: str | None = None,
        expected_metric: str | None,
        period: str | None,
        expected_status: str,
        expected_value: float | None = None,
        expected_group_dim: str | None = None,
        expected_group_values: dict[str, float] | None = None,
        expected_comparison: str = "NONE",
        expected_prior_value: float | None = None,
        expected_comparison_ratio: float | None = None,
        clarification_answers: dict[str, Any] | None = None,
    ) -> None:
        if query in self._seen:
            raise ValueError(f"L2 评测问法重复（会稀释分层权重）: {query}")
        self._seen.add(query)
        start, end = _period(period) if period else (None, None)
        self.questions.append(
            {
                "id": f"l2-{len(self.questions) + 1:03d}",
                "block_metric": block_metric,
                "category": category,
                "query": query,
                "expected_intent": expected_intent,
                "expected_gate": expected_gate,
                "expected_reason": expected_reason,
                "expected_metric": expected_metric,
                "expected_start": start,
                "expected_end": end,
                "expected_comparison": expected_comparison,
                "expected_prior_value": expected_prior_value,
                "expected_comparison_ratio": expected_comparison_ratio,
                "expected_status": expected_status,
                "expected_value": expected_value,
                "expected_group_dim": expected_group_dim,
                "expected_group_values": expected_group_values,
                "clarification_answers": clarification_answers,
            }
        )

    def value(self, metric: str, period: str) -> float | None:
        monthly = self.oracle["metrics"].get(metric, {})
        if period in monthly:
            return monthly[period]
        return self.oracle["metric_daily"].get(metric, {}).get(period)

    def groups(self, metric: str, dim: str, period: str) -> dict[str, float]:
        return self.oracle["metric_groups"].get(metric, {}).get(dim, {}).get(period, {})


_SPECS: tuple[dict[str, Any], ...] = (
    {
        "metric": SALES,
        "names": ("销售净收入", "销售部净收入", "销售口径净收入", "净收入（销售部）"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": True,
        "same_word": True,
    },
    {
        "metric": PAYMENT,
        "names": ("客户回款额", "销售部客户回款额", "客户回款额（销售）"),
        "monthly": True,
        "periods": ("2026-10",),
        "days": _PAYMENT_DAYS,
        "groupable": True,
        "same_word": False,
    },
    {
        "metric": MONETIZATION,
        "names": ("商业化净收入", "商业化部净收入", "广告部净收入", "商业化口径净收入"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": True,
    },
    {
        "metric": FINANCE,
        "names": ("财务净收入", "财务部净收入", "财务口径净收入"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": True,
    },
    {
        "metric": UNPERFORMED,
        "names": ("当期新增未履约转入递延收入", "unperformed_deferred_revenue"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": False,
    },
    {
        "metric": PRIOR_RELEASED,
        "names": ("前期递延收入当期履约释放", "prior_deferred_revenue_released"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": False,
    },
    {
        "metric": REBATE,
        "names": ("销售渠道返点计提冲减", "channel_rebate_accrued"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": False,
    },
    {
        "metric": VAT,
        "names": ("价税分离销项增值税扣减", "vat_tax_deduction"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": False,
    },
    {
        "metric": BAD_DEBT,
        "names": ("应收账款坏账准备计提", "bad_debt_provision"),
        "monthly": True,
        "periods": ("2026-10", "2026-11"),
        "groupable": False,
        "same_word": False,
    },
    {
        "metric": INVENTORY,
        "names": ("期末库存件数", "sku_inventory_units"),
        "monthly": False,
        "periods": _INVENTORY_DAYS,
        "groupable": False,
        "same_word": False,
    },
)


def _status_for(value: float | None) -> str:
    return "DATA_NOT_READY" if value is None else "READY"


def _baseline_question(
    b: _Builder, spec: dict[str, Any], *, period: str, form: str, name: str, wrapper: int, category: str
) -> None:
    value = b.value(spec["metric"], period)
    b.add(
        block_metric=spec["metric"],
        category=category,
        query=_wrap(form, name, wrapper),
        expected_intent="METRIC_QUERY",
        expected_metric=spec["metric"],
        period=period,
        expected_status=_status_for(value),
        expected_value=value,
    )


def _comparison_question(
    b: _Builder, spec: dict[str, Any], *, period: str, form: str, name: str, wrapper: int
) -> None:
    value = b.value(spec["metric"], period)
    prior_period = "2026-10" if period == "2026-11" else None
    prior = b.value(spec["metric"], prior_period) if prior_period else None
    ratio = (
        round(value / prior - 1.0, 6)
        if value is not None and prior not in (None, 0.0)
        else None
    )
    b.add(
        block_metric=spec["metric"],
        category="TIME_COMPARISON",
        query=_wrap(form + "环比", name, wrapper),
        expected_intent="METRIC_QUERY",
        expected_metric=spec["metric"],
        period=period,
        expected_status=_status_for(value),
        expected_value=value,
        expected_comparison="MOM",
        expected_prior_value=prior,
        expected_comparison_ratio=ratio,
    )


def _drill_question(
    b: _Builder,
    spec: dict[str, Any],
    *,
    period: str,
    form: str,
    knew: str,
    name: str,
    dim: str,
    wrapper: int,
) -> None:
    b.add(
        block_metric=spec["metric"],
        category="DRILL_DOWN",
        query=_wrap(f"{form}{knew}", name, wrapper),
        expected_intent="MULTI_DIM_DRILL_DOWN",
        expected_metric=spec["metric"],
        period=period,
        expected_status="GROUPED",
        expected_group_dim=dim,
        expected_group_values=b.groups(spec["metric"], dim, period),
    )


def _add_metric_block(b: _Builder, spec: dict[str, Any], block_index: int) -> None:
    metric = spec["metric"]
    names = spec["names"]
    periods = spec["periods"]

    # 10 条十月基线：3 个时间面 × 4 个问法（名称轮换）
    if spec["monthly"]:
        for i in range(10):
            form = _OCT_FORMS[i % len(_OCT_FORMS[:3])]
            name = names[i % len(names)]
            _baseline_question(
                b, spec, period="2026-10", form=form, name=name, wrapper=i, category="BASELINE"
            )
    else:
        day_periods = spec.get("days", periods)
        for i in range(10):
            period = day_periods[i % len(day_periods)]
            form_list = _DAY_FORMS.get(period)
            form = (form_list or (period,))[i % 2]
            name = names[i % len(names)]
            _baseline_question(
                b, spec, period=period, form=form, name=name, wrapper=i, category="BASELINE"
            )

    # 8 条十一月/按日基线（财务/桥接指标在未锁账期必须 DATA_NOT_READY）
    if "2026-11" in periods:
        nov_forms = _NOV_FORMS[:2]
        for i in range(8):
            form = nov_forms[i % len(nov_forms)]
            name = names[i % len(names)]
            _baseline_question(b, spec, period="2026-11", form=form, name=name, wrapper=i + 10, category="BASELINE")
    else:
        day_periods = spec.get("days", periods)
        for i in range(8):
            period = day_periods[i % len(day_periods)]
            form_list = _DAY_FORMS.get(period)
            form = (form_list or (period,))[i % 2]
            name = names[i % len(names)]
            _baseline_question(b, spec, period=period, form=form, name=name, wrapper=i + 10, category="BASELINE")

    # 3 条时间对比（环比），按日指标本身无环比语义 → 用额外基线替代
    if "2026-11" in periods:
        for i, period in enumerate(("2026-10", "2026-11", "2026-10")):
            form = (_OCT_FORMS if period == "2026-10" else _NOV_FORMS)[i % 2]
            _comparison_question(b, spec, period=period, form=form, name=names[i % len(names)], wrapper=i + 18)
    else:
        day_periods = spec.get("days", periods)
        for i in range(3):
            period = day_periods[i % len(day_periods)]
            form_list = _DAY_FORMS.get(period)
            form = (form_list or (period,))[i % 2]
            _baseline_question(
                b, spec, period=period, form=form, name=names[i % len(names)], wrapper=i + 18, category="BASELINE"
            )

    # 7 条填充：可钻取指标走 4 条真实分组；净收入同名指标补 2 条歧义问法
    fill: list[str] = []
    if spec["groupable"]:
        if metric == SALES:
            for period in ("2026-10", "2026-11"):
                for dim, knew in ((GROUP_REGION, "各销售大区"), (GROUP_INDUSTRY, "按行业拆分")):
                    _drill_question(
                        b,
                        spec,
                        period=period,
                        form=("2026年10月" if period == "2026-10" else "2026年11月"),
                        knew=knew,
                        name="销售净收入",
                        dim=dim,
                        wrapper=len(fill),
                    )
                    fill.append(f"{period}:{dim}")
        else:  # PAYMENT：仅十月有回款事实
            for dim, knew in (
                (GROUP_REGION, "各销售大区"),
                (GROUP_INDUSTRY, "按行业拆分"),
                (GROUP_REGION, "按销售大区"),
                (GROUP_INDUSTRY, "按一级行业"),
            ):
                _drill_question(
                    b, spec, period="2026-10", form="2026年10月", knew=knew, name="客户回款额", dim=dim, wrapper=len(fill)
                )
                fill.append(f"2026-10:{dim}")

    if spec["same_word"]:
        for query in _SAME_WORD_QUERIES[metric]:
            b.add(
                block_metric=metric,
                category="SAME_WORD_AMBIGUITY",
                query=query,
                expected_intent="METRIC_QUERY",
                expected_gate="REQUIRE_USER_CLARIFICATION",
                expected_reason="CROSS_DOMAIN_AMBIGUITY",
                expected_metric=None,
                period=None,
                expected_status="CLARIFY",
            )
            fill.append(f"same-word:{query}")

    extra_index = 0
    while len(fill) < 7:
        if "2026-11" in periods and extra_index % 2 == 1:
            period = "2026-11"
            form = _NOV_FORMS[extra_index % len(_NOV_FORMS)]
        elif "2026-11" in periods:
            period = "2026-10"
            form = _OCT_FORMS[extra_index % len(_OCT_FORMS)]
        else:
            day_periods = spec.get("days", periods)
            period = day_periods[extra_index % len(day_periods)]
            form_list = _DAY_FORMS.get(period)
            form = (form_list or (period,))[extra_index % 2]
        _baseline_question(
            b,
            spec,
            period=period,
            form=form,
            name=names[extra_index % len(names)],
            wrapper=extra_index + 25,
            category="BASELINE",
        )
        fill.append(f"extra:{extra_index}")
        extra_index += 1

    # 1 条引导式发现 + 1 条 What-If（覆盖第 4 类意图）
    b.add(
        block_metric=metric,
        category="GUIDED",
        query=_GUIDED_QUESTIONS[block_index],
        expected_intent="GUIDED_DISCOVERY",
        expected_gate="OUT_OF_SCOPE_GUIDED",
        expected_reason="UNMODELED_METRIC_DISCOVERY",
        expected_metric=None,
        period=None,
        expected_status="GUIDED",
    )
    b.add(
        block_metric=metric,
        category="WHAT_IF",
        query=_WHAT_IF_QUESTIONS[block_index],
        expected_intent="WHAT_IF_WEIGHT_SIMULATION",
        expected_metric=HEALTH,
        period=None,
        expected_status="STRUCTURE_ONLY",
        clarification_answers={"threshold_value": 60},
    )


def build_l2_eval(oracle: dict[str, Any] | None = None) -> dict[str, Any]:
    oracle = oracle or build_oracle()
    builder = _Builder(oracle)
    for index, spec in enumerate(_SPECS):
        _add_metric_block(builder, spec, index)
    questions = builder.questions
    if len(questions) != 300:
        raise AssertionError(f"L2 评测集必须恰为 300 条，实际 {len(questions)}")
    metric_counts: dict[str, int] = {}
    for question in questions:
        metric_counts[question["block_metric"]] = metric_counts.get(question["block_metric"], 0) + 1
    if any(count != 30 for count in metric_counts.values()):
        raise AssertionError(f"每个 TIER_A 指标必须恰好 30 条，实际 {metric_counts}")
    return {
        "schema_version": "1.0",
        "reference_date": REFERENCE_DATE,
        "oracle_rng_seed": oracle["rng_seed"],
        "total": len(questions),
        "metric_counts": metric_counts,
        "questions": questions,
    }


def write_l2_eval(path: Path, oracle: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = build_l2_eval(oracle)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


__all__ = ["build_l2_eval", "write_l2_eval"]


def _main() -> int:
    from services.core.config import repo_root

    path = repo_root() / "tests" / "fixtures" / "l2_eval_questions.json"
    payload = write_l2_eval(path)
    print(f"l2 eval -> {path} (total={payload['total']})")
    print(json.dumps(payload["metric_counts"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
