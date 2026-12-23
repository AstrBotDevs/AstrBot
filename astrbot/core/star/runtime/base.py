"""Common contract between the plugin manager and plugin runtimes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from astrbot.core.agent.handoff import FunctionTool, HandoffTool
from astrbot.core.message.interactive_ui import ViewSpec

from ..star import PluginRuntimeKind

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from astrbot_plugin.runtime.metadata import PluginMetadata

    from astrbot.core.config.astrbot_config import AstrBotConfig

    from ..star import StarMetadata


@dataclass(slots=True)
class PluginLoadCandidate:
    """Discovered installation and metadata used to prepare either runtime."""

    module_name: str
    module_path: str
    root_dir_name: str
    directory: Path
    reserved: bool
    manifest: StarMetadata | None = None
    error: Exception | None = None
    runtime_kind: PluginRuntimeKind = PluginRuntimeKind.IN_PROCESS
    raw_manifest: dict | None = None
    declaration: PluginMetadata | None = None
    external: dict | None = None
    listen: str | None = None


def available_views(declarations: list[ViewSpec], entries: set[str]) -> list[ViewSpec]:
    """Match discovered entries to declarations, including undeclared standalone pages.

    Args:
        declarations: View contracts parsed from the plugin manifest.
        entries: Names of directories containing an index.html entry.

    Returns:
        Valid views in sidebar order, preserving each declared target and actions.
    """
    declared = {spec.name: spec for spec in declarations}
    views = []
    for name in sorted(entries, key=lambda value: (value.lower(), value)):
        spec = declared.get(name)
        if spec is None:
            try:
                spec = ViewSpec(name=name)
            except ValueError:
                # Ignore unrelated directories that cannot be addressed as views.
                continue
        views.append(spec)
    return views


class PluginViews(Protocol):
    """View contents served by a runtime instead of the local filesystem."""

    @property
    def external(self) -> bool: ...

    async def read(self, page: str, path: str) -> tuple[str, bytes]: ...

    async def icon(self, page: str, path: str) -> bytes: ...


class PluginRuntime(Protocol):
    """One installation bound to a concrete execution environment."""

    metadata: StarMetadata

    @property
    def views(self) -> PluginViews | None: ...

    def get_status(self) -> dict[str, Any]:
        """Report a local snapshot without calling the plugin."""

    async def start(self) -> None:
        """Initialize the plugin and publish its handlers."""

    async def stop(self) -> None:
        """Release resources held by this instance."""

    async def reconfigure(self, config: AstrBotConfig) -> bool:
        """Apply saved settings, returning False to request a full reload.

        Args:
            config: Configuration owned by the plugin manager.

        Returns:
            True if applied in place.
        """


def iter_concrete_llm_tools(func_tool: FunctionTool) -> Iterable[FunctionTool]:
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


def is_plugin_llm_tool(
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
