import asyncio
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
import requests

from astrbot.api.message_components import Record
from astrbot.core.platform.sources.wecom import wecom_adapter as wecom

pytestmark = pytest.mark.asyncio
KEY = ("wecom_kf", "test:corp", "cursor:kf")
CUSTOMER = {"origin": 3, "external_userid": "u1", "send_time": 1000}


@pytest_asyncio.fixture
async def kf(monkeypatch, event_queue):
    store = Mock(get_async=AsyncMock(return_value=None), put_async=AsyncMock())
    monkeypatch.setattr(wecom, "sp", store)
    monkeypatch.setattr(wecom, "asyncio", Mock(wraps=asyncio, sleep=AsyncMock()))
    config = {"id": "test", "corpid": "corp", "secret": "s", "token": "t"}
    config.update(encoding_aes_key="a" * 43, kf_name="Support")
    bot = wecom.WecomPlatformAdapter(config, {}, event_queue)
    bot.client.post = Mock()
    yield bot, bot.client.post, store
    await bot.terminate()


async def _notify(bot, token="first", *, wait=True):
    xml = (
        "<xml><MsgType>event</MsgType><Event>kf_msg_or_event</Event>"
        f"<CreateTime>1000</CreateTime><Token>{token}</Token><OpenKfId>kf</OpenKfId></xml>"
    )
    bot.server.crypto.decrypt_message = Mock(return_value=xml)
    request = Mock(method="POST", args={}, get_data=AsyncMock())
    assert await bot.webhook_callback(request) == "success"
    if wait:
        await bot._kf_states["kf"].task


def _page(cursor, *items, more=0):
    messages = [CUSTOMER | item for item in items]
    return {"next_cursor": cursor, "has_more": more, "msg_list": messages}


def _text(content, **fields):
    return {"msgtype": "text", "text": {"content": content}, **fields}


def _sent(post, field):
    return [c.kwargs["data"][field] for c in post.call_args_list]


async def test_filter_and_resume_after_cursor_cycle(kf, event_queue):
    bot, post, store = kf
    old = _text("old", send_time=939)
    first = _text("first", msgid="1", send_time=940)
    post.side_effect = [
        _page("a", old, _text("agent", origin=4), first, more=1),
        _page("b", more=1),
        _page("a", more=1),
        _page("c", _text("second", msgid="2", external_userid="u2")),
        _page("d", _text("late", msgid="3", send_time=1)),
    ]
    await _notify(bot)
    store.put_async.assert_awaited_with(*KEY, {"cursor": "b", "cutoff": 940})
    await _notify(bot)
    store.put_async.assert_awaited_with(*KEY, {"cursor": "c", "cutoff": None})
    await _notify(bot)
    assert _sent(post, "cursor") == ["", "a", "b", "b", "c"]
    assert event_queue.qsize() == 3
    messages = [event_queue.get_nowait().message_obj for _ in range(3)]
    assert [m.message_id for m in messages] == ["1", "2", "3"]
    assert [m.session_id for m in messages] == ["u1", "u2", "u1"]


async def test_busy_webhook_keeps_latest_token(kf, caplog):
    bot, post, store = kf
    started, release = Event(), Event()
    store.get_async.return_value = {"cursor": "a"}

    def fetch(url, *, data, **kwargs):
        started.set()
        assert release.wait(3)
        return _page("b" if data["cursor"] == "a" else "c")

    post.side_effect = fetch
    caplog.set_level("INFO")
    async with asyncio.timeout(1):
        await _notify(bot, "secret-token", wait=False)
        assert await asyncio.to_thread(started.wait, 1)
        await _notify(bot, "second", wait=False)
        await _notify(bot, "latest", wait=False)
        release.set()
        await bot._kf_states["kf"].task
    assert _sent(post, "cursor") == ["a", "b"]
    assert _sent(post, "token") == ["secret-token", "latest"]
    assert "secret-token" not in caplog.text


async def test_retry_only_failed_messages_and_save_cursor(kf):
    bot, post, store = kf
    page = _page("b", _text("retry"), _text("once", msgid="1"), _text("no id"))
    post.side_effect = [page, page, _page("b")]
    bot.handle_msg = AsyncMock(side_effect=[OSError, None, None, None])
    store.get_async.return_value = {"cursor": "a"}
    store.put_async.side_effect = [OSError, None]
    await _notify(bot)
    attempts = [c.args[0].message_str for c in bot.handle_msg.await_args_list]
    assert attempts == ["retry", "once", "no id", "retry"]
    assert _sent(post, "cursor") == ["a", "a", "b"]
    assert store.put_async.await_count == 2


async def test_media_fallback(kf, event_queue, monkeypatch, tmp_path, caplog):
    bot, post, _ = kf
    bot.client.session.set(bot.client.access_token_key, "private-token")
    failed = requests.Response()
    failed.status_code = 503
    failed.url = bot.client.media.get_url("gone")
    missing = Mock(status_code=200, headers={"Content-Type": "application/json"})
    missing.json.return_value = {"errcode": 40007}
    audio = Mock(status_code=200, headers={}, content=b"original")
    monkeypatch.setattr(requests, "get", Mock(side_effect=[failed, missing, audio]))
    monkeypatch.setattr(wecom, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(wecom.MediaResolver, "to_path", AsyncMock(side_effect=OSError))
    image = _page("a", {"msgtype": "image", "image": {"media_id": "gone"}}, more=1)
    voice = _page("b", {"msgtype": "voice", "voice": {"media_id": "audio"}})
    post.side_effect = [image, image, voice]
    await _notify(bot)
    assert _sent(post, "cursor") == ["", "", "a"]
    record = event_queue.get_nowait().message_obj.message[0]
    assert isinstance(record, Record) and record.file
    assert Path(record.file).read_bytes() == b"original"
    assert "503" in caplog.text and "40007" in caplog.text
    assert "private-token" not in caplog.text


async def test_recover_without_new_webhook(kf, event_queue, monkeypatch):
    bot, post, _ = kf
    monkeypatch.setattr(wecom, "_KF_RECOVERY_DELAY", 0.01)
    post.side_effect = [TimeoutError] * 4 + [_page("a", _text("recovered"))]
    await _notify(bot)
    async with asyncio.timeout(1):
        event = await event_queue.get()
    assert event.message_obj.message_str == "recovered"
    assert "token" not in post.call_args.kwargs["data"]
