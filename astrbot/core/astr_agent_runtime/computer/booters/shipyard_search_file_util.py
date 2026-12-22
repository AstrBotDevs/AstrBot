from __future__ import annotations

import shlex
from typing import Any

from ..olayer import ShellComponent
from ..search_output import MAX_SEARCH_LINE_COLUMNS, bounded_join


def _build_rg_command(
    *,
    pattern: str,
    path: str,
    glob: str | None,
    after_context: int | None,
    before_context: int | None,
    result_limit: int | None = None,
) -> list[str]:
    command = [
        "rg",
        "--color=never",
        "-n",
        "--max-columns",
        str(MAX_SEARCH_LINE_COLUMNS),
        "-e",
        pattern,
    ]
    if glob:
        command.extend(["-g", glob])
    if after_context is not None:
        command.extend(["-A", str(after_context)])
    if before_context is not None:
        command.extend(["-B", str(before_context)])
    if result_limit is not None:
        command.extend(["-m", str(result_limit)])
    command.extend(["--", path])
    return command


def _build_grep_command(
    *,
    pattern: str,
    path: str,
    glob: str | None,
    after_context: int | None,
    before_context: int | None,
    result_limit: int | None = None,
) -> list[str]:
    command = ["grep", "-R", "-H", "-n", "-e", pattern]
    if glob:
        command.append(f"--include={glob}")
    if after_context is not None:
        command.extend(["-A", str(after_context)])
    if before_context is not None:
        command.extend(["-B", str(before_context)])
    if result_limit is not None:
        command.append(f"--max-count={result_limit}")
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
    # Probe one extra match so GrepTool can distinguish exact and truncated
    # results. With context, many matches can belong to a single group.
    max_count = (
        result_limit + 1
        if result_limit is not None and not (after_context or before_context)
        else None
    )
    rg_command = _quote_command(
        _build_rg_command(
            pattern=pattern,
            path=path,
            glob=glob,
            after_context=after_context,
            before_context=before_context,
            result_limit=max_count,
        )
    )
    grep_command = _quote_command(
        _build_grep_command(
            pattern=pattern,
            path=path,
            glob=glob,
            after_context=after_context,
            before_context=before_context,
            result_limit=max_count,
        )
    )
    return (
        "if command -v rg >/dev/null 2>&1; then "
        f"{rg_command}; "
        "elif command -v grep >/dev/null 2>&1; then "
        f"{grep_command}; "
        "else "
        "echo 'Neither rg nor grep is available in the sandbox.' >&2; "
        "exit 127; "
        "fi"
    )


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
    command = build_search_command(
        pattern=pattern,
        path=path or ".",
        glob=glob,
        after_context=after_context,
        before_context=before_context,
        result_limit=result_limit,
    )
    result = await shell.exec(command, timeout=timeout)
    stderr = str(result.get("stderr", "") or "")
    exit_code = result.get("exit_code")
    if exit_code in (0, None):
        content, truncated = bounded_join(
            (str(result.get("stdout") or ""),),
            max_groups=result_limit or 0,
            has_context=bool(after_context or before_context),
        )
        payload = {"success": True, "content": content}
        if truncated:
            payload["truncated"] = True
        return payload
    if exit_code == 1:
        return {"success": True, "content": ""}
    return {
        "success": False,
        "content": "",
        "error": stderr or f"command exited with code {exit_code}",
        "exit_code": exit_code,
    }
