import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain
from astrbot.core.platform.sources.lark.lark_event import LarkMessageEvent


@pytest.mark.asyncio
async def test_image_reply_reuses_upload_and_uuid_after_connect_error(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    image = tmp_path / "reply.png"
    image.write_bytes(b"test image")
    client = MagicMock()
    api = client.im.v1
    api.image.acreate = AsyncMock(
        return_value=SimpleNamespace(
            success=lambda: True, data=SimpleNamespace(image_key="img_test")
        )
    )
    api.message.areply = AsyncMock(
        side_effect=[
            httpx.ConnectError("TLS handshake failed"),
            SimpleNamespace(success=lambda: True),
        ]
    )

    await LarkMessageEvent.send_message_chain(
        MessageChain([Image.fromFileSystem(str(image))]),
        client,
        reply_message_id="om_test",
    )

    api.image.acreate.assert_awaited_once()
    first, retry = [
        call.args[0].request_body for call in api.message.areply.await_args_list
    ]
    assert first.uuid and retry.uuid == first.uuid
    assert retry.content == first.content
    assert json.loads(retry.content)["zh_cn"]["content"] == [
        [{"tag": "img", "image_key": "img_test"}]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "attempts"), [(httpx.ConnectTimeout, 3), (httpx.ReadTimeout, 1)]
)
async def test_proactive_send_limits_retries_to_connection_failures(
    monkeypatch, error, attempts
):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    client = MagicMock()
    create = client.im.v1.message.acreate = AsyncMock(side_effect=error("timeout"))

    with pytest.raises(error):
        await LarkMessageEvent.send_message_chain(
            MessageChain([Plain("hello")]),
            client,
            receive_id="oc_test",
            receive_id_type="chat_id",
        )

    assert create.await_count == attempts
