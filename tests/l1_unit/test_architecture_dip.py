"""架构不变量：Core 严禁反向依赖 Extensions（DIP 红线，见 CLAUDE.md 第 2 条）。

静态 AST 扫描 ``services/core/**/*.py``，一旦出现 ``services.extensions`` 导入即失败。
"""

from __future__ import annotations

import ast
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[2] / "services" / "core"
FORBIDDEN_PREFIX = "services.extensions"


def _iter_core_modules() -> list[Path]:
    return sorted(p for p in CORE_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def _iter_imported_modules(tree: ast.AST) -> list[tuple[int, str]]:
    imported: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.module is None:  # 相对导入
                continue
            imported.append((node.lineno, node.module))
            if node.level == 0 and node.module == "services":
                for alias in node.names:
                    imported.append((node.lineno, f"services.{alias.name}"))
    return imported


def test_core_never_imports_extensions() -> None:
    violations: list[str] = []
    for path in _iter_core_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, module in _iter_imported_modules(tree):
            if module == FORBIDDEN_PREFIX or module.startswith(FORBIDDEN_PREFIX + "."):
                violations.append(f"{path.relative_to(CORE_DIR.parents[1])}:{lineno} imports {module}")
    assert not violations, "Core 反向依赖 Extensions（违反 DIP 红线）:\n" + "\n".join(violations)


def test_extensions_may_depend_on_core_spi_only() -> None:
    """Extensions 只允许依赖 core.spi / contracts；不得直接 import core 内部实现模块。"""
    ext_dir = CORE_DIR.parent / "extensions"
    allowed_core_prefixes = ("services.core.spi",)
    violations: list[str] = []
    for path in sorted(p for p in ext_dir.rglob("*.py") if "__pycache__" not in p.parts):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, module in _iter_imported_modules(tree):
            if not module.startswith("services.core"):
                continue
            if not module.startswith(allowed_core_prefixes) and module != "services.core":
                violations.append(f"{path.name}:{lineno} imports {module}")
    assert not violations, "Extensions 依赖了 Core 内部实现（应只依赖 SPI）:\n" + "\n".join(violations)
