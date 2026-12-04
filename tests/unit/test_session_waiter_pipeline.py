"""Session waiters are dispatched by the core pipeline after access checks."""

import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Image, Plain
from astrbot.core.pipeline.process_stage import stage as processing
from astrbot.core.pipeline.process_stage.method.star_request import StarRequestSubStage
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.waking_check import stage as waking
from astrbot.core.pipeline.whitelist_check.stage import WhitelistCheckStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent, event_context
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.permission import PermissionType, PermissionTypeFilter
from astrbot.core.star.star import StarMetadata, star_map, star_registry
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    StarHandlerRegistry,
)
from astrbot.core.utils import session_waiter as waiters
from astrbot.core.utils.session_waiter import (
    USER_SESSIONS,
    DefaultSessionFilter,
    SessionController,
    SessionFilter,
    SessionWaiter,
)


@pytest.mark.asyncio
async def test_stopping_session_waiter_wakes_timeout_task():
    controller = SessionController()
    holding_started = asyncio.Event()
    holding_finished = asyncio.Event()
    original_holding = controller._holding

    async def track_holding(event, timeout):
        holding_started.set()
        try:
            await original_holding(event, timeout)
        finally:
            holding_finished.set()

    controller._holding = track_holding
    controller.keep(timeout=60, reset_timeout=True)
    await holding_started.wait()
    controller.stop()

    await asyncio.wait_for(holding_finished.wait(), timeout=1)
    assert controller.future.done()


