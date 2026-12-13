"""插件的重载、启停、安装、卸载等操作。"""

import asyncio
import contextlib
import functools
import inspect
import json
import keyword
import logging
import os
import shutil
import sys
import tempfile
import traceback
from collections.abc import Callable, Iterable
from copy import copy
from dataclasses import dataclass
from enum import Enum, auto
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from astrbot.core import (
    DependencyConflictError,
    db_helper,
    logger,
    pip_installer,
    sp,
)
from astrbot.core.agent.handoff import FunctionTool, HandoffTool
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.config.default import VERSION
from astrbot.core.platform.register import unregister_platform_adapters_by_module
from astrbot.core.provider.register import llm_tools
from astrbot.core.resource_settings import (
    SETTINGS_SCOPE,
    global_settings,
    legacy_setting,
    tool_ref,
    write_legacy_setting,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_path,
    get_astrbot_plugin_path,
    get_astrbot_system_tmp_path,
    get_astrbot_temp_path,
)
from astrbot.core.utils.io import remove_dir
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.requirements_utils import (
    MissingRequirementsPlan,
    plan_missing_requirements_install,
)

from . import StarMetadata
from .command_management import sync_command_configs
from .context import Context
from .error_messages import format_plugin_error
from .filter.permission import COMMAND_PERMISSION_TYPES, PermissionTypeFilter
from .sdk_plugin_metadata import is_sdk_plugin_dir
from .service_contract import discover_service_names
from .star import PluginContributor, PluginFunding, star_map, star_registry
from .star_handler import EventType, star_handlers_registry
from .updater import PLUGIN_METADATA_FILENAMES, _PluginUpdater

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


@dataclass(slots=True)
class _PluginLoadCandidate:
    module_name: str
    module_path: str
    root_dir_name: str
    directory: Path
    reserved: bool
    manifest: StarMetadata | None = None
    error: Exception | None = None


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
    *,
    plugin_label: str,
    requirements_path: str,
) -> None:
    install_plan = plan_missing_requirements_install(requirements_path)

    if install_plan is None:
        logger.info(
            f"Installing dependencies for plugin {plugin_label}; the missing-"
            "dependency precheck could not safely reduce the requirements, so "
            "the complete requirements file will be installed: "
            f"{requirements_path}"
        )
        await pip_installer.install(requirements_path=requirements_path)
        return

    if not install_plan.missing_names:
        logger.info(
            f"Dependencies for plugin {plugin_label} are already satisfied; "
            "skipping installation."
        )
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


