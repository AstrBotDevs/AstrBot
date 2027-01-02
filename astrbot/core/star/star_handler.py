from __future__ import annotations

import bisect
import enum
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, overload

from .filter import HandlerFilter
from .filter.event_message_type import EventMessageType, EventMessageTypeFilter
from .filter.permission import PermissionType, PermissionTypeFilter, SenderRoleFilter
from .filter.platform_adapter_type import PlatformAdapterType, PlatformAdapterTypeFilter
from .filter.regex import RegexFilter
from .star import StarMetadata, star_map

if TYPE_CHECKING:
    from .filter.command import CommandFilter
    from .filter.command_group import CommandGroupFilter

T = TypeVar("T", bound="StarHandlerMetadata")


def plugin_package_root(plugin: StarMetadata) -> str | None:
    """The module subtree a plugin owns, derived from its root directory.

    ``module_path`` points at the entry module (``...my_plugin.main``), but a
    plugin may define hooks in sibling modules (``...my_plugin.hooks``), so
    matching needs the package root (``...my_plugin``).
    """
    root_dir_name = getattr(plugin, "root_dir_name", None)
    if not root_dir_name:
        return None
    base = (
        "astrbot.builtin_stars."
        if getattr(plugin, "reserved", False)
        else "data.plugins."
    )
    return base + root_dir_name


def plugin_for_handler_module(
    module_path: str | None,
    plugin_map: dict[str, StarMetadata] | None = None,
) -> StarMetadata | None:
    """Resolve the plugin a handler module belongs to.

    ``star_map`` is keyed by entry module, so a helper-module handler misses
    the exact lookup; fall back to matching the plugin's package root.
    """
    if not module_path:
        return None
    mapping = star_map if plugin_map is None else plugin_map
    plugin = mapping.get(module_path)
    if plugin is not None:
        return plugin
    for plugin in mapping.values():
        root = plugin_package_root(plugin)
        if root and (module_path == root or module_path.startswith(root + ".")):
            return plugin
    return None


