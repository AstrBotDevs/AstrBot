"""插件的重载、启停、安装、卸载等操作。"""

import asyncio
import contextlib
import contextvars
import inspect
import json
import keyword
import logging
import os
import shutil
import stat
import tempfile
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from astrbot.core import logger
from astrbot.core.agent.handoff import FunctionTool
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.config.default import VERSION
from astrbot.core.provider.register import llm_tools
from astrbot.core.resource_settings import (
    SETTINGS_SCOPE,
    global_settings,
    legacy_setting,
    tool_ref,
    write_legacy_setting,
)
from astrbot.core.storage import db_helper, sp
from astrbot.core.utils import requirements_utils
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_path,
    get_astrbot_plugin_path,
    get_astrbot_system_tmp_path,
    get_astrbot_temp_path,
)
from astrbot.core.utils.io import remove_dir
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.pip_installer import DependencyConflictError, PipInstaller
from astrbot.core.utils.plugin_scope import (
    PluginInvocation,
    plugin_failure,
    plugin_scope,
)
from astrbot.core.utils.requirements_utils import (
    MissingRequirementsPlan,
    plan_missing_requirements_install,
)

from .command_management import apply_command_configs, sync_command_configs
from .context import Context
from .error_messages import format_plugin_error
from .filter.permission import COMMAND_PERMISSION_TYPES
from .plugin_data import delete_plugin_data
from .plugin_installation import (
    PendingPluginInstall,
    PluginInstallError,
    package_digest,
    restore_sdk_config,
    review_plugin_install,
)
from .runtime.base import (
    PluginLoadCandidate,
    PluginRuntime,
    PluginViews,
    is_plugin_llm_tool,
    iter_concrete_llm_tools,
)
from .runtime.in_process import InProcessPluginRuntime
from .runtime.status import PluginActivity
from .sdk_plugin_metadata import (
    _BRIDGE_MODULE_PREFIX,
    is_sdk_manifest,
    is_sdk_plugin_dir,
    read_plugin_manifest,
)
from .service_contract import discover_service_names
from .star import (
    PluginContributor,
    PluginFunding,
    PluginRuntimeKind,
    StarMetadata,
    star_map,
    star_registry,
)
from .star_handler import EventType, star_handlers_registry
from .updater import PLUGIN_METADATA_FILENAMES, _PluginUpdater

if TYPE_CHECKING:
    from .sdk_bridge.pool import RunnerPlan, RunnerPool

try:
    from watchfiles import PythonFilter, awatch
except ImportError:
    if os.getenv("ASTRBOT_RELOAD", "0") == "1":
        logger.warning(
            "watchfiles is not installed, so plugin hot reloading is unavailable."
        )


class PluginVersionUnsupportedError(Exception):
    """Raised when plugin astrbot_version is not supported by current AstrBot."""


class PluginDependencyError(ValueError):
    """Raised when a declared plugin dependency cannot be satisfied."""


class _PluginDiscoveryFailure(dict):
    """Mark scan failures without adding fields to the dashboard response."""


class PluginDependencyInstallError(Exception):
    """Raised when plugin dependency installation fails."""

    def __init__(
        self,
        *,
        plugin_label: str,
        requirements_path: str,
        error: Exception,
    ) -> None:
        message = f"Failed to install dependencies for plugin {plugin_label}: {error!s}"
        super().__init__(message)
        self.plugin_label = plugin_label
        self.requirements_path = requirements_path
        self.error = error


class ImportDependencyRecoveryMode(Enum):
    DISABLED = auto()
    PRELOAD_AND_RECOVER = auto()
    RECOVER_ON_FAILURE = auto()
    REINSTALL_ON_FAILURE = auto()


@dataclass(frozen=True)
class ImportDependencyRecoveryState:
    mode: ImportDependencyRecoveryMode
    install_plan: MissingRequirementsPlan | None = None


PLUGIN_TOOL_STATE_MIGRATION_KEY = "inactivated_llm_tools_plugin_state_migrated_v1"
DISABLED_PLUGIN_OWNERS = "inactivated_plugin_owners"

_DEFAULT_PLAN_MISSING_REQUIREMENTS_INSTALL = plan_missing_requirements_install


class _InstalledDistributionSnapshotCache:
    """Per-pass snapshot cache of installed distributions keyed by search paths."""

    def __init__(self) -> None:
        self._paths_key: tuple[str, ...] | None = None
        self._versions: dict[str, str] | None = None
        self._snapshot_generation: int | None = None
        self._lock = asyncio.Lock()

    def peek(self, paths: Sequence[str]) -> dict[str, str] | None:
        if (
            self._versions is not None
            and self._paths_key == tuple(paths)
            and self._snapshot_generation
            == requirements_utils.get_distribution_snapshot_generation()
        ):
            return self._versions
        return None

    async def get(self) -> dict[str, str] | None:
        paths = requirements_utils.get_requirement_check_paths()
        cached = self.peek(paths)
        if cached is not None:
            return cached

        async with self._lock:
            while True:
                paths = requirements_utils.get_requirement_check_paths()
                cached = self.peek(paths)
                if cached is not None:
                    return cached
                generation = requirements_utils.get_distribution_snapshot_generation()
                versions = await asyncio.to_thread(
                    requirements_utils.collect_installed_distribution_versions,
                    paths,
                )
                if (
                    requirements_utils.get_distribution_snapshot_generation()
                    != generation
                ):
                    continue
                if versions is None:
                    self.clear()
                    return None
                self._paths_key = tuple(paths)
                self._versions = versions
                self._snapshot_generation = generation
                return versions

    def clear(self) -> None:
        self._paths_key = None
        self._versions = None
        self._snapshot_generation = None

    def invalidate(self) -> None:
        requirements_utils.invalidate_distribution_snapshots()
        self.clear()


_ACTIVE_DIST_SNAPSHOT_CACHE: contextvars.ContextVar[
    _InstalledDistributionSnapshotCache | None
] = contextvars.ContextVar("_active_dist_snapshot_cache", default=None)


@contextlib.contextmanager
def _use_dist_snapshot_cache(
    cache: _InstalledDistributionSnapshotCache | None,
) -> Iterator[None]:
    token = _ACTIVE_DIST_SNAPSHOT_CACHE.set(cache)
    try:
        yield
    finally:
        _ACTIVE_DIST_SNAPSHOT_CACHE.reset(token)


def _supports_installed_versions_arg(func: Callable[..., Any]) -> bool:
    if func is _DEFAULT_PLAN_MISSING_REQUIREMENTS_INSTALL:
        return True
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return "installed_versions" in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


async def _plan_missing_requirements_install_async(
    requirements_path: str,
    *,
    dist_cache: _InstalledDistributionSnapshotCache | None = None,
) -> MissingRequirementsPlan | None:
    if not _supports_installed_versions_arg(plan_missing_requirements_install):
        return plan_missing_requirements_install(requirements_path)

    if dist_cache is None:
        return await asyncio.to_thread(
            plan_missing_requirements_install, requirements_path
        )

    if plan_missing_requirements_install is _DEFAULT_PLAN_MISSING_REQUIREMENTS_INSTALL:
        can_precheck, requirement_lines = (
            requirements_utils._load_requirement_lines_for_precheck(requirements_path)
        )
        if not can_precheck or requirement_lines is None:
            return None
        if not any(requirements_utils.iter_requirements(lines=requirement_lines)):
            analysis = requirements_utils.MissingRequirementsAnalysis(
                missing_names=frozenset()
            )
            return requirements_utils._build_missing_requirements_plan(
                requirements_path,
                requirement_lines,
                analysis,
            )
        installed_versions = await dist_cache.get()
        if installed_versions is None:
            return None
        analysis = requirements_utils.classify_missing_requirements_from_lines(
            requirement_lines,
            installed_versions=installed_versions,
        )
        if analysis is None:
            return None
        return requirements_utils._build_missing_requirements_plan(
            requirements_path,
            requirement_lines,
            analysis,
        )

    installed_versions = await dist_cache.get()
    if installed_versions is None:
        return None
    return plan_missing_requirements_install(
        requirements_path,
        installed_versions=installed_versions,
    )


@contextlib.contextmanager
def _temporary_filtered_requirements_file(
    *,
    install_lines: tuple[str, ...],
):
    filtered_requirements_path: str | None = None
    temp_dir = get_astrbot_temp_path()

    try:
        os.makedirs(temp_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix="_plugin_requirements.txt",
            delete=False,
            dir=temp_dir,
            encoding="utf-8",
        ) as filtered_requirements_file:
            filtered_requirements_file.write("\n".join(install_lines) + "\n")
            filtered_requirements_path = filtered_requirements_file.name

        yield filtered_requirements_path
    finally:
        if filtered_requirements_path and os.path.exists(filtered_requirements_path):
            try:
                os.remove(filtered_requirements_path)
            except OSError as exc:
                logger.warning(
                    "Failed to remove the temporary plugin requirements file: %s "
                    "(path: %s)",
                    exc,
                    filtered_requirements_path,
                )


async def _install_requirements_with_precheck(
    pip_installer: PipInstaller,
    *,
    plugin_label: str,
    requirements_path: str,
    dist_cache: _InstalledDistributionSnapshotCache | None = None,
) -> None:
    active_cache = (
        dist_cache if dist_cache is not None else _ACTIVE_DIST_SNAPSHOT_CACHE.get()
    )
    install_plan = await _plan_missing_requirements_install_async(
        requirements_path,
        dist_cache=active_cache,
    )

    if install_plan is not None and not install_plan.missing_names:
        logger.info(
            f"Dependencies for plugin {plugin_label} are already satisfied; "
            "skipping installation."
        )
        return

    try:
        if install_plan is None:
            logger.info(
                f"Installing dependencies for plugin {plugin_label}; the missing-"
                "dependency precheck could not safely reduce the requirements, so "
                "the complete requirements file will be installed: "
                f"{requirements_path}"
            )
            await pip_installer.install(requirements_path=requirements_path)
            return

        if not install_plan.install_lines:
            fallback_reason = install_plan.fallback_reason or "unknown reason"
            logger.info(
                "Plugin %s has missing dependencies, but its requirements could not "
                "be safely reduced; installing the complete requirements file: %s (%s)",
                plugin_label,
                requirements_path,
                fallback_reason,
            )
            await pip_installer.install(
                requirements_path=requirements_path,
                allow_target_upgrade=bool(install_plan.version_mismatch_names),
            )
            return

        logger.info(
            f"Plugin {plugin_label} has missing dependencies; installing them from "
            "requirements.txt: "
            f"{requirements_path} -> {sorted(install_plan.missing_names)}"
        )

        with _temporary_filtered_requirements_file(
            install_lines=install_plan.install_lines,
        ) as filtered_requirements_path:
            await pip_installer.install(
                requirements_path=filtered_requirements_path,
                allow_target_upgrade=bool(install_plan.version_mismatch_names),
            )
    finally:
        if active_cache is not None:
            active_cache.invalidate()
        else:
            requirements_utils.invalidate_distribution_snapshots()


