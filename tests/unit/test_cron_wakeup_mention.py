"""Regression tests for @-mentions on programmatic wakeup replies."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.message.components import At, Plain
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata


def _make_group_event() -> AstrMessageEvent:
    """Create a normal group message from a real user.

    Returns:
        Group message event whose sender can be @-mentioned.
    """
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE
    message.self_id = "bot-1"
    message.session_id = "group-1"
    message.message_id = "message-1"
    message.sender = MessageMember(user_id="user-1", nickname="Alice")
    message.message = [Plain("hello")]
    message.message_str = "hello"
    return AstrMessageEvent(
        "hello",
        message,
        PlatformMetadata(id="test", name="test-platform", description="Test"),
        "group-1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected_mention", "expected_chain"),
    [
        pytest.param(
            "cron_wakeup",
            False,
            [Plain("scheduled update")],
            id="cron-wakeup-skips-synthetic-sender",
        ),
        pytest.param(
            "normal_group",
            True,
            [At(qq="user-1", name="Alice"), Plain("\nscheduled update")],
            id="normal-group-mentions-real-sender",
        ),
        pytest.param(
            "background_wakeup",
            True,
            [At(qq="user-1", name="Alice"), Plain("\nscheduled update")],
            id="non-cron-wakeup-keeps-real-sender-mention",
        ),
    ],
)
async def test_reply_with_mention_skips_cron_wakeup_sender(
    tmp_path: Path,
    case: str,
    expected_mention: bool,
    expected_chain: list[object],
):
    """Do not turn a cron wakeup's synthetic session sender into an @ mention.

    Args:
        tmp_path: Directory for the isolated pipeline configuration file.
        case: Event shape exercised by this case.
        expected_mention: Whether the event's sender is mentionable.
        expected_chain: Result chain after decoration.
    """
    platform_meta = PlatformMetadata(
        id="test", name="test-platform", description="Test"
    )
    session = MessageSession("test", MessageType.GROUP_MESSAGE, "group-1")
    if case == "normal_group":
        event = _make_group_event()
    elif case == "cron_wakeup":
        event = AgentWakeupEvent(
            context=SimpleNamespace(),
            session=session,
            platform_meta=platform_meta,
            prompt="scheduled update",
            source="cron",
            source_id="job-1",
        )
    else:
        event = AgentWakeupEvent(
            context=SimpleNamespace(),
            session=session,
            platform_meta=platform_meta,
            prompt="scheduled update",
            source="background_task",
            source_id="task-1",
            source_event=_make_group_event(),
        )

    config = AstrBotConfig(str(tmp_path / "config.json"), deepcopy(DEFAULT_CONFIG))
    config["platform_settings"]["reply_prefix"] = ""
    config["platform_settings"]["reply_with_mention"] = True
    config["platform_settings"]["reply_with_quote"] = False
    config["platform_settings"]["segmented_reply"]["enable"] = False
    config["provider_tts_settings"]["enable"] = False
    config["t2i"] = False
    plugin_manager = Mock()
    plugin_manager.context.get_using_tts_provider_async = AsyncMock(return_value=None)
    plugin_manager.context.get_config.return_value = config
    pipeline_context = PipelineContext(config, plugin_manager, "test")

    decorate = ResultDecorateStage()
    await decorate.initialize(pipeline_context)
    event.set_result(
        MessageEventResult()
        .message("scheduled update")
        .set_result_content_type(ResultContentType.LLM_RESULT)
    )

    async for _ in decorate.process(event):
        pass

    result = event.get_result()
    assert result is not None
    assert event.can_be_mentioned() is expected_mention
    assert result.chain == expected_chain
