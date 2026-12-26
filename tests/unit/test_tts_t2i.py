import asyncio
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image as PILImage

from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Image, Plain, Record
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.utils.t2i.renderer import HtmlRenderer


@pytest.fixture
def t2i_reply(tmp_path: Path) -> tuple[PipelineContext, AstrMessageEvent]:
    """Prepare an isolated reply with remote image rendering enabled."""
    config = AstrBotConfig(str(tmp_path / "config.json"), deepcopy(DEFAULT_CONFIG))
    config["platform_settings"]["segmented_reply"].update(enable=True, interval="0,0")
    config.update(t2i=True, t2i_word_threshold=50, t2i_strategy="remote")
    config["provider_tts_settings"]["enable"] = False
    plugin_manager = Mock()
    plugin_manager.context.html_renderer = HtmlRenderer(config.get("t2i_endpoint"))
    plugin_manager.context.get_using_tts_provider_async = AsyncMock(return_value=None)
    plugin_manager.context.get_config.return_value = config
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.sender = MessageMember("alice", "Alice")
    message.message = []
    message.message_str = "hello"
    event = AstrMessageEvent(
        "hello",
        message,
        PlatformMetadata(name="webchat", description="test", id="test"),
        "session",
    )
    return PipelineContext(config, plugin_manager, "test"), event


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["long", "short", "leading-attachment", "trailing-attachment"]
)
async def test_t2i_without_tts(t2i_reply, monkeypatch, case):
    ctx, event = t2i_reply
    url = "https://example.com/render.png"
    monkeypatch.setattr(
        ctx.plugin_manager.context.html_renderer.network_strategy,
        "render",
        AsyncMock(return_value=url),
    )
    chain = [Plain("short" if case == "short" else "A" * 60)]
    if case == "leading-attachment":
        chain.insert(0, Image.fromURL("https://example.com/attachment.png"))
    if case == "trailing-attachment":
        chain.extend(
            [Image.fromURL("https://example.com/attachment.png"), Plain("caption")]
        )
    expected = (
        [Image.fromURL(url), *chain[1:]]
        if case in {"long", "trailing-attachment"}
        else list(chain)
    )
    event.set_result(
        MessageEventResult(
            chain=chain, result_content_type=ResultContentType.LLM_RESULT
        )
    )
    decorate = ResultDecorateStage()
    await decorate.initialize(ctx)
    async for _ in decorate.process(event):
        pass
    assert event.get_result().chain == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "scheme", "failure"),
    [
        pytest.param("webchat", "https", None, id="webchat"),
        pytest.param("line", "http", None, id="line-http"),
        pytest.param("line", "https", None, id="line-https"),
        pytest.param("slack", "http", None, id="slack-http"),
        pytest.param("kook", "https", None, id="kook"),
        pytest.param("webchat", "https", "download", id="download-failure"),
        pytest.param("kook", "https", "timeout", id="shared-timeout"),
    ],
)
async def test_tts_dual_output_preserves_audio_and_attachments(
    t2i_reply,
    monkeypatch,
    platform: str,
    scheme: str,
    failure: str | None,
):
    ctx, event = t2i_reply
    config = ctx.astrbot_config
    config["provider_tts_settings"].update(enable=True, dual_output=True)
    context = ctx.plugin_manager.context
    context.get_using_tts_provider_async.return_value = Mock(
        get_audio=AsyncMock(side_effect=["first.wav", "second.wav", "third.wav"])
    )
    rendered_text = []
    images = []
    loop = asyncio.get_running_loop()
    now = loop.time

    async def render(text, **kwargs):
        rendered_text.append(text.split())
        return f"{scheme}://example.com/{len(rendered_text)}.png"

    async def download(url, path):
        if failure == "download" and url.endswith("2.png"):
            raise OSError("Image unavailable")
        if failure == "timeout":
            # Each download fits the three-second budget, but together they exceed it.
            elapsed = 2 * len(rendered_text)
            monkeypatch.setattr(loop, "time", lambda: now() + elapsed)
            await asyncio.sleep(0.001)
        PILImage.new("RGB", (1, 1), len(images)).save(path, format="PNG")
        images.append(Image.fromBytes(Path(path).read_bytes()))

    monkeypatch.setattr(context.html_renderer.network_strategy, "render", render)
    monkeypatch.setattr("astrbot.core.utils.media_utils.download_file", download)

    event.platform_meta.name = platform
    first, second, third = "A" * 30, "B" * 30, "C" * 60
    existing = Record(file="existing.wav", text="original caption")
    attachment = Image.fromURL("https://example.com/attachment.png")
    event.set_result(
        MessageEventResult(
            chain=[attachment, Plain(first), Plain(second), existing, Plain(third)],
            result_content_type=ResultContentType.LLM_RESULT,
        )
    )
    decorate = ResultDecorateStage()
    await decorate.initialize(ctx)
    async for _ in decorate.process(event):
        pass

    result = event.get_result()
    assert result is not None
    assert rendered_text == [[first, second], [third]]
    leading, *middle, original, audio3, tail = result.chain
    assert leading == attachment
    assert original == existing and original.text == "original caption"
    if failure:
        assert len(images) == 1
        audio1, text1, audio2, text2 = middle
        assert [text1, text2, tail] == [Plain(first), Plain(second), Plain(third)]
    else:
        audio1, audio2, image = middle
        if platform == "slack" or (platform == "line" and scheme == "https"):
            assert not images
            assert [image, tail] == [
                Image.fromURL(f"{scheme}://example.com/{i}.png") for i in (1, 2)
            ]
        else:
            assert [image, tail] == images
    assert isinstance(audio1, Record) and audio1.file == "first.wav"
    assert isinstance(audio2, Record) and audio2.file == "second.wav"
    assert isinstance(audio3, Record) and audio3.file == "third.wav"
    captions = [audio1.text, audio2.text, audio3.text]
    assert captions == (
        ["Voice"] * 3 if platform == "kook" and not failure else [first, second, third]
    )
