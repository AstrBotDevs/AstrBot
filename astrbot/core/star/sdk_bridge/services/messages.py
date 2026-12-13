from __future__ import annotations

from contextlib import aclosing
from typing import TYPE_CHECKING, Any

from astrbot_sdk.errors import InvalidRequest, NotFound

from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_session import MessageSesion as MessageSession

from ..convert import to_core_chain, to_core_message_type
from .assets import AssetStore

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


class MessageSendService:
    """Proactive message sending through the AstrBot platform manager."""

    capability_id = "message.send"

    def __init__(
        self,
        context: Context,
        store: AssetStore,
        bridge: Any = None,
    ) -> None:
        """Initialize the service.

        Args:
            context: AstrBot star context used for platform access.
            store: Asset store used to resolve asset references.
            bridge: Owner of the active event and stream tokens.
        """
        self._context = context
        self._store = store
        self._bridge = bridge

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve the send operation."""
        if operation == "send_streaming" and self._bridge is not None:
            source = self._bridge._agent_sources.get(payload.get("source_token"))
            token = payload.get("token")
            if source is None or not isinstance(token, str) or not token:
                raise InvalidRequest("Missing or expired stream source")
            client = self._bridge._require_client()

            async def chunks():
                async with aclosing(client.outbound_stream(token)) as stream:
                    async for item in stream:
                        yield MessageChain(
                            chain=to_core_chain(item, resolve_asset=self._store.resolve)
                        )

            async with aclosing(chunks()) as output:
                await source.send_streaming(output, payload.get("use_fallback") is True)
            return None
        if operation != "send":
            raise NotFound(f"unknown message operation: {operation}")
        umo = payload.get("umo")
        chain = payload.get("message")
        if umo is None or chain is None:
            raise InvalidRequest("message send requires umo and message")
        session = MessageSession(
            platform_name=umo.platform_id,
            message_type=to_core_message_type(umo.message_type),
            session_id=umo.session_id,
        )
        sent = await self._context.send_message(
            session,
            MessageChain(
                chain=to_core_chain(chain, resolve_asset=self._store.resolve),
            ),
        )
        if not sent:
            raise NotFound(f"platform not found: {umo.platform_id}")
        return {"message_id": ""}
