import asyncio
import logging
from typing import Any, cast

import botpy
import botpy.message
from botpy import Client
from botpy.interaction import Interaction

from astrbot import logger
from astrbot.api.event import MessageChain
from astrbot.api.platform import AstrBotMessage, MessageType, Platform, PlatformMetadata
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.utils.webhook_utils import log_webhook_info

from ...register import register_platform_adapter
from ..qqofficial.qqofficial_platform_adapter import (
    _MAX_QQOFFICIAL_REQUEST_TIMEOUT_MS,
    _MIN_QQOFFICIAL_REQUEST_TIMEOUT_MS,
    DEFAULT_QQOFFICIAL_REQUEST_TIMEOUT_MS,
    QQOfficialPlatformAdapter,
    _ensure_group_message_create_parser,
    _handle_interaction_create,
)
from .qo_webhook_event import QQOfficialWebhookMessageEvent
from .qo_webhook_server import QQOfficialWebhook

# remove logger handler
for handler in logging.root.handlers[:]:
    logging.root.removeHandler(handler)


# QQ 机器人官方框架
class botClient(Client):
    def set_platform(self, platform: "QQOfficialWebhookPlatformAdapter") -> None:
        self.platform = platform

    # 收到群消息
    async def on_group_at_message_create(
        self, message: botpy.message.GroupMessage
    ) -> None:
        await self.on_group_message_create(message, force_group_mention=True)

    async def on_group_message_create(
        self, message: botpy.message.GroupMessage, *, force_group_mention: bool = False
    ) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.GROUP_MESSAGE,
            force_group_mention=force_group_mention,
            bot=self,
        )
        abm.group_id = cast(str, message.group_openid)
        abm.session_id = abm.group_id
        self.platform.remember_session_scene(abm.session_id, "group")
        self._commit(abm)

    # 收到频道消息
    async def on_at_message_create(self, message: botpy.message.Message) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.GROUP_MESSAGE,
        )
        abm.group_id = message.channel_id
        abm.session_id = abm.group_id
        self.platform.remember_session_scene(abm.session_id, "channel")
        self._commit(abm)

    # 收到私聊消息
    async def on_direct_message_create(
        self, message: botpy.message.DirectMessage
    ) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.FRIEND_MESSAGE,
        )
        abm.session_id = abm.sender.user_id
        self.platform.remember_session_scene(abm.session_id, "friend")
        self._commit(abm)

    # 收到 C2C 消息
    async def on_c2c_message_create(self, message: botpy.message.C2CMessage) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.FRIEND_MESSAGE,
        )
        abm.session_id = abm.sender.user_id
        self.platform.remember_session_scene(abm.session_id, "friend")
        self._commit(abm)

    async def on_interaction_create(self, interaction: Interaction) -> None:
        """Handle a QQ inline-keyboard click delivered by webhook.

        Args:
            interaction: QQ interaction payload parsed by qq-botpy.
        """
        await _handle_interaction_create(self, interaction)

    def _commit(self, abm: AstrBotMessage) -> None:
        self.platform.remember_session_message_id(abm.session_id, abm.message_id)
        self.platform.commit_event(self.platform.create_event(abm))


@register_platform_adapter("qq_official_webhook", "QQ 机器人官方 API 适配器(Webhook)")
class QQOfficialWebhookPlatformAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)

        self.appid = platform_config["appid"]
        self.secret = platform_config["secret"]
        self.unified_webhook_mode = platform_config.get("unified_webhook_mode", False)
        intents = botpy.Intents(
            public_messages=True,
            public_guild_messages=True,
            direct_message=True,
            interaction=True,
        )
        timeout_ms = platform_config.get(
            "qqofficial_request_timeout_ms", DEFAULT_QQOFFICIAL_REQUEST_TIMEOUT_MS
        )
        try:
            timeout_ms = int(timeout_ms)
        except (TypeError, ValueError, OverflowError):
            timeout_ms = DEFAULT_QQOFFICIAL_REQUEST_TIMEOUT_MS
        # Clamp while still an int: converting or dividing a huge int raises
        # OverflowError, so bound it before converting to seconds.
        timeout_ms = min(
            max(timeout_ms, _MIN_QQOFFICIAL_REQUEST_TIMEOUT_MS),
            _MAX_QQOFFICIAL_REQUEST_TIMEOUT_MS,
        )
        self.client = botClient(
            intents=intents,  # 已经无用
            bot_log=False,
            timeout=timeout_ms / 1000,
        )
        self.client.set_platform(self)
        _ensure_group_message_create_parser()
        self.webhook_helper = None
        self._session_last_message_id: dict[str, str] = {}
        self._session_scene: dict[str, str] = {}
        self._allow_group_proactive_send = True

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        await QQOfficialPlatformAdapter._send_by_session_common(
            cast(Any, self),
            session,
            message_chain,
        )

    def remember_session_message_id(self, session_id: str, message_id: str) -> None:
        if not session_id or not message_id:
            return
        self._session_last_message_id[session_id] = message_id

    def remember_session_scene(self, session_id: str, scene: str) -> None:
        if not session_id or not scene:
            return
        self._session_scene[session_id] = scene

    def _extract_message_id(self, ret: Any) -> str | None:
        if isinstance(ret, dict):
            message_id = ret.get("id")
            return str(message_id) if message_id else None
        message_id = getattr(ret, "id", None)
        if message_id:
            return str(message_id)
        return None

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            name="qq_official_webhook",
            description="QQ 机器人官方 API 适配器",
            id=cast(str, self.config.get("id")),
            support_proactive_message=True,
        )

    def create_event(self, message: AstrBotMessage) -> QQOfficialWebhookMessageEvent:
        """Creates a QQ Official webhook message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created QQ Official webhook message event.
        """
        event = QQOfficialWebhookMessageEvent(
            message.message_str,
            message,
            self.meta(),
            message.session_id,
            self.client,
        )
        webhook_helper = getattr(self, "webhook_helper", None)
        if webhook_helper and message.message_id:
            extra_data = webhook_helper.pop_extra_data(message.message_id)
            for key, val in extra_data.items():
                event.set_extra(key, val)
        return event

    async def run(self) -> None:
        self.webhook_helper = QQOfficialWebhook(
            self.config,
            self._event_queue,
            self.client,
        )
        await self.webhook_helper.initialize()

        # 如果启用统一 webhook 模式，则不启动独立服务器
        webhook_uuid = self.config.get("webhook_uuid")
        if self.unified_webhook_mode and webhook_uuid:
            log_webhook_info(
                f"{self.meta().id}(QQ 官方机器人 Webhook)",
                webhook_uuid,
                self.webhook_config,
            )
            # 保持运行状态，等待 shutdown
            await self.webhook_helper.shutdown_event.wait()
        else:
            await self.webhook_helper.start_polling()

    def get_client(self) -> botClient:
        return self.client

    async def webhook_callback(self, request: Any) -> Any:
        """统一 Webhook 回调入口"""
        if not self.webhook_helper:
            return {"error": "Webhook helper not initialized"}, 500

        # 复用 webhook_helper 的回调处理逻辑
        return await self.webhook_helper.handle_callback(request)

    async def terminate(self) -> None:
        if self.webhook_helper:
            self.webhook_helper.shutdown_event.set()
        await self.client.close()
        if self.webhook_helper and not self.unified_webhook_mode:
            try:
                await self.webhook_helper.server.shutdown()
            except Exception as exc:
                logger.warning(
                    f"Exception occurred during QQOfficialWebhook server shutdown: {exc}",
                    exc_info=True,
                )
        logger.info("QQ 机器人官方 API 适配器已经被关闭")
