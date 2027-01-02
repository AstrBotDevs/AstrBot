"""Load and run Python plugins in the Core process."""

from __future__ import annotations

import asyncio
import functools
import inspect
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Self

from astrbot.core import logger
from astrbot.core.platform.register import unregister_platform_adapters_by_module
from astrbot.core.provider.register import llm_tools
from astrbot.core.skills.skill_manager import discover_local_skills
from astrbot.core.utils.plugin_scope import plugin_scope

from ..star import StarMetadata, star_map, star_registry
from ..star_handler import (
    EventType,
    StarHandlerMetadata,
    plugin_package_root,
    star_handlers_registry,
)
from .base import available_views, is_plugin_llm_tool, iter_concrete_llm_tools

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from types import ModuleType

    from astrbot.core.config.astrbot_config import AstrBotConfig
    from astrbot.core.message.interactive_ui import ViewSpec

    from ..context import Context
    from .base import PluginLoadCandidate


def local_views_root(root: Path) -> Path:
    """Select the same local view directory for discovery and file access.

    Args:
        root: Installation directory.

    Returns:
        The views directory, falling back to the legacy pages directory.

    Raises:
        FileNotFoundError: There is no view directory inside the installation.
    """
    root = root.resolve()
    for folder in ("views", "pages"):
        directory = (root / folder).resolve()
        if not directory.is_relative_to(root):
            break
        if directory != root and directory.is_dir():
            return directory
    raise FileNotFoundError("Plugin views root directory does not exist")


def discover_local_views(root: Path, declarations: list[ViewSpec]) -> list[ViewSpec]:
    """Resolve view entries after the plugin has initialized its files.

    Args:
        root: Installation directory.
        declarations: Views declared in the plugin manifest.

    Returns:
        Available view contracts, including automatically discovered pages.
    """
    entries = set()
    try:
        pages = list(local_views_root(root).iterdir())
    except (OSError, RuntimeError):
        return []
    for page in pages:
        try:
            entry = (page / "index.html").resolve()
            if entry.is_relative_to(page) and entry.is_file():
                entries.add(page.name)
        except (OSError, RuntimeError):
            continue
    return available_views(declarations, entries)


