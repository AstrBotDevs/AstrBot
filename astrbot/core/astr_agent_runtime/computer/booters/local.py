from __future__ import annotations

import asyncio
import locale
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from _thread import LockType
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, cast

if sys.version_info < (3, 14):
    import python_ripgrep
    from python_ripgrep import search

from astrbot.api import logger
from astrbot.core.agent.runtime import Principal
from astrbot.core.astr_agent_runtime.computer.file_read_utils import (
    detect_text_encoding,
    read_local_text_range_sync,
)
from astrbot.core.astr_agent_runtime.computer.process_sandbox import (
    SandboxProcess,
    SandboxSpec,
    SandboxTimeoutError,
    create_process_sandbox,
)
from astrbot.core.astr_agent_runtime.computer.windows_job import WindowsProcessJob
from astrbot.core.config.default import DEFAULT_SHELL_BLOCKLIST
from astrbot.core.utils.astrbot_path import (
    get_astrbot_root,
    get_astrbot_system_tmp_path,
)
from astrbot.core.utils.runtime_env import resolve_windows_shell

from ..olayer import FileSystemComponent, PythonComponent, ShellComponent
from .base import ComputerBooter
from .shipyard_search_file_util import _truncate_long_lines

_DEFAULT_COMMANDS = tuple(DEFAULT_SHELL_BLOCKLIST)
_LOCAL_SANDBOX_MAX_OUTPUT_BYTES = 10 * 1024 * 1024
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


# Separators that end one shell command and start the next.
_SHELL_SEPARATORS = re.compile(r"&&|\|\||[;&|\n\r()]")

# Programs that run their payload, or wrap another program, so the command to
# inspect is not simply the first token.
_WRAPPERS = {
    "builtin",
    "busybox",
    "command",
    "doas",
    "env",
    "exec",
    "ionice",
    "nice",
    "nohup",
    "setsid",
    "stdbuf",
    "sudo",
    "time",
    "timeout",
    "toybox",
    "xargs",
}
# GNU env long options and whether they take a value. getopt_long accepts any
# unambiguous prefix, so prefixes as short as one character are valid.
_ENV_LONG_OPTIONS = {
    "argv0": True,
    "block-signal": False,
    "chdir": True,
    "debug": False,
    "default-signal": False,
    "env0-from": True,
    "help": False,
    "ignore-environment": False,
    "ignore-signal": False,
    "list-signal-handling": False,
    "null": False,
    "quoting-style": True,
    "split-string": True,
    "unset": True,
    "version": False,
}
# sudo short options that take a value; 'h' takes an optional attached value.
_SUDO_VALUE_OPTIONS = "aCcDgpRrTtUu"
_SUDO_OPTIONAL_VALUE_OPTIONS = "h"
_SUDO_LONG_OPTIONS = {
    "askpass": False,
    "auth-type": True,
    "background": False,
    "bell": False,
    "chdir": True,
    "chroot": True,
    "close-from": True,
    "command-timeout": True,
    "edit": False,
    "group": True,
    "help": False,
    "host": True,
    "list": False,
    "login": False,
    "login-class": True,
    "no-update": False,
    "non-interactive": False,
    "other-user": True,
    "preserve-env": False,
    "preserve-groups": False,
    "prompt": True,
    "remove-timestamp": False,
    "reset-timestamp": False,
    "role": True,
    "set-home": False,
    "shell": False,
    "stdin": False,
    "type": True,
    "user": True,
    "validate": False,
    "version": False,
}
# sudo and doas short option letters; options taking a value are listed above.
_SUDO_SHORT_OPTIONS = "AaBbCcDEeghHiKklNnPpRrSsTtUuVv"
# doas options: 'a', 'C' and 'u' take a value; it has no long options.
_DOAS_SHORT_OPTIONS = "aCLnsu"
_DOAS_VALUE_OPTIONS = "aCu"
_DOAS_OPTIONAL_VALUE_OPTIONS = ""
_DOAS_LONG_OPTIONS: dict[str, bool] = {}
# Wrapper options are tracked per program, because the same letter means
# different things to different wrappers: '-f' is a boolean switch for timeout
# but takes a value for time and xargs, and '--c' is a boolean abbreviation of
# setsid's '--ctty' while it takes a value for ionice.
_WRAPPER_SHORT_VALUE_FLAGS = {
    "time": {"-f", "-o"},
    "xargs": {"-a", "-d", "-E", "-f", "-I", "-L", "-n", "-P", "-s"},
    "exec": {"-a"},
    "ionice": {"-c", "-n", "-p", "-P", "-u"},
    "stdbuf": {"-i", "-o", "-e"},
    "timeout": {"-k", "-s"},
    "nice": {"-n"},
}
# Long options mapped to whether they take a value. GNU getopt_long accepts any
# unambiguous prefix, so resolution only considers the wrapper's own options.
_WRAPPER_LONG_OPTIONS: dict[str, dict[str, bool]] = {
    "time": {
        "append": False,
        "format": True,
        "output": True,
        "portability": False,
        "verbose": False,
        "quiet": False,
        "help": False,
        "version": False,
    },
    "xargs": {
        "arg-file": True,
        "delimiter": True,
        "eof": False,
        "replace": False,
        "max-lines": True,
        "max-args": True,
        "max-chars": True,
        "max-procs": True,
        "process-slot-var": True,
        "null": False,
        "interactive": False,
        "no-run-if-empty": False,
        "show-limits": False,
        "verbose": False,
        "exit": False,
        "open-tty": False,
        "help": False,
        "version": False,
    },
    "ionice": {
        "class": True,
        "classdata": True,
        "pid": True,
        "pgid": True,
        "uid": True,
        "ignore": False,
        "help": False,
        "version": False,
    },
    "stdbuf": {"input": True, "output": True, "error": True},
    "timeout": {
        "preserve-status": False,
        "foreground": False,
        "signal": True,
        "kill-after": True,
        "verbose": False,
        "help": False,
        "version": False,
    },
    "setsid": {
        "ctty": False,
        "fork": False,
        "wait": False,
        "help": False,
        "version": False,
    },
    "nice": {"adjustment": True, "help": False, "version": False},
    "nohup": {"help": False, "version": False},
}
# find options that consume the following token as their value, so a value
# such as '-exec' is not mistaken for an action.
_FIND_VALUE_OPTIONS = {
    "-amin",
    "-anewer",
    "-atime",
    "-cmin",
    "-cnewer",
    "-ctime",
    "-files0-from",
    "-fls",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-gid",
    "-group",
    "-ilname",
    "-iname",
    "-inum",
    "-ipath",
    "-iregex",
    "-iwholename",
    "-links",
    "-lname",
    "-maxdepth",
    "-mindepth",
    "-mmin",
    "-mtime",
    "-name",
    "-newer",
    "-newermt",
    "-path",
    "-perm",
    "-printf",
    "-regex",
    "-regextype",
    "-samefile",
    "-size",
    "-type",
    "-uid",
    "-used",
    "-user",
    "-wholename",
    "-xtype",
}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FUNCTION_DEFINITION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\(\)$")
# GNU rm long options, resolved by unique prefix.
_RM_LONG_OPTIONS = {
    "dir": False,
    "force": False,
    "help": False,
    "interactive": False,
    "no-preserve-root": False,
    "one-file-system": False,
    "preserve-root": False,
    "recursive": False,
    "verbose": False,
    "version": False,
}
# Programs that are destructive whatever arguments they receive.
_UNSAFE_PROGRAMS = {"halt", "killall", "poweroff", "reboot", "shutdown", "sudo"}
_POSIX_SHELLS = {"bash", "csh", "dash", "fish", "ksh", "sh", "tcsh", "zsh"}
_POWERSHELLS = {"powershell", "pwsh"}
# Shell reserved words that may precede the command a line actually runs.
_SHELL_KEYWORDS = {
    "!",
    "(",
    ")",
    "{",
    "}",
    "case",
    "coproc",
    "do",
    "done",
    "elif",
    "else",
    "esac",
    "fi",
    "for",
    "function",
    "if",
    "in",
    "select",
    "then",
    "until",
    "while",
}


def _basename(token: str) -> str:
    """Return the bare program name of a path-like token.

    Args:
        token: A command word, possibly an absolute or relative path.

    Returns:
        The case-folded last path component with Windows separators normalised.
    """
    name = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return name[:-4] if name.endswith(".exe") else name


