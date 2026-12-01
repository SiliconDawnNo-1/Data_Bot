"""C3 语义编译器（单趟 SQLGlot IR）+ C4 Gate 1/2 静态栅栏。

注意：``compiler`` 采用 PEP 562 惰性导出，避免 ``verification_harness`` 与
``semantic_compiler`` 的包级循环 import（M4 网关可能先 import 任意一侧）。
"""

from .catalog import CatalogError, SemanticCatalog, default_catalog, resolve_physical_table
from .models import (
    CompiledBundle,
    CompileInput,
    MaterializationCandidate,
    MetricReadiness,
    PruningDecision,
    canonical_dsl_hash,
)
from .pruning import decide_materializations
from .readiness import (
    InMemoryReadiness,
    PartitionState,
    check_metric_readiness,
    derive_partition_plan,
    seed_readiness_snapshot,
)

_LAZY_COMPILER_EXPORTS = {"CompileRejected", "SemanticCompiler"}


def __getattr__(name: str):
    if name in _LAZY_COMPILER_EXPORTS:
        from importlib import import_module

        compiler_module = import_module(f"{__name__}.compiler")
        value = getattr(compiler_module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "CatalogError",
    "CompileInput",
    "CompileRejected",
    "CompiledBundle",
    "InMemoryReadiness",
    "MaterializationCandidate",
    "MetricReadiness",
    "PartitionState",
    "PruningDecision",
    "SemanticCatalog",
    "SemanticCompiler",
    "canonical_dsl_hash",
    "check_metric_readiness",
    "decide_materializations",
    "default_catalog",
    "derive_partition_plan",
    "resolve_physical_table",
    "seed_readiness_snapshot",
]