class PluginManager:
    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        from .star_tools import StarTools

        self._updater = _PluginUpdater()

        self.context = context
        self.context._star_manager = self  # type: ignore
        StarTools.initialize(context)

        self.config = config
        self.plugin_store_path = get_astrbot_plugin_path()
        """存储插件的路径。即 data/plugins"""
        self.plugin_config_path = get_astrbot_config_path()
        """存储插件配置的路径。data/config"""
        self.reserved_plugin_path = os.path.join(
            get_astrbot_path(), "astrbot", "builtin_stars"
        )
        """保留插件的路径。在 astrbot/builtin_stars 目录下"""
        self.conf_schema_fname = "_conf_schema.json"
        self.logo_fname = "logo.png"
        """插件配置 Schema 文件名"""
        self._pm_lock = asyncio.Lock()
        """StarManager操作互斥锁"""

        self.failed_plugin_dict = {}
        """加载失败插件的信息，用于后续可能的热重载"""

        self._sdk_plugin_manager = None
        """新版 SDK 插件管理器（懒加载，未安装 astrbot-sdk 时保持为 None）"""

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

    @staticmethod
    def _get_classes(arg: ModuleType):
        """获取指定模块（可以理解为一个 python 文件）下所有的类"""
        classes = []
        clsmembers = inspect.getmembers(arg, inspect.isclass)
        for name, _ in clsmembers:
            if name.lower().endswith("plugin") or name.lower() == "main":
                classes.append(name)
                break
        return classes

    @staticmethod
    def _get_modules(path):
        modules = []

        dirs = os.listdir(path)
        # 遍历文件夹，找到 main.py 或者和文件夹同名的文件
        for d in dirs:
            # Staged installs and rollback backups are not discoverable plugins.
            if d.startswith((".plugin-install-", ".plugin-upload-", ".plugin-backup-")):
                continue
            if os.path.isdir(os.path.join(path, d)):
                if is_sdk_plugin_dir(os.path.join(path, d)):
                    continue
                if os.path.exists(os.path.join(path, d, "main.py")):
                    module_str = "main"
                elif os.path.exists(os.path.join(path, d, d + ".py")):
                    module_str = d
                else:
                    logger.info(
                        f"Plugin {d} has neither main.py nor {d}.py; skipping it."
                    )
                    continue
                if os.path.exists(os.path.join(path, d, "main.py")) or os.path.exists(
                    os.path.join(path, d, d + ".py"),
                ):
                    modules.append(
                        {
                            "pname": d,
                            "module": module_str,
                            "module_path": os.path.join(path, d, module_str),
                        },
                    )
        return modules

    def _get_plugin_modules(self) -> list[dict]:
        plugins = []
        if os.path.exists(self.plugin_store_path):
            plugins.extend(self._get_modules(self.plugin_store_path))
        if os.path.exists(self.reserved_plugin_path):
            _p = self._get_modules(self.reserved_plugin_path)
            for p in _p:
                p["reserved"] = True
            plugins.extend(_p)
        return plugins

    def _plan_plugin_loads(
        self,
        modules: list[dict],
        module_path: str | None,
        dir_name: str | None,
        is_disabled: Callable[[str, str], bool],
    ) -> list[_PluginLoadCandidate]:
        """Read manifests before importing plugins and order their initialization.

        Args:
            modules: Discovered plugin entry points.
            module_path: Restrict loading to this module path, if provided.
            dir_name: Restrict loading to this installation directory, if provided.
            is_disabled: Current plugin activation check.

        Returns:
            Ordered load candidates, followed by candidates blocked by cycles.
        """
        candidates: dict[str, _PluginLoadCandidate] = {}
        by_id: dict[str, list[str]] = {}
        order = TopologicalSorter[str]()
        for module in modules:
            name = module["pname"]
            entry = module["module"]
            reserved = module.get("reserved", False)
            namespace = "astrbot.builtin_stars" if reserved else "data.plugins"
            path = (
                f"sdk_bridge.{name}"
                if module.get("sdk")
                else f"{namespace}.{name}.{entry}"
            )
            if (module_path and module_path != path) or (dir_name and dir_name != name):
                continue
            directory = (
                Path(self.reserved_plugin_path if reserved else self.plugin_store_path)
                / name
            )
            candidate = _PluginLoadCandidate(entry, path, name, directory, reserved)
            candidates[path] = candidate
            order.add(path)
            try:
                if "external" in module:
                    candidate.manifest = self._load_plugin_metadata(
                        str(directory), external=module["external"]
                    )
                else:
                    candidate.manifest = self._load_plugin_metadata(
                        plugin_path=str(directory)
                    )
            except Exception as exc:
                candidate.error = exc
            if candidate.manifest and not is_disabled(
                path, candidate.manifest.plugin_id
            ):
                by_id.setdefault(candidate.manifest.plugin_id, []).append(path)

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
        for p in to_update:
            plugin_path = os.path.join(plugin_dir, p)
            await self._ensure_plugin_requirements(plugin_path, p)
        return True

    async def _ensure_plugin_requirements(
        self,
        plugin_dir_path: str,
        plugin_label: str,
    ) -> None:
        requirements_path = os.path.join(plugin_dir_path, "requirements.txt")
        if not os.path.exists(requirements_path):
            return

        try:
            await _install_requirements_with_precheck(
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
    def _resolve_import_dependency_recovery_state(
        requirements_path: str,
        *,
        reserved: bool,
    ) -> ImportDependencyRecoveryState:
        if reserved or not os.path.exists(requirements_path):
            return ImportDependencyRecoveryState(ImportDependencyRecoveryMode.DISABLED)

        install_plan = plan_missing_requirements_install(requirements_path)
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

    @staticmethod
    def _try_import_from_installed_dependencies(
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
            pip_installer.prefer_installed_dependencies(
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
        recovery_state = self._resolve_import_dependency_recovery_state(
            requirements_path,
            reserved=reserved,
        )

        if recovery_state.mode is ImportDependencyRecoveryMode.PRELOAD_AND_RECOVER:
            try:
                async with pip_installer.install_import_guard():
                    pip_installer.prefer_installed_dependencies(
                        requirements_path=requirements_path
                    )
            except Exception as preload_exc:
                logger.info(
                    f"Plugin {root_dir_name} could not preload installed "
                    f"dependencies; continuing with a normal import: {preload_exc!s}"
                )

        try:
            async with pip_installer.install_import_guard():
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
                async with pip_installer.install_import_guard():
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
                recovery_state.mode is ImportDependencyRecoveryMode.REINSTALL_ON_FAILURE
            ):
                assert recovery_state.install_plan is not None
                logger.info(
                    "The precheck for plugin %s found version mismatches; skipping "
                    "recovery from installed dependencies: %s",
                    root_dir_name,
                    sorted(recovery_state.install_plan.version_mismatch_names),
                )

            await self._check_plugin_dept_update(target_plugin=root_dir_name)
            async with pip_installer.install_import_guard():
                return __import__(path, fromlist=[module_str])

    @staticmethod
    def _load_plugin_metadata(
        plugin_path: str, plugin_obj=None, *, external: dict | None = None
    ) -> StarMetadata | None:
        """Load plugin metadata from metadata.yaml or metadata.yml.

        Args:
            plugin_path: Plugin directory path.
            plugin_obj: Deprecated compatibility argument; ignored.
            external: Host-owned metadata for a remote SDK installation.

        Returns:
            Loaded plugin metadata, or None if no metadata file exists.
        """
        del plugin_obj
        metadata = None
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

        metadata_path = next(
            (
                plugin_root / filename
                for filename in PLUGIN_METADATA_FILENAMES
                if (plugin_root / filename).exists()
            ),
            None,
        )
        if metadata_path and external is None:
            metadata_label = metadata_path.name
            with metadata_path.open(encoding="utf-8") as f:
                metadata = yaml.safe_load(f)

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

            try:
                raw_views = metadata.get("views", metadata.get("pages", []))
                if (
                    isinstance(metadata.get("runtime"), dict)
                    and metadata["runtime"].get("api") == "sdk"
                ):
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
    def _get_plugin_related_modules(
        plugin_root_dir: str,
        is_reserved: bool = False,
    ) -> list[str]:
        """获取与指定插件相关的所有已加载模块名

        根据插件根目录名和是否为保留插件，从 sys.modules 中筛选出相关的模块名

        Args:
            plugin_root_dir: 插件根目录名
            is_reserved: 是否是保留插件，影响模块路径前缀

        Returns:
            list[str]: 与该插件相关的模块名列表

        """
        prefix = "astrbot.builtin_stars." if is_reserved else "data.plugins."
        module_prefix = f"{prefix}{plugin_root_dir}"
        return [
            key
            for key in list(sys.modules.keys())
            if PluginManager._is_plugin_module_path(key, module_prefix)
        ]

    @staticmethod
    def _is_plugin_module_path(module_path: str | None, module_prefix: str) -> bool:
        return bool(
            module_path
            and (
                module_path == module_prefix
                or module_path.startswith(f"{module_prefix}.")
            )
        )

    def _purge_modules(
        self,
        module_patterns: list[str] | None = None,
        root_dir_name: str | None = None,
        is_reserved: bool = False,
    ) -> None:
        """从 sys.modules 中移除指定的模块

        可以基于模块名模式或插件目录名移除模块，用于清理插件相关的模块缓存

        Args:
            module_patterns: 要移除的模块名模式列表（例如 ["data.plugins", "astrbot.builtin_stars"]）
            root_dir_name: 插件根目录名，用于移除与该插件相关的所有模块
            is_reserved: 插件是否为保留插件（影响模块路径前缀）

        """
        if module_patterns:
            for pattern in module_patterns:
                for key in list(sys.modules.keys()):
                    if key.startswith(pattern):
                        del sys.modules[key]
                        logger.debug(f"Removed module {key}")

        if root_dir_name:
            for module_name in self._get_plugin_related_modules(
                root_dir_name,
                is_reserved,
            ):
                try:
                    del sys.modules[module_name]
                    logger.debug(f"Removed module {module_name}")
                except KeyError:
                    logger.warning(f"Module {module_name} is not loaded")

    def _cleanup_plugin_state(self, dir_name: str, is_reserved: bool = False) -> None:
        plugin_root_name = "astrbot.builtin_stars." if is_reserved else "data.plugins."
        module_prefix = f"{plugin_root_name}{dir_name}"

        # 清理 sys.modules
        for key in list(sys.modules.keys()):
            if self._is_plugin_module_path(key, module_prefix):
                logger.info(f"Removed module {key} from plugin {dir_name}")
                del sys.modules[key]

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

        # 清理 handlers
        for handler in list(star_handlers_registry):
            if self._is_plugin_module_path(handler.handler_module_path, module_prefix):
                star_handlers_registry.remove(handler)
                logger.info(f"Removed handler: {handler.handler_name}")

        # 清理工具
        for tool in list(llm_tools.func_list):
            handler_module_path = getattr(tool, "handler_module_path", None)
            if self._is_plugin_module_path(handler_module_path, module_prefix):
                llm_tools.func_list.remove(tool)
                logger.info(f"Removed tool: {tool.name}")

        for adapter_name in unregister_platform_adapters_by_module(module_prefix):
            logger.info(f"Removed platform adapter: {adapter_name}")

    def _build_failed_plugin_record(
        self,
        *,
        root_dir_name: str,
        plugin_dir_path: str,
        reserved: bool,
        error: BaseException | str,
        error_trace: str,
    ) -> dict:
        record: dict = {
            "name": root_dir_name,
            "error": str(error),
            "traceback": error_trace,
            "reserved": reserved,
        }
        try:
            metadata = self._load_plugin_metadata(plugin_path=plugin_dir_path)
            if metadata:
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
    def _iter_concrete_llm_tools(func_tool: FunctionTool) -> Iterable[FunctionTool]:
        """Return concrete function tools that may belong to a plugin.

        Args:
            func_tool: A registered function tool, possibly a handoff tool.

        Returns:
            The concrete function tools to inspect for plugin ownership.
        """
        if isinstance(func_tool, HandoffTool):
            agent = getattr(func_tool, "agent", None)
            tools = getattr(agent, "tools", None) if agent else None
            for tool in tools or []:
                if isinstance(tool, FunctionTool):
                    yield tool
            return
        yield func_tool

    @staticmethod
    def _is_plugin_llm_tool(
        func_tool: FunctionTool,
        plugin_module_path: str | None,
    ) -> bool:
        """Check whether a function tool belongs to a plugin module.

        Args:
            func_tool: Function tool to inspect.
            plugin_module_path: Plugin module path.

        Returns:
            Whether the tool belongs to the plugin module.
        """
        module_path = getattr(func_tool, "handler_module_path", None)
        return bool(
            plugin_module_path
            and module_path
            and (
                module_path == plugin_module_path
                or module_path.startswith(f"{plugin_module_path}.")
            )
            and not module_path.endswith(("astrbot.builtin_stars", "data.plugins"))
        )

    @classmethod
    def _iter_plugin_llm_tools(
        cls,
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
            for concrete_tool in cls._iter_concrete_llm_tools(func_tool):
                if cls._is_plugin_llm_tool(concrete_tool, plugin_module_path):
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

    async def reload_failed_plugin(self, dir_name):
        """
        重新加载未注册（加载失败）的插件
        Args:
            dir_name (str): 要重载的特定插件名称。
        Returns:
            tuple: 返回 load() 方法的结果，包含 (success, error_message)
                - success (bool): 重载是否成功
                - error_message (str|None): 错误信息，成功时为 None
        """

        async with self._pm_lock:
            if dir_name not in self.failed_plugin_dict:
                return False, "插件不存在于失败列表中"

            self._cleanup_plugin_state(dir_name)

            plugin_path = os.path.join(self.plugin_store_path, dir_name)
            await self._ensure_plugin_requirements(plugin_path, dir_name)

            success, error = await self.load(specified_dir_name=dir_name)
            if success:
                self.failed_plugin_dict.pop(dir_name, None)
                self._rebuild_failed_plugin_info()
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
    ) -> tuple[bool, str | None]:
        """重新加载插件

        Args:
            specified_plugin_name (str, optional): 要重载的特定插件名称。
                                                 如果为 None，则重载所有插件。
            config_only: Apply saved settings in place for an SDK Runner.
            authorized_plugin_id: Restrict a delegated reload to one installed plugin.
            load_if_missing: Allow a first load from a matching third-party directory.

        Returns:
            tuple: 返回 load() 方法的结果，包含 (success, error_message)
                - success (bool): 重载是否成功
                - error_message (str|None): 错误信息，成功时为 None

        """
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
                    store = Path(self.plugin_store_path).resolve()
                    plugin_dir = next(
                        (
                            directory
                            for directory in store.iterdir()
                            if directory.name == name
                        ),
                        None,
                    )
                    if (
                        plugin_dir is None
                        or not plugin_dir.is_dir()
                        or plugin_dir.resolve() != plugin_dir
                    ):
                        return False, f"Plugin {name} was not found in data/plugins."
                    metadata = self._load_plugin_metadata(str(plugin_dir))
                except Exception as exc:
                    return False, str(exc)
                if metadata is None or metadata.name != name:
                    return (
                        False,
                        f"Metadata name must match the plugin directory {name}.",
                    )

                entry = (
                    "main" if (plugin_dir / "main.py").is_file() else plugin_dir.name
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
                # 重载所有插件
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
                if (
                    config_only
                    and smd is not None
                    and specified_module_path.startswith("sdk_bridge.")
                    and self._sdk_plugin_manager is not None
                    and smd.config is not None
                ):
                    bridge = self._sdk_plugin_manager.bridges.get(smd.root_dir_name)
                    if bridge is not None:
                        await bridge.reconfigure(smd.config)
                        return True, None
                if smd:
                    store = (
                        self.reserved_plugin_path
                        if smd.reserved
                        else self.plugin_store_path
                    )
                    replacement = None
                    if (
                        smd.root_dir_name
                        and specified_module_path.startswith("sdk_bridge.")
                        and not (Path(store) / smd.root_dir_name).is_dir()
                    ):
                        config_path = (
                            Path(get_astrbot_config_path()) / "sdk_bridge_external.json"
                        )
                        try:
                            specs = json.loads(config_path.read_text(encoding="utf-8"))[
                                "plugins"
                            ]
                            spec = next(
                                item
                                for item in specs
                                if item["name"] == smd.root_dir_name
                            )
                            replacement = self._load_plugin_metadata(
                                str(Path(store) / smd.root_dir_name), external=spec
                            )
                        except (
                            ValueError,
                            TypeError,
                            KeyError,
                            OSError,
                            StopIteration,
                        ):
                            return (
                                False,
                                "External plugin configuration is unavailable.",
                            )
                    elif smd.root_dir_name:
                        try:
                            replacement = self._load_plugin_metadata(
                                plugin_path=str(Path(store) / smd.root_dir_name)
                            )
                        except PluginDependencyError as exc:
                            return False, str(exc)
                        except Exception:
                            # Load retains the legacy fallback for non-dependency metadata errors.
                            pass
                    if authorized_plugin_id is not None and (
                        replacement is None
                        or replacement.plugin_id != authorized_plugin_id
                    ):
                        return False, "The installed plugin identity has changed."
                    try:
                        self._check_plugin_dependents(smd, replacement)
                        if replacement and smd.activated:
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
                        smd.activated or specified_module_path.startswith("sdk_bridge.")
                    ):
                        await self._unbind_plugin(smd.name, specified_module_path)

            result = await self.load(specified_module_path)
            if authorized_plugin_id is not None and result[0]:
                loaded = star_map.get(specified_module_path)
                if (
                    not loaded
                    or not loaded.initialized
                    or loaded.plugin_id != authorized_plugin_id
                ):
                    return False, "The requested plugin did not restart."
            return result

    async def load(
        self,
        specified_module_path=None,
        specified_dir_name=None,
        ignore_version_check: bool = False,
    ):
        """载入插件。
        当 specified_module_path 或者 specified_dir_name 不为 None 时，只载入指定的插件。

        Args:
            specified_module_path (str, optional): 指定要加载的插件模块路径。例如: "data.plugins.my_plugin.main"
            specified_dir_name (str, optional): 指定要加载的插件目录名。例如: "my_plugin"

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
        inactivated_plugins = set(stored_inactive_plugins or recovered_plugins or [])

        def is_plugin_disabled(path: str, plugin_id: str) -> bool:
            """Apply a previous build's plugin switch before instantiating it.

            Args:
                path: Module path used by the original plugin switch list.
                plugin_id: Plugin identifier used by the previous build.

            Returns:
                Whether the plugin should remain disabled.
            """
            enabled = recovered_switches.get(plugin_id)
            if enabled is True:
                inactivated_plugins.discard(path)
            elif enabled is False:
                inactivated_plugins.add(path)
            return path in inactivated_plugins

        plugin_modules = self._get_plugin_modules()
        if plugin_modules is None:
            return False, "未找到任何插件模块"

        has_load_error = False
        plugin_modules = list(plugin_modules)
        store = Path(self.plugin_store_path)
        if store.is_dir():
            plugin_modules.extend(
                {"pname": entry.name, "module": "", "sdk": True}
                for entry in store.iterdir()
                if not entry.name.startswith(
                    (".plugin-install-", ".plugin-upload-", ".plugin-backup-")
                )
                and is_sdk_plugin_dir(entry)
            )
        external_names = set()
        external_path = Path(get_astrbot_config_path()) / "sdk_bridge_external.json"
        if external_path.is_file():
            try:
                installations = {module["pname"] for module in plugin_modules}
                for spec in json.loads(external_path.read_text(encoding="utf-8")).get(
                    "plugins", []
                ):
                    name = spec["name"]
                    if (
                        not name
                        or name in {".", ".."}
                        or "/" in name
                        or "\\" in name
                        or name in installations
                    ):
                        raise ValueError(
                            f"Invalid or duplicate external plugin: {name!r}"
                        )
                    installations.add(name)
                    external_names.add(name)
                    plugin_modules.append(
                        {"pname": name, "module": "", "sdk": True, "external": spec}
                    )
            except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
                logger.error("Invalid external SDK configuration: %s", exc)
                has_load_error = True

        candidates = self._plan_plugin_loads(
            plugin_modules,
            specified_module_path,
            specified_dir_name,
            is_plugin_disabled,
        )
        activated_deferred_plugin = False
        for candidate in candidates:
            root_dir_name = candidate.root_dir_name
            reserved = candidate.reserved
            path = candidate.module_path
            plugin_dir_path = str(candidate.directory)
            metadata_yaml = candidate.manifest
            plugin_logger = logging.LoggerAdapter(
                logger, {"plugin_name": root_dir_name}
            )
            previous = star_map.get(path)
            deferred = previous is not None and previous.import_deferred
            # Keep a clean manifest for retries if registration or initialization fails.
            deferred_snapshot = (
                copy(previous) if deferred and path not in inactivated_plugins else None
            )
            try:
                if isinstance(candidate.error, PluginDependencyError):
                    raise candidate.error
                if metadata_yaml and path not in inactivated_plugins:
                    self._check_plugin_dependencies(metadata_yaml)
                plugin_logger.info("Loading plugin %s ...", root_dir_name)
                if path.startswith("sdk_bridge."):
                    if candidate.error:
                        raise candidate.error
                    if metadata_yaml and path in inactivated_plugins:
                        metadata_yaml.module_path = path
                        metadata_yaml.root_dir_name = root_dir_name
                        metadata_yaml.activated = False
                        star_map[path] = metadata_yaml
                        star_registry.append(metadata_yaml)
                    elif root_dir_name in external_names:
                        has_load_error |= await self._load_external_sdk_plugins(
                            root_dir_name
                        )
                    else:
                        has_load_error |= await self._load_sdk_plugins([root_dir_name])
                    continue

                module = None
                if (
                    metadata_yaml is None
                    or path not in inactivated_plugins
                    or (previous is not None and not deferred)
                ):
                    plugin_logger.info("Loading plugin %s ...", root_dir_name)
                    module = await self._import_plugin_with_dependency_recovery(
                        path=path,
                        module_str=candidate.module_name,
                        root_dir_name=root_dir_name,
                        requirements_path=str(candidate.directory / "requirements.txt"),
                        reserved=reserved,
                    )

                # Star subclasses populate the existing entry during import. A legacy
                # Main class needs normal discovery, just like a fresh import.
                if deferred and (module is None or not star_map[path].star_cls_type):
                    star_registry.remove(star_map.pop(path))

                # 检查 _conf_schema.json
                plugin_config = None
                plugin_schema_path = os.path.join(
                    plugin_dir_path,
                    self.conf_schema_fname,
                )
                if os.path.exists(plugin_schema_path):
                    # 加载插件配置
                    plugin_config = AstrBotConfig(
                        config_path=os.path.join(
                            self.plugin_config_path,
                            f"{root_dir_name}_config.json",
                        ),
                        schema=self._load_plugin_config_schema(plugin_schema_path),
                    )
                logo_path = os.path.join(plugin_dir_path, self.logo_fname)

                if path in star_map:
                    # 通过 __init__subclass__ 注册插件
                    metadata = star_map[path]

                    if metadata_yaml:
                        metadata.name = metadata_yaml.name
                        metadata.author = metadata_yaml.author
                        metadata.contributors = metadata_yaml.contributors
                        metadata.links = metadata_yaml.links
                        metadata.desc = metadata_yaml.desc
                        metadata.short_desc = metadata_yaml.short_desc
                        metadata.version = metadata_yaml.version
                        metadata.repo = metadata_yaml.repo
                        metadata.display_name = metadata_yaml.display_name
                        metadata.support_platforms = metadata_yaml.support_platforms
                        metadata.astrbot_version = metadata_yaml.astrbot_version
                        metadata.views = metadata_yaml.views
                        metadata.services = metadata_yaml.services
                        metadata.i18n = metadata_yaml.i18n
                        metadata.dependencies = metadata_yaml.dependencies
                    elif candidate.error:
                        plugin_logger.warning(
                            f"Failed to load metadata for plugin {root_dir_name}: "
                            f"{candidate.error!s}. Using default metadata.",
                        )

                    plugin_logger = logging.LoggerAdapter(
                        logger, {"plugin_name": metadata.name or root_dir_name}
                    )

                    if not ignore_version_check:
                        is_valid, error_message = (
                            self._validate_astrbot_version_specifier(
                                metadata.astrbot_version,
                            )
                        )
                        if not is_valid:
                            raise PluginVersionUnsupportedError(
                                error_message
                                or "The plugin does not support the current AstrBot version."
                            )

                    plugin_logger.info(metadata)
                    metadata.config = plugin_config
                    plugin_id = metadata.plugin_id
                    plugin_disabled = is_plugin_disabled(path, plugin_id)

                    # inject class attributes before instantiation so __init__ can read them
                    if metadata.star_cls_type:
                        p_author, p_name = plugin_id.split("/")
                        setattr(metadata.star_cls_type, "name", p_name)
                        setattr(metadata.star_cls_type, "author", p_author)
                        setattr(metadata.star_cls_type, "plugin_id", plugin_id)

                    if not plugin_disabled:
                        # 只有没有禁用插件时才实例化插件类
                        with plugin_scope(plugin_id):
                            if plugin_config and metadata.star_cls_type:
                                try:
                                    metadata.star_cls = metadata.star_cls_type(
                                        context=self.context,
                                        config=plugin_config,
                                    )
                                except TypeError as _:
                                    metadata.star_cls = metadata.star_cls_type(
                                        context=self.context,
                                    )
                            elif metadata.star_cls_type:
                                metadata.star_cls = metadata.star_cls_type(
                                    context=self.context,
                                )

                        if metadata.star_cls:
                            setattr(metadata.star_cls, "name", p_name)
                            setattr(metadata.star_cls, "author", p_author)
                            setattr(metadata.star_cls, "plugin_id", plugin_id)
                    else:
                        metadata.star_cls = None
                        plugin_logger.info("Plugin %s is disabled.", metadata.name)

                    metadata.module = module
                    metadata.root_dir_name = root_dir_name
                    metadata.reserved = reserved

                    assert metadata.module_path is not None, (
                        f"插件 {metadata.name} 的模块路径为空。"
                    )

                    # Restore decorator-registered callables before binding the current
                    # instance so repeated loads cannot stack stale plugin instances.
                    related_handlers = (
                        star_handlers_registry.get_handlers_by_module_name(
                            metadata.module_path,
                        )
                    )
                    for handler in related_handlers:
                        raw_handler = (
                            handler.handler.func
                            if isinstance(handler.handler, functools.partial)
                            else handler.handler
                        )
                        handler.handler = raw_handler
                        if not plugin_disabled and metadata.star_cls is not None:
                            handler.handler = functools.partial(
                                raw_handler,
                                metadata.star_cls,
                            )

                    # resolve_view() below reads `activated` to decide whether the
                    # plugin is available, but that flag is only refreshed from
                    # `inactivated_plugins` further down in this function. Sync it
                    # first, otherwise the "disable then enable" path still sees the
                    # previous False and rejects the view as unavailable.
                    metadata.activated = not plugin_disabled

                    if not plugin_disabled and metadata.star_cls is not None:
                        from astrbot.core.platform.sources.webchat.message_parts_helper import (
                            resolve_view,
                        )
                        from astrbot.core.star.filter.ui_action import UIActionFilter

                        action_filters = [
                            item
                            for handler in related_handlers
                            for item in handler.event_filters
                            if isinstance(item, UIActionFilter)
                        ]
                        for spec in metadata.views:
                            if spec.target == "plugin_page":
                                resolve_view(
                                    metadata.module_path, spec.name, target=spec.target
                                )
                            for action in spec.actions:
                                if not any(
                                    item.action_id in (None, action)
                                    for item in action_filters
                                ):
                                    raise ValueError(
                                        f"No UI handler registered for {action}."
                                    )

                    # Apply the same idempotent binding lifecycle to LLM tools.
                    for func_tool in llm_tools.func_list:
                        for ft in self._iter_concrete_llm_tools(func_tool):
                            if ft.handler and (
                                getattr(ft.handler, "__module__", None)
                                == metadata.module_path
                                or (
                                    isinstance(ft.handler, functools.partial)
                                    and ft.handler_module_path == metadata.module_path
                                )
                            ):
                                raw_handler = (
                                    ft.handler.func
                                    if isinstance(ft.handler, functools.partial)
                                    else ft.handler
                                )
                                ft.handler_module_path = metadata.module_path
                                ft.handler = raw_handler
                                if (
                                    not plugin_disabled
                                    and metadata.star_cls is not None
                                ):
                                    ft.handler = functools.partial(
                                        raw_handler,
                                        metadata.star_cls,
                                    )
                            if self._is_plugin_llm_tool(ft, metadata.module_path):
                                ft.active = (
                                    not plugin_disabled
                                    and ft.name not in inactivated_llm_tools
                                )

                else:
                    # Legacy plugins do not register a Star subclass on import.
                    plugin_cls = None
                    if module is not None:
                        classes = self._get_classes(module)
                        if not classes:
                            raise Exception(
                                f"插件 {root_dir_name} 未通过 Star 注册，也没有找到旧版插件类。"
                                "请确认插件主类继承 astrbot.api.star.Star，或类名以 Plugin 结尾 / 命名为 Main。",
                            )
                        plugin_cls = getattr(module, classes[0])
                    obj = None
                    if candidate.error is not None:
                        raise candidate.error
                    metadata = metadata_yaml
                    if metadata is None:
                        raise Exception(f"无法找到插件 {plugin_dir_path} 的元数据。")
                    plugin_disabled = is_plugin_disabled(path, metadata.plugin_id)

                    if not plugin_disabled and plugin_cls is not None:
                        with plugin_scope(metadata.plugin_id):
                            if plugin_config:
                                try:
                                    obj = plugin_cls(
                                        context=self.context, config=plugin_config
                                    )
                                except TypeError:
                                    obj = plugin_cls(context=self.context)
                            else:
                                obj = plugin_cls(context=self.context)

                    plugin_logger = logging.LoggerAdapter(
                        logger, {"plugin_name": metadata.name or root_dir_name}
                    )

                    if not ignore_version_check:
                        is_valid, error_message = (
                            self._validate_astrbot_version_specifier(
                                metadata.astrbot_version,
                            )
                        )
                        if not is_valid:
                            raise PluginVersionUnsupportedError(
                                error_message
                                or "The plugin does not support the current AstrBot version."
                            )

                    metadata.star_cls = obj
                    metadata.config = plugin_config
                    metadata.module = module
                    metadata.root_dir_name = root_dir_name
                    metadata.reserved = reserved
                    metadata.star_cls_type = plugin_cls
                    metadata.module_path = path
                    star_map[path] = metadata
                    star_registry.append(metadata)

                metadata.import_deferred = module is None
                metadata.activated = not plugin_disabled

                # Plugin logo path
                if os.path.exists(logo_path):
                    metadata.logo_path = logo_path

                assert metadata.module_path, f"插件 {metadata.name} 模块路径为空"

                failed_record = self.failed_plugin_dict.get(root_dir_name)
                if (
                    isinstance(failed_record, dict)
                    and failed_record.get("reserved", False) == reserved
                ):
                    self.failed_plugin_dict.pop(root_dir_name, None)

                if metadata.import_deferred:
                    continue

                full_names = []
                for handler in star_handlers_registry.get_handlers_by_module_name(
                    metadata.module_path,
                ):
                    full_names.append(handler.handler_full_name)

                    # Apply only explicitly saved, valid command permissions.
                    if (
                        metadata.name in alter_cmd
                        and handler.handler_name in alter_cmd[metadata.name]
                    ):
                        cmd_type = alter_cmd[metadata.name][handler.handler_name].get(
                            "permission",
                        )
                        if cmd_type not in COMMAND_PERMISSION_TYPES:
                            continue
                        found_permission_filter = False
                        for filter_ in handler.event_filters:
                            if isinstance(filter_, PermissionTypeFilter):
                                filter_.permission_type = COMMAND_PERMISSION_TYPES[
                                    cmd_type
                                ]
                                found_permission_filter = True
                                break
                        if not found_permission_filter:
                            handler.event_filters.append(
                                PermissionTypeFilter(
                                    COMMAND_PERMISSION_TYPES[cmd_type],
                                ),
                            )

                        plugin_logger.debug(
                            f"Inserted permission filter {cmd_type} into "
                            f"{metadata.name}.{handler.handler_name}.",
                        )

                metadata.star_handler_full_names = full_names

                if deferred_snapshot is not None:
                    # Do not dispatch a newly registered command with its default settings.
                    metadata.activated = False
                    await sync_command_configs(path)
                    metadata.activated = True

                # 执行 initialize() 方法
                if hasattr(metadata.star_cls, "initialize") and metadata.star_cls:
                    with (
                        plugin_scope(metadata.plugin_id),
                        self.context.service._lifecycle(metadata),
                    ):
                        await metadata.star_cls.initialize()

                metadata.initialized = (
                    metadata.activated and metadata.star_cls is not None
                )

                if deferred_snapshot is not None and metadata.initialized:
                    activated_deferred_plugin = True

                # 触发插件加载事件
                handlers = star_handlers_registry.get_handlers_by_event_type(
                    EventType.OnPluginLoadedEvent,
                )
                for handler in handlers:
                    handler_plugin = star_map.get(handler.handler_module_path)
                    handler_plugin_name = (
                        handler_plugin.name if handler_plugin else None
                    ) or handler.handler_module_path
                    try:
                        logger.info(
                            f"hook(on_plugin_loaded) -> {handler_plugin_name} - {handler.handler_name}",
                            extra={"plugin_name": handler_plugin_name},
                        )
                        with (
                            plugin_scope(
                                handler_plugin.plugin_id if handler_plugin else None
                            ),
                            self.context.service._lifecycle(),
                        ):
                            await handler.handler(metadata)
                    except Exception:
                        logger.error(
                            traceback.format_exc(),
                            extra={"plugin_name": handler_plugin_name},
                        )

            except BaseException as e:
                plugin_logger.error(
                    f"----- Failed to load plugin {root_dir_name} -----"
                )
                errors = traceback.format_exc()
                for line in errors.split("\n"):
                    plugin_logger.error(f"| {line}")
                plugin_logger.error("----------------------------------")
                has_load_error = True
                self.failed_plugin_dict[root_dir_name] = (
                    self._build_failed_plugin_record(
                        root_dir_name=root_dir_name,
                        plugin_dir_path=plugin_dir_path,
                        reserved=reserved,
                        error=e,
                        error_trace=errors,
                    )
                )
                self._cleanup_plugin_state(root_dir_name, reserved)
                if deferred_snapshot is not None:
                    star_map[path] = deferred_snapshot
                    star_registry.append(deferred_snapshot)

        full_load = not specified_module_path and not specified_dir_name
        if full_load and (recovered_plugins is not None or recovered_switches):
            await sp.global_put("inactivated_plugins", sorted(inactivated_plugins))
        if full_load or activated_deferred_plugin:
            inactivated_llm_tools = (
                await self._migrate_legacy_plugin_tool_inactivation_state(
                    inactivated_llm_tools,
                    list(inactivated_plugins),
                )
            )
        inactive_tool_names = set(inactivated_llm_tools)
        for func_tool in llm_tools.func_list:
            for concrete_tool in self._iter_concrete_llm_tools(func_tool):
                owner = star_map.get(concrete_tool.handler_module_path)
                scoped = settings.get(tool_ref(concrete_tool).key, {})
                if owner is not None and not owner.activated:
                    concrete_tool.active = False
                elif "enabled" in scoped:
                    concrete_tool.active = scoped["enabled"]
                elif concrete_tool.name in inactive_tool_names:
                    concrete_tool.active = False

        # 清除 pip.main 导致的多余的 logging handlers
        for handler in logging.root.handlers[:]:
            logging.root.removeHandler(handler)
        try:
            await sync_command_configs()
        except Exception as e:
            logger.error(f"Failed to synchronize command configuration: {e!s}")
            logger.error(traceback.format_exc())

        self._rebuild_failed_plugin_info()
        if has_load_error:
            return False, self.failed_plugin_info
        return True, None

    async def _load_sdk_plugins(self, sdk_dirs: list[str]) -> bool:
        """加载新版 SDK 插件（schema_version 2，隔离运行）。

        Args:
            sdk_dirs: 通过 metadata.yaml 识别出的 SDK 插件目录名列表。

        Returns:
            是否有插件加载失败。
        """
        try:
            from .sdk_bridge import SDKPluginManager
        except ImportError as e:
            logger.error(
                "检测到新版 SDK 插件，但当前环境未安装 astrbot-sdk，跳过加载: %s",
                e,
            )
            return True

        if self._sdk_plugin_manager is None:
            self._sdk_plugin_manager = SDKPluginManager(
                self.context,
                self.plugin_store_path,
            )

        has_error = False
        for dir_name in sdk_dirs:
            try:
                await self._sdk_plugin_manager.load_all(
                    specified_dir_name=dir_name,
                )
            except Exception as e:
                error_trace = traceback.format_exc()
                logger.error(f"Failed to load SDK plugin {dir_name}: {e!s}")
                logger.error(error_trace)
                self.failed_plugin_dict[dir_name] = self._build_failed_plugin_record(
                    root_dir_name=dir_name,
                    plugin_dir_path=os.path.join(
                        self.plugin_store_path,
                        dir_name,
                    ),
                    reserved=False,
                    error=e,
                    error_trace=error_trace,
                )
                has_error = True
        return has_error

    async def _load_external_sdk_plugins(
        self,
        specified_name: str | None = None,
    ) -> bool:
        """加载外部 SDK 插件（Runner 通过 WebSocket 拨入，非本地目录）。

        Args:
            specified_name: 仅加载该名称的外部插件。

        Returns:
            是否有插件加载失败。
        """
        try:
            from .sdk_bridge import SDKPluginManager
        except ImportError:
            # astrbot-sdk is optional; without it there are no external
            # plugins to load either.
            return False

        if self._sdk_plugin_manager is None:
            self._sdk_plugin_manager = SDKPluginManager(
                self.context,
                self.plugin_store_path,
            )

        try:
            await self._sdk_plugin_manager.load_external(
                specified_name=specified_name,
            )
        except Exception as e:
            logger.error(f"Failed to load external SDK plugins: {e!s}")
            logger.error(traceback.format_exc())
            return True
        return False

    async def _cleanup_failed_plugin_install(
        self,
        dir_name: str,
        plugin_path: str,
    ) -> None:
        plugin = None
        for star in self.context.get_all_stars():
            if star.root_dir_name == dir_name:
                plugin = star
                break

        if plugin and plugin.name and plugin.module_path:
            try:
                await self._terminate_plugin(plugin)
            except Exception:
                logger.warning(traceback.format_exc())
            try:
                await self._unbind_plugin(plugin.name, plugin.module_path)
            except Exception:
                logger.warning(traceback.format_exc())

        if os.path.exists(plugin_path):
            try:
                remove_dir(plugin_path)
                logger.warning(
                    f"Removed directory for the failed plugin installation: {plugin_path}"
                )
            except Exception as e:
                logger.warning(
                    "Failed to remove the directory for the failed plugin "
                    f"installation {plugin_path}: {e!s}",
                )

        plugin_config_path = os.path.join(
            self.plugin_config_path,
            f"{dir_name}_config.json",
        )
        if os.path.exists(plugin_config_path):
            try:
                os.remove(plugin_config_path)
                logger.warning(
                    "Removed configuration for the failed plugin installation: "
                    f"{plugin_config_path}"
                )
            except Exception as e:
                logger.warning(
                    "Failed to remove configuration for the failed plugin "
                    f"installation {plugin_config_path}: {e!s}",
                )

    async def _cleanup_plugin_optional_artifacts(
        self,
        *,
        root_dir_name: str,
        plugin_label: str,
        plugin_id: str | None = None,
        delete_config: bool,
        delete_data: bool,
    ) -> None:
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
                handlers = [
                    cfg.handler_full_name
                    for cfg in await db_helper.get_command_configs()
                    if self._is_plugin_module_path(cfg.module_path, prefix)
                ]
                await db_helper.delete_command_configs(handlers)
            except Exception as e:
                logger.warning(
                    f"Failed to delete command settings for plugin {plugin_label}: {e!s}"
                )

        if delete_data:
            data_base_dir = os.path.dirname(self.plugin_store_path)
            for data_dir_name in ("plugin_data", "plugins_data"):
                plugin_data_dir = os.path.join(
                    data_base_dir,
                    data_dir_name,
                    root_dir_name,
                )
                if os.path.exists(plugin_data_dir):
                    try:
                        remove_dir(plugin_data_dir)
                        logger.info(
                            f"Deleted persistent data for plugin {plugin_label} "
                            f"({data_dir_name})",
                        )
                    except Exception as e:
                        logger.warning(
                            "Failed to delete persistent plugin data "
                            f"({data_dir_name}, {plugin_label}): {e!s}",
                        )

            if plugin_id:
                try:
                    await sp.clear_async("plugin", plugin_id)
                    logger.info(
                        f"Cleared KV data for plugin {plugin_label} ({plugin_id})"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to clear plugin KV data ({plugin_label}): {e!s}"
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
    ):
        """Install or update a plugin from a repository URL.

        Args:
            repo_url: Plugin repository URL.
            proxy: Optional proxy prefix for repository downloads.
            ignore_version_check: Whether to bypass AstrBot version compatibility.
            download_url: Optional archive URL to download instead of the repository.
            failed_dir_name: Installed directory to repair when loading failed.
            expected_plugin: Installed plugin identity for a repository update.

        Returns:
            Installed plugin repository, README, and name, if registered.

        Raises:
            Exception: If downloading, validation, or loading fails.
        """
        if failed_dir_name is None and expected_plugin is None:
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
            ppath = self.plugin_store_path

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
            if plugin.module_path is None or root_dir_name is None:
                raise Exception(f"插件 {plugin_name} 数据不完整，无法卸载。")

            await self._unbind_plugin(plugin_name, plugin.module_path)

            # 删除插件文件夹
            try:
                remove_dir(os.path.join(ppath, root_dir_name))
            except Exception as e:
                raise Exception(
                    f"移除插件成功，但是删除插件文件夹失败: {e!s}。您可以手动删除该文件夹，位于 addons/plugins/ 下。",
                )

            plugin_id = plugin.plugin_id

            await self._cleanup_plugin_optional_artifacts(
                root_dir_name=root_dir_name,
                plugin_label=plugin_name,
                plugin_id=plugin_id,
                delete_config=delete_config,
                delete_data=delete_data,
            )

    async def uninstall_failed_plugin(
        self,
        dir_name: str,
        delete_config: bool = False,
        delete_data: bool = False,
    ) -> None:
        """卸载加载失败的插件（按目录名）。"""
        async with self._pm_lock:
            failed_info = self.failed_plugin_dict.get(dir_name)
            if not failed_info:
                raise Exception(
                    format_plugin_error("not_found_in_failed_list"),
                )

            if isinstance(failed_info, dict) and failed_info.get("reserved"):
                raise Exception(
                    format_plugin_error("reserved_plugin_cannot_uninstall"),
                )

            self._cleanup_plugin_state(dir_name)

            plugin_path = os.path.join(self.plugin_store_path, dir_name)
            if os.path.exists(plugin_path):
                try:
                    remove_dir(plugin_path)
                except Exception as e:
                    raise Exception(
                        format_plugin_error(
                            "failed_plugin_dir_remove_error",
                            error=f"{e!s}",
                        ),
                    )
            else:
                logger.debug(
                    "The plugin directory does not exist, indicating a partial "
                    "uninstall. Continuing to clean the failed-plugin record and "
                    "optional artifacts: %s",
                    plugin_path,
                )

            plugin_label = dir_name
            plugin_id = None
            if isinstance(failed_info, dict):
                plugin_label = (
                    failed_info.get("display_name")
                    or failed_info.get("name")
                    or dir_name
                )
                plugin_id = failed_info.get("plugin_id")

            await self._cleanup_plugin_optional_artifacts(
                root_dir_name=dir_name,
                plugin_label=plugin_label,
                plugin_id=plugin_id,
                delete_config=delete_config,
                delete_data=delete_data,
            )

            self.failed_plugin_dict.pop(dir_name, None)
            self._rebuild_failed_plugin_info()

    async def _unbind_plugin(self, plugin_name: str, plugin_module_path: str) -> None:
        """解绑并移除一个插件。

        Args:
            plugin_name: 要解绑的插件名称
            plugin_module_path: 插件的完整模块路径

        """
        if plugin_module_path.startswith("sdk_bridge."):
            metadata = star_map.pop(plugin_module_path, None)
            if metadata in star_registry:
                star_registry.remove(metadata)
            return
        plugin = None
        del star_map[plugin_module_path]
        for i, p in enumerate(star_registry):
            if p.name == plugin_name:
                plugin = p
                del star_registry[i]
                break
        for handler in star_handlers_registry.get_handlers_by_module_name(
            plugin_module_path,
        ):
            logger.info(
                f"Removed handler {handler.handler_name} from plugin {plugin_name} "
                f"({len(star_handlers_registry)})",
            )
            star_handlers_registry.remove(handler)

        for k in [
            k
            for k in star_handlers_registry.star_handlers_map
            if k.startswith(plugin_module_path)
        ]:
            del star_handlers_registry.star_handlers_map[k]

        # llm_tools 中移除该插件的工具函数绑定
        to_remove = []
        for func_tool in llm_tools.func_list:
            mp = func_tool.handler_module_path
            if (
                mp
                and mp.startswith(plugin_module_path)
                and not mp.endswith(("astrbot.builtin_stars", "data.plugins"))
            ):
                to_remove.append(func_tool)
        for func_tool in to_remove:
            llm_tools.func_list.remove(func_tool)

        # Unregister platform adapters registered by this plugin
        # module_path is like "data.plugins.my_plugin.main", extract prefix like "data.plugins.my_plugin"
        module_prefix = ".".join(plugin_module_path.split(".")[:-1])
        if module_prefix:
            unregistered_adapters = unregister_platform_adapters_by_module(
                module_prefix
            )
            for adapter_name in unregistered_adapters:
                logger.info(
                    f"Removed platform adapter {adapter_name} from plugin {plugin_name}",
                )

        if plugin is None:
            return

        self._purge_modules(
            root_dir_name=plugin.root_dir_name,
            is_reserved=plugin.reserved,
        )

    async def update_plugin(
        self,
        plugin_name: str,
        proxy="",
        download_url: str = "",
        repo_url: str = "",
        *,
        failed_dir_name: str | None = None,
    ) -> None:
        """Update and reload an installed plugin.

        Args:
            plugin_name: Registered plugin name.
            proxy: Optional URL-prefix mirror for archive downloads.
            download_url: Optional direct plugin archive URL.
            repo_url: Repository locator selected by the update source.
            failed_dir_name: Installed directory to repair when loading failed.

        Returns:
            None.

        Raises:
            Exception: If the plugin does not exist, is reserved, or cannot be
                updated and reloaded.
        """
        if failed_dir_name is not None:
            await self.install_plugin(
                repo_url,
                proxy,
                download_url=download_url,
                failed_dir_name=failed_dir_name,
            )
            return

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
        await self.install_plugin(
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
            await self._terminate_plugin(plugin)

            inactivated_plugins = await sp.global_get("inactivated_plugins", [])
            if plugin.module_path not in inactivated_plugins:
                await sp.global_put(
                    "inactivated_plugins", [*inactivated_plugins, plugin.module_path]
                )
            for func_tool in self._iter_plugin_llm_tools(plugin.module_path):
                func_tool.active = False

            plugin.activated = False

    async def _terminate_plugin(self, star_metadata: StarMetadata) -> None:
        """终止插件，调用插件的 terminate() 和 __del__() 方法"""
        star_metadata.initialized = False
        self.context.service._remove(star_metadata)
        logger.info(f"Terminating plugin {star_metadata.name} ...")
        if (star_metadata.module_path or "").startswith("sdk_bridge."):
            if self._sdk_plugin_manager is not None:
                await self._sdk_plugin_manager.unload(star_metadata.root_dir_name)
            if star_metadata.module_path not in star_map:
                star_map[star_metadata.module_path] = star_metadata
                star_registry.append(star_metadata)
            return

        if not star_metadata.activated:
            # 说明之前已经被禁用了
            logger.debug(
                f"Plugin {star_metadata.name} is inactive and does not need to be "
                "terminated; skipping it."
            )
            return

        if star_metadata.star_cls is None:
            return

        if "__del__" in star_metadata.star_cls_type.__dict__:
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(
                None,
                star_metadata.star_cls.__del__,
            )

            def _log_del_exception(fut: asyncio.Future) -> None:
                if fut.cancelled():
                    return
                if (exc := fut.exception()) is not None:
                    logger.error(
                        "Plugin %s raised an exception in __del__: %r",
                        star_metadata.name,
                        exc,
                    )

            future.add_done_callback(_log_del_exception)
        elif "terminate" in star_metadata.star_cls_type.__dict__:
            with (
                plugin_scope(star_metadata.plugin_id),
                self.context.service._lifecycle(),
            ):
                await star_metadata.star_cls.terminate()

        # 触发插件卸载事件
        handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnPluginUnloadedEvent,
        )
        for handler in handlers:
            try:
                logger.info(
                    f"hook(on_plugin_unloaded) -> {star_map[handler.handler_module_path].name} - {handler.handler_name}",
                )
                with (
                    plugin_scope(star_map[handler.handler_module_path].plugin_id),
                    self.context.service._lifecycle(),
                ):
                    await handler.handler(star_metadata)
            except Exception:
                logger.error(traceback.format_exc())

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
            inactive = await sp.global_get("inactivated_plugins", [])
            if path in inactive:
                await sp.global_put(
                    "inactivated_plugins", [p for p in inactive if p != path]
                )

            success, error = await self.load(specified_module_path=path)
            current = star_map.get(path)
            if not success or current is None or not current.activated:
                if path in inactive:
                    await sp.global_put("inactivated_plugins", inactive)
                raise Exception(error or f"插件 {plugin_name} 启用失败。")

    async def install_plugin_from_file(
        self, zip_file_path: str, ignore_version_check: bool = False
    ):
        """Install an uploaded archive or replace the same installed plugin.

        Args:
            zip_file_path: Path to the uploaded plugin archive.
            ignore_version_check: Whether to bypass AstrBot version compatibility.

        Returns:
            Installed plugin repository, README, and name, if registered.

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
                    str(plugin_path), ignore_version_check=ignore_version_check
                )
            try:
                Path(zip_file_path).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Failed to delete the plugin archive: %s", exc)
            if plugin_info and plugin_info.get("repo"):
                asyncio.create_task(
                    Metric.upload(et="install_star_f", repo=plugin_info["repo"])
                )
            return plugin_info

    async def _install_plugin_from_directory(
        self,
        plugin_path: str,
        ignore_version_check: bool = False,
        *,
        failed_dir_name: str | None = None,
        expected_plugin: StarMetadata | None = None,
    ):
        """Install a staged plugin directory, restoring old code on update failure.

        The caller holds the plugin manager lock and owns the staging directory.
        Only failed first installs moved to a permanent directory are tracked.

        Args:
            plugin_path: Extracted or cloned plugin in a temporary directory.
            ignore_version_check: Whether to bypass AstrBot version compatibility.
            failed_dir_name: Existing failed plugin directory to replace in place.
            expected_plugin: Installed plugin identity for a repository update.

        Returns:
            Installed plugin repository, README, and name, if registered.

        Raises:
            Exception: If validation, dependency installation, or loading fails.
        """
        desti_dir = plugin_path
        dir_name = Path(plugin_path).name
        track_failed_install = False
        try:
            metadata_dir_name = self._get_plugin_dir_name_from_metadata(desti_dir)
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
                # The recorded directory can differ from the package metadata name.
                if plugin or any(
                    star.root_dir_name == failed_dir_name and not star.reserved
                    for star in self.context.get_all_stars()
                ):
                    raise Exception("另一个已加载的插件与此更新冲突。")
                target_dir_name = failed_dir_name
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
            if failed_dir_name is not None or target_plugin_path.exists():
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

                dir_name = target_plugin_path.name
                await self._ensure_plugin_requirements(desti_dir, dir_name)

                # Finish copying the backup before removing any installed files.
                # The system temporary directory may be on a different filesystem.
                backup_dir = Path(
                    tempfile.mkdtemp(
                        dir=get_astrbot_system_tmp_path(), prefix=".plugin-backup-"
                    )
                )
                backup_path = backup_dir / dir_name
                backup_complete = False
                keep_backup = False
                previous_failure = self.failed_plugin_dict.get(dir_name)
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
                    backup_complete = True
                    keep_backup = True
                    remove_dir(str(target_plugin_path))
                    shutil.move(desti_dir, str(target_plugin_path))
                    desti_dir = str(target_plugin_path)
                    success, error_message = await self.load(
                        specified_dir_name=dir_name,
                        ignore_version_check=ignore_version_check,
                    )
                    if not success or (
                        failed_dir_name is not None
                        and not any(
                            star.root_dir_name == dir_name and not star.reserved
                            for star in self.context.get_all_stars()
                        )
                    ):
                        raise Exception(error_message or f"更新插件 {dir_name} 失败。")
                    keep_backup = False
                except BaseException:
                    try:
                        self._cleanup_plugin_state(dir_name)
                        if backup_complete:
                            if target_plugin_path.exists():
                                remove_dir(str(target_plugin_path))
                            shutil.copytree(
                                backup_path, target_plugin_path, symlinks=True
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
