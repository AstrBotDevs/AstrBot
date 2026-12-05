from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import Plain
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
            "AstrBot插件快乐版本v4.30.0。\nAll good.  \n",
            ["AstrBot插件快乐版本v4.30.0", "All good"],
            id="whitespace",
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


@pytest.mark.asyncio
async def test_result_decorate_streaming_pre_send_hook_warns_only_once(
    segmented_reply_context: PipelineContext,
    monkeypatch: pytest.MonkeyPatch,
):
    from types import SimpleNamespace

    from astrbot.core.pipeline.result_decorate import stage as decorate_stage

    handler_a = SimpleNamespace(
        handler_module_path="mod_a",
        handler_name="on_decorate_a",
        handler=AsyncMock(),
    )
    handler_b = SimpleNamespace(
        handler_module_path="mod_b",
        handler_name="on_decorate_b",
        handler=AsyncMock(),
    )
    monkeypatch.setattr(
        decorate_stage.star_handlers_registry,
        "get_handlers_by_event_type",
        lambda *args, **kwargs: [handler_a, handler_b],
    )
    monkeypatch.setitem(
        decorate_stage.star_map,
        "mod_a",
        SimpleNamespace(name="plugin_a", plugin_id="plugin_a"),
    )
    monkeypatch.setitem(
        decorate_stage.star_map,
        "mod_b",
        SimpleNamespace(name="plugin_b", plugin_id="plugin_b"),
    )

    warnings: list[str] = []
    debugs: list[str] = []
    monkeypatch.setattr(
        decorate_stage.logger,
        "warning",
        lambda msg, *args, **kwargs: warnings.append(msg % args if args else msg),
    )
    monkeypatch.setattr(
        decorate_stage.logger,
        "debug",
        lambda msg, *args, **kwargs: debugs.append(msg % args if args else msg),
    )

    decorate = ResultDecorateStage()
    await decorate.initialize(segmented_reply_context)

    for idx in range(3):
        event = _event(f"stream-warn-{idx}")
        event.set_result(
            MessageEventResult()
            .message("streamed reply")
            .set_result_content_type(ResultContentType.STREAMING_FINISH)
        )
        async for _ in decorate.process(event):
            pass

    assert handler_a.handler.await_count == 3
    assert handler_b.handler.await_count == 3
    stream_warnings = [msg for msg in warnings if "pre-send event hook" in msg]
    stream_debugs = [msg for msg in debugs if "pre-send event hook" in msg]
    assert len(stream_warnings) == 1
    assert len(stream_debugs) == 5
