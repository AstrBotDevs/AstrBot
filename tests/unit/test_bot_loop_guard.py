"""Two bots in a group must not reply to each other forever."""

import copy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check import stage as waking
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata

LIMIT = 3


@pytest_asyncio.fixture
async def say(monkeypatch):
    """Send one message through the real scheduler and return whether AstrBot replied."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["admins_id"] = ["admin"]
    config["platform_settings"]["bot_loop_guard"] = {
        "enable": True,
        "time": 60,
        "count": LIMIT,
        "cooldown": 300,
    }
    manager = SimpleNamespace(_create_message_config=lambda _: (config, frozenset()))
    ctx = SimpleNamespace(
        astrbot_config=config,
        astrbot_config_id="test",
        db_helper=None,
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(
                get_config=lambda **_: config, astrbot_config_mgr=manager
            )
        ),
    )
    monkeypatch.setattr(
        waking.star_handlers_registry, "get_handlers_by_event_type", lambda *a, **k: []
    )
    wake = waking.WakingCheckStage()
    await wake.initialize(ctx)
    wake._umo_auto_name_recorder = MagicMock()

    async def reply(event):
        await event.send(MessageChain().message("reply"))

    scheduler = PipelineScheduler(ctx)
    scheduler.stages = [wake, SimpleNamespace(process=reply)]

    async def send(sender, *, group="group", mention=True, private=False):
        message = AstrBotMessage()
        message.type = (
            MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
        )
        message.self_id = "astrbot"
        message.sender = MessageMember(user_id=sender, nickname=sender)
        message.message = [At(qq="astrbot")] if mention else []
        message.message.append(Plain("hello"))
        event = AstrMessageEvent(
            "hello",
            message,
            PlatformMetadata(id="test", name="test", description="Test"),
            group,
        )
        await scheduler.execute(event)
        return event._has_send_oper

    send.settings = config["platform_settings"]["bot_loop_guard"]
    return send


@pytest.mark.asyncio
async def test_bot_reply_loop_stops_without_blocking_others(say):
    """The other bot answers every reply, so only AstrBot can end the loop."""
    turns = 0
    while turns < 20 and await say("other-bot"):
        turns += 1

    assert turns == LIMIT
    assert await say("human")
    assert await say("other-bot", group="another-group")


@pytest.mark.asyncio
async def test_guard_ignores_traffic_that_is_not_a_group_reply_loop(say):
    """Unanswered chatter, admins, private chats, and a disabled guard never trip it."""
    for _ in range(LIMIT * 2):
        assert not await say("chatty", mention=False)
        assert await say("admin")
        assert await say("friend", group="friend", private=True)
    assert await say("chatty")

    say.settings["enable"] = False
    assert all([await say("other-bot") for _ in range(LIMIT * 2)])


@pytest.mark.asyncio
async def test_guard_uses_a_sliding_window_and_recovers_after_cooldown(
    say, monkeypatch
):
    """Slow conversations continue, and a paused sender is served again later."""
    clock = MagicMock(return_value=0.0)
    monkeypatch.setattr("astrbot.core.pipeline.bot_loop_guard.monotonic", clock)
    for _ in range(LIMIT * 2):
        assert await say("slow")
        clock.return_value += 30

    clock.return_value = 1000.0
    for _ in range(LIMIT):
        assert await say("other-bot")
    clock.return_value = 1299.0
    assert not await say("other-bot")
    clock.return_value = 1300.0
    assert await say("other-bot")