class InProcessPluginRuntime:
    """Bind a module's decorators to one active plugin instance."""

    views = None

    def __init__(
        self,
        context: Context,
        metadata: StarMetadata,
        root: Path,
        *,
        legacy: bool = False,
    ) -> None:
        """Attach an imported Python plugin to its Core registration.

        Args:
            context: Core services available to the plugin.
            metadata: Registry entry for this installation.
            root: Installation directory containing local view files.
            legacy: Whether the module exported a class without Star registration.
        """
        self.context = context
        self.metadata = metadata
        self.root = root
        self._legacy = legacy

    @classmethod
    async def prepare(
        cls,
        context: Context,
        candidate: PluginLoadCandidate,
        import_plugin: Callable[..., Awaitable[ModuleType]],
    ) -> Self:
        """Resolve import-time registrations before applying activation policy.

        Args:
            context: Core services for the plugin instance.
            candidate: Installation and manifest discovered by the manager.
            import_plugin: Importer that handles dependency recovery.

        Returns:
            A runtime exposing the effective metadata, without a live instance.

        Raises:
            ValueError: The plugin has no supported entry point or required metadata.
        """
        path = candidate.module_path
        module = await import_plugin(
            path=path,
            module_str=candidate.module_name,
            root_dir_name=candidate.root_dir_name,
            requirements_path=str(candidate.directory / "requirements.txt"),
            reserved=candidate.reserved,
        )
        manifest = candidate.manifest
        metadata = star_map.get(path)
        # A deferred native consumer already has its manifest in the registry.
        legacy = metadata is None or (
            metadata is manifest and metadata.star_cls_type is None
        )
        if legacy:
            # Before Star registration, plugins exported a Main or *Plugin class.
            plugin_type = next(
                (
                    value
                    for name, value in inspect.getmembers(module, inspect.isclass)
                    if name.lower().endswith("plugin") or name.lower() == "main"
                ),
                None,
            )
            if plugin_type is None:
                raise ValueError(
                    f"Plugin {candidate.root_dir_name} did not register with Star, "
                    "and no legacy plugin class was found. "
                    "Make sure your plugin class inherits from astrbot.api.star.Star. "
                    "For legacy plugins, name the class Main or use a name ending in Plugin."
                )
            if candidate.error is not None:
                raise candidate.error
            if manifest is None:
                raise ValueError(f"无法找到插件 {candidate.directory} 的元数据。")
            metadata = manifest
            metadata.star_cls_type = plugin_type
            if path not in star_map:
                star_map[path] = metadata
                star_registry.append(metadata)
        elif manifest is not None:
            # Decorators and other Core registries may retain this exact object.
            metadata.name = manifest.name
            metadata.author = manifest.author
            metadata.contributors = manifest.contributors
            metadata.links = manifest.links
            metadata.desc = manifest.desc
            metadata.short_desc = manifest.short_desc
            metadata.version = manifest.version
            metadata.repo = manifest.repo
            metadata.display_name = manifest.display_name
            metadata.support_platforms = manifest.support_platforms
            metadata.astrbot_version = manifest.astrbot_version
            metadata.views = manifest.views
            metadata.services = manifest.services
            metadata.i18n = manifest.i18n
            metadata.dependencies = manifest.dependencies
        elif candidate.error is not None:
            logger.warning(
                "Failed to load metadata for plugin %s: %s. Using default metadata.",
                candidate.root_dir_name,
                candidate.error,
            )
        metadata.module = module
        metadata.module_path = path
        metadata.root_dir_name = candidate.root_dir_name
        metadata.reserved = candidate.reserved
        return cls(context, metadata, candidate.directory, legacy=legacy)

    async def start(self) -> None:
        """Bind native callables and initialize enabled instances in plugin scope."""
        metadata = self.metadata
        plugin_type = metadata.star_cls_type
        metadata.initialized = False
        metadata.star_cls = None
        if plugin_type is not None:
            plugin_id = metadata.plugin_id
            author, name = plugin_id.split("/")
            if not self._legacy:
                # The constructor may consult the class attributes before super().
                plugin_type.name = name
                plugin_type.author = author
                setattr(plugin_type, "plugin_id", plugin_id)
            if metadata.activated:
                with plugin_scope(plugin_id):
                    if metadata.config:
                        try:
                            metadata.star_cls = plugin_type(
                                context=self.context, config=metadata.config
                            )
                        except TypeError:
                            metadata.star_cls = plugin_type(context=self.context)
                    else:
                        metadata.star_cls = plugin_type(context=self.context)
                if not self._legacy:
                    metadata.star_cls.name = name
                    metadata.star_cls.author = author
                    setattr(metadata.star_cls, "plugin_id", plugin_id)

        self._bind_decorators()

        if metadata.star_cls is not None and hasattr(metadata.star_cls, "initialize"):
            with (
                plugin_scope(metadata.plugin_id),
                self.context.service._lifecycle(metadata),
            ):
                await metadata.star_cls.initialize()
        views = await asyncio.to_thread(discover_local_views, self.root, metadata.views)
        if metadata.star_cls is not None and not self._legacy:
            for spec in metadata.views:
                if spec not in views:
                    raise ValueError(f"Missing HTML entry for view {spec.name!r}.")
        metadata.views = views
        metadata.skills = await asyncio.to_thread(
            discover_local_skills, self.root, self.root.name
        )
        if metadata.star_cls is not None:
            metadata.initialized = True
            metadata._activity.ready()

    def get_status(self) -> dict:
        """Report the current in-process plugin status."""
        return self.metadata._activity.snapshot(
            self.metadata.runtime_kind,
            self.metadata.startup_state
            or ("ready" if self.metadata.initialized else "stopped"),
        )

    def missed_startup_hooks(self, core_started: bool) -> list[StarHandlerMetadata]:
        """Snapshot startup hooks for a native consumer that waited for an SDK.

        Args:
            core_started: Whether Core already took its startup hook snapshot.

        Returns:
            Notifications for currently loaded adapters, followed by Core startup.
        """
        handlers = star_handlers_registry.get_handlers_by_module_name(
            self.metadata.module_path,
            plugin_package=plugin_package_root(self.metadata),
        )
        platform_hooks = [
            handler
            for handler in handlers
            if handler.enabled and handler.event_type is EventType.OnPlatformLoadedEvent
        ]
        missed = []
        if platform_hooks:
            # PlatformManager adds WebChat separately, without a platform-loaded event.
            for platform in self.context.platform_manager.get_insts():
                if platform.meta().name != "webchat":
                    missed.extend(platform_hooks)
        if core_started:
            missed.extend(
                handler
                for handler in handlers
                if handler.enabled
                and handler.event_type is EventType.OnAstrBotLoadedEvent
            )
        return missed

    def _bind_decorators(self) -> None:
        """Restore raw handlers on disable and bind each active instance once.

        Raises:
            ValueError: A declared UI action has no corresponding handler.
        """
        metadata = self.metadata
        module_path = metadata.module_path
        assert module_path is not None
        instance = metadata.star_cls
        handlers = star_handlers_registry.get_handlers_by_module_name(
            module_path,
            plugin_package=plugin_package_root(metadata),
        )
        metadata.star_handler_full_names = [
            entry.handler_full_name for entry in handlers
        ]
        if self._legacy:
            return
        for entry in handlers:
            raw = entry.handler
            if isinstance(raw, functools.partial):
                raw = raw.func
            entry.handler = (
                functools.partial(raw, instance) if instance is not None else raw
            )

        if instance is not None and metadata.views:
            from ..filter.ui_action import UIActionFilter

            action_ids = {
                item.action_id
                for entry in handlers
                for item in entry.event_filters
                if isinstance(item, UIActionFilter)
            }
            for spec in metadata.views:
                for action in spec.actions:
                    if None not in action_ids and action not in action_ids:
                        raise ValueError(f"No UI handler registered for {action}.")

        for registered in llm_tools.func_list:
            for tool in iter_concrete_llm_tools(registered):
                handler = tool.handler
                if handler and (
                    getattr(handler, "__module__", None) == module_path
                    or (
                        isinstance(handler, functools.partial)
                        and tool.handler_module_path == module_path
                    )
                ):
                    if isinstance(handler, functools.partial):
                        handler = handler.func
                    tool.handler_module_path = module_path
                    tool.handler = (
                        functools.partial(handler, instance)
                        if instance is not None
                        else handler
                    )
                if is_plugin_llm_tool(tool, module_path):
                    tool.active = metadata.activated and not metadata.startup_state

    async def reconfigure(self, config: AstrBotConfig) -> bool:
        """Request a full reload for plugins that read configuration at construction.

        Args:
            config: Updated configuration managed by Core.

        Returns:
            False because the existing instance cannot be reconfigured in place.
        """
        return False

    async def stop(self) -> None:
        """Run native termination, preserving the legacy destructor convention."""
        metadata = self.metadata
        metadata.initialized = False
        instance = metadata.star_cls
        plugin_type = metadata.star_cls_type
        if not metadata.activated or instance is None or plugin_type is None:
            return
        if "__del__" in plugin_type.__dict__:
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(None, instance.__del__)

            def _log_del_exception(fut: asyncio.Future) -> None:
                if not fut.cancelled() and (exc := fut.exception()) is not None:
                    logger.error(
                        "Plugin %s raised an exception in __del__: %r",
                        metadata.name,
                        exc,
                    )

            future.add_done_callback(_log_del_exception)
        elif "terminate" in plugin_type.__dict__:
            with plugin_scope(metadata.plugin_id), self.context.service._lifecycle():
                await instance.terminate()

    @staticmethod
    def unbind(package: str) -> None:
        """Release import-time registrations even after a partial import.

        Args:
            package: Exact Python package for this installation.
        """
        for entry in list(star_handlers_registry):
            path = entry.handler_module_path
            if path == package or path.startswith(f"{package}."):
                star_handlers_registry.remove(entry)
        for tool in list(llm_tools.func_list):
            if is_plugin_llm_tool(tool, package):
                llm_tools.func_list.remove(tool)
        unregister_platform_adapters_by_module(package)
        for name in list(sys.modules):
            if name == package or name.startswith(f"{package}."):
                sys.modules.pop(name, None)
