"""Regression: delegated subagents must not be wired to MainAgentHooks.

The native runner is shared by main and delegated requests. When the context is
a SubAgentContext marked ``is_subagent``, the runner must use EmptyAgentHooks so
subagent lifecycle/tool/reasoning events are not broadcast with the caller's
main event, and the main event result/reasoning extras are not mutated.

The second layer guards ``MainAgentHooks`` itself, so alternative construction
paths (for example a plugin calling the hooks directly) cannot bypass the
isolation and mutate the caller's event.
"""
from types import SimpleNamespace

import pytest

import astrbot.core.astr_agent_runtime.execution as execution
from astrbot.core.astr_agent_runtime import hooks as hooks_module
from astrbot.core.astr_agent_runtime.hooks import EmptyAgentHooks, MainAgentHooks
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.provider.entities import LLMResponse


class _FakeRunner:
    async def reset(self, **kwargs):
        self.kwargs = kwargs
        self.run_context = None


class _FakeProvider:
    provider_config = {"max_context_tokens": 8192}

    def get_model(self):
        return "fake-model"


def _config():
    return SimpleNamespace(
        fallback_max_context_tokens=8192,
        context_limit_reached_strategy="truncate",
        tool_call_timeout=120,
        streaming_response=False,
        llm_compress_instruction=None,
        llm_compress_keep_recent_ratio=0.15,
        llm_compress_provider_id=None,
        dequeue_context_length=20,
        max_context_length=100,
        tool_schema_mode="default",
        request_max_retries=1,
        fallback_provider_ids=[],
    )


def _request():
    return SimpleNamespace(func_tool=None, conversation=None, prompt="hi")


def _context(is_subagent: bool):
    # AstrAgentContext is a pydantic dataclass that validates real Context /
    # AstrMessageEvent instances, so bypass its constructor for lightweight
    # unit fakes.
    ctx = object.__new__(SubAgentContext)
    ctx.__dict__.update(
        {
            "context": SimpleNamespace(),
            "event": SimpleNamespace(unified_msg_origin="fake:FriendMessage:u1"),
            "extra": {},
            "permissions": None,
            "plugin_tools": None,
            "plugin_skills": None,
            "agent_session": None,
            "_runtime": None,
            "send_to_user": True,
            "_output_turn": None,
            "subagent_scope": None,
            "delegable_tools": None,
            "is_subagent": is_subagent,
        }
    )
    return ctx


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "is_subagent,expected", [(True, EmptyAgentHooks), (False, MainAgentHooks)]
)
async def test_runner_hooks_respect_subagent_flag(monkeypatch, is_subagent, expected):
    from astrbot.core.astr_agent_runtime.main_agent import providers as provider_module

    async def _no_compression(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        provider_module, "resolve_compression_provider", _no_compression
    )
    monkeypatch.setattr(execution, "AgentRunner", _FakeRunner)

    runner = await execution.create_native_runner(
        context=SimpleNamespace(),
        provider=_FakeProvider(),
        request=_request(),
        config=_config(),
        agent_context=_context(is_subagent),
    )

    assert isinstance(runner.kwargs["agent_hooks"], expected)


# --- second layer: MainAgentHooks must refuse subagent runs -------------------


class _FakeEvent:
    def __init__(self) -> None:
        self.result = "PENDING_MAIN_RESULT"
        self.extra: dict = {}
        self.clear_calls = 0

    def set_extra(self, key, value) -> None:
        self.extra[key] = value

    def clear_result(self) -> None:
        self.clear_calls += 1
        self.result = ""

    def get_result(self) -> str:
        return self.result


def _run_context(is_subagent: bool):
    event = _FakeEvent()
    context = SimpleNamespace(event=event, is_subagent=is_subagent)
    return SimpleNamespace(context=context), event


@pytest.fixture
def recorded_hooks(monkeypatch):
    calls: list = []

    async def _record(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(hooks_module, "call_event_hook", _record)
    return calls


@pytest.mark.asyncio
async def test_main_hooks_are_noop_for_subagent_run(recorded_hooks):
    run_context, event = _run_context(is_subagent=True)
    hooks = MainAgentHooks(None, context_observer=None)
    response = LLMResponse(role="assistant", completion_text="x")
    response.reasoning_content = "SECRET_REASONING_FROM_SUBAGENT"

    await hooks.on_agent_begin(run_context)
    await hooks.on_llm_response(run_context, response)
    await hooks.on_tool_start(run_context, None, {})
    await hooks.on_tool_end(run_context, None, {}, None)
    await hooks.on_agent_done(run_context, response)

    assert recorded_hooks == []
    assert event.clear_calls == 0
    assert event.get_result() == "PENDING_MAIN_RESULT"
    assert "_llm_reasoning_content" not in event.extra


@pytest.mark.asyncio
async def test_main_hooks_stay_active_for_main_run(recorded_hooks):
    run_context, event = _run_context(is_subagent=False)
    hooks = MainAgentHooks(None, context_observer=None)
    response = LLMResponse(role="assistant", completion_text="x")
    response.reasoning_content = "MAIN_REASONING"

    await hooks.on_agent_begin(run_context)
    await hooks.on_llm_response(run_context, response)
    await hooks.on_tool_start(run_context, None, {})
    await hooks.on_tool_end(run_context, None, {}, None)
    await hooks.on_agent_done(run_context, response)

    assert len(recorded_hooks) == 5
    assert event.clear_calls == 1
    assert event.extra["_llm_reasoning_content"] == "MAIN_REASONING"


@pytest.mark.asyncio
async def test_shared_event_survives_concurrent_subagent_misuse(recorded_hooks):
    """Issue #11731 in one test: a subagent sharing the live caller event must
    not wipe the reply the main agent is still assembling.
    """
    event = _FakeEvent()
    event.set_extra("_llm_reasoning_content", "MAIN_REASONING")
    hooks = MainAgentHooks(None, context_observer=None)
    subagent_run, _ = _run_context(is_subagent=True)
    subagent_run.context.event = event
    response = LLMResponse(role="assistant", completion_text="x")
    response.reasoning_content = "SUBAGENT_REASONING"

    await hooks.on_agent_begin(subagent_run)
    await hooks.on_llm_response(subagent_run, response)
    await hooks.on_tool_start(subagent_run, None, {})
    await hooks.on_tool_end(subagent_run, None, {}, None)
    await hooks.on_agent_done(subagent_run, response)

    assert event.get_result() == "PENDING_MAIN_RESULT"
    assert event.extra["_llm_reasoning_content"] == "MAIN_REASONING"
    assert event.clear_calls == 0
    assert recorded_hooks == []
