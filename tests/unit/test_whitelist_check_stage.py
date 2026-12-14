"""Regression tests for the ID whitelist pipeline stage."""

from types import SimpleNamespace

import pytest

from astrbot.core.pipeline.whitelist_check.stage import WhitelistCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata


def _make_webchat_event(session_id: str) -> AstrMessageEvent:
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "astrbot"
    message.sender = MessageMember(user_id=session_id)
    message.message = []
    return AstrMessageEvent(
        "",
        message,
        PlatformMetadata(id="webchat", name="webchat", description="WebChat"),
        session_id,
    )


async def _make_stage(whitelist: list[str]) -> WhitelistCheckStage:
    stage = WhitelistCheckStage()
    ctx = SimpleNamespace(
        astrbot_config={
            "platform_settings": {
                "enable_id_white_list": True,
                "id_whitelist": whitelist,
                "wl_ignore_admin_on_group": False,
                "wl_ignore_admin_on_friend": False,
                "id_whitelist_log": False,
            }
        }
    )
    await stage.initialize(ctx)
    return stage


@pytest.mark.asyncio
async def test_webchat_session_outside_whitelist_is_stopped():
    """A WebChat session that is not allowlisted must not reach the agent."""
    stage = await _make_stage(["webchat:FriendMessage:webchat!owner!pt"])
    event = _make_webchat_event("webchat!intruder!pt")

    await stage.process(event)

    assert event.is_stopped()


@pytest.mark.asyncio
async def test_webchat_session_inside_whitelist_is_allowed():
    """Allowlisted WebChat sessions keep flowing through the pipeline."""
    stage = await _make_stage(["webchat:FriendMessage:webchat!owner!pt"])
    event = _make_webchat_event("webchat!owner!pt")

    await stage.process(event)

    assert not event.is_stopped()