# kill options from util-linux misc-utils/kill.c, mapped to whether they take
# a value. Long options accept any unambiguous prefix through
# _resolve_long_option.
_KILL_LONG_OPTIONS = {
    "all": False,
    "help": False,
    "list": False,
    "pid": False,
    "queue": True,
    "require-handler": False,
    "show-process-state": True,
    "signal": True,
    "table": False,
    "timeout": True,
    "verbose": False,
    "version": False,
}
# pkill options from procps-ng src/pgrep.c, mapped to whether they take a value.
_PKILL_LONG_OPTIONS = {
    "cgroup": True,
    "count": False,
    "delimiter": True,
    "echo": False,
    "env": True,
    "euid": True,
    "exact": False,
    "full": False,
    "group": True,
    "help": False,
    "ignore-ancestors": False,
    "ignore-case": False,
    "inverse": False,
    "lightweight": False,
    "list": False,
    "list-full": False,
    "list-name": False,
    "logpidfile": False,
    "mrelease": False,
    "newest": False,
    "ns": True,
    "nslist": True,
    "oldest": False,
    "older": True,
    "parent": True,
    "pgroup": True,
    "pid": True,
    "pidfile": True,
    "quiet": False,
    "queue": True,
    "require-handler": False,
    "reverse": False,
    "runstates": True,
    "session": True,
    "shell-quote": False,
    "signal": True,
    "terminal": True,
    "uid": True,
    "verbose": False,
    "version": False,
}
# Single-dash long-option prefixes accepted as pkill's --signal spelling.
_PKILL_SIGNAL_LONG_PREFIXES = frozenset({"sig", "sign", "signa", "signal"})
# Signal names accepted by util-linux kill and procps pkill, including the
# historical aliases and the RTMIN/RTMAX real-time forms.
_SIGNAL_NAMES = (
    "abrt",
    "alrm",
    "bus",
    "chld",
    "cld",
    "cont",
    "emt",
    "exit",
    "fpe",
    "hup",
    "ill",
    "info",
    "int",
    "io",
    "iot",
    "kill",
    "lost",
    "null",
    "pipe",
    "poll",
    "prof",
    "pwr",
    "quit",
    "segv",
    "stkflt",
    "stop",
    "sys",
    "term",
    "trap",
    "tstp",
    "ttin",
    "ttou",
    "unused",
    "urg",
    "usr1",
    "usr2",
    "vtalrm",
    "winch",
    "xcpu",
    "xfsz",
)
_SIGNAL_NAME = re.compile(
    r"^(?:\+?[0-9]+|(?:sig)?(?:"
    + "|".join(_SIGNAL_NAMES)
    + r")|(?:sig)?rtmin(?:\+[0-9]+)?|(?:sig)?rtmax(?:-[0-9]+)?)$",
    re.IGNORECASE,
)


def _kill_signal(flags: list[str]) -> list[str]:
    """Collect the signal operands of a kill command.

    Unknown options do not stop the scan, so a signal hidden behind an
    unrecognised flag is still inspected. kill only sends the first signal it
    parses, and a later dash token is a process group rather than a signal.

    Args:
        flags: Arguments after the kill program name.

    Returns:
        The signal spellings found, including a --timeout follow-up signal.
    """
    signals: list[str] = []
    main_signal_seen = False
    position = 0
    while position < len(flags):
        flag = flags[position]
        if flag == "--":
            break
        if flag.startswith("--"):
            name, equals, value = flag.partition("=")
            option_text = name[2:].casefold()
            resolved = _resolve_long_option(option_text, _KILL_LONG_OPTIONS)
            if resolved is None:
                matches = [
                    option
                    for option in _KILL_LONG_OPTIONS
                    if option.startswith(option_text)
                ]
                if "signal" in matches:
                    if equals:
                        signals.append(value)
                        position += 1
                    elif position + 1 < len(flags):
                        signals.append(flags[position + 1])
                        position += 2
                    else:
                        position += 1
                    main_signal_seen = True
                    continue
                position += 1
                continue
            option, takes_value = resolved
            if option in {
                "help",
                "version",
                "list",
                "table",
                "pid",
                "show-process-state",
            }:
                break
            if option == "signal":
                if equals:
                    signals.append(value)
                    position += 1
                elif position + 1 < len(flags):
                    signals.append(flags[position + 1])
                    position += 2
                else:
                    position += 1
                main_signal_seen = True
                continue
            if option == "timeout":
                if equals:
                    position += 1
                else:
                    position += 2 if position + 1 < len(flags) else 1
                if position < len(flags):
                    follow = flags[position]
                    if not follow.startswith("-") and _SIGNAL_NAME.match(follow):
                        signals.append(follow)
                        position += 1
                continue
            if takes_value and not equals:
                if position + 1 < len(flags):
                    position += 1
            position += 1
            continue
        if flag.startswith("-") and len(flag) > 1:
            cluster = flag[1:]
            if main_signal_seen:
                if cluster in {"a", "r"}:
                    position += 1
                    continue
                if cluster[0] == "q":
                    if len(cluster) > 1:
                        position += 1
                    elif position + 1 < len(flags):
                        position += 2
                    else:
                        position += 1
                    continue
                if cluster[0] in {"s", "n"}:
                    value = cluster[1:]
                    if value:
                        signals.append(value)
                        position += 1
                    elif position + 1 < len(flags):
                        signals.append(flags[position + 1])
                        position += 2
                    else:
                        position += 1
                    continue
                break
            # util-linux kill matches "-s" exactly, so "-sigKILL" and
            # "-sIGKILL" are signal spellings (the "sig" prefix is matched
            # case-insensitively), not the -s option with a value.
            if cluster.casefold().startswith("sig") and _SIGNAL_NAME.match(cluster):
                signals.append(cluster)
                main_signal_seen = True
                position += 1
                continue
            if cluster[0] in {"s", "n"}:
                value = cluster[1:]
                if value:
                    signals.append(value)
                    position += 1
                elif position + 1 < len(flags):
                    signals.append(flags[position + 1])
                    position += 2
                else:
                    position += 1
                main_signal_seen = True
                continue
            if cluster[0] == "q":
                if len(cluster) > 1:
                    position += 1
                elif position + 1 < len(flags):
                    position += 2
                else:
                    position += 1
                continue
            if cluster in {"a", "r"}:
                position += 1
                continue
            if cluster in {"l", "L", "p", "v", "V", "h"} or cluster.startswith(
                ("l=", "d=")
            ):
                break
            if cluster[0] == "d":
                break
            if _SIGNAL_NAME.match(cluster):
                signals.append(cluster)
                main_signal_seen = True
                position += 1
                continue
            position += 1
            continue
        break
    return signals


def _pkill_signal(flags: list[str]) -> list[str]:
    """Collect the signal operands of a pkill command.

    Unlike kill, pkill's '-n' is --newest and '-s' is --session. procps
    scans every argument for a leading-dash signal before getopt runs, so
    the scan sees every token, including tokens after an unrecognised option
    or after '--', without consuming the following token.

    Args:
        flags: Arguments after the pkill program name.

    Returns:
        The signal spellings found.
    """
    signals: list[str] = []
    position = 0
    while position < len(flags):
        flag = flags[position]
        if flag == "--":
            position += 1
            continue
        if flag.startswith("--"):
            name, equals, value = flag.partition("=")
            option_text = name[2:].casefold()
            resolved = _resolve_long_option(option_text, _PKILL_LONG_OPTIONS)
            if resolved is None:
                matches = [
                    option
                    for option in _PKILL_LONG_OPTIONS
                    if option.startswith(option_text)
                ]
                if "signal" in matches:
                    if equals:
                        signals.append(value)
                        position += 1
                    elif position + 1 < len(flags):
                        signals.append(flags[position + 1])
                        position += 2
                    else:
                        position += 1
                    continue
                position += 1
                continue
            option, _takes_value = resolved
            if option == "signal":
                if equals:
                    signals.append(value)
                    position += 1
                elif position + 1 < len(flags):
                    signals.append(flags[position + 1])
                    position += 2
                else:
                    position += 1
                continue
            position += 1
            continue
        if flag.startswith("-") and len(flag) > 1:
            cluster = flag[1:]
            lowered = cluster.casefold()
            name_part, equals, value = lowered.partition("=")
            if equals and name_part in _PKILL_SIGNAL_LONG_PREFIXES:
                signals.append(value)
                position += 1
                continue
            if lowered in _PKILL_SIGNAL_LONG_PREFIXES:
                if position + 1 < len(flags):
                    signals.append(flags[position + 1])
                    position += 2
                else:
                    position += 1
                continue
            if _SIGNAL_NAME.match(cluster):
                signals.append(cluster)
            # procps scans every argument for a leading dash signal before
            # getopt runs, so option values are scanned too.
            position += 1
            continue
        position += 1
        continue
    return signals


def _normalize_signal(signal: str) -> str:
    """Normalise a kill signal spelling for comparison.

    Args:
        signal: Signal name, number, or numeric spelling such as "09" or "+9".

    Returns:
        The case-folded name, or the decimal number without leading zeros.
    """
    text = signal.strip()
    if text.startswith(("+", "-")):
        text = text[1:]
    if text.isdigit():
        return str(int(text))
    return text.casefold()


