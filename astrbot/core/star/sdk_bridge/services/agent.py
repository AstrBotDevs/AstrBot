from __future__ import annotations

from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.llm import AgentResponse

from astrbot.core.exceptions import EmptyModelOutputError, ProviderNotFoundError
from astrbot.core.platform.astr_message_event import event_context

from .llm import _text_chat_kwargs

if TYPE_CHECKING:
    from astrbot.core.agent.runtime import Principal
    from astrbot.core.star.context import Context

    from .tools import ToolRegisterService


def _build_event(
    umo: Any, sdk_event: Any, context: Context, principal: Principal
) -> Any:
    """Build the agent event for a plugin-initiated run.

    Args:
        umo: Target SDK session.
        sdk_event: Optional triggering SDK event.
        context: Host context used for message delivery.
        principal: Verified installation identity.

    Returns:
        A Host event scoped to the requested session.
    """
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.astrbot_message import MessageMember
    from astrbot.core.platform.message_session import MessageSession
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    from ..convert import to_umo_string

    session = MessageSession.from_str(to_umo_string(umo))
    event = AgentWakeupEvent(
        context=context,
        session=session,
        platform_meta=PlatformMetadata(
            name=sdk_event.platform.type if sdk_event else session.platform_id,
            description="SDK plugin agent run",
            id=session.platform_id,
        ),
        prompt=sdk_event.message.chain.text if sdk_event else "",
        source="plugin",
        principal=principal,
    )
    if sdk_event is not None:
        event.message_obj.sender = MessageMember(
            user_id=sdk_event.message.sender.id, nickname=sdk_event.message.sender.name
        )
    return event


class AgentRunService:
    """Serve the llm.agent capability by running the built-in tool-loop agent.

    The agent's toolset is scoped to the calling plugin's own registered
    tools; tool calls route back into the plugin through the usual stubs.
    """

    capability_id = "llm.agent"

    def __init__(
        self,
        context: Context,
        tools: ToolRegisterService,
        principal: Principal,
        store: Any = None,
    ) -> None:
        """Initialize the service.

        Args:
            context: AstrBot star context.
            tools: Tool registrations for the calling plugin.
            principal: Verified installation identity.
            store: Optional asset store for content part resolution.
        """
        self._context = context
        self._tools = tools
        self._principal = principal
        self._store = store

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve the run operation."""
        if operation != "run":
            raise NotFound(f"unknown agent operation: {operation}")
        umo = payload.get("umo")
        if umo is None:
            raise InvalidRequest("agent run requires a umo")

        tools = self._tools.resolve(payload.get("tools"))
        event = _build_event(umo, payload.get("event"), self._context, self._principal)
        try:
            provider_id = payload.get(
                "provider_id"
            ) or await self._context.get_current_chat_provider_id(
                event.unified_msg_origin
            )
            kwargs = await _text_chat_kwargs(
                payload,
                resolve_asset=self._store.resolve_input if self._store else None,
            )
            with event_context(event):
                response = await self._context.tool_loop_agent(
                    event=event,
                    chat_provider_id=provider_id,
                    tools=tools,
                    max_steps=int(payload.get("max_steps") or 30),
                    **kwargs,
                )
        except ProviderNotFoundError as exc:
            raise NotFound(str(exc)) from exc
        except EmptyModelOutputError as exc:
            raise InvalidRequest("agent did not produce a final response") from exc
        return {
            "response": AgentResponse(
                text=response.completion_text,
                reasoning_content=response.reasoning_content or None,
            ),
        }
