import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.api.message_components import At, Image, Json, Plain
from astrbot.api.provider import LLMResponse, Provider, ProviderRequest
from astrbot.builtin_stars.astrbot import group_chat_context as gcc_module
from astrbot.builtin_stars.astrbot.group_chat_context import GroupChatContext
from astrbot.builtin_stars.astrbot.main import Main
from astrbot.core.config.default import DEFAULT_CONFIG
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
@pytest.mark.parametrize(
    ("group_prompt", "expected_caption"),
    [
        ("  \n", "A blue star on a white background"),
        (True, "A blue star on a white background"),
        ("brief\ncaption", "A blue star"),
    ],
)
async def test_group_image_caption_prompt(
    group_prompt: str | bool, expected_caption: str
) -> None:
    settings = {
        **DEFAULT_CONFIG["provider_ltm_settings"],
        "group_icl_enable": True,
        "image_caption": True,
        "image_caption_provider_id": "vision",
        "image_caption_prompt": group_prompt,
    }

    async def caption_image(prompt: str, **kwargs: object) -> LLMResponse:
        captions = {
            "detailed": "A blue star on a white background",
            "brief\ncaption": "A blue star",
        }
        return LLMResponse(role="assistant", completion_text=captions[prompt])

    provider = MagicMock(spec=Provider, text_chat=caption_image)
    config = {
        "provider_ltm_settings": settings,
        "provider_settings": {"image_caption_prompt": "detailed"},
    }
    context = SimpleNamespace(
        get_provider_by_id=lambda provider_id: provider,
        get_config=lambda *, umo: config,
    )
    event = make_event()
    event.get_message_type.return_value = MessageType.GROUP_MESSAGE
    event.message_obj.sender = SimpleNamespace(nickname="Alice")
    event.get_messages.return_value = [Image.fromURL("https://example.com/image.png")]
    group_chat = GroupChatContext(MagicMock(), context)

    await group_chat.handle_message(event)

    (record,) = group_chat.raw_records[event.unified_msg_origin]
    assert f"[Image: {expected_caption}]" in record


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


def _make_group_event(
    *parts,
    sender: str = "member",
    umo: str = "aiocqhttp:GroupMessage:user_123_group_456",
):
    event = make_event(umo)
    event.get_platform_id.return_value = umo.partition(":")[0]
    event.get_message_type.return_value = MessageType.GROUP_MESSAGE
    event.get_self_id.return_value = "bot"
    event.message_obj.sender = SimpleNamespace(nickname=sender)
    event.message_obj.message = list(parts)
    event.get_messages.return_value = event.message_obj.message
    return event


def _make_caption_context(max_cnt: int = 20):
    gates: dict[str, asyncio.Future[str]] = {}
    started: asyncio.Queue[str] = asyncio.Queue()

    async def describe(url: str, *_args, **_kwargs) -> str:
        gates[url] = asyncio.get_running_loop().create_future()
        started.put_nowait(url)
        return await gates[url]

    cfg = {
        "provider_ltm_settings": {
            "group_icl_enable": True,
            "group_message_max_cnt": max_cnt,
            "image_caption": True,
            "image_caption_provider_id": "caption",
            "active_reply": {
                "enable": False,
                "method": "possibility_reply",
                "possibility_reply": 0,
            },
        },
        "provider_settings": {"image_caption_prompt": "describe"},
    }
    ctx = SimpleNamespace(get_config=lambda **_kw: cfg)
    group_context = GroupChatContext(None, ctx)
    group_context.get_image_caption = describe
    return group_context, ctx, gates, started


async def _consume_history(group_context: GroupChatContext, event) -> str:
    req = ProviderRequest()
    await group_context.on_req_llm(event, req)
    return "".join(part.text for part in req.extra_user_content_parts)


async def _start_image(
    gcc: GroupChatContext,
    started: asyncio.Queue[str],
    text: str,
    url: str,
    *,
    sender: str = "Alice",
    umo: str = "aiocqhttp:GroupMessage:user_123_group_456",
) -> asyncio.Task:
    task = asyncio.create_task(
        gcc.handle_message(
            _make_group_event(Plain(text), Image.fromURL(url), sender=sender, umo=umo)
        )
    )
    assert await asyncio.wait_for(started.get(), timeout=3) == url
    return task


async def _ask(
    gcc: GroupChatContext,
    text: str,
    *,
    sender: str = "Bob",
    umo: str = "aiocqhttp:GroupMessage:user_123_group_456",
) -> str:
    event = _make_group_event(Plain(text), sender=sender, umo=umo)
    await gcc.handle_message(event)
    return await _consume_history(gcc, event)