def _resolve_long_option(
    option: str, options: dict[str, bool]
) -> tuple[str, bool] | None:
    """Resolve a GNU-style long option from its name or unique prefix.

    Args:
        option: Long option text without the leading dashes.
        options: Mapping of option names to whether they take a value.

    Returns:
        The full option name and whether it takes a value, or None when the
        option is unknown or ambiguous.
    """
    if option in options:
        return option, options[option]
    matches = [name for name in options if name.startswith(option)]
    if len(matches) == 1:
        name = matches[0]
        return name, options[name]
    return None


def _skip_options(
    argv: list[str],
    index: int,
    short_options: str,
    value_short: str,
    optional_short: str,
    long_options: dict[str, bool],
) -> tuple[int, bool] | None:
    """Skip the options of a wrapper program.

    Args:
        argv: Tokens of a single shell command.
        index: Position of the first option token.
        short_options: All short option letters the wrapper accepts.
        value_short: Short option letters that take a value.
        optional_short: Short option letters that take an optional value.
        long_options: Long options mapped to whether they take a value.

    Returns:
        The index of the first non-option token and whether a shell mode option
        was seen, or None when an option is unknown, ambiguous or missing its
        value.
    """
    shell_mode = False
    while index < len(argv):
        token = argv[index]
        if token == "--":
            return index + 1, shell_mode
        if not token.startswith("-") or token == "-":
            return index, shell_mode
        index += 1
        if token.startswith("--"):
            name, equals, _ = token.partition("=")
            resolved = _resolve_long_option(name[2:], long_options)
            if resolved is None:
                return None
            option, takes_value = resolved
            if option in {"login", "shell"}:
                shell_mode = True
            if takes_value and not equals:
                if index >= len(argv):
                    return None
                index += 1
            continue
        cluster = token[1:]
        while cluster:
            option = cluster[0]
            rest = cluster[1:]
            if option not in short_options:
                return None
            if option in {"i", "s"}:
                shell_mode = True
            if option in value_short:
                if not rest:
                    if index >= len(argv):
                        return None
                    index += 1
                break
            if option in optional_short:
                if not rest and index < len(argv) and not argv[index].startswith("-"):
                    index += 1
                break
            cluster = rest
    return index, shell_mode


def _blocked_patterns(commands: tuple[str, ...]) -> tuple[str, ...]:
    """Map built-in configured blocklist entries to their matching patterns.

    Built-in entries are matched with their original surrounding spaces and
    are the only entries eligible for literal text matching. Custom entries
    are matched against the command position by _matches_custom_entries.

    Args:
        commands: Entries for the active blocklist.

    Returns:
        Case-folded patterns for the configured built-in entries.
    """
    return tuple(
        DEFAULT_SHELL_BLOCKLIST[item.strip().lower()]
        for item in commands
        if item.strip().lower() in DEFAULT_SHELL_BLOCKLIST
    )


def _custom_entries(commands: tuple[str, ...]) -> tuple[str, ...]:
    """Return configured entries that are not built-in blocklist entries.

    Args:
        commands: Entries for the active blocklist.

    Returns:
        Case-folded custom entries, matched against command tokens as well as
        literal command text.
    """
    return tuple(
        item.strip().casefold()
        for item in commands
        if item.strip().lower() not in DEFAULT_SHELL_BLOCKLIST
    )


def _matches_custom_entries(argv: list[str], entries: tuple[str, ...]) -> bool:
    """Check a command position against custom blocklist entries.

    Built-in entries are matched against literal command text with surrounding
    spaces, but a custom entry such as 'curl' must still match when quoting
    hides it from that check. Entries only match at the command position, not
    arbitrary arguments, so quoted data such as 'grep -r \'curl\' docs/' is
    allowed. A single-token entry matches the program name (or its basename);
    a multi-token entry matches that many contiguous tokens starting at the
    command position.

    Args:
        argv: Tokens of a single shell command, starting at the command.
        entries: Case-folded custom blocklist entries.

    Returns:
        True if a custom entry matches the tokenised command.
    """
    if not entries or not argv:
        return False
    lowered = [token.casefold() for token in argv]
    basenames = [_basename(token) for token in argv]
    for entry in entries:
        entry_tokens = entry.split()
        if not entry_tokens:
            continue
        if len(entry_tokens) == 1:
            target = entry_tokens[0]
            if lowered[0] == target or basenames[0] == _basename(target):
                return True
            continue
        if len(argv) < len(entry_tokens):
            continue
        if all(
            lowered[offset] == entry_tokens[offset]
            or (offset == 0 and basenames[0] == _basename(entry_tokens[0]))
            for offset in range(len(entry_tokens))
        ):
            return True
    return False


def _tokenize_env_split_string(payload: str) -> list[str] | None:
    """Split a GNU env -S string into the arguments env would run.

    Whitespace separates arguments and quotes group text. The GNU env escape
    sequences are recognised: '_' outside double quotes starts a new argument
    while inside double quotes it becomes a space; t/n/r/f/v become whitespace;
    'c' stops processing; and '#' starts a comment at an argument boundary.
    Variable expansion cannot be resolved statically and is rejected.

    Args:
        payload: Value passed to -S/--split-string.

    Returns:
        The arguments env would run, or None when the string is malformed or
        contains an expansion that cannot be analysed.
    """
    tokens: list[str] = []
    current: list[str] = []
    started = False
    sep = True
    dq = False
    sq = False
    index = 0
    length = len(payload)

    def start_argument() -> None:
        nonlocal started, sep
        if sep:
            if started:
                tokens.append("".join(current))
                current.clear()
            started = True
            sep = False

    def append(char: str) -> None:
        start_argument()
        current.append(char)

    while index < length:
        char = payload[index]
        if char == "'" and not dq:
            sq = not sq
            start_argument()
            index += 1
            continue
        if char == '"' and not sq:
            dq = not dq
            start_argument()
            index += 1
            continue
        if char in " \t\n\v\f\r" and not sq and not dq:
            sep = True
            index += 1
            while index < length and payload[index] in " \t\n\v\f\r":
                index += 1
            continue
        if char == "#" and sep:
            break
        if char == "\\":
            if sq:
                if index + 1 >= length:
                    append("\\")
                    index += 1
                    continue
                following = payload[index + 1]
                if following == "_":
                    sep = True
                    index += 2
                    continue
                if following not in {"\\", "'"}:
                    append("\\")
                    index += 1
                    continue
            index += 1
            if index >= length:
                return None
            escaped = payload[index]
            index += 1
            if escaped in {'"', "#", "$", "'", "\\"}:
                append(escaped)
            elif escaped == "_":
                if dq:
                    append(" ")
                else:
                    sep = True
            elif escaped == "c":
                if dq:
                    return None
                break
            elif escaped in {"f", "n", "r", "t", "v"}:
                append(
                    {
                        "f": "\f",
                        "n": "\n",
                        "r": "\r",
                        "t": "\t",
                        "v": "\v",
                    }[escaped]
                )
            else:
                return None
            continue
        if char == "$" and not sq:
            return None
        append(char)
        index += 1

    if dq or sq:
        return None
    if started:
        tokens.append("".join(current))
    return tokens


def _split_env_payload(payload: str, commands: tuple[str, ...]) -> list[str] | None:
    """Validate and tokenise one env -S payload.

    Args:
        payload: Value passed to -S/--split-string.
        commands: Entries for the active blocklist.

    Returns:
        Tokens env parses from the payload, or None when the payload is empty
        or cannot be analysed safely.
    """
    if not payload or not _is_safe_command(payload, "blocklist", commands):
        return None
    return _tokenize_env_split_string(payload)


def _parse_env_arguments(
    argv: list[str], commands: tuple[str, ...]
) -> list[str] | None:
    """Parse env arguments and return the command env would run.

    Handles option clusters such as -iS, short options with values, and
    -S/--split-string including unambiguous long-option prefixes. A split
    payload is inserted before the remaining arguments and parsed again,
    because env continues parsing options from the split string.

    Args:
        argv: Arguments to env after the program name.
        commands: Entries for the active blocklist.

    Returns:
        Tokens of the command env runs, or None when a payload is unsafe.
    """
    tokens = list(argv)
    while tokens:
        token = tokens[0]
        if token == "--":
            return tokens[1:]
        if _ASSIGNMENT.match(token):
            tokens.pop(0)
            continue
        if not token.startswith("-"):
            return tokens
        if token == "-":
            # GNU env treats a lone '-' as -i and keeps going.
            tokens.pop(0)
            continue
        tokens.pop(0)
        if token.startswith("--"):
            name, equals, value = token.partition("=")
            resolved = _resolve_long_option(name[2:], _ENV_LONG_OPTIONS)
            if resolved is None:
                return None
            option, takes_value = resolved
            if option == "split-string":
                if equals:
                    payload = value
                elif tokens:
                    payload = tokens.pop(0)
                else:
                    return None
                payload_tokens = _split_env_payload(payload, commands)
                if payload_tokens is None:
                    return None
                tokens = payload_tokens + tokens
                continue
            if takes_value and not equals:
                if not tokens:
                    return None
                tokens.pop(0)
            continue
        cluster = token[1:]
        while cluster:
            option = cluster[0]
            rest = cluster[1:]
            if option == "S":
                if rest:
                    payload = rest
                elif tokens:
                    payload = tokens.pop(0)
                else:
                    return None
                payload_tokens = _split_env_payload(payload, commands)
                if payload_tokens is None:
                    return None
                tokens = payload_tokens + tokens
                break
            if option in {"a", "u", "C"}:
                if not rest:
                    if not tokens:
                        return None
                    tokens.pop(0)
                break
            if option in {"i", "v", "0"}:
                cluster = rest
                continue
            return None
    return []


