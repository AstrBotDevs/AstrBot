import asyncio
import time
from typing import Any

from astrbot import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Plain
from astrbot.core.platform.astr_message_event import MessageSesion


class DingtalkMessageEvent(AstrMessageEvent):
    def __init__(
        self,
        message_str,
        message_obj,
        platform_meta,
        session_id,
        client: Any = None,
        adapter: "Any" = None,
    ) -> None:
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.client = client
        self.adapter = adapter

    async def send(self, message: MessageChain) -> None:
        """Sends a reply message, preferring an AI card for plain text when enabled.

        Args:
            message: Outbound message chain to deliver.
        """
        if not self.adapter:
            logger.error("DingTalk message send failed: missing adapter")
            return
        plain_text = self.adapter._message_chain_plain_text(message)
        incoming_message = getattr(self.message_obj, "raw_message", None)
        if (
            getattr(self.adapter, "send_plain_text_as_card", False)
            and plain_text
            and incoming_message is not None
            and hasattr(incoming_message, "conversation_type")
        ):
            if await self.adapter.send_text_card_with_incoming(
                incoming_message=incoming_message,
                message_id=getattr(self.message_obj, "message_id", ""),
                content=plain_text,
            ):
                # The base method records metrics and send state; it does not
                # deliver another platform message.
                await super().send(message)
                return
        await self._send_as_normal_message(message)

    async def send_streaming(self, generator, use_fallback: bool = False):
        """Streams a reply to a DingTalk AI card, falling back to normal delivery.

        Args:
            generator: Async generator yielding MessageChain chunks.
            use_fallback: Passed through to the base event metrics hook.
        """
        # The base method only records metrics and send state. It does not
        # iterate the generator, so the stream remains available below.
        await super().send_streaming(generator, use_fallback)

        if not self.adapter:
            logger.error("DingTalk streaming send failed: missing adapter")
            return await self._send_streaming_as_plain_text(generator)

        if not getattr(self.adapter, "card_template_id", ""):
            return await self._send_streaming_as_plain_text(generator)

        incoming_message = getattr(self.message_obj, "raw_message", None)
        if incoming_message is None or not hasattr(
            incoming_message, "conversation_type"
        ):
            return await self._send_streaming_as_plain_text(generator)

        card_token = await self.adapter.create_message_card(
            message_id=getattr(self.message_obj, "message_id", ""),
            incoming_message=incoming_message,
        )
        if not card_token:
            return await self._send_streaming_as_plain_text(generator)

        full_content = ""
        pending_chain = MessageChain()
        fallback_chain = None
        last_update_at = 0.0
        stream_updates_enabled = True
        update_interval = max(
            0.1,
            getattr(self.adapter, "card_update_interval", 0.35),
        )

        try:
            async for chain in generator:
                if fallback_chain is None:
                    fallback_chain = chain.derive(list(chain.chain))
                else:
                    fallback_chain.chain.extend(chain.chain)

                for segment in chain.chain:
                    if isinstance(segment, Plain):
                        full_content += segment.text
                    else:
                        pending_chain.chain.append(segment)

                now = time.monotonic()
                if (
                    stream_updates_enabled
                    and full_content
                    and now - last_update_at >= update_interval
                ):
                    # DingTalk's AI card streaming API expects each full repaint
                    # with isFull=True; sending only the delta would replace the
                    # visible content with that delta in this card template.
                    stream_updates_enabled = await self.adapter.send_card_message(
                        card_token=card_token,
                        content=full_content,
                        is_final=False,
                    )
                    last_update_at = now

            card_finalized = await self.adapter.send_card_message(
                card_token=card_token,
                content=full_content,
                is_final=True,
            )
        except (Exception, asyncio.CancelledError):
            await self.adapter.mark_message_card_failed(
                card_token=card_token,
                content="回复生成中断，请重试。",
            )
            raise

        if not card_finalized:
            await self.adapter.mark_message_card_failed(
                card_token=card_token,
                content="卡片输出失败，完整回复已通过普通消息发送。",
            )
            if fallback_chain is not None:
                fallback_chain.squash_plain()
                await self._send_as_normal_message(fallback_chain)
            return None

        if pending_chain.chain:
            await self.send(pending_chain)

        return None

    async def _send_streaming_as_plain_text(self, generator):
        buffer = None
        async for chain in generator:
            if not buffer:
                buffer = chain
            else:
                buffer.chain.extend(chain.chain)
        if not buffer:
            return None
        buffer.squash_plain()
        await self._send_as_normal_message(buffer)
        return None

    async def _send_as_normal_message(self, message: MessageChain) -> None:
        if not self.adapter:
            logger.error("DingTalk message send failed: missing adapter")
            return
        incoming_message = getattr(self.message_obj, "raw_message", None)
        if incoming_message is None:
            logger.error("DingTalk message send failed: missing raw incoming message")
            return
        if hasattr(incoming_message, "conversation_type"):
            await self.adapter.send_message_chain_with_incoming(
                incoming_message=incoming_message,
                message_chain=message,
            )
        else:
            # Card callbacks have no chatbot payload; preserve session routing.
            await self.adapter.send_by_session(
                MessageSesion(
                    platform_name=self.platform_meta.id,
                    message_type=self.get_message_type(),
                    session_id=self.session_id,
                ),
                message,
            )
        await super().send(message)
        return None
