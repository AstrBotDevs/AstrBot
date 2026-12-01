from __future__ import annotations

import shlex
from typing import Any

from ..olayer import ShellComponent
from ..search_limit_utils import (
    _MAX_SEARCH_LINE_COLUMNS,
    _MAX_SEARCH_OUTPUT_BYTES,
    SearchGroupAccumulator,
)
from ..search_limit_utils import (
    truncate_long_lines as _truncate_long_lines,
)

_SHELL_EXIT_MARKER = "__ASTRBOT_SEARCH_EC__:"
_SHELL_TRUNCATED_MARKER = "__ASTRBOT_SEARCH_TRUNCATED__"


def _build_rg_command(
    *,
    pattern: str,
    path: str,
    glob: str | None,
    after_context: int | None,
    before_context: int | None,
    max_count: int | None = None,
) -> list[str]:
    command = [
        "rg",
        "--color=never",
        "-n",
        "--max-columns",
        str(_MAX_SEARCH_LINE_COLUMNS),
        "-e",
        pattern,
    ]
    if glob:
        command.extend(["-g", glob])
    if after_context is not None:
        command.extend(["-A", str(after_context)])
    if before_context is not None:
        command.extend(["-B", str(before_context)])
    if max_count is not None:
        command.extend(["-m", str(max_count)])
    command.extend(["--", path])
    return command


def _build_grep_command(
    *,
    pattern: str,
    path: str,
    glob: str | None,
    after_context: int | None,
    before_context: int | None,
    max_count: int | None = None,
) -> list[str]:
    command = ["grep", "-R", "-H", "-n", "-e", pattern]
    if glob:
        command.append(f"--include={glob}")
    if after_context is not None:
        command.extend(["-A", str(after_context)])
    if before_context is not None:
        command.extend(["-B", str(before_context)])
    if max_count is not None:
        command.extend(["-m", str(max_count)])
    command.extend(["--", path])
    return command


def _quote_command(command: list[str]) -> str:
    return shlex.join(command)


def build_search_command(
    *,
    pattern: str,
    path: str,
    glob: str | None,
    after_context: int | None,
    before_context: int | None,
    result_limit: int | None = None,
) -> str:
    """Build a shell search command supporting optional in-shell output bounds.

    Args:
        pattern: Search pattern passed to ``rg`` or ``grep``.
        path: Directory or file target to search.
        glob: Optional glob filter.
        after_context: Optional lines after each match.
        before_context: Optional lines before each match.
        result_limit: Optional group limit enforced both in-shell and in Python.

    Returns:
        POSIX shell command string.
    """
    has_context = (after_context or 0) > 0 or (before_context or 0) > 0
    max_count = (
        result_limit + 1 if result_limit is not None and not has_context else None
    )
    rg_command = _quote_command(
        _build_rg_command(
            pattern=pattern,
            path=path,
            glob=glob,
            after_context=after_context,
            before_context=before_context,
            max_count=max_count,
        )
    )
    grep_command = _quote_command(
        _build_grep_command(
            pattern=pattern,
            path=path,
            glob=glob,
            after_context=after_context,
            before_context=before_context,
            max_count=max_count,
        )
    )
    core_search = (
        "if command -v rg >/dev/null 2>&1; then "
        f"{rg_command}; "
        "elif command -v grep >/dev/null 2>&1; then "
        f"{grep_command}; "
        "else "
        "echo 'Neither rg nor grep is available in the sandbox.' >&2; "
        "exit 127; "
        "fi"
    )
    if result_limit is None:
        return core_search

    byte_cap = _MAX_SEARCH_OUTPUT_BYTES + 4096
    max_lines = (result_limit + 1) if not has_context else 0
    max_groups = (result_limit + 1) if has_context else 0
    awk_program = (
        f"BEGIN {{ bytes=0; lines=0; groups=0; in_group=0 }} "
        f"/^{_SHELL_EXIT_MARKER}[0-9]+$/ {{ print $0; next }} "
        "{ "
        'sub(/\\r$/, ""); '
        "if ($0 ~ /^[[:space:]]*$/) next; "
        f"line=substr($0, 1, {_MAX_SEARCH_LINE_COLUMNS}); "
        f"if ({byte_cap} > 0 && bytes + length(line) + 1 > {byte_cap}) "
        f'{{ print "{_SHELL_TRUNCATED_MARKER}"; exit 0 }} '
        f"if ({1 if has_context else 0}) {{ "
        'if ($0 == "--") { if (in_group) { groups++; in_group=0 }; print "--"; bytes += 3; next } '
        f"if (!in_group && {max_groups} > 0 && groups >= {result_limit}) "
        f'{{ print "{_SHELL_TRUNCATED_MARKER}"; exit 0 }} '
        "in_group=1; "
        "} else { "
        f"if ({max_lines} > 0 && lines >= {max_lines}) "
        f'{{ print "{_SHELL_TRUNCATED_MARKER}"; exit 0 }} '
        "lines++; "
        "} "
        "print line; "
        "bytes += length(line) + 1; "
        "}"
    )
    return (
        "if command -v awk >/dev/null 2>&1; then "
        f"{{ {core_search}; printf '\\n{_SHELL_EXIT_MARKER}%d\\n' \"$?\"; }} "
        f"| awk {shlex.quote(awk_program)}; "
        "else "
        f"{core_search}; "
        "fi"
    )