@pytest.mark.asyncio
async def test_caption_ordering_boundaries_and_timestamp_preservation():
    """Earlier images keep their arrival position, sender/timestamp, and request
    boundary even when captions finish out of order or concurrently with Q2.
    """
    gcc, _, gates, started = _make_caption_context()

    # Record A, B, then Q1, then C; complete C, B, A in reverse order while Q1 waits.
    task_a = await _start_image(
        gcc, started, "first", "https://example.invalid/a", sender="Alice"
    )
    task_b = await _start_image(
        gcc, started, "second", "https://example.invalid/b", sender="Carol"
    )
    q1 = _make_group_event(Plain("q1"), sender="Bob")
    await gcc.handle_message(q1)
    task_c = await _start_image(
        gcc, started, "later", "https://example.invalid/c", sender="Dave"
    )

    wait_q1 = asyncio.create_task(_consume_history(gcc, q1))
    await asyncio.sleep(0)

    # Complete in reverse order: C -> B -> A.
    for key, caption, task in [
        ("https://example.invalid/c", "caption-C", task_c),
        ("https://example.invalid/b", "caption-B", task_b),
        ("https://example.invalid/a", "caption-A", task_a),
    ]:
        gates[key].set_result(caption)
        await task

    out1 = await asyncio.wait_for(wait_q1, timeout=3)
    stamp_a = re.search(r"\[Alice/\d\d:\d\d:\d\d\]:  first \[Image: caption-A\]", out1)
    assert stamp_a is not None
    assert out1.index("first [Image: caption-A]") < out1.index(
        "second [Image: caption-B]"
    )
    assert "q1" not in out1 and "caption-C" not in out1

    # Next request gets only C; a third request receives nothing (no re-consumption).
    out2 = await _ask(gcc, "q2", sender="Eve")
    assert "later [Image: caption-C]" in out2
    assert "caption-A" not in out2 and "caption-B" not in out2

    assert await _ask(gcc, "q3", sender="Frank") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["before_wait", "during_wait"])
async def test_partial_image_caption_backfill_in_one_message(monkeypatch, stage):
    """If image A finishes before or during waiting while image B times out in
    the same message, the current request keeps A's caption and B's placeholder
    at their original slots without duplicating the message on the next turn.
    """
    monkeypatch.setattr(gcc_module, "_CAPTION_WAIT_SECONDS", 0.06)
    gcc, _, gates, started = _make_caption_context()
    url_a = "https://example.invalid/a"
    url_b = "https://example.invalid/b"

    source = _make_group_event(
        Plain("both-images"),
        Image.fromURL(url_a),
        At(qq="bot", name="Bot"),
        Image.fromURL(url_b),
        sender="Alice",
    )
    producer = asyncio.create_task(gcc.handle_message(source))
    assert await asyncio.wait_for(started.get(), timeout=3) == url_a

    if stage == "before_wait":
        gates[url_a].set_result("caption A")
        assert await asyncio.wait_for(started.get(), timeout=3) == url_b

    q1 = _make_group_event(Plain("compare"), sender="Bob")
    await gcc.handle_message(q1)

    if stage == "before_wait":
        out1 = await asyncio.wait_for(_consume_history(gcc, q1), timeout=3)
    else:
        consumer = asyncio.create_task(_consume_history(gcc, q1))
        await asyncio.sleep(0)
        gates[url_a].set_result("caption A")
        assert await asyncio.wait_for(started.get(), timeout=3) == url_b
        out1 = await asyncio.wait_for(consumer, timeout=3)

    assert not producer.done()
    assert "⚠️[DIRECTED AT YOU]" in out1
    assert out1.count("both-images") == 1
    assert "both-images [Image: caption A] [At: Bot] [Image]" in out1
    assert "caption B" not in out1

    gates[url_b].set_result("caption B")
    await asyncio.wait_for(producer, timeout=3)

    assert await _ask(gcc, "next", sender="Carol") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", ["error", "provider_timeout", "wait_timeout", "cancel"]
)
async def test_unavailable_caption_keeps_placeholder(monkeypatch, outcome):
    """Provider errors, provider timeouts, wait timeouts, and producer
    cancellations all preserve the [Image] placeholder without leaking later.
    """
    monkeypatch.setattr(gcc_module, "_CAPTION_WAIT_SECONDS", 0.03)
    gcc, _, gates, started = _make_caption_context()
    url_a = "https://example.invalid/a"

    producer = await _start_image(gcc, started, "photo A", url_a, sender="Alice")

    if outcome == "error":
        gates[url_a].set_exception(RuntimeError("caption unavailable"))
        await producer
    elif outcome == "provider_timeout":
        gates[url_a].set_exception(TimeoutError("provider HTTP timeout"))
        await producer
    elif outcome == "cancel":
        producer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await producer

    out1 = await asyncio.wait_for(_ask(gcc, "q1", sender="Bob"), timeout=3)
    assert "photo A [Image]" in out1

    if outcome == "wait_timeout":
        assert not producer.done()
        gates[url_a].set_result("late caption")
        await asyncio.wait_for(producer, timeout=3)

    assert await _ask(gcc, "q2", sender="Carol") == ""


