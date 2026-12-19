from types import SimpleNamespace

import pytest

from astrbot.core.message.components import AtAll, Plain
from astrbot.core.platform.sources.lark.lark_adapter import LarkPlatformAdapter


@pytest.mark.asyncio
async def test_lark_text_at_all_becomes_at_all_component():
    adapter = LarkPlatformAdapter.__new__(LarkPlatformAdapter)
    mentions = [
        SimpleNamespace(
            key="@_all",
            id=SimpleNamespace(open_id="all"),
            name="所有人",
        )
    ]
    at_map = adapter._build_at_map(mentions)

    components = await adapter._parse_message_components(
        message_id="message-1",
        message_type="text",
        content={"text": "@_all hello"},
        at_map=at_map,
    )

    assert isinstance(components[0], AtAll)
    assert components[1] == Plain("hello")
    assert all("@_all" not in getattr(component, "text", "") for component in components)


@pytest.mark.asyncio
async def test_lark_text_at_all_works_without_a_mention_entry():
    adapter = LarkPlatformAdapter.__new__(LarkPlatformAdapter)

    components = await adapter._parse_message_components(
        message_id="message-1",
        message_type="text",
        content={"text": "@_all hello"},
        at_map={},
    )

    assert isinstance(components[0], AtAll)
    assert components[1] == Plain("hello")


@pytest.mark.asyncio
async def test_lark_text_does_not_split_at_all_prefixed_identifier():
    adapter = LarkPlatformAdapter.__new__(LarkPlatformAdapter)

    components = await adapter._parse_message_components(
        message_id="message-1",
        message_type="text",
        content={"text": "@_all_employees hello"},
        at_map={},
    )

    assert components == [Plain("@_all_employees hello")]
