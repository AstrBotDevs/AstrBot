from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.message.components import Plain, Reply
from astrbot.core.pipeline.content_safety_check.stage import ContentSafetyCheckStage
from astrbot.core.pipeline.content_safety_check.strategies.strategy import (
    StrategySelector,
)
from astrbot.core.pipeline.scheduler import PipelineScheduler


@pytest.mark.asyncio
async def test_content_safety_checks_combined_message_text_once():
    event = SimpleNamespace(
        is_at_or_wake_command=False,
        get_message_str=lambda: "current message",
        get_messages=lambda: [Reply(id="1", message_str="quoted message")],
        stop_event=Mock(),
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = SimpleNamespace(check=Mock(return_value=(True, "")))

    await stage.process(event)

    stage.strategy_selector.check.assert_called_once_with(
        "current message\nquoted message"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "keyword", "check_text", "expected_stopped"),
    [
        (
            Reply(id="1", message_str="引用中包含淀粉砖"),
            "淀粉砖",
            None,
            True,
        ),
        (
            Reply(id="1", message_str="", chain=[Plain("引用中包含淀粉砖")]),
            "淀粉砖",
            None,
            True,
        ),
        (
            Reply(id="1", message_str="引用中包含淀粉砖"),
            "^你说呢\n引用中包含淀粉砖$",
            None,
            True,
        ),
        (
            Reply(id="1", message_str="引用中包含淀粉砖"),
            "淀粉砖",
            "",
            False,
        ),
    ],
)
async def test_content_safety_checks_quoted_text_only_for_inbound_messages(
    reply: Reply,
    keyword: str,
    check_text: str | None,
    expected_stopped: bool,
):
    stopped = False

    def stop_event() -> None:
        nonlocal stopped
        stopped = True

    event = SimpleNamespace(
        is_at_or_wake_command=False,
        get_message_str=lambda: "你说呢",
        get_messages=lambda: [reply],
        stop_event=stop_event,
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = StrategySelector(
        {
            "internal_keywords": {
                "enable": True,
                "extra_keywords": [keyword],
            },
            "baidu_aip": {"enable": False},
        }
    )

    if check_text is None:
        await stage.process(event)
    else:
        async for _ in stage.process_response(event, check_text):
            pass

    assert stopped is expected_stopped


@pytest.mark.asyncio
async def test_blocked_input_is_refused_without_reaching_later_stages():
    stopped = False

    def stop_event() -> None:
        nonlocal stopped
        stopped = True

    event = SimpleNamespace(
        is_at_or_wake_command=True,
        get_message_str=lambda: "blocked input",
        get_messages=lambda: [],
        set_result=Mock(),
        stop_event=stop_event,
        is_stopped=lambda: stopped,
        send=AsyncMock(),
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = SimpleNamespace(check=Mock(return_value=(False, "")))
    downstream = SimpleNamespace(process=AsyncMock())
    scheduler = PipelineScheduler(Mock())
    scheduler.stages = [stage, downstream]

    await scheduler._process_stages(event)

    downstream.process.assert_not_called()
    event.send.assert_awaited_once()
    assert stopped
