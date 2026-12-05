from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.message.components import Image, Plain, Record, Reply
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.process_stage.method.agent_sub_stages import third_party
from astrbot.core.provider.entities import LLMResponse


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runner_type", "runner_class_name", "config_key"),
    [
        ("dify", "DifyAgentRunner", "dify_api_key"),
        ("coze", "CozeAgentRunner", "coze_api_key"),
        ("dashscope", "DashscopeAgentRunner", "dashscope_api_key"),
        ("deerflow", "DeerFlowAgentRunner", "deerflow_api_key"),
    ],
)
async def test_third_party_runner_receives_inline_profile_config(
    monkeypatch: pytest.MonkeyPatch,
    runner_type: str,
    runner_class_name: str,
    config_key: str,
):
    inline_config = {config_key: "inline-secret"}
    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.get_final_llm_resp.return_value = LLMResponse(
        role="assistant",
        result_chain=MessageChain().message("done"),
    )
    runner.close = AsyncMock()

    async def step_until_done(max_step: int = 30):
        _ = max_step
        if False:
            yield None

    runner.step_until_done = step_until_done
    runner_factory_calls = []

    class RunnerFactory:
        @classmethod
        def __class_getitem__(cls, item):
            _ = item
            return cls

        def __new__(cls):
            runner_factory_calls.append(True)
            return runner

    monkeypatch.setattr(third_party, runner_class_name, RunnerFactory)
    monkeypatch.setattr(
        third_party, "AstrAgentContext", MagicMock(return_value=object())
    )
    monkeypatch.setattr(
        third_party, "AgentContextWrapper", MagicMock(return_value=object())
    )
    monkeypatch.setattr(third_party, "call_event_hook", AsyncMock(return_value=False))
    monkeypatch.setattr(third_party.Metric, "upload", AsyncMock(return_value=None))

    config = {
        "agent": {"runtime": runner_type, "config": inline_config},
        "provider_settings": {
            "streaming_response": False,
            "unsupported_streaming_strategy": "turn_off",
            "third_party_stream_consumption_close_timeout_sec": 30,
        },
    }
    stage = third_party.ThirdPartyAgentSubStage()
    await stage.initialize(
        SimpleNamespace(
            astrbot_config=config,
            plugin_manager=SimpleNamespace(
                context=SimpleNamespace(
                    conversation_manager=MagicMock(),
                    persona_manager=MagicMock(),
                )
            ),
        )
    )
    stage._resolve_persona_custom_error_message = AsyncMock(return_value=None)
    inline_config = {**inline_config, "persona_id": "session-persona"}
    stage.ctx.astrbot_config = {
        **config,
        "agent": {"runtime": runner_type, "config": inline_config},
    }
    event = MagicMock()
    event.message_str = "hello"
    event.unified_msg_origin = "webchat:FriendMessage:test"
    event.message_obj.message = [
        Reply(id="quoted", sender_nickname="Alice", chain=[Plain("Tomorrow at ten.")])
    ]
    event.platform_meta.support_streaming_message = True
    event.get_extra.return_value = None

    results = [item async for item in stage.process(event, "")]

    assert results == [None]
    assert runner.reset.await_args.kwargs["provider_config"] is inline_config
    assert runner.reset.await_args.kwargs["request"].prompt == (
        "hello\n\n<Quoted Message>\n(Alice): Tomorrow at ten.\n</Quoted Message>"
    )
    assert "persona_id" not in config["agent"]["config"]
    assert runner_factory_calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("component", "patch_method", "request_attr"),
    [
        (Record, "convert_to_file_path", "audio_urls"),
        (Image, "convert_to_base64", "image_urls"),
    ],
)
async def test_third_party_skips_unavailable_attachment(
    monkeypatch: pytest.MonkeyPatch,
    component,
    patch_method: str,
    request_attr: str,
):
    """An unresolvable attachment must not abort the third-party request."""
    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.get_final_llm_resp.return_value = LLMResponse(
        role="assistant",
        result_chain=MessageChain().message("done"),
    )
    runner.close = AsyncMock()

    async def step_until_done(max_step: int = 30):
        _ = max_step
        if False:
            yield None

    runner.step_until_done = step_until_done

    class RunnerFactory:
        @classmethod
        def __class_getitem__(cls, item):
            _ = item
            return cls

        def __new__(cls):
            return runner

    monkeypatch.setattr(third_party, "DifyAgentRunner", RunnerFactory)
    monkeypatch.setattr(
        third_party, "AstrAgentContext", MagicMock(return_value=object())
    )
    monkeypatch.setattr(
        third_party, "AgentContextWrapper", MagicMock(return_value=object())
    )
    monkeypatch.setattr(third_party, "call_event_hook", AsyncMock(return_value=False))
    monkeypatch.setattr(third_party.Metric, "upload", AsyncMock(return_value=None))

    async def unavailable(self):
        raise ValueError("No valid file or URL provided")

    monkeypatch.setattr(component, patch_method, unavailable)

    config = {
        "agent": {"runtime": "dify", "config": {"dify_api_key": "k"}},
        "provider_settings": {
            "streaming_response": False,
            "unsupported_streaming_strategy": "turn_off",
            "third_party_stream_consumption_close_timeout_sec": 30,
        },
    }
    stage = third_party.ThirdPartyAgentSubStage()
    await stage.initialize(
        SimpleNamespace(
            astrbot_config=config,
            plugin_manager=SimpleNamespace(
                context=SimpleNamespace(
                    conversation_manager=MagicMock(),
                    persona_manager=MagicMock(),
                )
            ),
        )
    )
    stage._resolve_persona_custom_error_message = AsyncMock(return_value=None)

    event = MagicMock()
    event.message_str = "hello"
    event.unified_msg_origin = "webchat:FriendMessage:test"
    event.message_obj.message = [component(file="")]
    event.platform_meta.support_streaming_message = True
    event.get_extra.return_value = None

    results = [item async for item in stage.process(event, "")]

    assert results == [None]
    request = runner.reset.await_args.kwargs["request"]
    assert getattr(request, request_attr) == []
    assert request.prompt == "hello"


