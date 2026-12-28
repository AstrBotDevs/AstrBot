"""Tests for the built-in runtime computer module.

This module tests the ComputerClient, Booter implementations (local, shipyard, boxlite),
filesystem operations, Python execution, shell execution, and security restrictions.
"""

import os
import shlex
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
from astrbot.core.astr_agent_runtime.computer.booters.local import (
    LocalBooter,
    LocalFileSystemComponent,
    LocalPythonComponent,
    LocalShellComponent,
    _is_safe_command,
)


class TestLocalBooterInit:
    """Tests for LocalBooter initialization."""

    def test_local_booter_init(self):
        """Test LocalBooter initializes with all components."""
        booter = LocalBooter()
        assert isinstance(booter, ComputerBooter)
        assert isinstance(booter.fs, LocalFileSystemComponent)
        assert isinstance(booter.python, LocalPythonComponent)
        assert isinstance(booter.shell, LocalShellComponent)

    def test_local_booter_properties(self):
        """Test LocalBooter properties return correct components."""
        booter = LocalBooter()
        assert booter.fs is booter._fs
        assert booter.python is booter._python
        assert booter.shell is booter._shell


class TestLocalBooterLifecycle:
    """Tests for LocalBooter boot and shutdown."""

    @pytest.mark.asyncio
    async def test_boot(self):
        """Test LocalBooter boot method."""
        booter = LocalBooter()
        # Should not raise any exception
        await booter.boot("test-session-id")
        # boot is a no-op for LocalBooter

    @pytest.mark.asyncio
    async def test_shutdown(self):
        """Test LocalBooter shutdown method."""
        booter = LocalBooter()
        booter._shell.shutdown_sessions = AsyncMock()

        await booter.shutdown()

        booter._shell.shutdown_sessions.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_available(self):
        """Test LocalBooter available method returns True."""
        booter = LocalBooter()
        assert await booter.available() is True


class TestLocalBooterUploadDownload:
    """Tests for LocalBooter file operations."""

    @pytest.mark.asyncio
    async def test_upload_file_not_supported(self):
        """Test LocalBooter upload_file raises NotImplementedError."""
        booter = LocalBooter()
        with pytest.raises(NotImplementedError) as exc_info:
            await booter.upload_file("local_path", "remote_path")
        assert "LocalBooter does not support upload_file operation" in str(
            exc_info.value
        )

    @pytest.mark.asyncio
    async def test_download_file_not_supported(self):
        """Test LocalBooter download_file raises NotImplementedError."""
        booter = LocalBooter()
        with pytest.raises(NotImplementedError) as exc_info:
            await booter.download_file("remote_path", "local_path")
        assert "LocalBooter does not support download_file operation" in str(
            exc_info.value
        )


