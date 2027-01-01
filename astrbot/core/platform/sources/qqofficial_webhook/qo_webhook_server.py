"""QQ webhook transport shared by the standalone and unified servers."""

import asyncio

from qqbot import Client, Webhook

from astrbot.api import logger
from astrbot.core.platform.webhook_server import FastAPIWebhookServer


class QQOfficialWebhook:
    def __init__(self, config: dict, client: Client) -> None:
        self.client = client
        self.webhook = Webhook(client)
        self.port = int(config.get("port", 6196))
        self.callback_server_host = config.get("callback_server_host", "0.0.0.0")
        self.shutdown_event = asyncio.Event()
        self.server = FastAPIWebhookServer("qq-official-webhook")
        self.server.add_url_rule(
            "/astrbot-qo-webhook/callback",
            view_func=self.handle_callback,
            methods=["POST"],
        )

    async def initialize(self) -> None:
        """Authenticate the same client that sends replies."""
        await self.client.users.me()

    async def handle_callback(self, request) -> dict | tuple[dict, int]:
        """Verify untouched request bytes before queueing an event."""
        response = await self.webhook.handle(await request.get_data(), request.headers)
        return (
            response.body
            if response.status == 200
            else (response.body, response.status)
        )

    async def start_polling(self) -> None:
        logger.info(
            f"将在 {self.callback_server_host}:{self.port} 端口启动 QQ 官方机器人 webhook 适配器。",
        )
        await self.server.run_task(
            host=self.callback_server_host,
            port=self.port,
            shutdown_trigger=self.shutdown_trigger,
        )

    async def shutdown_trigger(self) -> None:
        await self.shutdown_event.wait()
