"""Regression tests for @-mentions on programmatic wakeup replies."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.runtime import AgentSessionRef
from astrbot.core.agent_service import AgentService
from astrbot.core.astr_agent_runtime.subagents.delivery import AgentResultDelivery
from astrbot.core.astr_agent_runtime.subagents.store import AgentScope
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


def _platform_meta() -> PlatformMetadata:
    """Return the target platform metadata used by the test events."""
    return PlatformMetadata(id="test", name="test-platform", description="Test")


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
    return AstrMessageEvent("hello", message, _platform_meta(), "group-1")


def _make_wakeup(
    source: str,
    source_event: AstrMessageEvent | None = None,
) -> AgentWakeupEvent:
    """Create a real group-targeted wakeup event for provenance tests."""
    return AgentWakeupEvent(
        context=SimpleNamespace(),
        session=MessageSession("test", MessageType.GROUP_MESSAGE, "group-1"),
        platform_meta=_platform_meta(),
        prompt="scheduled update",
        source=source,
        source_id="source-1",
        source_event=source_event,
    )


async def _decorate_event(
    event: AstrMessageEvent,
    tmp_path: Path,
) -> MessageEventResult:
    """Run the real result decoration stage with reply mentions enabled.

    Args:
        event: Event whose result should be decorated.
        tmp_path: Directory for the isolated pipeline configuration file.

    Returns:
        Decorated result owned by the event.
    """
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
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "expected_mention", "expected_chain"),
    [
        pytest.param(
            "cron_wakeup",
            False,
            [Plain("scheduled update")],
            id="cron-wakeup-without-source-is-not-mentionable",
        ),
        pytest.param(
            "plugin_wakeup",
            False,
            [Plain("scheduled update")],
            id="plugin-wakeup-without-source-is-not-mentionable",
        ),
        pytest.param(
            "background_wakeup",
            False,
            [Plain("scheduled update")],
            id="background-wakeup-without-source-is-not-mentionable",
        ),
        pytest.param(
            "background_from_cron",
            False,
            [Plain("scheduled update")],
            id="background-from-cron-inherits-not-mentionable",
        ),
        pytest.param(
            "background_with_real",
            True,
            [At(qq="user-1", name="Alice"), Plain("\nscheduled update")],
            id="background-with-real-source-mentions-user",
        ),
        pytest.param(
            "plugin_with_real",
            True,
            [At(qq="user-1", name="Alice"), Plain("\nscheduled update")],
            id="plugin-with-real-source-mentions-user",
        ),
        pytest.param(
            "normal_group",
            True,
            [At(qq="user-1", name="Alice"), Plain("\nscheduled update")],
            id="normal-group-mentions-real-sender",
        ),
    ],
)
async def test_reply_with_mention_uses_sender_provenance(
    tmp_path: Path,
    case: str,
    expected_mention: bool,
    expected_chain: list[object],
):
    """Only mention senders whose wakeup provenance is mentionable.

    Args:
        tmp_path: Directory for the isolated pipeline configuration file.
        case: Event shape exercised by this case.
        expected_mention: Whether the event's sender is mentionable.
        expected_chain: Result chain after decoration.
    """
    if case == "normal_group":
        event = _make_group_event()
    elif case == "cron_wakeup":
        event = _make_wakeup("cron")
    elif case == "plugin_wakeup":
        event = _make_wakeup("plugin")
    elif case == "background_wakeup":
        event = _make_wakeup("background_task")
    elif case == "background_from_cron":
        event = _make_wakeup("background_task", _make_wakeup("cron"))
    elif case == "background_with_real":
        event = _make_wakeup("background_task", _make_group_event())
    else:
        event = _make_wakeup("plugin", _make_group_event())

    result = await _decorate_event(event, tmp_path)
    assert event.can_be_mentioned() is expected_mention
    assert result.chain == expected_chain


@pytest.mark.parametrize(
    ("source_event_kind", "expected_mention", "expected_sender", "expected_self_id"),
    [
        pytest.param(
            "none",
            False,
            ("group-1", "System"),
            "astrbot",
            id="no-source-event-synthetic-sender",
        ),
        pytest.param(
            "cron",
            False,
            ("group-1", "System"),
            "astrbot",
            id="cron-source-event-not-mentionable",
        ),
        pytest.param(
            "real",
            True,
            ("user-1", "Alice"),
            "bot-1",
            id="real-source-event-mentionable",
        ),
    ],
)
def test_agent_service_make_event_inherits_sender_provenance(
    source_event_kind: str,
    expected_mention: bool,
    expected_sender: tuple[str, str],
    expected_self_id: str,
):
    """Preserve sender copying and provenance in AgentService._make_event."""
    source_event = {
        "none": None,
        "cron": _make_wakeup("cron"),
        "real": _make_group_event(),
    }[source_event_kind]
    platform = SimpleNamespace(meta=_platform_meta)
    context = SimpleNamespace(
        get_platform_inst=lambda platform_id: platform,
        get_config=lambda umo: {"plugin_set": ["allowed_plugin"]},
    )
    service = AgentService(context, {})
    umo = str(MessageSession("test", MessageType.GROUP_MESSAGE, "group-1"))

    event = service._make_event(umo, [PlainInput(text="hello")], source_event)

    assert event.can_be_mentioned() is expected_mention
    assert (event.get_sender_id(), event.get_sender_name()) == expected_sender
    assert event.get_self_id() == expected_self_id
    assert event.role == "member"
    assert event.plugins_name == ["allowed_plugin"]


@pytest.mark.parametrize(
    ("caller_kind", "expected_mention", "expected_sender"),
    [
        pytest.param("none", False, ("owner-user", "Owner"), id="no-caller-fallback"),
        pytest.param(
            "cron",
            False,
            ("group-1", "System"),
            id="cron-caller-not-mentionable",
        ),
        pytest.param(
            "real",
            True,
            ("user-1", "Alice"),
            id="real-caller-mentionable",
        ),
    ],
)
def test_subagent_wakeup_inherits_caller_provenance(
    caller_kind: str,
    expected_mention: bool,
    expected_sender: tuple[str, str],
):
    """Preserve caller copying and provenance in subagent result wakeups."""
    scope = AgentScope("test:GroupMessage:group-1", "conversation-1")
    parent = AgentSessionRef("astrbot", "conversation-1")
    platform_meta = _platform_meta()
    agent = SimpleNamespace(
        owner={
            "sender_id": "owner-user",
            "sender_name": "Owner",
            "plugins_name": None,
            "was_admin": False,
            "group_id": "",
        }
    )
    context = SimpleNamespace(
        get_platform_inst=lambda platform_id: SimpleNamespace(
            meta=lambda: platform_meta
        ),
        get_config=lambda umo: {"admins_id": []},
    )
    caller_event = {
        "none": None,
        "cron": _make_wakeup("cron"),
        "real": _make_group_event(),
    }[caller_kind]
    delivery = object.__new__(AgentResultDelivery)
    delivery.context = context
    delivery.store = SimpleNamespace(list=lambda scope: [agent])
    delivery.callers = (
        {} if caller_event is None else {scope: SimpleNamespace(event=caller_event)}
    )

    event = delivery._wakeup_event(scope, parent, "result prompt")

    assert event.can_be_mentioned() is expected_mention
    assert (event.get_sender_id(), event.get_sender_name()) == expected_sender
