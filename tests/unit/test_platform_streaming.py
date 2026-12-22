"""Focused regression tests for unified platform streaming helpers."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from astrbot.core.message.components import Image, Plain, Reply
from astrbot.core.message.message_event_result import (
    MessageChain,
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.kook.kook_event import KookEvent
from astrbot.core.platform.sources.line.line_event import LineMessageEvent
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_event import (
    WecomAIBotMessageEvent,
)
from astrbot.core.platform.streaming import collect_stream, iter_stream_messages


def _make_base_event() -> AstrMessageEvent:
    abm = AstrBotMessage()
    abm.type = MessageType.FRIEND_MESSAGE
    abm.self_id = "bot"
    abm.session_id = "u1"
    abm.message_id = "m1"
    abm.sender = MessageMember("u1", "User")
    abm.message = [Plain("hi")]
    abm.message_str = "hi"
    meta = PlatformMetadata(
        name="test", description="test", id="t1", support_streaming_message=False
    )
    return AstrMessageEvent("hi", abm, meta, "u1")


@pytest.mark.asyncio
async def test_reused_mutable_chain_metadata_and_adjacent_plain_only() -> None:
    """Reused deltas snapshot components and metadata without cross-media merge."""

    async def mutated_meta_stream():
        shared = MessageChain(chain=[Plain("a")], use_markdown_=False, use_t2i_=True)
        yield shared
        shared.chain[0].text = "bc"
        yield shared
        shared.chain = []
        shared.type = "break"
        shared.use_markdown_ = True
        shared.use_t2i_ = False
        yield shared

    for out in (
        [
            m
            async for m in iter_stream_messages(
                mutated_meta_stream(), split_sentences=True
            )
        ],
        [
            m
            async for m in iter_stream_messages(
                mutated_meta_stream(), split_sentences=False
            )
        ],
        [await collect_stream(mutated_meta_stream())],
    ):
        assert len(out) == 1 and out[0] is not None
        assert out[0].get_plain_text() == "abc"
        assert out[0].type is None
        assert out[0].use_markdown_ is False
        assert out[0].use_t2i_ is True

    async def mixed_stream():
        yield MessageChain([Plain("think")], type="reasoning")
        yield MessageChain([Plain("before "), Plain("img")])
        yield MessageChain([Image.fromURL("https://example.com/a.png")])
        yield MessageChain(type="break")
        yield MessageChain([Reply(id="orphan")])
        yield MessageChain(type="break")
        yield MessageChain([Plain("after")])

    segments = [
        m async for m in iter_stream_messages(mixed_stream(), split_sentences=False)
    ]
    assert len(segments) == 3
    assert segments[0].type == "reasoning" and segments[0].get_plain_text() == "think"
    assert [type(c) for c in segments[1].chain] == [Plain, Image]
    assert segments[1].chain[0].text == "before img"
    assert segments[2].get_plain_text() == "after"


@pytest.mark.asyncio
async def test_sentence_fallback_preserves_order_breaks_and_replies() -> None:
    """Sentence fallback preserves punctuation, media order, and segment-scoped replies."""

    async def stream():
        yield MessageChain([Plain("…Hi")])
        yield MessageChain([Plain("。")])
        yield MessageChain([Plain("！Next！")])
        yield MessageChain(
            [Plain("before"), Image.fromURL("https://example.com/1.png"), Plain("mid")]
        )
        yield MessageChain([Reply(id="stale"), Plain("")])
        yield MessageChain(type="break")
        yield MessageChain([Reply(id="r1"), Plain("")])
        yield MessageChain([Plain("attached")])
        yield MessageChain([Plain("  tail  ")])

    out = [m async for m in iter_stream_messages(stream(), split_sentences=True)]
    assert len(out) == 6
    assert out[0].chain[0].text == "…Hi。"
    assert out[1].chain[0].text == "！Next！"
    assert out[2].chain[0].text == "before"
    assert isinstance(out[3].chain[0], Image)
    assert out[4].chain[0].text == "mid"
    assert [type(c) for c in out[5].chain] == [Reply, Plain]
    assert out[5].chain[0].id == "r1"
    assert out[5].chain[1].text == "attached  tail  "


@pytest.mark.asyncio
async def test_empty_stream_task_cancellation_and_traced_stream_aclose() -> None:
    """Empty streams skip send; task cancellation and RespondStage errors close source."""
    event = _make_base_event()
    sent: list[MessageChain] = []
    orig_send = event.send

    async def spy_send(msg: MessageChain) -> None:
        sent.append(msg)
        await orig_send(msg)

    event.send = spy_send  # type: ignore[method-assign]

    async def empty_stream():
        yield MessageChain([Plain("   \n")])
        yield MessageChain(type="break")
        yield MessageChain([])

    with patch(
        "astrbot.core.platform.astr_message_event.Metric.upload",
        new_callable=AsyncMock,
    ) as mock_metric:
        await event.send_streaming(empty_stream(), use_fallback=True)
        await event.send_streaming(empty_stream(), use_fallback=False)

    assert sent == []
    assert event._has_send_oper is False
    mock_metric.assert_not_called()

    # Real task cancellation during stream wait must not flush tail and must close source.
    ready = asyncio.Event()
    cancel_closed = False

    async def slow_stream():
        nonlocal cancel_closed
        try:
            yield MessageChain([Plain("unfinished")])
            ready.set()
            await asyncio.Future()
        finally:
            cancel_closed = True

    task = asyncio.create_task(event.send_streaming(slow_stream(), use_fallback=True))
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sent == []
    assert cancel_closed is True

    # RespondStage traced_stream must also close the underlying source on send failure.
    stage = RespondStage()
    stage.config, stage.platform_settings = {"provider_settings": {}}, {}
    stage.enable_seg, stage.only_llm_result = False, False
    stage_closed = False

    async def failing_source():
        nonlocal stage_closed
        try:
            yield MessageChain([Plain("第一句。")])
            yield MessageChain([Plain("第二句。")])
        finally:
            stage_closed = True

    event.send = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    event.set_result(
        MessageEventResult()
        .set_result_content_type(ResultContentType.STREAMING_RESULT)
        .set_async_stream(failing_source())
    )
    with pytest.raises(RuntimeError, match="boom"):
        await stage.process(event)
    assert stage_closed is True


@pytest.mark.asyncio
async def test_send_streaming_paces_between_messages_and_accounts_once_per_send() -> (
    None
):
    """Pacing sleeps only between sends (subtracting elapsed time) with no extra tick."""
    event = _make_base_event()
    event._fallback_interval = 1.5
    sent_texts: list[str] = []
    now = 10.0
    orig_send = event.send

    async def spy_send(msg: MessageChain) -> None:
        nonlocal now
        sent_texts.append(msg.get_plain_text())
        now += 0.25
        await orig_send(msg)

    event.send = spy_send  # type: ignore[method-assign]

    async def stream():
        nonlocal now
        yield MessageChain([Plain("第一句。")])
        now += 0.5
        yield MessageChain([Plain("第二句。")])

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        nonlocal now
        sleeps.append(delay)
        now += delay

    fake_loop = MagicMock()
    fake_loop.time.side_effect = lambda: now

    with patch(
        "astrbot.core.platform.astr_message_event.Metric.upload",
        new_callable=AsyncMock,
    ) as mock_metric:
        with (
            patch(
                "astrbot.core.platform.astr_message_event.asyncio.get_running_loop",
                return_value=fake_loop,
            ),
            patch("astrbot.core.platform.astr_message_event.asyncio.sleep", fake_sleep),
        ):
            await event.send_streaming(stream(), use_fallback=True)
        await asyncio.sleep(0)

    assert sent_texts == ["第一句。", "第二句。"]
    assert sleeps == [pytest.approx(1.0)]
    assert event._has_send_oper is True
    assert mock_metric.call_count == 2


@pytest.mark.asyncio
async def test_kook_inherits_default_streaming_delivery() -> None:
    """KOOK previously inherited a no-op send_streaming and silently dropped output."""
    abm = AstrBotMessage()
    abm.type = MessageType.GROUP_MESSAGE
    abm.self_id = "bot"
    abm.session_id = "ch1"
    abm.group_id = "ch1"
    abm.message_id = "m1"
    abm.sender = MessageMember("u1", "User")
    abm.message = [Plain("hi")]
    abm.message_str = "hi"
    meta = PlatformMetadata(
        name="kook", description="KOOK", id="k1", support_streaming_message=False
    )
    event = KookEvent("hi", abm, meta, "ch1", MagicMock())
    event.send = AsyncMock()

    async def stream():
        yield MessageChain([Plain("你好。")])
        yield MessageChain([Plain("世界")])

    with patch("astrbot.core.platform.astr_message_event.asyncio.sleep", AsyncMock()):
        await event.send_streaming(stream(), use_fallback=True)

    assert [c.args[0].get_plain_text() for c in event.send.await_args_list] == [
        "你好。",
        "世界",
    ]


@pytest.mark.asyncio
async def test_line_batches_more_than_five_objects_and_handles_push_failure() -> None:
    """LINE sends >5 objects in batches of 5 and skips send accounting when all fail."""
    abm = AstrBotMessage()
    abm.type = MessageType.FRIEND_MESSAGE
    abm.self_id = "bot"
    abm.session_id = "u1"
    abm.message_id = "m1"
    abm.sender = MessageMember("u1", "User")
    abm.message = [Plain("hi")]
    abm.message_str = "hi"
    abm.raw_message = {"replyToken": "tok-1"}
    line_api = MagicMock()
    line_api.reply_message = AsyncMock(return_value=True)
    line_api.push_message = AsyncMock(return_value=True)
    line_event = LineMessageEvent(
        "hi",
        abm,
        PlatformMetadata(
            name="line", description="LINE", id="l1", support_streaming_message=False
        ),
        "u1",
        line_api,
    )

    async def seven_object_stream():
        for i in range(3):
            yield MessageChain([Plain(f"t{i}")])
            yield MessageChain([Image.fromURL(f"https://example.com/{i}.png")])
        yield MessageChain([Plain("t3")])

    with patch(
        "astrbot.core.platform.astr_message_event.Metric.upload",
        new_callable=AsyncMock,
    ):
        await line_event.send_streaming(seven_object_stream(), use_fallback=False)

    line_api.reply_message.assert_awaited_once()
    assert len(line_api.reply_message.await_args.args[1]) == 5
    line_api.push_message.assert_awaited_once()
    assert len(line_api.push_message.await_args.args[1]) == 2
    assert line_event._has_send_oper is True

    # Failed reply+push must not mark the event as sent.
    abm_fail = AstrBotMessage()
    abm_fail.type = MessageType.FRIEND_MESSAGE
    abm_fail.self_id = "bot"
    abm_fail.session_id = "u1"
    abm_fail.message_id = "m2"
    abm_fail.sender = MessageMember("u1", "User")
    abm_fail.raw_message = {"replyToken": "tok-2"}
    fail_api = MagicMock()
    fail_api.reply_message = AsyncMock(return_value=False)
    fail_api.push_message = AsyncMock(return_value=False)
    fail_event = LineMessageEvent(
        "hi",
        abm_fail,
        PlatformMetadata(
            name="line", description="LINE", id="l1", support_streaming_message=False
        ),
        "u1",
        fail_api,
    )
    await fail_event.send(MessageChain([Plain("hi")]))
    assert fail_event._has_send_oper is False


@pytest.mark.asyncio
async def test_wecom_button_empty_stream_still_updates_card() -> None:
    """WeCom AI button interactions must send an empty chain to trigger Done card."""
    wecom_abm = AstrBotMessage()
    wecom_abm.type = MessageType.FRIEND_MESSAGE
    wecom_abm.self_id = "bot"
    wecom_abm.session_id = "s1"
    wecom_abm.message_id = "m1"
    wecom_abm.sender = MessageMember("u1", "User")
    wecom_abm.message = [Plain("hi")]
    wecom_abm.message_str = "hi"
    wecom_abm.raw_message = {"stream_id": "s1"}
    queue_mgr = MagicMock()
    queue_mgr.get_pending_response.return_value = {
        "callback_params": {"button_interaction": "true"}
    }
    queue_mgr.get_or_create_back_queue.return_value = asyncio.Queue()
    wecom_event = WecomAIBotMessageEvent(
        "hi",
        wecom_abm,
        PlatformMetadata(name="wecom_ai_bot", description="WeCom AI", id="w1"),
        "s1",
        None,
        queue_mgr,
    )
    wecom_event.send = AsyncMock()

    async def empty_stream():
        if False:
            yield MessageChain([])

    await wecom_event.send_streaming(empty_stream())
    wecom_event.send.assert_awaited_once()
    assert wecom_event.send.await_args.args[0].chain == []
