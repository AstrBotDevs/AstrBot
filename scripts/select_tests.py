"""Select impacted pytest files for a PR via static Python AST import analysis.

Builds a reverse dependency graph across ``astrbot/`` and ``tests/`` using only
the Python standard library. For ``astrbot/`` modules, only module-scope imports
(excluding ``TYPE_CHECKING`` blocks) are followed so lazy factory dispatchers
like ``ProviderManager`` and ``PlatformManager`` do not collapse every provider
or platform into a single cluster. For ``tests/``, all imports and ``astrbot.*``
patch/importlib string references are traced.

Any uncertain change (shared test fixtures, non-Python assets under ``astrbot/``,
deleted source modules, infra/config files, zero mapped tests for a changed
source module, or high fan-out >= ``--max-ratio``) fails open to the full suite.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import re
from collections import defaultdict, deque
from pathlib import Path

_STR_MODULE_RE = re.compile(r"^astrbot(?:\.[a-zA-Z_][a-zA-Z0-9_]*)+$")

_IGNORED_TOP_LEVEL_GLOBS = (
    "README*.md",
    "CODE_OF_CONDUCT*.md",
    "CONTRIBUTING.md",
    "EULA.md",
    "FIRST_NOTICE*.md",
    "LICENSE",
)

_IGNORED_PREFIXES = (
    "changelogs/",
    "dashboard/",
    ".github/ISSUE_TEMPLATE/",
    ".github/PULL_REQUEST_TEMPLATE",
)

_IGNORED_EXACT = {
    ".github/FUNDING.yml",
    ".github/PROJECT_SYNC.md",
    "tests/test_install_script.py",
    "tests/install_script.Tests.ps1",
    "tests/test_sync_github_project.py",
    "tests/test_project_events.py",
}

_CROSS_LAYER_TEST_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("docs/zh/dev/openapi-scopes.md", ("tests/unit/test_openapi_scope_docs.py",)),
    ("docs/en/dev/openapi-scopes.md", ("tests/unit/test_openapi_scope_docs.py",)),
    (
        "docs/public/openapi.json",
        ("tests/unit/test_openapi_scope_docs.py", "tests/test_fastapi_v1_dashboard.py"),
    ),
    ("docs/zh/use/command.md", ("tests/unit/test_conversation_restart.py",)),
    ("docs/en/use/command.md", ("tests/unit/test_conversation_restart.py",)),
    (
        "dashboard/src/i18n/locales/*/features/command.json",
        ("tests/unit/test_conversation_restart.py",),
    ),
    (
        "dashboard/src/i18n/locales/*/features/config-metadata.json",
        ("tests/unit/test_conversation_restart.py",),
    ),
)


def _match_cross_layer_tests(rel_path: str) -> tuple[str, ...] | None:
    """Return explicit pytest files that validate a cross-layer non-Python repo file.

    Args:
        rel_path: POSIX-style path relative to repository root.

    Returns:
        Tuple of test file paths if ``rel_path`` is covered by a cross-layer rule,
        otherwise None.
    """
    for pattern, targets in _CROSS_LAYER_TEST_RULES:
        if fnmatch.fnmatchcase(rel_path, pattern):
            return targets
    return None


def is_ignored_path(rel_path: str) -> bool:
    """Return whether a repository-relative path should not trigger Tests CI.

    Args:
        rel_path: POSIX-style path relative to repository root.

    Returns:
        True if changes solely to this path can safely skip the Tests workflow.
    """
    if _match_cross_layer_tests(rel_path) is not None:
        return False
    if rel_path in _IGNORED_EXACT:
        return True
    if any(fnmatch.fnmatchcase(rel_path, pat) for pat in _IGNORED_TOP_LEVEL_GLOBS):
        return True
    if rel_path.startswith(_IGNORED_PREFIXES):
        return True
    if rel_path.startswith("docs/"):
        return not rel_path.endswith(".py")
    if rel_path.startswith(".github/workflows/"):
        return rel_path != ".github/workflows/tests.yml"
    return False


def _extract_module_refs(
    file_path: Path,
    cur_mod: str,
    *,
    top_level_only: bool,
) -> set[str]:
    """Extract referenced module dotted names from a Python source file.

    Args:
        file_path: Path to the Python file to parse.
        cur_mod: Dotted module name of ``file_path`` for resolving relative imports.
        top_level_only: When True, skip imports nested inside function/class bodies
            and skip string-literal module references.

    Returns:
        Set of dotted module/symbol names referenced by the file.
    """
    try:
        tree = ast.parse(
            file_path.read_text(encoding="utf-8", errors="ignore"),
            filename=str(file_path),
        )
    except (OSError, SyntaxError):
        return set()

    cur_pkg = (
        cur_mod
        if file_path.name == "__init__.py"
        else ".".join(cur_mod.split(".")[:-1])
    )
    refs: set[str] = set()
    stack: list[list[ast.stmt]] = [tree.body]

    while stack:
        for node in stack.pop():
            if isinstance(node, ast.If):
                is_type_checking = (
                    isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
                ) or (
                    isinstance(node.test, ast.Attribute)
                    and node.test.attr == "TYPE_CHECKING"
                )
                if not is_type_checking:
                    stack.append(node.body)
                    stack.append(node.orelse)
            elif isinstance(
                node,
                (ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While),
            ):
                stack.append(node.body)
                if getattr(node, "orelse", None):
                    stack.append(node.orelse)
                if getattr(node, "finalbody", None):
                    stack.append(node.finalbody)
                if isinstance(node, ast.Try):
                    for handler in node.handlers:
                        stack.append(handler.body)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    stack.append(case.body)
            elif isinstance(node, ast.ClassDef):
                # Class bodies execute at module import time, so always traverse them.
                stack.append(node.body)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not top_level_only:
                    stack.append(node.body)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    refs.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level and cur_pkg:
                    pkg_parts = cur_pkg.split(".")
                    up = node.level - 1
                    prefix = (
                        ".".join(pkg_parts[: len(pkg_parts) - up])
                        if up < len(pkg_parts)
                        else ""
                    )
                    base = f"{prefix}.{base}" if (prefix and base) else (prefix or base)
                if base:
                    refs.add(base)
                    for alias in node.names:
                        if alias.name != "*":
                            refs.add(f"{base}.{alias.name}")

    if not top_level_only:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.startswith("astrbot.")
                and _STR_MODULE_RE.match(node.value)
            ):
                refs.add(node.value)

    return refs


def select_tests(
    repo_root: Path,
    changed_files: list[str],
    *,
    ignored_tests: set[str],
    always_include: list[str],
    max_ratio: float = 0.5,
    force_full: bool = False,
) -> dict[str, object]:
    """Decide whether to skip, selectively run, or fully run pytest for a change set.

    Args:
        repo_root: Root directory of the AstrBot repository.
        changed_files: Repository-relative POSIX paths changed in the PR.
        ignored_tests: Test files excluded from the main pytest workflow.
        always_include: Fast baseline test files to include in every selective run.
        max_ratio: Fan-out threshold above which selection falls back to full suite.
        force_full: Force a full test suite run regardless of changed paths.

    Returns:
        Dictionary containing ``run_tests`` (bool), ``mode`` (``skip`` | ``selective``
        | ``full``), ``targets`` (list[str]), ``selected_count`` (int),
        ``total_count`` (int), and ``reason`` (str).
    """
    normalized = [
        Path(f).as_posix().removeprefix("./") for f in changed_files if f.strip()
    ]

    all_py: list[str] = []
    for base_dir in ("astrbot", "tests"):
        root_dir = repo_root / base_dir
        if root_dir.is_dir():
            for p in sorted(root_dir.rglob("*.py")):
                rel = p.relative_to(repo_root).as_posix()
                if rel not in ignored_tests:
                    all_py.append(rel)

    all_test_files = {
        rel
        for rel in all_py
        if rel.startswith("tests/")
        and (Path(rel).name.startswith("test_") or Path(rel).name.endswith("_test.py"))
    }
    total_count = len(all_test_files)

    if force_full:
        return {
            "run_tests": True,
            "mode": "full",
            "targets": ["./tests"],
            "selected_count": total_count,
            "total_count": total_count,
            "reason": "full suite requested (non-PR event or explicit override)",
        }

    if not normalized:
        return {
            "run_tests": True,
            "mode": "full",
            "targets": ["./tests"],
            "selected_count": total_count,
            "total_count": total_count,
            "reason": "no changed files detected; failing open to full suite",
        }

    relevant = [f for f in normalized if not is_ignored_path(f)]
    if not relevant:
        return {
            "run_tests": False,
            "mode": "skip",
            "targets": [],
            "selected_count": 0,
            "total_count": total_count,
            "reason": "all changed files matched ignored paths",
        }

    # Fail open to full suite for shared infrastructure, non-Python assets, or deleted code.
    changed_astrbot_py: list[str] = []
    changed_test_py: list[str] = []
    cross_layer_selected: set[str] = set()
    for rel in relevant:
        mapped_tests = _match_cross_layer_tests(rel)
        if mapped_tests is not None:
            missing = [t for t in mapped_tests if t not in all_test_files]
            if missing:
                return {
                    "run_tests": True,
                    "mode": "full",
                    "targets": ["./tests"],
                    "selected_count": total_count,
                    "total_count": total_count,
                    "reason": (
                        f"cross-layer target(s) missing for {rel}: {', '.join(missing)}"
                    ),
                }
            cross_layer_selected.update(mapped_tests)
            continue
        if Path(rel).name == "conftest.py" or rel.startswith("tests/fixtures/"):
            return {
                "run_tests": True,
                "mode": "full",
                "targets": ["./tests"],
                "selected_count": total_count,
                "total_count": total_count,
                "reason": f"shared test fixture/config changed: {rel}",
            }
        if not (rel.startswith("astrbot/") or rel.startswith("tests/")):
            return {
                "run_tests": True,
                "mode": "full",
                "targets": ["./tests"],
                "selected_count": total_count,
                "total_count": total_count,
                "reason": f"project/config/workflow file changed: {rel}",
            }
        if not rel.endswith(".py"):
            return {
                "run_tests": True,
                "mode": "full",
                "targets": ["./tests"],
                "selected_count": total_count,
                "total_count": total_count,
                "reason": f"non-Python asset changed: {rel}",
            }
        exists = (repo_root / rel).is_file()
        if rel.startswith("astrbot/"):
            if not exists:
                return {
                    "run_tests": True,
                    "mode": "full",
                    "targets": ["./tests"],
                    "selected_count": total_count,
                    "total_count": total_count,
                    "reason": f"deleted source module: {rel}",
                }
            changed_astrbot_py.append(rel)
        else:
            if not exists:
                test_name = Path(rel).name
                if not (
                    test_name.startswith("test_") or test_name.endswith("_test.py")
                ):
                    return {
                        "run_tests": True,
                        "mode": "full",
                        "targets": ["./tests"],
                        "selected_count": total_count,
                        "total_count": total_count,
                        "reason": f"deleted test helper module: {rel}",
                    }
            else:
                changed_test_py.append(rel)

    # Build dotted-module lookup and reverse dependency graph.
    mod_to_path: dict[str, str] = {}
    path_to_mod: dict[str, str] = {}
    for rel in all_py:
        parts = Path(rel).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mod = ".".join(parts)
        if mod:
            mod_to_path[mod] = rel
            path_to_mod[rel] = mod

    rev_graph: dict[str, set[str]] = defaultdict(set)
    for rel in all_py:
        is_test = rel.startswith("tests/")
        refs = _extract_module_refs(
            repo_root / rel,
            path_to_mod.get(rel, ""),
            top_level_only=not is_test,
        )
        for ref in refs:
            parts = ref.split(".")
            for i in range(len(parts), 0, -1):
                candidate = ".".join(parts[:i])
                target = mod_to_path.get(candidate)
                if target is not None:
                    if target != rel:
                        rev_graph[target].add(rel)
                    break

    # Traverse reverse dependencies per changed source module so an unmapped
    # source file cannot hide behind another mapped file in the same PR.
    bfs_selected: set[str] = {f for f in changed_test_py if f in all_test_files}
    for root_file in changed_astrbot_py + changed_test_py:
        queue: deque[str] = deque([root_file])
        visited: set[str] = {root_file}
        if root_file.startswith("astrbot/") and root_file.endswith("/__init__.py"):
            pkg_prefix = root_file[: -len("__init__.py")]
            for sub in all_py:
                if sub.startswith(pkg_prefix) and sub not in visited:
                    visited.add(sub)
                    queue.append(sub)

        reached_tests: set[str] = {root_file} if root_file in all_test_files else set()
        while queue:
            cur = queue.popleft()
            for nxt in rev_graph.get(cur, ()):
                if nxt == "tests/conftest.py" or nxt.startswith("tests/fixtures/"):
                    return {
                        "run_tests": True,
                        "mode": "full",
                        "targets": ["./tests"],
                        "selected_count": total_count,
                        "total_count": total_count,
                        "reason": (
                            f"changed module {root_file} reaches shared fixture "
                            f"file {nxt}; failing open to full suite"
                        ),
                    }
                if nxt.startswith("tests/") and Path(nxt).name == "conftest.py":
                    nested_prefix = nxt[: -len("conftest.py")]
                    for sub_test in all_test_files:
                        if sub_test.startswith(nested_prefix):
                            reached_tests.add(sub_test)
                if nxt in all_test_files:
                    reached_tests.add(nxt)
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)

        if root_file.startswith("astrbot/") and not reached_tests:
            return {
                "run_tests": True,
                "mode": "full",
                "targets": ["./tests"],
                "selected_count": total_count,
                "total_count": total_count,
                "reason": (
                    f"no statically mapped tests found for changed module: {root_file}"
                ),
            }
        bfs_selected.update(reached_tests)

    selected: set[str] = cross_layer_selected | bfs_selected

    if total_count > 0 and len(selected) >= total_count * max_ratio:
        return {
            "run_tests": True,
            "mode": "full",
            "targets": ["./tests"],
            "selected_count": total_count,
            "total_count": total_count,
            "reason": (
                f"high fan-out ({len(selected)}/{total_count} test files >= "
                f"{int(max_ratio * 100)}%)"
            ),
        }

    for baseline in always_include:
        norm_base = Path(baseline).as_posix().removeprefix("./")
        if norm_base in all_test_files:
            selected.add(norm_base)

    sorted_targets = sorted(selected)
    if not sorted_targets or any(
        any(ch.isspace() for ch in target) for target in sorted_targets
    ):
        return {
            "run_tests": True,
            "mode": "full",
            "targets": ["./tests"],
            "selected_count": total_count,
            "total_count": total_count,
            "reason": "empty or whitespace-containing target set; failing open to full suite",
        }

    return {
        "run_tests": True,
        "mode": "selective",
        "targets": sorted_targets,
        "selected_count": len(sorted_targets),
        "total_count": total_count,
        "reason": f"selected {len(sorted_targets)}/{total_count} impacted test files",
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for selecting pytest targets for CI or local inspection.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code (0 on success).
    """
    parser = argparse.ArgumentParser(
        description="Select impacted pytest files via static AST import graph."
    )
    parser.add_argument(
        "changed_files",
        nargs="*",
        help="Changed file paths relative to repository root.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root path.",
    )
    parser.add_argument(
        "--changed-files-nul",
        type=Path,
        default=None,
        help="Path to a NUL-delimited list of changed files (from git diff -z).",
    )
    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        help="Test file path to exclude from selection (repeatable).",
    )
    parser.add_argument(
        "--always-include",
        action="append",
        default=[],
        help="Baseline test file to always include in selective mode (repeatable).",
    )
    parser.add_argument(
        "--max-ratio",
        type=float,
        default=0.5,
        help="Fall back to full suite when selected ratio reaches this threshold.",
    )
    parser.add_argument(
        "--force-full",
        action="store_true",
        help="Always select the full test suite.",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Append GitHub Actions outputs to this file.",
    )
    parser.add_argument(
        "--github-step-summary",
        type=Path,
        default=None,
        help="Append a Markdown selection summary to this file.",
    )
    args = parser.parse_args(argv)

    changed = list(args.changed_files)
    if args.changed_files_nul is not None and args.changed_files_nul.is_file():
        raw = args.changed_files_nul.read_bytes()
        changed.extend(
            entry.decode("utf-8", errors="surrogateescape")
            for entry in raw.split(b"\0")
            if entry
        )

    ignored_tests = {Path(p).as_posix().removeprefix("./") for p in args.ignore}
    result = select_tests(
        args.root.resolve(),
        changed,
        ignored_tests=ignored_tests,
        always_include=args.always_include,
        max_ratio=args.max_ratio,
        force_full=args.force_full,
    )

    run_tests_str = "true" if result["run_tests"] else "false"
    mode = str(result["mode"])
    targets = list(result["targets"])
    targets_str = " ".join(targets)
    selected_count = int(result["selected_count"])
    total_count = int(result["total_count"])
    reason = str(result["reason"])

    print(
        f"[select-tests] run_tests={run_tests_str} mode={mode} "
        f"selected={selected_count}/{total_count} reason={reason}"
    )
    if mode == "selective":
        for target in targets:
            print(f"  - {target}")

    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"run_tests={run_tests_str}\n")
            fh.write(f"test_mode={mode}\n")
            fh.write(f"test_targets={targets_str}\n")
            fh.write(f"selected_count={selected_count}\n")
            fh.write(f"total_count={total_count}\n")

    if args.github_step_summary is not None:
        lines = [
            "### Test Selection Summary",
            "",
            f"- **Mode**: `{mode}` ({selected_count} / {total_count} test files)",
            f"- **Reason**: {reason}",
        ]
        if mode == "selective":
            lines.extend(
                [
                    "",
                    "<details><summary>Selected test files</summary>",
                    "",
                    *[f"- `{target}`" for target in targets],
                    "",
                    "</details>",
                ]
            )
        lines.append("")
        with args.github_step_summary.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
