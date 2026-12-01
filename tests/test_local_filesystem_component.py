from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from astrbot.core.astr_agent_runtime.computer import process_sandbox
from astrbot.core.astr_agent_runtime.computer.booters import local as local_booter
from astrbot.core.astr_agent_runtime.computer.booters import (
    shipyard_search_file_util as search_util,
)
from astrbot.core.astr_agent_runtime.computer.booters.local import (
    LocalFileSystemComponent,
)


def _allow_tmp_root(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(local_booter, "get_astrbot_root", lambda: str(tmp_path))


def test_local_file_system_component_prefers_utf8_before_windows_locale(
    monkeypatch,
    tmp_path: Path,
):
    _allow_tmp_root(monkeypatch, tmp_path)
    monkeypatch.setattr(local_booter.os, "name", "nt", raising=False)
    monkeypatch.setattr(
        local_booter.locale,
        "getpreferredencoding",
        lambda _do_setlocale=False: "cp936",
    )

    skill_path = tmp_path / "skills" / "demo.txt"
    skill_path.parent.mkdir(parents=True, exist_ok=True)
    skill_path.write_bytes("技能内容".encode())

    result = asyncio.run(LocalFileSystemComponent().read_file(str(skill_path)))

    assert result["success"] is True
    assert result["content"] == "技能内容"


def test_local_file_system_component_falls_back_to_gbk_on_windows(
    monkeypatch,
    tmp_path: Path,
):
    _allow_tmp_root(monkeypatch, tmp_path)
    monkeypatch.setattr(local_booter.os, "name", "nt", raising=False)
    monkeypatch.setattr(
        local_booter.locale,
        "getpreferredencoding",
        lambda _do_setlocale=False: "cp1252",
    )

    skill_path = tmp_path / "skills" / "weibo-hot.txt"
    skill_path.parent.mkdir(parents=True, exist_ok=True)
    skill_path.write_bytes("微博热搜".encode("gbk"))

    result = asyncio.run(LocalFileSystemComponent().read_file(str(skill_path)))

    assert result["success"] is True
    assert result["content"] == "微博热搜"


def test_local_file_system_component_searches_with_rg_glob_and_context(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=b"src\\demo.py:4:needle\n",
            stderr=b"",
        )

    monkeypatch.setattr(
        local_booter.shutil,
        "which",
        lambda _executable: r"C:\tools\rg.exe",
    )
    monkeypatch.setattr(local_booter.sys, "version_info", (3, 14))
    monkeypatch.setattr(local_booter.subprocess, "run", fake_run)

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "needle",
            path=r"C:\workspace",
            glob="*.py",
            after_context=2,
            before_context=1,
        )
    )

    assert result == {"success": True, "content": "src\\demo.py:4:needle\n"}
    assert calls == [
        (
            [
                r"C:\tools\rg.exe",
                "--color=never",
                "-n",
                "-e",
                "needle",
                "-g",
                "*.py",
                "-A",
                "2",
                "-B",
                "1",
                "--",
                r"C:\workspace",
            ],
            {
                "capture_output": True,
                "timeout": 30,
            },
        )
    ]


def test_local_file_system_component_treats_rg_no_match_as_success(monkeypatch):
    monkeypatch.setattr(local_booter.shutil, "which", lambda _executable: "/bin/rg")
    monkeypatch.setattr(local_booter.sys, "version_info", (3, 14))
    monkeypatch.setattr(
        local_booter.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command,
            1,
            stdout=b"",
            stderr=b"",
        ),
    )

    result = asyncio.run(LocalFileSystemComponent().search_files("missing"))

    assert result == {"success": True, "content": ""}


