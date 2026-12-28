import pytest

from astrbot.api.message_components import Reply
from astrbot.core.platform.sources.weixin_oc.weixin_oc_adapter import WeixinOCAdapter

pytestmark = pytest.mark.asyncio
BASE = 1_800_000_000_000


@pytest.fixture
def receive(event_queue):
    adapter = WeixinOCAdapter({"id": "test"}, {}, event_queue)

    async def deliver(msg_id, text, offset, *, ref=None):
        item = {"type": 1, "text_item": {"text": text}}
        if ref is not None:
            item["ref_msg"] = {"message_item": {"type": 1, **ref}}
        await adapter._handle_inbound_message(
            {
                "from_user_id": "peer",
                "message_id": msg_id,
                "create_time_ms": BASE + offset,
                "item_list": [item],
            }
        )
        return event_queue.get_nowait().message_obj

    return deliver


async def test_quoted_message_id_wins_over_a_closer_timestamp(receive):
    await receive("original", "first message", 0)
    await receive("nearby", "second message", 900)
    msg = await receive(
        "reply",
        "answer",
        1500,
        ref={"msg_id": "original", "create_time_ms": BASE + 1000},
    )

    quote = msg.message[0]
    assert isinstance(quote, Reply)
    assert (quote.id, quote.message_str) == ("original", "first message")


async def test_direct_quote_content_wins_over_the_cache(receive):
    await receive("note", "cached text", 0)
    msg = await receive(
        "reply",
        "answer",
        1500,
        ref={"msg_id": "note", "text_item": {"text": "inline quote"}},
    )

    assert msg.quoted_text == "inline quote"
    assert msg.reply_to["strategy"] == "direct-ref-msg"


@pytest.mark.parametrize(
    "ref", [{}, {"msg_id": "not-cached"}], ids=["absent", "unknown"]
)
async def test_unmatched_reference_keeps_the_nearest_time_fallback(receive, ref):
    await receive("first", "one", 0)
    await receive("nearby", "two", 900)
    msg = await receive(
        "reply", "answer", 1500, ref={**ref, "create_time_ms": BASE + 1000}
    )

    assert (msg.message[0].id, msg.quoted_text) == ("nearby", "two")
    assert msg.reply_to["strategy"] == "nearest-message-by-timestamp"


async def test_duplicate_ids_do_not_pick_an_arbitrary_exact_match(receive):
    await receive("duplicate", "first copy", 0)
    await receive("duplicate", "second copy", 900)
    msg = await receive("reply", "answer", 1500, ref={"msg_id": "duplicate"})

    assert not msg.is_reply
    assert not msg.reply_to["matched"]