def _abbreviates(flag: str, option: str) -> bool:
    """Check whether a long option is spelled out or unambiguously abbreviated.

    GNU tools accept any unused prefix, so '--rec' selects '--recursive'.

    Args:
        flag: The option text without leading dashes.
        option: The full option name.

    Returns:
        True if the flag is at least three characters and prefixes the option.
    """
    return len(flag) >= 3 and option.startswith(flag)


_ANSI_C_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _decode_ansi_c_string(command: str, index: int) -> tuple[str, int] | None:
    """Decode an ANSI-C quoted string starting after the opening quote.

    Args:
        command: The shell command line.
        index: Position just after the opening "'" of $'...'.

    Returns:
        The decoded text and the position after the closing quote, or None when
        the quote is unterminated or contains an invalid numeric escape.
    """
    chars: list[str] = []
    length = len(command)
    while index < length:
        char = command[index]
        if char == "'":
            return "".join(chars), index + 1
        if char != "\\":
            chars.append(char)
            index += 1
            continue
        index += 1
        if index >= length:
            return None
        escaped = command[index]
        index += 1
        if escaped in _ANSI_C_ESCAPES:
            chars.append(_ANSI_C_ESCAPES[escaped])
        elif escaped == "x":
            digits = ""
            while (
                index < length
                and len(digits) < 2
                and command[index] in "0123456789abcdefABCDEF"
            ):
                digits += command[index]
                index += 1
            if digits:
                chars.append(chr(int(digits, 16)))
            else:
                chars.append("\\x")
        elif escaped in "01234567":
            digits = escaped
            while index < length and len(digits) < 3 and command[index] in "01234567":
                digits += command[index]
                index += 1
            chars.append(chr(int(digits, 8)))
        elif escaped in {"u", "U"}:
            limit = 4 if escaped == "u" else 8
            digits = ""
            while (
                index < length
                and len(digits) < limit
                and command[index] in "0123456789abcdefABCDEF"
            ):
                digits += command[index]
                index += 1
            if digits:
                try:
                    chars.append(chr(int(digits, 16)))
                except ValueError:
                    return None
            else:
                chars.append("\\" + escaped)
        else:
            chars.append("\\" + escaped)
    return None


def _split_shell_commands(command: str) -> list[tuple[str, str]] | None:
    """Split a command line into the commands it would run.

    Quoting and escaping are resolved the way a POSIX shell would for the
    purpose of finding separators, so 'echo "a;b"' stays a single command.
    Each segment is returned twice: the raw text to tokenise, and the literal
    text with quoted spans removed so that a dangerous-looking string that is
    only an argument does not trip the blocklist.

    Args:
        command: The shell command line about to be executed.

    Returns:
        One '(raw, literal)' pair per command, or None when the line cannot be
        analysed statically: an unbalanced quote, a command substitution, or a
        shell comment could make the analysis disagree with what the shell runs.
    """
    segments: list[tuple[str, str]] = []
    raw: list[str] = []
    literal: list[str] = []
    quote: str | None = None
    index = 0
    length = len(command)

    while index < length:
        char = command[index]
        if quote == "'":
            raw.append(char)
            index += 1
            if char == "'":
                quote = None
        elif quote == '"':
            if char == '"':
                raw.append(char)
                index += 1
                quote = None
            elif char == "\\" and index + 1 < length:
                raw.append(command[index : index + 2])
                index += 2
            elif char == "\x60" or command.startswith("$(", index):
                return None
            else:
                raw.append(char)
                index += 1
        elif char == "\\":
            following = command[index + 1] if index + 1 < length else ""
            if following in {"\n", "\r"}:
                # A line continuation joins the two lines into one command.
                index += 2
            else:
                raw.append(command[index : index + 2])
                literal.append(command[index : index + 2])
                index += 2
        elif char == "$" and index + 1 < length and command[index + 1] == "'":
            decoded = _decode_ansi_c_string(command, index + 2)
            if decoded is None:
                return None
            text, next_index = decoded
            raw.append(shlex.quote(text))
            literal.append(text)
            index = next_index
        elif char in {"'", '"'}:
            quote = char
            raw.append(char)
            index += 1
        elif char == "\x60" or command.startswith("$(", index):
            # The substitution result is not visible here, so the command
            # cannot be judged from its text.
            return None
        else:
            separator = _SHELL_SEPARATORS.match(command, index)
            if separator is None:
                raw.append(char)
                literal.append(char)
                index += 1
            else:
                segments.append(("".join(raw), "".join(literal)))
                raw.clear()
                literal.clear()
                index = separator.end()

    if quote is not None:
        return None
    segments.append(("".join(raw), "".join(literal)))
    return segments


