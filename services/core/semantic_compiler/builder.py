"""SQL 文本/参数构造小工具（全部标识符来自已注册目录，用户值一律参数化）。

安全边界：
- **标识符**：只允许来自 ``SemanticCatalog``（Git YAML 真源），编译期白名单校验；
- **用户值**：一律生成 ``:pN`` 命名占位符，绝不做字符串拼接（RT-13 间接注入隔离）；
- **RLS 值**：单独命名 ``:rlsN``，Gate 2 可据此校验其只出现在 FROM 内层子查询。
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

import sqlglot
from sqlglot import exp


class ParamBag:
    def __init__(self, prefix: str = "") -> None:
        self.params: OrderedDict[str, Any] = OrderedDict()
        self._prefix = prefix
        self._seq = 0
        self._rls_seq = 0

    def lit(self, value: Any) -> str:
        if value is None:
            return "NULL"
        name = f"{self._prefix}p{self._seq}"
        self._seq += 1
        self.params[name] = value
        return f":{name}"

    def rls(self, value: Any) -> str:
        name = f"{self._prefix}rls{self._rls_seq}"
        self._rls_seq += 1
        self.params[name] = value
        return f":{name}"

    def literal_list(self, values, *, rls: bool = False) -> str:
        render = self.rls if rls else self.lit
        return ", ".join(render(v) for v in values)


_OPERATOR_SQL = {
    "EQ": "=",
    "NEQ": "<>",
    "GT": ">",
    "GTE": ">=",
    "LT": "<",
    "LTE": "<=",
}


def comparison_sql(column: str, operator: str, value: Any, params: ParamBag) -> str:
    if operator in _OPERATOR_SQL:
        if value is None:
            if operator == "EQ":
                return f"{column} IS NULL"
            if operator == "NEQ":
                return f"{column} IS NOT NULL"
        return f"{column} {_OPERATOR_SQL[operator]} {params.lit(value)}"
    if operator == "IN":
        values = value if isinstance(value, (list, tuple)) else [value]
        return f"{column} IN ({params.literal_list(values)})"
    if operator == "NOT_IN":
        values = value if isinstance(value, (list, tuple)) else [value]
        return f"{column} NOT IN ({params.literal_list(values)})"
    if operator == "BETWEEN":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError("BETWEEN 必须携带两个边界值")
        return f"{column} BETWEEN {params.lit(value[0])} AND {params.lit(value[1])}"
    if operator == "IS_NULL":
        return f"{column} IS NULL"
    if operator == "IS_NOT_NULL":
        return f"{column} IS NOT NULL"
    raise ValueError(f"不支持的比较运算符: {operator}")


def ontology_filter_sql(node: dict, resolve_column, params: ParamBag) -> str:
    """把 Git YAML 中的 ``mandatory_filters_json`` 结构编译为谓词。"""
    node_type = node.get("node_type")
    if node_type == "AND":
        children = [ontology_filter_sql(c, resolve_column, params) for c in node.get("children", [])]
        return " AND ".join(f"({c})" for c in children) if children else "1 = 1"
    if node_type == "OR":
        children = [ontology_filter_sql(c, resolve_column, params) for c in node.get("children", [])]
        return " OR ".join(f"({c})" for c in children) if children else "1 = 0"
    if node_type == "NOT":
        return f"NOT ({ontology_filter_sql(node['child'], resolve_column, params)})"
    if node_type == "COMPARISON":
        column = resolve_column(str(node["col"]))
        value = node.get("value", node.get("values"))
        return comparison_sql(column, str(node["operator"]), value, params)
    raise ValueError(f"不支持的 mandatory filter 节点: {node_type}")


def conditional_aggregate(measure_expression: str, condition_sql: str) -> str:
    """把 ``SUM(xxx)`` 指标表达式改写为 ``SUM(CASE WHEN cond THEN xxx END)``（双期对齐）。"""
    parsed = sqlglot.parse_one(measure_expression, read="doris")
    condition = sqlglot.parse_one(condition_sql, read="doris")
    if isinstance(parsed, exp.Sum):
        rewritten = exp.Sum(this=exp.Case(ifs=[exp.If(this=condition, true=parsed.this)]))
        return rewritten.sql(dialect="doris")
    rewritten = exp.Sum(
        this=exp.Case(ifs=[exp.If(this=condition, true=exp.Paren(this=parsed))])
    )
    return rewritten.sql(dialect="doris")


def render_dialect(sql: str, dialect: str) -> str:
    """规范化为目标方言文本（sqlglot 解析只做语法规范化，不做语义改写）。"""
    rendered = sqlglot.parse_one(sql, read="doris").sql(dialect=dialect)
    if dialect == "clickhouse":
        # ClickHouse 生成器会把命名占位符渲染为 {name: Type}；快照兼容层统一回退为 :name，
        # 保证 AST 可再次解析且占位符与 Doris/MySQL 语义一一对应。
        import re

        rendered = re.sub(r"\{([A-Za-z0-9_]+):[^}]*\}", r":\1", rendered)
    return rendered


def to_dbapi_sql(sql: str, params: dict[str, Any]) -> tuple[str, tuple[Any, ...]]:
    """把 ``:name`` 命名占位符按出现顺序替换为 DB-API ``%s`` 并给出参数元组。"""
    ordered: list[Any] = []
    out: list[str] = []
    index = 0
    while index < len(sql):
        char = sql[index]
        if char == ":" and index + 1 < len(sql) and (sql[index + 1].isalnum() or sql[index + 1] == "_"):
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] == "_"):
                end += 1
            token = sql[index + 1 : end]
            if token in params:
                out.append("%s")
                ordered.append(params[token])
                index = end
                continue
        out.append(char)
        index += 1
    return "".join(out), tuple(ordered)


__all__ = [
    "ParamBag",
    "comparison_sql",
    "conditional_aggregate",
    "ontology_filter_sql",
    "render_dialect",
    "to_dbapi_sql",
]
