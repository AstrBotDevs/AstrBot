import asyncio
import ctypes
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

import astrbot.core.star.updater as updater_module
from astrbot.core.repository import GitCloneTimeoutError
from astrbot.core.star.updater import _PluginUpdater


def _is_pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _force_kill_pid(pid: int) -> None:
    if not _is_pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
    except OSError:
        pass


@pytest.mark.asyncio
async def test_clone_timeout_kills_process_tree_and_removes_partial_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo-plugin"
    child_pid_file = tmp_path / "grandchild.pid"
    fake_clone_script = (
        "import pathlib, subprocess, sys, time\n"
        "target = pathlib.Path(sys.argv[1])\n"
        "target.mkdir(parents=True, exist_ok=True)\n"
        "(target / 'partial.txt').write_text('incomplete', encoding='utf-8')\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "pid_path = pathlib.Path(sys.argv[2])\n"
        "tmp_path = pid_path.with_suffix('.tmp')\n"
        "tmp_path.write_text(str(child.pid), encoding='utf-8')\n"
        "tmp_path.replace(pid_path)\n"
        "time.sleep(30)\n"
    )
    orig_exec = asyncio.create_subprocess_exec

    async def fake_exec(*args, **kwargs):
        if args and args[0] == "taskkill":
            return await orig_exec(*args, **kwargs)
        proc = await orig_exec(
            sys.executable,
            "-c",
            fake_clone_script,
            str(target),
            str(child_pid_file),
            **kwargs,
        )
        for _ in range(500):
            if child_pid_file.exists():
                break
            await asyncio.sleep(0.02)
        return proc

    monkeypatch.setattr(updater_module.shutil, "which", lambda _name: "/git")
    monkeypatch.setattr(updater_module, "PLUGIN_GIT_CLONE_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(updater_module, "PLUGIN_GIT_CLONE_KILL_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(updater_module.asyncio, "create_subprocess_exec", fake_exec)

    updater = _PluginUpdater()
    started = time.monotonic()
    try:
        with pytest.raises(GitCloneTimeoutError, match="timed out"):
            await updater._clone_repository("https://example.invalid/demo.git", target)
        elapsed = time.monotonic() - started
        assert elapsed < 5.0
        assert not target.exists()

        grandchild_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        for _ in range(60):
            if not _is_pid_alive(grandchild_pid):
                break
            await asyncio.sleep(0.05)
        assert not _is_pid_alive(grandchild_pid)
    finally:
        if child_pid_file.exists():
            _force_kill_pid(int(child_pid_file.read_text(encoding="utf-8").strip()))


@pytest.mark.asyncio
async def test_clone_env_non_interactive_preserves_credentials_and_ssh_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured: list[tuple[tuple[str, ...], dict[str, str]]] = []

    class FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    async def capture_exec(*args, **kwargs):
        captured.append((args, kwargs["env"]))
        return FakeProc()

    real_git = shutil.which("git")
    assert real_git is not None
    monkeypatch.setattr(updater_module.asyncio, "create_subprocess_exec", capture_exec)

    empty_gc = tmp_path / "empty.gitconfig"
    empty_gc.write_text("", encoding="utf-8")
    ssh_gc = tmp_path / "ssh.gitconfig"
    ssh_gc.write_text("[core]\n\tsshCommand = ssh -i /custom/id\n", encoding="utf-8")

    updater = _PluginUpdater()

    # 1. Default env: non-interactive without wiping credential.helper; sets BatchMode SSH.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_gc))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.delenv("GIT_ASKPASS", raising=False)
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    await updater._clone_repository("https://example.invalid/a.git", tmp_path / "a")
    args, env = captured[-1]
    assert "credential.helper=" not in args
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    assert env["GIT_ASKPASS"] == os.devnull
    assert env["SSH_ASKPASS"] == os.devnull
    assert env["SSH_ASKPASS_REQUIRE"] == "never"
    assert env["GIT_SSH_COMMAND"] == "ssh -oBatchMode=yes"

    # 2. Explicit GIT_ASKPASS and GIT_SSH are preserved without injecting GIT_SSH_COMMAND.
    monkeypatch.setenv("GIT_ASKPASS", "/usr/local/bin/token-helper")
    monkeypatch.setenv("GIT_SSH", "/usr/local/bin/custom-ssh")
    await updater._clone_repository("git@example.invalid:org/b.git", tmp_path / "b")
    _, env = captured[-1]
    assert env["GIT_ASKPASS"] == "/usr/local/bin/token-helper"
    assert env["GIT_SSH"] == "/usr/local/bin/custom-ssh"
    assert "GIT_SSH_COMMAND" not in env

    # 3. Configured global core.sshCommand prevents overriding with GIT_SSH_COMMAND.
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(ssh_gc))
    await updater._clone_repository("git@example.invalid:org/c.git", tmp_path / "c")
    _, env = captured[-1]
    assert "GIT_SSH_COMMAND" not in env
