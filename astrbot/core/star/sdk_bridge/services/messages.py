from __future__ import annotations

from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.messages import MessageChain as SDKMessageChain

from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_session import MessageSesion as MessageSession

from ..convert import to_core_chain, to_core_message_type
from .assets import AssetStore

if TYPE_CHECKING:
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context


class MessageSendService:
    """Send through an active event or proactively to a target session."""

    capability_id = "message.send"

    def __init__(
        self,
        context: Context,
        store: AssetStore,
        sources: dict[str, AstrMessageEvent],
    ) -> None:
        """Initialize the service.

        Args:
            context: AstrBot star context used for platform access.
            store: Asset store used to resolve asset references.
            sources: Live event references owned by this plugin connection.
        """
        self._context = context
        self._store = store
        self._sources = sources

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Send to a session or reply through a live platform event.

        Args:
            operation: The requested send or reply operation.
            payload: An SDK chain with either a session or a live event token.

        Returns:
            A receipt for proactive sends or None for immediate replies.

        Raises:
            InvalidRequest: The payload is invalid or its event has expired.
            NotFound: The operation or target platform is unknown.
        """
        if operation not in {"send", "reply"}:
            raise NotFound(f"unknown message operation: {operation}")
        chain = payload.get("message")
        if not isinstance(chain, SDKMessageChain):
            raise InvalidRequest("message must be a message chain")
        if operation == "reply":
            token = payload.get("source_token")
            event = self._sources.get(token) if isinstance(token, str) else None
            if event is None:
                raise InvalidRequest("reply requires an active source event")
            quote = payload.get("quote", False)
            if not isinstance(quote, bool) or "umo" in payload:
                raise InvalidRequest("reply accepts a boolean quote and no destination")
            components = await to_core_chain(
                chain,
                resolve_asset=self._store.resolve_input,
                quote_event=event if quote else None,
            )
            # Resolving an attachment may outlive the originating callback.
            if self._sources.get(token) is not event:
                raise InvalidRequest("reply requires an active source event")
            await event.send(MessageChain(chain=components))
            return None

        umo = payload.get("umo")
        if umo is None:
            raise InvalidRequest("message send requires umo and message")
        session = MessageSession(
            platform_name=umo.platform_id,
            message_type=to_core_message_type(umo.message_type),
            session_id=umo.session_id,
        )
        sent = await self._context.send_message(
            session,
            MessageChain(
                chain=await to_core_chain(
                    chain, resolve_asset=self._store.resolve_input
                ),
            ),
        )
        if not sent:
            raise NotFound(f"platform not found: {umo.platform_id}")
        return {"message_id": ""}
