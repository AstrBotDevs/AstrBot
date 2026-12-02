import asyncio
import contextlib
import importlib
import importlib.metadata as importlib_metadata
import importlib.util
import locale
import logging
import ntpath
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from astrbot.core.utils.astrbot_path import get_astrbot_site_packages_path
from astrbot.core.utils.core_constraints import CoreConstraintsProvider
from astrbot.core.utils.desktop_core_lock import get_desktop_core_lock_modules
from astrbot.core.utils.requirements_utils import (
    canonicalize_distribution_name as _canonicalize_distribution_name,
)
from astrbot.core.utils.requirements_utils import (
    extract_requirement_name,
    extract_requirement_names,
    parse_package_install_input,
)
from astrbot.core.utils.runtime_env import (
    is_frozen_runtime,
    is_packaged_desktop_runtime,
)

logger = logging.getLogger("astrbot")

_SITE_PACKAGES_IMPORT_LOCK = threading.RLock()
_WINDOWS_UNC_PATH_PREFIXES = ("\\\\?\\UNC\\", "\\??\\UNC\\")
_WINDOWS_EXTENDED_PATH_PREFIXES = ("\\\\?\\", "\\??\\")
_ENV_INDEX_URL_KEYS = ("PIP_INDEX_URL", "UV_DEFAULT_INDEX", "UV_INDEX_URL")
_UV_INCOMPATIBLE_OPTIONS = frozenset({"--upgrade-strategy"})
_UV_INCOMPATIBLE_PIP_ENV_KEYS = frozenset(
    {
        "PIP_NO_INDEX",
        "PIP_FIND_LINKS",
        "PIP_EXTRA_INDEX_URL",
        "PIP_TRUSTED_HOST",
        "PIP_CERT",
        "PIP_CLIENT_CERT",
        "PIP_PROXY",
        "PIP_TIMEOUT",
        "PIP_RETRIES",
        "PIP_CONFIG_FILE",
    }
)
_UV_UNSUPPORTED_ARG_PATTERNS = (
    re.compile(r"error:\s+unexpected argument\b", re.IGNORECASE),
    re.compile(r"error:\s+pip's\s+`[^`]+`\s+is unsupported\b", re.IGNORECASE),
    re.compile(
        r"error:\s+the argument\s+'[^']+'\s+cannot be used with\b", re.IGNORECASE
    ),
)
_UV_NO_SOLUTION_PATTERN = re.compile(
    r"(?:\bno solution found when resolving dependencies\b|\byour requirements are unsatisfiable\b)",
    re.IGNORECASE,
)
_UV_NO_SOLUTION_HEADER_PATTERN = re.compile(
    r"\bno solution found when resolving dependencies\b",
    re.IGNORECASE,
)
_UV_AVAILABLE_VERSIONS_PATTERN = re.compile(
    r"\bonly the following versions of\b.+\bare available:\s*$",
    re.IGNORECASE,
)
_UV_DIRECT_CONFLICT_PATTERN = re.compile(
    r"\byou require\s+.+\s+and\s+.+",
    re.IGNORECASE,
)
_UV_NOT_FOUND_PATTERN = re.compile(
    r"\b(?:was not found in the (?:package registry|cache)|there is no version of|was not found)\b",
    re.IGNORECASE,
)
_PIP_FAILURE_PATTERNS = {
    "error_prefix": re.compile(r"^\s*error:", re.IGNORECASE),
    "user_requested": re.compile(r"\bthe user requested\b", re.IGNORECASE),
    "resolution_impossible": re.compile(r"\bresolutionimpossible\b", re.IGNORECASE),
    "cannot_install": re.compile(r"\bcannot install\b", re.IGNORECASE),
    "conflict": re.compile(r"\bconflict(?:ing|s)?\b", re.IGNORECASE),
    "constraint": re.compile(r"\(constraint\)", re.IGNORECASE),
    "dependency_detail": re.compile(r"\bdepends on\b", re.IGNORECASE),
}
_SENSITIVE_PIP_VALUE_KEYS = frozenset(
    {"password", "passwd", "pass", "api_token", "token", "auth_token"}
)
_MAX_PIP_OUTPUT_LINES = 200
_DEFAULT_INSTALL_TIMEOUT_SECONDS = 600


class DependencyConflictError(Exception):
    """Raised when pip encounters a dependency conflict."""

    def __init__(
        self, message: str, errors: list[str], *, is_core_conflict: bool
    ) -> None:
        super().__init__(message)
        self.errors = errors
        self.is_core_conflict = is_core_conflict