def test_local_file_system_component_truncates_rg_long_lines_after_search(
    monkeypatch,
):
    long_line = b"result.py:1:" + (b"x" * 1200) + b"\n"
    monkeypatch.setattr(local_booter.shutil, "which", lambda _executable: "/bin/rg")
    monkeypatch.setattr(local_booter.sys, "version_info", (3, 14))
    monkeypatch.setattr(
        local_booter.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command,
            0,
            stdout=long_line,
            stderr=b"",
        ),
    )

    result = asyncio.run(LocalFileSystemComponent().search_files("x"))

    assert result["success"] is True
    assert result["content"] == long_line.decode()[:1000] + "\n"


def test_local_file_system_component_requires_rg_on_python_314(monkeypatch):
    calls = []

    monkeypatch.setattr(local_booter.shutil, "which", lambda _executable: None)
    monkeypatch.setattr(local_booter.sys, "version_info", (3, 14))
    monkeypatch.setattr(
        local_booter.subprocess,
        "run",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    result = asyncio.run(LocalFileSystemComponent().search_files("needle"))

    assert result == {
        "success": False,
        "content": "",
        "error": (
            "The ripgrep (rg) executable is required for file search on Python 3.14 "
            "or later because python-ripgrep 0.0.8 is incompatible."
        ),
    }
    assert calls == []


def test_local_file_system_component_preserves_python_ripgrep_before_314(monkeypatch):
    calls = []

    def fake_search(**kwargs):
        calls.append(kwargs)
        return ["技能内容\n"]

    monkeypatch.setattr(local_booter.sys, "version_info", (3, 13))
    monkeypatch.setattr(local_booter, "search", fake_search)
    monkeypatch.setattr(
        local_booter.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("subprocess should not be used"),
    )

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "skill",
            path="skills",
            glob="*.md",
            after_context=3,
            before_context=2,
        )
    )

    assert result == {"success": True, "content": "技能内容\n"}
    assert calls == [
        {
            "patterns": ["skill"],
            "paths": ["skills"],
            "globs": ["*.md"],
            "after_context": 3,
            "before_context": 2,
            "line_number": True,
        }
    ]


@pytest.mark.skipif(
    sys.version_info >= (3, 14),
    reason="python-ripgrep is only used before Python 3.14",
)
def test_local_file_system_component_runs_restricted_search_in_read_only_sandbox(
    monkeypatch,
    tmp_path,
):
    sandbox_calls = []

    class FakeSandbox:
        def run(self, argv, spec, *, env=None, timeout=None, **kwargs):
            sandbox_calls.append(
                {
                    "argv": argv,
                    "workspace": spec.workspace,
                    "env": env,
                    "workspace_writable": spec.workspace_writable,
                    "timeout": timeout,
                    "kwargs": kwargs,
                }
            )
            return process_sandbox.SandboxRunResult(
                returncode=0,
                stdout=b"target.txt:1:needle\n",
                stderr=b"",
            )

    monkeypatch.setattr(local_booter.sys, "version_info", (3, 13))
    monkeypatch.setattr(local_booter.shutil, "which", lambda _name: "/usr/bin/rg")
    monkeypatch.setattr(
        local_booter,
        "create_process_sandbox",
        lambda: FakeSandbox(),
    )
    monkeypatch.setattr(
        local_booter,
        "search",
        lambda **_kwargs: pytest.fail(
            "Restricted search must not use host python-ripgrep."
        ),
    )

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "needle",
            path=str(tmp_path / "target.txt"),
            sandboxed=True,
            sandbox_root=str(tmp_path),
        )
    )

    site_packages = str(
        Path(local_booter.python_ripgrep.__file__).resolve().parent.parent
    )
    expected_search_command = [
        local_booter.sys.executable,
        "-I",
        "-S",
        "-c",
        local_booter._SANDBOXED_PYTHON_RIPGREP,
        site_packages,
        "needle",
        str(tmp_path / "target.txt"),
        "",
        "",
        "",
    ]
    assert result == {"success": True, "content": "target.txt:1:needle\n"}
    assert sandbox_calls == [
        {
            "argv": expected_search_command,
            "workspace": tmp_path,
            "env": None,
            "workspace_writable": False,
            "timeout": 30,
            "kwargs": {},
        }
    ]


