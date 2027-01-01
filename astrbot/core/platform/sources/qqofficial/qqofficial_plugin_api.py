"""QQ client methods used via AstrBot's get_client().api and event.bot.api."""

from typing import Any

from qqbot import Client
from qqbot.types import MessageReceipt, UploadedFile


class QQOfficialPluginAPI:
    """Keep common plugin calls working while the adapter uses SDK resources."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self.me = client.users.me
        self.get_channel = client.channels.get
        self.get_guild = client.guilds.get
        self.get_message = client.messages.get_channel
        self.post_message = client.messages.send_channel
        self.post_dms = client.messages.send_dm
        self.on_interaction_result = client.interactions.ack

    async def post_group_message(
        self,
        group_openid: str,
        msg_type: int = 0,
        content: str | None = None,
        *,
        msg_seq: int = 1,
        **kwargs: Any,
    ) -> MessageReceipt:
        """Keep the original positional message type and sequence default."""
        return await self._client.messages.send_group(
            group_openid, content, msg_type=msg_type, msg_seq=int(msg_seq), **kwargs
        )

    async def post_c2c_message(
        self,
        openid: str,
        msg_type: int = 0,
        content: str | None = None,
        *,
        msg_seq: int | str = 1,
        **kwargs: Any,
    ) -> MessageReceipt:
        """Translate the old openid name and string sequence numbers."""
        return await self._client.messages.send_c2c(
            openid, content, msg_type=msg_type, msg_seq=int(msg_seq), **kwargs
        )

    async def post_group_file(
        self, group_openid: str, file_type: int, url: str, srv_send_msg: bool = False
    ) -> UploadedFile:
        """Upload a URL for a group using the original positional arguments."""
        return await self._client.files.upload_group(
            group_openid, file_type, url=url, srv_send_msg=srv_send_msg
        )

    async def post_c2c_file(
        self, openid: str, file_type: int, url: str, srv_send_msg: bool = False
    ) -> UploadedFile:
        """Upload a URL for a friend using the original positional arguments."""
        return await self._client.files.upload_c2c(
            openid, file_type, url=url, srv_send_msg=srv_send_msg
        )
