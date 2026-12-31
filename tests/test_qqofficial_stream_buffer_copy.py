"""Regression tests for QQ Official streaming buffer leading-character loss.

Production logs showed group streaming dropping the first delta:
  delta#1 head='不' buf='不'
  delta#2 head='稀' buf='稀'   # wrong, expected '不稀'

Root cause: send_buffer held a reference to the yielded MessageChain; upstream
reused/mutated that object. Fix: _append_stream_delta copies Plain text.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qqbot import (
    C2CMessage,
    GroupMessage,
)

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


def _extract_send_text(kwargs: dict) -> str:
    text = kwargs.get("content")
    if text:
        return str(text)
    md = kwargs.get("markdown")
    if isinstance(md, dict):
        return str(md.get("content") or "")
    if md is not None:
        return str(getattr(md, "content", None) or "")
    return ""


def _make_group_event() -> QQOfficialMessageEvent:
    raw = GroupMessage(
        {
            "op": 0,
            "t": "GROUP_MESSAGE_CREATE",
            "id": "event-1",
            "d": {
                "id": "msg-1",
                "author": {"member_openid": "member-1"},
                "group_openid": "group-1",
                "content": "ping",
                "timestamp": "0",
            },
        }
    )
    abm = AstrBotMessage()
    abm.message_id = "msg-1"
    abm.session_id = "group-1"
    abm.group_id = "group-1"
    abm.self_id = "bot-1"
    abm.sender = MessageMember(user_id="member-1", nickname="u")
    abm.type = MessageType.GROUP_MESSAGE
    abm.message_str = "ping"
    abm.message = []
    abm.raw_message = raw
    meta = PlatformMetadata(name="qq_official", description="t", id="qq_official")
    bot = SimpleNamespace(messages=SimpleNamespace(send_group=AsyncMock()))
    return QQOfficialMessageEvent(
        message_str="ping",
        message_obj=abm,
        platform_meta=meta,
        session_id="group-1",
        bot=bot,  # type: ignore[arg-type]
    )


def _make_c2c_event() -> QQOfficialMessageEvent:
    raw = C2CMessage(
        {
            "op": 0,
            "t": "C2C_MESSAGE_CREATE",
            "id": "event-1",
            "d": {
                "id": "msg-1",
                "author": {"user_openid": "user-1"},
                "content": "ping",
                "timestamp": datetime.now(UTC).isoformat(),
            },
        }
    )
    abm = AstrBotMessage()
    abm.message_id = "msg-1"
    abm.session_id = "user-1"
    abm.self_id = "bot-1"
    abm.sender = MessageMember(user_id="user-1", nickname="u")
    abm.type = MessageType.FRIEND_MESSAGE
    abm.message_str = "ping"
    abm.message = []
    abm.raw_message = raw
    meta = PlatformMetadata(name="qq_official", description="t", id="qq_official")
    bot = SimpleNamespace(messages=SimpleNamespace())
    return QQOfficialMessageEvent(
        message_str="ping",
        message_obj=abm,
        platform_meta=meta,
        session_id="user-1",
        bot=bot,  # type: ignore[arg-type]
    )


def test_append_stream_delta_copies_plain_and_survives_source_mutation() -> None:
    """Unit-level: owned buffer must not track later mutations of the delta."""
    event = _make_group_event()
    shared = MessageChain(chain=[Plain("不")])

    event._append_stream_delta(shared)
    shared.chain[0].text = "稀"  # mutate after append
    event._append_stream_delta(shared)
    shared.chain[0].text = "罕"
    event._append_stream_delta(shared)

    texts = [c.text for c in event.send_buffer.chain if isinstance(c, Plain)]
    assert texts == ["不", "稀", "罕"]
    assert "".join(texts) == "不稀罕"


@pytest.mark.asyncio
async def test_group_stream_keeps_first_character_when_delta_reused() -> None:
    """End-to-end group send_streaming with reused/mutated MessageChain."""
    event = _make_group_event()
    captured: list[str] = []

    async def capture(**kwargs):
        captured.append(_extract_send_text(kwargs))
        return {"id": "out-1"}

    event.bot.messages.send_group = AsyncMock(side_effect=capture)

    shared = MessageChain(chain=[Plain("不")])

    async def gen():
        shared.chain[0].text = "不"
        yield shared
        shared.chain[0].text = "\n\n稀"
        yield shared
        shared.chain[0].text = "罕？"
        yield shared

    await event.send_streaming(gen())

    assert len(captured) == 1
    assert captured[0] == "不\n\n稀罕？"


@pytest.mark.asyncio
async def test_c2c_stream_append_keeps_first_char_before_throttle_flush() -> None:
    """C2C also uses _append_stream_delta; keep time <1s so only final state=10 sends."""
    event = _make_c2c_event()
    sent_texts: list[str] = []

    async def fake_post_send(stream=None):
        # Capture buffer text at send time (before _post_send clears it).
        parts = []
        if event.send_buffer:
            for c in event.send_buffer.chain:
                if isinstance(c, Plain) and c.text:
                    parts.append(c.text)
        sent_texts.append("".join(parts))
        event.send_buffer = None
        return {"id": f"stream-{len(sent_texts)}"}

    shared = MessageChain(chain=[Plain("不")])

    async def gen():
        shared.chain[0].text = "不"
        yield shared
        shared.chain[0].text = "稀"
        yield shared
        shared.chain[0].text = "罕"
        yield shared

    from unittest.mock import patch

    with (
        patch.object(event, "_post_send", side_effect=fake_post_send),
        patch("asyncio.get_running_loop") as mock_loop,
    ):
        # last_edit_time starts at 0; keep now < 1 so intermediate throttle never fires.
        mock_loop.return_value.time.return_value = 0.5
        await event.send_streaming(gen())

    # Only final state=10 flush with full accumulated text.
    assert len(sent_texts) == 1
    assert sent_texts[0] == "不稀罕"


@pytest.mark.asyncio
async def test_c2c_stream_closes_with_state10_when_tail_buffer_empty() -> None:
    """#10066: 中间分片把全文发完后生成器收尾时 buffer 为空，也必须补 state=10
    收尾帧，否则 QQ 超时把整段回滚到首包几个字。"""
    event = _make_c2c_event()
    frames: list[tuple[int | None, str]] = []

    async def fake_post_send(stream=None):
        parts = []
        if event.send_buffer:
            for c in event.send_buffer.chain:
                if isinstance(c, Plain) and c.text:
                    parts.append(c.text)
        frames.append((stream.get("state") if stream else None, "".join(parts)))
        event.send_buffer = None
        return {"id": "stream-1"}

    async def gen():
        yield MessageChain().message("不")
        yield MessageChain().message("稀")
        # 之后没有新 delta：生成器以空 buffer 收尾

    from unittest.mock import patch

    with (
        patch.object(event, "_post_send", side_effect=fake_post_send),
        patch("asyncio.get_running_loop") as mock_loop,
    ):
        # 第一个 delta 在 0.5s（不触发节流），第二个在 2.0s（触发中间分片并清空 buffer）
        mock_loop.return_value.time.side_effect = [0.5, 2.0, 2.0, 2.0]
        await event.send_streaming(gen())

    # 中间分片带走全文后，收尾帧仍要以 state=10 发出（最小 "\n" 收尾）
    assert (1, "不稀") in frames
    assert frames[-1] == (10, "\n")


@pytest.mark.asyncio
async def test_c2c_stream_break_closes_open_segment_with_empty_buffer() -> None:
    """#10066 同族：tool_call break 到达时 buffer 恰好为空但流已开，也要先补
    state=10 收尾再开新段，否则该段同样会被 QQ 超时回滚。"""
    event = _make_c2c_event()
    frames: list[tuple[int | None, str]] = []

    async def fake_post_send(stream=None):
        parts = []
        if event.send_buffer:
            for c in event.send_buffer.chain:
                if isinstance(c, Plain) and c.text:
                    parts.append(c.text)
        frames.append((stream.get("state") if stream else None, "".join(parts)))
        event.send_buffer = None
        return {"id": "stream-1"}

    async def gen():
        yield MessageChain().message("首段文本")
        yield MessageChain(type="break")

    from unittest.mock import patch

    with (
        patch.object(event, "_post_send", side_effect=fake_post_send),
        patch("asyncio.get_running_loop") as mock_loop,
    ):
        # 2.0s 到达：首个 delta 立即触发中间分片并清空 buffer
        mock_loop.return_value.time.side_effect = [2.0, 2.0, 2.0, 2.0]
        await event.send_streaming(gen())

    assert frames[0] == (1, "首段文本")
    assert frames[1] == (10, "\n")
    # break 后 buffer 空且新段未开：结尾不再多发收尾帧
    assert len(frames) == 2


@pytest.mark.asyncio
async def test_c2c_stream_closes_when_tail_is_empty_plain() -> None:
    """#10069 review: 结尾只剩空 Plain("") 的 buffer 也被视为空，照样补
    state=10 收尾帧；否则 _post_send_one 拒掉空文本，流照样被超时回滚。"""
    event = _make_c2c_event()
    frames: list[tuple[int | None, str]] = []

    async def fake_post_send(stream=None):
        parts = []
        if event.send_buffer:
            for c in event.send_buffer.chain:
                if isinstance(c, Plain) and c.text:
                    parts.append(c.text)
        frames.append((stream.get("state") if stream else None, "".join(parts)))
        event.send_buffer = None
        return {"id": "stream-1"}

    async def gen():
        yield MessageChain().message("不")
        yield MessageChain().message("稀")
        yield MessageChain(chain=[Plain("")])  # 空 delta 收尾

    from unittest.mock import patch

    with (
        patch.object(event, "_post_send", side_effect=fake_post_send),
        patch("asyncio.get_running_loop") as mock_loop,
    ):
        # 2.0s 触发中间分片冲掉全文，之后只剩空 delta
        mock_loop.return_value.time.side_effect = [0.5, 2.0, 2.0, 2.0]
        await event.send_streaming(gen())

    # 中间分片带走全文，空 Plain 尾也照样补 state=10 最小收尾帧
    assert frames[0] == (1, "不稀")
    assert frames[-1] == (10, "\n")


@pytest.mark.asyncio
async def test_stream_break_uses_qq_frames_and_restarts_index_without_reusing_seq():
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from qqbot import Client

    frames = []

    async def receive(request):
        if request.path == "/app/getAppAccessToken":
            return web.json_response({"access_token": "token", "expires_in": 3600})
        assert request.path == "/v2/users/user-1/stream_messages"
        frames.append(await request.json())
        return web.json_response({"id": f"part-{len(frames)}"})

    async def generate():
        yield MessageChain(chain=[Plain("First")], use_markdown_=False)
        yield MessageChain(chain=[], type="break")
        yield MessageChain(chain=[Plain("Second")], use_markdown_=True)

    app = web.Application()
    app.router.add_post("/{tail:.*}", receive)
    event = _make_c2c_event()
    async with (
        TestServer(app) as server,
        Client("123", "secret", base_url=str(server.make_url("/"))) as bot,
    ):
        event.bot = bot
        await event.send_streaming(generate())

    assert [f["index"] for f in frames] == [0, 1, 0, 1]
    assert [f.get("stream_msg_id") for f in frames] == [None, "part-1", None, "part-3"]
    assert [f["input_state"] for f in frames] == [1, 10, 1, 10]
    assert [f["content_type"] for f in frames] == [
        "text",
        "text",
        "markdown",
        "markdown",
    ]
    assert [f["content_raw"] for f in frames] == ["First", "\n", "Second", "\n"]
    assert [f["msg_seq"] for f in frames] == [1, 2, 3, 4]
    assert all(f["msg_id"] == "msg-1" and "stream" not in f for f in frames)


@pytest.mark.asyncio
async def test_replace_stream_keeps_identity_and_full_text_across_an_llm_reply():
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from qqbot import Client

    frames = []
    updated = asyncio.Event()

    async def receive(request):
        if request.path == "/app/getAppAccessToken":
            return web.json_response({"access_token": "token", "expires_in": 3600})
        assert request.path == "/v2/users/user-1/stream_messages"
        frame = await request.json()
        frames.append(frame)
        if frame["content_raw"] == "Running":
            updated.set()
        return web.json_response({"id": f"part-{len(frames)}"})

    async def reply():
        yield MessageChain(chain=[Plain("Answer")])

    app = web.Application()
    app.router.add_post("/{tail:.*}", receive)
    event = _make_c2c_event()
    async with (
        TestServer(app) as server,
        Client("123", "secret", base_url=str(server.make_url("/"))) as bot,
    ):
        event.bot = bot
        progress = await event.open_c2c_replace_stream("Searching for data")
        await progress.update("Queued")
        await progress.update("Running")
        await asyncio.wait_for(updated.wait(), timeout=5)
        await event.send_streaming(reply())
        await progress.finish("Done")
        await progress.finish()

    progress_frames = [f for f in frames if f["input_mode"] == "replace"]
    assert [f["content_raw"] for f in progress_frames] == [
        "Searching for data",
        "Running",
        "Done",
    ]
    assert [f["index"] for f in progress_frames] == [0, 1, 2]
    assert [f["input_state"] for f in progress_frames] == [1, 1, 10]
    assert [f.get("stream_msg_id") for f in progress_frames] == [
        None,
        "part-1",
        "part-1",
    ]
    assert all(f["msg_seq"] == 1 and f["msg_id"] == "msg-1" for f in progress_frames)
    assert [f["msg_seq"] for f in frames if f["input_mode"] == "append"] == [2, 3]