def test_local_file_system_component_handles_search_timeout(monkeypatch):
    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(local_booter.shutil, "which", lambda _executable: "/bin/rg")
    monkeypatch.setattr(local_booter.sys, "version_info", (3, 14))
    monkeypatch.setattr(local_booter.subprocess, "run", fake_run)

    result = asyncio.run(LocalFileSystemComponent().search_files("needle"))

    assert result == {
        "success": False,
        "content": "",
        "error": "File search timed out after 30 seconds.",
    }


def test_local_file_system_component_search_files_bounds_work_and_lines(
    monkeypatch,
    tmp_path: Path,
):
    package = tmp_path / "node_modules" / "synthetic"
    package.mkdir(parents=True)
    for idx in range(5):
        (package / f"bundle_{idx}.mjs.map").write_text(
            '{"version":3,"mappings":"' + "AAAA;" * 20_000 + '"}',
            encoding="utf-8",
        )
    for idx in range(25):
        (package / f"file_{idx:03}.js").write_text(
            "\n".join(f"const x_{line} = 'hit_{idx}_{line}';" for line in range(20)),
            encoding="utf-8",
        )

    real_search = local_booter.search
    searched_paths: list[str] = []

    def spy_search(**kwargs):
        searched_paths.extend(kwargs.get("paths") or [])
        return real_search(**kwargs)

    monkeypatch.setattr(local_booter, "search", spy_search)

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            ".",
            path=str(tmp_path),
            result_limit=7,
        )
    )

    assert result["success"] is True
    assert result["truncated"] is True
    assert result["truncated_by_bytes"] is False
    lines = result["content"].splitlines()
    assert len(lines) == 7
    for line in lines:
        assert len(line) <= search_util._MAX_SEARCH_LINE_COLUMNS
        assert ":1:" in line or ":2:" in line
    assert not any(Path(item).name == "file_024.js" for item in searched_paths)


def test_local_file_system_component_search_files_preserves_single_file_formatting(
    tmp_path: Path,
):
    target = tmp_path / "single.txt"
    target.write_text("hit-1\nhit-2\nhit-3\nhit-4\n", encoding="utf-8")

    # Pass result_limit as the 6th positional argument matching FileSystemComponent.
    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "hit",
            str(target),
            None,
            None,
            None,
            2,
        )
    )

    assert result["success"] is True
    assert result["truncated"] is True
    assert result["content"] == "1:hit-1\n2:hit-2\n"


def test_local_file_system_component_search_files_handles_context_across_files(
    tmp_path: Path,
):
    (tmp_path / "a.txt").write_text("match-a\nctx-a\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("match-b\nctx-b\n", encoding="utf-8")

    first_only = asyncio.run(
        LocalFileSystemComponent().search_files(
            "match",
            path=str(tmp_path),
            after_context=1,
            result_limit=1,
        )
    )
    assert first_only["success"] is True
    assert first_only["truncated"] is True
    assert "a.txt" in first_only["content"]
    assert "ctx-a" in first_only["content"]
    assert "b.txt" not in first_only["content"]

    both = asyncio.run(
        LocalFileSystemComponent().search_files(
            "match",
            path=str(tmp_path),
            after_context=1,
            result_limit=2,
        )
    )
    assert both["success"] is True
    assert both["truncated"] is False
    assert "--\n" in both["content"]
    assert "ctx-a" in both["content"]
    assert "ctx-b" in both["content"]


def test_local_file_system_component_sandboxed_search_supplies_output_limit(
    monkeypatch,
    tmp_path: Path,
):
    sandbox_calls: list[dict] = []

    class FakeSandbox:
        def run(self, argv, spec, *, env=None, timeout=None, **kwargs):
            sandbox_calls.append(
                {
                    "argv": argv,
                    "workspace": spec.workspace,
                    "timeout": timeout,
                    "kwargs": kwargs,
                }
            )
            return process_sandbox.SandboxRunResult(
                returncode=-9,
                stdout=b"a.txt:1:one\na.txt:2:two\na.txt:3:partial",
                stderr=b"",
                stdout_limited=True,
            )

    monkeypatch.setattr(local_booter.sys, "version_info", (3, 12))
    monkeypatch.setattr(local_booter, "create_process_sandbox", lambda: FakeSandbox())

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "needle",
            path=str(tmp_path),
            sandboxed=True,
            sandbox_root=str(tmp_path),
            result_limit=5,
        )
    )

    assert len(sandbox_calls) == 1
    assert (
        sandbox_calls[0]["kwargs"]["output_limit"]
        == local_booter._SANDBOXED_SEARCH_OUTPUT_LIMIT
    )
    assert sandbox_calls[0]["argv"][-4:] == [
        "5",
        str(search_util._MAX_SEARCH_LINE_COLUMNS),
        str(search_util._MAX_SEARCH_OUTPUT_BYTES),
        str(local_booter._SANDBOXED_SEARCH_OUTPUT_LIMIT - 4096),
    ]
    assert result["success"] is True
    assert result["truncated"] is True
    assert result["truncated_by_bytes"] is True
    assert result["content"] == "a.txt:1:one\na.txt:2:two\n"


