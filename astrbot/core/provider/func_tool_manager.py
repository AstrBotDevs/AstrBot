from __future__ import annotations

import asyncio
import copy
import json
import os
import tempfile
import threading
import urllib.parse
import weakref
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import aiohttp
from deprecated import deprecated

from astrbot import logger
from astrbot.core import sp
from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.mcp_selection import selected_mcp_servers
from astrbot.core.resource_settings import (
    SETTINGS_SCOPE,
    global_settings,
    legacy_setting,
    tool_ref,
    update_setting,
)
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

DEFAULT_MCP_CONFIG = {"mcpServers": {}}

DEFAULT_MCP_INIT_TIMEOUT_SECONDS = 180.0
DEFAULT_ENABLE_MCP_TIMEOUT_SECONDS = 180.0
MCP_INIT_TIMEOUT_ENV = "ASTRBOT_MCP_INIT_TIMEOUT"
ENABLE_MCP_TIMEOUT_ENV = "ASTRBOT_MCP_ENABLE_TIMEOUT"
MAX_MCP_TIMEOUT_SECONDS = 300.0


class MCPInitError(Exception):
    """Base exception for MCP initialization failures."""


class MCPInitTimeoutError(asyncio.TimeoutError, MCPInitError):
    """Raised when MCP client initialization exceeds the configured timeout."""


class MCPAllServicesFailedError(MCPInitError):
    """Raised when all configured MCP services fail to initialize."""


class MCPShutdownTimeoutError(asyncio.TimeoutError):
    """Raised when MCP shutdown exceeds the configured timeout."""

    def __init__(self, names: list[str], timeout: float) -> None:
        self.names = names
        self.timeout = timeout
        message = f"MCP 服务关闭超时（{timeout:g} 秒）：{', '.join(names)}"
        super().__init__(message)


@dataclass
class MCPInitSummary:
    total: int
    success: int
    failed: list[str]


@dataclass
class _MCPServerRuntime:
    name: str
    client: MCPClient
    shutdown_event: asyncio.Event
    lifecycle_task: asyncio.Task[None]


class _MCPClientDictView(Mapping[str, MCPClient]):
    """Read-only view of MCP clients derived from runtime state."""

    def __init__(self, runtime: dict[str, _MCPServerRuntime]) -> None:
        self._runtime = runtime

    def __getitem__(self, key: str) -> MCPClient:
        return self._runtime[key].client

    def __iter__(self):
        return iter(self._runtime)

    def __len__(self) -> int:
        return len(self._runtime)


def _resolve_timeout(
    timeout: float | int | str | None = None,
    *,
    env_name: str = MCP_INIT_TIMEOUT_ENV,
    default: float = DEFAULT_MCP_INIT_TIMEOUT_SECONDS,
) -> float:
    """Resolve timeout with precedence: explicit argument > env value > default."""
    source = f"环境变量 {env_name}"
    if timeout is None:
        timeout = os.getenv(env_name, str(default))
    else:
        source = "显式参数 timeout"

    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError):
        logger.warning(
            f"超时配置（{source}）={timeout!r} 无效，使用默认值 {default:g} 秒。"
        )
        return default

    if timeout_value <= 0:
        logger.warning(
            f"超时配置（{source}）={timeout_value:g} 必须大于 0，使用默认值 {default:g} 秒。"
        )
        return default

    if timeout_value > MAX_MCP_TIMEOUT_SECONDS:
        logger.warning(
            f"超时配置（{source}）={timeout_value:g} 过大，已限制为最大值 "
            f"{MAX_MCP_TIMEOUT_SECONDS:g} 秒，以避免长时间等待。"
        )
        return MAX_MCP_TIMEOUT_SECONDS

    return timeout_value


SUPPORTED_TYPES = [
    "string",
    "number",
    "object",
    "array",
    "boolean",
]  # json schema 支持的数据类型

PY_TO_JSON_TYPE = {
    "int": "number",
    "float": "number",
    "bool": "boolean",
    "str": "string",
    "dict": "object",
    "list": "array",
    "tuple": "array",
    "set": "array",
}
# alias
FuncTool = FunctionTool


def _prepare_config(config: dict) -> dict:
    """准备配置，处理嵌套格式"""
    if config.get("mcpServers"):
        first_key = next(iter(config["mcpServers"]))
        config = config["mcpServers"][first_key].copy()
    config.pop("active", None)
    return config


