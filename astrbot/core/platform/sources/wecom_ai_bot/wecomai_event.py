"""企业微信智能机器人事件处理模块，处理消息事件的发送和接收"""

import asyncio
from collections.abc import Awaitable, Callable

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import ActionRow, At, Image, Plain

from .wecomai_api import WecomAIBotAPIClient
from .wecomai_buttons import build_wecom_button_card
from .wecomai_queue_mgr import WecomAIQueueMgr
from .wecomai_webhook import WecomAIBotWebhookClient


class WecomAIBotMessageEvent(AstrMessageEvent):
    """企业微信智能机器人消息事件"""

    STREAM_FLUSH_INTERVAL = 0.5

    def __init__(
        self,
        message_str: str,
        message_obj,
        platform_meta,
        session_id: str,
        api_client: WecomAIBotAPIClient | None,
        queue_mgr: WecomAIQueueMgr,
        webhook_client: WecomAIBotWebhookClient | None = None,
        only_use_webhook_url_to_send: bool = False,
        long_connection_sender: (Callable[[str, dict], Awaitable[bool]] | None) = None,
        long_connection_update_sender: (
            Callable[[str, dict], Awaitable[bool]] | None
        ) = None,
    ) -> None:
        """初始化消息事件

        Args:
            message_str: 消息字符串
            message_obj: 消息对象
            platform_meta: 平台元数据
            session_id: 会话 ID
            api_client: API 客户端
            queue_mgr: Queue manager used by HTTP streaming replies.
            webhook_client: Optional proactive-message webhook client.
            only_use_webhook_url_to_send: Whether all output uses the webhook client.
            long_connection_sender: Sender for normal long-connection replies.
            long_connection_update_sender: Sender for template-card replacements.

        """
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.api_client = api_client
        self.queue_mgr = queue_mgr
        self.webhook_client = webhook_client
        self.only_use_webhook_url_to_send = only_use_webhook_url_to_send
        self.long_connection_sender = long_connection_sender
        self.long_connection_update_sender = long_connection_update_sender

    def discard_before_pipeline(
        self, reason: str, *, status: str = "discarded", error: str | None = None
    ) -> None:
        """Terminate a streaming webhook response for rejected ingress."""
        super().discard_before_pipeline(reason, status=status, error=error)
        raw = self.message_obj.raw_message
        if not isinstance(raw, dict):
            return
        queue = self.queue_mgr.back_queues.get(raw.get("stream_id", self.session_id))
        if queue is None:
            return
        if queue.full():
            queue.get_nowait()
            queue.task_done()
        queue.put_nowait({"type": "end", "data": "", "streaming": False})

    async def _mark_stream_complete(self, stream_id: str) -> None:
        back_queue = self.queue_mgr.get_or_create_back_queue(stream_id)
        await back_queue.put(
            {
                "type": "complete",
                "data": "",
                "streaming": False,
                "session_id": stream_id,
            },
        )

    @staticmethod
    async def _send(
        message_chain: MessageChain | None,
        stream_id: str,
        queue_mgr: WecomAIQueueMgr,
        streaming: bool = False,
        suppress_unsupported_log: bool = False,
    ):
        back_queue = queue_mgr.get_or_create_back_queue(stream_id)

        if not message_chain:
            await back_queue.put(
                {
                    "type": "end",
                    "data": "",
                    "streaming": False,
                },
            )
            return ""

        data = ""
        action_rows = [
            component
            for component in message_chain.chain
            if isinstance(component, ActionRow)
        ]
        template_card = (
            await asyncio.to_thread(build_wecom_button_card, action_rows)
            if action_rows
            else None
        )
        if template_card:
            await back_queue.put(
                {
                    "type": "template_card",
                    "template_card": template_card,
                    "streaming": streaming,
                    "session_id": stream_id,
                },
            )

        for comp in message_chain.chain:
            if isinstance(comp, At):
                data = f"@{comp.name} "
                await back_queue.put(
                    {
                        "type": "plain",
                        "data": data,
                        "streaming": streaming,
                        "session_id": stream_id,
                    },
                )
            elif isinstance(comp, Plain):
                data = comp.text
                await back_queue.put(
                    {
                        "type": "plain",
                        "data": data,
                        "streaming": streaming,
                        "session_id": stream_id,
                    },
                )
            elif isinstance(comp, Image):
                # 处理图片消息
                try:
                    image_base64 = await comp.convert_to_base64()
                    if image_base64:
                        await back_queue.put(
                            {
                                "type": "image",
                                "image_data": image_base64,
                                "streaming": streaming,
                                "session_id": stream_id,
                            },
                        )
                    else:
                        logger.warning("图片数据为空，跳过")
                except Exception as e:
                    logger.error("处理图片消息失败: %s", e)
            elif isinstance(comp, ActionRow):
                continue
            else:
                if not suppress_unsupported_log:
                    logger.warning(
                        f"[WecomAI] 不支持的消息组件类型: {type(comp)}, 跳过"
                    )

        return data

    @staticmethod
    def _extract_plain_text_from_chain(
        message_chain: MessageChain | None,
        strip_result: bool = True,
    ) -> str:
        """从消息链中提取纯文本

        Args:
            message_chain: 消息链
            strip_result: 是否去除首尾空白。流式输出时应设为 False，
                          以保留换行等格式字符；非流式发送时可保留默认 True
        """
        if not message_chain:
            return ""
        plain_parts: list[str] = []
        for comp in message_chain.chain:
            if isinstance(comp, At):
                plain_parts.append(f"@{comp.name} ")
            elif isinstance(comp, Plain):
                plain_parts.append(comp.text)
        result = "".join(plain_parts)
        return result.strip() if strip_result else result

    async def send(self, message: MessageChain | None) -> None:
        """发送消息"""
        if message is None:
            return
        raw = self.message_obj.raw_message
        assert isinstance(raw, dict), (
            "wecom_ai_bot platform event raw_message should be a dict"
        )
        stream_id = raw.get("stream_id", self.session_id)
        pending_response = self.queue_mgr.get_pending_response(stream_id) or {}
        connection_mode = pending_response.get("callback_params", {}).get(
            "connection_mode"
        )
        req_id = pending_response.get("callback_params", {}).get("req_id")
        callback_params = pending_response.get("callback_params", {})

        if callback_params.get("button_interaction") == "true":
            action_rows = [
                component
                for component in message.chain
                if isinstance(component, ActionRow)
            ]
            task_id = callback_params.get("task_id")
            template_card = (
                await asyncio.to_thread(
                    build_wecom_button_card, action_rows, task_id=task_id
                )
                if action_rows
                else None
            )
            if template_card is None:
                content = self._extract_plain_text_from_chain(message) or "Done"
                template_card = {
                    "card_type": "text_notice",
                    "main_title": {"title": content[:26]},
                    "card_action": {"type": 0},
                    "task_id": task_id,
                }
                if len(content) > 26:
                    template_card["sub_title_text"] = content[26:138]

            update_body = {
                "response_type": "update_template_card",
                "template_card": template_card,
            }
            if (
                connection_mode == "long_connection"
                and self.long_connection_update_sender
                and isinstance(req_id, str)
                and req_id
            ):
                accepted = await self.long_connection_update_sender(req_id, update_body)
                if accepted:
                    self.queue_mgr.remove_queues(stream_id)
            else:
                back_queue = self.queue_mgr.get_or_create_back_queue(stream_id)
                await back_queue.put(
                    {
                        "type": "template_card_update",
                        "body": update_body,
                        "session_id": stream_id,
                    },
                )
            await super().send(MessageChain([]))
            return

        if (
            connection_mode == "long_connection"
            and self.long_connection_sender
            and isinstance(req_id, str)
            and req_id
        ):
            if self.only_use_webhook_url_to_send and self.webhook_client and message:
                await self.webhook_client.send_message_chain(message)
                await super().send(message)
                return

            if self.webhook_client and message:
                await self.webhook_client.send_message_chain(
                    message,
                    unsupported_only=True,
                )

            content = self._extract_plain_text_from_chain(message)
            action_rows = [
                component
                for component in message.chain
                if isinstance(component, ActionRow)
            ]
            template_card = (
                await asyncio.to_thread(build_wecom_button_card, action_rows)
                if action_rows
                else None
            )
            if template_card:
                body = {
                    "msgtype": "stream_with_template_card",
                    "stream": {
                        "id": stream_id,
                        "finish": True,
                        "content": content,
                    },
                    "template_card": template_card,
                }
            else:
                body = {
                    "msgtype": "stream",
                    "stream": {
                        "id": stream_id,
                        "finish": True,
                        "content": content,
                    },
                }
            await self.long_connection_sender(
                req_id,
                body,
            )
            await super().send(message)
            return

        if self.only_use_webhook_url_to_send and self.webhook_client and message:
            await self.webhook_client.send_message_chain(message)
            await self._mark_stream_complete(stream_id)
            await super().send(message)
            return

        if self.webhook_client and message:
            await self.webhook_client.send_message_chain(
                message,
                unsupported_only=True,
            )

        await WecomAIBotMessageEvent._send(
            message,
            stream_id,
            self.queue_mgr,
            suppress_unsupported_log=self.webhook_client is not None,
        )
        await super().send(message)

    async def send_streaming(self, generator, use_fallback=False) -> None:
        """流式发送消息，参考webchat的send_streaming设计"""
        final_data = ""
        raw = self.message_obj.raw_message
        assert isinstance(raw, dict), (
            "wecom_ai_bot platform event raw_message should be a dict"
        )
        stream_id = raw.get("stream_id", self.session_id)
        pending_response = self.queue_mgr.get_pending_response(stream_id) or {}
        connection_mode = pending_response.get("callback_params", {}).get(
            "connection_mode"
        )
        req_id = pending_response.get("callback_params", {}).get("req_id")
        back_queue = self.queue_mgr.get_or_create_back_queue(stream_id)

        if (
            pending_response.get("callback_params", {}).get("button_interaction")
            == "true"
        ):
            merged_chain = MessageChain([])
            async for chain in generator:
                merged_chain.chain.extend(chain.chain)
            await self.send(merged_chain)
            return

        if (
            connection_mode == "long_connection"
            and self.long_connection_sender
            and isinstance(req_id, str)
            and req_id
        ):
            if self.only_use_webhook_url_to_send and self.webhook_client:
                merged_chain = MessageChain([])
                async for chain in generator:
                    merged_chain.chain.extend(chain.chain)
                merged_chain.squash_plain()
                await self.webhook_client.send_message_chain(merged_chain)
                await self.long_connection_sender(
                    req_id,
                    {
                        "msgtype": "stream",
                        "stream": {
                            "id": stream_id,
                            "finish": True,
                            "content": "",
                        },
                    },
                )
                await super().send_streaming(generator, use_fallback)
                return

            increment_plain = ""
            action_rows: list[ActionRow] = []
            last_stream_update_time = 0.0
            async for chain in generator:
                if self.webhook_client:
                    await self.webhook_client.send_message_chain(
                        chain,
                        unsupported_only=True,
                    )

                chain.squash_plain()
                action_rows.extend(
                    component
                    for component in chain.chain
                    if isinstance(component, ActionRow)
                )
                # 流式输出不 strip，保留换行等格式字符
                chunk_text = self._extract_plain_text_from_chain(
                    chain, strip_result=False
                )
                if chunk_text:
                    increment_plain += chunk_text
                now = asyncio.get_running_loop().time()
                if now - last_stream_update_time >= self.STREAM_FLUSH_INTERVAL:
                    await self.long_connection_sender(
                        req_id,
                        {
                            "msgtype": "stream",
                            "stream": {
                                "id": stream_id,
                                "finish": False,
                                "content": increment_plain,
                            },
                        },
                    )
                    last_stream_update_time = now

            template_card = (
                await asyncio.to_thread(build_wecom_button_card, action_rows)
                if action_rows
                else None
            )
            if template_card:
                body = {
                    "msgtype": "stream_with_template_card",
                    "stream": {
                        "id": stream_id,
                        "finish": True,
                        "content": increment_plain,
                    },
                    "template_card": template_card,
                }
            else:
                body = {
                    "msgtype": "stream",
                    "stream": {
                        "id": stream_id,
                        "finish": True,
                        "content": increment_plain,
                    },
                }
            await self.long_connection_sender(req_id, body)
            await super().send_streaming(generator, use_fallback)
            return

        if self.only_use_webhook_url_to_send and self.webhook_client:
            merged_chain = MessageChain([])
            async for chain in generator:
                merged_chain.chain.extend(chain.chain)
            merged_chain.squash_plain()
            await self.webhook_client.send_message_chain(merged_chain)
            await self._mark_stream_complete(stream_id)
            await super().send_streaming(generator, use_fallback)
            return

        # 企业微信智能机器人不支持增量发送，因此我们需要在这里将增量内容累积起来，按间隔推送
        increment_plain = ""
        last_stream_update_time = 0.0

        async def enqueue_stream_plain(text: str) -> None:
            if not text:
                return
            await back_queue.put(
                {
                    "type": "plain",
                    "data": text,
                    "streaming": True,
                    "session_id": stream_id,
                },
            )

        async for chain in generator:
            if self.webhook_client:
                await self.webhook_client.send_message_chain(
                    chain, unsupported_only=True
                )

            if chain.type == "break" and final_data:
                if increment_plain:
                    await enqueue_stream_plain(increment_plain)
                # 分割符
                await back_queue.put(
                    {
                        "type": "break",  # break means a segment end
                        "data": final_data,
                        "streaming": True,
                        "session_id": stream_id,
                    },
                )
                final_data = ""
                increment_plain = ""
                continue

            # 流式输出不 strip，保留换行等格式字符
            chunk_text = self._extract_plain_text_from_chain(chain, strip_result=False)
            if chunk_text:
                increment_plain += chunk_text
                final_data += chunk_text
                now = asyncio.get_running_loop().time()
                if now - last_stream_update_time >= self.STREAM_FLUSH_INTERVAL:
                    await enqueue_stream_plain(increment_plain)
                    last_stream_update_time = now

            for comp in chain.chain:
                if isinstance(comp, (At, Plain)):
                    continue
                await WecomAIBotMessageEvent._send(
                    MessageChain([comp]),
                    stream_id=stream_id,
                    queue_mgr=self.queue_mgr,
                    streaming=True,
                    suppress_unsupported_log=self.webhook_client is not None,
                )

        await enqueue_stream_plain(increment_plain)

        await back_queue.put(
            {
                "type": "complete",  # complete means we return the final result
                "data": final_data,
                "streaming": True,
                "session_id": stream_id,
            },
        )
        await super().send_streaming(generator, use_fallback)