class StarHandlerRegistry(Generic[T]):
    def __init__(self) -> None:
        self.star_handlers_map: dict[str, StarHandlerMetadata] = {}
        self._handlers: list[StarHandlerMetadata] = []

    def append(self, handler: StarHandlerMetadata) -> None:
        """Register handlers in descending priority, preserving order for ties.

        Args:
            handler: Handler to register. Its priority defaults to zero.
        """
        priority = handler.extras_configs.setdefault("priority", 0)

        self.star_handlers_map[handler.handler_full_name] = handler
        if (
            not self._handlers
            or self._handlers[-1].extras_configs["priority"] >= priority
        ):
            self._handlers.append(handler)
        else:
            bisect.insort_right(
                self._handlers, handler, key=lambda h: -h.extras_configs["priority"]
            )

    def _print_handlers(self) -> None:
        for handler in self._handlers:
            print(handler.handler_full_name)

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnAstrBotLoadedEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnPlatformLoadedEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.AdapterMessageEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[
        StarHandlerMetadata[Callable[..., Awaitable[Any] | AsyncGenerator[Any]]]
    ]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnLLMRequestEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnLLMChunkEvent, EventType.OnLLMResponseEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnAgentBeginEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnAgentDoneEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnDecoratingResultEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnCallingFuncToolEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[
        StarHandlerMetadata[Callable[..., Awaitable[Any] | AsyncGenerator[Any]]]
    ]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnAfterMessageSentEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnPluginErrorEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnPluginLoadedEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: Literal[EventType.OnPluginUnloadedEvent],
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata[Callable[..., Awaitable[Any]]]]: ...

    @overload
    def get_handlers_by_event_type(
        self,
        event_type: EventType,
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[
        StarHandlerMetadata[Callable[..., Awaitable[Any] | AsyncGenerator[Any]]]
    ]: ...

    def get_handlers_by_event_type(
        self,
        event_type: EventType,
        only_activated=True,
        plugins_name: list[str] | None = None,
    ) -> list[StarHandlerMetadata]:
        allowed = (
            set(plugins_name)
            if plugins_name is not None and plugins_name != ["*"]
            else None
        )
        handlers = []
        for handler in self._handlers:
            # 过滤事件类型
            if handler.event_type != event_type:
                continue
            if not handler.enabled:
                continue
            # 过滤启用状态
            if only_activated:
                plugin = plugin_for_handler_module(handler.handler_module_path)
                if not (plugin and plugin.activated) or plugin.startup_state:
                    continue
            # 过滤插件白名单
            if allowed is not None:
                plugin = plugin_for_handler_module(handler.handler_module_path)
                if not plugin:
                    continue
                if (
                    plugin.name not in allowed
                    and event_type
                    not in (
                        EventType.OnAstrBotLoadedEvent,
                        EventType.OnPlatformLoadedEvent,
                        EventType.OnPluginLoadedEvent,
                        EventType.OnPluginUnloadedEvent,
                    )
                    and not plugin.reserved
                ):
                    continue
            handlers.append(handler)
        return handlers

    def get_handler_by_full_name(self, full_name: str) -> StarHandlerMetadata | None:
        return self.star_handlers_map.get(full_name, None)

    def get_handlers_by_module_name(
        self,
        module_name: str,
        plugin_package: str | None = None,
    ) -> list[StarHandlerMetadata]:
        # A plugin's hooks can live in helper modules beside or below its
        # entry module; an exact match misses those, leaving them unbound at
        # load and leaked at unload. The caller that knows the plugin's root
        # directory passes the package root so sibling modules match too.
        prefixes = [module_name + "."]
        if plugin_package and plugin_package != module_name:
            prefixes.append(plugin_package + ".")
        return [
            handler
            for handler in self._handlers
            if handler.handler_module_path == module_name
            or handler.handler_module_path == plugin_package
            or any(handler.handler_module_path.startswith(p) for p in prefixes)
        ]

    def clear(self) -> None:
        self.star_handlers_map.clear()
        self._handlers.clear()

    def remove(self, handler: StarHandlerMetadata) -> None:
        """Remove a specific registration without evicting a later replacement.

        Args:
            handler: The exact instance previously appended by this owner.
        """
        if self.star_handlers_map.get(handler.handler_full_name) is handler:
            del self.star_handlers_map[handler.handler_full_name]
        self._handlers = [h for h in self._handlers if h is not handler]

    def __iter__(self):
        return iter(self._handlers)

    def __len__(self) -> int:
        return len(self._handlers)


star_handlers_registry = StarHandlerRegistry()  # type: ignore


class EventType(enum.Enum):
    """表示一个 AstrBot 内部事件的类型。如适配器消息事件、LLM 请求事件、发送消息前的事件等

    用于对 Handler 的职能分组。
    """

    OnAstrBotLoadedEvent = enum.auto()  # AstrBot 加载完成
    OnPlatformLoadedEvent = enum.auto()  # 平台加载完成

    AdapterMessageEvent = enum.auto()  # 收到适配器发来的消息
    OnWaitingLLMRequestEvent = enum.auto()  # 等待调用 LLM（在获取锁之前，仅通知）
    OnLLMRequestEvent = enum.auto()  # 收到 LLM 请求（可以是用户也可以是插件）
    OnLLMResponseEvent = enum.auto()  # LLM 响应后
    OnAgentBeginEvent = enum.auto()  # Agent 开始运行
    OnAgentDoneEvent = enum.auto()  # Agent 运行完成
    OnDecoratingResultEvent = enum.auto()  # 发送消息前
    OnCallingFuncToolEvent = enum.auto()  # 调用函数工具
    OnUsingLLMToolEvent = enum.auto()  # 使用 LLM 工具
    OnLLMToolRespondEvent = enum.auto()  # 调用函数工具后
    OnAfterMessageSentEvent = enum.auto()  # 发送消息后
    OnPluginErrorEvent = enum.auto()  # 插件处理消息异常时
    OnPluginLoadedEvent = enum.auto()  # 插件加载完成
    OnPluginUnloadedEvent = enum.auto()  # 插件卸载完成
    OnLLMChunkEvent = enum.auto()


H = TypeVar("H", bound=Callable[..., Any])


@dataclass
class StarHandlerMetadata(Generic[H]):
    """描述一个 Star 所注册的某一个 Handler。"""

    event_type: EventType
    """Handler 的事件类型"""

    handler_full_name: str
    '''格式为 f"{handler.__module__}_{handler.__name__}"'''

    handler_name: str
    """Handler 的名字，也就是方法名"""

    handler_module_path: str
    """Handler 所在的模块路径。"""

    handler: H
    """Handler 的函数对象，应当是一个异步函数"""

    event_filters: list[HandlerFilter]
    """一个适配器消息事件过滤器，用于描述这个 Handler 能够处理、应该处理的适配器消息事件"""

    desc: str = ""
    """Handler 的描述信息"""

    extras_configs: dict = field(default_factory=dict)
    """插件注册的一些其他的信息, 如 priority 等"""

    enabled: bool = True

    @classmethod
    def create(
        cls,
        event_type: EventType,
        handler: H,
        *,
        module_path: str | None = None,
        handler_id: str | None = None,
        name: str | None = None,
        desc: str = "",
        extras: dict[str, Any] | None = None,
    ) -> StarHandlerMetadata[H]:
        """Build metadata without publishing it to the registry.

        Args:
            event_type: Core event handled by the callable.
            handler: Native callable or runtime proxy.
            module_path: Owning plugin module, defaulting to the callable's module.
            handler_id: Stable registration ID, defaulting to the callable's name.
            name: Public name when it differs from the ID, e.g. a tool name.
            desc: Description exposed to plugin management.
            extras: Registration options such as priority.

        Returns:
            Unpublished metadata with an independent filter list.
        """
        if module_path is None:
            module_path = handler.__module__
        if handler_id is None:
            handler_id = handler.__name__
        return cls(
            event_type=event_type,
            handler_full_name=f"{module_path}_{handler_id}",
            handler_name=name if name is not None else handler_id,
            handler_module_path=module_path,
            handler=handler,
            event_filters=[],
            desc=desc,
            extras_configs=extras if extras is not None else {},
        )

    def add_message_filters(
        self,
        *,
        message_types: EventMessageType | None = None,
        platforms: PlatformAdapterType | str | frozenset[str] | None = None,
        roles: frozenset[str] = frozenset(),
        regex: str | re.Pattern | None = None,
        command: CommandFilter | CommandGroupFilter | None = None,
    ) -> None:
        """Apply message scope before parsing command arguments.

        Args:
            message_types: Accepted message type flags.
            platforms: Platform flags, one adapter or a set of accepted names.
            roles: Exact sender roles. An empty set accepts all senders.
            regex: Optional pattern to search for in the incoming text.
            command: Bound command to match after checking the message scope.

        Raises:
            ValueError: A sender role is unknown.
        """
        if roles - {"admin", "member"}:
            raise ValueError(f"Invalid sender roles: {sorted(roles)}")
        scope: list[HandlerFilter] = []
        if message_types is not None:
            scope.append(EventMessageTypeFilter(message_types))
        if platforms is not None:
            scope.append(PlatformAdapterTypeFilter(platforms))
        if roles == {"admin"} and command is not None:
            self.set_command_permission(PermissionType.ADMIN)
        elif len(roles) == 1:
            # An unmatched listener must not stop delivery to other plugins.
            scope.append(SenderRoleFilter(next(iter(roles))))
        self.event_filters[:0] = scope
        if regex is not None:
            self.event_filters.append(RegexFilter(regex))
        if command is not None:
            self.event_filters.append(command)

    def set_command_permission(self, permission: PermissionType) -> None:
        """Apply a command permission during registration, reload or a live edit.

        Args:
            permission: New permission replacing any previous sender restriction.
        """
        for index, item in enumerate(self.event_filters):
            if isinstance(item, PermissionTypeFilter):
                item.permission_type = permission
                return
            if isinstance(item, SenderRoleFilter):
                self.event_filters[index] = PermissionTypeFilter(permission)
                return
        self.event_filters.insert(0, PermissionTypeFilter(permission))

    def __lt__(self, other: StarHandlerMetadata):
        """定义小于运算符以支持优先队列"""
        return self.extras_configs.get("priority", 0) < other.extras_configs.get(
            "priority",
            0,
        )
