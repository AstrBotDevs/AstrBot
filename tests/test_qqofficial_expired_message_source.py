"""Regression tests for sends from an expired QQ Official event.

When ``message_obj.raw_message`` is no longer a usable botpy message (for
example an old event reused by a debounce plugin after its lifecycle), the
adapter used to log a warning and return ``None``. Callers therefore treated
the reply as delivered even though nothing was sent. The adapter must raise so
the failure reaches the respond stage.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    PlatformMetadata,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
)


def _make_event(raw_message: object) -> QQOfficialMessageEvent:
    abm = AstrBotMessage()
    abm.message_id = "msg-1"
    abm.session_id = "user-1"
    abm.self_id = "bot-1"
    abm.sender = MessageMember(user_id="user-1", nickname="u")
    abm.type = MessageType.FRIEND_MESSAGE
    abm.message_str = "ping"
    abm.message = []
    abm.raw_message = raw_message
    meta = PlatformMetadata(name="qq_official", description="t", id="qq_official")
    bot = SimpleNamespace(api=SimpleNamespace())
    return QQOfficialMessageEvent(
        message_str="ping",
        message_obj=abm,
        platform_meta=meta,
        session_id="user-1",
        bot=bot,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_message",
    [None, object()],
    ids=["raw-message-none", "raw-message-wrong-type"],
)
async def test_send_raises_when_raw_message_is_unusable(raw_message: object) -> None:
    """An unusable message source must not look like a successful send."""
    event = _make_event(raw_message)

    with pytest.raises(RuntimeError, match="raw_message"):
        await event.send(MessageChain([Plain("hello")]))
