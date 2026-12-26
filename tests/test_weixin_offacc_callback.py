import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.platform.sources.weixin_official_account.weixin_offacc_adapter import (
    WeixinOfficialAccountServer,
)

CONFIG = {
    "port": 0,
    "token": "token",
    "encoding_aes_key": "a" * 43,
    "appid": "appid",
}


def _server_with_decrypted(xml: str) -> WeixinOfficialAccountServer:
    server = WeixinOfficialAccountServer(asyncio.Queue(), CONFIG, {})
    server.crypto = Mock()
    server.crypto.decrypt_message.return_value = xml
    return server


def _request() -> Mock:
    request = Mock()
    request.get_data = AsyncMock(return_value=b"<xml/>")
    request.args = {"msg_signature": "signature", "timestamp": "1", "nonce": "nonce"}
    return request


@pytest.mark.asyncio
async def test_callback_acknowledges_a_body_it_cannot_parse():
    server = _server_with_decrypted("not xml at all")
    assert await server.handle_callback(_request()) == "success"


@pytest.mark.asyncio
async def test_callback_acknowledges_an_empty_message():
    server = _server_with_decrypted("<xml></xml>")
    assert await server.handle_callback(_request()) == "success"
