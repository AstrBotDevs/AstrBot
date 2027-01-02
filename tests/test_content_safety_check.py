from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astrbot.core.message.components import Plain, Reply
from astrbot.core.pipeline.content_safety_check.stage import (
    BLOCKED_MESSAGE,
    ContentSafetyCheckStage,
)
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.pipeline.content_safety_check.strategies.strategy import (
    StrategySelector,
)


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

    async for _ in stage.process(event):
        pass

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

    async for _ in stage.process(event, check_text=check_text):
        pass

    assert stopped is expected_stopped


@pytest.mark.asyncio
async def test_blocked_inbound_message_never_reaches_later_stages():
    calls: list[str] = []
    sent = []
    stopped = False

    def stop_event() -> None:
        nonlocal stopped
        stopped = True
        calls.append("stop_event")

    async def send(chain) -> None:
        sent.append(chain)
        calls.append("send")

    event = SimpleNamespace(
        is_at_or_wake_command=True,
        get_message_str=lambda: "blocked text",
        get_messages=list,
        stop_event=stop_event,
        is_stopped=lambda: stopped,
        set_result=lambda result: calls.append("set_result"),
        send=send,
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = SimpleNamespace(
        check=Mock(return_value=(False, "keyword matched"))
    )

    # Mirror PipelineScheduler: a yield while the event is not stopped runs
    # every later stage, including plugins.
    downstream_ran = False
    async for _ in stage.process(event):
        if not event.is_stopped():
            downstream_ran = True

    assert downstream_ran is False
    assert calls == ["stop_event", "send"]
    assert len(sent) == 1
    assert sent[0].chain[0].text == BLOCKED_MESSAGE


@pytest.mark.asyncio
async def test_blocked_model_response_still_yields_refusal_for_respond_stage():
    calls: list[str] = []
    results = []
    stopped = False

    def stop_event() -> None:
        nonlocal stopped
        stopped = True
        calls.append("stop_event")

    def set_result(result) -> None:
        results.append(result)
        calls.append("set_result")

    async def send(chain) -> None:
        calls.append("send")

    event = SimpleNamespace(
        is_at_or_wake_command=True,
        get_message_str=lambda: "user text",
        get_messages=list,
        stop_event=stop_event,
        is_stopped=lambda: stopped,
        set_result=set_result,
        send=send,
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = SimpleNamespace(
        check=Mock(
            side_effect=lambda text: (
                (False, "keyword matched")
                if text == "blocked model response"
                else (True, "")
            )
        )
    )

    async for _ in stage.process(event, check_text="blocked model response"):
        calls.append("downstream")

    assert calls == ["set_result", "downstream", "stop_event"]
    stage.strategy_selector.check.assert_called_once_with("blocked model response")
    assert results[0].chain[0].text == BLOCKED_MESSAGE


@pytest.mark.asyncio
async def test_scheduler_does_not_advance_after_blocked_inbound():
    stopped = False
    later_ran = False

    def stop_event() -> None:
        nonlocal stopped
        stopped = True

    async def send(chain) -> None:
        pass

    event = SimpleNamespace(
        is_at_or_wake_command=True,
        get_message_str=lambda: "blocked text",
        get_messages=list,
        stop_event=stop_event,
        is_stopped=lambda: stopped,
        send=send,
    )
    stage = ContentSafetyCheckStage()
    stage.strategy_selector = SimpleNamespace(
        check=Mock(return_value=(False, "keyword matched"))
    )

    class LaterStage:
        async def process(self, event):
            nonlocal later_ran
            later_ran = True
            yield

    scheduler = PipelineScheduler.__new__(PipelineScheduler)
    scheduler.stages = [stage, LaterStage()]
    await scheduler._process_stages(event)
    assert later_ran is False
