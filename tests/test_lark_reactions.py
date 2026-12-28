import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from astrbot.core.platform.sources.lark.lark_adapter import LarkPlatformAdapter


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["created", "deleted"])
async def test_lark_socket_acknowledges_reactions_without_dispatching_messages(action):
    adapter = LarkPlatformAdapter(
        {"id": "lark-test", "app_id": "app-id", "app_secret": "app-secret"},
        {},
        asyncio.Queue(),
    )
    adapter.convert_msg = AsyncMock()
    payload = {
        "schema": "2.0",
        "header": {"event_type": f"im.message.reaction.{action}_v1"},
        "event": {"message_id": "om_test", "reaction_type": {"emoji_type": "OK"}},
    }

    # Follow the SDK's WebSocket dispatch path across the lark-oapi method rename.
    handler = adapter.event_handler
    dispatch = (
        getattr(handler, "_do_without_validation", None)
        or handler.do_without_validation
    )
    result = dispatch(json.dumps(payload).encode())
    await asyncio.sleep(0)

    assert result is None
    adapter.convert_msg.assert_not_called()
