"""Gate 2：编译后 AST 静态栅栏（RT-07 / RT-10③ / RT-13 / RT-14 安全不变量的最后一道网）。

校验项（任一失败即整体拒绝）：
1. 每个事实表分区列都存在谓词（防全表扫）；
2. ``mandatory_filters`` 列 100% 出现在 WHERE；
3. RLS 占位符只允许出现在 **FROM/JOIN 内层子查询**，严禁泄漏到外层 WHERE（防破坏 LEFT JOIN）；
4. 可空事实列必须被 ``COALESCE`` 包裹（防 NULL 减法吞噬）；
5. 反连接必须是 ``NOT EXISTS`` 形态（防 ``!=`` 静默丢行）；
6. 半可加列禁止跨期 ``SUM``（必须期末快照）；
7. 任何未通过的变异 AST 返回稳定错误码，供 API 映射。
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from pydantic import BaseModel, ConfigDict
from sqlglot import exp


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GateViolation(_Model):
    code: str
    message: str


class GateReport(_Model):
    ok: bool
    violations: tuple[GateViolation, ...] = ()
    checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Gate2Expectations:
    rls_placeholder_names: tuple[str, ...] = ()
    mandatory_filter_columns: tuple[str, ...] = ()
    partition_columns: tuple[str, ...] = ()
    nullable_columns: frozenset[str] = frozenset()
    anti_join_columns: tuple[str, ...] = ()
    anti_join_event_columns: tuple[str, ...] = ()
    semi_additive_columns: tuple[str, ...] = ()


def _column_names_in_where(ast: exp.Expression) -> set[str]:
    names: set[str] = set()
    for column in ast.find_all(exp.Column):
        node = column
        while node is not None:
            if isinstance(node, (exp.Where, exp.Having)):
                names.add(column.name)
                break
            node = node.parent
    return names


def _nearest_select(node: exp.Expression) -> exp.Select | None:
    current = node.parent
    while current is not None:
        if isinstance(current, exp.Select):
            return current
        current = current.parent
    return None


def _in_from_subquery(node: exp.Expression) -> bool:
    """RLS 安全位置：占位符位于任意一层 FROM/JOIN 派生表内部（含其 WHERE 的嵌套子查询）。"""
    current = node
    while current.parent is not None:
        current = current.parent
        if (
            isinstance(current, exp.Select)
            and isinstance(current.parent, exp.Subquery)
            and isinstance(current.parent.parent, (exp.From, exp.Join))
        ):
            return True
    return False


def _sums_over(ast: exp.Expression, column: str) -> list[exp.Sum]:
    found: list[exp.Sum] = []
    for sum_node in ast.find_all(exp.Sum):
        if any(col.name == column for col in sum_node.find_all(exp.Column)):
            found.append(sum_node)
    return found


def _has_single_value_predicate(ast: exp.Expression, column: str) -> bool:
    return any(
        isinstance(eq.left, exp.Column) and eq.left.name == column for eq in ast.find_all(exp.EQ)
    )


def verify_compiled_sql(
    sql: str, *, dialect: str = "doris", expectations: Gate2Expectations
) -> GateReport:
    violations: list[GateViolation] = []
    checks: list[str] = []
    try:
        ast = sqlglot.parse_one(sql, read=dialect)
    except Exception as exc:  # pragma: no cover - sqlglot 版本差异兜底
        return GateReport(
            ok=False,
            violations=(GateViolation(code="ERR_SQL_UNPARSEABLE", message=str(exc)),),
            checks=(),
        )

    where_columns = _column_names_in_where(ast)

    for column in expectations.partition_columns:
        if column not in where_columns:
            violations.append(
                GateViolation(
                    code="ERR_MISSING_PARTITION_PREDICATE",
                    message=f"分区列 {column} 缺少 WHERE 谓词，存在全表扫描风险",
                )
            )
        else:
            checks.append(f"partition:{column}")

    for column in expectations.mandatory_filter_columns:
        if column not in where_columns:
            violations.append(
                GateViolation(
                    code="ERR_MANDATORY_FILTER_MISSING",
                    message=f"mandatory filter 列 {column} 被篡改/移除",
                )
            )
        else:
            checks.append(f"mandatory:{column}")

    for name in expectations.rls_placeholder_names:
        placeholders = [p for p in ast.find_all(exp.Placeholder) if p.name == name]
        if not placeholders:
            violations.append(
                GateViolation(code="ERR_RLS_PREDICATE_REMOVED", message=f"RLS 占位符 {name} 被移除")
            )
            continue
        for placeholder in placeholders:
            if not _in_from_subquery(placeholder):
                violations.append(
                    GateViolation(
                        code="ERR_RLS_OUTER_WHERE_LEAK",
                        message=f"RLS 占位符 {name} 出现在顶层 WHERE，可能破坏 LEFT JOIN 语义",
                    )
                )
                break
        else:
            checks.append(f"rls-inner:{name}")

    for column in expectations.nullable_columns:
        for column_node in ast.find_all(exp.Column):
            if column_node.name != column:
                continue
            ancestor = column_node.parent
            guarded = False
            while ancestor is not None and not isinstance(ancestor, exp.Select):
                if isinstance(ancestor, exp.Coalesce):
                    guarded = True
                    break
                ancestor = ancestor.parent
            if not guarded:
                violations.append(
                    GateViolation(
                        code="ERR_NULLABLE_COLUMN_WITHOUT_COALESCE",
                        message=f"可空列 {column} 未包裹 COALESCE，存在 NULL 吞噬风险",
                    )
                )
                break
        else:
            checks.append(f"coalesce:{column}")

    if expectations.anti_join_columns:
        exists = any(isinstance(node, exp.Not) and isinstance(node.this, exp.Exists) for node in ast.walk())
        if not exists:
            violations.append(
                GateViolation(
                    code="ERR_ANTI_JOIN_NOT_NOT_EXISTS",
                    message="反连接必须编译为 NOT EXISTS / LEFT ANTI JOIN",
                )
            )
        else:
            checks.append("anti-join:not-exists")
        for column in expectations.anti_join_event_columns:
            for neq in ast.find_all(exp.NEQ):
                for side in (neq.left, neq.right):
                    if isinstance(side, exp.Column) and side.name == column:
                        violations.append(
                            GateViolation(
                                code="ERR_ANTI_JOIN_NEGATED_PREDICATE",
                                message=f"事件列 {column} 使用了 <> 反连接形态，NULL 会静默丢行",
                            )
                        )

    for column in expectations.semi_additive_columns:
        sums = _sums_over(ast, column)
        for _ in sums:
            if not _has_single_value_predicate(ast, "stat_date"):
                violations.append(
                    GateViolation(
                        code="ERR_SEMI_ADDITIVE_CROSS_PERIOD_SUM",
                        message=f"半可加列 {column} 跨期 SUM，必须改用期末快照",
                    )
                )
                break
        else:
            if sums:
                checks.append(f"semi-additive:{column}")

    return GateReport(ok=not violations, violations=tuple(violations), checks=tuple(checks))


__all__ = ["Gate2Expectations", "GateReport", "GateViolation", "verify_compiled_sql"]