def _is_safe_argv(
    argv: list[str], commands: tuple[str, ...] = _DEFAULT_COMMANDS
) -> bool:
    """Check one tokenised command against the blocklist.

    Wrappers such as 'env', 'sudo' or 'xargs' and leading 'NAME=value'
    assignments are peeled off first, because the program that finally runs is
    not the first token of the line.

    Args:
        argv: Tokens of a single shell command.
        commands: Entries for the active blocklist.

    Returns:
        True if the command may run, False if it matches a blocked pattern.
    """
    index = 0
    patterns = _blocked_patterns(commands)
    while index < len(argv):
        token = argv[index]
        if _ASSIGNMENT.match(token):
            index += 1
            continue
        if token == "coproc":
            index += 1
            # 'coproc [NAME] command': NAME is only present when another
            # command word follows it.
            if (
                index + 1 < len(argv)
                and _SHELL_NAME.match(argv[index])
                and (
                    argv[index + 1] in {"{", "("} or _SHELL_NAME.match(argv[index + 1])
                )
            ):
                index += 1
            continue
        if token == "function":
            # 'function NAME { ... }' defines NAME and runs the body.
            index += 1
            if index < len(argv) and _SHELL_NAME.match(argv[index]):
                index += 1
            continue
        if _FUNCTION_DEFINITION.match(token):
            # 'NAME() { ... }' is a function definition, not a command.
            index += 1
            continue
        if token in _SHELL_KEYWORDS:
            # Reserved words such as 'if', 'then' and '!' precede the command
            # the shell actually runs.
            index += 1
            continue
        wrapper = _basename(token)
        if wrapper not in _WRAPPERS:
            break
        if wrapper == "sudo" and " sudo " in patterns:
            return False
        if wrapper == "env":
            env_command = _parse_env_arguments(argv[index + 1 :], commands)
            if env_command is None:
                return False
            argv = env_command
            index = 0
            continue
        if wrapper in {"sudo", "doas"}:
            if wrapper == "sudo":
                parsed = _skip_options(
                    argv,
                    index + 1,
                    _SUDO_SHORT_OPTIONS,
                    _SUDO_VALUE_OPTIONS,
                    _SUDO_OPTIONAL_VALUE_OPTIONS,
                    _SUDO_LONG_OPTIONS,
                )
            else:
                parsed = _skip_options(
                    argv,
                    index + 1,
                    _DOAS_SHORT_OPTIONS,
                    _DOAS_VALUE_OPTIONS,
                    _DOAS_OPTIONAL_VALUE_OPTIONS,
                    _DOAS_LONG_OPTIONS,
                )
            if parsed is None:
                return False
            next_index, shell_mode = parsed
            if shell_mode:
                # sudo -s/-i and doas -s run the remaining arguments as a shell
                # command line, so inspect them like one.
                payload = " ".join(argv[next_index:])
                if not payload or not _is_safe_command(payload, "blocklist", commands):
                    return False
                return True
            index = next_index
            continue
        index += 1
        short_value_flags = _WRAPPER_SHORT_VALUE_FLAGS.get(wrapper, set())
        long_options = _WRAPPER_LONG_OPTIONS.get(wrapper)
        while index < len(argv) and argv[index].startswith("-"):
            flag = argv[index]
            if flag == "--":
                index += 1
                break
            index += 1
            if flag.startswith("--"):
                if long_options is None:
                    # Unknown long option: do not assume it consumes a value.
                    continue
                name, equals, _ = flag.partition("=")
                lookup = name[2:].casefold()
                resolved = _resolve_long_option(lookup, long_options)
                if resolved is None:
                    # Ambiguous prefix: if every candidate takes a value, assume
                    # the following token is that value so the real command is
                    # still inspected.
                    matches = [
                        option for option in long_options if option.startswith(lookup)
                    ]
                    if (
                        matches
                        and all(long_options[option] for option in matches)
                        and not equals
                    ):
                        index += 1
                    continue
                _, takes_value = resolved
                if takes_value and not equals:
                    index += 1
                continue
            if not flag.startswith("-") or flag.startswith("--"):
                continue
            # Parse a short-option cluster the way getopt does: a value-taking
            # option consumes the rest of the token, or the next token when it
            # is the last character.
            cluster = flag[1:]
            for position, option in enumerate(cluster):
                if f"-{option}" not in short_value_flags:
                    continue
                if position == len(cluster) - 1:
                    index += 1
                break
        if wrapper == "timeout" and index < len(argv):
            index += 1

    if index >= len(argv):
        return True

    if _matches_custom_entries(argv[index:], _custom_entries(commands)):
        return False

    name = _basename(argv[index])
    flags = argv[index + 1 :]

    if name == "eval":
        # eval joins its arguments and runs the result as a shell command line.
        return _is_safe_command(" ".join(flags), "blocklist", commands)

    if name == "find":
        position = 0
        while position < len(flags):
            flag = flags[position]
            if flag in {"-exec", "-execdir", "-ok", "-okdir"}:
                # The command after -exec runs until a ';' or '+' terminator.
                sub_argv: list[str] = []
                for token in flags[position + 1 :]:
                    if token in {";", "+"}:
                        break
                    sub_argv.append(token)
                if not sub_argv or not _is_safe_argv(sub_argv, commands):
                    return False
                position += len(sub_argv) + 2
                continue
            if flag in _FIND_VALUE_OPTIONS:
                # The next token is this option's value, not an action.
                position += 2
                continue
            position += 1

    if name in _UNSAFE_PROGRAMS:
        # Match the program against the default entry that names it, so a
        # blocklist without that entry still lets the command through.
        default_pattern = DEFAULT_SHELL_BLOCKLIST.get(name, "")
        if default_pattern and default_pattern in patterns:
            return False
    if name.startswith("mkfs") and " mkfs" in patterns:
        return False

    recursive_entry = " rm -r " in patterns
    force_recursive_entry = " rm -rf " in patterns or " rm -fr " in patterns
    if name == "rm" and (recursive_entry or force_recursive_entry):
        # Any recursive removal, however the short flags are grouped and however
        # the long option is abbreviated. Everything after "--" is a filename,
        # so a file literally called "-r" does not count as a flag.
        options: list[str] = []
        for flag in flags:
            if flag == "--":
                break
            options.append(flag)
        short_flags = "".join(
            flag[1:] for flag in options if flag.startswith("-") and flag[1:2] != "-"
        ).casefold()
        long_names = {
            resolved[0]
            for flag in options
            if flag.startswith("--")
            for resolved in [
                _resolve_long_option(flag[2:].casefold(), _RM_LONG_OPTIONS)
            ]
            if resolved is not None
        }
        recursive = "r" in short_flags or "recursive" in long_names
        force = "f" in short_flags or "force" in long_names
        # Match the configured entry granularity: 'rm -r' does not block
        # 'rm -rf', while 'rm -rf' does not block 'rm -r'.
        if recursive and (
            (force and force_recursive_entry) or (not force and recursive_entry)
        ):
            return False

    if " kill -9 " in patterns and name in {"kill", "pkill"}:
        signals = _kill_signal(flags) if name == "kill" else _pkill_signal(flags)
        if any(
            _normalize_signal(signal) in {"9", "kill", "sigkill"} for signal in signals
        ):
            return False

    if (
        " dd if=" in patterns
        and name == "dd"
        and any(flag.casefold().startswith("if=") for flag in flags)
    ):
        return False

    if (
        force_recursive_entry
        and name in {"rd", "rmdir"}
        and any(flag.casefold() in {"/s", "/q"} for flag in flags)
    ):
        return False

    if (
        force_recursive_entry
        and name == "del"
        and any(flag.casefold() == "/s" for flag in flags)
    ):
        return False

    # A shell started with -c runs whatever it is handed, so check that payload
    # as its own command line instead of trusting the outer text.
    if name in _POSIX_SHELLS:
        for position, flag in enumerate(flags):
            # Only an option bundle such as -c or -lc runs an inline payload;
            # -s or --posix leave the script to standard input.
            if flag.startswith("--") or "c" not in flag[1:]:
                continue
            payload = " ".join(flags[position + 1 :])
            if not payload or not _is_safe_command(payload, "blocklist", commands):
                return False
            break

    if name in _POWERSHELLS:
        for position, flag in enumerate(flags):
            lowered = flag.casefold()
            if not lowered.startswith("-") or lowered.startswith("--"):
                continue
            if _abbreviates(lowered[1:], "encodedcommand"):
                # The payload is base64, so its text says nothing about it.
                return False
            if lowered in {"-c", "-command"}:
                payload = " ".join(flags[position + 1 :])
                if not payload or not _is_safe_command(payload, "blocklist", commands):
                    return False
                break

    if name == "cmd":
        for position, flag in enumerate(flags):
            if flag.casefold() not in {"/c", "/k"}:
                continue
            payload = " ".join(flags[position + 1 :])
            if not payload or not _is_safe_command(payload, "blocklist", commands):
                return False
            break

    return True


def _is_safe_command(
    command: str, mode: str = "blocklist", commands: tuple[str, ...] = _DEFAULT_COMMANDS
) -> bool:
    """Check a shell command line against the blocklist.

    The line is split into the individual commands it would run and each one is
    tokenised, because searching the raw text misses variants such as
    'rm  -rf /' (extra space), 'echo hi & rm -rf /' (chained) and '/bin/rm -rf /'
    (absolute path), and mistakes a harmless argument such as
    'grep -r "rm -rf" docs/' for the real thing. Custom entries are also
    matched against command tokens, so quoting does not hide them.

    Args:
        command: The shell command line about to be executed.
        mode: Filter mode: 'blocklist', 'allowlist' or 'none'.
        commands: Entries for the active filter.

    Returns:
        True if the command may run, False if it matches a blocked pattern or
        cannot be analysed statically. Lines that cannot be analysed statically
        are rejected even when the active blocklist is empty (fail-closed).
    """
    if mode == "none":
        return True
    if mode == "allowlist":
        return command in commands
    if mode != "blocklist":
        return False

    patterns = _blocked_patterns(commands)
    custom_entries = _custom_entries(commands)
    fork_bomb = DEFAULT_SHELL_BLOCKLIST.get(":(){:|:&};:", "")
    if ":(){" in command.replace(" ", "") and fork_bomb and fork_bomb in patterns:
        return False

    segments = _split_shell_commands(command)
    if segments is None:
        return False
    for raw, _literal in segments:
        if not raw.strip():
            continue
        try:
            argv = shlex.split(raw, posix=True)
        except ValueError:
            # Unbalanced quotes: fall back to whitespace splitting so that a
            # malformed command cannot slip through by failing tokenisation.
            argv = raw.split()
        if argv and (
            _matches_custom_entries(argv, custom_entries)
            or not _is_safe_argv(argv, commands)
        ):
            return False

    return True


def _decode_bytes_with_fallback(
    output: bytes | None,
    *,
    preferred_encoding: str | None = None,
) -> str:
    if output is None:
        return ""

    preferred = locale.getpreferredencoding(False) or "utf-8"
    attempted_encodings: list[str] = []

    def _try_decode(encoding: str) -> str | None:
        normalized = encoding.lower()
        if normalized in attempted_encodings:
            return None
        attempted_encodings.append(normalized)
        try:
            return output.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            return None

    for encoding in filter(None, [preferred_encoding, "utf-8", "utf-8-sig"]):
        if decoded := _try_decode(encoding):
            return decoded

    if os.name == "nt":
        # Native commands use the Windows system code page. Python children
        # are forced to UTF-8 by the callers above, so prefer the system code
        # page here instead of guessing GBK for every non-UTF-8 byte sequence.
        for encoding in (preferred, "mbcs", "cp936", "gbk", "gb18030"):
            if decoded := _try_decode(encoding):
                return decoded
    elif decoded := _try_decode(preferred):
        return decoded

    return output.decode("utf-8", errors="replace")


