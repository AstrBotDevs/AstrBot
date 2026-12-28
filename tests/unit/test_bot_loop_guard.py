"""Two bots in a group must not reply to each other forever."""

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.bot_loop_guard import loop_guard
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
    loop_guard.__init__()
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
    monkeypatch.setattr(
        "astrbot.core.platform.astr_message_event.Metric.upload", AsyncMock()
    )
    clock = MagicMock(return_value=0.0)
    monkeypatch.setattr("astrbot.core.pipeline.bot_loop_guard.monotonic", clock)

    async def reply(event):
        await send.gate.wait()
        await event.send(MessageChain().message("reply"))

    async def new_scheduler():
        """Build a scheduler as a profile reload does."""
        wake = waking.WakingCheckStage()
        await wake.initialize(ctx)
        wake._umo_auto_name_recorder = MagicMock()
        scheduler = PipelineScheduler(ctx)
        scheduler.stages = [wake, SimpleNamespace(process=reply)]
        return scheduler

    def make_event(sender, group, mention, private):
        message = AstrBotMessage()
        message.type = (
            MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
        )
        message.self_id = "astrbot"
        message.sender = MessageMember(user_id=sender, nickname=sender)
        message.message = [At(qq="astrbot")] if mention else []
        message.message.append(Plain("hello"))
        return AstrMessageEvent(
            "hello",
            message,
            PlatformMetadata(id="test", name="test", description="Test"),
            group,
        )

    async def send(sender, *, group="group", mention=True, private=False):
        event = make_event(sender, group, mention, private)
        await send.scheduler.execute(event)
        return event._has_send_oper

    send.gate = asyncio.Event()
    send.gate.set()
    send.clock = clock
    send.config = config
    send.settings = config["platform_settings"]["bot_loop_guard"]
    send.ctx = ctx
    send.reply = reply
    send.make_event = make_event
    send.new_scheduler = new_scheduler
    send.scheduler = await new_scheduler()
    yield send
    loop_guard.__init__()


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
async def test_guard_uses_a_sliding_window_and_recovers_after_cooldown(say):
    """Slow conversations continue, and a paused sender is served again later."""
    for _ in range(LIMIT * 2):
        assert await say("slow")
        say.clock.return_value += 30

    # Three replies within 60 seconds that cross a fixed 60-second boundary.
    for at in (1050.0, 1070.0, 1100.0):
        say.clock.return_value = at
        assert await say("other-bot")
    # The cooldown starts at the reply that reached the limit, not at the first one.
    say.clock.return_value = 1399.0
    assert not await say("other-bot")
    say.clock.return_value = 1400.0
    assert await say("other-bot")


@pytest.mark.asyncio
async def test_guard_counts_each_group_separately(say):
    """Replies to one sender in another group do not count toward this group."""
    for _ in range(LIMIT - 1):
        assert await say("other-bot", group="a")
        assert await say("other-bot", group="b")
    assert await say("other-bot", group="a")
    assert not await say("other-bot", group="a")
    assert await say("other-bot", group="b")
    assert not await say("other-bot", group="b")


@pytest.mark.asyncio
async def test_concurrent_events_cannot_exceed_the_limit(say):
    """Events that are still in progress hold a slot, so a burst stays in the limit."""
    say.gate.clear()
    tasks = [asyncio.create_task(say("other-bot")) for _ in range(LIMIT * 2)]
    await asyncio.sleep(0)
    say.gate.set()
    assert sum(await asyncio.gather(*tasks)) == LIMIT
    assert not await say("other-bot")


@pytest.mark.asyncio
async def test_new_admin_is_not_blocked_by_an_active_cooldown(say):
    """The role is resolved before the cooldown applies."""
    while await say("other-bot"):
        pass
    say.config["admins_id"].append("other-bot")
    assert await say("other-bot")


@pytest.mark.asyncio
async def test_state_survives_scheduler_replacement_and_agent_delivery(say):
    """Reloads and agent output pipelines share one guard, and each event counts once."""
    for _ in range(LIMIT - 1):
        assert await say("other-bot")
    say.scheduler = await say.new_scheduler()

    # An agent runtime delivers one turn in several pipeline runs of its own.
    event = say.make_event("other-bot", "group", True, False)
    delivery = PipelineScheduler(say.ctx)
    delivery.stages = [SimpleNamespace(process=say.reply)]
    await delivery.execute(event)
    await delivery.execute(event)
    assert not await say("other-bot")
    assert await say("human")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [{"count": "many"}, {"cooldown": -5}, {"time": None}, {"count": 0}],
)
async def test_invalid_settings_disable_the_guard(say, bad):
    """Bad values turn the guard off with a warning instead of breaking group events."""
    say.settings.update(bad)
    assert all([await say("other-bot") for _ in range(LIMIT * 2)])


@pytest.mark.asyncio
async def test_numeric_strings_and_unknown_senders(say):
    """Numeric strings still work, and senders without an ID never share a cooldown."""
    say.settings["count"] = str(LIMIT)
    assert all([await say("") for _ in range(LIMIT * 2)])
    while await say("other-bot"):
        pass
    assert await say("human")
