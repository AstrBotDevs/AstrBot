import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.api.message_components import Image, Json, Plain
from astrbot.api.provider import LLMResponse, Provider, ProviderRequest
from astrbot.builtin_stars.astrbot.group_chat_context import GroupChatContext
from astrbot.builtin_stars.astrbot.main import Main
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.message_type import MessageType


def make_main_with_conversation_manager(conv_mgr):
    main = Main.__new__(Main)
    main.context = MagicMock()
    main.context.get_using_provider_async = AsyncMock(
        side_effect=lambda *args, **kwargs: main.context.get_using_provider(
            *args,
            **kwargs,
        )
    )
    main.context.conversation_manager = conv_mgr
    return main


def _make_extras_store():
    """Return a mutable dict and get_extra / set_extra side_effects bound to it."""
    store: dict[str, object] = {}
    get_extra = lambda key, default=None: store.get(key, default)  # noqa: E731
    set_extra = store.__setitem__  # type: ignore[assignment]
    return store, get_extra, set_extra


def make_event(
    umo: str = "aiocqhttp:GroupMessage:user_123_group_456",
    *,
    handlers_parsed_params: dict | None = None,
):
    event = MagicMock()
    event.unified_msg_origin = umo
    event.get_platform_id.return_value = "aiocqhttp"
    event.message_obj = SimpleNamespace(message=[Plain("hello")])
    event.message_str = "hello"
    event.session_id = "session-1"

    store, get_extra, set_extra = _make_extras_store()
    # Simulate WakingCheckStage output: an empty dict means no command matched.
    store["handlers_parsed_params"] = (
        {} if handlers_parsed_params is None else handlers_parsed_params
    )
    event.get_extra.side_effect = get_extra
    event.set_extra.side_effect = set_extra
    return event


@pytest.mark.asyncio
async def test_active_reply_does_not_create_conversation_when_current_missing():
    conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value=None),
        new_conversation=AsyncMock(),
        get_conversation=AsyncMock(),
    )
    main = make_main_with_conversation_manager(conv_mgr)
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_icl_enable": False,
            "active_reply": {"enable": True},
        },
    }
    main.context.get_using_provider.return_value = object()
    main.group_chat_context = SimpleNamespace(
        need_active_reply=AsyncMock(return_value=True),
        handle_message=AsyncMock(),
    )
    event = make_event()

    results = [item async for item in main.on_message(event)]

    assert results == []
    conv_mgr.get_curr_conversation_id.assert_awaited_once_with(event.unified_msg_origin)
    conv_mgr.new_conversation.assert_not_called()
    conv_mgr.get_conversation.assert_not_called()
    event.request_llm.assert_not_called()


@pytest.mark.asyncio
async def test_active_reply_reuses_current_umo_conversation():
    conv = SimpleNamespace(cid="cid-1")
    conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value="cid-1"),
        new_conversation=AsyncMock(),
        get_conversation=AsyncMock(return_value=conv),
    )
    main = make_main_with_conversation_manager(conv_mgr)
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_icl_enable": False,
            "active_reply": {"enable": True},
        },
    }
    main.context.get_using_provider.return_value = object()
    main.group_chat_context = SimpleNamespace(
        need_active_reply=AsyncMock(return_value=True),
        handle_message=AsyncMock(),
    )
    event = make_event("aiocqhttp:GroupMessage:user_999_group_456")
    llm_request = object()
    event.request_llm.return_value = llm_request

    results = [item async for item in main.on_message(event)]

    assert results == [llm_request]
    conv_mgr.get_curr_conversation_id.assert_awaited_once_with(event.unified_msg_origin)
    conv_mgr.new_conversation.assert_not_called()
    conv_mgr.get_conversation.assert_awaited_once_with(
        event.unified_msg_origin,
        "cid-1",
    )
    event.request_llm.assert_called_once_with(
        prompt="hello",
        session_id="session-1",
        image_urls=[],
        conversation=conv,
    )


@pytest.mark.asyncio
async def test_on_message_does_not_clear_group_context_on_first_enabled_message():
    main = Main.__new__(Main)
    main.context = MagicMock()
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_icl_enable": True,
            "active_reply": {"enable": False},
        },
    }
    main.group_chat_context = SimpleNamespace(
        need_active_reply=AsyncMock(return_value=False),
        handle_message=AsyncMock(),
        remove_session=AsyncMock(),
    )
    event = make_event()

    async for _ in main.on_message(event):
        pass

    main.group_chat_context.need_active_reply.assert_awaited_once_with(event)
    main.group_chat_context.handle_message.assert_awaited_once_with(event)
    main.group_chat_context.remove_session.assert_not_called()


