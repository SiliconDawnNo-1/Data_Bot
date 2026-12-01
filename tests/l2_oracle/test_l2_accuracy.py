"""M7 终局验收：L2 300 条分层独立 Oracle 准确率评测。

硬门禁（roadmap Milestone 7）：

- 10 个 TIER_A 认证指标 × 30 条问法，覆盖 4 类意图、同词异义、时间对比、未锁账与 What-If；
- 输出 ``metric × intent`` 准确率矩阵与 Wilson 95% 置信下界；
- **Wilson 下界 >= 95.0%** 才允许合入。

运行: ``uv run pytest tests/l2_oracle/test_l2_accuracy.py -m cambrix``
"""

from __future__ import annotations

import json

import pytest
from services.core.config import guardrails, repo_root
from services.core.execution_gateway import ExecutionGateway
from services.core.intent_engine import IntentEngine
from services.core.semantic_compiler import SemanticCompiler, default_catalog

from tests.l2_oracle.l2_harness import L2Evaluator, load_eval_payload, load_oracle
from tests.support import all_scope_user

pytestmark = [pytest.mark.cambrix, pytest.mark.l2]

WILSON_GATE = 0.95


@pytest.fixture
async def evaluator():
    catalog = default_catalog()
    gateway = ExecutionGateway(catalog=catalog, config=guardrails())
    await gateway.cache.clear_namespace()
    evaluator = L2Evaluator(
        intent_engine=IntentEngine(use_llm=False),
        compiler=SemanticCompiler(catalog=catalog),
        gateway=gateway,
        security=all_scope_user(),
    )
    try:
        yield evaluator
    finally:
        await gateway.aclose()


async def test_l2_300_question_wilson_lower_bound(evaluator) -> None:
    payload = load_eval_payload()
    assert payload["total"] == 300
    assert set(payload["metric_counts"].values()) == {30}
    assert len(set(payload["metric_counts"])) == 10

    report = await evaluator.evaluate_all(payload)
    rendered = json.dumps(report.to_json(), ensure_ascii=False, indent=2)

    report_path = repo_root() / "artifacts" / "l2" / "l2_accuracy_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(rendered, encoding="utf-8")

    print("\nL2 metric × intent accuracy matrix:")
    for metric, cells in report.matrix.items():
        for intent, counts in cells.items():
            print(f"  {metric} | {intent}: {counts['pass']}/{counts['total']}")
    print(
        f"\nL2 total={report.passed}/{report.total} "
        f"accuracy={report.accuracy:.4%} Wilson95={report.wilson_lower_bound:.4%}"
    )

    if report.failures:
        print("\nL2 failure samples:")
        for outcome in report.failures[:20]:
            print(f"  {outcome.question_id} [{outcome.category}] {outcome.failures}")

    assert report.wilson_lower_bound >= WILSON_GATE, (
        f"Wilson 95% 下界 {report.wilson_lower_bound:.4%} < {WILSON_GATE:.2%}；"
        f"失败 {len(report.failures)} 条，详见 {report_path}"
    )


async def test_l2_matrix_covers_all_four_intents_and_oracle_traps() -> None:
    """矩阵必须真实覆盖 4 类意图与同词异义/未锁账/时间对比，防止数据集退化。"""

    payload = load_eval_payload()
    oracle = load_oracle()
    categories = {question["category"] for question in payload["questions"]}
    intents = {question["expected_intent"] for question in payload["questions"]}
    assert {
        "BASELINE",
        "TIME_COMPARISON",
        "DRILL_DOWN",
        "WHAT_IF",
        "GUIDED",
        "SAME_WORD_AMBIGUITY",
    } <= categories
    assert {
        "METRIC_QUERY",
        "MULTI_DIM_DRILL_DOWN",
        "WHAT_IF_WEIGHT_SIMULATION",
        "GUIDED_DISCOVERY",
    } <= intents

    unlocked = [
        question
        for question in payload["questions"]
        if question["expected_status"] == "DATA_NOT_READY"
    ]
    assert unlocked, "必须包含未锁账 ABSTAIN_NULL 问法"
    for question in unlocked:
        assert question["expected_value"] is None
        assert question["expected_metric"] in oracle["metrics"]
        assert oracle["metrics"][question["expected_metric"]].get("2026-11") is None
    time_comparison = [q for q in payload["questions"] if q["expected_comparison"] == "MOM"]
    assert time_comparison, "必须包含环比时间对比问法"
    same_word = [q for q in payload["questions"] if q["category"] == "SAME_WORD_AMBIGUITY"]
    assert len(same_word) >= 6, "三类同名净收入口径必须都有歧义问法"
    drill = [q for q in payload["questions"] if q["category"] == "DRILL_DOWN"]
    assert len(drill) >= 8 and all(q["expected_group_values"] for q in drill)