def test_sandboxed_python_ripgrep_script_bounds_matches_and_json_envelope(
    tmp_path: Path,
):
    import python_ripgrep

    (tmp_path / "m1.txt").write_text("hit-1\nhit-2\n", encoding="utf-8")
    (tmp_path / "m2.txt").write_text("hit-3\nhit-4\n", encoding="utf-8")
    # Heavy quote/backslash payload verifying envelope_limit preserves valid JSON.
    (tmp_path / "m3_escaped.txt").write_text(
        ('\\"\\\\hit\\\\" ' * 40 + "\n") * 25,
        encoding="utf-8",
    )
    site_packages = str(Path(python_ripgrep.__file__).resolve().parent.parent)

    ok_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            local_booter._SANDBOXED_PYTHON_RIPGREP,
            site_packages,
            "hit",
            str(tmp_path),
            "",
            "",
            "",
            "2",
            "1000",
            "262144",
            "2093056",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    payload = json.loads(ok_proc.stdout)
    assert payload["truncated"] is True
    assert len(payload["content"].splitlines()) == 2

    tight_envelope = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            local_booter._SANDBOXED_PYTHON_RIPGREP,
            site_packages,
            "hit",
            str(tmp_path / "m3_escaped.txt"),
            "",
            "",
            "",
            "20",
            "1000",
            "4096",
            "320",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert tight_envelope.returncode == 0, tight_envelope.stderr
    assert len(tight_envelope.stdout.encode("utf-8")) <= 320
    tight_payload = json.loads(tight_envelope.stdout)
    assert tight_payload["truncated"] is True
    assert tight_payload["truncated_by_bytes"] is True

    err_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            local_booter._SANDBOXED_PYTHON_RIPGREP,
            site_packages,
            "[",
            str(tmp_path),
            "",
            "",
            "",
            "2",
            "1000",
            "262144",
            "2093056",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert err_proc.returncode == 2