@pytest.mark.asyncio
async def test_on_message_records_json_card_and_checks_active_reply():
    main = Main.__new__(Main)
    main.context = MagicMock()
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_icl_enable": True,
            "active_reply": {"enable": False},
        },
    }
    main.group_chat_context = SimpleNamespace(
        need_active_reply=AsyncMock(return_value=False),
        handle_message=AsyncMock(),
    )
    event = make_event()
    event.message_obj.message = [Json(data={"meta": {"news": {"title": "News"}}})]

    async for _ in main.on_message(event):
        pass

    main.group_chat_context.need_active_reply.assert_awaited_once_with(event)
    main.group_chat_context.handle_message.assert_awaited_once_with(event)


@pytest.mark.asyncio
async def test_on_message_skips_recording_when_command_handler_matched():
    """A slash-command message (handlers_parsed_params non-empty) must not be
    recorded into the group context buffer."""
    main = Main.__new__(Main)
    main.context = MagicMock()
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_icl_enable": True,
            "active_reply": {"enable": False},
        },
    }
    main.group_chat_context = SimpleNamespace(
        need_active_reply=AsyncMock(return_value=False),
        handle_message=AsyncMock(),
    )
    event = make_event(
        handlers_parsed_params={
            "astrbot.builtin_stars.builtin_commands.main_reset": {}
        },
    )

    async for _ in main.on_message(event):
        pass

    main.group_chat_context.need_active_reply.assert_awaited_once_with(event)
    main.group_chat_context.handle_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_llm_response_persists_final_complete_chain():
    """Persist the final runner response for an enabled group session."""
    main = Main.__new__(Main)
    main.context = MagicMock()
    main.context.get_config.return_value = {
        "provider_ltm_settings": {
            "group_message_history_enable": True,
            "group_message_history_max_cnt": 700,
        },
    }
    main.context.message_history_manager.insert_message_chain = AsyncMock()
    event = make_event()
    event.get_message_type.return_value = MessageType.GROUP_MESSAGE
    event.get_platform_name.return_value = "aiocqhttp"
    event.get_self_id.return_value = "bot-1"
    response = LLMResponse(
        role="assistant",
        result_chain=MessageChain([Plain("complete response")]),
    )

    await main.persist_llm_response(event, response)

    main.context.message_history_manager.insert_message_chain.assert_awaited_once_with(
        platform_id="aiocqhttp",
        user_id=event.unified_msg_origin,
        message_chain=response.result_chain,
        role="bot",
        sender_id="bot-1",
        sender_name="bot",
        max_messages=700,
    )


@pytest.mark.parametrize(
    ("card_data", "expected"),
    [
        (
            {
                "meta": {
                    "detail_1": {
                        "title": "WeChat AI models",
                        "desc": "AI learning\nwith examples",
                        "qqdocurl": "https://example.com/detail",
                    }
                }
            },
            " [Shared Card: Title: WeChat AI models; Description: AI learning "
            "with examples; URL: https://example.com/detail]",
        ),
        (
            {
                "data": json.dumps(
                    {
                        "meta": {
                            "news": {
                                "title": "Wrapped card",
                                "jumpUrl": "https://example.com/news",
                            }
                        }
                    }
                )
            },
            " [Shared Card: Title: Wrapped card; URL: https://example.com/news]",
        ),
        ({"app": "com.example.unknown"}, " [Shared Card]"),
    ],
)
def test_format_message_summarizes_json_card(card_data, expected):
    context = GroupChatContext(MagicMock(), MagicMock())
    event = MagicMock()
    event.message_obj = SimpleNamespace(sender=SimpleNamespace(nickname="Alice"))
    event.get_messages.return_value = [Json(data=card_data)]

    parts, _ = context._format_message(event)
    assert "".join(parts).endswith(expected)


def test_format_message_truncates_long_json_card_fields():
    context = GroupChatContext(MagicMock(), MagicMock())
    event = MagicMock()
    event.message_obj = SimpleNamespace(sender=SimpleNamespace(nickname="Alice"))
    event.get_messages.return_value = [
        Json(
            data={
                "meta": {"news": {"desc": "a" * 201}},
            }
        )
    ]

    parts, _ = context._format_message(event)
    assert f"Description: {'a' * 200}...]" in "".join(parts)


def group_message(*parts):
    event = make_event()
    event.get_message_type.return_value = MessageType.GROUP_MESSAGE
    event.message_obj.sender = SimpleNamespace(nickname="member")
    event.message_obj.message = list(parts)
    event.get_messages.return_value = event.message_obj.message
    return event


