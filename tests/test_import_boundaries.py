"""Guard against heavy optional imports leaking into the startup path.

Every optional dependency imported at module scope is paid for by every user at
startup, even when the feature is never enabled. #11370 lists the measured cost;
these tests pin the specific places where a heavy module is imported at module
scope today, so that the list cannot grow unnoticed and so that fixing one of
them turns the matching case red (``strict=True``), forcing the marker to be
removed.

The check is static (AST, no subprocess), so it costs milliseconds on every
platform.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1] / "astrbot"

# (relative path under astrbot/, imported name that should not be imported at module scope)
KNOWN_LEAKS = [
    ("core/agent/tool.py", "mcp"),
    ("core/agent/hooks.py", "mcp"),
    ("core/knowledge_base/retrieval/tokenizer.py", "jieba"),
    (
        "core/knowledge_base/parsers/__init__.py",
        "pdf_parser",
    ),  # re-exports PDFParser, which imports pypdf
    ("core/pipeline/process_stage/method/agent_sub_stages/third_party.py", "dashscope"),
    ("core/pipeline/process_stage/method/agent_sub_stages/third_party.py", "deerflow"),
]


def _module_scope_imports(path: Path) -> set[str]:
    """Names imported at module scope, ignoring guarded blocks.

    ``if TYPE_CHECKING:`` and ``try/except ImportError:`` blocks are skipped:
    the first never runs, the second is the accepted way to declare an optional
    dependency without paying for it.

    Args:
        path: File to parse.

    Returns:
        The set of imported root names, for example ``{"mcp", "jieba"}``.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.If, ast.Try)):
            continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            names.update((node.module or "").split("."))
            names.update(alias.name for alias in node.names)
    names.discard("")
    return names


@pytest.mark.parametrize(("relpath", "name"), KNOWN_LEAKS)
@pytest.mark.xfail(
    strict=True,
    reason="Known leak, measured in #11370. Remove this marker together with the fix.",
)
def test_heavy_module_is_not_imported_at_module_scope(relpath: str, name: str) -> None:
    """The named module must not be imported when the file is imported.

    Args:
        relpath: File to inspect, relative to ``astrbot/``.
        name: Root module name that must not appear in module-scope imports.

    Returns:
        None. Asserts instead.
    """
    path = SRC_ROOT / relpath
    assert path.is_file(), f"guard is stale: {relpath} no longer exists"

    imported = _module_scope_imports(path)
    assert name not in imported, (
        f"{relpath} imports {name!r} at module scope; "
        "move it inside the function that needs it (see #11370)"
    )