def _extract_shell_markers(raw_stdout: str) -> tuple[str, int | None, bool]:
    lines = raw_stdout.splitlines(keepends=True)
    exit_code: int | None = None
    in_shell_truncated = False
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped == _SHELL_TRUNCATED_MARKER:
            in_shell_truncated = True
            continue
        if stripped.startswith(_SHELL_EXIT_MARKER):
            code_str = stripped[len(_SHELL_EXIT_MARKER) :]
            if code_str.isdigit():
                exit_code = int(code_str)
                continue
        kept.append(line)
    return "".join(kept), exit_code, in_shell_truncated


async def search_files_via_shell(
    shell: ShellComponent,
    *,
    pattern: str,
    path: str | None = None,
    glob: str | None = None,
    after_context: int | None = None,
    before_context: int | None = None,
    result_limit: int | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Execute file search via remote shell while optionally bounding output.

    Args:
        shell: Remote shell execution component.
        pattern: Search pattern.
        path: Target file or directory path.
        glob: Optional glob filter.
        after_context: Trailing context line count.
        before_context: Leading context line count.
        result_limit: Optional group limit for bounded search.
        timeout: Command timeout in seconds.

    Returns:
        Dictionary containing ``success``, ``content``, and optional truncation or error fields.

    Raises:
        ValueError: If ``result_limit`` is less than 1.
    """
    if result_limit is not None and result_limit < 1:
        raise ValueError("`result_limit` must be greater than or equal to 1.")
    command = build_search_command(
        pattern=pattern,
        path=path or ".",
        glob=glob,
        after_context=after_context,
        before_context=before_context,
        result_limit=result_limit,
    )
    result = await shell.exec(command, timeout=timeout)
    raw_stdout = str(result.get("stdout", "") or "")
    stderr = str(result.get("stderr", "") or "")
    exit_code = result.get("exit_code")
    in_shell_truncated = False
    if result_limit is not None:
        raw_stdout, embedded_code, in_shell_truncated = _extract_shell_markers(
            raw_stdout
        )
        if embedded_code is not None:
            exit_code = embedded_code

    if exit_code in (0, None):
        if result_limit is None:
            return {"success": True, "content": _truncate_long_lines(raw_stdout)}
        has_context = (after_context or 0) > 0 or (before_context or 0) > 0
        acc = SearchGroupAccumulator(
            result_limit=result_limit,
            has_context=has_context,
            max_output_bytes=_MAX_SEARCH_OUTPUT_BYTES,
        )
        acc.add_text(raw_stdout)
        content, truncated, truncated_by_bytes = acc.finish()
        return {
            "success": True,
            "content": content,
            "truncated": truncated or in_shell_truncated,
            "truncated_by_bytes": truncated_by_bytes,
        }
    if exit_code == 1:
        if result_limit is None:
            return {"success": True, "content": ""}
        return {
            "success": True,
            "content": "",
            "truncated": False,
            "truncated_by_bytes": False,
        }
    return {
        "success": False,
        "content": "",
        "error": stderr or f"command exited with code {exit_code}",
        "exit_code": exit_code,
    }