@pytest.fixture
def caption_gate():
    started, release = asyncio.Event(), asyncio.Event()

    async def describe(**kwargs):
        started.set()
        await release.wait()
        return LLMResponse(role="assistant", completion_text="caption A")

    provider = MagicMock(spec=Provider)
    provider.text_chat = AsyncMock(side_effect=describe)
    ctx = MagicMock()
    ctx.get_provider_by_id.return_value = provider
    ctx.get_config.return_value = {
        "provider_ltm_settings": {
            "group_message_max_cnt": 3,
            "image_caption": True,
            "image_caption_provider_id": "caption",
            "active_reply": {"method": "possibility_reply", "possibility_reply": 0},
        },
        "provider_settings": {"image_caption_prompt": "describe"},
    }
    image = group_message(Plain("photo A"), Image.fromURL("https://example.invalid/a"))
    return GroupChatContext(None, ctx), image, provider.text_chat, started, release


@pytest.mark.asyncio
@pytest.mark.parametrize("caption_ready", [True, False], ids=["ready", "pending"])
async def test_caption_belongs_to_first_request_after_image(
    caption_gate, caption_ready
):
    context, image, describe, started, release = caption_gate
    question = group_message(Plain("first question"))
    first, second = ProviderRequest(), ProviderRequest()
    entered = asyncio.Event()

    async def collect_first():
        entered.set()
        await context.on_req_llm(question, first)

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        image_task = tasks.create_task(context.handle_message(image))
        await started.wait()
        await context.handle_message(question)
        if caption_ready:
            release.set()
            await image_task
        tasks.create_task(collect_first())
        await entered.wait()
        await context.handle_message(group_message(Plain("later message")))
        next_question = group_message(Plain("second question"))
        await context.handle_message(next_question)
        await context.on_req_llm(next_question, second)
        release.set()

    first_text = "".join(part.text for part in first.extra_user_content_parts)
    second_text = "".join(part.text for part in second.extra_user_content_parts)
    assert "photo A [Image: caption A]" in first_text
    assert "first question" not in first_text and "later message" not in first_text
    assert "later message" in second_text and "photo A" not in second_text
    describe.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["error", "timeout", "cancel"])
async def test_unavailable_caption_keeps_placeholder(
    caption_gate, monkeypatch, outcome
):
    context, image, describe, started, release = caption_gate
    if outcome == "error":
        describe.side_effect = RuntimeError("caption unavailable")
    if outcome == "timeout":
        monkeypatch.setattr(
            "astrbot.builtin_stars.astrbot.group_chat_context._CAPTION_WAIT_SECONDS",
            0,
            raising=False,
        )
    request = ProviderRequest()
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        image_task = tasks.create_task(context.handle_message(image))
        if outcome == "error":
            await image_task
        else:
            await started.wait()
        question = group_message(Plain("question"))
        await context.handle_message(question)
        if outcome == "cancel":
            image_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await image_task
        await context.on_req_llm(question, request)
        release.set()

    assert "photo A [Image]" in "".join(
        p.text for p in request.extra_user_content_parts
    )
    next_question = group_message(Plain("next question"))
    await context.handle_message(next_question)
    next_request = ProviderRequest()
    await context.on_req_llm(next_question, next_request)
    assert not next_request.extra_user_content_parts
    describe.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", ["clear", "evict"])
async def test_late_caption_cannot_restore_retired_record(caption_gate, retire):
    context, image, _, started, release = caption_gate
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(context.handle_message(image))
        await started.wait()
        if retire == "clear":
            context.clear_session(image.unified_msg_origin)
        for number in range(3):
            await context.handle_message(group_message(Plain(f"new {number}")))
        release.set()

    question = group_message(Plain("question"))
    await context.handle_message(question)
    request = ProviderRequest()
    await context.on_req_llm(question, request)
    text = "".join(part.text for part in request.extra_user_content_parts)
    assert "new 1" in text and "new 2" in text
    assert "photo A" not in text


