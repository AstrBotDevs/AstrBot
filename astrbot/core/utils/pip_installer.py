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
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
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
_MAX_PIP_LINE_BYTES = 128 * 1024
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
        if spec in {"-i", "--index-url"}:
            if index + 1 < len(package_specs):
                return True
            continue
        if spec.startswith("--index-url="):
            return True
        if spec.startswith("-i") and spec != "-i":
            return True
    return False


async def _run_subprocess_streaming(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Run a pip command in a subprocess and stream output to the logger.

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
    else:
        subprocess_kwargs["start_new_session"] = True

    process = await asyncio.create_subprocess_exec(*cmd, **subprocess_kwargs)
    output_lines: deque[str] = deque(maxlen=_MAX_PIP_OUTPUT_LINES)
    buffer = bytearray()
    pending_cr = False
    preferred_encoding = locale.getpreferredencoding(False)
    fallback_encodings: list[str] = []
    if preferred_encoding and preferred_encoding.lower() not in {"utf-8", "utf8"}:
        fallback_encodings.append(preferred_encoding)
    if sys.platform == "win32" and "gbk" not in {
        enc.lower() for enc in fallback_encodings
    }:
        fallback_encodings.append("gbk")

    try:
        assert process.stdout is not None
        while True:
            chunk = await process.stdout.read(4096)
            eof = not chunk
            if not eof:
                if pending_cr:
                    if chunk.startswith(b"\n"):
                        chunk = chunk[1:]
                    pending_cr = False
                buffer.extend(chunk)

            while True:
                nl_pos = buffer.find(b"\n")
                cr_pos = buffer.find(b"\r")
                is_trailing_flush = False
                if nl_pos == -1 and cr_pos == -1:
                    if len(buffer) >= _MAX_PIP_LINE_BYTES:
                        raw_line = bytes(buffer[:_MAX_PIP_LINE_BYTES])
                        del buffer[:_MAX_PIP_LINE_BYTES]
                    elif eof and buffer:
                        raw_line = bytes(buffer)
                        del buffer[:]
                        is_trailing_flush = True
                    else:
                        break
                elif cr_pos != -1 and (nl_pos == -1 or cr_pos < nl_pos):
                    raw_line = bytes(buffer[:cr_pos])
                    if cr_pos == len(buffer) - 1:
                        del buffer[:]
                        pending_cr = not eof
                    elif buffer[cr_pos + 1] == ord("\n"):
                        del buffer[: cr_pos + 2]
                    else:
                        del buffer[: cr_pos + 1]
                else:
                    raw_line = bytes(buffer[:nl_pos])
                    del buffer[: nl_pos + 1]

                cleaned = raw_line.rstrip(b"\r\n")
                line: str | None = None
                for encoding in ("utf-8", *fallback_encodings):
                    try:
                        line = cleaned.decode(encoding)
                        break
                    except UnicodeDecodeError:
                        continue
                if line is None:
                    line = cleaned.decode("utf-8", errors="replace")

                if is_trailing_flush and not line:
                    break
                logger.info(line)
                output_lines.append(line)

            if eof:
                break

        result_code = await process.wait()
    except BaseException:
        if process.returncode is None:
            if sys.platform == "win32":
                with contextlib.suppress(OSError):
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/F",
                        "/T",
                        "/PID",
                        str(process.pid),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    with contextlib.suppress(BaseException):
                        await asyncio.wait_for(killer.wait(), timeout=5)
                if process.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(process.wait(), timeout=3)
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except BaseException:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    with contextlib.suppress(BaseException):
                        await process.wait()
                else:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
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


def _classify_pip_failure(output_lines: list[str]) -> DependencyConflictError | None:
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

        combined_specs = [*args[1:], *pip_install_args]
        if not _package_specs_override_index(combined_specs):
            # Never bypass TLS verification for the configured index. Users of
            # self-signed/private-CA mirrors can opt in explicitly through
            # pip_install_arg (e.g. --cert /path/to/ca.pem or --trusted-host).
            env_index_url = (
                None
                if "--isolated" in combined_specs
                else next(
                    (
                        value.strip()
                        for key in _ENV_INDEX_URL_KEYS
                        if (value := os.environ.get(key)) and value.strip()
                    ),
                    None,
                )
            )
            index_url = (
                (mirror or "").strip()
                or (self.pypi_index_url or "").strip()
                or env_index_url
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

        async with self._install_lock:
            target_site_packages = None
            if is_packaged_desktop_runtime():
                target_site_packages = get_astrbot_site_packages_path()
                os.makedirs(target_site_packages, exist_ok=True)
                _prepend_sys_path(target_site_packages)
                # `allow_target_upgrade` only matters for packaged desktop installs that
                # write into the shared `data/site-packages` target directory.
                args.extend(["--target", target_site_packages])
                if allow_target_upgrade:
                    args.extend(
                        [
                            "--upgrade",
                            "--upgrade-strategy",
                            "only-if-needed",
                        ]
                    )

            with (
                contextlib.nullcontext(None)
                if bypass_core_constraints
                else self._core_constraints.constraints_file()
            ) as constraints_file_path:
                if constraints_file_path:
                    args.extend(["-c", constraints_file_path])

                logger.info(
                    "Pip package manager argv: %s",
                    ["pip", *_redact_pip_args_for_logging(args)],
                )
                await self._run_pip_with_classification(args, _hold_lock=False)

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

    async def _run_pip_subprocess(self, args: list[str]) -> int:
        """Run ``pip`` in an isolated Python subprocess and classify conflicts.

        Symlinks on ``sys.executable`` are preserved so virtual environment
        interpreters keep their venv context instead of resolving to the base
        interpreter.

        Args:
            args: Subcommand and arguments passed to ``python -m pip``.

        Returns:
            Subprocess exit code.

        Raises:
            DependencyConflictError: If pip fails due to a dependency or core
                constraint conflict.
            PipInstallError: If no standalone Python executable is available.
        """
        if is_frozen_runtime() or not sys.executable:
            raise PipInstallError(
                "No standalone Python executable is available for subprocess installation.",
                code=1,
            )

        python_executable = sys.executable
        if sys.platform == "win32" and python_executable.startswith(
            (*_WINDOWS_UNC_PATH_PREFIXES, *_WINDOWS_EXTENDED_PATH_PREFIXES)
        ):
            python_executable = _normalize_windows_native_build_path(python_executable)

        env = dict(os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("NO_COLOR", "1")
        env_updates = _build_packaged_windows_runtime_build_env(base_env=env)
        if env_updates:
            updated_upper = {key.upper() for key in env_updates}
            for existing_key in [key for key in env if key.upper() in updated_upper]:
                env.pop(existing_key, None)
            env.update(env_updates)

        pip_cmd = [python_executable, "-m", "pip", *args]
        logger.info(
            "Pip package manager subprocess argv: %s",
            _redact_pip_args_for_logging(pip_cmd),
        )
        result_code, output_lines = await _run_subprocess_streaming(pip_cmd, env=env)
        if result_code != 0:
            conflict = _classify_pip_failure(output_lines)
            if conflict:
                raise conflict

        return result_code

    async def _run_pip_with_classification(
        self,
        args: list[str],
        *,
        _hold_lock: bool = True,
    ) -> None:
        """Execute serialized pip subprocess installation with timeout handling.

        Args:
            args: Subcommand and arguments passed to ``python -m pip``.
            _hold_lock: Whether to acquire ``self._install_lock`` around the
                subprocess call. ``install()`` holds the lock across the full
                install and post-install reload sequence and passes ``False``.

        Raises:
            DependencyConflictError: If pip fails due to a dependency conflict.
            PipInstallError: If installation times out or exits with non-zero status.
        """
        async with contextlib.AsyncExitStack() as stack:
            if _hold_lock:
                await stack.enter_async_context(self._install_lock)
            try:
                async with asyncio.timeout(_DEFAULT_INSTALL_TIMEOUT_SECONDS):
                    result_code = await self._run_pip_subprocess(args)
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