async def _quick_test_mcp_connection(config: dict) -> tuple[bool, str]:
    """快速测试 MCP 服务器可达性"""
    import aiohttp

    cfg = _prepare_config(config.copy())

    url = cfg["url"]
    headers = cfg.get("headers", {})
    timeout = cfg.get("timeout", 10)

    try:
        async with aiohttp.ClientSession() as session:
            if (cfg.get("transport") or cfg.get("type")) == "streamable_http":
                test_payload = {
                    "jsonrpc": "2.0",
                    "method": "initialize",
                    "id": 0,
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.2.3"},
                    },
                }
                async with session.post(
                    url,
                    headers={
                        **headers,
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=test_payload,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    if response.status == 200:
                        return True, ""
                    return False, f"HTTP {response.status}: {response.reason}"
            else:
                async with session.get(
                    url,
                    headers={
                        **headers,
                        "Accept": "application/json, text/event-stream",
                    },
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as response:
                    if response.status == 200:
                        return True, ""
                    return False, f"HTTP {response.status}: {response.reason}"

    except TimeoutError:
        return False, f"连接超时: {timeout}秒"
    except Exception as e:
        return False, f"{e!s}"


class _PermissionGuardedTool(FunctionTool):
    """Transparent proxy that checks per-tool permissions before delegating.

    Only wraps tools contributed to the manager by plugins and MCP servers.

    The ``handler`` field is intentionally kept ``None`` so that
    ``FunctionToolExecutor._execute_local`` falls through to the
    ``is_override_call`` branch and invokes our ``call()`` instead of
    calling the raw handler directly.  This ensures the permission
    check runs for *every* invocation path.
    """

    def __init__(
        self,
        tool: FunctionTool,
        manager: FunctionToolManager,
    ) -> None:
        # Do NOT pass handler to the parent — keep self.handler = None
        # so the tool executor always routes through our call().
        super().__init__(
            name=tool.name,
            description=tool.description,
            parameters=getattr(tool, "parameters", {}),
            is_background_task=tool.is_background_task,
            execution_timeout=tool.execution_timeout,
        )
        self._wrapped = tool
        self._mgr = manager
        # Mirror mutable state from the underlying tool
        self.active = getattr(tool, "active", True)
        self.handler_module_path = getattr(tool, "handler_module_path", None)
        self.resource_ref = tool_ref(tool)

    async def check_permission(self, context: Any) -> str | None:
        """Check per-tool permission for the caller context.

        Args:
            context: Active tool execution context wrapper.

        Returns:
            An error message when denied, or None when allowed.
        """
        return await self._mgr._check_tool_permission(
            self.name, context, self.resource_ref.key
        )

    async def call(self, context: Any, **kwargs: Any) -> Any:
        import inspect as _inspect

        error = await self.check_permission(context)
        if error is not None:
            return error

        # @filter.llm_tool decorated tools have a handler attribute, which is the actual callable.
        if self._wrapped.handler is not None:
            event = context.context.event
            result = self._wrapped.handler(event, **kwargs)
            if _inspect.isasyncgen(result):
                last: Any = None
                async for item in result:
                    last = item
                return last
            if _inspect.isawaitable(result):
                return await result
            return result

        # If the tool has a "call" method that is not the default FunctionTool.call, invoke it.
        call_override = getattr(type(self._wrapped), "call", None)
        if call_override is not None and call_override is not FunctionTool.call:
            return await self._wrapped.call(context, **kwargs)

        # Compatibility fallback: if the tool has a "run" method, invoke it. This is for legacy tools that don't use the new handler/call interface.
        run = getattr(self._wrapped, "run", None)
        if run is not None:
            event = context.context.event
            result = run(event, **kwargs)
            if _inspect.isasyncgen(result):
                last: Any = None
                async for item in result:
                    last = item
                return last
            if _inspect.isawaitable(result):
                return await result
            return result

        return "error: tool has no callable handler"


class FunctionToolManager:
    def __init__(self) -> None:
        self.func_list: list[FuncTool] = []
        """Tools contributed by plugins and MCP servers."""

        self._mcp_server_runtime: dict[str, _MCPServerRuntime] = {}
        """MCP runtime metadata, keyed by server name. Updated atomically on MCP lifecycle changes."""
        self._mcp_server_runtime_view = MappingProxyType(self._mcp_server_runtime)
        self._mcp_client_dict_view = _MCPClientDictView(self._mcp_server_runtime)
        self._timeout_mismatch_warned = False
        self._timeout_warn_lock = threading.Lock()
        self._runtime_lock = asyncio.Lock()
        self._mcp_starting: set[str] = set()
        self._mcp_change_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._init_timeout_default = _resolve_timeout(
            timeout=None,
            env_name=MCP_INIT_TIMEOUT_ENV,
            default=DEFAULT_MCP_INIT_TIMEOUT_SECONDS,
        )
        self._enable_timeout_default = _resolve_timeout(
            timeout=None,
            env_name=ENABLE_MCP_TIMEOUT_ENV,
            default=DEFAULT_ENABLE_MCP_TIMEOUT_SECONDS,
        )
        self._warn_on_timeout_mismatch(
            self._init_timeout_default,
            self._enable_timeout_default,
        )

    @property
    def mcp_client_dict(self) -> Mapping[str, MCPClient]:
        """Read-only compatibility view for external callers that still read mcp_client_dict.

        Note: Mutating this mapping is unsupported and will raise TypeError.
        """
        return self._mcp_client_dict_view

    @property
    def mcp_server_runtime_view(self) -> Mapping[str, _MCPServerRuntime]:
        """Read-only view of MCP runtime metadata for external callers."""
        return self._mcp_server_runtime_view

    @property
    @deprecated(reason="Use mcp_server_runtime_view instead.")
    def mcp_server_runtime(self) -> Mapping[str, _MCPServerRuntime]:
        """Backward-compatible read-only view (deprecated). Do not mutate.

        Note: Mutations are not supported and will raise TypeError.
        """
        return self._mcp_server_runtime_view

    def empty(self) -> bool:
        return len(self.func_list) == 0

    def spec_to_func(
        self,
        name: str,
        func_args: list[dict],
        desc: str,
        handler: Callable[..., Awaitable[Any] | AsyncGenerator[Any]],
    ) -> FuncTool:
        params = {
            "type": "object",  # hard-coded here
            "properties": {},
        }
        for param in func_args:
            p = copy.deepcopy(param)
            p.pop("name", None)
            params["properties"][param["name"]] = p
        return FuncTool(
            name=name,
            parameters=params,
            description=desc,
            handler=handler,
        )

    def add_func(
        self,
        name: str,
        func_args: list,
        desc: str,
        handler: Callable[..., Awaitable[Any] | AsyncGenerator[Any]],
    ) -> None:
        """添加函数调用工具

        @param name: 函数名
        @param func_args: 函数参数列表，格式为 [{"type": "string", "name": "arg_name", "description": "arg_description"}, ...]
        @param desc: 函数描述
        @param func_obj: 处理函数
        """
        # check if the tool has been added before
        self.remove_func(name)

        self.func_list.append(
            self.spec_to_func(
                name=name,
                func_args=func_args,
                desc=desc,
                handler=handler,
            ),
        )
        logger.info(f"Added llm tool: {name}")

    def remove_func(self, name: str) -> None:
        """删除一个函数调用工具。"""
        for i, f in enumerate(self.func_list):
            if f.name == name:
                self.func_list.pop(i)
                break

    def get_func(self, name) -> FuncTool | None:
        # 优先返回已激活的工具（后加载的覆盖前面的，与 ToolSet.add_tool 保持一致）
        # 使用 getattr(..., True) 与 ToolSet.add_tool 保持一致：没有 active 属性的工具视为已激活
        for f in reversed(self.func_list):
            if f.name == name and getattr(f, "active", True):
                return f
        # 退化则拿最后一个同名工具
        for f in reversed(self.func_list):
            if f.name == name:
                return f
        return None

    def _default_permission(self, tool_name: str) -> str:
        """Compute the fallback permission for a plugin or MCP tool.

        Tools default to ``"member"`` when no restriction is configured."""
        return "member"

    async def _check_tool_permission(
        self,
        tool_name: str,
        context: Any,
        resource_key: str | None = None,
    ) -> str | None:
        """Return an error string if the caller lacks permission, or None.

        Permission is resolved from
        ``tool_permissions`` in SharedPreferences (``_default`` key). When
        no explicit entry exists the tool inherits the fallback
        ``_default_permission``."""
        try:
            perms_raw = await legacy_setting("tool_permissions", {})
        except Exception:
            perms_raw = {}
        defaults = perms_raw.get("_default", {}) if isinstance(perms_raw, dict) else {}
        effective = defaults.get(tool_name)
        if resource_key:
            settings = await sp.get_async(SETTINGS_SCOPE, "global", resource_key, {})
            # A retained MCP tool may have been disabled since discovery.
            if (
                resource_key.startswith("mcp_servers/")
                and settings.get("enabled") is False
            ):
                return f"error: MCP tool '{tool_name}' is disabled."
            effective = settings.get("permission", effective)
        if effective is None:
            effective = self._default_permission(tool_name)

        if effective != "admin":
            return None  # member or unknown → pass

        try:
            event = context.context.event
        except AttributeError:
            event = None
        from astrbot.core.agent.runtime import get_agent_permissions

        if event is None or not get_agent_permissions(context).is_admin:
            sender_id = getattr(event, "get_sender_id", lambda: "unknown")()
            return (
                f"error: Permission denied. The tool '{tool_name}' requires admin "
                f"privileges. Your ID: {sender_id}. "
                "Ask admin to configure in WebUI → Extension → Components."
            )
        return None

    def get_full_tool_set(self, *, mcp_settings: dict | None = None) -> ToolSet:
        """Return the registered plugin and MCP tools with permission checks.

        Args:
            mcp_settings: The effective profile's MCP section, if available.

        Returns:
            A tool set that prefers active tools and uses the latest registration
            when tools with the same name have the same active state.
        """
        tool_set = ToolSet()
        for tool in self.get_registered_tools(mcp_settings=mcp_settings):
            tool_set.add_tool(tool)
        return tool_set

    def get_registered_tools(
        self, *, mcp_settings: dict | None = None
    ) -> list[FunctionTool]:
        """Return permission-guarded tools before model names are deduplicated.

        Args:
            mcp_settings: The effective profile's MCP section, if available.

        Returns:
            Request-local wrappers for plugin tools and allowed MCP servers.
        """
        servers = selected_mcp_servers(mcp_settings)
        return [
            _PermissionGuardedTool(tool, self)
            for tool in self.func_list
            if servers is None
            or not isinstance(tool, MCPTool)
            or tool.mcp_server_name in servers
        ]

    @staticmethod
    def _log_safe_mcp_debug_config(cfg: dict) -> None:
        # 仅记录脱敏后的摘要，避免泄露 command/args/url 中的敏感信息
        if "command" in cfg:
            cmd = cfg["command"]
            executable = str(cmd[0] if isinstance(cmd, (list, tuple)) and cmd else cmd)
            args_val = cfg.get("args", [])
            args_count = (
                len(args_val)
                if isinstance(args_val, (list, tuple))
                else (0 if args_val is None else 1)
            )
            logger.debug(f"  命令可执行文件: {executable}, 参数数量: {args_count}")
            return

        if "url" in cfg:
            parsed = urllib.parse.urlparse(str(cfg["url"]))
            host = parsed.hostname or ""
            scheme = parsed.scheme or "unknown"
            try:
                port = f":{parsed.port}" if parsed.port else ""
            except ValueError:
                port = ""
            logger.debug(f"  主机: {scheme}://{host}{port}")

    async def init_mcp_clients(
        self, raise_on_all_failed: bool = False
    ) -> MCPInitSummary:
        """从项目根目录读取 mcp_server.json 文件，初始化 MCP 服务列表。文件格式如下：
        ```
        {
            "mcpServers": {
                "weather": {
                    "command": "uv",
                    "args": [
                        "--directory",
                        "/ABSOLUTE/PATH/TO/PARENT/FOLDER/weather",
                        "run",
                        "weather.py"
                    ]
                }
            }
            ...
        }
        ```

        Timeout behavior:
        - 初始化超时使用环境变量 ASTRBOT_MCP_INIT_TIMEOUT 或默认值。
        - 动态启用超时使用 ASTRBOT_MCP_ENABLE_TIMEOUT（独立于初始化超时）。
        """
        data_dir = get_astrbot_data_path()

        mcp_json_file = os.path.join(data_dir, "mcp_server.json")
        if not os.path.exists(mcp_json_file):
            # 配置文件不存在错误处理
            with open(mcp_json_file, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_MCP_CONFIG, f, ensure_ascii=False, indent=4)
            logger.info(f"未找到 MCP 服务配置文件，已创建默认配置文件 {mcp_json_file}")
            return MCPInitSummary(total=0, success=0, failed=[])

        with open(mcp_json_file, encoding="utf-8") as f:
            mcp_server_json_obj: dict[str, dict] = json.load(f)["mcpServers"]

        init_timeout = self._init_timeout_default
        timeout_display = f"{init_timeout:g}"

        active_configs: list[tuple[str, dict, asyncio.Event]] = []
        for name, cfg in mcp_server_json_obj.items():
            if cfg.get("active", True):
                shutdown_event = asyncio.Event()
                active_configs.append((name, cfg, shutdown_event))

        if not active_configs:
            return MCPInitSummary(total=0, success=0, failed=[])

        logger.info(f"等待 {len(active_configs)} 个 MCP 服务初始化...")

        init_tasks = [
            asyncio.create_task(
                self._start_mcp_server(
                    name=name,
                    cfg=cfg,
                    shutdown_event=shutdown_event,
                    timeout=init_timeout,
                ),
                name=f"mcp-init:{name}",
            )
            for (name, cfg, shutdown_event) in active_configs
        ]
        results = await asyncio.gather(*init_tasks, return_exceptions=True)

        success_count = 0
        failed_services: list[str] = []

        for (name, cfg, _), result in zip(active_configs, results, strict=False):
            if isinstance(result, Exception):
                if isinstance(result, MCPInitTimeoutError):
                    logger.error(
                        f"Connected to MCP server {name} timeout ({timeout_display} seconds)"
                    )
                else:
                    logger.error(f"Failed to initialize MCP server {name}: {result}")
                self._log_safe_mcp_debug_config(cfg)
                failed_services.append(name)
                async with self._runtime_lock:
                    self._mcp_server_runtime.pop(name, None)
                continue

            success_count += 1

        if failed_services:
            logger.warning(
                f"The following MCP services failed to initialize: {', '.join(failed_services)}. "
                f"Please check the mcp_server.json file and server availability."
            )

        summary = MCPInitSummary(
            total=len(active_configs), success=success_count, failed=failed_services
        )
        logger.info(
            f"MCP services initialization completed: {summary.success}/{summary.total} successful, {len(summary.failed)} failed."
        )
        if summary.total > 0 and summary.success == 0:
            msg = "All MCP services failed to initialize, please check the mcp_server.json and server availability."
            if raise_on_all_failed:
                raise MCPAllServicesFailedError(msg)
            logger.error(msg)
        return summary

    async def _start_mcp_server(
        self,
        name: str,
        cfg: dict,
        *,
        shutdown_event: asyncio.Event | None = None,
        timeout: float,
    ) -> None:
        """Initialize MCP server with timeout and register task/event together.

        This method is idempotent. If the server is already running, the existing
        runtime is kept and the new config is ignored.
        """
        servers = cfg.get("mcpServers", {})
        if not isinstance(servers, dict):
            raise MCPInitError("mcpServers must be an object")
        if not isinstance(next(iter(servers.values()), {}), dict):
            raise MCPInitError("MCP server configuration must be an object")
        async with self._runtime_lock:
            if name in self._mcp_server_runtime or name in self._mcp_starting:
                logger.warning(
                    f"Connected to MCP server {name}, ignoring this startup request (timeout={timeout:g})."
                )
                self._log_safe_mcp_debug_config(cfg)
                return
            namespace = MCPTool.server_namespace(name)
            for other in self._mcp_server_runtime.keys() | self._mcp_starting:
                if MCPTool.server_namespace(other) == namespace:
                    raise MCPInitError(
                        f"MCP servers {name!r} and {other!r} share tool namespace "
                        f"{namespace!r}. Rename one server."
                    )
            self._mcp_starting.add(name)

        if shutdown_event is None:
            shutdown_event = asyncio.Event()

        mcp_client = MCPClient()
        mcp_client.name = name

        connect_done = asyncio.Event()
        connect_error: BaseException | None = None

        async def connect_and_lifecycle() -> None:
            # Single task that handles connect, lifecycle, and cleanup.

            nonlocal connect_error
            try:
                await mcp_client.connect_to_server(cfg, name)
                await mcp_client.list_tools_and_save()
                # Register tools. Build every tool before touching func_list so
                # a rejected tool schema leaves the previous registration
                # intact. Failures are routed through connect_error instead of
                # letting this task die silently and hitting the timeout.
                registered_tools = [
                    MCPTool(
                        mcp_tool=tool,
                        mcp_client=mcp_client,
                        mcp_server_name=name,
                    )
                    for tool in mcp_client.tools
                ]
                inactive_names = (
                    await legacy_setting("inactivated_llm_tools", [])
                    if registered_tools
                    else []
                )
                settings = await global_settings() if registered_tools else {}
                for tool in registered_tools:
                    tool.active = settings.get(tool_ref(tool).key, {}).get(
                        "enabled", tool.name not in inactive_names
                    )
                existing = [
                    tool
                    for tool in self.func_list
                    if not (isinstance(tool, MCPTool) and tool.mcp_server_name == name)
                ]
                used_names = {tool.name for tool in existing}
                for tool in registered_tools:
                    if tool.name in used_names:
                        raise MCPInitError(
                            f"MCP server {name!r} has a duplicate tool name {tool.name!r}."
                        )
                    used_names.add(tool.name)
                self.func_list = [*existing, *registered_tools]
            except asyncio.CancelledError:
                # cleanup on cancellation
                try:
                    await mcp_client.cleanup()
                except BaseException:
                    pass
                raise
            except Exception as e:
                connect_error = e
                try:
                    await mcp_client.cleanup()
                except Exception:
                    pass
                connect_done.set()
                return

            logger.info(
                f"Connected to MCP server {name}, "
                f"Tools: {[t.name for t in mcp_client.tools]}"
            )

            connect_done.set()

            try:
                await shutdown_event.wait()
                logger.info(f"Received shutdown signal for MCP client {name}")
            except asyncio.CancelledError:
                logger.debug(f"MCP client {name} task was cancelled")
                raise
            finally:
                # Cleanup in the same task that entered the anyio contexts:
                # asyncio.shield() would schedule the coroutine as a separate
                # Task, and anyio cancel scopes cannot exit across tasks (#9068).
                # Absorb late cancellations so a forced shutdown cannot abort
                # the cleanup halfway.
                task = asyncio.current_task()
                while True:
                    try:
                        await self._terminate_mcp_client(name)
                        break
                    except asyncio.CancelledError:
                        # Task.uncancel() is 3.11+; on 3.10 absorbing the
                        # cancellation is sufficient.
                        if task is not None and hasattr(task, "uncancel"):
                            task.uncancel()

        lifecycle_task = asyncio.create_task(
            connect_and_lifecycle(), name=f"mcp-client:{name}"
        )
        async with self._runtime_lock:
            self._mcp_server_runtime[name] = _MCPServerRuntime(
                name=name,
                client=mcp_client,
                shutdown_event=shutdown_event,
                lifecycle_task=lifecycle_task,
            )
            self._mcp_starting.discard(name)

        try:
            await asyncio.wait_for(connect_done.wait(), timeout=timeout)
        except (TimeoutError, asyncio.CancelledError) as e:
            lifecycle_task.cancel()
            await asyncio.gather(lifecycle_task, return_exceptions=True)
            async with self._runtime_lock:
                self._mcp_starting.discard(name)
                self._mcp_server_runtime.pop(name, None)
            if isinstance(e, asyncio.TimeoutError):
                raise MCPInitTimeoutError(
                    f"Connected to MCP server {name} timeout ({timeout:g} seconds)"
                ) from e
            raise

        if connect_error is not None:
            async with self._runtime_lock:
                self._mcp_starting.discard(name)
                self._mcp_server_runtime.pop(name, None)
            raise connect_error

    async def _shutdown_runtimes(
        self,
        runtimes: list[_MCPServerRuntime],
        timeout: float,
        *,
        strict: bool = True,
    ) -> list[str]:
        """Shutdown runtimes and wait for lifecycle tasks to complete."""
        lifecycle_tasks = [
            runtime.lifecycle_task
            for runtime in runtimes
            if not runtime.lifecycle_task.done()
        ]
        if not lifecycle_tasks:
            return []

        for runtime in runtimes:
            runtime.shutdown_event.set()

        try:
            results = await asyncio.wait_for(
                asyncio.gather(*lifecycle_tasks, return_exceptions=True),
                timeout=timeout,
            )
        except TimeoutError:
            pending_names = [
                runtime.name
                for runtime in runtimes
                if not runtime.lifecycle_task.done()
            ]
            for task in lifecycle_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*lifecycle_tasks, return_exceptions=True)
            if strict:
                raise MCPShutdownTimeoutError(pending_names, timeout)
            logger.warning(
                "MCP server shutdown timeout (%s seconds), the following servers were not fully closed: %s",
                f"{timeout:g}",
                ", ".join(pending_names),
            )
            return pending_names
        else:
            for result in results:
                if isinstance(result, asyncio.CancelledError):
                    logger.debug("MCP lifecycle task was cancelled during shutdown.")
                elif isinstance(result, Exception):
                    logger.error(
                        "MCP lifecycle task failed during shutdown.",
                        exc_info=(type(result), result, result.__traceback__),
                    )
        return []

    async def _cleanup_mcp_client_safely(
        self, mcp_client: MCPClient, name: str
    ) -> None:
        """安全清理单个 MCP 客户端，避免清理异常中断主流程。"""
        try:
            await mcp_client.cleanup()
        except Exception as cleanup_exc:  # noqa: BLE001 - only log here
            logger.error(
                f"Failed to cleanup MCP client resources {name}: {cleanup_exc}"
            )

    async def _terminate_mcp_client(self, name: str) -> None:
        """关闭并清理MCP客户端"""
        async with self._runtime_lock:
            runtime = self._mcp_server_runtime.get(name)
        # Revoke retained references before cleanup can yield or reconnect.
        for tool in self.func_list:
            if isinstance(tool, MCPTool) and tool.mcp_server_name == name:
                tool.active = False
        if runtime:
            client = runtime.client
            # 关闭MCP连接
            await self._cleanup_mcp_client_safely(client, name)
            # 移除关联的FuncTool
            self.func_list = [
                f
                for f in self.func_list
                if not (isinstance(f, MCPTool) and f.mcp_server_name == name)
            ]
            async with self._runtime_lock:
                self._mcp_server_runtime.pop(name, None)
                self._mcp_starting.discard(name)
            logger.info(f"Disconnected from MCP server {name}")
            return

        # Runtime missing but stale tools may still exist after failed flows.
        self.func_list = [
            f
            for f in self.func_list
            if not (isinstance(f, MCPTool) and f.mcp_server_name == name)
        ]
        async with self._runtime_lock:
            self._mcp_starting.discard(name)

    @staticmethod
    async def test_mcp_server_connection(config: dict) -> list[str]:
        if "url" in config and (config.get("transport") or config.get("type")):
            success, error_msg = await _quick_test_mcp_connection(config)
            if not success:
                raise Exception(error_msg)

        mcp_client = MCPClient()
        try:
            logger.debug("Testing MCP server connection.")
            await mcp_client.connect_to_server(config, "test")
            tools_res = await mcp_client.list_tools_and_save()
            tool_names = [tool.name for tool in tools_res.tools]
        finally:
            logger.debug("Cleaning up MCP client after testing connection.")
            await mcp_client.cleanup()
        return tool_names

    async def enable_mcp_server(
        self,
        name: str,
        config: dict,
        shutdown_event: asyncio.Event | None = None,
        timeout: float | int | str | None = None,
    ) -> None:
        """Enable a new MCP server and initialize it.

        Args:
            name: The name of the MCP server.
            config: Configuration for the MCP server.
            shutdown_event: Event to signal when the MCP client should shut down.
            timeout: Timeout in seconds for initialization.
                Uses ASTRBOT_MCP_ENABLE_TIMEOUT by default (separate from init timeout).

        Raises:
            MCPInitTimeoutError: If initialization does not complete within timeout.
            Exception: If there is an error during initialization.
        """
        if timeout is None:
            timeout_value = self._enable_timeout_default
        else:
            timeout_value = _resolve_timeout(
                timeout=timeout,
                env_name=ENABLE_MCP_TIMEOUT_ENV,
                default=self._enable_timeout_default,
            )
        await self._start_mcp_server(
            name=name,
            cfg=config,
            shutdown_event=shutdown_event,
            timeout=timeout_value,
        )

    async def disable_mcp_server(
        self,
        name: str | None = None,
        timeout: float = 10,
    ) -> None:
        """Disable an MCP server by its name.

        Args:
            name (str): The name of the MCP server to disable. If None, ALL MCP servers will be disabled.
            timeout (int): Timeout.

        Raises:
            MCPShutdownTimeoutError: If shutdown does not complete within timeout.
                Only raised when disabling a specific server (name is not None).

        """
        if name:
            async with self._runtime_lock:
                runtime = self._mcp_server_runtime.get(name)
            if runtime is None:
                return

            await self._shutdown_runtimes([runtime], timeout, strict=True)
        else:
            async with self._runtime_lock:
                runtimes = list(self._mcp_server_runtime.values())
            await self._shutdown_runtimes(runtimes, timeout, strict=False)

    def _warn_on_timeout_mismatch(
        self,
        init_timeout: float,
        enable_timeout: float,
    ) -> None:
        if init_timeout == enable_timeout:
            return
        with self._timeout_warn_lock:
            if self._timeout_mismatch_warned:
                return
            logger.info(
                "检测到 MCP 初始化超时与动态启用超时配置不同："
                "初始化使用 %s 秒，动态启用使用 %s 秒。如需一致，请设置相同值。",
                f"{init_timeout:g}",
                f"{enable_timeout:g}",
            )
            self._timeout_mismatch_warned = True

    def get_func_desc_openai_style(self, omit_empty_parameter_field=False) -> list:
        """获得 OpenAI API 风格的**已经激活**的工具描述"""
        tools = [f for f in self.func_list if f.active]
        toolset = ToolSet(tools)
        return toolset.openai_schema(
            omit_empty_parameter_field=omit_empty_parameter_field,
        )

    def get_func_desc_anthropic_style(self) -> list:
        """获得 Anthropic API 风格的**已经激活**的工具描述"""
        tools = [f for f in self.func_list if f.active]
        toolset = ToolSet(tools)
        return toolset.anthropic_schema()

    def get_func_desc_google_genai_style(self) -> dict:
        """获得 Google GenAI API 风格的**已经激活**的工具描述"""
        tools = [f for f in self.func_list if f.active]
        toolset = ToolSet(tools)
        return toolset.google_schema()

    @deprecated(reason="Use deactivate_llm_tool_async() instead.")
    def deactivate_llm_tool(self, name: str) -> bool:
        """停用一个已经注册的函数调用工具。

        Returns:
            如果没找到，会返回 False

        """
        func_tool = self.get_func(name)
        if func_tool is not None:
            func_tool.active = False

            ref = tool_ref(func_tool)
            settings = sp.get(ref.key, {}, scope=SETTINGS_SCOPE, scope_id="global")
            sp.put(
                ref.key,
                {**settings, "enabled": False},
                scope=SETTINGS_SCOPE,
                scope_id="global",
            )

            return True
        return False

    async def deactivate_llm_tool_async(self, name: str, *, tool=None) -> bool:
        """Persist deactivation before changing the registered tool's state."""
        tool = tool if tool is not None else self.get_func(name)
        if tool is None:
            return False
        await update_setting(tool_ref(tool), enabled=False)
        tool.active = False
        return True

    def activate_llm_tool(self, name: str, star_map: dict) -> bool:
        func_tool = self.get_func(name)
        if func_tool is not None:
            if func_tool.handler_module_path in star_map:
                if not star_map[func_tool.handler_module_path].activated:
                    raise ValueError(
                        f"此函数调用工具所属的插件 {star_map[func_tool.handler_module_path].name} 已被禁用，请先在管理面板启用再激活此工具。",
                    )

            func_tool.active = True

            ref = tool_ref(func_tool)
            settings = sp.get(ref.key, {}, scope=SETTINGS_SCOPE, scope_id="global")
            sp.put(
                ref.key,
                {**settings, "enabled": True},
                scope=SETTINGS_SCOPE,
                scope_id="global",
            )

            return True
        return False

    async def activate_llm_tool_async(
        self, name: str, star_map: dict, *, tool=None
    ) -> bool:
        """Enable a tool whose owning plugin is active."""
        tool = tool if tool is not None else self.get_func(name)
        if tool is None:
            return False
        owner = star_map.get(tool.handler_module_path)
        if owner is not None and not owner.activated:
            raise ValueError("Enable the owning plugin before enabling this tool.")
        await update_setting(tool_ref(tool), enabled=True)
        tool.active = True
        return True

    @property
    def mcp_config_path(self):
        data_dir = get_astrbot_data_path()
        return os.path.join(data_dir, "mcp_server.json")

    def load_mcp_config(self, *, strict: bool = False) -> dict:
        """Read the MCP registry.

        Args:
            strict: Propagate read errors so edits cannot overwrite an unreadable file.

        Returns:
            Saved connections, or the default registry on first use.
        """
        if not os.path.exists(self.mcp_config_path):
            # 配置文件不存在，创建默认配置
            os.makedirs(os.path.dirname(self.mcp_config_path), exist_ok=True)
            with open(self.mcp_config_path, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_MCP_CONFIG, f, ensure_ascii=False, indent=4)
            return DEFAULT_MCP_CONFIG

        try:
            with open(self.mcp_config_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            if strict:
                raise
            logger.error(f"加载 MCP 配置失败: {e}")
            return DEFAULT_MCP_CONFIG

    def save_mcp_config(self, config: dict) -> bool:
        try:
            # A failed write must leave the previous connections readable.
            path = os.path.realpath(self.mcp_config_path)
            fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(config, f, ensure_ascii=False, indent=4)
                os.replace(temp_path, path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            return True
        except Exception as e:
            logger.error(f"保存 MCP 配置失败: {e}")
            return False

    @staticmethod
    def validate_mcp_server_name(
        servers: dict, name: str, old_name: str | None = None
    ) -> None:
        """Reject duplicate names and collisions in the model's tool namespace.

        Args:
            servers: Existing saved connections, including earlier batch entries.
            name: Proposed new name.
            old_name: The name being replaced during a rename.

        Raises:
            ValueError: Another server owns the name or namespace.
        """
        if name in servers:
            raise ValueError(f"Server {name} already exists")
        namespace = MCPTool.server_namespace(name)
        for other, config in servers.items():
            if other == old_name or not isinstance(config, dict):
                continue
            if MCPTool.server_namespace(other) == namespace:
                raise ValueError(
                    f"Server {other!r} already uses tool namespace {namespace!r}. "
                    "Choose another server name."
                )

    @asynccontextmanager
    async def edit_mcp_servers(
        self, profile_lock: asyncio.Lock | None
    ) -> AsyncIterator[dict[str, dict]]:
        """Validate profile references and persist one registry snapshot together.

        Args:
            profile_lock: The dashboard's profile write lock, if applicable.

        Yields:
            Mutable saved connections. Perform network I/O outside this block.

        Raises:
            OSError: The changed registry could not be saved.
        """
        async with profile_lock or nullcontext():
            original = self.load_mcp_config(strict=True)
            updated = copy.deepcopy(original)
            yield updated.setdefault("mcpServers", {})
            if updated != original and not self.save_mcp_config(updated):
                raise OSError("Failed to save MCP configuration")

    async def apply_mcp_server(
        self,
        name: str,
        config: dict | None,
        *,
        restart: bool = True,
        timeout: float | None = None,
    ) -> None:
        """Apply a committed connection after any earlier change to the same name.

        Args:
            name: The saved server name.
            config: The expected connection, or None for removal.
            restart: Replace a running connection even if it is still connected.
            timeout: Optional startup timeout in seconds.
        """
        async with self._mcp_change_locks.setdefault(name, asyncio.Lock()):
            if self.load_mcp_config(strict=True)["mcpServers"].get(name) != config:
                return
            if config is None or not config.get("active", True):
                await self.disable_mcp_server(name, timeout=10)
                return
            if name in self._mcp_server_runtime:
                if not restart:
                    return
                await self.disable_mcp_server(name, timeout=10)
                # Another request can commit a newer endpoint during shutdown.
                if self.load_mcp_config(strict=True)["mcpServers"].get(name) != config:
                    return
            await self.enable_mcp_server(name, config, timeout=timeout)

    async def _fetch_modelscope_servers(self, access_token: str) -> dict[str, dict]:
        """Fetch usable connections without reading or changing local state."""
        url = "https://www.modelscope.cn/openapi/v1/mcp/servers/operational"
        headers = {
            "Authorization": f"Bearer {access_token.strip()}",
            "Content-Type": "application/json",
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    if response.status != 200:
                        raise RuntimeError(
                            f"ModelScope API 请求失败: HTTP {response.status}"
                        )
                    data = await response.json()
        except aiohttp.ClientError as exc:
            raise RuntimeError(f"网络连接错误: {exc!s}") from exc

        incoming = {}
        for server in data.get("data", {}).get("mcp_server_list", []):
            name = server.get("name")
            urls = server.get("operational_urls")
            if name and urls and urls[0].get("url"):
                incoming[name] = {
                    "url": urls[0]["url"],
                    "transport": "sse",
                    "active": True,
                    "provider": "modelscope",
                }
        return incoming

    async def sync_modelscope_mcp_servers(
        self,
        access_token: str,
        *,
        before_save: Callable[[set[str]], None] | None = None,
        profile_lock: asyncio.Lock | None = None,
    ) -> None:
        """Synchronize available MCP servers from ModelScope.

        Args:
            access_token: ModelScope API token.
            before_save: Check all changed names before writing or enabling any server.
            profile_lock: Coordinate the checks and save with profile writes.
        """
        incoming = await self._fetch_modelscope_servers(access_token)
        if not incoming:
            logger.warning("没有找到可用的 ModelScope MCP 服务器")
            return

        async with self.edit_mcp_servers(profile_lock) as servers:
            changed = set()
            for name, config in incoming.items():
                if name not in servers:
                    self.validate_mcp_server_name(servers, name)
                if servers.get(name) != config:
                    changed.add(name)
                    servers[name] = config
            if changed and before_save:
                before_save(changed)

        await asyncio.gather(
            *(
                self.apply_mcp_server(name, config, restart=name in changed)
                for name, config in incoming.items()
            )
        )
        logger.info(f"从 ModelScope 同步了 {len(incoming)} 个 MCP 服务器")

    def __str__(self) -> str:
        return str(self.func_list)

    def __repr__(self) -> str:
        return str(self.func_list)


# alias
FuncCall = FunctionToolManager
