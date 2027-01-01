import asyncio

import pytest

from astrbot.core.message.components import Plain
from astrbot.core.platform.sources.satori.satori_adapter import (
    SatoriPlatformAdapter,
)


@pytest.mark.asyncio
async def test_satori_formatting_elements_keep_their_text_once():
    adapter = SatoriPlatformAdapter({"id": "satori-test"}, {}, asyncio.Queue())

    message = await adapter.convert_satori_message(
        {"id": "message-1", "content": "<p>hello <b>big</b> world</p>!"},
        {"id": "user-1", "name": "Alice"},
        {"id": "channel-1"},
        None,
        {"user": {"id": "bot-1"}},
    )

    assert message is not None
    assert message.message_str == "hello big world!"
    assert [c.text for c in message.message if isinstance(c, Plain)] == [
        "hello ",
        "big",
        " world",
        "!",
    ]