class TestSecurityRestrictions:
    """Tests for security restrictions in LocalBooter."""

    def test_is_safe_command_allowed(self):
        """Test safe commands are allowed."""
        allowed_commands = [
            "echo hello",
            "ls -la",
            "pwd",
            "cat file.txt",
            "python script.py",
            "git status",
            "npm install",
            "pip list",
        ]
        for cmd in allowed_commands:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_blocked(self):
        """Test dangerous commands are blocked."""
        blocked_commands = [
            "rm -rf /",
            "rm -rf /tmp",
            "rm -fr /home",
            "mkfs.ext4 /dev/sda",
            "dd if=/dev/zero of=/dev/sda",
            "shutdown now",
            "reboot",
            "poweroff",
            "halt",
            "sudo rm",
            ":(){:|:&};:",
            "kill -9 -1",
            "killall python",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_blocked_despite_obfuscation(self):
        """Test blocked commands stay blocked when written differently."""
        blocked_commands = [
            # Extra or alternative whitespace must not defeat the match.
            "rm  -rf /",
            "sudo\trm -rf /",
            "kill  -9 -1",
            # Chaining onto a harmless command must not hide the payload.
            "echo hi;rm -rf /",
            "echo hi&&rm -rf /",
            "echo hi || rm -rf /",
            "true\nrm -rf /",
            # Reaching the same binary by another path.
            "/bin/rm -rf /",
            "/usr/bin/rm -rf /home",
            # Flag spelling variants.
            "rm -r -f /home",
            "rm --recursive --force /home",
            # A shell started with -c runs the payload inside.
            'sh -c "rm -rf /"',
            "bash -c 'rm -rf /'",
            'sh -c "echo hi; rm -rf /"',
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_allowed_alongside_blocked_text(self):
        """Test harmless commands that merely mention dangerous words run."""
        allowed_commands = [
            "echo 'rm -rf happens in the sandbox'",
            "grep -r 'rm -rf' docs/",
            "git log --grep='rm -rf'",
        ]
        for cmd in allowed_commands:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_blocked_by_wrappers(self):
        """Test a wrapped or renamed payload is still recognised."""
        blocked_commands = [
            # Wrappers hide the program behind their own options.
            "env rm -rf /home",
            "env -i rm -rf /home",
            "nice -n 5 rm -rf /home",
            "timeout 5 rm -rf /home",
            "xargs rm -rf",
            "busybox rm -rf /home",
            "toybox rm -rf /home",
            "nohup rm -rf /home",
            # A leading assignment is not the program that runs.
            "FOO=1 rm -rf /home",
            "FOO=1 BAR=2 rm -rf /home",
            # Suffix-less aliases of the same utilities.
            "/usr/bin/killall python",
            "/sbin/shutdown -h now",
            "killall\tpython",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_blocked_by_single_ampersand(self):
        """Test a payload chained with a single '&' is not treated as an argument."""
        blocked_commands = [
            "echo hi & rm -rf /home",
            "true & rm -rf /home &",
            "echo hi & shutdown -h now",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_blocked_by_shell_option_bundle(self):
        """Test combined shell flags still expose the inline payload."""
        blocked_commands = [
            "bash -lc 'rm -rf /home'",
            "bash -cl 'rm -rf /home'",
            "sh -ec 'rm -rf /home'",
            "zsh -ic 'rm -rf /home'",
            "powershell -NoProfile -Command 'rm -rf /home'",
            "cmd /c rd /s /q C:/Windows",
            "cmd.exe /c del /f /s /q C:/logs",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_blocked_by_recursive_removal(self):
        """Test a recursive removal is blocked even without --force."""
        blocked_commands = [
            "rm -r /home",
            "rm -R /home",
            "rm -fR /home",
            "rm --recursive /home",
            # GNU long options may be abbreviated to any unique prefix.
            "rm --rec /home",
            "rm --recurs /home",
            # PowerShell parameters are case-insensitive and unrelated to POSIX flags.
            "rm -Recurse -Force C:/some-dir",
            "rm -recurse C:/some-dir",
            # A line continuation must not hide the flags from the check.
            "rm -r\\\n-f /home",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_blocked_by_opaque_payload(self):
        """Test payloads that cannot be inspected from their text are refused."""
        blocked_commands = [
            "echo $(rm -rf /home)",
            "echo `rm -rf /home`",
            "bash -c 'echo $(rm -rf /home)'",
            "powershell -EncodedCommand ZQBjAGgAbwA=",
            "powershell -enc ZQBjAGgAbwA=",
            # An unbalanced quote means the analysis cannot be trusted.
            "echo 'unterminated",
        ]
        for cmd in blocked_commands:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"

    def test_is_safe_command_allowed_for_quoted_text_and_arguments(self):
        """Test commands whose dangerous-looking text is only data are allowed."""
        allowed_commands = [
            "echo 'rm -rf happens inside the sandbox'",
            "echo 'shutdown is documented here'",
            "grep -r 'rm -rf' docs/",
            "grep -rn 'killall python' astrbot/",
            "git log --grep='rm -rf'",
            "ls | grep rm",
            "which rm",
            "rm file.txt",
            "rm -f file.txt",
            # Everything after "--" is a file name, even if it looks like a flag.
            "rm -- -r",
            "rm -f -- -rf",
            "kill -15 123",
            "dd --help",
            "python -c 'print(1)'",
            "busybox ls",
        ]
        for cmd in allowed_commands:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_custom_entries_match_quoted_tokens(self):
        """Test custom blocklist entries cannot be hidden with quoting."""
        blocked = [
            ("'curl' http://example.com", ("curl",)),
            ("curl http://example.com", ("curl",)),
            ("/usr/bin/curl http://example.com", ("curl",)),
            ("sh -c \"'curl' http://example.com\"", ("curl",)),
        ]
        for cmd, commands in blocked:
            assert _is_safe_command(cmd, "blocklist", commands) is False, (
                f"Command '{cmd}' with {commands} should be blocked"
            )
        # Custom entries only match the command position, so quoted data and
        # arguments that merely mention the entry stay allowed.
        allowed = [
            ("grep -r 'curl' docs/", ("curl",)),
            ("echo 'curl'", ("curl",)),
            ("cat 'curl'", ("curl",)),
            ("echo 'EXAMPLE'", ("EXAMPLE",)),
            ("echo 'my prog'", ("my prog",)),
            ("grep -r 'rm -rf' docs/", ("rm -rf",)),
        ]
        for cmd, commands in allowed:
            assert _is_safe_command(cmd, "blocklist", commands) is True, (
                f"Command '{cmd}' with {commands} should be allowed"
            )

    def test_is_safe_command_uses_configured_entry_granularity(self):
        """Test each configured entry blocks only the commands it names."""
        assert _is_safe_command("rm -rf /home", "blocklist", ("rm -r",)) is True
        assert _is_safe_command("rm -r /home", "blocklist", ("rm -r",)) is False
        assert _is_safe_command("rm -r /home", "blocklist", ("rm -rf",)) is True
        assert _is_safe_command("rm -rf /home", "blocklist", ("rm -rf",)) is False
        assert _is_safe_command("rd /s /q C:/tmp", "blocklist", ("rm -r",)) is True
        assert _is_safe_command("del /s /q C:/tmp", "blocklist", ("rm -r",)) is True
        assert _is_safe_command("kill -SIGKILL 1", "blocklist", ("kill -9",)) is False
        assert _is_safe_command("pkill -SIGKILL x", "blocklist", ("kill -9",)) is False
        assert _is_safe_command("kill -9 1", "blocklist", ("kill -9",)) is False

    def test_is_safe_command_empty_blocklist_fails_closed(self):
        """Test lines that cannot be analysed statically stay rejected."""
        assert _is_safe_command("echo $(date)", "blocklist", ()) is False
        assert _is_safe_command("echo hi", "blocklist", ()) is True

    def test_is_safe_command_checks_env_split_string_payload(self):
        """Test env -S / --split-string payloads are inspected recursively."""
        blocked = [
            "env -S 'rm -rf /'",
            "env --split-string='rm -rf /'",
            "env -S'rm -rf /'",
            "env --split-string 'shutdown now'",
            "env -iS 'rm -rf /'",
            "env -vS 'rm -rf /'",
            "env -iS'rm -rf /'",
            "env --split='rm -rf /'",
            "env --split-str='rm -rf /'",
            "env -S \"-i 'rm' -rf /\"",
            "env -S \"-- 'rm' -rf /\"",
            "env -S \"-u FOO 'rm' -rf /\"",
            # A lone '-' is equivalent to -i and continues option parsing.
            "env - 'rm' -rf /",
            # GNU long options accept any unambiguous prefix.
            "env --s 'rm -rf /'",
            "env --sp 'rm -rf /'",
            "env --u FOO 'rm' -rf /",
            "env --un FOO 'rm' -rf /",
            "env --ch /tmp 'rm' -rf /",
            # GNU env -S backslash escapes split arguments.
            "env -S 'rm\\_-rf\\_/'",
            # A single-quoted payload still treats \_ as an argument separator.
            "env -S \"'rm\\_-rf\\_/'\"",
        ]
        for cmd in blocked:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"
        allowed = [
            "env -S 'echo hi'",
            "env --split-string='echo hi'",
            "env -iS 'echo hi'",
            "env --split='echo hi'",
            "env - 'echo' hi",
            # The split payload is an argument list, not a shell line.
            "env -S 'echo hi' rm -rf /",
        ]
        for cmd in allowed:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_checks_eval_and_find_exec(self):
        """Test commands that run a payload are inspected, not matched as text."""
        blocked = [
            "eval rm -rf /",
            "eval 'rm -rf /'",
            "coproc rm -rf /",
            "find . -exec rm -rf {} +",
            "find . -exec 'rm' '-rf' / +",
            # Shell builtins that run a payload.
            "builtin eval rm -rf /",
            "builtin eval 'rm -rf /'",
            # A named coprocess still runs its command.
            "coproc foo rm -rf /",
            # ANSI-C quoting hides the program name from shlex.
            "eval $'rm' -rf /",
        ]
        for cmd in blocked:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"
        allowed = [
            "eval echo hi",
            "find . -name '*.py'",
            "find . -exec echo {} +",
            # Option values may look like find actions.
            "find . -name -exec",
            "find . -name '-exec'",
        ]
        for cmd in allowed:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_skips_wrapper_option_values(self):
        """Test options taking a value do not hide the wrapped command."""
        blocked = [
            "xargs -I {} 'rm' -rf {}",
            "xargs -I {} '/bin/rm' '-rf' '/'",
            "timeout -k 1 5 'rm' -rf /",
            "timeout -k 1 5 '/bin/rm' '-rf' '/'",
            # Boolean wrapper flags must not swallow the next token.
            "timeout -f 5 rm -rf /",
            "setsid -f rm -rf /",
            "time -a rm -rf /",
            # ionice options taking a value.
            "ionice -c 3 rm -rf /",
            "ionice -n 7 rm -rf /",
            # exec -a sets argv[0] and still runs the following command.
            "exec -a foo rm -rf /",
            "exec -c -a foo rm -rf /",
            "exec -l -a foo rm -rf /",
            "exec -a foo sh -c 'rm -rf /'",
            "env -S 'exec -a foo rm -rf /'",
            # xargs options taking a value.
            "xargs --max-chars 500 rm -rf /",
            "xargs --process-slot-var X rm -rf /",
            "xargs -f /tmp/list rm -rf /",
            # Subshells, function bodies and grouped commands still run.
            "coproc foo ( rm -rf / )",
            "coproc ( rm -rf / )",
            "( rm -rf / )",
            "f() { rm -rf /; }",
            # Parentheses without spaces must not hide the command.
            "(rm -rf /)",
            "(rm -rf / )",
            "true && (rm -rf /)",
            "echo hi; (rm -rf /)",
            "sh -c '(rm -rf /)'",
            "eval '(rm -rf /)'",
            "env -S '(rm -rf /)'",
            "coproc (rm -rf /)",
            "coproc foo (rm -rf /)",
            # Function definitions with or without spaces still run their body.
            "f(){ rm -rf /; }",
            "f(){ rm -rf /; }; f",
            "foo () { rm -rf /; }",
            "f () { rm -rf /; }",
            "function f(){ rm -rf /; }",
            "function f () { rm -rf /; }",
            # GNU long option prefixes for wrapper value options.
            "xargs --max-c 500 rm -rf /",
            "xargs --max-a 1 rm -rf /",
            "timeout --signa KILL 5 rm -rf /",
            "timeout --kill-a 1 5 rm -rf /",
            "time --out x rm -rf /",
            "time --forma x rm -rf /",
            "ionice --classd 3 rm -rf /",
            "ionice --pi 123 rm -rf /",
            # Per-wrapper long option tables: boolean abbreviations must not
            # swallow the command, and ambiguous value options must.
            "setsid --c rm -rf /",
            "setsid --c sh -c 'rm -rf /'",
            "setsid --c /bin/rm -rf /",
            "time --a rm -rf /",
            "time --a sh -c 'rm -rf /'",
            "/usr/bin/time --a rm -rf /",
            "command time --a rm -rf /",
            "env time --a rm -rf /",
            "timeout --s KILL 5 rm -rf /",
            "xargs --a /tmp/list rm -rf /",
            "stdbuf --e 0 rm -rf /",
            "ionice --c 3 rm -rf /",
            "ionice --u 0 rm -rf /",
            # Numeric kill signal spellings.
            "kill -n 9 1",
            "kill -n9 1",
            "kill -s 09 1",
            "kill -s +9 1",
            "kill -09 1",
            "kill --signal=09 1",
            # Short-option clusters and long-option prefixes.
            "time -af %e rm -rf /",
            "time -pf %e rm -rf /",
            "xargs -rn 1 rm -rf /",
            "xargs -0rn 1 rm -rf /",
            "timeout -vk 5 10 rm -rf /",
            "ionice -tc 3 rm -rf /",
            "exec -la foo rm -rf /",
            "kill --sig=9 1",
            "kill --s=9 1",
            "kill --sign=9 1",
            "kill --sig 9 1",
            "pkill -9 rm",
            # kill options that take values before the signal.
            "kill -q 5 -9 1",
            "kill -q 5 --signal=9 1",
            "kill --queue 5 -9 1",
            "kill --timeout 1000 -9 1",
            "kill --timeout 1000 --signal=9 1",
            "kill -a -9 1",
            "kill -a --signal=9 1",
            "kill --all -9 1",
            "kill -r -9 1",
            "kill -r --signal=9 1",
            "kill --require-handler --signal=9 1",
            # pkill options before the signal, and signal aliases.
            "pkill -s 1 -9 rm",
            "pkill -s 1 --signal=9 rm",
            "pkill -s 1 --signal=KILL rm",
            "pkill -s 1 -KILL rm",
            "pkill -q 1 -9 rm",
            "pkill -O 10 -9 rm",
            "pkill -r R -9 rm",
            "pkill -d X -9 rm",
            "pkill --uid 0 --signal=9 rm",
            "pkill --euid 0 --signal=9 rm",
            "pkill --pgroup 1 -9 rm",
            "pkill -signal KILL rm",
            "pkill -signal 9 rm",
            "pkill -sig KILL rm",
            "pkill -sig=9 rm",
            "pkill -sign=9 rm",
            "pkill -signal=9 rm",
            "pkill -+9 rm",
            # Signal aliases are recognised, so a later -9 is still found.
            "pkill -RTMIN+1 -9 rm",
            "pkill -CLD -9 rm",
            "pkill -IOT -9 rm",
            # Abbreviated long options and signal names.
            "rm --r -f /",
            "kill -s KILL 1",
            "kill -s SIGKILL 1",
            "kill -KILL 1",
            # "-sig..." and "-sIG..." are signal spellings, not -s values.
            "kill -sigkill 1",
            "/usr/bin/kill -sigkill 1",
            "command kill -sigkill 1",
            "busybox kill -sigkill 1",
            "kill -sIgKILL 1",
            "kill -sIGKILL 1",
            "kill -sigKILL 1",
            "kill -a -sigkill 1",
            "kill -q 5 -sigkill 1",
            "kill --timeout 1000 -sigkill 1",
            "kill -sigkill -1",
        ]
        for cmd in blocked:
            assert _is_safe_command(cmd) is False, f"Command '{cmd}' should be blocked"
        allowed = [
            "xargs -I {} echo {}",
            "timeout -k 1 5 echo hi",
            "timeout -f 5 echo hi",
            "setsid -f echo hi",
            "time -a echo hi",
            "ionice -c 3 echo hi",
            "exec -a foo echo hi",
            "( echo hi )",
            "f() { echo hi; }",
            "f(){ echo hi; }",
            "function f { echo hi; }",
            "kill -15 1",
            # "--" and operands are not signals.
            "kill -- -9",
            "kill -15 -9",
            "kill -s TERM -- -9",
            # Boolean long options and valid signals.
            "setsid --ctty echo hi",
            "time --append echo hi",
            "timeout --signal KILL 5 echo hi",
            "xargs --arg-file /tmp/list echo hi",
            "stdbuf --error 0 echo hi",
            "ionice --class 3 echo hi",
            "ionice --uid 0 echo hi",
            "kill -n 15 1",
            "kill -s 15 1",
            "time -a echo hi",
            "xargs -n 1 echo hi",
            "timeout -k 5 10 echo hi",
            "time -af %e echo hi",
            "kill --signal=15 1",
            "kill --signal TERM 1",
            "kill --signal=TERM 1",
            # pkill's -n is --newest and -s is --session, not a signal.
            "pkill -n 9 rm",
            "pkill -s 1 rm",
            "pkill -f pattern",
            "pkill -u user",
            # Non-KILL signals and aliases are allowed, like pkill -15.
            "pkill -RTMIN+1 rm",
            "pkill -CLD rm",
            "pkill -IOT rm",
            "pkill -RTMAX rm",
            # kill signal spellings that are not the KILL signal.
            "kill -s TERM 1",
            "kill -l 9",
            "kill -sIGTERM 1",
            "kill -sigterm 1",
        ]
        for cmd in allowed:
            assert _is_safe_command(cmd) is True, f"Command '{cmd}' should be allowed"

    def test_is_safe_command_custom_entries_after_wrappers(self):
        """Test custom entries match the command a wrapper would run."""
        blocked = [
            ("sudo 'curl' x", ("curl",)),
            ("sudo -u root 'curl' x", ("curl",)),
            ("doas 'curl' x", ("curl",)),
            # sudo -s/-i/--shell run the remaining arguments as a shell line.
            ("sudo -s 'curl x'", ("curl",)),
            ("sudo -i 'rm -rf /'", ("rm -rf",)),
            ("sudo -u root -s 'curl x'", ("curl",)),
            ("sudo --shell 'curl x'", ("curl",)),
            # -h consumes a host argument before the command.
            ("sudo -h host 'curl' x", ("curl",)),
            ("sudo -h host 'rm' -rf /", ("rm -rf",)),
            # Boolean wrapper flags do not consume the command.
            ("timeout -f 5 curl x", ("curl",)),
            ("setsid -f curl x", ("curl",)),
            ("time -a curl x", ("curl",)),
            # ionice options taking a value.
            ("ionice -c 3 curl x", ("curl",)),
            ("exec -a foo curl x", ("curl",)),
            ("(curl x)", ("curl",)),
            ("(rm -rf /)", ("rm -rf",)),
            ("time -af %e curl", ("curl",)),
        ]
        for cmd, commands in blocked:
            assert _is_safe_command(cmd, "blocklist", commands) is False, (
                f"Command '{cmd}' with {commands} should be blocked"
            )
        # Custom entries only match the command position, never arguments.
        allowed = [
            ("echo curl", ("curl",)),
            ("cat /tmp/curl", ("curl",)),
            ("grep -r curl docs/", ("curl",)),
            ("env -S 'grep -r curl docs/'", ("curl",)),
        ]
        for cmd, commands in allowed:
            assert _is_safe_command(cmd, "blocklist", commands) is True, (
                f"Command '{cmd}' with {commands} should be allowed"
            )


class TestLocalShellComponent:
    """Tests for LocalShellComponent."""

    @pytest.mark.asyncio
    async def test_exec_safe_command(self):
        """Test executing a safe command."""
        shell = LocalShellComponent()
        result = await shell.exec("echo hello")
        assert result["exit_code"] == 0
        assert "hello" in result["stdout"]

    @pytest.mark.asyncio
    async def test_exec_blocked_command(self):
        """Test executing a blocked command raises PermissionError."""
        shell = LocalShellComponent()
        with pytest.raises(PermissionError) as exc_info:
            await shell.exec("rm -rf /")
        assert "Blocked unsafe shell command" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_exec_respects_explicit_command_lists(self):
        shell = LocalShellComponent()
        # Custom entries match the command position, not arbitrary arguments.
        with pytest.raises(PermissionError):
            await shell.exec("EXAMPLE", commands=("EXAMPLE",))
        result = await shell.exec("echo example", commands=("EXAMPLE",))
        assert result["stdout"].strip() == "example"
        result = await shell.exec("echo example", commands=())
        assert result["stdout"].strip() == "example"
        with pytest.raises(PermissionError):
            await shell.exec("echo example", command_mode="allowlist", commands=())

    @pytest.mark.asyncio
    async def test_exec_with_timeout(self):
        """Test command with timeout."""
        shell = LocalShellComponent()
        # Sleep command should complete within timeout
        result = await shell.exec("echo test", timeout=5)
        assert result["exit_code"] == 0

    @pytest.mark.asyncio
    async def test_exec_with_cwd(self, tmp_path):
        """Test command execution with custom working directory."""
        shell = LocalShellComponent()
        # Create a test file
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            # Build a per-shell command: PowerShell needs the call operator
            # (&) for quoted, space-containing executables; POSIX shells take
            # the plain quoted form.
            if os.name == "nt":
                command = (
                    f"& '{sys.executable}' -c \"print(open(r'{test_file}').read())\""
                )
            else:
                command = (
                    f"{shlex.quote(sys.executable)} -c "
                    f'"print(open({str(test_file)!r}).read())"'
                )
            result = await shell.exec(
                command,
                cwd=str(tmp_path),
            )
            assert result["exit_code"] == 0

    @pytest.mark.asyncio
    async def test_exec_with_env(self):
        """Test command execution with custom environment variables."""
        shell = LocalShellComponent()
        if os.name == "nt":
            command = (
                f"& '{sys.executable}' -c "
                "\"import os; print(os.environ.get('TEST_VAR', ''))\""
            )
        else:
            command = (
                f"{shlex.quote(sys.executable)} -c "
                "\"import os; print(os.environ.get('TEST_VAR', ''))\""
            )
        result = await shell.exec(
            command,
            env={"TEST_VAR": "test_value"},
        )
        assert result["exit_code"] == 0
        assert "test_value" in result["stdout"]


class TestLocalPythonComponent:
    """Tests for LocalPythonComponent."""

    @pytest.mark.asyncio
    async def test_exec_simple_code(self):
        """Test executing simple Python code."""
        python = LocalPythonComponent()
        result = await python.exec("print('hello')")
        assert result["data"]["output"]["text"] == "hello\n"

    @pytest.mark.asyncio
    async def test_exec_with_error(self):
        """Test executing Python code with error."""
        python = LocalPythonComponent()
        result = await python.exec("raise ValueError('test error')")
        assert "test error" in result["data"]["error"]

    @pytest.mark.asyncio
    async def test_exec_with_timeout(self):
        """Test Python execution with timeout."""
        python = LocalPythonComponent()
        # This should timeout
        result = await python.exec("import time; time.sleep(10)", timeout=1)
        assert "timed out" in result["data"]["error"].lower()

    @pytest.mark.asyncio
    async def test_exec_silent_mode(self):
        """Test Python execution in silent mode."""
        python = LocalPythonComponent()
        result = await python.exec("print('hello')", silent=True)
        assert result["data"]["output"]["text"] == ""

    @pytest.mark.asyncio
    async def test_exec_return_value(self):
        """Test Python execution returns value correctly."""
        python = LocalPythonComponent()
        result = await python.exec("result = 1 + 1\nprint(result)")
        assert "2" in result["data"]["output"]["text"]


class TestLocalFileSystemComponent:
    """Tests for LocalFileSystemComponent."""

    @pytest.mark.asyncio
    async def test_create_file(self, tmp_path):
        """Test creating a file."""
        fs = LocalFileSystemComponent()
        test_path = tmp_path / "test.txt"

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            result = await fs.create_file(str(test_path), "test content")
            assert result["success"] is True
            assert test_path.exists()
            assert test_path.read_text() == "test content"

    @pytest.mark.asyncio
    async def test_read_file(self, tmp_path):
        """Test reading a file."""
        fs = LocalFileSystemComponent()
        test_path = tmp_path / "test.txt"
        test_path.write_text("test content")

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            result = await fs.read_file(str(test_path))
            assert result["success"] is True
            assert result["content"] == "test content"

    @pytest.mark.asyncio
    async def test_write_file(self, tmp_path):
        """Test writing to a file."""
        fs = LocalFileSystemComponent()
        test_path = tmp_path / "test.txt"

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            result = await fs.write_file(str(test_path), "new content")
            assert result["success"] is True
            assert test_path.read_text() == "new content"

    @pytest.mark.asyncio
    async def test_delete_file(self, tmp_path):
        """Test deleting a file."""
        fs = LocalFileSystemComponent()
        test_path = tmp_path / "test.txt"
        test_path.write_text("test")

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            result = await fs.delete_file(str(test_path))
            assert result["success"] is True
            assert not test_path.exists()

    @pytest.mark.asyncio
    async def test_delete_directory(self, tmp_path):
        """Test deleting a directory."""
        fs = LocalFileSystemComponent()
        test_dir = tmp_path / "testdir"
        test_dir.mkdir()
        (test_dir / "file.txt").write_text("test")

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            result = await fs.delete_file(str(test_dir))
            assert result["success"] is True
            assert not test_dir.exists()

    @pytest.mark.asyncio
    async def test_list_dir(self, tmp_path):
        """Test listing directory contents."""
        fs = LocalFileSystemComponent()
        # Create test files
        (tmp_path / "file1.txt").write_text("content1")
        (tmp_path / "file2.txt").write_text("content2")
        (tmp_path / ".hidden").write_text("hidden")

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            # Without hidden files
            result = await fs.list_dir(str(tmp_path), show_hidden=False)
            assert result["success"] is True
            assert "file1.txt" in result["entries"]
            assert "file2.txt" in result["entries"]
            assert ".hidden" not in result["entries"]

            # With hidden files
            result = await fs.list_dir(str(tmp_path), show_hidden=True)
            assert ".hidden" in result["entries"]

    @pytest.mark.asyncio
    async def test_read_nonexistent_file(self, tmp_path):
        """Test reading a non-existent file raises error."""
        fs = LocalFileSystemComponent()

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.local.get_astrbot_root",
                return_value=str(tmp_path),
            ),
        ):
            # Should raise FileNotFoundError
            with pytest.raises(FileNotFoundError):
                await fs.read_file(str(tmp_path / "nonexistent.txt"))


class TestComputerBooterBase:
    """Tests for ComputerBooter base class interface."""

    def test_base_class_is_protocol(self):
        """Test ComputerBooter has expected interface."""
        booter = LocalBooter()
        assert hasattr(booter, "fs")
        assert hasattr(booter, "python")
        assert hasattr(booter, "shell")
        assert hasattr(booter, "boot")
        assert hasattr(booter, "shutdown")
        assert hasattr(booter, "upload_file")
        assert hasattr(booter, "download_file")
        assert hasattr(booter, "available")


class TestShipyardBooter:
    """Tests for ShipyardBooter."""

    @pytest.mark.asyncio
    async def test_shipyard_shell_unwraps_bay_exec_response(self):
        """Bay exec responses keep shell output under the data field."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "success": True,
                    "return_code": 0,
                    "stdout": "hello_from_shipyard_bay\n/workspace\n",
                    "stderr": "",
                    "pid": 16,
                    "process_id": None,
                    "error": None,
                },
                "error": None,
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec(
            "echo hello_from_shipyard_bay && pwd"
        )

        assert result["stdout"] == "hello_from_shipyard_bay\n/workspace\n"
        assert result["stderr"] == ""
        assert result["exit_code"] == 0
        assert result["success"] is True

    @pytest.mark.asyncio
    async def test_shipyard_shell_keeps_flat_exec_response_compatible(self):
        """Flat shell responses remain compatible with ShipyardShellWrapper."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": True,
                "stdout": "hello_from_legacy_shell\n/workspace\n",
                "stderr": "",
                "exit_code": 0,
                "execution_id": "exec-legacy",
                "execution_time_ms": 45,
                "command": "echo hello_from_legacy_shell && pwd",
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec(
            "echo hello_from_legacy_shell && pwd"
        )

        assert result == {
            "stdout": "hello_from_legacy_shell\n/workspace\n",
            "stderr": "",
            "exit_code": 0,
            "success": True,
            "execution_id": "exec-legacy",
            "execution_time_ms": 45,
            "command": "echo hello_from_legacy_shell && pwd",
        }

    @pytest.mark.asyncio
    async def test_shipyard_shell_maps_nonzero_return_code(self):
        """A non-zero Bay return_code is exposed as exit_code and failure."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "success": False,
                    "return_code": 3,
                    "stdout": "",
                    "stderr": "oops",
                },
                "error": None,
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec("echo oops >&2; exit 3")

        assert result["stdout"] == ""
        assert result["stderr"] == "oops"
        assert result["exit_code"] == 3
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_shipyard_shell_failure_without_success_field(self):
        """A nonzero return code without `success` is reported as a failure."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={"data": {"return_code": 1, "stdout": "", "stderr": ""}}
        )

        result = await ShipyardShellWrapper(raw_shell).exec("false")

        assert result["exit_code"] == 1
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_shipyard_shell_keeps_envelope_error(self):
        """A nested `data.error = None` must not hide the envelope error."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": False,
                "data": {
                    "success": False,
                    "return_code": 1,
                    "stdout": "",
                    "stderr": "",
                    "error": None,
                },
                "error": "Ship returned 500: exec failed",
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec("false")

        assert result["stderr"] == "Ship returned 500: exec failed"
        assert result["exit_code"] == 1
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_shipyard_file_tools_unwrap_bay_exec_response(self):
        """Bay file responses keep their payload under the data field too."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardFileSystemWrapper,
        )

        raw_fs = MagicMock()
        raw_fs.read_file = AsyncMock(
            return_value={
                "success": True,
                "data": {"content": "hello-file", "path": "probe.txt", "size": 10},
                "error": None,
            },
        )
        raw_fs.list_dir = AsyncMock(
            return_value={
                "success": True,
                "data": {
                    "files": [{"name": "probe.txt", "is_file": True}],
                    "current_path": "/workspace",
                },
                "error": None,
            },
        )

        wrapper = ShipyardFileSystemWrapper(raw_fs, MagicMock())

        read_result = await wrapper.read_file("probe.txt")
        assert read_result["content"] == "hello-file"
        assert "data" not in read_result

        list_result = await wrapper.list_dir(".")
        assert list_result["files"] == [{"name": "probe.txt", "is_file": True}]
        assert list_result["current_path"] == "/workspace"
        assert "data" not in list_result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "kwargs", "inner"),
        [
            (
                "create_file",
                {"path": "probe.txt", "content": "hello-file"},
                {"success": True, "path": "probe.txt", "size": 10},
            ),
            (
                "write_file",
                {"path": "probe.txt", "content": "hello-file"},
                {"success": True, "path": "probe.txt", "bytes_written": 10},
            ),
            (
                "delete_file",
                {"path": "probe.txt"},
                {"success": True, "path": "probe.txt"},
            ),
            (
                "edit_file",
                {"path": "probe.txt", "old_string": "a", "new_string": "b"},
                {"success": True, "replacements": 1},
            ),
        ],
    )
    async def test_shipyard_remaining_file_tools_unwrap_bay_exec_response(
        self, method, kwargs, inner
    ):
        """Every fs wrapper flattens the envelope, not only read_file/list_dir."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardFileSystemWrapper,
        )

        raw_fs = MagicMock()
        setattr(
            raw_fs,
            method,
            AsyncMock(return_value={"success": True, "data": inner, "error": None}),
        )

        wrapper = ShipyardFileSystemWrapper(raw_fs, MagicMock())
        result = await getattr(wrapper, method)(**kwargs)

        for key, value in inner.items():
            assert result[key] == value
        assert "data" not in result

    @pytest.mark.asyncio
    async def test_shipyard_shell_envelope_failure_wins_over_data_success(self):
        """A failed request is not reported as a success by data.success."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": False,
                "data": {
                    "success": True,
                    "return_code": 0,
                    "stdout": "stale-body",
                    "stderr": "",
                    "error": None,
                },
                "error": "Ship returned 500: exec failed",
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec("echo hi")

        assert result["success"] is False
        assert result["stderr"] == "Ship returned 500: exec failed"

    @pytest.mark.asyncio
    async def test_shipyard_shell_envelope_failure_without_data(self):
        """A request-level failure carrying no `data` is still a failure."""
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardShellWrapper,
        )

        raw_shell = MagicMock()
        raw_shell.exec = AsyncMock(
            return_value={
                "success": False,
                "data": None,
                "error": "Ship returned 500: exec failed",
            },
        )

        result = await ShipyardShellWrapper(raw_shell).exec("echo hi")

        assert result["stdout"] == ""
        assert result["stderr"] == "Ship returned 500: exec failed"
        assert result["exit_code"] is None
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_shipyard_booter_init(self):
        """Test ShipyardBooter initialization."""
        with patch(
            "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardClient"
        ):
            from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
                ShipyardBooter,
            )

            booter = ShipyardBooter(
                endpoint_url="http://localhost:8080",
                access_token="test_token",
                ttl=3600,
                session_num=10,
            )
            assert booter._ttl == 3600
            assert booter._session_num == 10

    @pytest.mark.asyncio
    async def test_shipyard_booter_boot(self):
        """Test ShipyardBooter boot method."""
        mock_ship = MagicMock()
        mock_ship.id = "test-ship-id"
        mock_ship.fs = MagicMock()
        mock_ship.python = MagicMock()
        mock_ship.shell = MagicMock()

        mock_client = MagicMock()
        mock_client.create_ship = AsyncMock(return_value=mock_ship)

        with patch(
            "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardClient",
            return_value=mock_client,
        ):
            from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
                ShipyardBooter,
            )

            booter = ShipyardBooter(
                endpoint_url="http://localhost:8080",
                access_token="test_token",
            )
            await booter.boot("test-session")
            assert booter._ship == mock_ship

    @pytest.mark.asyncio
    async def test_shipyard_available_healthy(self):
        """Test ShipyardBooter available when healthy."""
        mock_ship = MagicMock()
        mock_ship.id = "test-ship-id"

        mock_client = MagicMock()
        mock_client.get_ship = AsyncMock(return_value={"status": 1})

        with patch(
            "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardClient",
            return_value=mock_client,
        ):
            from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
                ShipyardBooter,
            )

            booter = ShipyardBooter(
                endpoint_url="http://localhost:8080",
                access_token="test_token",
            )
            booter._ship = mock_ship
            booter._sandbox_client = mock_client

            result = await booter.available()
            assert result is True

    @pytest.mark.asyncio
    async def test_shipyard_available_unhealthy(self):
        """Test ShipyardBooter available when unhealthy."""
        mock_ship = MagicMock()
        mock_ship.id = "test-ship-id"

        mock_client = MagicMock()
        mock_client.get_ship = AsyncMock(return_value={"status": 0})

        with patch(
            "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardClient",
            return_value=mock_client,
        ):
            from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
                ShipyardBooter,
            )

            booter = ShipyardBooter(
                endpoint_url="http://localhost:8080",
                access_token="test_token",
            )
            booter._ship = mock_ship
            booter._sandbox_client = mock_client

            result = await booter.available()
            assert result is False


