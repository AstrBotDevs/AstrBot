import asyncio
from typing import Any, cast

from astrbot import logger
from astrbot.api.event import MessageChain
from astrbot.api.platform import AstrBotMessage, Platform, PlatformMetadata
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.utils.webhook_utils import log_webhook_info

from ...register import register_platform_adapter
from ..qqofficial.qqofficial_platform_adapter import (
    DEFAULT_QQOFFICIAL_WEBHOOK_REQUEST_TIMEOUT_MS,
    QQOfficialClient,
    QQOfficialPlatformAdapter,
    _resolve_qqofficial_request_timeout,
)
from .qo_webhook_event import QQOfficialWebhookMessageEvent
from .qo_webhook_server import QQOfficialWebhook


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
        endpoints = {}
        if platform_config.get("is_sandbox", False):
            endpoints = {
                "base_url": "https://sandbox.api.sgroup.qq.com",
                "token_url": "https://api.bot.qq.com/app/getAppAccessToken",
            }
        timeout = _resolve_qqofficial_request_timeout(
            platform_config,
            default_ms=DEFAULT_QQOFFICIAL_WEBHOOK_REQUEST_TIMEOUT_MS,
        )
        self.client = QQOfficialClient(
            str(self.appid), self.secret, self, timeout=timeout, **endpoints
        )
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
        return event

    async def run(self) -> None:
        self.webhook_helper = QQOfficialWebhook(
            self.config,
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

    def get_client(self) -> QQOfficialClient:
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
        if self.webhook_helper and not (
            self.unified_webhook_mode and self.config.get("webhook_uuid")
        ):
            try:
                await self.webhook_helper.server.shutdown()
            except Exception as exc:
                logger.warning(
                    f"Exception occurred during QQOfficialWebhook server shutdown: {exc}",
                    exc_info=True,
                )
        logger.info("QQ 机器人官方 API 适配器已经被关闭")
