"""Independent plugin conversations using the native turn lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import TYPE_CHECKING
from uuid import uuid4

from astrbot.core.agent.input import FileInput, ImageInput, InputComponent
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentSessionRef,
    AgentTurn,
    PrincipalType,
    TurnResult,
)
from astrbot.core.db.po import Conversation
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.provider.entities import ProviderRequest, ProviderType
from astrbot.core.provider.provider import Provider
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.trace import trace_execution

from .execution import create_native_runner
from .main_agent.builder import MainAgentBuildResult
from .main_agent.config import MainAgentBuildConfig
from .session import NativeAgentSession
from .subagents.context import SubAgentContext

if TYPE_CHECKING:
    from astrbot.core.agent.tool import ToolSet

    from .runtime import AstrAgentRuntime


class PluginAgentSession(NativeAgentSession):
    """A plugin-owned agent with no platform delivery or inherited persona."""

    is_main = False

    def __init__(
        self,
        runtime: AstrAgentRuntime,
        *,
        permissions: AgentPermissions,
        provider_id: str | None,
        provider_umo: str | None,
        system_prompt: str,
        tools: Callable[[], ToolSet | None],
        persistent: bool,
        max_steps: int,
    ) -> None:
        principal = permissions.principal
        if principal is None or principal.type != PrincipalType.PLUGIN:
            raise ValueError("An independent plugin agent requires a plugin principal")
        super().__init__(runtime, uuid4().hex, umo=None)
        self.plugin_id = principal.id
        self.permissions = permissions
        self.provider_id = provider_id
        self._provider_umo = provider_umo
        self._system_prompt = system_prompt
        self._tools = tools
        self.persistent = persistent
        self._max_steps = max_steps
        self._history: list[dict] = []
        self._token_usage = 0

    def _accepts_input(self, input: AgentInput) -> bool:
        event = input.event
        return (
            isinstance(event, AgentWakeupEvent)
            and event.agent_session == AgentSessionRef(self.runtime_name, self.id)
            and event.unified_msg_origin is None
            and event.agent_principal == self.permissions.principal
            and input.permissions == self.permissions
            and not input.send_to_user
        )

    def make_input(self, content: list[InputComponent]) -> AgentInput:
        """Build an internal input without copying an ambient sender or privileges."""
        # SDK callbacks can read this text. Never interpolate Host filesystem paths.
        lines = []
        for item in content:
            if isinstance(item, FileInput):
                lines.append(f"[file] {item.text or item.url or 'attachment'}")
            elif item.text:
                lines.append(item.text)
        event = AgentWakeupEvent(
            context=self.runtime.context,
            session=None,
            platform_meta=None,
            prompt="\n".join(lines),
            source="plugin",
            source_id=self.plugin_id,
            principal=self.permissions.principal,
            agent_session=AgentSessionRef(self.runtime_name, self.id),
            targetless=True,
        )
        event.set_input_components(content)
        return AgentInput(event, self.permissions, content=content, send_to_user=False)

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        """Keep the internal event alive throughout model and tool execution."""
        event = turn.input.event
        with (
            plugin_scope(self.plugin_id),
            event_context(event),
            trace_execution(event.trace),
        ):
            return await super().execute_turn(turn)

    def _build_config(self, turn: AgentTurn) -> MainAgentBuildConfig:
        config = MainAgentBuildConfig.from_config(self.runtime.context.get_config())
        config.max_steps = self._max_steps
        config.tool_schema_mode = "full"
        config.llm_compress_provider_id = ""
        return config

    async def _prepare_turn(
        self, turn: AgentTurn, build_config: MainAgentBuildConfig
    ) -> MainAgentBuildResult:
        context = self.runtime.context
        manager = context.provider_manager
        if self.provider_id is None:
            provider = await manager.get_using_provider_async(
                provider_type=ProviderType.CHAT_COMPLETION, umo=self._provider_umo
            )
        else:
            provider = await manager.get_provider_by_id(self.provider_id)
        if not isinstance(provider, Provider):
            raise ValueError("Chat provider unavailable for the plugin agent")
        self.provider_id = provider.meta().id
        self._provider_umo = None
        # Recheck named tools after queueing. They may have been disabled or removed.
        tools = self._tools()
        writer = None
        if self.persistent:
            writer = await context.conversation_manager.create_event_writer(
                self.id, plugin_id=self.plugin_id, link_display=False
            )
        content = turn.input.content or []
        request = ProviderRequest(
            prompt=turn.input.event.message_str,
            image_urls=[
                item.source for item in content if isinstance(item, ImageInput)
            ],
            contexts=writer.get_messages() if writer else self._history,
            func_tool=tools,
            conversation=Conversation(
                platform_id=None,
                user_id=None,
                cid=self.id,
                token_usage=self._token_usage,
            ),
        )
        request._set_core_section("instructions", self._system_prompt)
        runner = await create_native_runner(
            context,
            provider,
            request,
            build_config,
            SubAgentContext(
                context=context,
                event=turn.input.event,
                permissions=self.permissions,
                is_subagent=True,
                send_to_user=False,
                plugin_tools=tools,
            ),
            fallback_providers=[],
            writer=writer,
        )
        return MainAgentBuildResult(runner, request, provider, writer)

    async def _commit_history(
        self, history: list[dict], token_usage: int | None
    ) -> None:
        # Persisted turns use the revision-bound event writer instead.
        self._history = history
        self._token_usage = token_usage or 0

    async def history(self) -> list[dict]:
        """Read this session's committed history without consulting main chat state."""
        if not self.persistent:
            return deepcopy(self._history)
        writer = await self.runtime.context.conversation_manager.create_event_writer(
            self.id, plugin_id=self.plugin_id, link_display=False
        )
        return writer.get_messages()