class PipInstallError(Exception):
    """Raised when pip install fails without a classified dependency conflict."""

    def __init__(
        self,
        message: str,
        *,
        code: int,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.timed_out = timed_out


@dataclass
class PipConflictContext:
    relevant_lines: list[str]
    requested_lines: list[str]
    dependency_detail_lines: list[str]
    constraint_lines: list[str]
    has_strong_conflict_signal: bool
    has_contextual_conflict_signal: bool


def _prepend_sys_path(path: str) -> None:
    normalized_target = os.path.realpath(path)
    sys.path[:] = [
        item for item in sys.path if os.path.realpath(item) != normalized_target
    ]
    sys.path.insert(0, normalized_target)


def _normalize_sensitive_pip_key(raw_key: str) -> str:
    return raw_key.lstrip("-").replace("-", "_").lower()


def _is_sensitive_pip_value_key(raw_key: str) -> bool:
    return _normalize_sensitive_pip_key(raw_key) in _SENSITIVE_PIP_VALUE_KEYS


def _redact_url_credentials(raw_value: str) -> str:
    """Redact URL credentials and known inline secret values for safe logging."""
    parsed = urlparse(raw_value)
    if parsed.netloc and "@" in parsed.netloc:
        hostname = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return parsed._replace(netloc=f"<redacted>@{hostname}{port}").geturl()

    if raw_value.startswith("--"):
        option, separator, _ = raw_value.partition("=")
        if separator and _is_sensitive_pip_value_key(option):
            return f"{option}=****"
        return raw_value

    key, separator, _ = raw_value.partition("=")
    if separator and _is_sensitive_pip_value_key(key):
        return f"{key}=****"

    return raw_value


def _redact_pip_args_for_logging(args: list[str]) -> list[str]:
    redacted_args: list[str] = []
    redact_next_value = False

    for arg in args:
        if redact_next_value:
            redacted_args.append("****")
            redact_next_value = False
            continue

        if arg.startswith("--") and "=" in arg:
            option, value = arg.split("=", 1)
            if _is_sensitive_pip_value_key(option):
                redacted_args.append(f"{option}=****")
            else:
                redacted_args.append(f"{option}={_redact_url_credentials(value)}")
            continue

        if arg.startswith("-i") and arg != "-i":
            redacted_args.append(f"-i{_redact_url_credentials(arg[2:])}")
            continue

        if _is_sensitive_pip_value_key(arg):
            redacted_args.append(arg)
            redact_next_value = True
            continue

        redacted_args.append(_redact_url_credentials(arg))

    return redacted_args


def _package_specs_override_index(package_specs: list[str]) -> bool:
    for index, spec in enumerate(package_specs):
        if spec == "--no-index":
            return True
        if spec in {"-i", "--index-url", "--default-index"}:
            if index + 1 < len(package_specs):
                return True
            continue
        if spec.startswith(("--index-url=", "--default-index=")):
            return True
        if spec.startswith("-i") and spec != "-i":
            return True
    return False


def _resolve_env_index_url(env: Mapping[str, str] | None = None) -> str | None:
    """Return the first non-empty index URL configured in environment variables.

    Args:
        env: Optional environment mapping to inspect. Defaults to ``os.environ``.

    Returns:
        The trimmed index URL string if present, otherwise ``None``.
    """
    source_env = os.environ if env is None else env
    for key in _ENV_INDEX_URL_KEYS:
        value = source_env.get(key)
        if value and value.strip():
            return value.strip()
    return None


def _get_python_subprocess_executable() -> str | None:
    """Return the current Python interpreter path for non-frozen subprocesses.

    Symlinks are intentionally preserved so virtual environment interpreters keep
    their venv context instead of resolving back to the base interpreter.

    Returns:
        Path to the current Python interpreter, or ``None`` in frozen runtimes
        or when ``sys.executable`` is empty.
    """
    if is_frozen_runtime():
        return None

    executable = sys.executable
    if not executable:
        return None

    if sys.platform == "win32" and executable.startswith(
        (*_WINDOWS_UNC_PATH_PREFIXES, *_WINDOWS_EXTENDED_PATH_PREFIXES)
    ):
        return _normalize_windows_native_build_path(executable)

    return executable


def _find_uv_executable(python_executable: str | None = None) -> str | None:
    """Locate the ``uv`` executable on PATH or beside the active Python interpreter.

    Args:
        python_executable: Optional Python interpreter path whose parent
            directory is checked as a fallback when ``uv`` is not on ``PATH``.

    Returns:
        Resolved path to the ``uv`` executable, or ``None`` if not found.
    """
    uv_executable = shutil.which("uv")
    if uv_executable:
        return uv_executable

    if python_executable:
        python_path = Path(python_executable)
        if python_path.is_absolute() or len(python_path.parts) > 1 or python_path.drive:
            return shutil.which("uv", path=str(python_path.parent))

    return None


def _args_have_uv_incompatible_option(args: Sequence[str]) -> bool:
    """Return whether CLI flags include options unsupported by ``uv pip``.

    Args:
        args: Installer argument tokens excluding the subcommand name.

    Returns:
        ``True`` if any flag matches an option requiring ``pip``.
    """
    for arg in args:
        option = arg.split("=", 1)[0]
        if option in _UV_INCOMPATIBLE_OPTIONS:
            return True
    return False


def _has_uv_incompatible_pip_env(env: Mapping[str, str] | None = None) -> bool:
    """Return whether pip-specific environment variables require running pip directly.

    Args:
        env: Environment mapping to inspect. Defaults to ``os.environ``.

    Returns:
        ``True`` when any pip-only environment variable is set to a non-empty value.
    """
    source_env = os.environ if env is None else env
    for key, value in source_env.items():
        if key.upper() in _UV_INCOMPATIBLE_PIP_ENV_KEYS and value and value.strip():
            return True
    return False


def _is_uv_unsupported_argument_failure(
    result_code: int,
    output_lines: Sequence[str],
) -> bool:
    """Return whether ``uv pip`` exited because of an unsupported pip option.

    Args:
        result_code: Subprocess exit code returned by ``uv``.
        output_lines: Captured stdout/stderr output lines from ``uv``.

    Returns:
        ``True`` when exit code and CLI diagnostics indicate unsupported flags.
    """
    if result_code != 2:
        return False
    return any(
        pattern.search(line)
        for line in output_lines
        for pattern in _UV_UNSUPPORTED_ARG_PATTERNS
    )


def _decode_subprocess_line(raw_line: bytes) -> str:
    """Decode one subprocess output line across UTF-8, locale, and Windows GBK.

    Args:
        raw_line: Raw bytes of a single output line from the child process.

    Returns:
        Decoded text with trailing CR/LF characters stripped.
    """
    cleaned = raw_line.rstrip(b"\r\n")
    try:
        return cleaned.decode("utf-8")
    except UnicodeDecodeError:
        pass

    preferred_encoding = locale.getpreferredencoding(False)
    if preferred_encoding and preferred_encoding.lower() not in {"utf-8", "utf8"}:
        try:
            return cleaned.decode(preferred_encoding)
        except UnicodeDecodeError:
            pass

    if sys.platform == "win32":
        try:
            return cleaned.decode("gbk")
        except UnicodeDecodeError:
            pass

    return cleaned.decode("utf-8", errors="replace")


def _build_subprocess_env() -> dict[str, str]:
    """Build the isolated environment mapping passed to installer subprocesses.

    Returns:
        Copy of ``os.environ`` configured for non-interactive streaming and any
        packaged Windows native build headers/libraries.
    """
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("UV_NO_PROGRESS", "1")
    env.setdefault("NO_COLOR", "1")
    env_updates = _build_packaged_windows_runtime_build_env(base_env=env)
    if env_updates:
        updated_upper = {key.upper() for key in env_updates}
        for existing_key in [key for key in env if key.upper() in updated_upper]:
            env.pop(existing_key, None)
        env.update(env_updates)
    return env


async def _run_subprocess_streaming(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Run an installer command in a subprocess and stream output to the logger.

    Args:
        cmd: Full command and argument vector to execute.
        env: Optional environment mapping passed to the child process.

    Returns:
        Tuple of the process exit code and the bounded tail of decoded output lines.
    """
    subprocess_kwargs: dict[str, object] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.STDOUT,
        "env": dict(env) if env is not None else None,
    }
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            subprocess_kwargs["creationflags"] = creationflags

    process = await asyncio.create_subprocess_exec(*cmd, **subprocess_kwargs)
    output_lines: deque[str] = deque(maxlen=_MAX_PIP_OUTPUT_LINES)
    buffer = bytearray()
    pending_cr = False

    try:
        assert process.stdout is not None
        while True:
            chunk = await process.stdout.read(4096)
            if not chunk:
                break

            if pending_cr:
                if chunk.startswith(b"\n"):
                    chunk = chunk[1:]
                pending_cr = False

            buffer.extend(chunk)
            while True:
                nl_pos = buffer.find(b"\n")
                cr_pos = buffer.find(b"\r")
                if nl_pos == -1 and cr_pos == -1:
                    break

                if cr_pos != -1 and (nl_pos == -1 or cr_pos < nl_pos):
                    raw_line = bytes(buffer[:cr_pos])
                    if cr_pos == len(buffer) - 1:
                        del buffer[:]
                        pending_cr = True
                    elif buffer[cr_pos + 1] == ord("\n"):
                        del buffer[: cr_pos + 2]
                    else:
                        del buffer[: cr_pos + 1]
                else:
                    raw_line = bytes(buffer[:nl_pos])
                    del buffer[: nl_pos + 1]

                line = _decode_subprocess_line(raw_line)
                logger.info(line)
                output_lines.append(line)

        if buffer:
            line = _decode_subprocess_line(bytes(buffer))
            if line:
                logger.info(line)
                output_lines.append(line)

        result_code = await process.wait()
    except BaseException:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except BaseException:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(BaseException):
                    await process.wait()
        raise

    return result_code, list(output_lines)


def _normalize_windows_native_build_path(path: str) -> str:
    """Normalize a Windows path returned by native APIs or sys.executable.

    Extended UNC prefixes are converted back to the standard ``\\server`` form,
    other extended prefixes are stripped, and the remaining path is normalized.
    """
    normalized = path.replace("/", "\\")

    # Extended UNC: \\?\UNC\server\share\... -> \\server\share\...
    for prefix in _WINDOWS_UNC_PATH_PREFIXES:
        if normalized.startswith(prefix):
            return ntpath.normpath(f"\\\\{normalized[len(prefix) :]}")

    # Other extended prefixes are stripped before normalizing the path.
    for prefix in _WINDOWS_EXTENDED_PATH_PREFIXES:
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :]
            break

    return ntpath.normpath(normalized)


def _get_case_insensitive_env_value(
    env: Mapping[str, str],
    upper_to_key: Mapping[str, str],
    name: str,
) -> str | None:
    direct = env.get(name)
    if direct is not None:
        return direct

    existing_key = upper_to_key.get(name.upper())
    if existing_key is not None:
        return env.get(existing_key)

    return None


def _build_packaged_windows_runtime_build_env(
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    if sys.platform != "win32" or not is_packaged_desktop_runtime():
        return {}

    base_env = os.environ if base_env is None else base_env

    runtime_executable = _normalize_windows_native_build_path(sys.executable)
    runtime_dir = ntpath.dirname(runtime_executable)
    if not runtime_dir:
        return {}

    include_dir = _normalize_windows_native_build_path(
        ntpath.join(runtime_dir, "include")
    )
    libs_dir = _normalize_windows_native_build_path(ntpath.join(runtime_dir, "libs"))
    include_exists = os.path.isdir(include_dir)
    libs_exists = os.path.isdir(libs_dir)

    if not (include_exists or libs_exists):
        return {}

    upper_to_key = {key.upper(): key for key in base_env}
    env_updates: dict[str, str] = {}

    if include_exists:
        existing = _get_case_insensitive_env_value(base_env, upper_to_key, "INCLUDE")
        env_updates["INCLUDE"] = (
            f"{include_dir};{existing}" if existing else include_dir
        )
    if libs_exists:
        existing = _get_case_insensitive_env_value(base_env, upper_to_key, "LIB")
        env_updates["LIB"] = f"{libs_dir};{existing}" if existing else libs_dir

    return env_updates


def _matches_pip_failure_pattern(line: str, *pattern_names: str) -> bool:
    names = pattern_names or tuple(_PIP_FAILURE_PATTERNS)
    return any(_PIP_FAILURE_PATTERNS[name].search(line) for name in names)


def _normalize_conflict_detail_line(line: str) -> str:
    stripped = line.strip()
    if _matches_pip_failure_pattern(stripped, "user_requested"):
        return re.sub(
            r"^\s*The user requested\s+",
            "",
            stripped,
            flags=re.IGNORECASE,
        )
    return stripped


def _build_pip_conflict_context(output_lines: list[str]) -> PipConflictContext | None:
    matched_indices = [
        index
        for index, line in enumerate(output_lines)
        if _matches_pip_failure_pattern(line)
    ]
    if matched_indices:
        relevant_index_set: set[int] = set()
        for index in matched_indices:
            start = max(0, index - 1)
            end = min(len(output_lines), index + 2)
            relevant_index_set.update(range(start, end))
        relevant_output_lines = [
            line
            for index, line in enumerate(output_lines)
            if index in relevant_index_set
        ]
    else:
        relevant_output_lines = output_lines[-5:]

    if not relevant_output_lines:
        return None

    dependency_detail_lines = [
        line.strip()
        for line in relevant_output_lines
        if _matches_pip_failure_pattern(line, "dependency_detail")
    ]
    requested_lines = [
        line.strip()
        for line in relevant_output_lines
        if _matches_pip_failure_pattern(line, "user_requested")
        and not _matches_pip_failure_pattern(line, "constraint")
    ]
    if not requested_lines:
        requested_lines = [
            line
            for line in dependency_detail_lines
            if not _matches_pip_failure_pattern(line, "constraint")
        ]
    constraint_lines = [
        line.strip()
        for line in relevant_output_lines
        if _matches_pip_failure_pattern(line, "constraint")
    ]

    has_strong_conflict_signal = any(
        _matches_pip_failure_pattern(
            line,
            "resolution_impossible",
            "cannot_install",
        )
        for line in relevant_output_lines
    )

    has_contextual_conflict_signal = any(
        _matches_pip_failure_pattern(line, "conflict") for line in relevant_output_lines
    ) and bool(dependency_detail_lines or requested_lines or constraint_lines)

    return PipConflictContext(
        relevant_lines=relevant_output_lines,
        requested_lines=requested_lines,
        dependency_detail_lines=dependency_detail_lines,
        constraint_lines=constraint_lines,
        has_strong_conflict_signal=has_strong_conflict_signal,
        has_contextual_conflict_signal=has_contextual_conflict_signal,
    )


def _extract_uv_causal_clauses(output_lines: Sequence[str]) -> list[str]:
    """Extract causal resolver sentences from ``uv`` no-solution output.

    Args:
        output_lines: Captured stdout/stderr lines from ``uv pip install``.

    Returns:
        List of normalized ``Because ...`` causal reason clauses, excluding
        pre-failure logs, available-version enumerations, and trailing hints.
    """
    start_index = 0
    for index, line in enumerate(output_lines):
        if _UV_NO_SOLUTION_HEADER_PATTERN.search(line):
            start_index = index + 1
            break

    filtered_lines: list[str] = []
    in_available_versions = False
    for raw_line in output_lines[start_index:]:
        stripped = raw_line.strip()
        if not stripped:
            in_available_versions = False
            continue

        cleaned = stripped.removeprefix("╰─▶").strip()
        if _UV_AVAILABLE_VERSIONS_PATTERN.search(cleaned):
            in_available_versions = True
            continue

        if in_available_versions:
            if cleaned.lower().startswith("we can conclude"):
                in_available_versions = False
                continue
            if re.match(r"^(?:and\s+)?because\b", cleaned, re.IGNORECASE):
                in_available_versions = False
            else:
                continue

        if cleaned.lower().startswith("hint:"):
            break

        filtered_lines.append(cleaned)

    joined = " ".join(filtered_lines)
    return [
        match.group(1).strip()
        for match in re.finditer(
            r"\b(?:and\s+)?because\s+(.+?)(?=(?:,\s+we can conclude\b|\.\s+(?:and\s+)?because\b|$))",
            joined,
            re.IGNORECASE,
        )
    ]


def _classify_pip_failure(
    output_lines: list[str],
    *,
    constraint_specs: Sequence[str] = (),
) -> DependencyConflictError | None:
    if any(_UV_NO_SOLUTION_PATTERN.search(line) for line in output_lines):
        causal_clauses = _extract_uv_causal_clauses(output_lines)
        if not causal_clauses:
            return None

        if any(_UV_NOT_FOUND_PATTERN.search(clause) for clause in causal_clauses):
            return None

        matched_constraints = [
            spec
            for spec in constraint_specs
            if any(
                re.search(
                    rf"(?<![A-Za-z0-9_.-]){re.escape(spec)}(?![A-Za-z0-9_.-])",
                    clause,
                    re.IGNORECASE,
                )
                for clause in causal_clauses
            )
        ]
        has_uv_conflict = bool(matched_constraints) or any(
            _UV_DIRECT_CONFLICT_PATTERN.search(clause)
            or _matches_pip_failure_pattern(clause, "dependency_detail")
            for clause in causal_clauses
        )
        if not has_uv_conflict:
            return None

        is_core_conflict = bool(matched_constraints)
        detail = (
            f" Conflict details: core constraint {matched_constraints[0]} could not be satisfied."
            if is_core_conflict
            else ""
        )
        if is_core_conflict:
            message = (
                f"A core dependency version protection conflict was detected.{detail} "
                "The dependency version required by the plugin is incompatible with "
                "AstrBot Core. The downgrade was blocked to preserve system stability. "
                "Contact the plugin author or adjust requirements.txt."
            )
        else:
            message = f"A dependency conflict was detected.{detail}"

        return DependencyConflictError(
            message,
            list(output_lines),
            is_core_conflict=is_core_conflict,
        )

    context = _build_pip_conflict_context(output_lines)
    if context is None:
        return None

    if (
        not context.has_strong_conflict_signal
        and not context.has_contextual_conflict_signal
        and not (context.requested_lines and context.constraint_lines)
    ):
        return None

    is_core_conflict = bool(context.constraint_lines)

    detail = ""
    if context.constraint_lines and context.requested_lines:
        detail = (
            " Conflict details: "
            f"{_normalize_conflict_detail_line(context.requested_lines[0])} vs "
            f"{_normalize_conflict_detail_line(context.constraint_lines[0])}."
        )
    elif len(context.dependency_detail_lines) >= 2:
        detail = (
            " Conflict details: "
            f"{_normalize_conflict_detail_line(context.dependency_detail_lines[0])} vs "
            f"{_normalize_conflict_detail_line(context.dependency_detail_lines[1])}."
        )

    if is_core_conflict:
        message = (
            f"A core dependency version protection conflict was detected.{detail} "
            "The dependency version required by the plugin is incompatible with "
            "AstrBot Core. The downgrade was blocked to preserve system stability. "
            "Contact the plugin author or adjust requirements.txt."
        )
    else:
        message = f"A dependency conflict was detected.{detail}"

    return DependencyConflictError(
        message,
        context.relevant_lines,
        is_core_conflict=is_core_conflict,
    )


def _extract_top_level_modules(
    distribution: importlib_metadata.Distribution,
) -> set[str]:
    try:
        text = distribution.read_text("top_level.txt") or ""
    except Exception:
        return set()

    modules: set[str] = set()
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        modules.add(candidate)
    return modules


def _collect_candidate_modules(
    requirement_names: set[str],
    site_packages_path: str,
) -> set[str]:
    by_name: dict[str, list[importlib_metadata.Distribution]] = {}
    try:
        for distribution in importlib_metadata.distributions(path=[site_packages_path]):
            distribution_name = (
                distribution.metadata["Name"]
                if "Name" in distribution.metadata
                else None
            )
            if not distribution_name:
                continue
            canonical_name = _canonicalize_distribution_name(distribution_name)
            by_name.setdefault(canonical_name, []).append(distribution)
    except Exception as exc:
        logger.warning(
            "Failed to read site-packages metadata; using fallback module names: %s",
            exc,
        )

    expanded_requirement_names: set[str] = set()
    pending = deque(requirement_names)
    while pending:
        requirement_name = pending.popleft()
        if requirement_name in expanded_requirement_names:
            continue
        expanded_requirement_names.add(requirement_name)

        for distribution in by_name.get(requirement_name, []):
            for dependency_line in distribution.requires or []:
                dependency_name = extract_requirement_name(dependency_line)
                if not dependency_name:
                    continue
                if dependency_name in expanded_requirement_names:
                    continue
                pending.append(dependency_name)

    candidates: set[str] = set()
    for requirement_name in expanded_requirement_names:
        matched_distributions = by_name.get(requirement_name, [])
        modules_for_requirement: set[str] = set()
        for distribution in matched_distributions:
            modules_for_requirement.update(_extract_top_level_modules(distribution))

        if modules_for_requirement:
            candidates.update(modules_for_requirement)
            continue

        fallback_module_name = requirement_name.replace("-", "_")
        if fallback_module_name:
            candidates.add(fallback_module_name)

    return candidates


def _ensure_preferred_modules(
    module_names: set[str],
    site_packages_path: str,
) -> None:
    unresolved_prefer_reasons = _prefer_modules_from_site_packages(
        module_names, site_packages_path
    )

    unresolved_modules: list[str] = []
    for module_name in sorted(module_names):
        if not _module_exists_in_site_packages(module_name, site_packages_path):
            continue
        if _is_module_loaded_from_site_packages(module_name, site_packages_path):
            continue

        failure_reason = unresolved_prefer_reasons.get(module_name)
        if failure_reason:
            unresolved_modules.append(f"{module_name} -> {failure_reason}")
            continue

        loaded_module = sys.modules.get(module_name)
        loaded_from = getattr(loaded_module, "__file__", "unknown")
        unresolved_modules.append(f"{module_name} -> {loaded_from}")

    if unresolved_modules:
        conflict_message = (
            "A conflict between plugin dependencies and the current runtime was "
            "detected, so the plugin cannot be loaded safely. "
            f"Conflicting modules: {', '.join(unresolved_modules)}"
        )
        raise RuntimeError(conflict_message)


def _module_exists_in_site_packages(module_name: str, site_packages_path: str) -> bool:
    base_path = os.path.join(site_packages_path, *module_name.split("."))
    package_init = os.path.join(base_path, "__init__.py")
    module_file = f"{base_path}.py"
    return os.path.isfile(package_init) or os.path.isfile(module_file)


def _is_module_loaded_from_site_packages(
    module_name: str,
    site_packages_path: str,
) -> bool:
    module = sys.modules.get(module_name)
    if module is None:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            return False

    module_file = getattr(module, "__file__", None)
    if not module_file:
        return False

    module_path = os.path.realpath(module_file)
    site_packages_real = os.path.realpath(site_packages_path)
    try:
        return (
            os.path.commonpath([module_path, site_packages_real]) == site_packages_real
        )
    except ValueError:
        return False


def _has_loaded_c_extension(module_name: str) -> bool:
    """检查 sys.modules 中目标模块的依赖子树是否已包含 C 扩展。

    遍历已加载的 key（如 'pikepdf'、'pikepdf._core'），
    检查其 __file__ 后缀是否为 .pyd / .so。
    """
    for key in list(sys.modules.keys()):
        if not (key == module_name or key.startswith(f"{module_name}.")):
            continue
        mod = sys.modules.get(key)
        if mod is None:
            continue
        mod_file = getattr(mod, "__file__", "") or ""
        if os.path.splitext(mod_file)[1].lower() in (".pyd", ".so"):
            return True
    return False


def _prefer_module_from_site_packages(
    module_name: str, site_packages_path: str
) -> bool:
    with _SITE_PACKAGES_IMPORT_LOCK:
        if _has_loaded_c_extension(module_name):
            logger.debug(
                "Skipping prefer for %s: C extension detected in submodules",
                module_name,
            )
            return False
        base_path = os.path.join(site_packages_path, *module_name.split("."))
        package_init = os.path.join(base_path, "__init__.py")
        module_file = f"{base_path}.py"

        module_location = None
        submodule_search_locations = None

        if os.path.isfile(package_init):
            module_location = package_init
            submodule_search_locations = [os.path.dirname(package_init)]
        elif os.path.isfile(module_file):
            module_location = module_file
        else:
            return False

        spec = importlib.util.spec_from_file_location(
            module_name,
            module_location,
            submodule_search_locations=submodule_search_locations,
        )
        if spec is None or spec.loader is None:
            return False

        # 已在 _has_loaded_c_extension 中扫描过——此处收集 matched_keys
        # 仅用于 pop 和异常恢复，不再重复检测 C 扩展
        matched_keys = [
            key
            for key in list(sys.modules.keys())
            if key == module_name or key.startswith(f"{module_name}.")
        ]
        original_modules = {key: sys.modules[key] for key in matched_keys}

        try:
            for key in matched_keys:
                sys.modules.pop(key, None)

            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)

            if "." in module_name:
                parent_name, child_name = module_name.rsplit(".", 1)
                parent_module = sys.modules.get(parent_name)
                if parent_module is not None:
                    setattr(parent_module, child_name, module)

            logger.info(
                "Loaded %s from plugin site-packages: %s",
                module_name,
                module_location,
            )
            return True
        except Exception:
            failed_keys = [
                key
                for key in list(sys.modules.keys())
                if key == module_name or key.startswith(f"{module_name}.")
            ]
            for key in failed_keys:
                sys.modules.pop(key, None)
            sys.modules.update(original_modules)
            raise


def _extract_conflicting_module_name(exc: Exception) -> str | None:
    if isinstance(exc, ModuleNotFoundError):
        missing_name = getattr(exc, "name", None)
        if missing_name:
            return missing_name.split(".", 1)[0]

    message = str(exc)
    from_match = re.search(r"from '([A-Za-z0-9_.]+)'", message)
    if from_match:
        return from_match.group(1).split(".", 1)[0]

    no_module_match = re.search(r"No module named '([A-Za-z0-9_.]+)'", message)
    if no_module_match:
        return no_module_match.group(1).split(".", 1)[0]

    return None


def _prefer_module_with_dependency_recovery(
    module_name: str,
    site_packages_path: str,
    max_attempts: int = 3,
) -> bool:
    recovered_dependencies: set[str] = set()

    for _ in range(max_attempts):
        try:
            return _prefer_module_from_site_packages(module_name, site_packages_path)
        except Exception as exc:
            dependency_name = _extract_conflicting_module_name(exc)
            if (
                not dependency_name
                or dependency_name == module_name
                or dependency_name in recovered_dependencies
            ):
                raise

            recovered_dependencies.add(dependency_name)
            recovered = _prefer_module_from_site_packages(
                dependency_name,
                site_packages_path,
            )
            if not recovered:
                raise
            logger.info(
                "Recovered dependency %s while preferring %s from plugin site-packages.",
                dependency_name,
                module_name,
            )

    return False


def _prefer_modules_from_site_packages(
    module_names: set[str],
    site_packages_path: str,
) -> dict[str, str]:
    pending_modules = sorted(module_names)
    unresolved_reasons: dict[str, str] = {}
    max_rounds = max(2, min(6, len(pending_modules) + 1))

    for _ in range(max_rounds):
        if not pending_modules:
            break

        next_round_pending: list[str] = []
        round_progress = False

        for module_name in pending_modules:
            try:
                loaded = _prefer_module_with_dependency_recovery(
                    module_name,
                    site_packages_path,
                )
            except Exception as exc:
                unresolved_reasons[module_name] = str(exc)
                next_round_pending.append(module_name)
                continue

            unresolved_reasons.pop(module_name, None)
            if loaded:
                round_progress = True
            else:
                logger.debug(
                    "Module %s not found in plugin site-packages: %s",
                    module_name,
                    site_packages_path,
                )

        if not next_round_pending:
            pending_modules = []
            break

        if not round_progress and len(next_round_pending) == len(pending_modules):
            pending_modules = next_round_pending
            break

        pending_modules = next_round_pending

    final_unresolved = {
        module_name: unresolved_reasons.get(module_name, "unknown import error")
        for module_name in pending_modules
    }
    for module_name, reason in final_unresolved.items():
        logger.warning(
            "Failed to prefer module %s from plugin site-packages: %s",
            module_name,
            reason,
        )

    return final_unresolved


def _ensure_plugin_dependencies_preferred(
    target_site_packages: str,
    requested_requirements: set[str],
) -> None:
    if not requested_requirements:
        return

    candidate_modules = _collect_candidate_modules(
        requested_requirements,
        target_site_packages,
    )
    if not candidate_modules:
        return

    locked_modules = get_desktop_core_lock_modules()
    if locked_modules:
        candidate_modules = candidate_modules.difference(locked_modules)
    if not candidate_modules:
        return

    _ensure_preferred_modules(candidate_modules, target_site_packages)


class PipInstaller:
    def __init__(
        self,
        pip_install_arg: str,
        pypi_index_url: str | None = None,
        core_dist_name: str | None = "AstrBot",
    ) -> None:
        self.pip_install_arg = pip_install_arg
        self.pypi_index_url = pypi_index_url
        self.core_dist_name = core_dist_name
        self._core_constraints = CoreConstraintsProvider(core_dist_name)
        self._install_lock = asyncio.Lock()

    def can_batch_preinstall(self) -> bool:
        """Return whether merged batch plugin pre-installation via ``uv`` is available.

        Returns:
            ``True`` when running outside frozen/desktop target modes with ``uv``
            available and no incompatible CLI flags or pip-only environment vars.
        """
        if is_frozen_runtime() or is_packaged_desktop_runtime():
            return False

        python_executable = _get_python_subprocess_executable()
        if not python_executable:
            return False

        if _has_uv_incompatible_pip_env():
            return False

        if self.pip_install_arg:
            try:
                pip_install_args = shlex.split(self.pip_install_arg)
            except ValueError:
                return False
            if _args_have_uv_incompatible_option(pip_install_args):
                return False

        return _find_uv_executable(python_executable) is not None

    @contextlib.asynccontextmanager
    async def install_import_guard(self) -> AsyncIterator[None]:
        """Serialize plugin imports with active package installation subprocesses.

        Yields:
            Control while holding the installer lock.
        """
        async with self._install_lock:
            yield

    def _build_pip_args(
        self,
        package_name: str | None,
        requirements_path: str | None,
        mirror: str | None,
    ) -> tuple[list[str], set[str]]:
        args: list[str] = []
        requested_requirements: set[str] = set()
        normalized_requirements_path = (
            requirements_path.strip() if requirements_path else ""
        )

        if package_name and normalized_requirements_path:
            raise ValueError(
                "package_name and requirements_path cannot be used together"
            )

        if package_name:
            parsed_package = parse_package_install_input(package_name)
            if parsed_package.specs:
                args = ["install", *parsed_package.specs]
                requested_requirements = set(parsed_package.requirement_names)
        elif normalized_requirements_path:
            args = ["install", "-r", normalized_requirements_path]
            requested_requirements = extract_requirement_names(
                normalized_requirements_path
            )

        if not args:
            return [], requested_requirements

        pip_install_args = (
            shlex.split(self.pip_install_arg) if self.pip_install_arg else []
        )

        if not _package_specs_override_index([*args[1:], *pip_install_args]):
            # Never bypass TLS verification for the configured index. Users of
            # self-signed/private-CA mirrors can opt in explicitly through
            # pip_install_arg (e.g. --cert /path/to/ca.pem or --trusted-host).
            index_url = (
                (mirror or "").strip()
                or (self.pypi_index_url or "").strip()
                or _resolve_env_index_url()
                or "https://pypi.org/simple"
            )
            args.extend(["-i", index_url])

        if pip_install_args:
            args.extend(pip_install_args)

        return args, requested_requirements

    async def install(
        self,
        package_name: str | None = None,
        requirements_path: str | None = None,
        mirror: str | None = None,
        allow_target_upgrade: bool = True,
        bypass_core_constraints: bool = False,
    ) -> None:
        """Install packages while protecting core dependency versions by default.

        Args:
            package_name: Package specifications to install.
            requirements_path: Requirements file to install instead of packages.
            mirror: Optional package index overriding the configured index.
            allow_target_upgrade: Whether desktop target packages may be upgraded.
            bypass_core_constraints: Skip automatically generated core and desktop
                dependency locks when updating AstrBot itself. Plugin installs
                should keep the default protection enabled.

        Raises:
            ValueError: Package input is invalid or both input forms are provided.
            DependencyConflictError: Pip cannot resolve the requested dependencies.
            PipInstallError: Pip fails without a classified dependency conflict.
        """
        args, requested_requirements = self._build_pip_args(
            package_name, requirements_path, mirror
        )
        if not args:
            logger.info(
                "The pip package manager skipped installation because no valid "
                "package name or requirements file was provided."
            )
            return

        target_site_packages = None
        if is_packaged_desktop_runtime():
            target_site_packages = get_astrbot_site_packages_path()
            os.makedirs(target_site_packages, exist_ok=True)
            _prepend_sys_path(target_site_packages)
            # `allow_target_upgrade` only matters for packaged desktop installs that
            # write into the shared `data/site-packages` target directory.
            args.extend(["--target", target_site_packages])
            if allow_target_upgrade:
                args.append("--upgrade")
                if not is_frozen_runtime():
                    args.extend(["--upgrade-strategy", "only-if-needed"])

        with (
            contextlib.nullcontext(None)
            if bypass_core_constraints
            else self._core_constraints.constraints_file()
        ) as constraints_file_path:
            constraint_specs: tuple[str, ...] = ()
            if constraints_file_path:
                args.extend(["-c", constraints_file_path])
                constraint_specs = self._core_constraints.get_constraints()

            logger.info(
                "Pip package manager argv: %s",
                ["pip", *_redact_pip_args_for_logging(args)],
            )
            await self._run_pip_with_classification(
                args,
                constraint_specs=constraint_specs,
            )

        if target_site_packages:
            _prepend_sys_path(target_site_packages)
            _ensure_plugin_dependencies_preferred(
                target_site_packages,
                requested_requirements,
            )
        importlib.invalidate_caches()

    def prefer_installed_dependencies(self, requirements_path: str) -> None:
        """优先使用已安装在插件 site-packages 中的依赖，不执行安装。"""
        if not is_packaged_desktop_runtime():
            return

        target_site_packages = get_astrbot_site_packages_path()
        if not os.path.isdir(target_site_packages):
            return

        requested_requirements = extract_requirement_names(requirements_path)
        if not requested_requirements:
            return

        _prepend_sys_path(target_site_packages)
        _ensure_plugin_dependencies_preferred(
            target_site_packages,
            requested_requirements,
        )
        importlib.invalidate_caches()

    async def _run_pip_subprocess(
        self,
        args: list[str],
        *,
        constraint_specs: Sequence[str] = (),
    ) -> int:
        """Run package installation in an isolated ``uv`` or ``pip`` subprocess.

        Args:
            args: Installer arguments starting with ``install``.
            constraint_specs: Internal core constraint specs used for conflict
                classification.

        Returns:
            Subprocess exit code.

        Raises:
            DependencyConflictError: If dependency resolution fails due to a
                package or core constraint conflict.
            PipInstallError: If no isolated subprocess runtime is available.
        """
        frozen_runtime = is_frozen_runtime()
        python_executable = (
            None if frozen_runtime else _get_python_subprocess_executable()
        )
        if not frozen_runtime and not python_executable:
            raise PipInstallError(
                "No standalone Python executable is available for subprocess installation.",
                code=1,
            )

        env = _build_subprocess_env()
        uv_executable = _find_uv_executable(python_executable)
        has_target_arg = any(
            arg in {"-t", "--target"}
            or arg.startswith("--target=")
            or (arg.startswith("-t") and arg != "-t")
            for arg in args[1:]
        )
        has_pip_only_env = _has_uv_incompatible_pip_env(env)
        has_uv_incompatible_opts = _args_have_uv_incompatible_option(args[1:])

        if frozen_runtime:
            if not args or args[0] != "install":
                raise PipInstallError(
                    "Isolated subprocess installation in a frozen runtime only supports install commands.",
                    code=1,
                )
            if not has_target_arg:
                raise PipInstallError(
                    "Isolated subprocess installation in a frozen runtime requires a --target directory.",
                    code=1,
                )
            if not uv_executable:
                raise PipInstallError(
                    "Cannot install packages in a frozen runtime without uv available on PATH.",
                    code=1,
                )
            if has_pip_only_env or has_uv_incompatible_opts:
                raise PipInstallError(
                    "Configured pip-only options require a standalone Python interpreter for subprocess installation.",
                    code=1,
                )

        if (
            uv_executable
            and args
            and args[0] == "install"
            and not has_uv_incompatible_opts
            and not has_pip_only_env
        ):
            uv_cmd = [uv_executable, "pip", "install"]
            if python_executable:
                uv_cmd.extend(["--python", python_executable])
            elif not any(
                arg in {"-p", "--python", "--python-version"}
                or arg.startswith(("--python=", "--python-version="))
                for arg in args[1:]
            ):
                uv_cmd.extend(
                    [
                        "--python-version",
                        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                    ]
                )
            if not any(
                arg in {"--compile-bytecode", "--no-compile-bytecode"}
                for arg in args[1:]
            ):
                uv_cmd.append("--compile-bytecode")

            uv_args: list[str] = []
            has_explicit_index = False
            stop_option_translation = False
            for arg in args[1:]:
                if stop_option_translation:
                    uv_args.append(arg)
                elif arg == "--":
                    stop_option_translation = True
                    uv_args.append(arg)
                elif arg in {"-i", "--index-url"}:
                    has_explicit_index = True
                    uv_args.append("--default-index")
                elif arg.startswith("--index-url="):
                    has_explicit_index = True
                    uv_args.append(f"--default-index={arg.split('=', 1)[1]}")
                elif arg.startswith("-i") and arg != "-i":
                    has_explicit_index = True
                    uv_args.append(f"--default-index={arg[2:]}")
                else:
                    if arg in {"--default-index", "--no-index"} or arg.startswith(
                        "--default-index="
                    ):
                        has_explicit_index = True
                    uv_args.append(arg)
            uv_cmd.extend(uv_args)

            uv_env = (
                {
                    key: value
                    for key, value in env.items()
                    if key.upper() not in {"UV_DEFAULT_INDEX", "UV_INDEX_URL"}
                }
                if has_explicit_index
                else env
            )

            logger.info(
                "Pip package manager subprocess argv: %s",
                _redact_pip_args_for_logging(uv_cmd),
            )
            try:
                result_code, output_lines = await _run_subprocess_streaming(
                    uv_cmd,
                    env=uv_env,
                )
            except OSError as exc:
                if python_executable is None:
                    raise PipInstallError(
                        f"Failed to launch uv subprocess ({uv_executable}): {exc}",
                        code=1,
                    ) from exc
                logger.warning(
                    "Failed to launch uv subprocess (%s); falling back to "
                    "python -m pip subprocess: %s",
                    uv_executable,
                    exc,
                )
            else:
                if result_code == 0:
                    return 0
                if _is_uv_unsupported_argument_failure(result_code, output_lines):
                    if python_executable is None:
                        raise PipInstallError(
                            "uv pip install rejected pip-specific arguments and no standalone Python interpreter is available.",
                            code=result_code,
                        )
                    logger.warning(
                        "uv pip install rejected pip-specific arguments; falling "
                        "back to python -m pip subprocess."
                    )
                else:
                    conflict = _classify_pip_failure(
                        output_lines,
                        constraint_specs=constraint_specs,
                    )
                    if conflict:
                        raise conflict
                    return result_code

        assert python_executable is not None
        pip_cmd = [python_executable, "-m", "pip", *args]
        logger.info(
            "Pip package manager subprocess argv: %s",
            _redact_pip_args_for_logging(pip_cmd),
        )
        result_code, output_lines = await _run_subprocess_streaming(pip_cmd, env=env)
        if result_code != 0:
            conflict = _classify_pip_failure(
                output_lines,
                constraint_specs=constraint_specs,
            )
            if conflict:
                raise conflict

        return result_code

    async def _run_pip_with_classification(
        self,
        args: list[str],
        *,
        constraint_specs: Sequence[str] = (),
    ) -> None:
        """Execute serialized subprocess installation with timeout and error handling.

        Args:
            args: Installer arguments starting with the subcommand name.
            constraint_specs: Internal core constraint specs used for conflict
                classification.

        Raises:
            DependencyConflictError: If package resolution fails due to a conflict.
            PipInstallError: If installation times out or exits with non-zero status.
        """
        async with self._install_lock:
            try:
                async with asyncio.timeout(_DEFAULT_INSTALL_TIMEOUT_SECONDS):
                    result_code = await self._run_pip_subprocess(
                        args,
                        constraint_specs=constraint_specs,
                    )
            except TimeoutError as exc:
                raise PipInstallError(
                    f"Installation timed out after {_DEFAULT_INSTALL_TIMEOUT_SECONDS} seconds",
                    code=124,
                    timed_out=True,
                ) from exc

        if result_code != 0:
            raise PipInstallError(
                f"Installation failed with error code {result_code}",
                code=result_code,
            )
