from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import aclosing
from typing import TYPE_CHECKING, Any

from astrbot_sdk.errors import InvalidRequest, NotFound

from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_session import MessageSesion as MessageSession

from ..convert import to_core_chain, to_core_message_type
from .assets import AssetStore

if TYPE_CHECKING:
    from astrbot_sdk.runtime.stdio_client import StdioPluginClient

    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context


class MessageSendService:
    """Proactive message sending through the AstrBot platform manager."""

    capability_id = "message.send"

    def __init__(
        self,
        context: Context,
        store: AssetStore,
        sources: Mapping[str, AstrMessageEvent],
        client: Callable[[], StdioPluginClient],
    ) -> None:
        """Initialize the service.

        Args:
            context: AstrBot star context used for platform access.
            store: Asset store used to resolve asset references.
            sources: Events associated with active invocation tokens.
            client: Resolve the Runner owning the outbound stream.
        """
        self._context = context
        self._store = store
        self._sources = sources
        self._client = client

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve the send operation."""
        if operation == "send_streaming":
            source = self._sources.get(payload.get("source_token"))
            token = payload.get("token")
            if source is None or not isinstance(token, str) or not token:
                raise InvalidRequest("Missing or expired stream source")
            client = self._client()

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