@pytest.mark.asyncio
async def test_multiple_pending_images_share_single_wait_budget(monkeypatch):
    """Four pending image messages share a single request wait budget, keep
    completed captions, and subsequent requests do not wait again.
    """
    monkeypatch.setattr(gcc_module, "_CAPTION_WAIT_SECONDS", 0.06)
    gcc, _, gates, started = _make_caption_context()
    urls = [f"https://example.invalid/{i}" for i in range(4)]

    tasks = [
        asyncio.create_task(
            gcc.handle_message(
                _make_group_event(Plain(f"msg-{i}"), Image.fromURL(url), sender="Alice")
            )
        )
        for i, url in enumerate(urls)
    ]
    for _ in urls:
        await asyncio.wait_for(started.get(), timeout=3)

    q1 = _make_group_event(Plain("q1"), sender="Bob")
    await gcc.handle_message(q1)
    consumer = asyncio.create_task(_consume_history(gcc, q1))
    await asyncio.sleep(0)
    gates[urls[0]].set_result("caption 0")
    await asyncio.wait_for(tasks[0], timeout=3)

    loop = asyncio.get_running_loop()
    t0 = loop.time()
    out1 = await asyncio.wait_for(consumer, timeout=3)
    elapsed1 = loop.time() - t0
    assert elapsed1 < 0.25
    assert "msg-0 [Image: caption 0]" in out1
    assert out1.count("[Image]") == 3

    t1 = loop.time()
    out2 = await _ask(gcc, "q2", sender="Carol")
    assert loop.time() - t1 < 0.05
    assert out2 == ""

    for url in urls[1:]:
        gates[url].set_result("late")
    await asyncio.gather(*tasks[1:])