class PluginManager:
    def __init__(
        self, context: Context, config: AstrBotConfig, pip_installer: PipInstaller
    ) -> None:
        from .star_tools import StarTools

        self._updater = _PluginUpdater()

        self.context = context
        self.context._star_manager = self  # type: ignore
        StarTools.initialize(context)

        self.config = config
        self.pip_installer = pip_installer
        self.plugin_store_path = get_astrbot_plugin_path()
        """存储插件的路径。即 data/plugins"""
        self.plugin_config_path = get_astrbot_config_path()
        """存储插件配置的路径。data/config"""
        self.reserved_plugin_path = os.path.join(
            get_astrbot_path(), "astrbot", "builtin_stars"
        )
        """保留插件的路径。在 astrbot/builtin_stars 目录下"""
        self.conf_schema_fname = "config.schema.json"
        self.logo_fname = "logo.png"
        self._pm_lock = asyncio.Lock()
        """StarManager操作互斥锁"""

        self.failed_plugin_dict = {}
        """加载失败插件的信息，用于后续可能的热重载"""

        # Module paths identify installations, even when plugin IDs collide.
        self._runtimes: dict[str, PluginRuntime] = {}
        self._runner_pool: RunnerPool | None = None
        self._pending_starts: dict[str, asyncio.Task[bool]] = {}
        # Set before Core snapshots the OnAstrBotLoaded handlers.
        self.core_started = False

        self.failed_plugin_info = ""
        if os.getenv("ASTRBOT_RELOAD", "0") == "1":
            asyncio.create_task(self._watch_plugins_changes())

    async def _watch_plugins_changes(self) -> None:
        """监视插件文件变化"""
        try:
            async for changes in awatch(
                self.plugin_store_path,
                self.reserved_plugin_path,
                watch_filter=PythonFilter(),
                recursive=True,
            ):
                # 处理文件变化
                await self._handle_file_changes(changes)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Plugin hot-reload watcher failed: {e!s}")
            logger.error(traceback.format_exc())

    async def _handle_file_changes(self, changes) -> None:
        """处理文件变化"""
        logger.info(f"Detected file changes: {changes}")
        plugins_to_check = []

        for star in star_registry:
            if not star.activated:
                continue
            if star.root_dir_name is None:
                continue
            if star.reserved:
                plugin_dir_path = os.path.join(
                    self.reserved_plugin_path,
                    star.root_dir_name,
                )
            else:
                plugin_dir_path = os.path.join(
                    self.plugin_store_path,
                    star.root_dir_name,
                )
            plugins_to_check.append((plugin_dir_path, star.name))
        reloaded_plugins = set()
        for change in changes:
            _, file_path = change
            for plugin_dir_path, plugin_name in plugins_to_check:
                if (
                    os.path.commonpath([plugin_dir_path])
                    == os.path.commonpath([plugin_dir_path, file_path])
                    and plugin_name not in reloaded_plugins
                ):
                    logger.info(
                        f"Detected file changes for plugin {plugin_name}; reloading."
                    )
                    await self.reload(plugin_name)
                    reloaded_plugins.add(plugin_name)
                    break

    def _remove_external_slot(self, name: str, plugin_id: str | None) -> None:
        """Unregister only the remote installation selected for removal.

        Args:
            name: Installation name in the external Runner configuration.
            plugin_id: Expected identity from discovery.

        Raises:
            ValueError: The configuration is invalid or the slot has changed.
        """
        path = Path(self.plugin_config_path) / "sdk_bridge_external.json"
        if not path.exists():
            return
        config = json.loads(path.read_text(encoding="utf-8"))
        slots = config.get("plugins", [])
        matches = [slot for slot in slots if slot["name"] == name]
        if not matches:
            return
        if (
            len(matches) != 1
            or not plugin_id
            or matches[0]["plugin_id"].lower() != plugin_id
        ):
            raise ValueError(f"External plugin slot changed: {name}")
        slots.remove(matches[0])
        # The file also holds tokens for unrelated slots. Replace it atomically.
        stream = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        )
        temporary = Path(stream.name)
        try:
            with stream:
                json.dump(config, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _get_plugin_modules(
        self,
        module_path: str | None = None,
        dir_name: str | None = None,
        specified_reserved: bool | None = None,
    ) -> tuple[
        list[PluginLoadCandidate], dict[bool, str], list[_PluginDiscoveryFailure]
    ]:
        """Discover local installations without reading unrelated manifests.

        Args:
            module_path: Requested import path or SDK bridge slot.
            dir_name: Requested installation directory name.
            specified_reserved: Limit a retry to the original plugin root.

        Returns:
            Load candidates, root scan errors by reserved flag and entry failures.
        """
        plugins = []
        scan_errors = {}
        failures = []
        for root, reserved in (
            (Path(self.plugin_store_path), False),
            (Path(self.reserved_plugin_path), True),
        ):
            if specified_reserved is not None and reserved != specified_reserved:
                continue
            try:
                directories = list(root.iterdir())
            except FileNotFoundError:
                continue
            except OSError as exc:
                message = f"Cannot scan plugin root {root}: {type(exc).__name__}: {exc}"
                logger.error(message)
                scan_errors[reserved] = message
                continue
            namespace = "astrbot.builtin_stars" if reserved else "data.plugins"
            for directory in directories:
                name = directory.name
                if dir_name and dir_name != name:
                    continue
                if name.startswith(
                    (".plugin-install-", ".plugin-upload-", ".plugin-backup-")
                ):
                    continue
                native = f"{namespace}.{name}"
                sdk = f"{_BRIDGE_MODULE_PREFIX}.{name}"
                if module_path and module_path not in (
                    f"{native}.main",
                    f"{native}.{name}",
                    sdk,
                ):
                    continue
                checking = directory
                error = None
                try:
                    if not stat.S_ISDIR(directory.stat().st_mode):
                        continue
                    checking = None
                    try:
                        raw = read_plugin_manifest(directory)
                    except yaml.YAMLError as exc:
                        raw = None
                        error = exc
                    if is_sdk_manifest(raw):
                        if reserved:
                            continue
                        entry = ""
                        path = sdk
                        kind = PluginRuntimeKind.SDK
                    else:
                        for entry in ("main", name):
                            checking = directory / f"{entry}.py"
                            try:
                                if stat.S_ISREG(checking.stat().st_mode):
                                    break
                            except FileNotFoundError:
                                continue
                        else:
                            logger.info(
                                "Plugin %s has neither main.py nor %s.py; skipping it.",
                                name,
                                name,
                            )
                            continue
                        path = f"{native}.{entry}"
                        kind = PluginRuntimeKind.IN_PROCESS
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    if checking == directory:
                        # An unidentifiable file must not become an uninstallable plugin.
                        logger.warning(
                            "Cannot inspect plugin directory candidate %s: %r",
                            directory,
                            exc,
                        )
                        record = self.failed_plugin_dict.get(name)
                        if (
                            not isinstance(record, dict)
                            or bool(record.get("reserved", False)) != reserved
                            or (
                                not isinstance(record, _PluginDiscoveryFailure)
                                and dir_name != name
                            )
                        ):
                            continue
                    message = f"Plugin discovery failed while checking {checking or directory}: {type(exc).__name__}: {exc}"
                    logger.error(message)
                    failures.append(
                        _PluginDiscoveryFailure(
                            name=name,
                            reserved=reserved,
                            error=message,
                            traceback="".join(traceback.format_exception(exc)),
                        )
                    )
                    continue
                plugins.append(
                    PluginLoadCandidate(
                        entry,
                        path,
                        name,
                        directory,
                        reserved,
                        runtime_kind=kind,
                        raw_manifest=raw,
                        error=error,
                    )
                )
        return plugins, scan_errors, failures

    def _external_modules(self, installations: set[str]) -> list[PluginLoadCandidate]:
        """Read external slots once and reject conflicting installation names.

        Args:
            installations: Local installation names already in use.

        Returns:
            External candidates for the same dependency plan as local plugins.

        Raises:
            ValueError: A slot has an invalid or conflicting name.
        """
        path = Path(self.plugin_config_path) / "sdk_bridge_external.json"
        if not path.is_file():
            return []
        config = json.loads(path.read_text(encoding="utf-8"))
        modules = []
        # A targeted remote reload has no local discovery snapshot. Check only
        # directories matching configured slots, including reserved plugins.
        check_directories = not installations
        for spec in config.get("plugins", []):
            name = spec["name"]
            if (
                not isinstance(name, str)
                or not name
                or name in {".", ".."}
                or "/" in name
                or "\\" in name
                or name in installations
                or (
                    check_directories
                    and any(
                        (Path(root) / name).is_dir()
                        for root in (self.plugin_store_path, self.reserved_plugin_path)
                    )
                    and any(self._get_plugin_modules(dir_name=name))
                )
            ):
                raise ValueError(f"Invalid or duplicate external plugin: {name!r}")
            installations.add(name)
            modules.append(
                PluginLoadCandidate(
                    "",
                    f"{_BRIDGE_MODULE_PREFIX}.{name}",
                    name,
                    Path(self.plugin_store_path) / name,
                    False,
                    runtime_kind=PluginRuntimeKind.SDK,
                    external=spec,
                    listen=config.get("listen") or "127.0.0.1:6195",
                )
            )
        return modules

    def _plan_plugin_loads(
        self,
        modules: list[PluginLoadCandidate],
        module_path: str | None,
        dir_name: str | None,
        is_disabled: Callable[[PluginLoadCandidate, StarMetadata], bool],
    ) -> list[PluginLoadCandidate]:
        """Read manifests before importing plugins and order their initialization.

        Args:
            modules: Discovered plugin entry points.
            module_path: Restrict loading to this module path, if provided.
            dir_name: Restrict loading to this installation directory, if provided.
            is_disabled: Current plugin activation check.

        Returns:
            Ordered load candidates, followed by candidates blocked by cycles.
        """
        candidates: dict[str, PluginLoadCandidate] = {}
        by_id: dict[str, list[str]] = {}
        order = TopologicalSorter[str]()
        for candidate in modules:
            path = candidate.module_path
            if (module_path and module_path != path) or (
                dir_name and dir_name != candidate.root_dir_name
            ):
                continue
            candidates[path] = candidate
            order.add(path)
            raw = candidate.raw_manifest
            if raw is None and candidate.external is None:
                continue
            try:
                candidate.manifest = self._load_plugin_metadata(
                    plugin_path=str(candidate.directory),
                    external=candidate.external,
                    declaration=raw,
                )
            except Exception as exc:
                candidate.error = exc
            manifest = candidate.manifest
            if manifest is None:
                continue
            manifest.activated = not is_disabled(candidate, manifest)
            if not manifest.activated:
                continue
            by_id.setdefault(manifest.plugin_id, []).append(path)
            if candidate.runtime_kind is PluginRuntimeKind.SDK and raw is not None:
                try:
                    from astrbot_plugin.runtime.metadata import parse_metadata

                    candidate.declaration = parse_metadata(raw)
                except Exception as exc:
                    candidate.error = exc

        for paths in by_id.values():
            for path in paths:
                manifest = candidates[path].manifest
                if manifest is not None:
                    for dependency in manifest.dependencies:
                        order.add(path, *by_id.get(dependency, ()))

        try:
            order.prepare()
        except CycleError:
            # Nodes independent of a cycle can still be initialized.
            pass

        ordered = []
        while ready := order.get_ready():
            ordered.extend(candidates.pop(path) for path in ready)
            order.done(*ready)
        blocked_ids = ", ".join(
            candidate.manifest.plugin_id
            for candidate in candidates.values()
            if candidate.manifest
        )
        for candidate in candidates.values():
            candidate.error = PluginDependencyError(
                f"Plugin blocked by a dependency cycle among: {blocked_ids}"
            )
            ordered.append(candidate)
        return ordered

    @staticmethod
    def _check_plugin_dependencies(plugin: StarMetadata) -> None:
        """Require initialized providers at the declared versions.

        Args:
            plugin: Metadata of the plugin about to be initialized.

        Raises:
            PluginDependencyError: If a required provider is unavailable or incompatible.
        """
        if not plugin.dependencies:
            return
        loaded: dict[str, list[StarMetadata]] = {}
        for star in star_registry:
            if star.initialized:
                loaded.setdefault(star.plugin_id, []).append(star)

        # A targeted reload can introduce a cycle through an already initialized plugin.
        pending = [plugin]
        visited = {plugin.plugin_id}
        while pending:
            consumer = pending.pop()
            for dependency, specifier in consumer.dependencies.items():
                if dependency == plugin.plugin_id:
                    raise PluginDependencyError(
                        f"Dependency cycle involving {consumer.plugin_id!r} and {plugin.plugin_id!r}."
                    )
                providers = loaded.get(dependency, [])
                if len(providers) != 1:
                    detail = (
                        "has multiple active installations"
                        if providers
                        else "is not loaded"
                    )
                    raise PluginDependencyError(
                        f"Plugin {consumer.plugin_id!r} requires {dependency!r} ({specifier}), which {detail}."
                    )
                provider = providers[0]
                version = provider.version or ""
                try:
                    compatible = Version(version) in specifier
                except InvalidVersion:
                    compatible = False
                if not compatible:
                    raise PluginDependencyError(
                        f"Plugin {consumer.plugin_id!r} requires {dependency!r} ({specifier}), but {version!r} is loaded."
                    )
                if dependency not in visited:
                    visited.add(dependency)
                    pending.append(provider)

    @staticmethod
    def _check_plugin_dependents(
        provider: StarMetadata, replacement: StarMetadata | None = None
    ) -> None:
        """Protect active plugins from removal or incompatible provider replacement.

        Args:
            provider: Currently installed provider.
            replacement: Metadata of the prospective replacement, if applicable.

        Raises:
            PluginDependencyError: If an active dependent would lose its provider.
        """
        dependents = [
            (plugin, requirement)
            for plugin in star_registry
            if plugin.initialized
            and plugin is not provider
            and (requirement := plugin.dependencies.get(provider.plugin_id)) is not None
        ]
        if not dependents:
            return

        version = None
        if replacement is not None and replacement.plugin_id == provider.plugin_id:
            try:
                version = Version(replacement.version or "")
            except InvalidVersion:
                pass

        for plugin, requirement in dependents:
            if version is None or version not in requirement:
                raise PluginDependencyError(
                    f"Plugin {plugin.plugin_id!r} requires {provider.plugin_id!r} ({requirement}). "
                    f"Disable {plugin.plugin_id!r} before removing or replacing its provider with an incompatible version."
                )

    async def _check_plugin_dept_update(
        self, target_plugin: str | None = None
    ) -> bool | None:
        """检查插件的依赖
        如果 target_plugin 为 None，则检查所有插件的依赖
        """
        plugin_dir = self.plugin_store_path
        if not os.path.exists(plugin_dir):
            return False
        to_update = []
        if target_plugin:
            to_update.append(target_plugin)
        else:
            for p in self.context.get_all_stars():
                to_update.append(p.root_dir_name)
        batch_cache = (
            _InstalledDistributionSnapshotCache()
            if len(to_update) > 1 and _ACTIVE_DIST_SNAPSHOT_CACHE.get() is None
            else None
        )
        with (
            _use_dist_snapshot_cache(batch_cache)
            if batch_cache is not None
            else contextlib.nullcontext()
        ):
            try:
                for p in to_update:
                    plugin_path = os.path.join(plugin_dir, p)
                    await self._ensure_plugin_requirements(plugin_path, p)
            finally:
                if batch_cache is not None:
                    batch_cache.clear()
        return True

    async def _ensure_plugin_requirements(
        self,
        plugin_dir_path: str,
        plugin_label: str,
    ) -> None:
        # Isolated plugins install requirements in their own environment.
        if is_sdk_plugin_dir(plugin_dir_path):
            return
        requirements_path = os.path.join(plugin_dir_path, "requirements.txt")
        if not os.path.exists(requirements_path):
            return

        try:
            await _install_requirements_with_precheck(
                self.pip_installer,
                plugin_label=plugin_label,
                requirements_path=requirements_path,
            )
        except asyncio.CancelledError:
            raise
        except DependencyConflictError as e:
            logger.error(f"Dependency conflict in plugin {plugin_label}: {e!s}")
            raise
        except Exception as e:
            dependency_error = PluginDependencyInstallError(
                plugin_label=plugin_label,
                requirements_path=requirements_path,
                error=e,
            )
            logger.exception(str(dependency_error))
            raise dependency_error from e

    @staticmethod
    def _build_import_dependency_recovery_state(
        install_plan: MissingRequirementsPlan | None,
    ) -> ImportDependencyRecoveryState:
        if install_plan is None:
            return ImportDependencyRecoveryState(
                ImportDependencyRecoveryMode.RECOVER_ON_FAILURE
            )
        if install_plan.version_mismatch_names:
            return ImportDependencyRecoveryState(
                ImportDependencyRecoveryMode.REINSTALL_ON_FAILURE,
                install_plan=install_plan,
            )

        return ImportDependencyRecoveryState(
            ImportDependencyRecoveryMode.PRELOAD_AND_RECOVER,
            install_plan=install_plan,
        )

    @classmethod
    def _resolve_import_dependency_recovery_state(
        cls,
        requirements_path: str,
        *,
        reserved: bool,
        installed_versions: Mapping[str, str] | None = None,
    ) -> ImportDependencyRecoveryState:
        if reserved or not os.path.exists(requirements_path):
            return ImportDependencyRecoveryState(ImportDependencyRecoveryMode.DISABLED)

        if installed_versions is None or not _supports_installed_versions_arg(
            plan_missing_requirements_install
        ):
            install_plan = plan_missing_requirements_install(requirements_path)
        else:
            install_plan = plan_missing_requirements_install(
                requirements_path,
                installed_versions=installed_versions,
            )
        return cls._build_import_dependency_recovery_state(install_plan)

    @classmethod
    async def _resolve_import_dependency_recovery_state_async(
        cls,
        requirements_path: str,
        *,
        reserved: bool,
        dist_cache: _InstalledDistributionSnapshotCache | None = None,
    ) -> ImportDependencyRecoveryState:
        if reserved or not os.path.exists(requirements_path):
            return ImportDependencyRecoveryState(ImportDependencyRecoveryMode.DISABLED)

        install_plan = await _plan_missing_requirements_install_async(
            requirements_path,
            dist_cache=dist_cache,
        )
        return cls._build_import_dependency_recovery_state(install_plan)

    def _try_import_from_installed_dependencies(
        self,
        path: str,
        module_str: str,
        root_dir_name: str,
        requirements_path: str,
        import_exc: Exception,
    ) -> ModuleType | None:
        try:
            logger.info(
                f"Plugin {root_dir_name} failed to import; attempting recovery "
                f"from installed dependencies: {import_exc!s}"
            )
            self.pip_installer.prefer_installed_dependencies(
                requirements_path=requirements_path
            )
            module = __import__(path, fromlist=[module_str])
            logger.info(
                f"Plugin {root_dir_name} recovered its dependencies from "
                "site-packages; skipping reinstallation."
            )
            return module
        except (ImportError, ModuleNotFoundError) as recover_exc:
            logger.info(
                f"Plugin {root_dir_name} could not recover from installed "
                f"dependencies; reinstalling them: {recover_exc!s}"
            )
            return None

    async def _import_plugin_with_dependency_recovery(
        self,
        path: str,
        module_str: str,
        root_dir_name: str,
        requirements_path: str,
        *,
        reserved: bool = False,
    ) -> ModuleType:
        dist_cache = _ACTIVE_DIST_SNAPSHOT_CACHE.get()
        with _use_dist_snapshot_cache(None):
            recovery_state = await self._resolve_import_dependency_recovery_state_async(
                requirements_path,
                reserved=reserved,
                dist_cache=dist_cache,
            )

            if recovery_state.mode is ImportDependencyRecoveryMode.PRELOAD_AND_RECOVER:
                try:
                    async with self.pip_installer.install_import_guard():
                        self.pip_installer.prefer_installed_dependencies(
                            requirements_path=requirements_path
                        )
                except Exception as preload_exc:
                    logger.info(
                        f"Plugin {root_dir_name} could not preload installed "
                        f"dependencies; continuing with a normal import: {preload_exc!s}"
                    )

            try:
                async with self.pip_installer.install_import_guard():
                    module = __import__(path, fromlist=[module_str])
                if (
                    recovery_state.install_plan is not None
                    and recovery_state.install_plan.missing_names
                ):
                    logger.error(
                        "Plugin %s loaded, but some dependencies declared in %s are "
                        "missing or mismatched (%s) and were not automatically installed "
                        "because importing did not raise ModuleNotFoundError.",
                        root_dir_name,
                        requirements_path,
                        sorted(recovery_state.install_plan.missing_names),
                    )
                return module
            except ModuleNotFoundError as import_exc:
                if recovery_state.mode in {
                    ImportDependencyRecoveryMode.PRELOAD_AND_RECOVER,
                    ImportDependencyRecoveryMode.RECOVER_ON_FAILURE,
                }:
                    async with self.pip_installer.install_import_guard():
                        recovered_module = self._try_import_from_installed_dependencies(
                            path,
                            module_str,
                            root_dir_name,
                            requirements_path,
                            import_exc,
                        )
                    if recovered_module is not None:
                        return recovered_module
                elif (
                    recovery_state.mode
                    is ImportDependencyRecoveryMode.REINSTALL_ON_FAILURE
                ):
                    assert recovery_state.install_plan is not None
                    logger.info(
                        "The precheck for plugin %s found version mismatches; skipping "
                        "recovery from installed dependencies: %s",
                        root_dir_name,
                        sorted(recovery_state.install_plan.version_mismatch_names),
                    )

                if (
                    dist_cache is not None
                    and recovery_state.mode is not ImportDependencyRecoveryMode.DISABLED
                    and (
                        recovery_state.install_plan is None
                        or not recovery_state.install_plan.missing_names
                    )
                ):
                    dist_cache.clear()
                with _use_dist_snapshot_cache(dist_cache):
                    await self._check_plugin_dept_update(target_plugin=root_dir_name)
                async with self.pip_installer.install_import_guard():
                    return __import__(path, fromlist=[module_str])

    @staticmethod
    def _load_plugin_metadata(
        plugin_path: str,
        plugin_obj=None,
        *,
        external: dict | None = None,
        declaration: dict | None = None,
    ) -> StarMetadata | None:
        """Load plugin metadata from metadata.yaml or metadata.yml.

        Args:
            plugin_path: Plugin directory path.
            plugin_obj: Deprecated compatibility argument; ignored.
            external: Host-owned metadata for a remote SDK installation.
            declaration: Local manifest already read at discovery.

        Returns:
            Loaded plugin metadata, or None if no metadata file exists.
        """
        del plugin_obj
        metadata = declaration.copy() if declaration is not None else None
        metadata_label = "metadata.yaml"
        plugin_root = Path(plugin_path)

        if external is not None:
            author, _, name = external["plugin_id"].partition("/")
            metadata = {
                **external,
                "name": name,
                "author": author,
                "desc": external.get("desc") or name,
                "version": external.get("version") or "0.0.0",
            }
        elif not plugin_root.exists():
            raise Exception("插件不存在。")

        elif metadata is None:
            for filename in PLUGIN_METADATA_FILENAMES:
                path = plugin_root / filename
                if path.is_file():
                    metadata_label = filename
                    metadata = yaml.safe_load(path.read_bytes())
                    break

        if isinstance(metadata, dict):
            if "desc" not in metadata and "description" in metadata:
                metadata["desc"] = metadata["description"]

            raw_dependencies = metadata.get("dependencies", {})
            if not isinstance(raw_dependencies, dict):
                raise PluginDependencyError(
                    "Plugin dependencies must map author/name to a version range."
                )
            dependencies: dict[str, SpecifierSet] = {}
            for dependency, specifier in raw_dependencies.items():
                if (
                    not isinstance(dependency, str)
                    or len(parts := dependency.split("/")) != 2
                    or any(
                        not part or part != part.strip() or not part.isprintable()
                        for part in parts
                    )
                ):
                    raise PluginDependencyError(
                        f"Invalid plugin dependency ID {dependency!r}. Use author/name."
                    )
                dependency_id = dependency.lower()
                if dependency_id in dependencies:
                    raise PluginDependencyError(
                        f"Duplicate plugin dependency {dependency_id!r}."
                    )
                if not isinstance(specifier, str) or not specifier.strip():
                    raise PluginDependencyError(
                        f"Plugin dependency {dependency_id!r} requires a version range."
                    )
                try:
                    dependencies[dependency_id] = SpecifierSet(specifier)
                except InvalidSpecifier as exc:
                    raise PluginDependencyError(
                        f"Invalid version range {specifier!r} for plugin dependency {dependency_id!r}."
                    ) from exc

            try:
                _PluginUpdater.validate_plugin_metadata(metadata, metadata_label)
            except ValueError as exc:
                if dependencies:
                    raise PluginDependencyError(str(exc)) from exc
                raise Exception(f"插件元数据校验失败：{exc!s}") from exc
            from astrbot.core.message.interactive_ui import ViewSpec

            runtime_kind = PluginRuntimeKind.IN_PROCESS
            if external is not None or is_sdk_manifest(metadata):
                runtime_kind = PluginRuntimeKind.SDK
            try:
                raw_views = metadata.get("views", metadata.get("pages", []))
                if runtime_kind is PluginRuntimeKind.SDK:
                    if isinstance(raw_views, dict):
                        raw_views = [raw_views]
                    raw_views = [
                        {
                            key: value
                            for key, value in view.items()
                            if key != "entry_file"
                        }
                        if isinstance(view, dict)
                        else view
                        for view in raw_views
                    ]
                if not isinstance(raw_views, list):
                    raise ValueError("Plugin views must be a list of declarations.")
                views = [
                    ViewSpec.model_validate(
                        {"name": view} if isinstance(view, str) else view
                    )
                    for view in raw_views
                ]
                if len({view.name for view in views}) != len(views):
                    raise ValueError("Plugin view names must be unique.")
            except ValueError as exc:
                if dependencies:
                    raise PluginDependencyError(str(exc)) from exc
                raise

            contributors: list[PluginContributor] = []
            raw_contributors = metadata.get("contributors")
            if isinstance(raw_contributors, list):
                for item in raw_contributors:
                    if not isinstance(item, dict):
                        continue
                    name = item.get("name")
                    if not isinstance(name, str) or not name.strip():
                        continue
                    contributor: PluginContributor = {"name": name.strip()}
                    raw_contact = item.get("contact")
                    if isinstance(raw_contact, dict):
                        contact = {
                            key: value.strip()
                            for key, value in raw_contact.items()
                            if key in ("email", "homepage")
                            and isinstance(value, str)
                            and value.strip()
                        }
                        if contact:
                            contributor["contact"] = contact
                    contributors.append(contributor)

            raw_links = metadata.get("links")
            links: dict[str, str | PluginFunding] = (
                {
                    key: url.strip()
                    for key, url in raw_links.items()
                    if isinstance(key, str)
                    and key != "funding"
                    and isinstance(url, str)
                    and url.strip()
                }
                if isinstance(raw_links, dict)
                else {}
            )
            raw_funding = (
                raw_links.get("funding") if isinstance(raw_links, dict) else None
            )
            if isinstance(raw_funding, dict):
                platforms = (
                    "github",
                    "afdian",
                    "open_collective",
                    "buy_me_a_coffee",
                    "patreon",
                    "ko_fi",
                )
                funding: PluginFunding = {
                    key: url.strip()
                    for key, url in raw_funding.items()
                    if key in platforms and isinstance(url, str) and url.strip()
                }
                raw_custom = raw_funding.get("custom")
                if isinstance(raw_custom, list):
                    custom = [
                        url.strip()
                        for url in raw_custom
                        if isinstance(url, str) and url.strip()
                    ]
                    if custom:
                        funding["custom"] = custom
                if funding:
                    links["funding"] = funding

            metadata = StarMetadata(
                name=metadata["name"],
                author=metadata["author"],
                runtime_kind=runtime_kind,
                _external=external is not None,
                contributors=contributors,
                links=links,
                desc=metadata["desc"],
                short_desc=(
                    metadata["short_desc"]
                    if isinstance(metadata.get("short_desc"), str)
                    else None
                ),
                version=metadata["version"],
                repo=metadata["repo"] if "repo" in metadata else None,
                display_name=metadata.get("display_name", None),
                support_platforms=(
                    [
                        platform_id
                        for platform_id in metadata["support_platforms"]
                        if isinstance(platform_id, str)
                    ]
                    if isinstance(metadata.get("support_platforms"), list)
                    else []
                ),
                astrbot_version=(
                    metadata["astrbot_version"]
                    if isinstance(metadata.get("astrbot_version"), str)
                    else None
                ),
                views=views,
                services=discover_service_names(plugin_root),
                i18n=PluginManager._load_plugin_i18n(plugin_path),
                dependencies=dependencies,
            )

        return metadata

    @staticmethod
    def _load_plugin_i18n(plugin_path: str) -> dict[str, dict]:
        plugin_root = Path(plugin_path)
        i18n_dir = plugin_root / ".astrbot-plugin" / "i18n"
        if not i18n_dir.is_dir():
            return {}

        translations: dict[str, dict] = {}
        try:
            for file_path in i18n_dir.iterdir():
                if file_path.suffix.lower() != ".json":
                    continue
                locale = file_path.stem
                if not locale or len(locale) > 32:
                    continue
                if not file_path.is_file():
                    continue
                if file_path.stat().st_size > 1024 * 1024:
                    logger.warning(
                        "Plugin i18n file exceeds 1 MB and was skipped: %s", file_path
                    )
                    continue

                try:
                    with file_path.open(encoding="utf-8-sig") as f:
                        locale_data = json.load(f)
                    if isinstance(locale_data, dict):
                        translations[locale] = locale_data
                    else:
                        logger.warning(
                            "Plugin i18n file does not contain a JSON object and was "
                            "skipped: %s",
                            file_path,
                        )
                except Exception as exc:
                    logger.warning(
                        "Failed to load plugin i18n file %s: %s", file_path, exc
                    )
        except OSError as exc:
            logger.warning("Failed to read plugin i18n directory %s: %s", i18n_dir, exc)

        return translations

    @staticmethod
    def _load_plugin_config_schema(schema_path: str) -> dict:
        """Load a plugin config schema, accepting an optional UTF-8 BOM."""
        try:
            with open(schema_path, encoding="utf-8-sig") as f:
                return json.load(f)
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"插件配置 schema 必须使用 UTF-8 编码: {schema_path}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"插件配置 schema 不是有效的 JSON: {schema_path} "
                f"(line {exc.lineno}, column {exc.colno})"
            ) from exc

    @staticmethod
    def _normalize_plugin_dir_name(plugin_name: str) -> str:
        return plugin_name.strip()

    @staticmethod
    def _validate_importable_name(plugin_name: str) -> None:
        if "/" in plugin_name or "\\" in plugin_name:
            raise ValueError(
                "metadata 文件中 name 含有路径分隔符，不可用于 importlib 加载。"
            )
        if not plugin_name.isidentifier() or keyword.iskeyword(plugin_name):
            raise Exception(
                "metadata 文件中 name 不是合法的模块名称（应为合法 Python 标识符且非关键字）。"
            )

    @staticmethod
    def _get_plugin_dir_name_from_metadata(plugin_path: str) -> str:
        plugin_root = Path(plugin_path)
        metadata_path = next(
            (
                plugin_root / filename
                for filename in PLUGIN_METADATA_FILENAMES
                if (plugin_root / filename).exists()
            ),
            None,
        )
        if metadata_path is None:
            raise Exception(
                "未找到 metadata.yaml 或 metadata.yml，无法获取插件目录名。"
            )

        with metadata_path.open(encoding="utf-8") as f:
            metadata = yaml.safe_load(f)

        if not isinstance(metadata, dict):
            raise Exception(f"{metadata_path.name} 格式错误。")

        plugin_name = metadata.get("name")
        if not isinstance(plugin_name, str) or not plugin_name.strip():
            raise Exception(f"{metadata_path.name} 中缺少 name 字段。")

        plugin_dir_name = PluginManager._normalize_plugin_dir_name(plugin_name)
        if not plugin_dir_name:
            raise Exception(f"{metadata_path.name} 中 name 字段内容非法。")
        PluginManager._validate_importable_name(plugin_dir_name)
        return plugin_dir_name

    @staticmethod
    def _validate_astrbot_version_specifier(
        version_spec: object,
    ) -> tuple[bool, str | None]:
        if not isinstance(version_spec, str):
            return True, None

        normalized_spec = version_spec.strip()
        if not normalized_spec:
            return True, None

        try:
            specifier = SpecifierSet(normalized_spec)
        except InvalidSpecifier:
            return (
                False,
                "Invalid astrbot_version. Use a PEP 440 range, e.g. >=4.16,<5.",
            )

        try:
            current_version = Version(VERSION)
        except InvalidVersion:
            return (
                False,
                f"Invalid current AstrBot version: {VERSION}. Cannot check plugin version range.",
            )

        if not specifier.contains(current_version, prereleases=True):
            return (
                False,
                f"AstrBot {VERSION} does not satisfy plugin astrbot_version: {normalized_spec}",
            )
        return True, None

    @staticmethod
    def _is_plugin_module_path(module_path: str | None, module_prefix: str) -> bool:
        return bool(
            module_path
            and (
                module_path == module_prefix
                or module_path.startswith(f"{module_prefix}.")
            )
        )

    def _cleanup_plugin_state(self, dir_name: str, is_reserved: bool = False) -> None:
        """Discard registrations left by a failed import or stopped installation.

        Args:
            dir_name: Installation directory name.
            is_reserved: Whether the installation belongs to Core.
        """
        namespace = "astrbot.builtin_stars" if is_reserved else "data.plugins"
        module_prefix = f"{namespace}.{dir_name}"
        InProcessPluginRuntime.unbind(module_prefix)

        # Clean plugin metadata registered before a failed load completes.
        for module_path, metadata in list(star_map.items()):
            if self._is_plugin_module_path(module_path, module_prefix) or (
                metadata.root_dir_name == dir_name and metadata.reserved == is_reserved
            ):
                self.context.service._remove(metadata)
                star_map.pop(module_path, None)
                if metadata in star_registry:
                    star_registry.remove(metadata)
                logger.info(f"Removed plugin metadata: {module_path}")

        for metadata in list(star_registry):
            if self._is_plugin_module_path(metadata.module_path, module_prefix) or (
                metadata.root_dir_name == dir_name and metadata.reserved == is_reserved
            ):
                self.context.service._remove(metadata)
                star_registry.remove(metadata)
                logger.info(
                    f"Removed plugin registry entry: {metadata.name or dir_name}"
                )

    def _build_failed_plugin_record(
        self,
        *,
        root_dir_name: str,
        plugin_dir_path: str,
        reserved: bool,
        error: BaseException | str,
        error_trace: str,
        runtime_kind: PluginRuntimeKind | None = None,
        external: dict | None = None,
    ) -> dict:
        record: dict = {
            "name": root_dir_name,
            "error": str(error),
            "traceback": error_trace,
            "reserved": reserved,
        }
        if external is not None:
            record["external"] = True
            if isinstance(external.get("plugin_id"), str):
                record["plugin_id"] = external["plugin_id"].lower()
        try:
            metadata = self._load_plugin_metadata(
                plugin_path=plugin_dir_path, external=external
            )
            if metadata:
                runtime_kind = runtime_kind or metadata.runtime_kind
                record.update(
                    {
                        "name": metadata.name,
                        "author": metadata.author,
                        "desc": metadata.desc,
                        "short_desc": metadata.short_desc,
                        "version": metadata.version,
                        "repo": metadata.repo,
                        "display_name": metadata.display_name,
                        "support_platforms": metadata.support_platforms,
                        "astrbot_version": metadata.astrbot_version,
                        "plugin_id": metadata.plugin_id,
                    }
                )
        except Exception as metadata_error:
            logger.debug(
                f"Failed to read metadata for failed plugin {root_dir_name}: "
                f"{metadata_error!s}",
            )

        record["runtime"] = PluginActivity(last_error=plugin_failure(error)).snapshot(
            runtime_kind or PluginRuntimeKind.IN_PROCESS, "failed"
        )
        return record

    def _rebuild_failed_plugin_info(self) -> None:
        if not self.failed_plugin_dict:
            self.failed_plugin_info = ""
            return

        lines = []
        for dir_name, info in self.failed_plugin_dict.items():
            if isinstance(info, dict):
                error = info.get("error", "未知错误")
                display_name = info.get("display_name") or info.get("name") or dir_name
                version = info.get("version") or info.get("astrbot_version")
                if version:
                    lines.append(
                        f"加载插件「{display_name}」(目录: {dir_name}, 版本: {version}) 时出现问题，原因：{error}。",
                    )
                else:
                    lines.append(
                        f"加载插件「{display_name}」(目录: {dir_name}) 时出现问题，原因：{error}。",
                    )
            else:
                error = str(info)
                lines.append(f"加载插件目录 {dir_name} 时出现问题，原因：{error}。")

        self.failed_plugin_info = "\n".join(lines) + "\n"

    @staticmethod
    def _iter_plugin_llm_tools(
        plugin_module_path: str | None,
    ) -> Iterable[FunctionTool]:
        """Return registered LLM tools owned by a plugin module.

        Args:
            plugin_module_path: Plugin module path.

        Returns:
            Matching function tools, including sub-tools inside handoff tools.
        """
        if not plugin_module_path:
            return
        for func_tool in llm_tools.func_list:
            for concrete_tool in iter_concrete_llm_tools(func_tool):
                if is_plugin_llm_tool(concrete_tool, plugin_module_path):
                    yield concrete_tool

    async def _migrate_legacy_plugin_tool_inactivation_state(
        self,
        inactivated_llm_tools: list,
        inactivated_plugins: list,
    ) -> list:
        """Remove plugin-owned tools from the legacy manual tool blacklist.

        Args:
            inactivated_llm_tools: Persisted inactive tool names.
            inactivated_plugins: Persisted inactive plugin module paths.

        Returns:
            Updated inactive tool names.
        """
        migrated = await sp.global_get(PLUGIN_TOOL_STATE_MIGRATION_KEY, False)
        if migrated:
            return inactivated_llm_tools

        plugin_tool_names: set[str] = set()
        inactive_plugin_paths = set(inactivated_plugins)
        for star_metadata in star_registry:
            if not star_metadata.module_path:
                continue
            plugin_disabled = star_metadata.module_path in inactive_plugin_paths
            for func_tool in self._iter_plugin_llm_tools(star_metadata.module_path):
                plugin_tool_names.add(func_tool.name)
                if func_tool.name in inactivated_llm_tools:
                    func_tool.active = not plugin_disabled

        if not plugin_tool_names and inactivated_llm_tools:
            return inactivated_llm_tools

        updated_tools = [
            name for name in inactivated_llm_tools if name not in plugin_tool_names
        ]
        if updated_tools != inactivated_llm_tools:
            await write_legacy_setting("inactivated_llm_tools", updated_tools)
        if not updated_tools or not any(p.import_deferred for p in star_registry):
            await sp.global_put(PLUGIN_TOOL_STATE_MIGRATION_KEY, True)
        return updated_tools

    def _find_reload_directory(
        self, name: str, *, reserved: bool = False
    ) -> Path | None:
        """Select a local installation by name without using request data as a path.

        Args:
            name: Installation name to match against directory entries.
            reserved: Search the built-in plugin store.

        Returns:
            The matching directory, or None if there is no local installation.

        Raises:
            ValueError: The installation or its dependency inputs escape the store.
        """
        store = Path(
            self.reserved_plugin_path if reserved else self.plugin_store_path
        ).resolve()
        if not store.is_dir():
            return None
        for directory in store.iterdir():
            if directory.name != name:
                continue
            if directory.resolve() != directory or not stat.S_ISDIR(
                directory.stat().st_mode
            ):
                raise ValueError(f"Invalid plugin directory: {name}")
            for filename in (*PLUGIN_METADATA_FILENAMES, "requirements.txt"):
                if not (directory / filename).resolve().is_relative_to(directory):
                    raise ValueError(f"Invalid {filename} path for plugin {name}")
            return directory
        return None

    async def reload_failed_plugin(self, dir_name: str) -> tuple[bool, str | None]:
        """Retry a failed installation after validating its source.

        Args:
            dir_name: Installation name in the failure registry.

        Returns:
            Whether the reload succeeded and any error message.

        Raises:
            PluginDependencyInstallError: A local dependency could not be installed.
        """
        async with self._pm_lock:
            if dir_name not in self.failed_plugin_dict:
                return False, "插件不存在于失败列表中"

            record = self.failed_plugin_dict[dir_name]
            reserved = isinstance(record, dict) and record.get("reserved", False)
            try:
                directory = self._find_reload_directory(dir_name, reserved=reserved)
                # Only configured external runners can lack a local installation.
                if directory is None and (
                    reserved
                    or not any(
                        slot.root_dir_name == dir_name
                        for slot in self._external_modules(set())
                    )
                ):
                    return False, f"Plugin {dir_name} was not found."
            except OSError as exc:
                return False, f"{type(exc).__name__}: {exc}"
            except (
                RuntimeError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
            ) as exc:
                return False, str(exc)

            self._cleanup_plugin_state(dir_name, reserved)
            if directory is not None and not reserved:
                await self._ensure_plugin_requirements(str(directory), directory.name)

            success, error = await self.load(
                specified_dir_name=dir_name, specified_reserved=reserved
            )
            if success:
                remaining = self.failed_plugin_dict.pop(dir_name, None)
                self._rebuild_failed_plugin_info()
                # A registered plugin already cleared its own failure in load().
                if isinstance(remaining, _PluginDiscoveryFailure):
                    return False, f"No entry module found for plugin {dir_name}."
                return success, None
            else:
                return False, error

    async def reload(
        self,
        specified_plugin_name: str | None = None,
        *,
        load_if_missing: bool = False,
        config_only: bool = False,
        authorized_plugin_id: str | None = None,
        background: bool = False,
    ) -> tuple[bool, str | None]:
        """重新加载插件

        Args:
            specified_plugin_name (str, optional): 要重载的特定插件名称。
                                                 如果为 None，则重载所有插件。
            config_only: Ask the runtime to apply saved settings before restarting.
            background: Schedule local SDK startup without waiting for readiness.
            authorized_plugin_id: Restrict a delegated reload to one installed plugin.
            load_if_missing: Allow a first load from a matching third-party directory.

        Returns:
            tuple: 返回 load() 方法的结果，包含 (success, error_message)
                - success (bool): 重载是否成功
                - error_message (str|None): 错误信息，成功时为 None

        """
        if asyncio.current_task() in self._pending_starts.values():
            return False, "Cannot reload plugins from a startup callback."
        async with self._pm_lock:
            specified_module_path = None
            if authorized_plugin_id is not None:
                matches = [
                    item
                    for item in star_registry
                    if item.plugin_id == authorized_plugin_id
                ]
                if (
                    len(matches) != 1
                    or matches[0].reserved
                    or not matches[0].activated
                    or not matches[0].initialized
                    or not matches[0].module_path
                    or star_map.get(matches[0].module_path) is not matches[0]
                ):
                    return False, "Expected one active, non-reserved plugin."
                specified_module_path = matches[0].module_path
                specified_plugin_name = None
            if specified_plugin_name:
                for smd in star_registry:
                    if smd.name == specified_plugin_name:
                        specified_module_path = smd.module_path
                        break

            if specified_plugin_name is not None and not specified_module_path:
                name = specified_plugin_name
                if not load_if_missing:
                    return False, f"Plugin {name} was not found."

                try:
                    self._validate_importable_name(name)
                    plugin_dir = self._find_reload_directory(name)
                    if plugin_dir is None:
                        return False, f"Plugin {name} was not found in data/plugins."
                    metadata = self._load_plugin_metadata(str(plugin_dir))
                except Exception as exc:
                    return False, str(exc)
                if metadata is None or metadata.name != name:
                    return (
                        False,
                        f"Metadata name must match the plugin directory {name}.",
                    )

                if metadata.runtime_kind is PluginRuntimeKind.SDK:
                    module_path = f"{_BRIDGE_MODULE_PREFIX}.{plugin_dir.name}"
                else:
                    entry = (
                        "main"
                        if (plugin_dir / "main.py").is_file()
                        else plugin_dir.name
                    )
                    if not (plugin_dir / f"{entry}.py").is_file():
                        return False, f"Plugin {name} has no Python entry point."
                    module_path = f"data.plugins.{plugin_dir.name}.{entry}"
                success, error = await self.load(module_path)
                if success and module_path not in star_map:
                    return False, f"Plugin {name} did not register a Star."
                return success, error

            # 终止插件
            if not specified_module_path:
                background = background or bool(self._pending_starts)
                await self.cancel_pending_starts()
                for smd in list(star_registry):
                    try:
                        await self._terminate_plugin(smd)
                    except Exception as e:
                        logger.warning(traceback.format_exc())
                        logger.warning(
                            f"Plugin {smd.name} did not terminate cleanly: {e!s}. "
                            "The plugin may not work correctly.",
                        )
                    if smd.name and smd.module_path:
                        await self._unbind_plugin(smd.name, smd.module_path)

                star_handlers_registry.clear()
                star_map.clear()
                star_registry.clear()
            else:
                # 只重载指定插件
                smd = star_map.get(specified_module_path)
                if smd:
                    background = (
                        background or specified_module_path in self._pending_starts
                    )
                    runtime = self._runtimes.get(specified_module_path)
                    if (
                        config_only
                        and runtime is not None
                        and smd.initialized
                        and smd.config is not None
                    ):
                        if await runtime.reconfigure(smd.config):
                            return True, None
                    store = (
                        self.reserved_plugin_path
                        if smd.reserved
                        else self.plugin_store_path
                    )
                    replacement = None
                    if smd.root_dir_name:
                        directory = Path(store) / smd.root_dir_name
                        try:
                            if (
                                smd.runtime_kind is PluginRuntimeKind.SDK
                                and not directory.is_dir()
                            ):
                                spec = next(
                                    item.external
                                    for item in self._external_modules(set())
                                    if item.root_dir_name == smd.root_dir_name
                                )
                                replacement = self._load_plugin_metadata(
                                    str(directory), external=spec
                                )
                            else:
                                replacement = self._load_plugin_metadata(
                                    plugin_path=str(directory)
                                )
                        except PluginDependencyError as exc:
                            return False, str(exc)
                        except Exception as exc:
                            if smd.runtime_kind is PluginRuntimeKind.SDK:
                                return (
                                    False,
                                    f"Cannot read SDK plugin configuration: {exc}",
                                )
                            # Native decorators may supply a missing manifest.
                    if authorized_plugin_id is not None and (
                        replacement is None
                        or replacement.plugin_id != authorized_plugin_id
                    ):
                        return False, "The installed plugin identity has changed."
                    try:
                        self._check_plugin_dependents(smd, replacement)
                        if (
                            replacement
                            and smd.activated
                            and (
                                smd.startup_state != "waiting_dependency"
                                or replacement.dependencies != smd.dependencies
                            )
                        ):
                            self._check_plugin_dependencies(replacement)
                    except PluginDependencyError as exc:
                        return False, str(exc)
                    try:
                        await self._terminate_plugin(smd)
                    except Exception as e:
                        logger.warning(traceback.format_exc())
                        logger.warning(
                            f"Plugin {smd.name} did not terminate cleanly: {e!s}. "
                            "The plugin may not work correctly.",
                        )
                    if smd.name and (
                        smd.activated
                        or smd.import_deferred
                        or smd.runtime_kind is PluginRuntimeKind.SDK
                    ):
                        await self._unbind_plugin(smd.name, specified_module_path)

            if background:
                return await self.load(specified_module_path, background=True)
            result = await self.load(specified_module_path)
            if authorized_plugin_id is not None and result[0]:
                loaded = star_map.get(specified_module_path)
                if (
                    not loaded
                    or not (loaded.initialized or loaded.startup_state)
                    or loaded.plugin_id != authorized_plugin_id
                ):
                    return False, "The requested plugin did not restart."
            return result

    async def load(
        self,
        specified_module_path=None,
        specified_dir_name=None,
        ignore_version_check: bool = False,
        *,
        specified_reserved: bool | None = None,
        background: bool = False,
        _activating: StarMetadata | None = None,
    ):
        """载入插件。
        当 specified_module_path 或者 specified_dir_name 不为 None 时，只载入指定的插件。

        Args:
            specified_module_path (str, optional): 指定要加载的插件模块路径。例如: "data.plugins.my_plugin.main"
            specified_dir_name (str, optional): 指定要加载的插件目录名。例如: "my_plugin"
            specified_reserved: Restrict a directory retry to its original plugin root.
            ignore_version_check: Allow an explicit Core version override.
            background: Return after scheduling SDK plugins and their dependents.
                External slots always start asynchronously.
            _activating: Installation being explicitly enabled under the manager lock.

        Returns:
            tuple: (success, error_message)
                - success (bool): 是否全部加载成功
                - error_message (str|None): 错误信息，成功时为 None

        """
        stored_inactive_plugins = await sp.global_get("inactivated_plugins", None)
        inactivated_llm_tools = await legacy_setting("inactivated_llm_tools", [])
        settings = await global_settings()
        alter_cmd = await sp.global_get("alter_cmd", {})

        # Recover settings written by earlier builds of this change. If the
        # original key exists, it already reflects settings saved by older versions.
        recovered_plugins = None
        recovered_switches: dict[str, bool] = {}
        if stored_inactive_plugins is None:
            recovered_plugins = await sp.get_async(
                SETTINGS_SCOPE, "legacy", "inactivated_plugins", None
            )
            recovered_switches = {
                unquote(key.removeprefix("plugin/")): value["enabled"]
                for key, value in settings.items()
                if key.startswith("plugin/")
                and key.count("/") == 1
                and isinstance(value.get("enabled"), bool)
            }
        original_paths = set(stored_inactive_plugins or recovered_plugins or [])
        inactivated_plugins = original_paths.copy()
        stored_owners = await sp.global_get(DISABLED_PLUGIN_OWNERS, {})
        owners = stored_owners.copy()

        def is_plugin_disabled(
            candidate: PluginLoadCandidate, metadata: StarMetadata
        ) -> bool:
            """Resolve the switch before dependency planning, imports, or Runner setup.

            Args:
                candidate: Discovered installation and its current entry point.
                metadata: Manifest or registration from a legacy plugin.

            Returns:
                Whether the plugin should remain disabled.
            """
            path = candidate.module_path
            name = candidate.root_dir_name
            plugin_id = metadata.plugin_id
            local = not candidate.reserved and candidate.external is None
            paths = {path}
            if local:
                # Older switches only recorded the entry point. Match exact paths
                # within this installation and remember the owner on first use.
                paths = {
                    f"data.plugins.{name}.main",
                    f"data.plugins.{name}.{name}",
                    f"{_BRIDGE_MODULE_PREFIX}.{name}",
                }
            enabled = recovered_switches.get(plugin_id)
            if _activating is not None and path == _activating.module_path:
                if _activating.plugin_id != plugin_id:
                    raise PluginDependencyError(
                        "The installed plugin identity has changed."
                    )
                enabled = True
            if enabled is True:
                inactivated_plugins.difference_update(paths)
                if local:
                    owners.pop(name, None)
                return False
            if enabled is None and paths.isdisjoint(inactivated_plugins):
                return False
            # A metadata-less registration may have no identity yet. Never treat
            # that as proof that the disabled installation changed owners.
            if local and metadata.author and metadata.name:
                if enabled is None and owners.get(name, plugin_id) != plugin_id:
                    return False
                owners[name] = plugin_id
            inactivated_plugins.difference_update(paths)
            inactivated_plugins.add(path)
            return True

        full_load = not specified_module_path and not specified_dir_name
        plugin_modules, scan_errors, discovery_errors = self._get_plugin_modules(
            specified_module_path, specified_dir_name, specified_reserved
        )
        if full_load:
            # Only a completed scan can invalidate a root's discovery failures.
            for name, record in list(self.failed_plugin_dict.items()):
                if (
                    isinstance(record, _PluginDiscoveryFailure)
                    and record["reserved"] not in scan_errors
                ):
                    del self.failed_plugin_dict[name]
        elif scan_errors:
            # A failure in the other root must not block a targeted reload.
            record = self.failed_plugin_dict.get(specified_dir_name)
            target_reserved = (
                specified_module_path.startswith("astrbot.builtin_stars.")
                if specified_module_path
                else specified_reserved
                if specified_reserved is not None
                else isinstance(record, dict) and bool(record.get("reserved", False))
            )
            if target_reserved in scan_errors:
                return False, scan_errors[target_reserved]

        has_load_error = bool(discovery_errors)
        for failure in discovery_errors:
            self.failed_plugin_dict[failure["name"]] = failure

        installations = {module.root_dir_name for module in plugin_modules}
        installations.update(failure["name"] for failure in discovery_errors)
        # Local installs and reloads do not depend on the external listener.
        if specified_module_path:
            prefix = f"{_BRIDGE_MODULE_PREFIX}."
            include_external = (
                specified_module_path.startswith(prefix)
                and specified_module_path.removeprefix(prefix) not in installations
            )
        else:
            include_external = (
                not specified_reserved and specified_dir_name not in installations
            )
        if include_external:
            try:
                plugin_modules.extend(self._external_modules(installations))
            except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                logger.error("Invalid external SDK configuration: %s", exc)
                has_load_error = True

        candidates = self._plan_plugin_loads(
            plugin_modules,
            specified_module_path,
            specified_dir_name,
            is_plugin_disabled,
        )
        # A plan is scoped to a fresh bulk load. A targeted reload or upgrade
        # must never reclaim a slot in a worker that still serves its peers.
        runner_plan = None
        if not (
            specified_module_path
            or specified_dir_name
            or self._runtimes
            or self._pending_starts
        ):
            local_sdk = [
                candidate
                for candidate in candidates
                if candidate.runtime_kind is PluginRuntimeKind.SDK
                and candidate.external is None
                and not candidate.error
                and candidate.manifest
                and candidate.module_path not in star_map
                and (
                    ignore_version_check
                    or self._validate_astrbot_version_specifier(
                        candidate.manifest.astrbot_version
                    )[0]
                )
                and candidate.manifest.activated
            ]
            if len(local_sdk) > 1:
                from .sdk_bridge.pool import RunnerPlan

                runner_plan = RunnerPlan(local_sdk)
        deferred: list[PluginLoadCandidate] = []
        pending_ids = {
            plugin.plugin_id for plugin in star_registry if plugin.startup_state
        }
        command_configs = {}
        if _activating and _activating.import_deferred:
            # Restore switches synchronously once decorators or SDK handlers
            # register, before any callback can dispatch the new commands.
            command_configs = {
                cfg.handler_full_name: cfg
                for cfg in await db_helper.get_command_configs()
                if cfg.module_path == _activating.module_path
            }

        async def load_one(
            candidate: PluginLoadCandidate,
            dependencies: dict[asyncio.Task[bool], str],
            *,
            dist_cache: _InstalledDistributionSnapshotCache | None = None,
        ) -> bool:
            """Start one installation once its providers have finished loading.

            Args:
                candidate: Installation in the dependency plan.
                dependencies: Pending provider tasks and their installation paths.
                dist_cache: Optional per-pass installed distribution snapshot cache.

            Returns:
                True if the installation loaded without an error.
            """
            name = candidate.root_dir_name
            manifest = candidate.manifest
            deferred_start = bool(manifest and manifest.startup_state)
            try:
                if dependencies:
                    await self._wait_for_dependencies(dependencies)
                if manifest and manifest.startup_state:
                    manifest.startup_state = "starting"
                logger.info("Loading plugin %s ...", name, extra={"plugin_name": name})
                await self._start_plugin(
                    candidate,
                    is_disabled=is_plugin_disabled,
                    inactive_tools=inactivated_llm_tools,
                    alter_cmd=alter_cmd,
                    ignore_version_check=ignore_version_check,
                    settings=settings,
                    command_configs=command_configs,
                    runner_plan=runner_plan,
                    _dist_cache=dist_cache,
                )
                record = self.failed_plugin_dict.get(name)
                if (
                    isinstance(record, dict)
                    and record.get("reserved", False) == candidate.reserved
                ):
                    self.failed_plugin_dict.pop(name, None)
                return True
            except asyncio.CancelledError:
                if deferred_start and manifest:
                    # A disabled installation stays visible. Drop partial native
                    # imports without discarding its installation record.
                    if candidate.runtime_kind is PluginRuntimeKind.IN_PROCESS:
                        InProcessPluginRuntime.unbind(
                            candidate.module_path.rpartition(".")[0]
                        )
                        manifest.star_cls = None
                        manifest.star_cls_type = None
                        manifest.module = None
                else:
                    self._cleanup_plugin_state(name, candidate.reserved)
                raise
            except BaseException as exc:
                logger.exception(
                    "Failed to load plugin %s", name, extra={"plugin_name": name}
                )
                self.failed_plugin_dict[name] = self._build_failed_plugin_record(
                    root_dir_name=name,
                    plugin_dir_path=str(candidate.directory),
                    reserved=candidate.reserved,
                    error=exc,
                    error_trace=traceback.format_exc(),
                    runtime_kind=candidate.runtime_kind,
                    external=candidate.external,
                )
                self._cleanup_plugin_state(name, candidate.reserved)
                self._rebuild_failed_plugin_info()
                return False
            finally:
                if runner_plan is not None:
                    runner_plan.discard(candidate.directory)

        dist_cache = _InstalledDistributionSnapshotCache()
        try:
            for candidate in candidates:
                path = candidate.module_path
                if (
                    path in self._runtimes
                    or path in self._pending_starts
                    or (
                        candidate.runtime_kind is PluginRuntimeKind.SDK
                        and path in star_map
                    )
                ):
                    continue
                manifest = candidate.manifest
                if manifest and not candidate.error and manifest.activated:
                    # Only the startup plan can defer dependents. A targeted directory
                    # install must report its actual outcome to the rollback transaction.
                    waiting = (
                        not specified_dir_name
                        and not _activating
                        and not pending_ids.isdisjoint(manifest.dependencies)
                    )
                    if (
                        waiting
                        or candidate.external is not None
                        or (
                            background
                            and candidate.runtime_kind is PluginRuntimeKind.SDK
                        )
                    ):
                        if path in star_map:
                            # A disabled native installation may retain its decorators.
                            await self._unbind_plugin(candidate.root_dir_name, path)
                        manifest.module_path = path
                        manifest.root_dir_name = candidate.root_dir_name
                        manifest.reserved = candidate.reserved
                        manifest.startup_state = (
                            "waiting_dependency" if waiting else "starting"
                        )
                        star_map[path] = manifest
                        star_registry.append(manifest)
                        pending_ids.add(manifest.plugin_id)
                        deferred.append(candidate)
                        continue
                if not await load_one(candidate, {}, dist_cache=dist_cache):
                    has_load_error = True
        finally:
            if not deferred:
                dist_cache.clear()

        if full_load or (
            _activating and _activating.import_deferred and not has_load_error
        ):
            inactivated_llm_tools = (
                await self._migrate_legacy_plugin_tool_inactivation_state(
                    inactivated_llm_tools,
                    list(inactivated_plugins),
                )
            )
        self._apply_tool_settings(settings, inactivated_llm_tools)

        # 清除 pip.main 导致的多余的 logging handlers
        for handler in logging.root.handlers[:]:
            logging.root.removeHandler(handler)
        try:
            command_configs = await sync_command_configs()
        except Exception as e:
            logger.error(f"Failed to synchronize command configuration: {e!s}")
            logger.error(traceback.format_exc())

        # Topological order ensures each consumer observes all pending providers.
        providers: dict[str, dict[asyncio.Task[bool], str]] = {}
        for path, task in self._pending_starts.items():
            if path in star_map:
                providers.setdefault(star_map[path].plugin_id, {})[task] = path
        for candidate in deferred:
            manifest = candidate.manifest
            assert manifest is not None
            dependencies = {}
            for plugin_id in manifest.dependencies:
                dependencies.update(providers.get(plugin_id, {}))
            task = asyncio.create_task(
                load_one(candidate, dependencies, dist_cache=dist_cache),
                name=manifest.plugin_id,
            )
            self._pending_starts[candidate.module_path] = task
            providers.setdefault(manifest.plugin_id, {})[task] = candidate.module_path
            task.add_done_callback(partial(self._start_finished, candidate.module_path))

        self._rebuild_failed_plugin_info()
        if full_load and scan_errors:
            return False, "\n".join(
                [*scan_errors.values(), self.failed_plugin_info]
            ).strip()
        # A failed replacement must keep the old switch. During bulk discovery,
        # an unrelated failure must not discard recovered installation switches.
        if discovery_errors or (has_load_error and not full_load):
            return False, self.failed_plugin_info
        if inactivated_plugins != original_paths or (
            (full_load or _activating)
            and (recovered_plugins is not None or recovered_switches)
        ):
            await sp.global_put("inactivated_plugins", sorted(inactivated_plugins))
        if owners != stored_owners:
            await sp.global_put(DISABLED_PLUGIN_OWNERS, owners)
        if has_load_error:
            return False, self.failed_plugin_info
        return True, None

    async def _wait_for_dependencies(
        self, dependencies: dict[asyncio.Task[bool], str]
    ) -> None:
        """Wait outside the local startup limit without cancelling shared providers.

        Args:
            dependencies: Pending providers keyed by their original startup task.

        Raises:
            PluginDependencyError: A provider failed or was removed.
        """
        while dependencies:
            done, _ = await asyncio.wait(
                dependencies, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                path = dependencies.pop(task)
                if task.cancelled():
                    # A targeted reload can replace an unfinished provider.
                    # Let the manager finish that swap before choosing a generation.
                    async with self._pm_lock:
                        replacement = self._pending_starts.get(path)
                        if replacement is not None and replacement is not task:
                            dependencies[replacement] = path
                            continue
                        if path in star_map and star_map[path].initialized:
                            continue
                elif task.result():
                    continue
                raise PluginDependencyError(
                    f"Required plugin {task.get_name()} did not start."
                )

    def _start_finished(self, path: str, task: asyncio.Task[bool]) -> None:
        """Forget a completed startup without affecting a replacement.

        Args:
            path: Installation being started.
            task: The specific generation that finished.
        """
        if self._pending_starts.get(path) is task:
            self._pending_starts.pop(path)
            if path in star_map:
                star_map[path].startup_state = None

    async def cancel_pending_starts(self) -> None:
        """Drain startup work before replacing the registry or stopping Core."""
        pending = list(self._pending_starts.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    @staticmethod
    def _apply_tool_settings(
        settings: dict, inactive: Iterable[str], path: str | None = None
    ) -> None:
        """Restore saved tool toggles for the initial registry or one late plugin.

        Args:
            settings: Persisted resource settings.
            inactive: Legacy list of disabled tool names.
            path: Limit restoration to this newly initialized installation.
        """
        inactive_names = set(inactive)
        for func_tool in llm_tools.func_list:
            for tool in iter_concrete_llm_tools(func_tool):
                if path and not is_plugin_llm_tool(tool, path):
                    continue
                owner = star_map.get(tool.handler_module_path)
                scoped = settings.get(tool_ref(tool).key, {})
                if owner is not None and (
                    not owner.activated or (not path and owner.startup_state)
                ):
                    tool.active = False
                elif "enabled" in scoped:
                    tool.active = scoped["enabled"]
                elif tool.name in inactive_names:
                    tool.active = False
                elif path:
                    tool.active = True

    async def _start_plugin(
        self,
        candidate: PluginLoadCandidate,
        *,
        is_disabled: Callable[[PluginLoadCandidate, StarMetadata], bool],
        inactive_tools: Iterable[str],
        alter_cmd: dict,
        settings: dict | None = None,
        command_configs: dict | None = None,
        runner_plan: "RunnerPlan | None" = None,
        ignore_version_check: bool = False,
        _dist_cache: _InstalledDistributionSnapshotCache | None = None,
    ) -> PluginRuntime | None:
        """Apply common policy and run one installation from the dependency plan.

        Args:
            candidate: Selected installation and its manifest.
            is_disabled: Activation lookup including migrated settings.
            inactive_tools: Disabled tool names.
            alter_cmd: Saved command permission overrides.
            settings: Saved resource settings for late-bound tools.
            command_configs: Command overrides for late startup or explicit activation.
            runner_plan: Optional grouping plan for this bulk startup.
            ignore_version_check: Permit an explicitly requested version override.

        Returns:
            The prepared runtime, or None for a metadata-only installation.

        Raises:
            PluginDependencyError: A required plugin is missing or incompatible.
            PluginVersionUnsupportedError: The installed Core is incompatible.
        """
        path = candidate.module_path
        metadata = candidate.manifest
        if isinstance(candidate.error, PluginDependencyError) or (
            candidate.runtime_kind is PluginRuntimeKind.SDK and candidate.error
        ):
            raise candidate.error
        if metadata and metadata.activated:
            self._check_plugin_dependencies(metadata)

        # Native class decorators provide metadata during import. Isolated
        # plugins must have a manifest before any plugin code is executed.
        runtime: PluginRuntime | None = None
        previous = star_map.get(path)
        if candidate.runtime_kind is PluginRuntimeKind.IN_PROCESS and (
            metadata is None
            or metadata.activated
            or (previous is not None and not previous.import_deferred)
        ):
            with _use_dist_snapshot_cache(_dist_cache):
                runtime = await InProcessPluginRuntime.prepare(
                    self.context,
                    candidate,
                    self._import_plugin_with_dependency_recovery,
                )
            metadata = runtime.metadata
            metadata.activated = (
                candidate.manifest.activated
                if candidate.manifest
                else not is_disabled(candidate, metadata)
            )
        elif metadata is None:
            raise ValueError(f"Missing SDK manifest: {candidate.root_dir_name}")

        if not ignore_version_check:
            valid, error = self._validate_astrbot_version_specifier(
                metadata.astrbot_version
            )
            if not valid:
                raise PluginVersionUnsupportedError(
                    error or "Unsupported AstrBot version"
                )
        metadata.root_dir_name = candidate.root_dir_name
        metadata.module_path = path
        metadata.reserved = candidate.reserved
        metadata.config, runner_config = self._load_plugin_config(candidate)
        logo = candidate.directory / self.logo_fname
        if candidate.external is None and logo.is_file():
            metadata.logo_path = str(logo)

        if candidate.runtime_kind is PluginRuntimeKind.SDK and metadata.activated:
            from .runtime.sdk import SDKPluginRuntime
            from .sdk_bridge.pool import RunnerPool

            if self._runner_pool is None:
                self._runner_pool = RunnerPool()
            runtime = SDKPluginRuntime(
                self.context,
                candidate,
                config_dir=Path(self.plugin_config_path),
                config=runner_config,
                reload_plugin=self._reload_from_plugin,
                inactive_tools=inactive_tools,
                supervisor=await self._runner_pool.for_plugin(candidate, runner_plan),
            )
        if path not in star_map:
            star_map[path] = metadata
            star_registry.append(metadata)

        if runtime is None:
            metadata.import_deferred = True
            return None
        deferred = bool(metadata.startup_state)
        try:
            self._runtimes[path] = runtime
            if command_configs and isinstance(runtime, InProcessPluginRuntime):
                apply_command_configs(path, command_configs)
            await runtime.start()
            self._apply_command_permissions(metadata, alter_cmd)
            if command_configs and candidate.runtime_kind is PluginRuntimeKind.SDK:
                apply_command_configs(path, command_configs)
            if deferred:
                self._check_plugin_dependencies(metadata)
                self._apply_tool_settings(settings or {}, inactive_tools, path)
                metadata.startup_state = None
            # Snapshot missed lifecycle notifications before another adapter or
            # Core itself can start. Only the newly ready plugin needs them.
            missed = []
            if deferred and isinstance(runtime, InProcessPluginRuntime):
                missed = runtime.missed_startup_hooks(self.core_started)
            await self._notify_lifecycle(EventType.OnPluginLoadedEvent, metadata)
            for handler in missed:
                try:
                    with (
                        plugin_scope(metadata.plugin_id),
                        self.context.service._lifecycle(),
                    ):
                        await handler.handler()
                except Exception:
                    logger.exception(
                        "Plugin startup hook failed: %s", handler.handler_full_name
                    )
        except BaseException:
            self._runtimes.pop(path, None)
            self.context.service._remove(metadata)
            try:
                await runtime.stop()
            except Exception:
                logger.exception("Failed to stop partially initialized plugin %s", path)
            raise
        return runtime

    @staticmethod
    def _apply_command_permissions(metadata: StarMetadata, alter_cmd: dict) -> None:
        """Apply saved command overrides to the newly bound handlers.

        Args:
            metadata: Owner of the registered commands.
            alter_cmd: Stored overrides by plugin and handler.
        """
        names = []
        for handler in star_handlers_registry.get_handlers_by_module_name(
            metadata.module_path
        ):
            names.append(handler.handler_full_name)
            override = alter_cmd.get(metadata.name, {}).get(handler.handler_name, {})
            permission = override.get("permission")
            if permission not in COMMAND_PERMISSION_TYPES:
                continue
            handler.set_command_permission(COMMAND_PERMISSION_TYPES[permission])
        metadata.star_handler_full_names = names

    def _load_plugin_config(
        self, candidate: PluginLoadCandidate
    ) -> tuple[AstrBotConfig | None, object]:
        """Load the dashboard configuration and any schema-less Runner payload.

        Args:
            candidate: The selected installation, including any external schema.

        Returns:
            Configuration for Core and corresponding values for the Runner.

        Raises:
            ValueError: The schema or embedded values are invalid.
            FileNotFoundError: The declared external schema does not exist.
        """
        config_dir = Path(self.plugin_config_path)
        config_path = config_dir / f"{candidate.root_dir_name}_config.json"
        schema_path = candidate.directory / self.conf_schema_fname
        if not schema_path.is_file():
            schema_path = candidate.directory / "_conf_schema.json"
        legacy_values = None
        if candidate.external is not None:
            external_schema_path = candidate.external.get("config_schema_path")
            if external_schema_path is not None:
                if (
                    not isinstance(external_schema_path, str)
                    or not external_schema_path
                ):
                    raise ValueError("config_schema_path must be a nonempty path")
                schema_path = config_dir / external_schema_path
                if not schema_path.is_file():
                    raise FileNotFoundError(schema_path)
            legacy_values = candidate.external.get("config")

        schema = None
        if schema_path.is_file():
            schema = self._load_plugin_config_schema(str(schema_path))
            if not isinstance(schema, dict):
                raise ValueError(
                    f"Plugin configuration schema must be an object: {schema_path}"
                )
        if legacy_values is not None and not config_path.exists():
            if schema is not None and not isinstance(legacy_values, dict):
                raise ValueError(
                    "A plugin configuration with a schema must be an object"
                )
            # Import previously embedded values only before the first save.
            config_dir.mkdir(parents=True, exist_ok=True)
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{config_path.name}.", suffix=".tmp", dir=config_dir
            )
            temporary = Path(temporary_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    json.dump(legacy_values, file, ensure_ascii=False, indent=2)
                temporary.replace(config_path)
            finally:
                temporary.unlink(missing_ok=True)

        if schema is not None:
            config = AstrBotConfig(config_path=str(config_path), schema=schema)
            return config, dict(config)
        if candidate.runtime_kind is PluginRuntimeKind.SDK and config_path.is_file():
            return None, json.loads(config_path.read_text(encoding="utf-8-sig"))
        return None, None

    def get_runtime_status(self, metadata: StarMetadata) -> dict:
        """Read runtime health without invoking any plugin code.

        Args:
            metadata: The installation being inspected.

        Returns:
            A snapshot limited to the matching runtime generation.
        """
        runtime = self._runtimes.get(metadata.module_path or "")
        if runtime is not None and runtime.metadata is metadata:
            return runtime.get_status()
        return metadata._activity.snapshot(
            metadata.runtime_kind, metadata.startup_state or "stopped"
        )

    def get_plugin_views(self, metadata: StarMetadata) -> PluginViews | None:
        """Get the active runtime's view source, if it serves its own files.

        Args:
            metadata: Registered installation requesting a page.

        Returns:
            The active view source or None for filesystem-backed views.
        """
        runtime = self._runtimes.get(metadata.module_path or "")
        if metadata.startup_state or not metadata.initialized:
            return None
        return runtime.views if runtime and runtime.metadata is metadata else None

    async def _reload_from_plugin(self, target: str) -> tuple[bool, str | None]:
        """Reject nested lifecycle calls before waiting on the manager lock.

        Args:
            target: Host-authorized plugin ID.

        Returns:
            Reload result and optional failure message.

        Raises:
            PermissionError: A lifecycle operation is already running.
        """
        if self._pm_lock.locked():
            raise PermissionError("Cannot reload during a plugin lifecycle operation")
        return await self.reload(authorized_plugin_id=target)

    async def _notify_lifecycle(
        self, event_type: EventType, metadata: StarMetadata
    ) -> None:
        """Notify active handlers in their own plugin and service scopes.

        Args:
            event_type: Load or unload event.
            metadata: Installation whose lifecycle changed.
        """
        for handler in star_handlers_registry.get_handlers_by_event_type(event_type):
            owner = star_map.get(handler.handler_module_path)
            try:
                call = PluginInvocation(
                    owner.plugin_id if owner else None, handler.handler_name, owner
                )
                with (
                    call,
                    call.scope(),
                    self.context.service._lifecycle(),
                ):
                    await handler.handler(metadata)
            except Exception:
                logger.exception(
                    "Plugin lifecycle hook failed: %s", handler.handler_full_name
                )

    async def _cleanup_plugin_optional_artifacts(
        self,
        *,
        root_dir_name: str,
        plugin_label: str,
        plugin_id: str | None = None,
        delete_config: bool,
        delete_data: bool,
        runtime_kind: PluginRuntimeKind = PluginRuntimeKind.IN_PROCESS,
        external: bool = False,
    ) -> None:
        from .sdk_bridge.venv import prune_plugin_venvs

        if not external:
            await asyncio.to_thread(prune_plugin_venvs, root_dir_name, [])
        elif plugin_id:
            # Disposable downloads are independent of the user's data choice.
            from .runtime.sdk import _asset_root
            from .sdk_bridge.resources import cleanup_plugin_resources

            try:
                await asyncio.to_thread(
                    cleanup_plugin_resources, _asset_root(), root_dir_name, plugin_id
                )
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Cannot remove resource cache for %s: %s", plugin_id, exc
                )
        if delete_config:
            config_file = os.path.join(
                self.plugin_config_path,
                f"{root_dir_name}_config.json",
            )
            if os.path.exists(config_file):
                try:
                    os.remove(config_file)
                    logger.info(
                        f"Deleted the configuration file for plugin {plugin_label}"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to delete the plugin configuration file "
                        f"({plugin_label}): {e!s}"
                    )

            try:
                prefix = f"data.plugins.{root_dir_name}"
                sdk_path = f"{_BRIDGE_MODULE_PREFIX}.{root_dir_name}"
                handlers = [
                    cfg.handler_full_name
                    for cfg in await db_helper.get_command_configs()
                    if cfg.module_path == sdk_path
                    or (
                        not external
                        and self._is_plugin_module_path(cfg.module_path, prefix)
                    )
                ]
                await db_helper.delete_command_configs(handlers)
            except Exception as exc:
                logger.warning(
                    "Failed to delete command settings for %s: %s", plugin_label, exc
                )

        if not delete_data:
            return

        if not external:
            installation = Path(self.plugin_store_path) / root_dir_name
            try:
                delete_plugin_data(
                    installation, plugin_id, sdk=runtime_kind == PluginRuntimeKind.SDK
                )
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Failed to remove plugin data for %s: %s", plugin_label, exc
                )

        if plugin_id and not any(star.plugin_id == plugin_id for star in star_registry):
            if runtime_kind == PluginRuntimeKind.SDK:
                try:
                    from .runtime.sdk import _asset_root
                    from .sdk_bridge.services.assets import AssetStore

                    AssetStore.cleanup_plugin_assets(_asset_root(), plugin_id)
                except (ImportError, OSError) as exc:
                    logger.warning(
                        "Failed to remove SDK assets for %s: %s", plugin_id, exc
                    )
            try:
                await sp.clear_async("plugin", plugin_id)
            except Exception as exc:
                logger.warning(
                    "Failed to clear plugin KV data (%s): %s", plugin_label, exc
                )

    def _track_failed_install_dir(
        self,
        *,
        dir_name: str,
        plugin_path: str,
        error: Exception,
    ) -> None:
        if (
            not dir_name
            or not plugin_path
            or not os.path.isdir(plugin_path)
            or dir_name in self.failed_plugin_dict
        ):
            return

        for star in self.context.get_all_stars():
            if star.root_dir_name == dir_name:
                return

        self.failed_plugin_dict[dir_name] = self._build_failed_plugin_record(
            root_dir_name=dir_name,
            plugin_dir_path=plugin_path,
            reserved=False,
            error=error,
            error_trace=traceback.format_exc(),
        )
        self._rebuild_failed_plugin_info()

    async def install_plugin(
        self,
        repo_url: str,
        proxy: str = "",
        ignore_version_check: bool = False,
        download_url: str = "",
        *,
        failed_dir_name: str | None = None,
        expected_plugin: StarMetadata | None = None,
        preview: bool = False,
    ):
        """Install or update a plugin from a repository URL.

        Args:
            repo_url: Plugin repository URL.
            proxy: Optional proxy prefix for repository downloads.
            ignore_version_check: Whether to bypass AstrBot version compatibility.
            download_url: Optional archive URL to download instead of the repository.
            failed_dir_name: Installed directory to repair when loading failed.
            expected_plugin: Installed plugin identity for a repository update.
            preview: Stage either runtime for confirmation without installing it.

        Returns:
            Plugin information or a staged package awaiting approval.

        Raises:
            Exception: If downloading, validation, or loading fails.
        """
        if not preview and failed_dir_name is None and expected_plugin is None:
            asyncio.create_task(Metric.upload(et="install_star", repo=repo_url))
        async with self._pm_lock:
            if expected_plugin is not None and (
                not expected_plugin.name
                or self.context.get_registered_star(expected_plugin.name)
                is not expected_plugin
            ):
                raise PluginDependencyError(
                    "The installed plugin changed before the update could start. Retry the update."
                )
            if failed_dir_name is not None:
                failed_record = self.failed_plugin_dict.get(failed_dir_name)
                if failed_record is None:
                    raise Exception("插件不存在于失败列表中。")
                if isinstance(failed_record, dict) and failed_record.get("reserved"):
                    raise Exception("该插件是 AstrBot 保留插件，无法更新。")

            temp_root = Path(get_astrbot_system_tmp_path())
            temp_root.mkdir(parents=True, exist_ok=True)
            # A killed clone can still have files held by a surviving helper, and a
            # staging teardown error here would replace the reason the install failed.
            with tempfile.TemporaryDirectory(
                dir=temp_root,
                prefix=".plugin-install-",
                ignore_cleanup_errors=True,
            ) as staging_dir:
                plugin_path = await self._updater.install(
                    repo_url,
                    proxy,
                    download_url=download_url,
                    target_dir=Path(staging_dir) / "plugin",
                )
                return await self._install_plugin_from_directory(
                    plugin_path,
                    ignore_version_check=ignore_version_check,
                    failed_dir_name=failed_dir_name,
                    expected_plugin=expected_plugin,
                    preview=preview,
                )

    async def inspect_plugin_repository(
        self,
        repo_url: str,
        proxy: str = "",
    ) -> dict[str, object]:
        """Inspect the important metadata exposed by a plugin repository.

        Args:
            repo_url: Supported plugin repository URL.
            proxy: Optional URL-prefix mirror.

        Returns:
            Validated plugin metadata for installation decisions.

        Raises:
            ValueError: If the repository is not a valid AstrBot plugin.
            Exception: If the repository provider cannot be reached.
        """
        return await self._updater.inspect_repository(repo_url, proxy)

    async def uninstall_plugin(
        self,
        plugin_name: str,
        delete_config: bool = False,
        delete_data: bool = False,
    ) -> None:
        """卸载指定的插件。

        Args:
            plugin_name (str): 要卸载的插件名称
            delete_config (bool): 是否删除插件配置文件和命令配置，默认为 False
            delete_data (bool): 是否删除插件数据，默认为 False

        Raises:
            Exception: 当插件不存在、是保留插件时，或删除插件文件夹失败时抛出异常

        """
        async with self._pm_lock:
            plugin = self.context.get_registered_star(plugin_name)
            if not plugin:
                raise Exception("插件不存在。")
            if plugin.reserved:
                raise Exception("该插件是 AstrBot 保留插件，无法卸载。")
            self._check_plugin_dependents(plugin)
            root_dir_name = plugin.root_dir_name
            if plugin.module_path is None or root_dir_name is None:
                raise Exception(f"插件 {plugin_name} 数据不完整，无法卸载。")
            if plugin._external:
                self._remove_external_slot(root_dir_name, plugin.plugin_id)

            # 终止插件
            try:
                await self._terminate_plugin(plugin)
            except Exception as e:
                logger.warning(traceback.format_exc())
                logger.warning(
                    f"Plugin {plugin_name} did not terminate cleanly: {e!s}. "
                    "This may cause resource leaks.",
                )

            # 从 star_registry 和 star_map 中删除
            await self._unbind_plugin(plugin_name, plugin.module_path)

            if not plugin._external:
                try:
                    remove_dir(str(Path(self.plugin_store_path) / root_dir_name))
                except Exception as e:
                    raise Exception(
                        f"移除插件成功，但是删除插件文件夹失败: {e!s}。您可以手动删除该文件夹，位于 addons/plugins/ 下。",
                    )

            await self._cleanup_plugin_optional_artifacts(
                root_dir_name=root_dir_name,
                plugin_label=plugin_name,
                plugin_id=plugin.plugin_id,
                runtime_kind=plugin.runtime_kind,
                external=plugin._external,
                delete_config=delete_config,
                delete_data=delete_data,
            )

    async def uninstall_failed_plugin(
        self,
        dir_name: str,
        delete_config: bool = False,
        delete_data: bool = False,
    ) -> None:
        """Remove an installation recorded in the failed plugin registry.

        Args:
            dir_name: Installation name to look up in the failure registry.
            delete_config: Also delete the plugin configuration.
            delete_data: Also delete persistent plugin data and preferences.

        Raises:
            ValueError: The stored name is not a single directory component.
            Exception: The installation is unknown, reserved, or cannot be removed.
        """
        async with self._pm_lock:
            # Use the request only for matching. Partial uninstalls may no longer
            # have a directory on disk, so the registry owns the installation name.
            for root_dir_name, failed_info in self.failed_plugin_dict.items():
                if root_dir_name == dir_name and failed_info:
                    break
            else:
                raise Exception(
                    format_plugin_error("not_found_in_failed_list"),
                )

            if isinstance(failed_info, dict) and failed_info.get("reserved"):
                raise Exception(
                    format_plugin_error("reserved_plugin_cannot_uninstall"),
                )

            if (
                not root_dir_name
                or root_dir_name in {".", ".."}
                or Path(root_dir_name).name != root_dir_name
                or "\\" in root_dir_name
            ):
                raise ValueError(f"Invalid plugin directory: {root_dir_name!r}")

            external = isinstance(failed_info, dict) and failed_info.get(
                "external", False
            )
            if external:
                self._remove_external_slot(root_dir_name, failed_info.get("plugin_id"))
            self._cleanup_plugin_state(root_dir_name)

            plugin_path = Path(self.plugin_store_path) / root_dir_name
            try:
                if not external:
                    plugin_path.lstat()
                    remove_dir(str(plugin_path))
            except FileNotFoundError:
                logger.debug(
                    "The plugin directory does not exist, indicating a partial "
                    "uninstall. Continuing to clean the failed-plugin record and "
                    "optional artifacts: %s",
                    plugin_path,
                )
            except Exception as e:
                raise Exception(
                    format_plugin_error(
                        "failed_plugin_dir_remove_error",
                        error=f"{e!s}",
                    ),
                )

            plugin_label = root_dir_name
            plugin_id = None
            runtime_kind = PluginRuntimeKind.IN_PROCESS
            if isinstance(failed_info, dict):
                if failed_info.get("runtime", {}).get("kind") == PluginRuntimeKind.SDK:
                    runtime_kind = PluginRuntimeKind.SDK
                plugin_label = (
                    failed_info.get("display_name")
                    or failed_info.get("name")
                    or root_dir_name
                )
                plugin_id = failed_info.get("plugin_id")

            await self._cleanup_plugin_optional_artifacts(
                root_dir_name=root_dir_name,
                plugin_label=plugin_label,
                plugin_id=plugin_id,
                external=external,
                runtime_kind=runtime_kind,
                delete_config=delete_config,
                delete_data=delete_data,
            )

            self.failed_plugin_dict.pop(root_dir_name, None)
            self._rebuild_failed_plugin_info()

    async def _unbind_plugin(self, plugin_name: str, plugin_module_path: str) -> None:
        """Forget an installation after its runtime has stopped.

        Args:
            plugin_name: Display name for diagnostics.
            plugin_module_path: Stable installation key.
        """
        metadata = star_map.pop(plugin_module_path, None)
        if metadata is None:
            return
        star_registry[:] = [entry for entry in star_registry if entry is not metadata]
        if metadata.runtime_kind is PluginRuntimeKind.IN_PROCESS:
            namespace = "astrbot.builtin_stars" if metadata.reserved else "data.plugins"
            package = (
                f"{namespace}.{metadata.root_dir_name}"
                if metadata.root_dir_name
                else plugin_module_path
            )
            InProcessPluginRuntime.unbind(package)
        logger.debug("Unbound plugin %s", plugin_name)

    async def update_plugin(
        self,
        plugin_name: str,
        proxy="",
        download_url: str = "",
        repo_url: str = "",
        *,
        failed_dir_name: str | None = None,
    ) -> dict | PendingPluginInstall | None:
        """Update and reload an installed plugin.

        Args:
            plugin_name: Registered plugin name.
            proxy: Optional URL-prefix mirror for archive downloads.
            download_url: Optional direct plugin archive URL.
            repo_url: Repository locator selected by the update source.
            failed_dir_name: Installed directory to repair when loading failed.

        Returns:
            Installation details or a staged SDK package awaiting approval.

        Raises:
            Exception: If the plugin does not exist, is reserved, or cannot be
                updated and reloaded.
        """
        if failed_dir_name is not None:
            return await self.install_plugin(
                repo_url,
                proxy,
                download_url=download_url,
                failed_dir_name=failed_dir_name,
            )

        plugin = self.context.get_registered_star(plugin_name)
        if not plugin:
            raise Exception("插件不存在。")
        if plugin.reserved:
            raise Exception("该插件是 AstrBot 保留插件，无法更新。")

        repo_url = repo_url or plugin.repo or ""
        if not repo_url and not download_url:
            raise ValueError(
                f"Plugin {plugin.name!r} does not specify an update source."
            )
        return await self.install_plugin(
            repo_url,
            proxy=proxy,
            download_url=download_url,
            expected_plugin=plugin,
        )

    async def turn_off_plugin(self, plugin_name: str) -> None:
        """Disable a plugin and make its tools unavailable without changing their settings."""
        async with self._pm_lock:
            plugin = self.context.get_registered_star(plugin_name)
            if not plugin:
                raise Exception("插件不存在。")
            self._check_plugin_dependents(plugin)

            # 调用插件的终止方法
            try:
                await self._terminate_plugin(plugin)
            except Exception as e:
                logger.warning(traceback.format_exc())
                logger.warning(
                    f"Plugin {plugin_name} did not terminate cleanly: {e!s}. "
                    "This may cause resource leaks.",
                )

            inactivated_plugins = await sp.global_get("inactivated_plugins", [])
            if (
                plugin.root_dir_name
                and not plugin.reserved
                and not plugin._external
                and plugin.name
                and plugin.author
            ):
                owners = await sp.global_get(DISABLED_PLUGIN_OWNERS, {})
                owners[plugin.root_dir_name] = plugin.plugin_id
                await sp.global_put(DISABLED_PLUGIN_OWNERS, owners)
            if plugin.module_path not in inactivated_plugins:
                await sp.global_put(
                    "inactivated_plugins", [*inactivated_plugins, plugin.module_path]
                )
            for func_tool in self._iter_plugin_llm_tools(plugin.module_path):
                func_tool.active = False

            plugin.activated = False

    async def _terminate_plugin(self, star_metadata: StarMetadata) -> None:
        """Stop a single runtime without deleting the installation on disable.

        Args:
            star_metadata: The registered plugin being stopped.
        """
        path = star_metadata.module_path or ""
        pending = self._pending_starts.get(path)
        if pending is not None and star_map.get(path) is star_metadata:
            if pending is asyncio.current_task():
                raise RuntimeError("A plugin cannot stop itself during startup.")
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        runtime = self._runtimes.get(path)
        if runtime is not None and runtime.metadata is not star_metadata:
            return
        star_metadata.initialized = False
        self.context.service._remove(star_metadata)
        if runtime is None:
            return
        self._runtimes.pop(path)
        try:
            await runtime.stop()
        finally:
            if star_metadata.activated:
                await self._notify_lifecycle(
                    EventType.OnPluginUnloadedEvent, star_metadata
                )

    async def turn_on_plugin(self, plugin_name: str) -> None:
        """Enable and load a plugin under the same lock as disable.

        Args:
            plugin_name: Registered plugin name.

        Raises:
            Exception: If the plugin is missing or fails to activate.
        """
        async with self._pm_lock:
            plugin = self.context.get_registered_star(plugin_name)
            if plugin is None or not plugin.module_path:
                raise Exception(f"插件 {plugin_name} 不存在。")
            if plugin.activated:
                return
            path = plugin.module_path
            if path in self._runtimes:
                await self._terminate_plugin(plugin)
            # A fresh import must not mutate the manifest we need for retries.
            if plugin.import_deferred or plugin.runtime_kind is PluginRuntimeKind.SDK:
                await self._unbind_plugin(plugin_name, path)
            try:
                success, error = await self.load(
                    specified_module_path=path, _activating=plugin
                )
                current = star_map.get(path)
                if not success or current is None or not current.activated:
                    raise Exception(error or f"插件 {plugin_name} 启用失败。")
            except BaseException:
                if path not in star_map:
                    plugin.activated = False
                    plugin.initialized = False
                    plugin.star_cls = None
                    star_map[path] = plugin
                    star_registry.append(plugin)
                    if plugin.root_dir_name:
                        self.failed_plugin_dict.pop(plugin.root_dir_name, None)
                        self._rebuild_failed_plugin_info()
                raise

    async def install_plugin_from_file(
        self,
        zip_file_path: str,
        ignore_version_check: bool = False,
        *,
        preview: bool = False,
    ):
        """Install an uploaded archive or replace the same installed plugin.

        Args:
            zip_file_path: Path to the uploaded plugin archive.
            ignore_version_check: Whether to bypass AstrBot version compatibility.
            preview: Stage either runtime for confirmation without installing it.

        Returns:
            Plugin information or a staged package awaiting approval.

        Raises:
            Exception: If validation, dependency installation, or loading fails.
        """
        async with self._pm_lock:
            temp_root = Path(get_astrbot_system_tmp_path())
            temp_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                dir=temp_root, prefix=".plugin-upload-"
            ) as staging_dir:
                plugin_path = Path(staging_dir) / "plugin"
                if not ignore_version_check:
                    inspection = self._updater.inspect_plugin_archive(zip_file_path)
                    is_valid, message = self._validate_astrbot_version_specifier(
                        inspection["metadata"].get("astrbot_version")
                    )
                    if not is_valid:
                        raise PluginVersionUnsupportedError(message)
                self._updater._extract_plugin_archive(zip_file_path, str(plugin_path))
                plugin_info = await self._install_plugin_from_directory(
                    str(plugin_path),
                    ignore_version_check=ignore_version_check,
                    preview=preview,
                )
            try:
                Path(zip_file_path).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Failed to delete the plugin archive: %s", exc)
            if isinstance(plugin_info, dict) and plugin_info.get("repo"):
                asyncio.create_task(
                    Metric.upload(et="install_star_f", repo=plugin_info["repo"])
                )
            return plugin_info

    async def confirm_plugin_install(
        self, pending: PendingPluginInstall
    ) -> dict | None:
        """Commit a reviewed package under the normal installation lock.

        Args:
            pending: Single-use package retained by the dashboard.

        Returns:
            Installed plugin details.

        Raises:
            PluginDependencyError: The package or installation changed.
        """
        async with self._pm_lock:
            if (
                await asyncio.to_thread(package_digest, pending.package)
                != pending.digest
            ):
                raise PluginDependencyError(
                    "Installation package changed. Start again."
                )
            return await self._install_plugin_from_directory(
                str(pending.package),
                failed_dir_name=pending.failed_dir_name,
                approved=pending,
            )

    async def _install_plugin_from_directory(
        self,
        plugin_path: str,
        ignore_version_check: bool = False,
        *,
        failed_dir_name: str | None = None,
        expected_plugin: StarMetadata | None = None,
        approved: PendingPluginInstall | None = None,
        preview: bool = False,
    ):
        """Install a staged plugin directory, restoring old code on update failure.

        The caller holds the plugin manager lock and owns the staging directory.
        Only failed first installs moved to a permanent directory are tracked.

        Args:
            plugin_path: Extracted or cloned plugin in a temporary directory.
            ignore_version_check: Whether to bypass AstrBot version compatibility.
            failed_dir_name: Existing failed plugin directory to replace in place.
            expected_plugin: Installed plugin identity for a repository update.
            approved: Original decision to revalidate before committing.
            preview: Stage either runtime for confirmation without installing it.

        Returns:
            Plugin information or a staged package awaiting approval.

        Raises:
            Exception: If validation, dependency installation, or loading fails.
        """
        desti_dir = plugin_path
        dir_name = Path(plugin_path).name
        track_failed_install = False
        prune_environments = False
        try:
            metadata_dir_name = self._get_plugin_dir_name_from_metadata(desti_dir)
            if approved and approved.previous:
                expected_plugin = self.context.get_registered_star(
                    approved.previous.name
                )
            plugin = expected_plugin or next(
                (
                    star
                    for star in self.context.get_all_stars()
                    if star.name == metadata_dir_name
                ),
                None,
            )
            target_dir_name = (
                plugin.root_dir_name
                if plugin and plugin.root_dir_name
                else metadata_dir_name
            )
            if plugin and plugin.reserved:
                raise Exception("该插件是 AstrBot 保留插件，无法更新。")
            if failed_dir_name is not None:
                if failed_dir_name not in self.failed_plugin_dict:
                    raise PluginDependencyError(
                        "The failed installation changed. Retry."
                    )
                # The recorded directory can differ from the package metadata name.
                if plugin or any(
                    star.root_dir_name == failed_dir_name and not star.reserved
                    for star in self.context.get_all_stars()
                ):
                    raise Exception("另一个已加载的插件与此更新冲突。")
                target_dir_name = failed_dir_name
            failed = self.failed_plugin_dict.get(target_dir_name)
            if (isinstance(failed, dict) and failed.get("external")) or any(
                item._external and item.root_dir_name == target_dir_name
                for item in self.context.get_all_stars()
            ):
                raise PluginDependencyError(
                    f"Installation name {target_dir_name!r} belongs to an external Runner."
                )
            target_plugin_path = Path(self.plugin_store_path) / target_dir_name
            metadata = self._load_plugin_metadata(desti_dir)
            if expected_plugin is not None and (
                not expected_plugin.root_dir_name
                or metadata is None
                or metadata.plugin_id != expected_plugin.plugin_id
                or not target_plugin_path.is_dir()
            ):
                raise PluginDependencyError(
                    f"Downloaded plugin does not match the installed plugin {expected_plugin.plugin_id!r}."
                )
            if plugin is not None:
                self._check_plugin_dependents(plugin, metadata)
                if metadata is not None and plugin.activated:
                    self._check_plugin_dependencies(metadata)
            if not ignore_version_check:
                if metadata:
                    is_valid, message = self._validate_astrbot_version_specifier(
                        metadata.astrbot_version
                    )
                    if not is_valid:
                        raise PluginVersionUnsupportedError(message)
            replacing = failed_dir_name is not None or target_plugin_path.exists()
            if replacing:
                # An ordinary install must confirm the identity of the directory it replaces.
                if (
                    target_plugin_path.is_symlink()
                    or not target_plugin_path.is_dir()
                    or (
                        failed_dir_name is None
                        and self._get_plugin_dir_name_from_metadata(
                            str(target_plugin_path)
                        )
                        != metadata_dir_name
                    )
                ):
                    raise Exception(
                        f"安装失败：目录 {target_plugin_path.name} 已存在。"
                    )

            if approved and (
                approved.previous is not plugin
                or approved.installation != target_dir_name
            ):
                raise PluginDependencyError("The installation changed. Start again.")

            sdk = (
                metadata is not None and metadata.runtime_kind is PluginRuntimeKind.SDK
            )
            if not sdk and (
                (plugin is not None and plugin.runtime_kind is PluginRuntimeKind.SDK)
                or (replacing and is_sdk_plugin_dir(target_plugin_path))
            ):
                raise PluginDependencyError(
                    "Cannot replace an SDK plugin with an in-process plugin."
                )
            config_path = (
                Path(self.plugin_config_path) / f"{target_dir_name}_config.json"
            )
            if sdk:
                assert metadata is not None
                if plugin and plugin.plugin_id != metadata.plugin_id:
                    raise PluginDependencyError(
                        "SDK plugin identity does not match the installed plugin."
                    )
                if target_plugin_path.is_symlink() or (plugin and not replacing):
                    raise PluginDependencyError("Expected a local plugin installation.")
            if sdk or preview or approved:
                if metadata is None:
                    raise PluginDependencyError("Missing plugin metadata.")
                metadata.root_dir_name = target_dir_name
                prune_environments = sdk and not preview
                pending = await review_plugin_install(
                    Path(self.plugin_config_path),
                    target_plugin_path,
                    Path(plugin_path),
                    metadata,
                    plugin,
                    failed_dir_name,
                    approved,
                    preview=preview,
                )
                if pending:
                    prune_environments = False
                    return pending

            if replacing:
                dir_name = target_plugin_path.name
                await self._ensure_plugin_requirements(desti_dir, dir_name)

                # Finish copying the backup before removing any installed files.
                # The system temporary directory may be on a different filesystem.
                backup_dir = Path(
                    tempfile.mkdtemp(
                        dir=get_astrbot_system_tmp_path(), prefix=".plugin-backup-"
                    )
                )
                backup_path = backup_dir / ("code" if sdk else dir_name)
                backup_complete = False
                keep_backup = False
                previous_failure = self.failed_plugin_dict.get(dir_name)
                previous_disabled = await sp.global_get("inactivated_plugins", None)
                try:
                    if plugin:
                        try:
                            await self._terminate_plugin(plugin)
                        except Exception:
                            logger.warning(
                                "Plugin %s did not terminate cleanly",
                                dir_name,
                                exc_info=True,
                            )
                    self._cleanup_plugin_state(dir_name)
                    shutil.copytree(target_plugin_path, backup_path, symlinks=True)
                    if sdk and config_path.is_file():
                        shutil.copy2(config_path, backup_dir / "config.json")
                    backup_complete = True
                    keep_backup = True
                    remove_dir(str(target_plugin_path))
                    shutil.move(desti_dir, str(target_plugin_path))
                    desti_dir = str(target_plugin_path)
                    success, error_message = await self.load(
                        specified_dir_name=dir_name,
                        ignore_version_check=ignore_version_check,
                    )
                    if not success or not any(
                        star.root_dir_name == dir_name
                        and not star.reserved
                        and (plugin is None or star.activated == plugin.activated)
                        and (not sdk or not star.activated or star.initialized)
                        for star in self.context.get_all_stars()
                    ):
                        raise Exception(error_message or f"更新插件 {dir_name} 失败。")
                    keep_backup = False
                except BaseException as install_error:
                    restored = False
                    try:
                        # A late failure may leave either runtime running. Stop it
                        # before removing its registrations and loading the backup.
                        for runtime in list(self._runtimes.values()):
                            replacement = runtime.metadata
                            if (
                                replacement.reserved
                                or replacement.root_dir_name != dir_name
                            ):
                                continue
                            try:
                                await self._terminate_plugin(replacement)
                            except Exception:
                                logger.exception(
                                    "Failed to stop replacement for %s", dir_name
                                )
                        self._cleanup_plugin_state(dir_name)
                        if backup_complete:
                            if target_plugin_path.exists():
                                remove_dir(str(target_plugin_path))
                            shutil.copytree(
                                backup_path, target_plugin_path, symlinks=True
                            )
                            if previous_disabled is not None:
                                await sp.global_put(
                                    "inactivated_plugins", previous_disabled
                                )
                            if sdk:
                                restore_sdk_config(
                                    backup_dir / "config.json", config_path
                                )
                        if failed_dir_name is not None:
                            # The restored files were already known to fail on load.
                            self.failed_plugin_dict[dir_name] = previous_failure
                            self._rebuild_failed_plugin_info()
                            keep_backup = False
                        else:
                            restored, restore_error = await self.load(
                                specified_dir_name=dir_name,
                                ignore_version_check=True,
                            )
                            if sdk and plugin:
                                restored_plugin = self.context.get_registered_star(
                                    plugin.name
                                )
                                restored = bool(
                                    restored
                                    and restored_plugin
                                    and restored_plugin.plugin_id == plugin.plugin_id
                                    and restored_plugin.root_dir_name == dir_name
                                    and restored_plugin.activated == plugin.activated
                                    and (
                                        not plugin.activated
                                        or restored_plugin.initialized
                                    )
                                )
                            if not restored:
                                logger.error(
                                    "Failed to reload restored plugin %s: %s",
                                    dir_name,
                                    restore_error,
                                )
                            else:
                                keep_backup = False
                                self.failed_plugin_dict.pop(dir_name, None)
                                self._rebuild_failed_plugin_info()
                    except Exception:
                        logger.exception(
                            "Failed to restore plugin %s; backup: %s",
                            dir_name,
                            backup_path,
                        )
                    if sdk and plugin and isinstance(install_error, Exception):
                        raise PluginInstallError(
                            "版本切换失败，已恢复原版本和配置。"
                            if restored
                            else "版本切换失败，未能自动恢复原版本。请查看日志和备份。"
                        ) from install_error
                    raise
                finally:
                    if not keep_backup:
                        try:
                            remove_dir(str(backup_dir))
                        except Exception:
                            logger.warning(
                                "Failed to remove plugin backup %s",
                                backup_dir,
                                exc_info=True,
                            )
                    else:
                        prune_environments = False
                        logger.warning(
                            "Retained plugin backup for recovery: %s", backup_path
                        )
            else:
                track_failed_install = True
                dir_name = target_plugin_path.name
                desti_dir = str(target_plugin_path)
                shutil.move(plugin_path, desti_dir)
                await self._ensure_plugin_requirements(desti_dir, dir_name)
                success, error_message = await self.load(
                    specified_dir_name=dir_name,
                    ignore_version_check=ignore_version_check,
                )
                if not success:
                    raise Exception(
                        error_message
                        or f"安装插件 {dir_name} 失败，请检查插件依赖或兼容性。"
                    )

            self.failed_plugin_dict.pop(dir_name, None)
            self._rebuild_failed_plugin_info()
            # Get the plugin metadata to return repo info
            plugin = self.context.get_registered_star(dir_name)
            if not plugin:
                # Try to find by other name if directory name doesn't match plugin name
                for star in self.context.get_all_stars():
                    if star.root_dir_name == dir_name:
                        plugin = star
                        break

            # Extract README.md content if exists
            readme_content = None
            readme_path = os.path.join(desti_dir, "README.md")
            if not os.path.exists(readme_path):
                readme_path = os.path.join(desti_dir, "readme.md")

            if os.path.exists(readme_path):
                try:
                    with open(readme_path, encoding="utf-8") as f:
                        readme_content = f.read()
                except Exception as e:
                    logger.warning(
                        f"Failed to read README.md for plugin {dir_name}: {e!s}"
                    )

            plugin_info = None
            if plugin:
                plugin_info = {
                    "repo": plugin.repo,
                    "readme": readme_content,
                    "name": plugin.name,
                }

            return plugin_info
        except Exception as e:
            if track_failed_install:
                self._track_failed_install_dir(
                    dir_name=dir_name,
                    plugin_path=desti_dir,
                    error=e,
                )
            logger.warning(
                f"Failed to install plugin {dir_name}; installation directory: "
                f"{desti_dir}",
            )
            raise
        finally:
            if prune_environments:
                from .sdk_bridge.venv import prune_plugin_venvs

                roots = [target_plugin_path] if target_plugin_path.is_dir() else []
                await asyncio.to_thread(prune_plugin_venvs, target_dir_name, roots)
