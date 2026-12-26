import asyncio
import base64
import re
import time
import uuid
from pathlib import Path
from typing import Any, cast

import aiohttp
from aiofiles.tempfile import NamedTemporaryFile
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.web.async_client import AsyncWebClient
from yarl import URL

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import *
from astrbot.api.platform import (
    AstrBotMessage,
    Group,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.message.components import PrivateAttr, _sanitize_file_component_name
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.platform.button_interaction import (
    BUTTON_ACTION_EXPIRED_MESSAGE,
    ButtonActionExpiredError,
    decode_button_callback_async,
)
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.io import _raise_for_download_status
from astrbot.core.utils.webhook_utils import log_webhook_info

from ...register import register_platform_adapter
from .client import SlackSocketClient, SlackWebhookClient
from .slack_event import SlackMessageEvent


class _SlackFile(File):
    _bot_token: str = PrivateAttr()

    def __init__(self, name: str, url: str, bot_token: str) -> None:
        super().__init__(name=name, url=url)
        self._bot_token = bot_token

    async def _download_file(self) -> None:
        url = URL(cast(str, self.url))
        if url.scheme != "https" or url.host != "files.slack.com":
            return await super()._download_file()

        directory = Path(get_astrbot_temp_path())
        directory.mkdir(parents=True, exist_ok=True)
        name = _sanitize_file_component_name(self.name)
        headers = {"Authorization": f"Bearer {self._bot_token}"}
        async with (
            aiohttp.ClientSession(trust_env=True) as session,
            session.get(
                url, headers=headers, allow_redirects=False, timeout=1800
            ) as response,
        ):
            _raise_for_download_status(response, str(url))
            async with NamedTemporaryFile(
                dir=directory, prefix="fileseg_", suffix=f"_{name}", delete=False
            ) as output:
                async for chunk in response.content.iter_chunked(65536):
                    await output.write(chunk)
        self.file_ = output.name


@register_platform_adapter(
    "slack",
    "适用于 Slack 的消息平台适配器，支持 Socket Mode 和 Webhook Mode。",
    support_streaming_message=False,
)
class SlackAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.settings = platform_settings

        self.bot_token = platform_config.get("bot_token")
        self.app_token = platform_config.get("app_token")
        self.signing_secret = platform_config.get("signing_secret")
        self.connection_mode = platform_config.get("slack_connection_mode", "socket")
        self.unified_webhook_mode = platform_config.get("unified_webhook_mode", False)
        self.webhook_host = platform_config.get("slack_webhook_host", "0.0.0.0")
        self.webhook_port = platform_config.get("slack_webhook_port", 3000)
        self.webhook_path = platform_config.get(
            "slack_webhook_path",
            "/astrbot-slack-webhook/callback",
        )

        if not self.bot_token:
            raise ValueError("Slack bot_token 是必需的")

        if self.connection_mode == "socket" and not self.app_token:
            raise ValueError("Socket Mode 需要 app_token")

        if self.connection_mode == "webhook" and not self.signing_secret:
            raise ValueError("Webhook Mode 需要 signing_secret")

        self.metadata = PlatformMetadata(
            name="slack",
            description="适用于 Slack 的消息平台适配器，支持 Socket Mode 和 Webhook Mode。",
            id=cast(str, self.config.get("id")),
            support_streaming_message=False,
        )

        # 初始化 Slack Web Client
        self.web_client = AsyncWebClient(token=self.bot_token, logger=logger)
        self.socket_client = None
        self.webhook_client = None

        self.bot_self_id = None

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        channel_id = session.session_id
        if session.message_type == MessageType.GROUP_MESSAGE:
            channel_id = channel_id.split("_")[-1]
        await SlackMessageEvent._send_message(
            message=message_chain,
            web_client=self.web_client,
            channel_id=channel_id,
        )
        await super().send_by_session(session, message_chain)

    async def convert_message(self, event: dict) -> AstrBotMessage:
        logger.debug(f"[slack] RawMessage {event}")

        abm = AstrBotMessage()
        abm.self_id = cast(str, self.bot_self_id)

        # 获取用户信息
        user_id = event.get("user", "")
        try:
            user_info = await self.web_client.users_info(user=user_id)
            user_data = cast(dict, user_info["user"])
            user_name = user_data.get("real_name") or user_data.get("name", user_id)
        except Exception:
            user_name = user_id

        abm.sender = MessageMember(user_id=user_id, nickname=user_name)

        # 判断消息类型
        channel_id = event.get("channel", "")
        try:
            channel_info = await self.web_client.conversations_info(channel=channel_id)
            channel_data = cast(dict, channel_info["channel"])
            is_im = channel_data["is_im"]

            if is_im:
                abm.type = MessageType.FRIEND_MESSAGE
            else:
                abm.type = MessageType.GROUP_MESSAGE
                abm.group = Group(
                    group_id=channel_id,
                    group_name=channel_data.get("name") or None,
                )
        except Exception:
            # 默认作为群组消息处理
            abm.type = MessageType.GROUP_MESSAGE
            abm.group_id = channel_id

        # 设置会话ID
        if abm.type == MessageType.GROUP_MESSAGE:
            abm.session_id = abm.group_id
        else:
            abm.session_id = user_id

        abm.message_id = event.get("client_msg_id", uuid.uuid4().hex)
        abm.timestamp = int(float(event.get("ts", time.time())))

        # 处理消息内容
        message_text = event.get("text", "")
        abm.message_str = message_text
        abm.message = []

        # 优先使用 blocks 字段解析消息
        if event.get("blocks"):
            abm.message = self._parse_blocks(event["blocks"])
            # 更新 message_str
            abm.message_str = ""
            for component in abm.message:
                if isinstance(component, Plain):
                    abm.message_str += component.text
        elif message_text:
            # 处理传统的文本消息
            if "<@" in message_text:
                mentions = re.findall(r"<@([^>]+)>", message_text)
                for mention in mentions:
                    try:
                        mentioned_user = await self.web_client.users_info(user=mention)
                        user_data = cast(dict, mentioned_user["user"])
                        user_name = user_data.get("real_name") or user_data.get(
                            "name",
                            mention,
                        )
                        abm.message.append(At(qq=mention, name=user_name))
                    except Exception:
                        abm.message.append(At(qq=mention, name=""))

                # 清理消息文本中的@标记
                if clean_text := re.sub(r"<@[^>]+>", "", message_text).strip():
                    abm.message.append(Plain(text=clean_text))
            else:
                abm.message.append(Plain(text=message_text))

        # 处理文件附件
        if "files" in event:
            for file_info in event["files"]:
                file_name = file_info.get("name", "unknown")
                file_url = file_info.get("url_private", "")
                if file_info.get("mimetype", "").startswith("image/"):
                    file_url = await self.get_file_base64(file_url)
                    abm.message.append(Image.fromBase64(base64=file_url))
                elif file_info.get("is_external"):
                    abm.message.append(
                        File(name=file_name, file=file_url, url=file_url),
                    )
                else:
                    abm.message.append(_SlackFile(file_name, file_url, self.bot_token))

        abm.raw_message = event
        return abm

    async def convert_button_interaction(
        self,
        payload: dict,
    ) -> AstrBotMessage | None:
        """Convert a Slack block action into a generic button interaction.

        Args:
            payload: Slack interactive callback payload.

        Returns:
            Converted message, or ``None`` for non-AstrBot button actions.
        """
        actions = payload.get("actions") or []
        if not actions:
            return None

        action = actions[0]
        encoded_value = action.get("value")
        if not isinstance(encoded_value, str):
            # URL buttons also produce a Slack interaction payload, but they are
            # navigation actions rather than AstrBot callbacks.
            return None
        try:
            action_id, data = await decode_button_callback_async(encoded_value)
        except ButtonActionExpiredError:
            user_id = (payload.get("user") or {}).get("id")
            channel_id = (payload.get("channel") or {}).get("id")
            if user_id and channel_id:
                try:
                    await self.web_client.chat_postEphemeral(
                        channel=channel_id,
                        user=user_id,
                        text=BUTTON_ACTION_EXPIRED_MESSAGE,
                    )
                except Exception as exc:
                    logger.warning("Failed to send Slack button expiry notice: %s", exc)
            return None
        except ValueError:
            return None

        user = payload.get("user") or {}
        user_id = user.get("id", "")
        user_name = user.get("name") or user.get("username") or user_id
        channel = payload.get("channel") or {}
        channel_id = channel.get("id", "")

        is_im = False
        if channel_id:
            try:
                channel_info = await self.web_client.conversations_info(
                    channel=channel_id
                )
                is_im = bool(cast(dict, channel_info["channel"]).get("is_im"))
            except Exception:
                pass

        container = payload.get("container") or {}
        source_message_id = container.get("message_ts") or (
            payload.get("message") or {}
        ).get("ts")
        interaction_id = payload.get("trigger_id") or uuid.uuid4().hex

        abm = AstrBotMessage()
        abm.self_id = cast(str, self.bot_self_id)
        abm.sender = MessageMember(user_id=user_id, nickname=user_name)
        abm.type = MessageType.FRIEND_MESSAGE if is_im else MessageType.GROUP_MESSAGE
        abm.group_id = None if is_im else channel_id
        abm.session_id = user_id if is_im else channel_id
        abm.message_id = interaction_id
        abm.message_str = ""
        abm.message = [
            ButtonInteraction(
                action_id=action_id,
                data=data,
                interaction_id=interaction_id,
                source_message_id=source_message_id,
                callback_data=encoded_value,
            )
        ]
        abm.raw_message = payload
        return abm

    def _parse_blocks(self, blocks: list) -> list:
        """Parse Slack blocks into message components.

        Args:
            blocks: Slack message blocks.

        Returns:
            Message components in their original order.
        """
        message_components = []

        for block in blocks:
            block_type = block.get("type", "")

            if block_type == "rich_text":
                # 处理富文本块
                elements = block.get("elements", [])
                for element in elements:
                    if element.get("type") in (
                        "rich_text_section",
                        "rich_text_preformatted",
                        "rich_text_quote",
                    ):
                        # Sections, code blocks, and quotes share inline elements.
                        section_elements = element.get("elements", [])
                        component_start = len(message_components)
                        text_parts = []
                        for section_element in section_elements:
                            element_type = section_element.get("type", "")

                            if element_type == "text":
                                # 普通文本
                                text_parts.append(section_element.get("text", ""))
                            elif element_type == "user":
                                # @用户提及
                                user_id = section_element.get("user_id", "")
                                if user_id:
                                    # 将之前的文本内容先添加到组件中
                                    text_content = "".join(text_parts)
                                    if text_content.strip():
                                        message_components.append(
                                            Plain(text=text_content),
                                        )
                                    text_parts = []
                                    # 添加@提及组件
                                    message_components.append(At(qq=user_id, name=""))
                            elif element_type == "channel":
                                # #频道提及
                                channel_id = section_element.get("channel_id", "")
                                text_parts.append(f"#{channel_id}")
                            elif element_type == "link":
                                # 链接
                                url = section_element.get("url", "")
                                link_text = section_element.get("text", url)
                                text_parts.append(f"[{link_text}]({url})")
                            elif element_type == "emoji":
                                # 表情符号
                                emoji_name = section_element.get("name", "")
                                text_parts.append(f":{emoji_name}:")

                        text_content = "".join(text_parts)

                        if text_content and (
                            text_content.strip()
                            or element.get("type") != "rich_text_section"
                        ):
                            message_components.append(Plain(text=text_content))

                        if (
                            element.get("type") != "rich_text_section"
                            and len(message_components) > component_start
                        ):
                            # Keep block boundaries outside any inline mentions.
                            # Preserve a leading At for the wake target check.
                            if component_start:
                                message_components.insert(
                                    component_start, Plain(text="\n")
                                )
                            message_components.append(Plain(text="\n"))

                    elif element.get("type") == "rich_text_list":
                        # 处理列表
                        list_items = element.get("elements", [])
                        list_text = ""
                        for item in list_items:
                            if item.get("type") == "rich_text_section":
                                # Reuse section parsing to preserve inline components.
                                item_components = self._parse_blocks(
                                    [{"type": "rich_text", "elements": [item]}]
                                )
                                list_text += "• "
                                for component in item_components:
                                    if isinstance(component, Plain):
                                        list_text += component.text
                                    else:
                                        if list_text:
                                            message_components.append(
                                                Plain(text=list_text)
                                            )
                                            list_text = ""
                                        message_components.append(component)
                                list_text += "\n"

                        if list_text.strip():
                            message_components.append(Plain(text=list_text.rstrip()))

            elif block_type == "section":
                # 处理段落块
                if "text" in block:
                    text_obj = block["text"]
                    if text_obj.get("type") == "mrkdwn":
                        text_content = text_obj.get("text", "")
                        message_components.append(Plain(text=text_content))

        return message_components

    async def _handle_socket_event(self, req: SocketModeRequest) -> None:
        """处理 Socket Mode 事件"""
        if req.type == "interactive" and req.payload.get("type") == "block_actions":
            abm = await self.convert_button_interaction(req.payload)
            if abm:
                await self.handle_msg(abm)
            return

        if req.type == "events_api":
            # 事件 API
            event = req.payload.get("event", {})

            # 忽略机器人自己的消息和消息编辑
            if event.get("subtype") in [
                "bot_message",
                "message_changed",
                "message_deleted",
            ]:
                return

            if event.get("bot_id"):
                return

            if event.get("type") in ["message", "app_mention"]:
                abm = await self.convert_message(event)
                if abm:
                    await self.handle_msg(abm)

    async def get_bot_user_id(self):
        auth_info = await self.web_client.auth_test()
        return auth_info.get("user_id")

    async def get_file_base64(self, url: str) -> str:
        """下载 Slack 文件并返回 Base64 编码的内容"""
        headers = {"Authorization": f"Bearer {self.bot_token}"}
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    content = await resp.read()
                    base64_content = base64.b64encode(content).decode("utf-8")
                    return base64_content
                logger.error(
                    f"Failed to download slack file: {resp.status} {await resp.text()}",
                )
                raise Exception(f"下载文件失败: {resp.status}")

    async def run(self) -> None:
        self.bot_self_id = await self.get_bot_user_id()
        logger.info(f"Slack auth test OK. Bot ID: {self.bot_self_id}")

        if self.connection_mode == "socket":
            if not self.app_token:
                raise ValueError("Socket Mode 需要 app_token")

            # 创建 Socket 客户端
            self.socket_client = SlackSocketClient(
                self.web_client,
                self.app_token,
                self._handle_socket_event,
            )

            logger.info("Slack 适配器 (Socket Mode) 启动中...")
            await self.socket_client.start()

        elif self.connection_mode == "webhook":
            if not self.signing_secret:
                raise ValueError("Webhook Mode 需要 signing_secret")

            # 创建 Webhook 客户端
            self.webhook_client = SlackWebhookClient(
                self.web_client,
                self.signing_secret,
                self.webhook_host,
                self.webhook_port,
                self.webhook_path,
                self._handle_webhook_event,
            )

            # 如果启用统一 webhook 模式，则不启动独立服务器
            webhook_uuid = self.config.get("webhook_uuid")
            if self.unified_webhook_mode and webhook_uuid:
                log_webhook_info(
                    f"{self.meta().id}(Slack)", webhook_uuid, self.webhook_config
                )
                # 保持运行状态，等待 shutdown
                await self.webhook_client.shutdown_event.wait()
            else:
                logger.info(
                    f"Slack 适配器 (Webhook Mode) 启动中，监听 {self.webhook_host}:{self.webhook_port}{self.webhook_path}...",
                )
                await self.webhook_client.start()

        else:
            raise ValueError(
                f"不支持的连接模式: {self.connection_mode}，请使用 'socket' 或 'webhook'",
            )

    async def _handle_webhook_event(self, event_data: dict) -> None:
        """处理 Webhook 事件"""
        if event_data.get("type") == "block_actions":
            abm = await self.convert_button_interaction(event_data)
            if abm:
                await self.handle_msg(abm)
            return

        event = event_data.get("event", {})

        # 忽略机器人自己的消息和消息编辑
        if event.get("subtype") in [
            "bot_message",
            "message_changed",
            "message_deleted",
        ]:
            return

        if event.get("bot_id"):
            return

        if event.get("type") in ["message", "app_mention"]:
            abm = await self.convert_message(event)
            if abm:
                await self.handle_msg(abm)

    async def webhook_callback(self, request: Any) -> Any:
        """统一 Webhook 回调入口"""
        if self.connection_mode != "webhook" or not self.webhook_client:
            return {"error": "Slack adapter is not in webhook mode"}, 400

        return await self.webhook_client.handle_callback(request)

    async def terminate(self) -> None:
        if self.socket_client:
            await self.socket_client.stop()
        if self.webhook_client:
            await self.webhook_client.stop()
        logger.info("Slack 适配器已被关闭")

    def meta(self) -> PlatformMetadata:
        return self.metadata

    def create_event(self, message: AstrBotMessage) -> SlackMessageEvent:
        """Creates a Slack message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created Slack message event.
        """
        return SlackMessageEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            web_client=self.web_client,
        )

    async def handle_msg(self, message: AstrBotMessage) -> None:
        self.commit_event(self.create_event(message))

    def get_client(self):
        return self.web_client

    def unified_webhook(self) -> bool:
        return bool(
            self.config.get("unified_webhook_mode", False)
            and self.config.get("slack_connection_mode", "") == "webhook"
            and self.config.get("webhook_uuid")
        )