def test_local_file_system_component_streaming_rg_terminates_early():
    import time

    script = (
        "import sys, time; "
        "sys.stdout.write('f.py:1:' + 'x' * 5000 + '\\n'); "
        "sys.stdout.write('f.py:2:hit\\nf.py:3:hit\\nf.py:4:hit\\n'); "
        "sys.stdout.flush(); "
        "time.sleep(5); "
        "sys.stdout.write('f.py:5:never_reached\\n')"
    )
    started = time.monotonic()
    result = LocalFileSystemComponent()._run_rg_streaming(
        [sys.executable, "-c", script],
        result_limit=3,
        has_context=False,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert result["success"] is True
    assert result["truncated"] is True
    assert "never_reached" not in result["content"]
    lines = result["content"].splitlines()
    assert len(lines) == 3
    assert len(lines[0]) == search_util._MAX_SEARCH_LINE_COLUMNS


def test_local_file_system_component_caps_large_context_groups_and_huge_limit(
    monkeypatch,
    tmp_path: Path,
):
    monkeypatch.setattr(local_booter, "_MAX_SEARCH_OUTPUT_BYTES", 256)
    (tmp_path / "dense.txt").write_text(
        "\n".join(f"payload line number {idx}" for idx in range(80)),
        encoding="utf-8",
    )

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "payload",
            path=str(tmp_path),
            after_context=20,
            result_limit=1_000_000,
        )
    )

    assert result["success"] is True
    assert result["truncated"] is True
    assert result["truncated_by_bytes"] is True
    assert "payload line number 0" in result["content"]
    assert 0 < len(result["content"].encode("utf-8")) <= 256


def test_local_file_system_component_reports_context_backend_match_cap_as_truncated(
    monkeypatch,
    tmp_path: Path,
):
    target = tmp_path / "large.txt"
    target.write_text(
        "\n".join(f"line_{i}" for i in range(10)),
        encoding="utf-8",
    )
    monkeypatch.setattr(local_booter, "_SEARCH_LARGE_FILE_BYTES", 1)
    monkeypatch.setattr(local_booter, "_SEARCH_CONTEXT_LARGE_FILE_MAX_COUNT", 3)

    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "line_",
            path=str(tmp_path),
            after_context=1,
            result_limit=100,
        )
    )

    assert result["success"] is True
    assert result["truncated"] is True


def test_local_file_system_component_ignores_deleted_candidate_during_batching(
    monkeypatch,
    tmp_path: Path,
):
    existing = tmp_path / "keep.txt"
    existing.write_text("needle\n", encoding="utf-8")
    vanished = str(tmp_path / "vanished.txt")

    batches = list(
        LocalFileSystemComponent._iter_search_batches([vanished, str(existing)])
    )
    assert batches == [[vanished], [str(existing)]]

    monkeypatch.setattr(
        local_booter,
        "_ripgrep_files",
        lambda **_kwargs: [vanished, str(existing)],
    )
    result = asyncio.run(
        LocalFileSystemComponent().search_files(
            "needle",
            path=str(tmp_path),
            after_context=1,
            result_limit=5,
        )
    )
    assert result["success"] is True
    assert "keep.txt:1:needle" in result["content"]


def test_shipyard_search_via_shell_supports_result_limit():
    seen_commands: list[str] = []

    class FakeShell:
        async def exec(self, command: str, timeout: int = 30):
            seen_commands.append(command)
            if len(seen_commands) == 1:
                return {
                    "stdout": "a.py:1:one\na.py:2:two\na.py:3:three\n",
                    "stderr": "",
                    "exit_code": 0,
                }
            return {
                "stdout": (
                    "a.py:1:one\na.py:2:two\na.py:3:three\n"
                    "__ASTRBOT_SEARCH_TRUNCATED__\n"
                ),
                "stderr": "",
                "exit_code": 0,
            }

    legacy = asyncio.run(
        search_util.search_files_via_shell(FakeShell(), pattern="needle")
    )
    assert legacy == {
        "success": True,
        "content": "a.py:1:one\na.py:2:two\na.py:3:three\n",
    }
    assert " -m " not in seen_commands[0]
    assert "awk" not in seen_commands[0]

    limited = asyncio.run(
        search_util.search_files_via_shell(
            FakeShell(), pattern="needle", result_limit=2
        )
    )
    assert limited == {
        "success": True,
        "content": "a.py:1:one\na.py:2:two\n",
        "truncated": True,
        "truncated_by_bytes": False,
    }
    assert "-m 3" in seen_commands[1]
    assert "awk" in seen_commands[1]