def _decode_shell_output(output: bytes | None) -> str:
    # Normalize CRLF so tool text output is identical across platforms.
    return _decode_bytes_with_fallback(output, preferred_encoding="utf-8").replace(
        "\r\n", "\n"
    )


@dataclass
class _LocalShellSession:
    """Runtime state for one managed local shell process."""

    session_id: str
    owner_id: str
    creator_id: str | Principal
    creator_is_admin: bool
    sandboxed: bool
    process: SandboxProcess | asyncio.subprocess.Process
    output_file: BinaryIO
    output_lock: LockType
    started_at: float
    output_event: asyncio.Event
    reader_task: asyncio.Task[None]
    wait_task: asyncio.Task[int]
    permission_check: Callable[[], bool] | None = None
    windows_job: WindowsProcessJob | None = None
    timeout_task: asyncio.Task[None] | None = None
    cursor: int = 0
    timed_out: bool = False
    terminated: bool = False
    output_limited: bool = False


@dataclass
class LocalShellComponent(ShellComponent):
    _sessions: dict[str, _LocalShellSession] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _sessions_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        init=False,
        repr=False,
    )

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = 300,
        shell: bool = True,
        background: bool = False,
        *,
        command_mode: str = "blocklist",
        commands: tuple[str, ...] = _DEFAULT_COMMANDS,
    ) -> dict[str, Any]:
        if not _is_safe_command(command, command_mode, commands):
            raise PermissionError("Blocked unsafe shell command.")

        def _run() -> dict[str, Any]:
            run_env = os.environ.copy()
            if env:
                run_env.update({str(k): str(v) for k, v in env.items()})
            if sys.platform == "win32":
                # Python children otherwise emit text in the ANSI code page
                # (e.g. cp1252) and crash printing non-ASCII output.
                run_env.setdefault("PYTHONIOENCODING", "utf-8")
            working_dir = os.path.abspath(cwd) if cwd else get_astrbot_root()
            popen_command: str | list[str] = command
            popen_shell = shell
            if sys.platform == "win32" and shell:
                shell_executable = resolve_windows_shell()
                popen_command = [
                    shell_executable,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    command,
                ]
                popen_shell = False
            if background:
                # Shell commands use PowerShell 7 if available, else Windows
                # PowerShell 5.1, on Windows and the platform shell elsewhere.
                proc = subprocess.Popen(  # noqa: S602  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
                    popen_command,
                    shell=popen_shell,
                    cwd=working_dir,
                    env=run_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return {"pid": proc.pid, "stdout": "", "stderr": "", "exit_code": None}
            # Shell commands use PowerShell 7 if available, else Windows
            # PowerShell 5.1, on Windows and the platform shell elsewhere.
            proc = subprocess.Popen(  # noqa: S602  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
                popen_command,
                shell=popen_shell,
                cwd=working_dir,
                env=run_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout or 300)
            except subprocess.TimeoutExpired:
                should_kill_parent = sys.platform != "win32"
                if sys.platform == "win32":
                    try:
                        taskkill_result = subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                        should_kill_parent = taskkill_result.returncode != 0
                    except Exception:
                        should_kill_parent = True
                if should_kill_parent:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise
            return {
                "stdout": _decode_shell_output(stdout),
                "stderr": _decode_shell_output(stderr),
                "exit_code": proc.returncode,
            }

        return await asyncio.to_thread(_run)

    async def exec_managed(
        self,
        command: str,
        *,
        owner_id: str,
        creator_id: str | Principal,
        creator_is_admin: bool,
        sandboxed: bool,
        permission_check: Callable[[], bool],
        command_mode: str = "blocklist",
        commands: tuple[str, ...] = _DEFAULT_COMMANDS,
        allow_network: bool = False,
        filesystem_scope: str = "workspace",
        readable_roots: tuple[Path, ...] = (),
        writable_roots: tuple[Path, ...] = (),
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
        yield_time_ms: int = 10_000,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Start a locally managed shell process and briefly wait for it.

        Args:
            command: Shell command to execute.
            owner_id: Unified message origin containing the process.
            creator_id: User ID or non-user principal that created the session.
            creator_is_admin: Whether the creator was an administrator.
            sandboxed: Whether the process is isolated from the host.
            permission_check: Check that the creation permissions still apply.
            command_mode: Shell command filter for the requesting role.
            commands: Entries for the active filter.
            allow_network: Whether an isolated process may access the network.
            filesystem_scope: Filesystem scope applied to an isolated process.
            readable_roots: Additional directories readable by an isolated process.
            writable_roots: Additional directories writable by an isolated process.
            cwd: Working directory for the process.
            env: Additional environment variables.
            timeout: Hard process lifetime in seconds. None disables it.
            yield_time_ms: Maximum time to wait before returning a session ID.
            max_output_chars: Maximum output bytes returned in this call.

        Returns:
            Process result with output, status, and session metadata.

        Raises:
            PermissionError: If the command is blocked or its permissions changed.
            RuntimeError: If the requested platform sandbox is unavailable.
            ValueError: If a timing or output limit is invalid.
        """
        if not _is_safe_command(command, command_mode, commands):
            raise PermissionError("Blocked unsafe shell command.")
        if yield_time_ms < 0 or yield_time_ms > 30_000:
            raise ValueError("`yield_time_ms` must be between 0 and 30000.")
        if timeout is not None and timeout <= 0:
            raise ValueError("`timeout` must be greater than 0 when provided.")
        if max_output_chars < 1:
            raise ValueError("`max_output_chars` must be greater than 0.")

        working_dir = Path(cwd).resolve() if cwd else Path(get_astrbot_root()).resolve()
        session_id = f"sh_{uuid.uuid4().hex[:16]}"
        output_dir = Path(get_astrbot_system_tmp_path())
        output_dir.mkdir(parents=True, exist_ok=True)
        # Configuration invalidation must also see processes still being spawned.
        async with self._sessions_lock:
            if not permission_check():
                raise PermissionError(
                    "Local shell permissions changed; retry the command."
                )
            # Shared temporary roots are writable by sandboxed processes. Keep
            # output on an anonymous handle to prevent redirecting host I/O.
            output_file = tempfile.TemporaryFile(mode="w+b", dir=output_dir)
            output_lock = threading.Lock()
            windows_job = None
            process = None
            try:
                if sandboxed:
                    process = await create_process_sandbox().spawn_shell(
                        command,
                        SandboxSpec(
                            workspace=working_dir,
                            allow_network=allow_network,
                            filesystem_scope=filesystem_scope,
                            readable_roots=readable_roots,
                            writable_roots=writable_roots,
                        ),
                        env={str(k): str(v) for k, v in (env or {}).items()},
                    )
                else:
                    run_env = os.environ.copy()
                    if env:
                        run_env.update({str(k): str(v) for k, v in env.items()})
                    process_kwargs: dict[str, Any] = {}
                    if sys.platform == "win32":
                        # Keep managed-session Python output UTF-8.
                        run_env.setdefault("PYTHONIOENCODING", "utf-8")
                        process_factory = asyncio.create_subprocess_exec
                        shell_executable = resolve_windows_shell()
                        process_args = (
                            shell_executable,
                            "-NoLogo",
                            "-NoProfile",
                            "-NonInteractive",
                            "-Command",
                            command,
                        )
                        process_kwargs["creationflags"] = getattr(
                            subprocess,
                            "CREATE_NEW_PROCESS_GROUP",
                            0,
                        )
                        if os.name == "nt":
                            windows_job = WindowsProcessJob()
                            process_kwargs["creationflags"] |= (
                                0x00000004  # CREATE_SUSPENDED
                            )
                    else:
                        process_factory = asyncio.create_subprocess_shell
                        process_args = (command,)
                        process_kwargs["start_new_session"] = True
                    process = await process_factory(
                        *process_args,
                        cwd=working_dir,
                        env=run_env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        **process_kwargs,
                    )
                    if windows_job is not None:
                        import psutil

                        windows_job.attach(process.pid)
                        psutil.Process(process.pid).resume()
            except BaseException:
                try:
                    if windows_job is not None:
                        windows_job.close()
                        if process is not None:
                            with suppress(ProcessLookupError):
                                process.kill()
                            await asyncio.wait_for(process.wait(), 5)
                finally:
                    output_file.close()
                raise

            output_event = asyncio.Event()

            async def _capture_output() -> None:
                if process.stdout is None:
                    return
                output_size = 0
                while chunk := await process.stdout.read(8192):
                    if sandboxed:
                        remaining = _LOCAL_SANDBOX_MAX_OUTPUT_BYTES - output_size
                        if remaining <= 0:
                            session.output_limited = True
                            process.terminate()
                            return
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                            session.output_limited = True
                    with output_lock:
                        output_file.seek(0, os.SEEK_END)
                        output_file.write(chunk)
                        output_file.flush()
                    output_size += len(chunk)
                    output_event.set()
                    if session.output_limited:
                        process.terminate()
                        return

            reader_task = asyncio.create_task(
                _capture_output(),
                name=f"local_shell_output_{session_id}",
            )
            wait_task = asyncio.create_task(
                process.wait(),
                name=f"local_shell_wait_{session_id}",
            )
            wait_task.add_done_callback(lambda _: output_event.set())
            session = _LocalShellSession(
                session_id=session_id,
                owner_id=owner_id,
                creator_id=creator_id,
                creator_is_admin=creator_is_admin,
                sandboxed=sandboxed,
                process=process,
                output_file=output_file,
                output_lock=output_lock,
                started_at=time.time(),
                output_event=output_event,
                reader_task=reader_task,
                wait_task=wait_task,
                permission_check=permission_check,
                windows_job=windows_job,
            )

            if timeout is not None:

                async def _enforce_timeout() -> None:
                    deadline = time.monotonic() + timeout
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(wait_task),
                            timeout=timeout,
                        )
                        # The Shell may exit before descendants release stdout.
                        # Keep the original deadline for the entire Windows job.
                        if windows_job is not None:
                            while windows_job.active_processes():
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    raise TimeoutError
                                await asyncio.sleep(min(0.05, remaining))
                    except TimeoutError:
                        session.timed_out = True
                        logger.warning(
                            "Managed local shell session timed out: session_id=%s pid=%s",
                            session_id,
                            process.pid,
                        )
                        await self._terminate_process(session)

                session.timeout_task = asyncio.create_task(
                    _enforce_timeout(),
                    name=f"local_shell_timeout_{session_id}",
                )

            self._sessions[session_id] = session

        if not permission_check():
            await self.shutdown_sessions(invalid_only=True)
            raise PermissionError("Local shell permissions changed; retry the command.")

        if yield_time_ms > 0:
            try:
                await asyncio.wait_for(
                    asyncio.shield(wait_task),
                    timeout=yield_time_ms / 1000,
                )
            except TimeoutError:
                pass

        return await self.poll_session(
            owner_id=owner_id,
            requester_id=creator_id,
            requester_is_admin=creator_is_admin,
            session_id=session_id,
            cursor=0,
            yield_time_ms=0,
            max_output_chars=max_output_chars,
        )

    async def list_sessions(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
    ) -> dict[str, Any]:
        """List managed shell sessions visible to one requester.

        Args:
            owner_id: Unified message origin containing the sessions.
            requester_id: User ID or non-user principal requesting the session list.
            requester_is_admin: Whether the requester is an administrator.

        Returns:
            Session summaries scoped to the conversation and requester.
        """
        async with self._sessions_lock:
            sessions = [
                session
                for session in self._sessions.values()
                if session.owner_id == owner_id
                and (
                    requester_is_admin
                    or (
                        not session.creator_is_admin
                        and session.creator_id == requester_id
                    )
                )
            ]

        items = []
        for session in sessions:
            exit_code = session.process.returncode
            status = (
                "running"
                if exit_code is None
                else (
                    "timed_out"
                    if session.timed_out
                    else (
                        "output_limited"
                        if session.output_limited
                        else (
                            "terminated"
                            if session.terminated
                            else ("completed" if exit_code == 0 else "failed")
                        )
                    )
                )
            )
            try:
                output_size = os.fstat(session.output_file.fileno()).st_size
            except (OSError, ValueError):
                output_size = session.cursor
            items.append(
                {
                    "session_id": session.session_id,
                    "pid": session.process.pid,
                    "status": status,
                    "exit_code": exit_code,
                    "started_at": session.started_at,
                    "sandboxed": session.sandboxed,
                    "unread_output_bytes": max(output_size - session.cursor, 0),
                }
            )
        return {"sessions": items}

    async def poll_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        cursor: int | None = None,
        yield_time_ms: int = 0,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Read new output and status from a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting the output.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            cursor: Byte offset to read from. Defaults to the last returned offset.
            yield_time_ms: Maximum wait for new output or process completion, up to
                300000 milliseconds.
            max_output_chars: Maximum output bytes returned in this call.

        Returns:
            Incremental output, next cursor, process status, and exit code.

        Raises:
            ValueError: If the session is unavailable or an argument is invalid.
        """
        if yield_time_ms < 0 or yield_time_ms > 300_000:
            raise ValueError("`yield_time_ms` must be between 0 and 300000.")
        if max_output_chars < 1:
            raise ValueError("`max_output_chars` must be greater than 0.")

        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        read_cursor = session.cursor if cursor is None else cursor
        if read_cursor < 0:
            raise ValueError("`cursor` must be greater than or equal to 0.")

        def _read_output() -> tuple[bytes, int, int]:
            with session.output_lock:
                if session.output_file.closed:
                    return b"", read_cursor, read_cursor
                output_size = os.fstat(session.output_file.fileno()).st_size
                normalized_cursor = min(read_cursor, output_size)
                session.output_file.seek(normalized_cursor)
                raw_output = session.output_file.read(max_output_chars)
            return (
                raw_output,
                normalized_cursor + len(raw_output),
                output_size,
            )

        if session.wait_task.done():
            await session.reader_task
        raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        if not raw_output and session.process.returncode is None and yield_time_ms > 0:
            session.output_event.clear()
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)
            if not raw_output and session.process.returncode is None:
                output_waiter = asyncio.create_task(session.output_event.wait())
                done, _ = await asyncio.wait(
                    {output_waiter, session.wait_task},
                    timeout=yield_time_ms / 1000,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if output_waiter not in done:
                    output_waiter.cancel()
                    try:
                        await output_waiter
                    except asyncio.CancelledError:
                        pass
                if session.wait_task.done():
                    await session.reader_task
                raw_output, next_cursor, output_size = await asyncio.to_thread(
                    _read_output
                )

        exit_code = session.process.returncode
        if exit_code is not None:
            await session.reader_task
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        exit_code = session.process.returncode
        if exit_code is not None and not session.reader_task.done():
            await session.reader_task
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        session.cursor = next_cursor
        status = (
            "running"
            if exit_code is None
            else (
                "timed_out"
                if session.timed_out
                else (
                    "output_limited"
                    if session.output_limited
                    else (
                        "terminated"
                        if session.terminated
                        else ("completed" if exit_code == 0 else "failed")
                    )
                )
            )
        )
        has_more = next_cursor < output_size
        session_closed = exit_code is not None and not has_more
        result = {
            "session_id": session.session_id,
            "pid": session.process.pid,
            "status": status,
            "stdout": _decode_shell_output(raw_output),
            "stderr": "",
            "exit_code": exit_code,
            "cursor": next_cursor,
            "has_more": has_more,
            "session_closed": session_closed,
        }
        if session_closed:
            await self._remove_session(session)
        return result

    async def write_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        chars: str,
    ) -> dict[str, Any]:
        """Write text to the stdin pipe of a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal writing to the process.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            chars: Text to write verbatim.

        Returns:
            Current process status after the write.

        Raises:
            ValueError: If the session is unavailable or no longer accepts input.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        if (
            session.terminated
            or session.process.returncode is not None
            or session.process.stdin is None
        ):
            raise ValueError(f"Shell session {session_id} is not accepting input.")
        session.process.stdin.write(chars.encode("utf-8"))
        await session.process.stdin.drain()
        return {
            "session_id": session_id,
            "pid": session.process.pid,
            "status": "running",
            "written_chars": len(chars),
        }

    async def interrupt_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        yield_time_ms: int = 1_000,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Send an interrupt signal to a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting the interrupt.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            yield_time_ms: Maximum wait for output or exit after the signal.
            max_output_chars: Maximum output bytes returned after the signal.

        Returns:
            Incremental output and status after sending the interrupt.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        if session.process.returncode is None:
            if session.sandboxed:
                cast(SandboxProcess, session.process).interrupt()
            elif os.name == "nt":
                session.process.send_signal(
                    getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
                )
            else:
                try:
                    os.killpg(session.process.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        return await self.poll_session(
            owner_id=owner_id,
            requester_id=requester_id,
            requester_is_admin=requester_is_admin,
            session_id=session_id,
            yield_time_ms=yield_time_ms,
            max_output_chars=max_output_chars,
        )

    async def terminate_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Terminate a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting termination.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            max_output_chars: Maximum remaining output bytes to return.

        Returns:
            Remaining output and final process status.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        session.terminated = True
        await self._terminate_process(session)
        return await self.poll_session(
            owner_id=owner_id,
            requester_id=requester_id,
            requester_is_admin=requester_is_admin,
            session_id=session_id,
            yield_time_ms=0,
            max_output_chars=max_output_chars,
        )

    async def shutdown_sessions(self, *, invalid_only: bool = False) -> None:
        """Terminate and remove managed local shell sessions.

        Args:
            invalid_only: Keep sessions whose creation permissions still apply.
        """
        async with self._sessions_lock:
            sessions = [
                session
                for session in self._sessions.values()
                if not invalid_only
                or getattr(session, "permission_check", None) is None
                or not session.permission_check()
            ]
            for session in sessions:
                session.terminated = True
        termination_results = await asyncio.gather(
            *(self._terminate_process(session) for session in sessions),
            return_exceptions=True,
        )
        for session, result in zip(sessions, termination_results, strict=True):
            if isinstance(result, BaseException):
                logger.warning(
                    "Failed to terminate managed local shell session %s: %s",
                    session.session_id,
                    result,
                )
        await asyncio.gather(
            *(session.reader_task for session in sessions),
            return_exceptions=True,
        )
        for session in sessions:
            await self._remove_session(session)

    async def _get_owned_session(
        self,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
    ) -> _LocalShellSession:
        """Resolve a shell session while enforcing requester ownership.

        Args:
            owner_id: Unified message origin that must contain the session.
            requester_id: User ID or non-user principal requesting access.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.

        Returns:
            Matching managed shell session.

        Raises:
            ValueError: If the session is unavailable or its permissions changed.
        """
        async with self._sessions_lock:
            session = self._sessions.get(session_id)
        if (
            session is None
            or session.owner_id != owner_id
            or (
                not requester_is_admin
                and (session.creator_is_admin or session.creator_id != requester_id)
            )
        ):
            raise ValueError(
                f"Shell session {session_id} was not found or has expired. "
                "Start a new shell session."
            )
        if (
            getattr(session, "permission_check", None) is None
            or not session.permission_check()
        ):
            await self.shutdown_sessions(invalid_only=True)
            raise ValueError(
                f"Shell session {session_id} expired after a permission change. "
                "Start a new shell session."
            )
        return session

    async def _terminate_process(self, session: _LocalShellSession) -> None:
        """Gracefully terminate a process group, then force it if needed.

        Args:
            session: Managed shell session to terminate.
        """
        if session.windows_job is not None:
            try:
                session.windows_job.terminate()
                await asyncio.wait_for(asyncio.shield(session.wait_task), 5)
                deadline = time.monotonic() + 5
                while session.windows_job.active_processes():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Windows shell descendants did not exit")
                    await asyncio.sleep(0.01)
            finally:
                session.windows_job.close()
            return
        if (
            os.name == "nt"
            and not session.sandboxed
            and session.process.returncode is not None
        ):
            return
        if session.sandboxed:
            session.process.terminate()
        elif os.name == "nt":
            try:
                taskkill_result = await asyncio.to_thread(
                    subprocess.run,
                    ["taskkill", "/F", "/T", "/PID", str(session.process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except Exception:
                session.process.terminate()
            else:
                if taskkill_result.returncode != 0:
                    session.process.terminate()
        else:
            try:
                os.killpg(session.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        try:
            await asyncio.wait_for(
                asyncio.shield(session.wait_task),
                timeout=5,
            )
        except TimeoutError:
            pass
        # The leader may have exited while children remain in its process group.
        if session.sandboxed:
            session.process.kill()
        elif os.name == "nt":
            if session.process.returncode is None:
                session.process.kill()
        else:
            try:
                os.killpg(session.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await session.wait_task

    async def _remove_session(self, session: _LocalShellSession) -> None:
        """Remove a completed session and its temporary output file.

        Args:
            session: Managed shell session to remove.
        """
        async with self._sessions_lock:
            if self._sessions.get(session.session_id) is session:
                self._sessions.pop(session.session_id, None)
        timeout_task = session.timeout_task
        if (
            timeout_task is not None
            and timeout_task is not asyncio.current_task()
            and not timeout_task.done()
        ):
            timeout_task.cancel()
            try:
                await timeout_task
            except asyncio.CancelledError:
                pass
        with session.output_lock:
            session.output_file.close()
        if session.windows_job is not None:
            session.windows_job.close()
        if session.sandboxed and (close := getattr(session.process, "close", None)):
            # The native waiter must finish before its process handle is closed.
            await session.wait_task
            await asyncio.to_thread(close)


@dataclass
class LocalPythonComponent(PythonComponent):
    async def exec(
        self,
        code: str,
        kernel_id: str | None = None,
        timeout: int = 30,
        silent: bool = False,
        cwd: str | None = None,
        sandboxed: bool = False,
        allow_network: bool = False,
        filesystem_scope: str = "workspace",
        readable_roots: tuple[Path, ...] = (),
        writable_roots: tuple[Path, ...] = (),
    ) -> dict[str, Any]:
        """Execute Python locally, optionally inside the platform sandbox.

        Args:
            code: Python source to execute.
            kernel_id: Reserved kernel identifier for protocol compatibility.
            timeout: Hard execution timeout in seconds.
            silent: Whether to suppress standard output.
            cwd: Working directory for the process.
            sandboxed: Whether to isolate execution with the platform sandbox.
            allow_network: Whether an isolated process may access the network.
            filesystem_scope: Filesystem scope applied to an isolated process.
            readable_roots: Additional directories readable by an isolated process.
            writable_roots: Additional directories writable by an isolated process.

        Returns:
            Python output and error data in the computer component format.
        """

        def _run() -> dict[str, Any]:
            try:
                working_dir = (
                    Path(cwd).resolve() if cwd else Path(get_astrbot_root()).resolve()
                )
                if sandboxed:
                    sandbox = create_process_sandbox()
                    result = sandbox.run(
                        [sys.executable, "-c", code],
                        SandboxSpec(
                            workspace=working_dir,
                            allow_network=allow_network,
                            filesystem_scope=filesystem_scope,
                            readable_roots=readable_roots,
                            writable_roots=writable_roots,
                        ),
                        timeout=timeout,
                        output_limit=_LOCAL_SANDBOX_MAX_OUTPUT_BYTES,
                        discard_stdout=silent,
                    )
                    stdout = _decode_shell_output(result.stdout)
                    stderr = _decode_shell_output(result.stderr)
                    stdout_limited = result.stdout_limited
                    stderr_limited = result.stderr_limited
                else:
                    child_env = os.environ.copy()
                    if sys.platform == "win32":
                        # Keep Python tool output UTF-8.
                        child_env.setdefault("PYTHONIOENCODING", "utf-8")
                    run_command = [
                        os.environ.get("PYTHON", sys.executable),
                        "-c",
                        code,
                    ]
                    result = subprocess.run(
                        run_command,
                        timeout=timeout,
                        capture_output=True,
                        cwd=working_dir,
                        env=child_env,
                    )
                    stdout = "" if silent else _decode_shell_output(result.stdout)
                    stderr = _decode_shell_output(result.stderr)
                    stdout_limited = False
                    stderr_limited = False
                if stdout_limited or stderr_limited:
                    limit_error = (
                        "Execution output exceeded "
                        f"{_LOCAL_SANDBOX_MAX_OUTPUT_BYTES} bytes."
                    )
                    stderr = f"{stderr}\n{limit_error}".strip()
                execution_error = (
                    stderr
                    if result.returncode != 0 or stdout_limited or stderr_limited
                    else ""
                )
                return {
                    "data": {
                        "output": {"text": stdout, "images": []},
                        "error": execution_error,
                    }
                }
            except (SandboxTimeoutError, subprocess.TimeoutExpired):
                return {
                    "data": {
                        "output": {"text": "", "images": []},
                        "error": "Execution timed out.",
                    }
                }

        return await asyncio.to_thread(_run)


@dataclass
class LocalFileSystemComponent(FileSystemComponent):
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


class LocalBooter(ComputerBooter):
    def __init__(self) -> None:
        self._fs = LocalFileSystemComponent()
        self._python = LocalPythonComponent()
        self._shell = LocalShellComponent()

    async def boot(self, session_id: str) -> None:
        logger.info(f"Local computer booter initialized for session: {session_id}")

    async def shutdown(self, **_kwargs: Any) -> None:
        await self._shell.shutdown_sessions()
        logger.info("Local computer booter shutdown complete.")

    @property
    def fs(self) -> FileSystemComponent:
        return self._fs

    @property
    def python(self) -> PythonComponent:
        return self._python

    @property
    def shell(self) -> ShellComponent:
        return self._shell

    async def upload_file(self, path: str, file_name: str) -> dict:
        raise NotImplementedError(
            "LocalBooter does not support upload_file operation. Use shell instead."
        )

    async def download_file(self, remote_path: str, local_path: str) -> None:
        raise NotImplementedError(
            "LocalBooter does not support download_file operation. Use shell instead."
        )

    async def available(self) -> bool:
        return True
