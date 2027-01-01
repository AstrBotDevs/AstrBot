"""企业微信智能机器人平台适配器
基于企业微信智能机器人 API 的消息平台适配器，支持 HTTP 回调与长连接
参考webchat_adapter.py的队列机制，实现异步消息处理和流式响应
"""

import asyncio
import base64
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    ActionRow,
    At,
    ButtonInteraction,
    Image,
    Plain,
)
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import (
    MessageSesion,
    current_message_event,
)
from astrbot.core.platform.button_interaction import decode_button_callback_async
from astrbot.core.utils.webhook_utils import log_webhook_info

from ...register import register_platform_adapter
from .wecomai_api import (
    WecomAIBotAPIClient,
    WecomAIBotMessageParser,
    WecomAIBotStreamMessageBuilder,
)
from .wecomai_buttons import build_wecom_button_card
from .wecomai_event import WecomAIBotMessageEvent
from .wecomai_long_connection import WecomAIBotLongConnectionClient
from .wecomai_queue_mgr import WecomAIQueueMgr
from .wecomai_server import WecomAIBotServer
from .wecomai_utils import (
    WecomAIBotConstants,
    format_session_id,
    generate_random_string,
    parse_session_id,
    process_encrypted_image,
)
from .wecomai_webhook import WecomAIBotWebhookClient, WecomAIBotWebhookError

_WECOM_MARKDOWN_MAX_BYTES = 4096
_FENCE_OPEN_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*$")


def _opening_fence(line: str) -> tuple[str, int, str, str] | None:
    match = _FENCE_OPEN_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    indent, marker, info = match.groups()
    if marker[0] == "`" and "`" in info:
        return None
    open_line = line if line.endswith("\n") else line + "\n"
    close_line = f"{indent}{marker[0] * len(marker)}\n"
    return marker[0], len(marker), open_line, close_line


def _closes_fence(line: str, fence: tuple[str, int, str, str]) -> bool:
    match = _FENCE_CLOSE_RE.match(line.rstrip("\r\n"))
    return bool(
        match and match.group(2)[0] == fence[0] and len(match.group(2)) >= fence[1]
    )


def _take_markdown_prefix(text: str, max_bytes: int) -> str:
    size = 0
    end = 0
    for index, char in enumerate(text):
        char_size = len(char.encode("utf-8"))
        if size + char_size > max_bytes:
            break
        size += char_size
        end = index + 1
    if end == len(text):
        return text
    if end == 0:
        return text[:1]
    whitespace = max(
        text.rfind(" ", 0, end),
        text.rfind("\t", 0, end),
        text.rfind("\n", 0, end),
    )
    if whitespace >= end // 2:
        end = whitespace + 1
    return text[:end]


def _split_markdown_messages(
    text: str,
    limit: int = _WECOM_MARKDOWN_MAX_BYTES,
) -> list[str]:
    if not text:
        return []
    chunks: list[str] = []
    current = ""
    current_bytes = 0
    fence: tuple[str, int, str, str] | None = None

    def flush_chunk() -> None:
        nonlocal current, current_bytes
        if not current:
            return
        emitted = current
        if fence is not None:
            if not emitted.endswith("\n"):
                emitted += "\n"
            emitted += fence[3]
        chunks.append(emitted)
        if fence is not None:
            current = fence[2]
            current_bytes = len(current.encode("utf-8"))
        else:
            current = ""
            current_bytes = 0

    for line in text.splitlines(keepends=True):
        while line:
            opening = _opening_fence(line) if fence is None else None
            line_bytes = len(line.encode("utf-8"))
            if opening is not None:
                reserve = len(opening[3].encode("utf-8")) + 1
                if line_bytes + reserve > limit:
                    opening = None
                elif current and current_bytes + line_bytes + reserve > limit:
                    flush_chunk()
                    continue
            closing = fence is not None and _closes_fence(line, fence)
            reserve = 0
            if fence is not None and not closing:
                reserve = len(fence[3].encode("utf-8")) + 1
            available = limit - current_bytes - reserve
            if available <= 0:
                flush_chunk()
                continue
            if line_bytes <= available:
                current += line
                current_bytes += line_bytes
                if opening is not None:
                    fence = opening
                elif closing:
                    fence = None
                line = ""
                break
            prefix = _take_markdown_prefix(line, available)
            if not prefix:
                flush_chunk()
                continue
            current += prefix
            current_bytes += len(prefix.encode("utf-8"))
            line = line[len(prefix) :]
            flush_chunk()
    flush_chunk()
    return chunks