@pytest.mark.asyncio
async def test_third_party_streaming_closes_unconsumed_stream_and_runner_on_pre_respond_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """Pre-RespondStage failures must close the unconsumed stream and runner immediately."""
    import asyncio
    import inspect

    from astrbot.core.pipeline import scheduler as scheduler_module

    runner = MagicMock()
    runner.reset = AsyncMock()
    runner.done.return_value = False
    runner.get_final_llm_resp.return_value = None
    runner.close = AsyncMock()

    async def step_until_done(max_step: int = 30):
        _ = max_step
        if False:
            yield None

    runner.step_until_done = step_until_done

    class RunnerFactory:
        @classmethod
        def __class_getitem__(cls, item):
            _ = item
            return cls

        def __new__(cls):
            return runner

    watchdog_tasks: list[asyncio.Task[None]] = []
    original_start_watchdog = third_party._start_stream_watchdog

    def track_watchdog(**kwargs):
        task = original_start_watchdog(**kwargs)
        watchdog_tasks.append(task)
        return task

    monkeypatch.setattr(third_party, "DifyAgentRunner", RunnerFactory)
    monkeypatch.setattr(
        third_party, "AstrAgentContext", MagicMock(return_value=object())
    )
    monkeypatch.setattr(
        third_party, "AgentContextWrapper", MagicMock(return_value=object())
    )
    monkeypatch.setattr(third_party, "call_event_hook", AsyncMock(return_value=False))
    monkeypatch.setattr(third_party.Metric, "upload", AsyncMock(return_value=None))
    monkeypatch.setattr(third_party, "_start_stream_watchdog", track_watchdog)

    config = {
        "agent": {"runtime": "dify", "config": {"dify_api_key": "k"}},
        "provider_settings": {
            "streaming_response": True,
            "unsupported_streaming_strategy": "turn_off",
            "third_party_stream_consumption_close_timeout_sec": 30,
        },
    }
    stage = third_party.ThirdPartyAgentSubStage()
    await stage.initialize(
        SimpleNamespace(
            astrbot_config=config,
            plugin_manager=SimpleNamespace(
                context=SimpleNamespace(
                    conversation_manager=MagicMock(),
                    persona_manager=MagicMock(),
                )
            ),
        )
    )
    stage._resolve_persona_custom_error_message = AsyncMock(return_value=None)

    captured_result = {}
    event = MagicMock()
    event.message_str = "hello"
    event.unified_msg_origin = "webchat:FriendMessage:test"
    event.message_obj.message = []
    event.platform_meta.support_streaming_message = True
    event.get_extra.return_value = None
    event.is_stopped.return_value = False
    event.set_result.side_effect = lambda res: captured_result.setdefault("res", res)

    class _ThirdPartyStageAdapter:
        async def process(self, ev):
            async with third_party.aclosing(stage.process(ev, "")) as gen:
                async for _ in gen:
                    yield

    async def failing_decorate_stage(_ev):
        raise RuntimeError("pre-respond decorate failure")

    scheduler = object.__new__(scheduler_module.PipelineScheduler)
    scheduler.stages = [
        _ThirdPartyStageAdapter(),
        SimpleNamespace(process=failing_decorate_stage),
    ]

    with pytest.raises(RuntimeError, match="pre-respond decorate failure"):
        await scheduler._process_stages(event)

    assert "res" in captured_result
    stream = captured_result["res"].async_stream
    assert stream is not None
    assert inspect.getasyncgenstate(stream) == inspect.AGEN_CLOSED
    assert runner.close.await_count == 1
    assert len(watchdog_tasks) == 1
    await asyncio.sleep(0)
    assert watchdog_tasks[0].cancelled() or watchdog_tasks[0].done()
