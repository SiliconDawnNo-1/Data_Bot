"""L2 300 条独立 Oracle 评测内核（意图 → 编译 → 执行 → 与 seed 真值对账）。

该模块不写任何业务公式：期望值 100% 来自 ``databot_seed.oracle`` 的内存源数据；
执行路径与在线问数完全一致（``IntentEngine`` → ``CompileInput.from_pipeline`` →
``SemanticCompiler`` → ``ExecutionGateway``），绝不旁路 Gate / RLS / QCRG。
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from contracts.security import UserSecurityContext
from databot_seed.l2_eval import build_l2_eval
from services.core.config import repo_root
from services.core.execution_gateway import ExecutionGateway
from services.core.intent_engine import IntentEngine, IntentRequest
from services.core.semantic_compiler import CompileInput, SemanticCompiler

_FIXTURE = repo_root() / "tests" / "fixtures" / "l2_eval_questions.json"
_ORACLE = repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json"
_TOL = 0.01


def load_eval_payload(path: Path | None = None) -> dict[str, Any]:
    """读取评测集；缺失时由确定性 seed 工厂重放生成（不依赖 Data_Bot 运行时）。"""
    payload_path = path or _FIXTURE
    if not payload_path.exists():
        payload = build_l2_eval()
        payload_path.parent.mkdir(parents=True, exist_ok=True)
        payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload
    return json.loads(payload_path.read_text(encoding="utf-8"))


def load_oracle(path: Path | None = None) -> dict[str, Any]:
    oracle_path = path or _ORACLE
    if not oracle_path.exists():
        raise FileNotFoundError(
            f"缺少独立 Oracle {oracle_path}；请先运行 `uv run python -m databot_seed --dry-run`"
        )
    return json.loads(oracle_path.read_text(encoding="utf-8"))


@dataclass
class QuestionOutcome:
    question_id: str
    block_metric: str
    category: str
    expected_intent: str
    expected_metric: str | None
    passed: bool
    failures: list[str] = field(default_factory=list)


@dataclass
class L2Report:
    total: int
    passed: int
    failures: list[QuestionOutcome]
    matrix: dict[str, dict[str, dict[str, int]]]

    @property
    def accuracy(self) -> float:
        return self.passed / self.total if self.total else 1.0

    @property
    def wilson_lower_bound(self) -> float:
        return wilson_lower_bound(self.passed, self.total)

    def to_json(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "passed": self.passed,
            "accuracy": round(self.accuracy, 6),
            "wilson_lower_bound_95": round(self.wilson_lower_bound, 6),
            "matrix": self.matrix,
            "failures": [
                {
                    "id": outcome.question_id,
                    "block_metric": outcome.block_metric,
                    "category": outcome.category,
                    "expected_intent": outcome.expected_intent,
                    "expected_metric": outcome.expected_metric,
                    "failures": outcome.failures,
                }
                for outcome in self.failures
            ],
        }


def wilson_lower_bound(successes: int, total: int, z: float = 1.959963984540054) -> float:
    """Wilson 95% 二项置信区间下界（空样本视为 1.0，避免除零）。"""
    if total <= 0:
        return 1.0
    p = successes / total
    denominator = 1.0 + z * z / total
    centre = p + z * z / (2.0 * total)
    margin = z * math.sqrt(p * (1.0 - p) / total + z * z / (4.0 * total * total))
    return max(0.0, (centre - margin) / denominator)


def _close(actual: Any, expected: Any) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    try:
        return abs(float(actual) - float(expected)) <= max(_TOL, abs(float(expected)) * 1e-9)
    except (TypeError, ValueError):
        return False


def _close_ratio(actual: Any, expected: Any) -> bool:
    if actual is None or expected is None:
        return False
    try:
        return abs(float(actual) - float(expected)) <= max(1e-6, abs(float(expected)) * 1e-6)
    except (TypeError, ValueError):
        return False


def _plan_metric(plan: Any) -> str | None:
    if hasattr(plan, "target_metric_uri"):
        return str(plan.target_metric_uri)
    metrics = getattr(plan, "locked_metrics", ())
    if len(metrics) == 1:
        return str(metrics[0])
    return None


def _value_column(columns: tuple[str, ...], *, status: bool = False) -> str | None:
    prefix = "metric_status_" if status else "value_"
    return next((name for name in columns if name.startswith(prefix)), None)


class L2Evaluator:
    def __init__(
        self,
        *,
        intent_engine: IntentEngine,
        compiler: SemanticCompiler,
        gateway: ExecutionGateway,
        security: UserSecurityContext,
    ) -> None:
        self._intent = intent_engine
        self._compiler = compiler
        self._gateway = gateway
        self._security = security

    async def evaluate_all(self, payload: dict[str, Any]) -> L2Report:
        reference = date.fromisoformat(payload["reference_date"])
        outcomes: list[QuestionOutcome] = []
        for question in payload["questions"]:
            outcomes.append(await self._evaluate_one(question, reference))
        return L2Report(
            total=len(outcomes),
            passed=sum(1 for outcome in outcomes if outcome.passed),
            failures=[outcome for outcome in outcomes if not outcome.passed],
            matrix=_build_matrix(outcomes),
        )

    async def _evaluate_one(self, question: dict[str, Any], reference: date) -> QuestionOutcome:
        outcome = QuestionOutcome(
            question_id=question["id"],
            block_metric=question["block_metric"],
            category=question["category"],
            expected_intent=question["expected_intent"],
            expected_metric=question["expected_metric"],
            passed=True,
        )

        def fail(message: str) -> None:
            outcome.passed = False
            outcome.failures.append(message)

        try:
            pipeline = await self._intent.run(
                IntentRequest(
                    trace_id=f"l2-{question['id']}-trace",
                    query=question["query"],
                    security=self._security,
                    reference_date=reference,
                    clarification_answers=question.get("clarification_answers") or {},
                )
            )
        except Exception as exc:  # noqa: BLE001 - 评测必须记录而非中断整批
            fail(f"intent_error:{type(exc).__name__}:{exc}")
            return outcome

        gate = pipeline.step4_disambiguation_gate
        expected_status = question["expected_status"]

        if expected_status == "CLARIFY":
            if gate.gate_decision != "REQUIRE_USER_CLARIFICATION":
                fail(f"gate={gate.gate_decision} expected=REQUIRE_USER_CLARIFICATION")
            reason = gate.clarification_card_payload.reason_code if gate.clarification_card_payload else None
            if question["expected_reason"] and reason != question["expected_reason"]:
                fail(f"reason={reason} expected={question['expected_reason']}")
            return outcome

        if expected_status == "GUIDED":
            if gate.gate_decision != "OUT_OF_SCOPE_GUIDED":
                fail(f"gate={gate.gate_decision} expected=OUT_OF_SCOPE_GUIDED")
            reason = gate.guided_fallback_payload.fallback_reason if gate.guided_fallback_payload else None
            if question["expected_reason"] and reason != question["expected_reason"]:
                fail(f"reason={reason} expected={question['expected_reason']}")
            if gate.guided_fallback_payload is None or not gate.guided_fallback_payload.recommended_alternatives:
                fail("guided alternatives empty")
            return outcome

        if gate.gate_decision != "AUTO_LOCKED":
            card = gate.clarification_card_payload
            fail(f"gate={gate.gate_decision} reason={getattr(card, 'reason_code', None)}")
            return outcome
        actual_intent = pipeline.step2_intent_slots.primary_intent
        if actual_intent != question["expected_intent"]:
            fail(f"intent={actual_intent} expected={question['expected_intent']}")

        plan = pipeline.step5_canonical_dsl
        if plan is None:
            fail("plan is None despite AUTO_LOCKED")
            return outcome
        actual_metric = _plan_metric(plan)
        if actual_metric != question["expected_metric"]:
            fail(f"metric={actual_metric} expected={question['expected_metric']}")

        if question["expected_start"] is not None:
            bindings = list(plan.per_metric_time)
            if not bindings:
                fail("no time binding")
            else:
                binding = bindings[0]
                if binding.start_date != question["expected_start"] or binding.end_date != question["expected_end"]:
                    fail(
                        f"time={binding.start_date}..{binding.end_date} "
                        f"expected={question['expected_start']}..{question['expected_end']}"
                    )
                if binding.comparison_offset != question["expected_comparison"]:
                    fail(
                        f"comparison={binding.comparison_offset} expected={question['expected_comparison']}"
                    )

        if expected_status == "STRUCTURE_ONLY":
            self._check_structure(plan, question, fail)
            return outcome

        try:
            bundle = self._compiler.compile(CompileInput.from_pipeline(pipeline))
            result = await self._gateway.execute(
                bundle, security=self._security, trace_id=f"l2-{question['id']}-exec"
            )
        except Exception as exc:  # noqa: BLE001
            fail(f"execute_error:{type(exc).__name__}:{exc}")
            return outcome

        if expected_status == "GROUPED":
            self._check_groups(result, question, fail)
        else:
            self._check_scalar(result, question, fail)
        return outcome

    @staticmethod
    def _check_structure(plan: Any, question: dict[str, Any], fail) -> None:
        if plan.plan_type != "WHAT_IF_SIMULATION_PLAN":
            fail(f"plan_type={plan.plan_type} expected=WHAT_IF_SIMULATION_PLAN")
        overrides = getattr(plan, "weight_overrides", ())
        if not overrides or not any(_close(item.target_value, 0.4) for item in overrides):
            fail(f"weight_overrides={overrides} expected one target 0.4")
        counterfactual = getattr(plan, "counterfactual_spec", None)
        if counterfactual is None or not _close(counterfactual.threshold_value, 60.0):
            fail(f"counterfactual={counterfactual} expected threshold 60")

    @staticmethod
    def _check_scalar(result: Any, question: dict[str, Any], fail) -> None:
        columns = tuple(result.columns)
        value_col = _value_column(columns)
        status_col = _value_column(columns, status=True)
        if value_col is None:
            fail(f"columns={columns}")
            return
        value_pos = columns.index(value_col)
        status_pos = columns.index(status_col) if status_col is not None else None
        rows = [row for row in result.rows if row[0] == question["expected_metric"]]
        if not rows:
            fail(f"no row for {question['expected_metric']}: {result.rows}")
            return
        value = rows[0][value_pos]
        if question["expected_status"] == "DATA_NOT_READY":
            if value is not None:
                fail(f"value={value} expected NULL (DATA_NOT_READY)")
            if status_pos is not None and rows[0][status_pos] != "DATA_NOT_READY":
                fail(f"status={rows[0][status_pos]} expected=DATA_NOT_READY")
            return
        if value is None:
            fail("value is NULL but expected numeric")
            return
        if not _close(value, question["expected_value"]):
            fail(f"value={value} expected={question['expected_value']}")
        if question.get("expected_prior_value") is not None:
            prior_col = next((name for name in columns if name.startswith("prior_value_")), None)
            ratio_col = next((name for name in columns if name.startswith("comparison_ratio_")), None)
            if prior_col is None or ratio_col is None:
                fail(f"missing comparison columns: {columns}")
                return
            prior = rows[0][columns.index(prior_col)]
            ratio = rows[0][columns.index(ratio_col)]
            if not _close(prior, question["expected_prior_value"]):
                fail(f"prior_value={prior} expected={question['expected_prior_value']}")
            if not _close_ratio(ratio, question["expected_comparison_ratio"]):
                fail(f"comparison_ratio={ratio} expected={question['expected_comparison_ratio']}")

    @staticmethod
    def _check_groups(result: Any, question: dict[str, Any], fail) -> None:
        columns = tuple(result.columns)
        if len(columns) < 2:
            fail(f"columns={columns}")
            return
        expected = question["expected_group_values"] or {}
        actual = {str(row[0]): row[1] for row in result.rows}
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        if missing:
            fail(f"missing groups={missing}")
        if extra:
            fail(f"unexpected groups={extra}")
        for key in sorted(set(expected) & set(actual)):
            if not _close(actual[key], expected[key]):
                fail(f"group[{key}]={actual[key]} expected={expected[key]}")


def _build_matrix(outcomes: list[QuestionOutcome]) -> dict[str, dict[str, dict[str, int]]]:
    matrix: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"pass": 0, "total": 0}))
    for outcome in outcomes:
        row = outcome.expected_metric or (
            "AMBIGUITY" if outcome.category == "SAME_WORD_AMBIGUITY" else "GUIDED_OR_STRUCTURE"
        )
        cell = matrix[row][outcome.expected_intent]
        cell["total"] += 1
        if outcome.passed:
            cell["pass"] += 1
    return {row: dict(cells) for row, cells in sorted(matrix.items())}


__all__ = [
    "L2Evaluator",
    "L2Report",
    "QuestionOutcome",
    "load_eval_payload",
    "load_oracle",
    "wilson_lower_bound",
]