@pytest.mark.asyncio
async def test_keep_after_stop_does_not_start_timeout_task():
    controller = SessionController()
    controller.stop()

    try:
        controller.keep(timeout=60, reset_timeout=True)
        assert controller.current_event is None
    finally:
        controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("private", "state"),
    [
        (False, "waiting"),
        (True, "waiting"),
        (False, "custom"),
        (False, "blocked"),
        (False, "expired"),
        (False, "unmatched"),
        (False, "ordinary"),
    ],
)
async def test_session_waiter_pipeline(monkeypatch, private, state):
    """Preserve wakeup, access checks, custom IDs, and ordinary dispatch.

    Args:
        monkeypatch: Isolate waiters and plugin handler discovery.
        private: Whether the input is a private rather than group message.
        state: Waiting, blocked, expired, unmatched, custom, or ordinary input.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(admins_id=[], wake_prefix=["/"], plugin_set=[])
    config["platform_settings"].update(
        friend_message_needs_wake_prefix=True,
        unique_session=False,
        enable_id_white_list=state == "blocked",
        id_whitelist=["another-session"],
    )
    context = SimpleNamespace(
        astrbot_config=config, astrbot_config_id="test", db_helper=None
    )
    context.plugin_manager = SimpleNamespace(
        context=SimpleNamespace(get_config=lambda **_: config)
    )
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
    message.sender = MessageMember(user_id="user", nickname="User")
    message.message = [Plain("/next" if state == "ordinary" else "next")]
    event = AstrMessageEvent(
        message.message[0].text,
        message,
        PlatformMetadata(id="test", name="test", description="Test"),
        "session",
    )

    class SenderFilter(SessionFilter):
        def filter(self, event):
            return event.get_sender_id()

    session_filter = SenderFilter() if state == "custom" else DefaultSessionFilter()
    session_id = session_filter.filter(event)
    waiter = SessionWaiter(session_filter, session_id, False)
    waiter.handler = AsyncMock()
    if state == "expired":
        waiter.session_controller.stop()
    if state not in {"unmatched", "ordinary"}:
        monkeypatch.setitem(USER_SESSIONS, session_id, waiter)
    for module in (waking, processing):
        monkeypatch.setattr(module, "FILTERS", [session_filter, session_filter])
    monkeypatch.setattr(
        waking.star_handlers_registry, "get_handlers_by_event_type", lambda *a, **kw: []
    )

    wake = waking.WakingCheckStage()
    whitelist = WhitelistCheckStage()
    await wake.initialize(context)
    await whitelist.initialize(context)
    process = processing.ProcessStage()
    process.ctx = context
    process.star_request_sub_stage = SimpleNamespace(process=AsyncMock())

    async def agent(current):
        current.set_extra("agent_called", True)
        yield

    process.agent_sub_stage = SimpleNamespace(process=agent)
    preprocess = AsyncMock(
        side_effect=lambda current: current.set_extra("preprocessed", True)
    )
    scheduler = object.__new__(PipelineScheduler)
    scheduler.stages = [wake, whitelist, SimpleNamespace(process=preprocess), process]
    await scheduler._process_stages(event)

    consumed = state in {"waiting", "custom"}
    assert waiter.handler.await_count == int(consumed)
    process.star_request_sub_stage.process.assert_not_called()
    assert bool(event.get_extra("agent_called", False)) == (state == "ordinary")
    if consumed:
        waiter.handler.assert_awaited_once_with(waiter.session_controller, event)
        assert event.is_wake and not event.is_at_or_wake_command
        assert event.get_extra("preprocessed") and event.is_stopped()
    elif state != "ordinary":
        preprocess.assert_not_awaited()
        assert event.is_stopped()


@pytest_asyncio.fixture
async def empty_waiter_pipeline(monkeypatch):
    """Run real wake, waiter and builtin handling with offline agent admission.

    Args:
        monkeypatch: Isolate global waiter state and plugin discovery.

    Yields:
        Pipeline factory, event factory, and recorded ordinary agent admissions.
    """
    # Import decorators register unbound plugin methods; keep them local to this
    # fixture instead of exposing them to unrelated real-pipeline tests.
    registry = waking.star_handlers_registry
    previous_handlers = list(registry)
    previous_plugins = star_map.copy()
    previous_stars = list(star_registry)
    from astrbot.builtin_stars.astrbot.main import Main

    registry.clear()
    for handler in previous_handlers:
        registry.append(handler)
    star_map.clear()
    star_map.update(previous_plugins)
    star_registry[:] = previous_stars
    monkeypatch.setattr(waiters, "USER_SESSIONS", {})
    monkeypatch.setattr(waiters, "FILTERS", [])
    for module in (waking, processing):
        monkeypatch.setattr(module, "USER_SESSIONS", waiters.USER_SESSIONS)
        monkeypatch.setattr(module, "FILTERS", waiters.FILTERS)
    monkeypatch.setattr(
        waking.star_handlers_registry, "get_handlers_by_event_type", lambda *a, **kw: []
    )
    tasks = []
    admitted = []

    def event(text="", parts=None, *, private=False, sender="user-a"):
        message = AstrBotMessage()
        message.type = (
            MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
        )
        message.self_id = "bot"
        message.group_id = "" if private else "group"
        message.sender = MessageMember(user_id=sender, nickname="Fixture")
        message.message = parts if parts is not None else [Plain(text)]
        message.raw_message = {"synthetic": True}
        return AstrMessageEvent(
            text,
            message,
            PlatformMetadata(id="test", name="test", description="Test"),
            sender if private else "group",
        )

    async def pipeline(*, enabled=True, reply=True, private_prefix=True):
        config = copy.deepcopy(DEFAULT_CONFIG)
        config.update(admins_id=[], wake_prefix=["botwake", "/"], plugin_set=[])
        config["platform_settings"].update(
            empty_mention_waiting=enabled,
            empty_mention_waiting_need_reply=reply,
            friend_message_needs_wake_prefix=private_prefix,
        )
        main = Main.__new__(Main)
        main.group_chat_context = None
        queue = asyncio.Queue()
        main.context = SimpleNamespace(
            get_config=lambda **_: config,
            get_locale=AsyncMock(return_value="en-US"),
            get_event_queue=lambda: queue,
            conversation_manager=SimpleNamespace(
                get_curr_conversation_id=AsyncMock(return_value="conversation"),
                get_conversation=AsyncMock(return_value=None),
            ),
        )
        context = SimpleNamespace(
            astrbot_config=config,
            astrbot_config_id="test",
            db_helper=None,
            plugin_manager=SimpleNamespace(context=main.context),
        )
        wake = waking.WakingCheckStage()
        await wake.initialize(context)
        process = processing.ProcessStage()
        process.ctx = context
        greetings = []

        async def builtin(current):
            async for response in main.handle_empty_mention(current):
                yield response

        async def agent(current):
            request = current.get_extra("provider_request")
            if isinstance(request, ProviderRequest):
                greetings.append(request)
                current.set_extra("provider_request", None)
                current._has_send_oper = True
            else:
                admitted.append(current)
                for path in current._temporary_local_files:
                    assert Path(path).exists()
            yield

        process.star_request_sub_stage = SimpleNamespace(process=builtin)
        process.agent_sub_stage = SimpleNamespace(process=agent)
        scheduler = object.__new__(PipelineScheduler)
        scheduler.stages = [wake, process]

        async def inbound(current):
            # Plugin activation is external to this fixture; the real builtin body
            # still executes through ProcessStage's ProviderRequest handling.
            with event_context(current):
                await wake.process(current)
                current.set_extra("activated_handlers", ["builtin"])
                if not current.is_stopped():
                    await scheduler._process_stages(current, from_stage=1)

        async def arm(current):
            task = asyncio.create_task(inbound(current))
            tasks.append(task)
            for _ in range(40):
                if waiters.USER_SESSIONS or task.done():
                    break
                await asyncio.sleep(0)
            return task

        return SimpleNamespace(
            inbound=inbound,
            arm=arm,
            queue=queue,
            greetings=greetings,
            config=config,
            context=context,
            wake=wake,
            process=process,
        )

    yield pipeline, event, admitted
    for waiter in list(waiters.USER_SESSIONS.values()):
        waiter.session_controller.stop()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("at", [False, True])
@pytest.mark.parametrize("text", ["", "What is shown?"])
async def test_empty_wake_preserves_image_event_and_greeting(
    empty_waiter_pipeline, tmp_path, private, at, text
):
    pipeline, event, admitted = empty_waiter_pipeline
    harness = await pipeline()
    wake = event(
        "" if at else "botwake", [At(qq="bot")] if at else None, private=private
    )
    task = await harness.arm(wake)
    assert len(harness.greetings) == 1
    assert waiters.USER_SESSIONS
    source = tmp_path / "fixture.png"
    source.write_bytes(b"synthetic image bytes")
    image = Image(file=str(source))
    incoming = event(text, ([Plain(text)] if text else []) + [image], private=private)
    incoming.track_temporary_local_file(str(source))
    result = incoming.make_result()
    incoming.set_result(result)
    raw = incoming.message_obj.raw_message
    await harness.inbound(incoming)
    assert admitted == [incoming]
    assert incoming.get_messages()[-1] is image
    assert incoming.message_obj.raw_message is raw
    assert incoming.get_result() is result
    assert not incoming.is_stopped()
    assert incoming.is_at_or_wake_command
    assert harness.queue.empty()
    assert not source.exists()
    await asyncio.wait_for(task, 1)
    assert not waiters.USER_SESSIONS and not waiters.FILTERS


@pytest.mark.asyncio
@pytest.mark.parametrize("at", [False, True])
async def test_empty_waiting_disable_applies_to_both_wake_forms(
    empty_waiter_pipeline, at
):
    pipeline, event, _ = empty_waiter_pipeline
    harness = await pipeline(enabled=False)
    wake = event("" if at else "botwake", [At(qq="bot")] if at else None)
    task = await harness.arm(wake)
    assert not waiters.USER_SESSIONS
    assert not harness.greetings
    await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
async def test_empty_waiter_does_not_awaken_other_group_sender(empty_waiter_pipeline):
    pipeline, event, admitted = empty_waiter_pipeline
    harness = await pipeline()
    task = await harness.arm(event("botwake"))
    other = event(parts=[Image(file="fixture.png")], sender="user-b")
    await harness.inbound(other)
    assert admitted == []
    assert not other.is_wake
    assert waiters.USER_SESSIONS and not task.done()
    same = event("question")
    await harness.inbound(same)
    assert admitted == [same]
    await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
async def test_empty_waiter_keeps_slash_command_prefix(empty_waiter_pipeline):
    pipeline, event, admitted = empty_waiter_pipeline
    harness = await pipeline()
    task = await harness.arm(event("botwake"))
    incoming = event("/绑定")
    await harness.inbound(incoming)

    async def bind(self, event):
        pass

    command = CommandFilter("绑定", handler_md=SimpleNamespace(handler=bind))
    assert incoming.message_str == "绑定"
    assert command.filter(incoming, harness.config)
    assert admitted == [incoming] and not incoming.is_stopped()
    assert harness.config["wake_prefix"] == ["botwake", "/"]
    assert harness.queue.empty()
    await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("at", [False, True])
@pytest.mark.parametrize(
    "scenario",
    [
        "command",
        "slash",
        "permission",
        "whitelist",
        "other",
        "expired",
        "legacy",
        "replacement",
    ],
)
async def test_empty_waiter_selects_commands_before_dispatch(
    empty_waiter_pipeline, monkeypatch, at, scenario
):
    pipeline, event, admitted = empty_waiter_pipeline
    harness = await pipeline()
    task = await harness.arm(
        event("" if at else "botwake", [At(qq="bot")] if at else None)
    )
    assert len(harness.greetings) == 1
    waiter = next(iter(waiters.USER_SESSIONS.values()))
    callback = AsyncMock(wraps=waiter.handler)
    waiter.handler = callback
    calls = []

    async def command(current):
        calls.append(current)
        current.stop_event()

    metadata = StarHandlerMetadata(
        event_type=EventType.AdapterMessageEvent,
        handler_full_name="fixture.command",
        handler_name="command",
        handler_module_path="fixture",
        handler=command,
        event_filters=[],
    )
    metadata.event_filters.append(
        CommandFilter("synthetic-command", handler_md=metadata)
    )
    if scenario == "permission":
        metadata.event_filters.append(PermissionTypeFilter(PermissionType.ADMIN))
        harness.wake.no_permission_reply = False
    monkeypatch.setitem(star_map, "fixture", StarMetadata(name="fixture"))
    registry = StarHandlerRegistry()
    registry.append(metadata)
    monkeypatch.setattr(waking, "star_handlers_registry", registry)
    harness.config["plugin_set"] = ["fixture"]
    incoming = event(
        "/synthetic-command" if scenario == "slash" else "synthetic-command",
        sender="user-b" if scenario == "other" else "user-a",
    )
    if scenario == "expired":
        waiter.session_controller.stop()
        await asyncio.wait_for(task, 1)
    elif scenario == "whitelist":
        harness.config["platform_settings"].update(
            enable_id_white_list=True, id_whitelist=["another-group"]
        )
    elif scenario in {"legacy", "replacement"}:

        class ReplacementFilter(SessionFilter):
            def filter(self, current):
                return f"{current.unified_msg_origin}:{current.get_sender_id()}"

        session_filter = (
            DefaultSessionFilter() if scenario == "legacy" else ReplacementFilter()
        )
        waiter = SessionWaiter(session_filter, session_filter.filter(incoming), False)
        waiter.handler = AsyncMock(return_value=None)
        if scenario == "legacy":
            waiters.USER_SESSIONS.clear()
            waiters.FILTERS.clear()
        waiters.USER_SESSIONS[waiter.session_id] = waiter
        waiters.FILTERS.append(session_filter)
    whitelist = WhitelistCheckStage()
    await whitelist.initialize(harness.context)
    star = StarRequestSubStage()
    await star.initialize(harness.context)
    harness.process.star_request_sub_stage = star
    scheduler = object.__new__(PipelineScheduler)
    scheduler.stages = [harness.wake, whitelist, harness.process]
    with event_context(incoming):
        await scheduler._process_stages(incoming)

    if scenario in {"command", "slash"}:
        assert incoming.get_extra("activated_handlers") == [metadata]
        assert calls == [incoming]
        callback.assert_awaited_once()
        await asyncio.wait_for(task, 1)
    else:
        assert calls == []
        callback.assert_not_awaited()
        if scenario in {"legacy", "replacement"}:
            assert not incoming.is_at_or_wake_command
            assert incoming.get_extra("activated_handlers") == []
            waiter.handler.assert_awaited_once()
            waiter.session_controller.stop()
        elif scenario != "expired":
            assert not task.done()
    assert admitted == []
    assert incoming.is_stopped()
    assert harness.queue.empty()


@pytest.mark.asyncio
async def test_empty_waiter_timeout_and_pending_cleanup(empty_waiter_pipeline):
    pipeline, event, admitted = empty_waiter_pipeline
    harness = await pipeline()
    task = await harness.arm(event("botwake"))
    waiter = next(iter(waiters.USER_SESSIONS.values()))
    waiter.session_controller.keep(0.01, reset_timeout=True)
    await asyncio.wait_for(task, 1)
    assert not waiters.USER_SESSIONS and not waiters.FILTERS
    await harness.inbound(event(parts=[Image(file="fixture.png")]))
    assert admitted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, False])
async def test_session_waiter_explicit_pass_through_preserves_legacy_none(
    monkeypatch, answer
):
    session_filter = DefaultSessionFilter()
    waiter = SessionWaiter(session_filter, "fixture", False)

    async def handler(controller, event):
        return answer

    waiter.handler = handler
    monkeypatch.setitem(USER_SESSIONS, "fixture", waiter)
    consumed = await SessionWaiter.trigger("fixture", SimpleNamespace())
    assert consumed is (answer is None)
    waiter.session_controller.stop()
    assert await SessionWaiter.trigger("fixture", SimpleNamespace()) is False


@pytest.mark.asyncio
async def test_completed_waiter_does_not_consume_event_queued_on_trigger_lock(
    monkeypatch,
):
    session_filter = DefaultSessionFilter()
    waiter = SessionWaiter(session_filter, "fixture", False)

    async def handler(controller, event):
        controller.stop()

    waiter.handler = handler
    monkeypatch.setitem(USER_SESSIONS, "fixture", waiter)
    async with waiter._lock:
        first = asyncio.create_task(SessionWaiter.trigger("fixture", SimpleNamespace()))
        second = asyncio.create_task(
            SessionWaiter.trigger("fixture", SimpleNamespace())
        )
        await asyncio.sleep(0)
    assert await first is True
    assert await second is False


@pytest.mark.asyncio
async def test_old_registration_cleanup_preserves_replacement(monkeypatch):
    monkeypatch.setattr(waiters, "USER_SESSIONS", {})
    monkeypatch.setattr(waiters, "FILTERS", [])
    first_filter, second_filter = DefaultSessionFilter(), DefaultSessionFilter()
    first = SessionWaiter(first_filter, "fixture", False)
    second = SessionWaiter(second_filter, "fixture", False)
    waiters.FILTERS.extend([first_filter, second_filter])

    async def handler(controller, event):
        pass

    first_task = asyncio.create_task(first.register_wait(handler))
    await asyncio.sleep(0)
    second_task = asyncio.create_task(second.register_wait(handler))
    await asyncio.sleep(0)
    try:
        first.session_controller.stop()
        await first_task
        assert waiters.USER_SESSIONS.get("fixture") is second
        assert waiters.FILTERS == [second_filter]
        assert not second_task.done()
    finally:
        second.session_controller.stop()
        await second_task


@pytest.mark.asyncio
async def test_replaced_waiter_is_not_called_after_waiting_for_its_lock(monkeypatch):
    session_filter = DefaultSessionFilter()
    old = SessionWaiter(session_filter, "fixture", False)
    replacement = SessionWaiter(session_filter, "fixture", False)
    old.handler = AsyncMock()
    monkeypatch.setitem(USER_SESSIONS, "fixture", old)
    async with old._lock:
        pending = asyncio.create_task(
            SessionWaiter.trigger("fixture", SimpleNamespace())
        )
        await asyncio.sleep(0)
        monkeypatch.setitem(USER_SESSIONS, "fixture", replacement)
    assert await pending is False
    old.handler.assert_not_awaited()
    old.session_controller.stop()
    replacement.session_controller.stop()


@pytest.mark.asyncio
async def test_shared_filter_survives_old_cleanup_until_last_registration(monkeypatch):
    monkeypatch.setattr(waiters, "USER_SESSIONS", {})
    session_filter = DefaultSessionFilter()
    monkeypatch.setattr(waiters, "FILTERS", [session_filter, session_filter])
    old = SessionWaiter(session_filter, "fixture", False)
    replacement = SessionWaiter(session_filter, "fixture", False)
    waiters.USER_SESSIONS["fixture"] = replacement
    old._cleanup()
    old._cleanup()
    assert session_filter in waiters.FILTERS
    assert waiters.USER_SESSIONS["fixture"] is replacement
    replacement._cleanup()
    assert not waiters.FILTERS and not waiters.USER_SESSIONS
