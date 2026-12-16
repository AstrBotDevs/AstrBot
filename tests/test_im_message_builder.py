from types import SimpleNamespace

import pytest

from astrbot.core.message import components as Comp
from astrbot.dashboard.services.im_message_builder import (
    build_im_message_chain_from_payload,
)


async def _no_attachment(_attachment_id: str):
    return None


@pytest.mark.asyncio
async def test_build_im_message_chain_supports_rich_components():
    chain = await build_im_message_chain_from_payload(
        [
            {"type": "text", "data": {"text": "hello"}},
            {"type": "at", "qq": "123", "name": "Alice"},
            {"type": "at_all"},
            {"type": "face", "id": 7},
            {"type": "share", "url": "https://example.com", "title": "Title"},
            {"type": "location", "lat": 1.2, "lon": 3.4, "title": "Place"},
            {"type": "poke", "id": "123", "poke_type": "126"},
            {"type": "json", "data": {"app": "demo"}},
            {
                "type": "actionrow",
                "buttons": [
                    {
                        "id": "open",
                        "label": "Open",
                        "action": {"type": "url", "url": "https://example.com"},
                    }
                ],
                "fallback_text": "Fallback",
            },
            {
                "type": "node",
                "name": "Alice",
                "uin": "123",
                "content": [{"type": "plain", "text": "inside"}],
            },
            {"type": "reply", "message_id": "42", "selected_text": "quoted"},
        ],
        get_attachment_by_id=_no_attachment,
    )

    kinds = [type(component) for component in chain.chain]
    assert kinds == [
        Comp.Plain,
        Comp.At,
        Comp.AtAll,
        Comp.Face,
        Comp.Share,
        Comp.Location,
        Comp.Poke,
        Comp.Json,
        Comp.ActionRow,
        Comp.Node,
        Comp.Reply,
    ]
    assert chain.chain[0].text == "hello"
    assert str(chain.chain[1].qq) == "123"
    assert chain.chain[1].name == "Alice"
    assert chain.chain[3].id == 7
    assert chain.chain[4].url == "https://example.com"
    assert chain.chain[4].title == "Title"
    assert chain.chain[5].lat == 1.2
    assert chain.chain[5].lon == 3.4
    assert chain.chain[5].title == "Place"
    assert str(chain.chain[6].id) == "123"
    assert chain.chain[7].data == {"app": "demo"}
    assert chain.chain[8].buttons[0].id == "open"
    assert chain.chain[8].fallback_text == "Fallback"
    assert chain.chain[9].content[0].text == "inside"
    assert chain.chain[10].id == "42"
    assert chain.chain[10].chain[0].text == "quoted"


@pytest.mark.asyncio
async def test_build_im_message_chain_accepts_todict_wrapped_parts():
    chain = await build_im_message_chain_from_payload(
        [
            {
                "type": "actionrow",
                "data": {
                    "buttons": [
                        {
                            "id": "ok",
                            "label": "OK",
                            "action": {"type": "url", "url": "https://example.com"},
                        }
                    ]
                },
            },
            {
                "type": "node",
                "data": {
                    "nickname": "Alice",
                    "user_id": "123",
                    "content": [{"type": "text", "data": {"text": "wrapped"}}],
                },
            },
            {"type": "json", "data": {"data": {"app": "wrapped"}}},
            {"type": "poke", "data": {"type": "1", "id": "123"}},
            {"type": "music", "data": {"type": "netease", "id": "10"}},
            {"type": "contact", "data": {"type": "group", "id": "20"}},
        ],
        get_attachment_by_id=_no_attachment,
    )

    assert [type(component) for component in chain.chain] == [
        Comp.ActionRow,
        Comp.Node,
        Comp.Json,
        Comp.Poke,
        Comp.Music,
        Comp.Contact,
    ]
    assert chain.chain[0].buttons[0].id == "ok"
    assert chain.chain[1].name == "Alice"
    assert chain.chain[1].uin == "123"
    assert chain.chain[1].content[0].text == "wrapped"
    assert chain.chain[2].data == {"app": "wrapped"}
    assert str(chain.chain[3]._type) == "1"
    assert chain.chain[3].toDict()["data"]["type"] == "1"
    assert str(chain.chain[4]._type) == "netease"
    assert str(chain.chain[5]._type) == "group"


@pytest.mark.asyncio
async def test_build_im_message_chain_resolves_attachments(tmp_path):
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"not-a-real-image")
    audio_path = tmp_path / "voice.wav"
    audio_path.write_bytes(b"not-a-real-audio")

    async def get_attachment(attachment_id: str):
        if attachment_id == "img-1":
            return SimpleNamespace(path=str(image_path))
        if attachment_id == "audio-1":
            return SimpleNamespace(path=str(audio_path))
        return None

    chain = await build_im_message_chain_from_payload(
        [
            {"type": "image", "attachment_id": "img-1"},
            {
                "type": "file",
                "attachment_id": "img-1",
                "filename": "../report.txt",
            },
            {"type": "audio", "attachment_id": "audio-1"},
        ],
        get_attachment_by_id=get_attachment,
    )

    assert isinstance(chain.chain[0], Comp.Image)
    assert chain.chain[0].path == str(image_path.resolve())
    assert isinstance(chain.chain[1], Comp.File)
    assert chain.chain[1].name == "report.txt"
    assert isinstance(chain.chain[2], Comp.Record)
    assert chain.chain[2].file == audio_path.resolve().as_uri()


@pytest.mark.asyncio
async def test_build_im_message_chain_reports_target_platform_for_unknown_part():
    with pytest.raises(ValueError) as exc_info:
        await build_im_message_chain_from_payload(
            [{"type": "platform_native_segment"}],
            get_attachment_by_id=_no_attachment,
            platform_name="telegram",
        )

    message = str(exc_info.value)
    assert "unsupported type" in message
    assert "target platform: telegram" in message
    assert "plugins" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ([{"type": "unknown"}], "unsupported type"),
        ([{"type": "plain", "text": ""}], "Message content is empty"),
        ([{"type": "reply", "message_id": "1"}], "reply only is not allowed"),
        ([{"type": "at"}], "missing qq"),
        ([{"type": "at", "qq": '1" onmouseover="x'}], "unsupported characters"),
        (
            [
                {
                    "type": "node",
                    "uin": "1",
                    "name": "<script>",
                    "content": [{"type": "text", "text": "x"}],
                }
            ],
            "unsupported characters",
        ),
        ([{"type": "share", "url": "ftp://example.com", "title": "t"}], "http"),
        ([{"type": "image"}], "requires attachment_id"),
        (
            [{"type": "image", "url": "https://example.com/a.png"}],
            "requires attachment_id",
        ),
        ([{"type": "actionrow", "buttons": []}], "non-empty buttons"),
        (
            [
                {
                    "type": "actionrow",
                    "buttons": [
                        {
                            "id": "dup",
                            "label": "A",
                            "action": {"type": "url", "url": "https://a"},
                        },
                        {
                            "id": "dup",
                            "label": "B",
                            "action": {"type": "url", "url": "https://b"},
                        },
                    ],
                }
            ],
            "duplicate button ids",
        ),
        ([{"type": "node"}], "non-empty content"),
    ],
)
async def test_build_im_message_chain_rejects_invalid_parts(payload, message):
    with pytest.raises(ValueError, match=message):
        await build_im_message_chain_from_payload(
            payload, get_attachment_by_id=_no_attachment
        )
