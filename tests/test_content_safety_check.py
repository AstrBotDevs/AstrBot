from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astrbot.core.message.components import Plain, Reply
from astrbot.core.pipeline.content_safety_check.stage import ContentSafetyCheckStage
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


class _FakeEvent:
    def __init__(self, text: str = "", *, is_at_or_wake_command: bool = False):
        self._text = text
        self.is_at_or_wake_command = is_at_or_wake_command
        self._result = None
        self._force_stopped = False
        self.sent: list = []
        self.plugins_name = None

    def get_message_str(self) -> str:
        return self._text

    def get_messages(self) -> list:
        return []

    def get_result(self):
        return self._result

    def set_result(self, result) -> None:
        self._result = result

    def clear_result(self) -> None:
        self._result = None

    def stop_event(self) -> None:
        from astrbot.core.message.message_event_result import MessageEventResult

        self._force_stopped = True
        if self._result is None:
            self.set_result(MessageEventResult().stop_event())
        else:
            self._result.stop_event()

    def is_stopped(self) -> bool:
        if self._force_stopped:
            return True
        if self._result is None:
            return False
        return self._result.is_stopped()

    async def send(self, message) -> None:
        self.sent.append(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("is_wake", [True, False])
async def test_inbound_content_safety_block_halts_downstream_stages(is_wake: bool):
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    safety_stage = ContentSafetyCheckStage()
    safety_stage.strategy_selector = StrategySelector(
        {
            "internal_keywords": {"enable": True, "extra_keywords": ["forbidden"]},
            "baidu_aip": {"enable": False},
        }
    )

    downstream_called = False

    class _DownstreamStage:
        async def process(self, event):
            nonlocal downstream_called
            downstream_called = True
            yield

    scheduler = PipelineScheduler.__new__(PipelineScheduler)
    scheduler.stages = [safety_stage, _DownstreamStage()]

    event = _FakeEvent("contains forbidden word", is_at_or_wake_command=is_wake)
    await scheduler._process_stages(event)

    assert event.is_stopped() is True
    assert downstream_called is False
    if is_wake:
        assert len(event.sent) == 1
        assert "blocked" in event.sent[0].get_plain_text()
    else:
        assert event.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("is_wake", [True, False])
async def test_outbound_content_safety_block_suppresses_hooks_and_respond(
    monkeypatch, is_wake: bool
):
    from astrbot.core.message.message_event_result import (
        MessageEventResult,
        ResultContentType,
    )
    from astrbot.core.pipeline.result_decorate import stage as decorate_mod
    from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    safety_stage = ContentSafetyCheckStage()
    safety_stage.strategy_selector = StrategySelector(
        {
            "internal_keywords": {"enable": True, "extra_keywords": ["unsafe_reply"]},
            "baidu_aip": {"enable": False},
        }
    )

    decorate_stage = ResultDecorateStage()
    decorate_stage.content_safe_check_reply = True
    decorate_stage.content_safe_check_stage = safety_stage
    decorate_stage.reply_prefix = ""

    hook_called = False

    def fake_get_handlers(*args, **kwargs):
        nonlocal hook_called
        hook_called = True
        return []

    monkeypatch.setattr(
        decorate_mod.star_handlers_registry,
        "get_handlers_by_event_type",
        fake_get_handlers,
    )

    respond_called = False

    class _RespondStage:
        async def process(self, event):
            nonlocal respond_called
            respond_called = True

    scheduler = PipelineScheduler.__new__(PipelineScheduler)
    scheduler.stages = [decorate_stage, _RespondStage()]

    event = _FakeEvent("hello", is_at_or_wake_command=is_wake)
    event.set_result(
        MessageEventResult(
            chain=[Plain("this is unsafe_reply text")],
            result_content_type=ResultContentType.LLM_RESULT,
        )
    )
    await scheduler._process_stages(event)

    assert event.is_stopped() is True
    assert hook_called is False
    assert respond_called is False
    if is_wake:
        assert len(event.sent) == 1
        assert "blocked" in event.sent[0].get_plain_text()
    else:
        assert event.sent == []


@pytest.mark.asyncio
async def test_scheduler_stops_on_unyielding_asyncgen_but_delivers_yielded_stopped_result():
    from astrbot.core.message.message_event_result import MessageEventResult
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    # Case 1: AsyncGenerator stage stops event without yielding (e.g. on_decorating_result)
    respond_called = False

    class _SuppressingStage:
        async def process(self, event):
            event.stop_event()
            return
            yield  # pragma: no cover

    class _RespondStage:
        async def process(self, event):
            nonlocal respond_called
            respond_called = True

    scheduler = PipelineScheduler.__new__(PipelineScheduler)
    scheduler.stages = [_SuppressingStage(), _RespondStage()]
    event1 = _FakeEvent("hi")
    event1.set_result(MessageEventResult().message("suppressed"))
    await scheduler._process_stages(event1)
    assert respond_called is False

    # Case 2: Plugin yields a stopped result from ProcessStage — RespondStage must still deliver it
    delivered: list[str] = []

    class _PluginProcessStage:
        async def process(self, event):
            event.set_result(MessageEventResult().message("plugin reply").stop_event())
            yield

    class _RecordingRespondStage:
        async def process(self, event):
            res = event.get_result()
            if res:
                delivered.append(res.get_plain_text())

    scheduler2 = PipelineScheduler.__new__(PipelineScheduler)
    scheduler2.stages = [_PluginProcessStage(), _RecordingRespondStage()]
    event2 = _FakeEvent("hi")
    await scheduler2._process_stages(event2)
    assert delivered == ["plugin reply"]