class WecomAIQueueListener:
    """企业微信智能机器人队列监听器，参考webchat的QueueListener设计"""

    def __init__(
        self,
        queue_mgr: WecomAIQueueMgr,
        callback: Callable[[dict], Awaitable[None]],
    ) -> None:
        self.queue_mgr = queue_mgr
        self.callback = callback

    async def run(self) -> None:
        """注册监听回调并定期清理过期响应。"""
        self.queue_mgr.set_listener(self.callback)
        while True:
            self.queue_mgr.cleanup_expired_responses()
            await asyncio.sleep(1)


@register_platform_adapter(
    "wecom_ai_bot",
    "企业微信智能机器人适配器，支持 HTTP 回调接收消息",
)
class WecomAIBotAdapter(Platform):
    """企业微信智能机器人适配器"""

    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.settings = platform_settings

        # 初始化配置参数
        self.connection_mode = self.config.get(
            "wecom_ai_bot_connection_mode", "webhook"
        )
        self.token = self.config.get("token", self.config.get("wecomaibot_token", ""))
        self.encoding_aes_key = self.config.get(
            "encoding_aes_key", self.config.get("wecomaibot_encoding_aes_key", "")
        )
        self.port = int(self.config["port"])
        self.host = self.config.get("callback_server_host", "0.0.0.0")
        self.bot_name = self.config.get("wecom_ai_bot_name", "")
        self.initial_respond_text = self.config.get(
            "wecomaibot_init_respond_text",
            "",
        )
        self.friend_message_welcome_text = self.config.get(
            "wecomaibot_friend_message_welcome_text",
            "",
        )
        self.unified_webhook_mode = self.config.get("unified_webhook_mode", False)
        self.msg_push_webhook_url = self.config.get("msg_push_webhook_url", "").strip()
        self.only_use_webhook_url_to_send = bool(
            self.config.get("only_use_webhook_url_to_send", False),
        )
        self.long_connection_bot_id = self.config.get(
            "wecomaibot_ws_bot_id", self.config.get("long_connection_bot_id", "")
        )
        self.long_connection_secret = self.config.get(
            "wecomaibot_ws_secret", self.config.get("long_connection_secret", "")
        )
        self.long_connection_ws_url = self.config.get(
            "wecomaibot_ws_url",
            "wss://openws.work.weixin.qq.com",
        )
        self.long_connection_heartbeat_interval = int(
            self.config.get("wecomaibot_heartbeat_interval", 30),
        )

        # 平台元数据
        self.metadata = PlatformMetadata(
            name="wecom_ai_bot",
            description="企业微信智能机器人适配器，支持 HTTP 回调和长连接模式",
            id=self.config.get("id", "wecom_ai_bot"),
            support_proactive_message=True,
        )

        self.api_client: WecomAIBotAPIClient | None = None
        self.server: WecomAIBotServer | None = None
        self.long_connection_client: WecomAIBotLongConnectionClient | None = None

        if self.connection_mode == "long_connection":
            if not self.long_connection_bot_id or not self.long_connection_secret:
                logger.warning(
                    "企业微信智能机器人长连接模式缺少 BotID 或 Secret，连接可能失败"
                )
            self.long_connection_client = WecomAIBotLongConnectionClient(
                bot_id=self.long_connection_bot_id,
                secret=self.long_connection_secret,
                ws_url=self.long_connection_ws_url,
                heartbeat_interval=self.long_connection_heartbeat_interval,
                message_handler=self._process_long_connection_payload,
            )
        else:
            self.api_client = WecomAIBotAPIClient(self.token, self.encoding_aes_key)
            self.server = WecomAIBotServer(
                host=self.host,
                port=self.port,
                api_client=self.api_client,
                message_handler=self._process_message,
            )

        # 事件循环和关闭信号
        self.shutdown_event = asyncio.Event()

        # 队列管理器
        self.queue_mgr = WecomAIQueueMgr()

        # 队列监听器
        self.queue_listener = WecomAIQueueListener(
            self.queue_mgr,
            self._handle_queued_message,
        )
        self._stream_plain_cache: dict[str, str] = {}

        self.webhook_client: WecomAIBotWebhookClient | None = None
        if self.msg_push_webhook_url:
            try:
                self.webhook_client = WecomAIBotWebhookClient(
                    self.msg_push_webhook_url,
                )
            except WecomAIBotWebhookError as e:
                logger.error("企业微信消息推送 webhook 配置无效: %s", e)

    async def _handle_queued_message(self, data: dict) -> None:
        """处理队列中的消息，类似webchat的callback"""
        try:
            abm = await self.convert_message(data)
            await self.handle_msg(abm)
        except Exception as e:
            logger.error(f"处理队列消息时发生异常: {e}")

    async def _process_message(
        self,
        message_data: dict[str, Any],
        callback_params: dict[str, str],
    ) -> str | None:
        """处理接收到的消息

        Args:
            message_data: 解密后的消息数据
            callback_params: 回调参数 (nonce, timestamp)

        Returns:
            加密后的响应消息，无需响应时返回 None

        """
        if not self.api_client:
            logger.error("Webhook 消息处理失败: API 客户端未初始化")
            return None
        msgtype = message_data.get("msgtype")
        if not msgtype:
            logger.warning(f"消息类型未知，忽略: {message_data}")
            return None
        session_id = self._extract_session_id(message_data)
        if msgtype in ("text", "image", "mixed"):
            # user sent a text / image / mixed message
            try:
                # create a brand-new unique stream_id for this message session
                stream_id = f"{session_id}_{generate_random_string(10)}"
                await self._enqueue_message(
                    message_data,
                    callback_params,
                    stream_id,
                    session_id,
                )
                self.queue_mgr.set_pending_response(stream_id, callback_params)

                if self.only_use_webhook_url_to_send and self.webhook_client:
                    return None
                if self.initial_respond_text:
                    resp = WecomAIBotStreamMessageBuilder.make_text_stream(
                        stream_id,
                        self.initial_respond_text,
                        False,
                    )
                    return await self.api_client.encrypt_message(
                        resp,
                        callback_params["nonce"],
                        callback_params["timestamp"],
                    )
            except Exception as e:
                logger.error("处理消息时发生异常: %s", e)
                return None
        elif msgtype == "stream":
            # wechat server is requesting for updates of a stream
            stream_id = message_data["stream"]["id"]
            if not self.queue_mgr.has_back_queue(stream_id):
                self._stream_plain_cache.pop(stream_id, None)
                if self.queue_mgr.is_stream_finished(stream_id):
                    logger.debug(
                        f"Stream already finished, returning end message: {stream_id}"
                    )
                else:
                    logger.warning(f"Cannot find back queue for stream_id: {stream_id}")

                # 返回结束标志，告诉微信服务器流已结束
                end_message = WecomAIBotStreamMessageBuilder.make_text_stream(
                    stream_id,
                    "",
                    True,
                )
                resp = await self.api_client.encrypt_message(
                    end_message,
                    callback_params["nonce"],
                    callback_params["timestamp"],
                )
                return resp
            queue = self.queue_mgr.get_or_create_back_queue(stream_id)
            if queue.empty():
                logger.debug(
                    f"No new messages in back queue for stream_id: {stream_id}",
                )
                return None

            # aggregate all delta chains in the back queue
            cached_plain_content = self._stream_plain_cache.get(stream_id, "")
            latest_plain_content = cached_plain_content
            image_base64 = []
            template_card = None
            finish = False
            while not queue.empty():
                msg = await queue.get()
                if msg["type"] == "plain":
                    plain_data = msg.get("data") or ""
                    if msg.get("streaming", False):
                        # streaming plain payload is already cumulative
                        cached_plain_content = plain_data
                    else:
                        # segmented non-stream send() pushes plain chunks, needs append
                        cached_plain_content += plain_data
                    latest_plain_content = cached_plain_content
                elif msg["type"] == "image":
                    image_base64.append(msg["image_data"])
                elif msg["type"] == "template_card":
                    template_card = msg["template_card"]
                elif msg["type"] == "break":
                    continue
                elif msg["type"] in {"end", "complete"}:
                    # stream end
                    finish = True
                    self.queue_mgr.remove_queues(stream_id, mark_finished=True)
                    self._stream_plain_cache.pop(stream_id, None)
                    break

            logger.debug(
                f"Aggregated content: {latest_plain_content}, image: {len(image_base64)}, finish: {finish}",
            )
            if not finish:
                self._stream_plain_cache[stream_id] = cached_plain_content
            if (
                finish
                and not latest_plain_content
                and not image_base64
                and not template_card
            ):
                end_message = WecomAIBotStreamMessageBuilder.make_text_stream(
                    stream_id,
                    "",
                    True,
                )
                return await self.api_client.encrypt_message(
                    end_message,
                    callback_params["nonce"],
                    callback_params["timestamp"],
                )
            if latest_plain_content or image_base64 or template_card:
                msg_items = []
                if finish and image_base64:
                    for img_b64 in image_base64:
                        # get md5 of image
                        img_data = base64.b64decode(img_b64)
                        img_md5 = hashlib.md5(img_data).hexdigest()
                        msg_items.append(
                            {
                                "msgtype": WecomAIBotConstants.MSG_TYPE_IMAGE,
                                "image": {"base64": img_b64, "md5": img_md5},
                            },
                        )
                    image_base64 = []

                if template_card:
                    plain_message = (
                        WecomAIBotStreamMessageBuilder.make_stream_with_template_card(
                            stream_id,
                            latest_plain_content,
                            msg_items,
                            template_card,
                            finish,
                        )
                    )
                else:
                    plain_message = WecomAIBotStreamMessageBuilder.make_mixed_stream(
                        stream_id,
                        latest_plain_content,
                        msg_items,
                        finish,
                    )
                encrypted_message = await self.api_client.encrypt_message(
                    plain_message,
                    callback_params["nonce"],
                    callback_params["timestamp"],
                )
                if encrypted_message:
                    logger.debug(
                        f"Stream message sent successfully, stream_id: {stream_id}",
                    )
                else:
                    logger.error("消息加密失败")
                return encrypted_message
            return None
        elif msgtype == "event":
            event = message_data.get("event") or {}
            event_type = event.get("eventtype") if isinstance(event, dict) else event
            if event_type == "enter_chat" and self.friend_message_welcome_text:
                # 用户进入会话，发送欢迎消息
                try:
                    resp = WecomAIBotStreamMessageBuilder.make_text(
                        self.friend_message_welcome_text,
                    )
                    return await self.api_client.encrypt_message(
                        resp,
                        callback_params["nonce"],
                        callback_params["timestamp"],
                    )
                except Exception as e:
                    logger.error("处理欢迎消息时发生异常: %s", e)
                    return None
            if event_type == "template_card_event" and isinstance(event, dict):
                interaction = event.get("template_card_event") or event
                event_key = interaction.get("event_key")
                if not isinstance(event_key, str):
                    logger.warning(
                        "Ignored WeCom template-card callback without event_key."
                    )
                    return None
                try:
                    await decode_button_callback_async(event_key, allow_expired=True)
                except ValueError as e:
                    logger.warning("Ignored unknown WeCom button callback: %s", e)
                    return None

                stream_id = f"{session_id}_interaction_{generate_random_string(10)}"
                interaction_params = {
                    **callback_params,
                    "button_interaction": "true",
                    "task_id": str(interaction.get("task_id") or ""),
                }
                self.queue_mgr.get_or_create_back_queue(stream_id)
                self.queue_mgr.set_pending_response(stream_id, interaction_params)
                await self._enqueue_message(
                    message_data,
                    interaction_params,
                    stream_id,
                    session_id,
                )

                queue = self.queue_mgr.get_or_create_back_queue(stream_id)
                try:
                    response = await asyncio.wait_for(queue.get(), timeout=4.5)
                except TimeoutError:
                    logger.warning(
                        "WeCom template-card callback did not produce an update within 4.5 seconds: %s",
                        message_data.get("msgid"),
                    )
                    self.queue_mgr.remove_queues(stream_id)
                    return None

                self.queue_mgr.remove_queues(stream_id)
                if response.get("type") != "template_card_update":
                    return None
                return await self.api_client.encrypt_message(
                    json.dumps(response["body"], ensure_ascii=False),
                    callback_params["nonce"],
                    callback_params["timestamp"],
                )

    async def _process_long_connection_payload(
        self,
        payload: dict[str, Any],
    ) -> None:
        """处理长连接回调消息。"""
        cmd = payload.get("cmd")
        headers = payload.get("headers") or {}
        body = payload.get("body") or {}
        req_id = headers.get("req_id")
        if not isinstance(body, dict):
            return

        if cmd == "aibot_msg_callback":
            session_id = self._extract_session_id(body)
            stream_id = f"{session_id}_{generate_random_string(10)}"
            await self._enqueue_message(
                body, {"req_id": req_id or ""}, stream_id, session_id
            )
            self.queue_mgr.set_pending_response(
                stream_id,
                {
                    "req_id": req_id or "",
                    "connection_mode": "long_connection",
                },
            )

            if self.initial_respond_text and req_id:
                await self._send_long_connection_respond_msg(
                    req_id=req_id,
                    body={
                        "msgtype": "stream",
                        "stream": {
                            "id": stream_id,
                            "finish": False,
                            "content": self.initial_respond_text,
                        },
                    },
                )
            return

        if cmd == "aibot_event_callback":
            event = body.get("event") or {}
            event_type = event.get("eventtype")
            if (
                event_type == "enter_chat"
                and self.friend_message_welcome_text
                and req_id
            ):
                await self._send_long_connection_respond_welcome(req_id)
            elif event_type == "template_card_event":
                interaction = event.get("template_card_event") or event
                event_key = interaction.get("event_key")
                if not isinstance(event_key, str):
                    logger.warning(
                        "[WecomAI][LongConn] Ignored template-card callback without event_key."
                    )
                    return
                try:
                    await decode_button_callback_async(event_key, allow_expired=True)
                except ValueError as e:
                    logger.warning(
                        "[WecomAI][LongConn] Ignored unknown button callback: %s", e
                    )
                    return

                session_id = self._extract_session_id(body)
                stream_id = f"{session_id}_interaction_{generate_random_string(10)}"
                callback_params = {
                    "req_id": req_id or "",
                    "connection_mode": "long_connection",
                    "button_interaction": "true",
                    "task_id": str(interaction.get("task_id") or ""),
                }
                self.queue_mgr.get_or_create_back_queue(stream_id)
                self.queue_mgr.set_pending_response(stream_id, callback_params)
                await self._enqueue_message(
                    body,
                    callback_params,
                    stream_id,
                    session_id,
                )
            elif event_type == "disconnected_event":
                logger.warning(
                    "[WecomAI][LongConn] 收到 disconnected_event，旧连接将被关闭"
                )

    async def _send_long_connection_respond_welcome(self, req_id: str) -> bool:
        client = self.long_connection_client
        if not client:
            return False
        return await client.send_command(
            cmd="aibot_respond_welcome_msg",
            req_id=req_id,
            body={
                "msgtype": "text",
                "text": {
                    "content": self.friend_message_welcome_text,
                },
            },
        )

    async def _send_long_connection_respond_msg(
        self,
        req_id: str,
        body: dict[str, Any],
    ) -> bool:
        client = self.long_connection_client
        if not client:
            return False
        return await client.send_command(
            cmd="aibot_respond_msg",
            req_id=req_id,
            body=body,
        )

    async def _send_long_connection_update_msg(
        self,
        req_id: str,
        body: dict[str, Any],
    ) -> bool:
        """Replace a card in response to a WeCom interaction event.

        Args:
            req_id: Request ID from the template-card callback frame.
            body: WeCom update-template-card response body.

        Returns:
            Whether WeCom accepted the update command.
        """
        client = self.long_connection_client
        if not client:
            return False
        return await client.send_command(
            cmd="aibot_respond_update_msg",
            req_id=req_id,
            body=body,
        )

    def _extract_session_id(self, message_data: dict[str, Any]) -> str:
        """从消息数据中提取会话ID
        群聊使用 chatid，单聊使用 userid
        """
        chattype = message_data.get("chattype", "single")
        if chattype == "group":
            chat_id = message_data.get("chatid", "default_group")
            return format_session_id("wecomai", chat_id)
        else:
            user_id = message_data.get("from", {}).get("userid", "default_user")
            return format_session_id("wecomai", user_id)

    async def _enqueue_message(
        self,
        message_data: dict[str, Any],
        callback_params: dict[str, str],
        stream_id: str,
        session_id: str,
    ) -> None:
        """将消息放入队列进行异步处理"""
        input_queue = self.queue_mgr.get_or_create_queue(stream_id)
        _ = self.queue_mgr.get_or_create_back_queue(stream_id)
        message_payload = {
            "message_data": message_data,
            "callback_params": callback_params,
            "session_id": session_id,
            "stream_id": stream_id,
        }
        await input_queue.put(message_payload)
        logger.debug(f"[WecomAI] 消息已入队: {stream_id}")

    async def convert_message(self, payload: dict) -> AstrBotMessage:
        """转换队列中的消息数据为AstrBotMessage，类似webchat的convert_message"""
        message_data = payload["message_data"]
        session_id = payload["session_id"]
        # callback_params = payload["callback_params"]  # 保留但暂时不使用

        # 解析消息内容
        msgtype = message_data.get("msgtype")
        content = ""
        image_base64 = []
        button_interaction = None

        _img_url_to_process: list[tuple[str, str | None]] = []
        msg_items = []

        if msgtype == WecomAIBotConstants.MSG_TYPE_TEXT:
            content = WecomAIBotMessageParser.parse_text_message(message_data)
        elif msgtype == WecomAIBotConstants.MSG_TYPE_IMAGE:
            image_payload = message_data.get("image", {})
            image_url = image_payload.get("url", "")
            if image_url:
                _img_url_to_process.append((image_url, image_payload.get("aeskey")))
        elif msgtype == WecomAIBotConstants.MSG_TYPE_MIXED:
            # 提取混合消息中的文本内容
            msg_items = WecomAIBotMessageParser.parse_mixed_message(message_data)
            text_parts = []
            for item in msg_items or []:
                if item.get("msgtype") == WecomAIBotConstants.MSG_TYPE_TEXT:
                    text_content = item.get("text", {}).get("content", "")
                    if text_content:
                        text_parts.append(text_content)
                elif item.get("msgtype") == WecomAIBotConstants.MSG_TYPE_IMAGE:
                    image_payload = item.get("image", {})
                    image_url = image_payload.get("url", "")
                    if image_url:
                        _img_url_to_process.append(
                            (image_url, image_payload.get("aeskey"))
                        )
            content = " ".join(text_parts) if text_parts else ""
        elif msgtype == WecomAIBotConstants.MSG_TYPE_EVENT:
            event = message_data.get("event") or {}
            event_type = event.get("eventtype") if isinstance(event, dict) else event
            if event_type == "template_card_event" and isinstance(event, dict):
                native_interaction = event.get("template_card_event") or event
                event_key = native_interaction.get("event_key")
                if not isinstance(event_key, str):
                    raise ValueError("WeCom template card event is missing event_key.")
                action_id, data = await decode_button_callback_async(
                    event_key, allow_expired=True
                )
                interaction_id = str(message_data.get("msgid") or uuid.uuid4())
                button_interaction = ButtonInteraction(
                    action_id=action_id,
                    data=data,
                    interaction_id=interaction_id,
                    source_message_id=str(native_interaction.get("task_id") or "")
                    or None,
                    callback_data=event_key,
                )
            else:
                content = f"[{event_type or 'event'}事件]"
        else:
            content = f"[{msgtype}消息]"

        # 并行处理图片下载和解密
        if _img_url_to_process:
            tasks = [
                process_encrypted_image(url, aes_key or self.encoding_aes_key)
                for url, aes_key in _img_url_to_process
            ]
            results = await asyncio.gather(*tasks)
            for success, result in results:
                if success:
                    image_base64.append(result)
                else:
                    logger.error(f"处理加密图片失败: {result}")

        # 构建 AstrBotMessage
        abm = AstrBotMessage()
        abm.self_id = self.bot_name
        abm.message_str = "" if button_interaction else content or "[未知消息]"
        abm.message_id = str(message_data.get("msgid") or uuid.uuid4())
        abm.timestamp = int(message_data.get("create_time") or time.time())
        abm.raw_message = payload

        # 发送者信息
        abm.sender = MessageMember(
            user_id=message_data.get("from", {}).get("userid", "unknown"),
            nickname=message_data.get("from", {}).get("userid", "unknown"),
        )

        # 消息类型
        abm.type = (
            MessageType.GROUP_MESSAGE
            if message_data.get("chattype") == "group"
            else MessageType.FRIEND_MESSAGE
        )
        if abm.type == MessageType.GROUP_MESSAGE and message_data.get("chatid"):
            abm.group_id = str(message_data["chatid"])
        abm.session_id = session_id

        # 消息内容
        abm.message = []

        if button_interaction:
            abm.message.append(button_interaction)
            logger.debug(f"WecomAIAdapter: {abm.message}")
            return abm

        # 处理 At
        if self.bot_name and f"@{self.bot_name}" in abm.message_str:
            abm.message_str = abm.message_str.replace(f"@{self.bot_name}", "").strip()
            abm.message.append(At(qq=self.bot_name, name=self.bot_name))
        abm.message.append(Plain(abm.message_str))
        if image_base64:
            for img_b64 in image_base64:
                abm.message.append(Image.fromBase64(img_b64))

        logger.debug(f"WecomAIAdapter: {abm.message}")
        return abm

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        """Send a message through the webhook or the selected WeCom conversation.

        Args:
            session: Target session.
            message_chain: Message components to send in order.

        Raises:
            ValueError: The target session or message component cannot be sent over the long connection.
            RuntimeError: The configured transport cannot deliver to the selected conversation, or delivery was not confirmed.
        """
        event = current_message_event.get()
        if not isinstance(event, AgentWakeupEvent):
            if not self.webhook_client:
                raise RuntimeError(
                    "主动消息发送失败: 未配置企业微信消息推送 Webhook URL，请前往配置添加。"
                    "详见文档: https://docs.astrbot.app/platform/wecom_ai_bot.html#%E9%85%8D%E7%BD%AE-astrbot。"
                    f"session_id={session.session_id}"
                )

            try:
                await self.webhook_client.send_message_chain(message_chain)
            except Exception as e:
                raise RuntimeError(
                    f"企业微信消息推送失败: session_id={session.session_id}, error={e}"
                ) from e
            await super().send_by_session(session, message_chain)
            return

        session_type, chat_id = parse_session_id(session.session_id)
        if (
            session_type != "wecomai"
            or not chat_id
            or chat_id in {"default_group", "default_user"}
            or session.message_type
            not in (MessageType.FRIEND_MESSAGE, MessageType.GROUP_MESSAGE)
        ):
            raise ValueError(
                "企业微信会话投递需要选择已有会话作为投递目标，不能使用当前会话 ID。"
            )

        client = self.long_connection_client
        if (
            self.connection_mode != "long_connection"
            or self.only_use_webhook_url_to_send
            or client is None
        ):
            logger.warning(
                "WeCom AI Bot wakeup message skipped: long connection mode with "
                "Webhook-only sending disabled is required for a selected conversation."
            )
            raise RuntimeError(
                "企业微信会话投递到所选会话需要长连接模式并关闭「仅使用 Webhook 发送消息」。"
            )

        payloads: list[dict[str, Any]] = []
        text_parts: list[str] = []

        def flush_text() -> None:
            content = "".join(text_parts)
            text_parts.clear()
            for chunk_text in _split_markdown_messages(content):
                payloads.append(
                    {"msgtype": "markdown", "markdown": {"content": chunk_text}}
                )

        for part in message_chain.chain:
            if isinstance(part, Plain):
                text_parts.append(part.text)
            elif isinstance(part, At):
                text_parts.append(f" @{part.name or part.qq} ")
            elif isinstance(part, ActionRow):
                flush_text()
                card = await asyncio.to_thread(build_wecom_button_card, [part])
                if not card:
                    raise ValueError("企业微信按钮卡片为空。")
                payloads.append({"msgtype": "template_card", "template_card": card})
            else:
                raise ValueError(
                    "企业微信会话暂不支持通过长连接发送该消息组件: "
                    f"{type(part).__name__}"
                )
        flush_text()
        if not payloads:
            raise ValueError("企业微信会话消息为空。")

        is_group = session.message_type == MessageType.GROUP_MESSAGE
        for part_number, payload in enumerate(payloads, start=1):
            payload.update(chatid=chat_id, chat_type=2 if is_group else 1)
            confirmed = part_number - 1
            try:
                sent = await client.send_command(
                    "aibot_send_msg", client.gen_req_id(), payload
                )
            except Exception as e:
                raise RuntimeError(
                    f"企业微信会话发送失败: session_id={session.session_id}, "
                    f"第 {part_number}/{len(payloads)} 段, 已确认 {confirmed} 段, "
                    f"error={e}"
                ) from e
            if not sent:
                raise RuntimeError(
                    f"企业微信未确认会话消息（第 {part_number}/{len(payloads)} 段，"
                    f"已确认 {confirmed} 段）"
                )
        await super().send_by_session(session, message_chain)

    def run(self) -> Awaitable[Any]:
        """运行适配器，同时启动HTTP服务器和队列监听器"""

        async def run_both() -> None:
            if self.connection_mode == "long_connection":
                if not self.long_connection_client:
                    raise RuntimeError("长连接客户端未初始化")
                logger.info(
                    "启动企业微信智能机器人长连接模式: %s", self.long_connection_ws_url
                )
                await asyncio.gather(
                    self.long_connection_client.start(),
                    self.queue_listener.run(),
                )
            else:
                # 如果启用统一 webhook 模式，则不启动独立服务器
                webhook_uuid = self.config.get("webhook_uuid")
                if self.unified_webhook_mode and webhook_uuid:
                    log_webhook_info(
                        f"{self.meta().id}(企业微信智能机器人)",
                        webhook_uuid,
                        self.webhook_config,
                    )
                    # 只运行队列监听器
                    await self.queue_listener.run()
                else:
                    if not self.server:
                        raise RuntimeError("Webhook 服务器未初始化")
                    logger.info(
                        "启动企业微信智能机器人适配器，监听 %s:%d", self.host, self.port
                    )
                    # 同时运行HTTP服务器和队列监听器
                    await asyncio.gather(
                        self.server.start_server(),
                        self.queue_listener.run(),
                    )

        return run_both()

    async def webhook_callback(self, request: Any) -> Any:
        """统一 Webhook 回调入口"""
        if self.connection_mode == "long_connection" or not self.server:
            return "long_connection mode does not accept webhook callbacks", 400
        # 根据请求方法分发到不同的处理函数
        if request.method == "GET":
            return await self.server.handle_verify(request)
        else:
            return await self.server.handle_callback(request)

    async def terminate(self) -> None:
        """终止适配器"""
        logger.info("企业微信智能机器人适配器正在关闭...")
        self.shutdown_event.set()
        if self.long_connection_client:
            await self.long_connection_client.shutdown()
        if self.server:
            await self.server.shutdown()

    def meta(self) -> PlatformMetadata:
        """获取平台元数据"""
        return self.metadata

    def create_event(self, message: AstrBotMessage) -> WecomAIBotMessageEvent:
        """Creates a WeCom AI Bot message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created WeCom AI Bot message event.
        """
        message_event = WecomAIBotMessageEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            api_client=self.api_client,
            queue_mgr=self.queue_mgr,
            webhook_client=self.webhook_client,
            only_use_webhook_url_to_send=self.only_use_webhook_url_to_send,
            long_connection_sender=self._send_long_connection_respond_msg,
            long_connection_update_sender=self._send_long_connection_update_msg,
        )
        if not message_event.is_button_interaction():
            message_event.is_at_or_wake_command = True
            message_event.is_wake = True
        return message_event

    async def handle_msg(self, message: AstrBotMessage) -> None:
        """处理消息，创建消息事件并提交到事件队列"""
        try:
            self.commit_event(self.create_event(message))
        except Exception as e:
            logger.error("处理消息时发生异常: %s", e)

    def get_client(self) -> WecomAIBotAPIClient | None:
        """获取 API 客户端"""
        return self.api_client

    def get_server(self) -> WecomAIBotServer | None:
        """获取 HTTP 服务器实例"""
        return self.server