@pytest.mark.asyncio
async def test_multi_image_with_at_self_backfills_exact_slots(caption_gate):
    from astrbot.api.message_components import At

    context, _, describe, started, release = caption_gate
    captions = iter(["first", "second"])

    async def describe_multi(**kwargs):
        started.set()
        await release.wait()
        return LLMResponse(role="assistant", completion_text=next(captions))

    describe.side_effect = describe_multi
    release.set()

    msg = group_message(
        Image.fromURL("https://example.invalid/1"),
        At(qq="bot", name="Bot"),
        Image.fromURL("https://example.invalid/2"),
        At(qq="all", name="All"),
    )
    msg.get_self_id.return_value = "bot"
    await context.handle_message(msg)

    question = group_message(Plain("question"))
    await context.handle_message(question)
    request = ProviderRequest()
    await context.on_req_llm(question, request)

    text = "".join(part.text for part in request.extra_user_content_parts)
    assert "⚠️[DIRECTED AT YOU]" in text
    assert " [Image: first] [At: Bot] [Image: second] [At: All]" in text


@pytest.mark.asyncio
async def test_multiple_pending_images_share_single_wait_budget(
    caption_gate, monkeypatch
):
    context, _, describe, _, _ = caption_gate
    started_1, started_2 = asyncio.Event(), asyncio.Event()
    release_1, release_2 = asyncio.Event(), asyncio.Event()

    async def describe_two(**kwargs):
        url = kwargs["image_urls"][0]
        if url.endswith("/1"):
            started_1.set()
            await release_1.wait()
            return LLMResponse(role="assistant", completion_text="caption 1")
        started_2.set()
        await release_2.wait()
        return LLMResponse(role="assistant", completion_text="caption 2")

    describe.side_effect = describe_two
    monkeypatch.setattr(
        "astrbot.builtin_stars.astrbot.group_chat_context._CAPTION_WAIT_SECONDS",
        0.02,
        raising=False,
    )

    wait_calls = []
    orig_wait = asyncio.wait

    async def spy_wait(fs, *args, **kwargs):
        fs_list = list(fs)
        wait_calls.append((len(fs_list), kwargs.get("timeout")))
        return await orig_wait(fs_list, *args, **kwargs)

    monkeypatch.setattr(
        "astrbot.builtin_stars.astrbot.group_chat_context.asyncio.wait",
        spy_wait,
    )

    img1 = group_message(Plain("p1"), Image.fromURL("https://example.invalid/1"))
    img2 = group_message(Plain("p2"), Image.fromURL("https://example.invalid/2"))
    question = group_message(Plain("question"))
    request = ProviderRequest()

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(context.handle_message(img1))
        tasks.create_task(context.handle_message(img2))
        await started_1.wait()
        await started_2.wait()
        await context.handle_message(question)
        release_1.set()
        await context.on_req_llm(question, request)
        release_2.set()

    assert wait_calls == [(2, 0.02)]
    text = "".join(part.text for part in request.extra_user_content_parts)
    assert "p1 [Image: caption 1]" in text
    assert "p2 [Image]" in text
    assert "caption 2" not in text
    assert not context._pending_captions


@pytest.mark.asyncio
async def test_clear_session_during_pending_wait_skips_injection(
    caption_gate, monkeypatch
):
    context, image, _, started, release = caption_gate
    wait_entered = asyncio.Event()
    orig_wait = asyncio.wait

    async def spy_wait(fs, *args, **kwargs):
        wait_entered.set()
        return await orig_wait(fs, *args, **kwargs)

    monkeypatch.setattr(
        "astrbot.builtin_stars.astrbot.group_chat_context.asyncio.wait",
        spy_wait,
    )

    question = group_message(Plain("question"))
    request = ProviderRequest()

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(context.handle_message(image))
        await started.wait()
        await context.handle_message(question)
        req_task = tasks.create_task(context.on_req_llm(question, request))
        await wait_entered.wait()
        context.clear_session(image.unified_msg_origin)
        release.set()
        await req_task

    assert request.extra_user_content_parts == []
    assert not context._pending_captions


@pytest.mark.asyncio
async def test_cancelling_request_wait_does_not_abort_image_caption(
    caption_gate, monkeypatch
):
    context, image, describe, started, release = caption_gate
    wait_entered = asyncio.Event()
    orig_wait = asyncio.wait

    async def spy_wait(fs, *args, **kwargs):
        wait_entered.set()
        return await orig_wait(fs, *args, **kwargs)

    monkeypatch.setattr(
        "astrbot.builtin_stars.astrbot.group_chat_context.asyncio.wait",
        spy_wait,
    )

    question = group_message(Plain("question"))
    request = ProviderRequest()

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        image_task = tasks.create_task(context.handle_message(image))
        await started.wait()
        await context.handle_message(question)
        req_task = tasks.create_task(context.on_req_llm(question, request))
        await wait_entered.wait()
        req_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await req_task
        assert not image_task.done()
        release.set()
        await image_task

    describe.assert_awaited_once()
    assert not context._pending_captions
