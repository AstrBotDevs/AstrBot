"""File operations shared by scoped workspaces and host execution adapters."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if sys.version_info < (3, 14):
    import python_ripgrep
    from python_ripgrep import search

from .base import HostComponent
from .components import FileSystemComponent
from .file_read_utils import (
    _decode_bytes_with_fallback,
    _truncate_long_lines,
    detect_text_encoding,
    read_local_text_range_sync,
)
from .process_sandbox import SandboxSpec, SandboxTimeoutError, create_process_sandbox

_SANDBOXED_PYTHON_RIPGREP = """
import sys

sys.path.insert(0, sys.argv[1])
from python_ripgrep import search

after_context = int(sys.argv[5]) if sys.argv[5] else None
before_context = int(sys.argv[6]) if sys.argv[6] else None
results = search(
    patterns=[sys.argv[2]],
    paths=[sys.argv[3]] if sys.argv[3] else None,
    globs=[sys.argv[4]] if sys.argv[4] else None,
    after_context=after_context,
    before_context=before_context,
    line_number=True,
)
sys.stdout.write("".join(results))
"""


@dataclass
class LocalFileSystemComponent(HostComponent, FileSystemComponent):
    async def create_file(
        self, path: str, content: str = "", mode: int = 0o644
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, "w", encoding="utf-8") as f:
                f.write(content)
            os.chmod(abs_path, mode)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def read_file(
        self,
        path: str,
        encoding: str = "utf-8",
        offset: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            detected_encoding = encoding
            if encoding == "utf-8":
                with open(abs_path, "rb") as f:
                    raw_sample = f.read(8192)
                detected_encoding = detect_text_encoding(raw_sample) or encoding
            return {
                "success": True,
                "content": read_local_text_range_sync(
                    abs_path,
                    encoding=detected_encoding,
                    offset=offset,
                    limit=limit,
                ),
            }

        return await asyncio.to_thread(_run)

    async def search_files(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
        sandboxed: bool = False,
        sandbox_root: str | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            if not sandboxed and sys.version_info < (3, 14):
                results = search(
                    patterns=[pattern],
                    paths=[path] if path else None,
                    globs=[glob] if glob else None,
                    after_context=after_context,
                    before_context=before_context,
                    line_number=True,
                )
                return {
                    "success": True,
                    "content": _truncate_long_lines("".join(results)),
                }

            if sandboxed and sys.version_info < (3, 14):
                site_packages = str(
                    Path(python_ripgrep.__file__).resolve().parent.parent
                )
                command = [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _SANDBOXED_PYTHON_RIPGREP,
                    site_packages,
                    pattern,
                    path or "",
                    glob or "",
                    "" if after_context is None else str(after_context),
                    "" if before_context is None else str(before_context),
                ]
            else:
                rg_path = shutil.which("rg")
                if not rg_path:
                    return {
                        "success": False,
                        "content": "",
                        "error": (
                            "The ripgrep (rg) executable is required for file search "
                            "on Python 3.14 or later because python-ripgrep 0.0.8 is "
                            "incompatible."
                        ),
                    }

                command = [
                    str(Path(rg_path).resolve()) if sandboxed else rg_path,
                    "--color=never",
                    "-n",
                    "-e",
                    pattern,
                ]
                if glob:
                    command.extend(["-g", glob])
                if after_context is not None:
                    command.extend(["-A", str(after_context)])
                if before_context is not None:
                    command.extend(["-B", str(before_context)])
                command.extend(["--", path or "."])
            sandbox_workspace: Path | None = None
            if sandboxed:
                if not sandbox_root:
                    return {
                        "success": False,
                        "content": "",
                        "error": "A sandbox root is required for restricted Local search.",
                    }
                sandbox_workspace = Path(sandbox_root)

            try:
                if sandboxed:
                    assert sandbox_workspace is not None
                    result = create_process_sandbox().run(
                        command,
                        SandboxSpec(
                            workspace=sandbox_workspace,
                            workspace_writable=False,
                        ),
                        timeout=30,
                    )
                else:
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        timeout=30,
                    )
            except (SandboxTimeoutError, subprocess.TimeoutExpired):
                return {
                    "success": False,
                    "content": "",
                    "error": "File search timed out after 30 seconds.",
                }
            except OSError as exc:
                return {
                    "success": False,
                    "content": "",
                    "error": f"Unable to start ripgrep: {exc}",
                }

            stdout = _decode_bytes_with_fallback(
                result.stdout, preferred_encoding="utf-8"
            )
            if result.returncode == 0:
                return {
                    "success": True,
                    "content": _truncate_long_lines(stdout),
                }
            if result.returncode == 1:
                return {"success": True, "content": ""}

            stderr = _decode_bytes_with_fallback(
                result.stderr, preferred_encoding="utf-8"
            ).strip()
            return {
                "success": False,
                "content": "",
                "error": stderr or f"ripgrep exited with code {result.returncode}",
                "exit_code": result.returncode,
            }

        return await asyncio.to_thread(_run)

    async def edit_file(
        self,
        path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        encoding: str = "utf-8",
        file_descriptor: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if file_descriptor is None:
                file_obj = open(abs_path, encoding=encoding)
            else:
                file_obj = os.fdopen(
                    os.dup(file_descriptor),
                    mode="r+",
                    encoding=encoding,
                )
                file_obj.seek(0)
            with file_obj as f:
                content = f.read()
                occurrences = content.count(old_string)
                if occurrences == 0:
                    return {
                        "success": False,
                        "error": "old string not found in file",
                        "replacements": 0,
                    }
                if replace_all:
                    updated = content.replace(old_string, new_string)
                    replacements = occurrences
                else:
                    updated = content.replace(old_string, new_string, 1)
                    replacements = 1
                if file_descriptor is not None:
                    f.seek(0)
                    f.truncate()
                    f.write(updated)
                    return {
                        "success": True,
                        "path": abs_path,
                        "replacements": replacements,
                    }
            with open(abs_path, "w", encoding=encoding) as f:
                f.write(updated)
            return {
                "success": True,
                "path": abs_path,
                "replacements": replacements,
            }

        return await asyncio.to_thread(_run)

    async def write_file(
        self,
        path: str,
        content: str,
        mode: str = "w",
        encoding: str = "utf-8",
        file_descriptor: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if file_descriptor is None:
                os.makedirs(os.path.dirname(abs_path), exist_ok=True)
                file_obj = open(abs_path, mode, encoding=encoding)
            else:
                file_obj = os.fdopen(
                    os.dup(file_descriptor),
                    mode=mode,
                    encoding=encoding,
                )
                if mode == "w":
                    file_obj.seek(0)
                    file_obj.truncate()
                elif mode == "a":
                    file_obj.seek(0, os.SEEK_END)
            with file_obj as f:
                f.write(content)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def delete_file(self, path: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if os.path.isdir(abs_path):
                shutil.rmtree(abs_path)
            else:
                os.remove(abs_path)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def list_dir(
        self, path: str = ".", show_hidden: bool = False
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            entries = os.listdir(abs_path)
            if not show_hidden:
                entries = [e for e in entries if not e.startswith(".")]
            return {"success": True, "entries": entries}

        return await asyncio.to_thread(_run)