class TestBoxliteBooter:
    """Tests for BoxliteBooter."""

    @pytest.mark.asyncio
    async def test_boxlite_booter_init(self):
        """Test BoxliteBooter can be instantiated via __new__."""
        # Need to mock boxlite module before importing
        mock_boxlite = MagicMock()
        mock_boxlite.SimpleBox = MagicMock()

        with patch.dict(sys.modules, {"boxlite": mock_boxlite}):
            from astrbot.core.astr_agent_runtime.computer.booters.boxlite import (
                BoxliteBooter,
            )

            # Just verify class exists and can be instantiated (boot is async)
            booter = BoxliteBooter.__new__(BoxliteBooter)
            assert booter is not None


class TestComputerClient:
    """Tests for computer_client module functions."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("runtime", [None, "none", "local"])
    async def test_get_booter_requires_explicit_runtime(self, runtime):
        """An omitted runtime must not start or reuse a computer environment."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        provider_settings = {} if runtime is None else {"computer_use_runtime": runtime}
        context = MagicMock()
        context.get_config.return_value = {"provider_settings": provider_settings}
        with (
            patch.object(computer_client, "get_local_booter") as get_local_booter,
            patch.object(computer_client, "session_booter", {"session": MagicMock()}),
        ):
            if runtime == "local":
                result = await computer_client.get_booter(context, "session")
                assert result is get_local_booter.return_value
                get_local_booter.assert_called_once_with()
            else:
                with pytest.raises(RuntimeError, match="disabled by configuration"):
                    await computer_client.get_booter(context, "session")
                get_local_booter.assert_not_called()

    def test_get_local_booter(self):
        """Test get_local_booter returns singleton LocalBooter."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        # Clear the global booter to test singleton
        computer_client.local_booter = None

        booter1 = computer_client.get_local_booter()
        booter2 = computer_client.get_local_booter()

        assert isinstance(booter1, LocalBooter)
        assert booter1 is booter2  # Same instance (singleton)

        # Reset for other tests
        computer_client.local_booter = None

    @pytest.mark.asyncio
    async def test_shutdown_local_booter_clears_singleton(self):
        """Test local managed resources are released during lifecycle shutdown."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        booter = MagicMock(spec=LocalBooter)
        booter.shutdown = AsyncMock()
        computer_client.local_booter = booter

        await computer_client.shutdown_local_booter()

        booter.shutdown.assert_awaited_once()
        assert computer_client.local_booter is None

    @pytest.mark.asyncio
    async def test_get_booter_shipyard(self):
        """Test get_booter with shipyard type."""
        from astrbot.core.astr_agent_runtime.computer import computer_client
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardBooter,
        )

        # Clear session booter
        computer_client.session_booter.clear()

        mock_context = MagicMock()
        mock_config = MagicMock()
        mock_config.get = lambda key, default=None: {
            "provider_settings": {
                "computer_use_runtime": "sandbox",
                "sandbox": {
                    "booter": "shipyard",
                    "shipyard_endpoint": "http://localhost:8080",
                    "shipyard_access_token": "test_token",
                    "shipyard_ttl": 3600,
                    "shipyard_max_sessions": 10,
                },
            }
        }.get(key, default)
        mock_context.get_config = MagicMock(return_value=mock_config)

        # Mock the ShipyardBooter
        mock_ship = MagicMock()
        mock_ship.id = "test-ship-id"
        mock_ship.fs = MagicMock()
        mock_ship.python = MagicMock()
        mock_ship.shell = MagicMock()

        mock_booter = MagicMock()
        mock_booter.boot = AsyncMock()
        mock_booter.available = AsyncMock(return_value=True)
        mock_booter.shell = MagicMock()
        mock_booter.upload_file = AsyncMock(return_value={"success": True})

        with (
            patch.object(ShipyardBooter, "boot", new=AsyncMock()),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client._sync_skills_to_sandbox",
                AsyncMock(),
            ),
        ):
            # Directly set the booter in the session
            computer_client.session_booter["test-session-id"] = mock_booter

            booter = await computer_client.get_booter(mock_context, "test-session-id")
            assert booter is mock_booter

        # Cleanup
        computer_client.session_booter.clear()

    @pytest.mark.asyncio
    async def test_get_booter_unknown_type(self):
        """Test get_booter with unknown booter type raises ValueError."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        computer_client.session_booter.clear()

        mock_context = MagicMock()
        mock_config = MagicMock()
        mock_config.get = lambda key, default=None: {
            "provider_settings": {
                "computer_use_runtime": "sandbox",
                "sandbox": {
                    "booter": "unknown_type",
                },
            }
        }.get(key, default)
        mock_context.get_config = MagicMock(return_value=mock_config)

        with pytest.raises(ValueError) as exc_info:
            await computer_client.get_booter(mock_context, "test-session-id")
        assert "Unknown booter type" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_get_booter_reuses_existing(self):
        """Test get_booter reuses existing booter for same session."""
        from astrbot.core.astr_agent_runtime.computer import computer_client
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardBooter,
        )

        computer_client.session_booter.clear()

        mock_context = MagicMock()
        mock_config = MagicMock()
        mock_config.get = lambda key, default=None: {
            "provider_settings": {
                "computer_use_runtime": "sandbox",
                "sandbox": {
                    "booter": "shipyard",
                    "shipyard_endpoint": "http://localhost:8080",
                    "shipyard_access_token": "test_token",
                },
            }
        }.get(key, default)
        mock_context.get_config = MagicMock(return_value=mock_config)

        mock_booter = MagicMock()
        mock_booter.boot = AsyncMock()
        mock_booter.available = AsyncMock(return_value=True)
        mock_booter.shell = MagicMock()
        mock_booter.upload_file = AsyncMock(return_value={"success": True})

        with (
            patch.object(ShipyardBooter, "boot", new=AsyncMock()),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client._sync_skills_to_sandbox",
                AsyncMock(),
            ),
        ):
            # Pre-set the booter
            computer_client.session_booter["test-session"] = mock_booter

            booter1 = await computer_client.get_booter(mock_context, "test-session")
            booter2 = await computer_client.get_booter(mock_context, "test-session")
            assert booter1 is booter2

        # Cleanup
        computer_client.session_booter.clear()

    @pytest.mark.asyncio
    async def test_get_booter_rebuild_unavailable(self):
        """Test get_booter rebuilds when existing booter is unavailable."""
        from astrbot.core.astr_agent_runtime.computer import computer_client
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard import (
            ShipyardBooter,
        )

        computer_client.session_booter.clear()

        mock_context = MagicMock()
        mock_config = MagicMock()
        mock_config.get = lambda key, default=None: {
            "provider_settings": {
                "computer_use_runtime": "sandbox",
                "sandbox": {
                    "booter": "shipyard",
                    "shipyard_endpoint": "http://localhost:8080",
                    "shipyard_access_token": "test_token",
                },
            }
        }.get(key, default)
        mock_context.get_config = MagicMock(return_value=mock_config)

        mock_unavailable_booter = MagicMock(spec=ShipyardBooter)
        mock_unavailable_booter.available = AsyncMock(return_value=False)

        mock_new_booter = MagicMock(spec=ShipyardBooter)
        mock_new_booter.boot = AsyncMock()

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardBooter",
                return_value=mock_new_booter,
            ) as mock_booter_cls,
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client._sync_skills_to_sandbox",
                AsyncMock(),
            ),
        ):
            session_id = "test-session-rebuild"
            # Pre-set the unavailable booter
            computer_client.session_booter[session_id] = mock_unavailable_booter

            # get_booter should detect the booter is unavailable and create a new one
            new_booter_instance = await computer_client.get_booter(
                mock_context, session_id
            )

            # Assert that a new booter was created and is now in the session
            mock_booter_cls.assert_called_once()
            mock_new_booter.boot.assert_awaited_once()
            assert new_booter_instance is mock_new_booter
            assert computer_client.session_booter[session_id] is mock_new_booter

        # Cleanup
        computer_client.session_booter.clear()


class TestSyncSkillsToSandbox:
    """Tests for _sync_skills_to_sandbox function."""

    @pytest.mark.asyncio
    async def test_sync_skills_no_skills_dir(self):
        """Test sync does nothing when skills directory doesn't exist."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        mock_booter = MagicMock()
        mock_booter.shell.exec = AsyncMock()
        mock_booter.upload_file = AsyncMock(return_value={"success": True})

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
                return_value="/nonexistent/path",
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.os.path.isdir",
                return_value=False,
            ),
        ):
            await computer_client._sync_skills_to_sandbox(mock_booter)
            mock_booter.upload_file.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_skills_empty_dir(self):
        """Test sync does nothing when skills directory is empty."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        mock_booter = MagicMock()
        mock_booter.shell.exec = AsyncMock()
        mock_booter.upload_file = AsyncMock(return_value={"success": True})

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
                return_value="/tmp/empty",
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.os.path.isdir",
                return_value=True,
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.Path.iterdir",
                return_value=iter([]),
            ),
        ):
            await computer_client._sync_skills_to_sandbox(mock_booter)
            mock_booter.upload_file.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_skills_success(self):
        """Test successful skills sync."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        mock_booter = MagicMock()
        mock_booter.shell.exec = AsyncMock(return_value={"exit_code": 0})
        mock_booter.upload_file = AsyncMock(return_value={"success": True})

        mock_skill_file = MagicMock()
        mock_skill_file.name = "skill.py"
        mock_skill_file.__str__ = lambda: "/tmp/skills/skill.py"

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
                return_value="/tmp/skills",
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.os.path.isdir",
                return_value=True,
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.Path.iterdir",
                return_value=iter([mock_skill_file]),
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_temp_path",
                return_value="/tmp",
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.shutil.make_archive",
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.os.path.exists",
                return_value=True,
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client.os.remove",
            ),
        ):
            # Should not raise
            await computer_client._sync_skills_to_sandbox(mock_booter)
