import asyncio
from threading import Event
from unittest.mock import AsyncMock, Mock, call

import pytest
import pytest_asyncio

from astrbot.api.message_components import Plain
from astrbot.core.platform.sources.wecom import wecom_adapter as wecom

pytestmark = pytest.mark.asyncio
KEY = ("wecom_kf", "test:corp", "cursor:kf")


@pytest_asyncio.fixture
async def adapter(monkeypatch, event_queue):
    monkeypatch.setattr(wecom, "sp", AsyncMock())
    wecom.sp.get_async.return_value = None
    config = {
        "id": "test",
        "corpid": "corp",
        "secret": "secret",
        "token": "callback",
        "encoding_aes_key": "a" * 43,
        "port": 6199,
        "kf_name": "Support",
    }
    adapter = wecom.WecomPlatformAdapter(config, {}, event_queue)
    adapter.wechat_kf_api.sync_msg = Mock()
    yield adapter
    await adapter.terminate()


async def _notify(adapter, token="first", *, wait=True):
    xml = (
        "<xml><MsgType>event</MsgType><Event>kf_msg_or_event</Event>"
        f"<CreateTime>1000</CreateTime><Token>{token}</Token><OpenKfId>kf</OpenKfId></xml>"
    )
    adapter.server.crypto.decrypt_message = Mock(return_value=xml)
    request = Mock(args={}, get_data=AsyncMock())
    assert await adapter.server.handle_callback(request) == "success"
    if wait:
        await adapter._kf_states["kf"].task


def _page(cursor, *items, more=0):
    return {"next_cursor": cursor, "has_more": more, "msg_list": list(items)}


def _text(content="hello", **fields):
    return {
        "origin": 3,
        "external_userid": "u1",
        "send_time": 1000,
        "msgtype": "text",
        "text": {"content": content},
        **fields,
    }


async def test_pages_filter_customers_and_resume_from_checkpoint(adapter, event_queue):
    fetch = adapter.wechat_kf_api.sync_msg
    fetch.side_effect = [
        _page(
            "a",
            _text(send_time=939),
            _text(origin=4),
            _text(origin=5),
            _text(external_userid=" "),
            _text(open_kfid="other"),
            _text(msgid="1", send_time=940),
            more=1,
        ),
        _page("b", more=1),
        _page("c", _text(msgid="2"), _text("second", msgid="3", external_userid="u2")),
        _page("d", _text("next", msgid="4", send_time=1)),
    ]
    await _notify(adapter)
    wecom.sp.put_async.assert_awaited_with(*KEY, {"cursor": "c", "cutoff": None})
    await _notify(adapter, "second")
    assert fetch.call_args_list == [
        call("first", "kf", ""),
        call("first", "kf", "a"),
        call("first", "kf", "b"),
        call("second", "kf", "c"),
    ]
    assert event_queue.qsize() == 4
    messages = [event_queue.get_nowait().message_obj for _ in range(4)]
    assert [(m.message_id, m.session_id, m.message_str) for m in messages] == [
        ("1", "u1", "hello"),
        ("2", "u1", "hello"),
        ("3", "u2", "second"),
        ("4", "u1", "next"),
    ]
    assert all(m.self_id == "kf" and isinstance(m.message[0], Plain) for m in messages)


@pytest.mark.parametrize(
    "last", [_page(""), _page("", more=1), _page("a", more=1), _page("c", more="0")]
)
async def test_empty_cyclic_or_malformed_page_keeps_cutoff(adapter, last):
    fetch = adapter.wechat_kf_api.sync_msg
    fetch.side_effect = [_page("a", more=1), _page("b", more=1), last]
    await _notify(adapter)
    assert fetch.call_count == 3
    assert wecom.sp.put_async.await_args_list == [
        call(*KEY, {"cursor": cursor, "cutoff": 940}) for cursor in ("", "a", "b")
    ]


async def test_webhook_acks_and_coalesces_while_fetch_is_blocked(adapter, caplog):
    started, release = Event(), Event()
    wecom.sp.get_async.return_value = {"cursor": "a", "cutoff": None}

    def fetch(token, kfid, cursor):
        started.set()
        if not release.wait(3):
            raise TimeoutError
        return _page("b" if cursor == "a" else "c")

    sync = adapter.wechat_kf_api.sync_msg
    sync.side_effect = fetch
    caplog.set_level("INFO")
    async with asyncio.timeout(1):
        await _notify(adapter, "secret-token", wait=False)
        assert await asyncio.to_thread(started.wait, 1)
        await _notify(adapter, "second", wait=False)
        await _notify(adapter, "latest", wait=False)
        release.set()
        await adapter._kf_states["kf"].task
    assert sync.call_args_list == [
        call("secret-token", "kf", "a"),
        call("latest", "kf", "b"),
    ]
    assert "secret-token" not in caplog.text


async def test_retry_keeps_page_and_flushes_before_fetching_again(adapter, monkeypatch):
    backoff = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", backoff)
    fetch = adapter.wechat_kf_api.sync_msg
    page = _page(
        "b",
        _text("one", msgid="1"),
        _text("two"),
        _text("three", msgid="3"),
        _text("four"),
    )
    fetch.side_effect = [TimeoutError, page, page, _page("a")]
    adapter.handle_msg = AsyncMock(side_effect=[OSError] * 2 + [None] * 4)
    wecom.sp.get_async.return_value = {"cursor": "a", "cutoff": None}
    wecom.sp.put_async.side_effect = [OSError, None]
    wecom.sp.attach_mock(fetch, "fetch")

    await _notify(adapter)

    attempts = [c.args[0].message_str for c in adapter.handle_msg.await_args_list]
    assert attempts == ["one", "two", "three", "four", "one", "two"]
    assert backoff.await_args_list == [call(1), call(2), call(4)]
    assert wecom.sp.mock_calls == [
        call.get_async(*KEY),
        *[call.fetch("first", "kf", "a")] * 3,
        *[call.put_async(*KEY, {"cursor": "b", "cutoff": None})] * 2,
        call.fetch("first", "kf", "b"),
    ]
