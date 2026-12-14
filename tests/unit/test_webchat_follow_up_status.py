import asyncio
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Image, Plain, Record
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.webchat.webchat_event import WebChatMessageEvent
from astrbot.core.platform.sources.webchat.webchat_queue_mgr import webchat_queue_mgr


def _event(message_id: str) -> WebChatMessageEvent:
    """Create an isolated WebChat event for stream-status tests.

    Args:
        message_id: Request identifier used by the response queue.

    Returns:
        Configured WebChat event.
    """
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "webchat"
    message.session_id = "session-1"
    message.message_id = message_id
    message.sender = MessageMember("alice", "Alice")
    message.message = []
    message.message_str = "hello"
    return WebChatMessageEvent(
        "hello",
        message,
        PlatformMetadata(name="webchat", description="webchat", id="webchat"),
        "webchat!alice!session-1",
    )


@pytest.mark.asyncio
async def test_webchat_run_started_is_emitted_by_default():
    event = _event("default-request")
    queue = webchat_queue_mgr.get_or_create_back_queue("default-request")

    try:
        await event.send_typing()
        await event.send(None)

        assert await queue.get() == {
            "type": "run_started",
            "data": {"run_id": "default-request"},
            "streaming": False,
            "message_id": "default-request",
        }
        assert await queue.get() == {
            "type": "end",
            "data": "",
            "streaming": False,
            "message_id": "default-request",
        }
        assert queue.empty()
    finally:
        webchat_queue_mgr.remove_back_queue("default-request")


@pytest.mark.asyncio
async def test_webchat_follow_up_captured_is_emitted_by_default():
    event = _event("follow-up-request")
    queue = webchat_queue_mgr.get_or_create_back_queue("follow-up-request")

    try:
        event.set_extra(
            "_follow_up_captured",
            {"target_run_id": "original-run"},
        )
        await event.send(None)
        assert await queue.get() == {
            "type": "follow_up_captured",
            "data": {"target_run_id": "original-run"},
            "streaming": False,
            "message_id": "follow-up-request",
        }
        assert (await queue.get())["type"] == "end"
    finally:
        webchat_queue_mgr.remove_back_queue("follow-up-request")


@pytest.fixture
def segmented_reply_context(tmp_path: Path) -> PipelineContext:
    """Enable the default segmentation rules with no send delay.

    Args:
        tmp_path: Directory for the isolated configuration file.

    Returns:
        Pipeline context with the default segmentation and an offline TTS lookup.
    """
    config = AstrBotConfig(str(tmp_path / "config.json"), deepcopy(DEFAULT_CONFIG))
    config["platform_settings"]["segmented_reply"].update(enable=True, interval="0,0")
    plugin_manager = Mock()
    plugin_manager.context.get_using_tts_provider_async = AsyncMock(return_value=None)
    plugin_manager.context.get_config.return_value = config
    return PipelineContext(config, plugin_manager, "test")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param("爱你。假的。", ["爱你", "假的"], id="group-chat"),
        pytest.param("你完了（我也是。）", ["你完了（我也是。）"], id="paired-tail"),
        pytest.param(
            "她说“等一下。再确认。”。我在这里。",
            ["她说“等一下。再确认。”", "我在这里"],
            id="curly-quotes",
        ),
        pytest.param(
            "记得看[第一项。第二项]。「CI炸了。」。",
            ["记得看[第一项。第二项]", "「CI炸了。」"],
            id="brackets-and-corner-quotes",
        ),
        pytest.param("收到。你呢？我到了！", ["收到", "你呢？我到了！"], id="tone"),
        pytest.param(
            "AstrBot插件快乐版本v4.30.0。\nAll good.  \n", ["AstrBot插件快乐版本v4.30.0", "All good"], id="whitespace"
        ),
        pytest.param(
            "看[这里。下一条。", ["看[这里", "下一条"], id="unmatched-bracket"
        ),
    ],
)
async def test_default_reply_segmentation(
    segmented_reply_context: PipelineContext, reply: str, expected: list[str]
):
    event = _event("segmented-reply")
    event.set_result(
        MessageEventResult()
        .message(reply)
        .set_result_content_type(ResultContentType.LLM_RESULT)
    )
    decorate = ResultDecorateStage()
    await decorate.initialize(segmented_reply_context)

    async for _ in decorate.process(event):
        pass

    result = event.get_result()
    assert result is not None
    assert result.chain == [Plain(text) for text in expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["webchat", "kook"])
