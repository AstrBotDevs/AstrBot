from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.tools import ToolDefinition

from astrbot.core.agent.tool import ToolSet
from astrbot.core.provider.register import llm_tools

if TYPE_CHECKING:
    from astrbot.core.agent.tool import FunctionTool


class ToolRegisterService:
    """Own static tools and the current Runner's dynamic tool references."""

    capability_id = "llm.tool.register"

    def __init__(self, module_path: str, make_stub: Callable[[str], Any]) -> None:
        self._module_path = module_path
        self._make_stub = make_stub
        # A static tool has no dynamic handler ID and cannot be unregistered by RPC.
        self._owned: dict[str, tuple[str | None, FunctionTool]] = {}
        self._staging = True
        self.enabled = True
        self.inactive_names: set[str] = set()

    def register(
        self,
        name: str,
        params: list[dict],
        description: str,
        handler: Callable,
        *,
        handler_id: str | None = None,
    ) -> None:
        """Bind a tool without replacing existing Core registrations.

        Args:
            name: Public tool name.
            params: Core parameter descriptors.
            description: Description supplied to the model.
            handler: Core callable proxying this tool.
            handler_id: Dynamic reference from the Runner, absent for static tools.

        Raises:
            InvalidRequest: The name is missing or already owned.
        """
        if not isinstance(name, str) or not name:
            raise InvalidRequest("Tool name must be a nonempty string")
        if name in self._owned or llm_tools.get_func(name) is not None:
            raise InvalidRequest(f"Tool name already registered: {name}")
        # add_func() would remove other owners' tools by name.
        tool = llm_tools.spec_to_func(name, params, description, handler)
        if handler_id is not None:
            # A running agent may retain a callable even after the Runner has
            # re-registered a tool with the same name and handler ID.
            async def invoke(event, **kwargs):
                if llm_tools.get_func(name) is not tool:
                    raise NotFound(f"Unknown or stale tool reference: {name}")
                return await handler(event, **kwargs)

            tool.handler = invoke
        tool.handler_module_path = self._module_path
        self._owned[name] = (handler_id, tool)
        if handler_id is None or not self._staging:
            tool.active = self.enabled and name not in self.inactive_names
            llm_tools.func_list.append(tool)

    def resolve(self, names: list[str] | tuple[str, ...] | None) -> ToolSet | None:
        """Select active tools owned by this installation.

        Args:
            names: Tool names requested by the Runner.

        Returns:
            The selected tools, or None when no tools were requested.

        Raises:
            InvalidRequest: A tool name or the collection is malformed.
            NotFound: A registration is missing, inactive or has been replaced.
        """
        if names is None:
            return None
        if not isinstance(names, (list, tuple)) or not all(
            isinstance(name, str) and name for name in names
        ):
            raise InvalidRequest("tools must contain nonempty tool names")
        if not names:
            return None
        tools = ToolSet()
        for name in names:
            owned = self._owned.get(name)
            tool = llm_tools.get_func(name)
            if tool is None or not tool.active or not owned or owned[1] is not tool:
                raise NotFound(f"active plugin tool not found: {name}")
            tools.add_tool(tool)
        return tools

    def activate_dynamic(self) -> None:
        """Publish startup registrations only after the handshake succeeds.

        Raises:
            InvalidRequest: Another owner claimed a name during asynchronous startup.
        """
        if not self._staging:
            return
        pending = [tool for ref, tool in self._owned.values() if ref is not None]
        for tool in pending:
            if llm_tools.get_func(tool.name) is not None:
                raise InvalidRequest(f"Tool name already registered: {tool.name}")
            tool.active = self.enabled and tool.name not in self.inactive_names
        llm_tools.func_list.extend(pending)
        self._staging = False

    def clear(self, *, dynamic_only: bool = False) -> None:
        """Release this installation's tools without removing newer replacements.

        Args:
            dynamic_only: Keep static declarations when only the Runner is restarting.
        """
        removed = set()
        for name, (ref, tool) in list(self._owned.items()):
            if dynamic_only and ref is None:
                continue
            # PluginManager applies scoped settings after startup, and a user may
            # toggle a live tool. A failed restart must not overwrite either value
            # with the default of a staged tool that was never published.
            if dynamic_only and not self._staging:
                if tool.active:
                    self.inactive_names.discard(name)
                else:
                    self.inactive_names.add(name)
            removed.add(id(tool))
            del self._owned[name]
        self._staging = True
        if removed:
            llm_tools.func_list[:] = [
                item for item in llm_tools.func_list if id(item) not in removed
            ]

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve registration requests scoped to one Runner."""
        if operation == "register":
            definition = payload.get("definition")
            handler_id = payload.get("handler_id")
            if not isinstance(definition, ToolDefinition):
                raise InvalidRequest("register requires a ToolDefinition")
            if not isinstance(handler_id, str) or not handler_id:
                raise InvalidRequest("register requires a handler_id")
            self.register(
                definition.name,
                [
                    {
                        "type": param.type,
                        "name": param.name,
                        "description": param.description,
                    }
                    for param in definition.params
                ],
                definition.description,
                self._make_stub(handler_id),
                handler_id=handler_id,
            )
            return {}
        if operation == "unregister":
            name = payload.get("name")
            handler_id = payload.get("handler_id")
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(handler_id, str)
                or not handler_id
            ):
                raise InvalidRequest("unregister requires a tool name and handler_id")
            owned = self._owned.get(name)
            if owned is None or owned[0] != handler_id:
                raise NotFound(f"Unknown or stale tool reference: {name}")
            del self._owned[name]
            llm_tools.func_list[:] = [
                tool for tool in llm_tools.func_list if tool is not owned[1]
            ]
            return {}
        raise NotFound(f"unknown tool operation: {operation}")