@pytest.mark.asyncio
async def test_waiting_request_cancellation_restores_history_and_propagates_error():
    """Cancelling while waiting propagates CancelledError through
    Main.decorate_llm_req, leaves the producer running, and restores the
    undelivered history in arrival order for the next request.
    """
    gcc, ctx, gates, started = _make_caption_context()
    main = Main.__new__(Main)
    main.group_chat_context = gcc
    main.context = ctx

    url_a = "https://example.invalid/a"
    producer = await _start_image(gcc, started, "before-cancel", url_a, sender="Alice")

    q1 = _make_group_event(Plain("cancelled-question"), sender="Bob")
    await gcc.handle_message(q1)
    req1 = ProviderRequest()
    waiting = asyncio.create_task(main.decorate_llm_req(q1, req1))
    await asyncio.sleep(0)
    assert not waiting.done()

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert req1.extra_user_content_parts == []
    assert not producer.done()

    gates[url_a].set_result("caption-A")
    await asyncio.wait_for(producer, timeout=3)

    out2 = await _ask(gcc, "q2", sender="Carol")
    assert "before-cancel [Image: caption-A]" in out2
    assert "cancelled-question" in out2
    assert out2.index("before-cancel [Image: caption-A]") < out2.index(
        "cancelled-question"
    )

    assert await _ask(gcc, "q3", sender="Dave") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "q1_cancel_then_q2_commit",
        "q2_commit_then_q1_cancel",
        "both_cancel_q1_first",
        "both_cancel_q2_first",
        "q2_commit_then_q1_complete",
    ],
)
async def test_concurrent_cancel_and_commit_orders_remain_consistent(scenario):
    """Order-symmetric waiting-phase rollback keeps undelivered records
    consistent across cancel/commit interleavings without duplicating them.
    """
    gcc, _, gates, started = _make_caption_context()
    url_a = "https://example.invalid/a"
    url_c = "https://example.invalid/c"

    task_a = await _start_image(gcc, started, "msg-A", url_a, sender="Alice")
    q1 = _make_group_event(Plain("Q1"), sender="Bob")
    await gcc.handle_message(q1)
    wait_q1 = asyncio.create_task(_consume_history(gcc, q1))
    await asyncio.sleep(0)

    task_c = await _start_image(gcc, started, "msg-C", url_c, sender="Carol")
    q2 = _make_group_event(Plain("Q2"), sender="Dave")
    await gcc.handle_message(q2)
    wait_q2 = asyncio.create_task(_consume_history(gcc, q2))
    await asyncio.sleep(0)

    if scenario in {"q1_cancel_then_q2_commit", "q2_commit_then_q1_cancel"}:
        if scenario == "q1_cancel_then_q2_commit":
            wait_q1.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wait_q1
            gates[url_c].set_result("caption-C")
            await task_c
            out2 = await wait_q2
        else:
            gates[url_c].set_result("caption-C")
            await task_c
            out2 = await wait_q2
            wait_q1.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wait_q1
        assert "msg-C [Image: caption-C]" in out2
        assert "msg-A" not in out2 and "Q1" not in out2
        gates[url_a].set_result("caption-A")
        await task_a
        out3 = await _ask(gcc, "Q3", sender="Eve")
        assert out3.index("msg-A [Image: caption-A]") < out3.index("Q1")
        assert "caption-C" not in out3
    elif scenario in {"both_cancel_q1_first", "both_cancel_q2_first"}:
        first, second = (
            (wait_q1, wait_q2)
            if scenario == "both_cancel_q1_first"
            else (wait_q2, wait_q1)
        )
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        gates[url_a].set_result("caption-A")
        gates[url_c].set_result("caption-C")
        await asyncio.gather(task_a, task_c)
        out3 = await _ask(gcc, "Q3", sender="Eve")
        assert (
            out3.index("msg-A [Image: caption-A]")
            < out3.index("Q1")
            < out3.index("msg-C [Image: caption-C]")
            < out3.index("Q2")
        )
    else:
        gates[url_c].set_result("caption-C")
        await task_c
        out2 = await wait_q2
        gates[url_a].set_result("caption-A")
        await task_a
        out1 = await wait_q1
        assert "msg-C [Image: caption-C]" in out2
        assert "msg-A" not in out2 and "Q1" not in out2
        assert "msg-A [Image: caption-A]" in out1
        assert "caption-C" not in out1 and "Q1" not in out1
        assert await _ask(gcc, "Q3", sender="Eve") == ""

    assert await _ask(gcc, "Q4", sender="Frank") == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "clear_in_flight",
        "clear_during_wait",
        "clear_before_cancel",
        "clear_platform",
        "evict_in_flight",
        "evict_on_cancel_rollback",
    ],
)
async def test_retired_or_evicted_records_cannot_return(mode):
    """Session clearing, platform cleanup, and buffer eviction must prevent
    retired records from reappearing after late captions or cancelled waits.
    """
    max_cnt = 2 if mode.startswith("evict_") else 20
    gcc, _, gates, started = _make_caption_context(max_cnt=max_cnt)
    umo = "aiocqhttp:GroupMessage:user_123_group_456"
    url_old = "https://example.invalid/old"

    producer = await _start_image(
        gcc, started, "old-msg", url_old, sender="Alice", umo=umo
    )

    if mode in {"clear_in_flight", "clear_platform"}:
        if mode == "clear_in_flight":
            gcc.clear_session(umo)
        else:
            gcc.clear_platform("aiocqhttp")
        await gcc.handle_message(_make_group_event(Plain("new-msg"), umo=umo))
        gates[url_old].set_result("old-caption")
        await producer
    elif mode == "clear_during_wait":
        q1 = _make_group_event(Plain("q1"), sender="Bob", umo=umo)
        await gcc.handle_message(q1)
        waiter = asyncio.create_task(_consume_history(gcc, q1))
        await asyncio.sleep(0)
        gcc.clear_session(umo)
        gates[url_old].set_result("old-caption")
        await producer
        assert await waiter == ""
        await gcc.handle_message(_make_group_event(Plain("new-msg"), umo=umo))
    elif mode == "evict_in_flight":
        await gcc.handle_message(_make_group_event(Plain("filler"), umo=umo))
        await gcc.handle_message(_make_group_event(Plain("new-msg"), umo=umo))
        gates[url_old].set_result("old-caption")
        await producer
    else:
        q1 = _make_group_event(Plain("q1"), sender="Bob", umo=umo)
        await gcc.handle_message(q1)
        waiter = asyncio.create_task(_consume_history(gcc, q1))
        await asyncio.sleep(0)
        if mode == "clear_before_cancel":
            gcc.clear_session(umo)
        await gcc.handle_message(_make_group_event(Plain("new-msg"), umo=umo))
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        gates[url_old].set_result("old-caption")
        await producer

    out = await _ask(gcc, "final", sender="Eve", umo=umo)
    assert "new-msg" in out
    assert "old-msg" not in out and "old-caption" not in out