async def test_tts_dual_output_renders_long_text_and_keeps_audio_and_attachments(
    segmented_reply_context: PipelineContext, monkeypatch, platform: str
):
    config = segmented_reply_context.astrbot_config
    config.update(t2i=True, t2i_word_threshold=50)
    config["provider_tts_settings"].update(enable=True, dual_output=True)
    context = segmented_reply_context.plugin_manager.context
    context.get_using_tts_provider_async.return_value = Mock(
        get_audio=AsyncMock(side_effect=["first.wav", "second.wav"])
    )
    rendered = "https://example.com/rendered.png"
    rendered_text = []

    async def render(text, **kwargs):
        rendered_text.append(text.split())
        return rendered

    monkeypatch.setattr("astrbot.core.html_renderer.render_t2i", render)
    event = _event("tts-dual-output")
    monkeypatch.setattr(event, "get_platform_name", lambda: platform)
    existing = Record(file="existing.wav", text="original caption")
    attachment = Image.fromURL("https://example.com/attachment.png")
    first, second = "A" * 30, "B" * 30
    event.set_result(
        MessageEventResult(
            chain=[Plain(first), Plain(second), existing, attachment],
            result_content_type=ResultContentType.LLM_RESULT,
        )
    )
    decorate = ResultDecorateStage()
    await decorate.initialize(segmented_reply_context)

    async for _ in decorate.process(event):
        pass

    result = event.get_result()
    assert result is not None
    assert rendered_text == [[first, second]]
    audio1, audio2, image, original, trailing = result.chain
    assert isinstance(audio1, Record) and audio1.file == "first.wav"
    assert isinstance(audio2, Record) and audio2.file == "second.wav"
    assert audio1.text == (None if platform == "kook" else first)
    assert audio2.text == (None if platform == "kook" else second)
    assert image == Image.fromURL(rendered)
    assert original == existing and original.text == "original caption"
    assert trailing == attachment


@pytest.mark.asyncio
async def test_remote_render_timeout_keeps_dual_output_audio_and_text(
    segmented_reply_context: PipelineContext, monkeypatch
):
    config = segmented_reply_context.astrbot_config
    config.update(t2i=True, t2i_word_threshold=50, t2i_strategy="remote")
    config["provider_tts_settings"].update(enable=True, dual_output=True)
    context = segmented_reply_context.plugin_manager.context
    context.get_using_tts_provider_async.return_value = Mock(
        get_audio=AsyncMock(return_value="voice.wav")
    )

    cancelled = asyncio.Event()

    async def slow_render(*args, **kwargs):
        try:
            await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "https://example.com/late.png"

    monkeypatch.setattr(
        "astrbot.core.pipeline.result_decorate.stage._DUAL_OUTPUT_RENDER_TIMEOUT",
        0.01,
    )
    monkeypatch.setattr(
        "astrbot.core.html_renderer.network_strategy.render", slow_render
    )
    monkeypatch.setattr(
        "astrbot.core.html_renderer.local_strategy.render",
        AsyncMock(return_value="https://example.com/local.png"),
    )
    event = _event("tts-timeout")
    text = "A" * 60
    event.set_result(
        MessageEventResult()
        .message(text)
        .set_result_content_type(ResultContentType.LLM_RESULT)
    )
    decorate = ResultDecorateStage()
    await decorate.initialize(segmented_reply_context)

    async for _ in decorate.process(event):
        pass

    result = event.get_result()
    assert result is not None
    assert cancelled.is_set()
    audio, original = result.chain
    assert isinstance(audio, Record) and audio.file == "voice.wav"
    assert original == Plain(text)


@pytest.mark.asyncio
async def test_nonstream_reasoning_is_delivered_once_before_the_reply(
    segmented_reply_context: PipelineContext,
):
    event = _event("reasoning-request")
    event.set_extra("enable_reasoning", True)
    event.set_extra("_llm_reasoning_content", "Thinking")
    event.set_result(
        MessageEventResult()
        .message("First。Second。")
        .set_result_content_type(ResultContentType.LLM_RESULT)
    )
    decorate = ResultDecorateStage()
    respond = RespondStage()
    await decorate.initialize(segmented_reply_context)
    await respond.initialize(segmented_reply_context)
    queue = webchat_queue_mgr.get_or_create_back_queue("reasoning-request")
    try:
        async for _ in decorate.process(event):
            pass
        await respond.process(event)
        frames = []
        while not queue.empty():
            frame = queue.get_nowait()
            frames.append((frame["chain_type"], frame["data"]))
        assert frames == [
            ("reasoning", "Thinking"),
            (None, "First"),
            (None, "Second"),
        ]
    finally:
        webchat_queue_mgr.remove_back_queue("reasoning-request")
