from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.agent.message import (
    AssistantMessageSegment,
    Message,
    TextPart,
    ToolCall,
    ToolCallMessageSegment,
    dump_messages,
    load_messages,
)
from astrbot.core.astr_agent_runtime.history import save_agent_history
from astrbot.core.db.po import Conversation
from astrbot.core.provider.entities import LLMResponse, ProviderRequest, ToolCallsResult
from astrbot.core.provider.provider import Provider


@pytest.mark.parametrize("role", ["_checkpoint", "unknown"])
def test_load_messages_rejects_non_message_roles(role):
    with pytest.raises(ValueError, match="role"):
        load_messages([{"role": role, "content": "invalid"}])


def test_working_messages_round_trip_preserves_temporary_markers():
    history = [
        {"role": "user", "content": "transient", "_no_save": True},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "persisted"},
                {"type": "text", "text": "temporary", "_no_save": True},
            ],
        },
        {"role": "assistant", "content": "ok"},
    ]

    messages = load_messages(history)

    assert messages[0]._no_save is True
    assert messages[1].content[1]._no_save is True
    assert dump_messages(messages, include_temporary=True) == history
    assert dump_messages([message for message in messages if not message._no_save]) == [
        {"role": "user", "content": [{"type": "text", "text": "persisted"}]},
        {"role": "assistant", "content": "ok"},
    ]


@pytest.mark.parametrize("include_temporary", [False, True])
def test_turn_continuation_survives_history_without_provider_metadata(
    include_temporary,
):
    """Retain internal turn boundaries in storage but omit them from API messages."""
    history = [
        {"role": "user", "content": "Actual request"},
        {"role": "user", "content": "Internal notice", "_turn_continuation": True},
        {"role": "assistant", "content": "Done"},
    ]
    messages = load_messages(history)

    assert messages[0]._turn_continuation is False
    assert messages[1]._turn_continuation is True
    assert dump_messages(messages, include_temporary=include_temporary) == history
    expected = [
        {key: value for key, value in item.items() if key != "_turn_continuation"}
        for item in history
    ]
    assert Provider._ensure_message_to_dicts(object(), messages) == expected
    assert Provider._ensure_message_to_dicts(object(), history) == expected
    assert history[1]["_turn_continuation"] is True


def test_dump_messages_filters_temp_content_parts():
    messages = [
        Message(
            role="user",
            content=[
                TextPart(text="persisted"),
                TextPart(text="temporary").mark_as_temp(),
            ],
        ),
        Message(role="assistant", content="ok"),
    ]

    assert dump_messages(messages) == [
        {"role": "user", "content": [{"type": "text", "text": "persisted"}]},
        {"role": "assistant", "content": "ok"},
    ]


def test_content_part_no_save_round_trip_from_dict():
    message = Message.model_validate(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "persisted"},
                {"type": "text", "text": "temporary", "_no_save": True},
            ],
        }
    )

    assert isinstance(message.content, list)
    assert message.content[0]._no_save is False
    assert message.content[1]._no_save is True
    assert dump_messages([message]) == [
        {"role": "user", "content": [{"type": "text", "text": "persisted"}]},
    ]


@pytest.mark.asyncio
async def test_provider_request_assemble_context_preserves_temp_content_part_marker():
    request = ProviderRequest(
        prompt="hello",
        extra_user_content_parts=[TextPart(text="temporary").mark_as_temp()],
    )

    message = Message.model_validate(await request.assemble_context())

    assert isinstance(message.content, list)
    assert message.content[1].text == "temporary"
    assert message.content[1]._no_save is True
    assert dump_messages([message]) == [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
    ]


def test_provider_ensure_message_to_dicts_accepts_models_and_dicts():
    messages = [
        Message(role="user", content="hello"),
        {"role": "assistant", "content": "world"},
    ]

    assert Provider._ensure_message_to_dicts(object(), messages) == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "world"},
    ]


@pytest.mark.asyncio
async def test_failed_llm_response_preserves_input_for_linked_turn_retry():
    writer = SimpleNamespace(turn_id="turn-1", save_history=AsyncMock())
    commit = AsyncMock()
    request = ProviderRequest(
        conversation=Conversation(
            platform_id="webchat",
            user_id="webchat:FriendMessage:test",
            cid="conversation-1",
        )
    )

    await save_agent_history(
        req=request,
        llm_response=LLMResponse(role="err", completion_text="upstream failed"),
        all_messages=[Message(role="user", content="hello")],
        commit=commit,
        writer=writer,
        runner_stats=None,
    )

    writer.save_history.assert_awaited_once_with(
        [
            {"role": "user", "content": "hello"},
        ],
    )
    commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_aborted_response_persists_synthetic_stop_turn():
    conversation_manager = AsyncMock()
    context = SimpleNamespace(conversation_manager=conversation_manager)
    event = SimpleNamespace(
        unified_msg_origin="webchat:FriendMessage:test",
    )
    request = ProviderRequest(
        conversation=Conversation(
            platform_id="webchat",
            user_id="webchat:FriendMessage:test",
            cid="conversation-1",
        )
    )

    await save_agent_history(
        req=request,
        llm_response=LLMResponse(role="assistant", completion_text="Output stopped."),
        all_messages=[
            Message(role="user", content="Explain the result."),
            Message(role="user", content=[TextPart(text="Stop output.")]),
            Message(role="assistant", content=[TextPart(text="Output stopped.")]),
        ],
        commit=lambda history, token_usage: (
            context.conversation_manager.update_conversation(
                event.unified_msg_origin,
                request.conversation.cid,
                history=history,
                token_usage=token_usage,
            )
        ),
        runner_stats=None,
        user_aborted=True,
    )

    conversation_manager.update_conversation.assert_awaited_once_with(
        "webchat:FriendMessage:test",
        "conversation-1",
        history=[
            {"role": "user", "content": "Explain the result."},
            {
                "role": "user",
                "content": [{"type": "text", "text": "Stop output."}],
            },
            {
                "role": "assistant",
                "content": [{"type": "text", "text": "Output stopped."}],
            },
        ],
        token_usage=None,
    )


@pytest.mark.asyncio
async def test_terminal_tool_result_persists_private_history():
    conversation_manager = AsyncMock()
    context = SimpleNamespace(conversation_manager=conversation_manager)
    event = SimpleNamespace(
        unified_msg_origin="qq:GroupMessage:test",
    )
    tool_call = ToolCall(
        id="call-1",
        function=ToolCall.FunctionBody(name="stay_silent", arguments="{}"),
    )
    assistant_message = AssistantMessageSegment(tool_calls=[tool_call])
    tool_message = ToolCallMessageSegment(
        content="The tool has no return value.",
        tool_call_id="call-1",
    )
    request = ProviderRequest(
        conversation=Conversation(
            platform_id="qq",
            user_id="qq:GroupMessage:test",
            cid="conversation-1",
            token_usage=1234,
        ),
        tool_calls_result=ToolCallsResult(
            tool_calls_info=assistant_message,
            tool_calls_result=[tool_message],
        ),
    )

    await save_agent_history(
        req=request,
        llm_response=None,
        all_messages=[
            Message(role="user", content="latest group observation"),
            assistant_message,
            tool_message,
        ],
        commit=lambda history, token_usage: (
            context.conversation_manager.update_conversation(
                event.unified_msg_origin,
                request.conversation.cid,
                history=history,
                token_usage=token_usage,
            )
        ),
        runner_stats=None,
    )

    conversation_manager.update_conversation.assert_awaited_once_with(
        "qq:GroupMessage:test",
        "conversation-1",
        history=[
            {"role": "user", "content": "latest group observation"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "call-1",
                        "function": {
                            "name": "stay_silent",
                            "arguments": "{}",
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "content": "The tool has no return value.",
                "tool_call_id": "call-1",
            },
        ],
        token_usage=1234,
    )


@pytest.mark.asyncio
async def test_terminal_tool_result_with_turn_uses_none_token_usage():
    writer = SimpleNamespace(turn_id="turn-1", save_history=AsyncMock())
    commit = AsyncMock()
    tool_call = ToolCall(
        id="call-1",
        function=ToolCall.FunctionBody(name="stay_silent", arguments="{}"),
    )
    assistant_message = AssistantMessageSegment(tool_calls=[tool_call])
    tool_message = ToolCallMessageSegment(
        content="The tool has no return value.",
        tool_call_id="call-1",
    )
    request = ProviderRequest(
        conversation=Conversation(
            platform_id="qq",
            user_id="qq:GroupMessage:test",
            cid="conversation-1",
            token_usage=1234,
        ),
        tool_calls_result=ToolCallsResult(
            tool_calls_info=assistant_message,
            tool_calls_result=[tool_message],
        ),
    )

    await save_agent_history(
        req=request,
        llm_response=None,
        all_messages=[
            Message(role="user", content="latest group observation"),
            assistant_message,
            tool_message,
        ],
        commit=commit,
        writer=writer,
        runner_stats=None,
    )

    writer.save_history.assert_awaited_once_with(
        [
            {"role": "user", "content": "latest group observation"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "call-1",
                        "function": {
                            "name": "stay_silent",
                            "arguments": "{}",
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "content": "The tool has no return value.",
                "tool_call_id": "call-1",
            },
        ],
    )
    commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_response_without_tool_result_skips_history_save():
    conversation_manager = AsyncMock()
    context = SimpleNamespace(conversation_manager=conversation_manager)
    event = SimpleNamespace(
        unified_msg_origin="qq:GroupMessage:test",
    )
    request = ProviderRequest(
        conversation=Conversation(
            platform_id="qq",
            user_id="qq:GroupMessage:test",
            cid="conversation-1",
        )
    )

    await save_agent_history(
        req=request,
        llm_response=None,
        all_messages=[Message(role="user", content="latest group observation")],
        commit=lambda history, token_usage: (
            context.conversation_manager.update_conversation(
                event.unified_msg_origin,
                request.conversation.cid,
                history=history,
                token_usage=token_usage,
            )
        ),
        runner_stats=None,
    )

    conversation_manager.update_conversation.assert_not_awaited()


def test_begin_dialog_metadata_round_trips_and_never_leaks():
    from astrbot.core.db.conversation import persistent_messages

    raw = [
        {"role": "user", "content": "Ex Q", "_no_save": True, "_is_begin_dialog": True},
        {
            "role": "assistant",
            "content": "Ex A",
            "_no_save": True,
            "_is_begin_dialog": True,
        },
        {"role": "user", "content": "Real", "_is_begin_dialog": False},
    ]
    msgs = load_messages(raw)
    clean = [
        {"role": "user", "content": "Ex Q"},
        {"role": "assistant", "content": "Ex A"},
        {"role": "user", "content": "Real"},
    ]
    assert [m._is_begin_dialog for m in msgs] == [True, True, False]
    assert dump_messages(msgs, include_temporary=True)[:2] == raw[:2]
    assert dump_messages(msgs, include_temporary=False) == clean
    assert Provider._ensure_message_to_dicts(object(), raw) == clean
    assert raw[0]["_is_begin_dialog"] is True and raw[0]["_no_save"] is True
    assert persistent_messages(raw) == [{"role": "user", "content": "Real"}]


@pytest.mark.asyncio
async def test_begin_dialogs_boundary_isolation_across_providers(monkeypatch):
    from unittest.mock import MagicMock

    from google.genai import types as genai_types

    from astrbot.core.agent.context.round_utils import split_into_rounds
    from astrbot.core.agent.message import (
        BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT,
        BEGIN_DIALOGS_BOUNDARY_ODD_ASSISTANT_CONTENT,
        BEGIN_DIALOGS_BOUNDARY_USER_CONTENT,
        BEGIN_DIALOGS_SYSTEM_TAG,
        build_begin_dialogs_boundary,
        isolate_begin_dialogs_messages,
    )
    from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
    from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic
    from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
    from astrbot.core.provider.sources.openai_responses_source import (
        ProviderOpenAIResponses,
    )
    from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
    from astrbot.core.star.context import Context

    def bd(role: str, text: str) -> dict:
        return {
            "role": role,
            "content": text,
            "_no_save": True,
            "_is_begin_dialog": True,
        }

    def alt(roles: list[str]) -> bool:
        return all(a != b for a, b in zip(roles, roles[1:]))

    def make_oai(cls, model: str):
        inst = cls.__new__(cls)
        inst.provider_config = {"id": model, "modalities": ["text"]}
        inst.provider_settings, inst.model_name = {}, model
        inst.client = SimpleNamespace(base_url=SimpleNamespace(host="api.openai.com"))
        return inst

    assert build_begin_dialogs_boundary([]) == []
    plain = [Message(role="user", content="Live only")]
    assert isolate_begin_dialogs_messages(plain, "Sys") == (plain, "Sys")

    even_bd = load_messages([bd("user", "Ex U"), bd("assistant", "Ex A")])
    live = Message(role="user", content="Hi after reset")
    t1_msgs, t1_sys = isolate_begin_dialogs_messages([*even_bd, live], "Base sys")
    t2_msgs, t2_sys = isolate_begin_dialogs_messages(
        [*even_bd, live, Message(role="assistant", content="Hi!"), live], "Base sys"
    )
    assert t1_sys == t2_sys and t1_sys.count(BEGIN_DIALOGS_SYSTEM_TAG) == 1
    assert dump_messages(t1_msgs[:4], include_temporary=True) == dump_messages(
        t2_msgs[:4], include_temporary=True
    )
    assert t1_msgs[2].content == BEGIN_DIALOGS_BOUNDARY_USER_CONTENT
    assert t1_msgs[2]._turn_continuation
    assert t1_msgs[3].content == BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT
    assert len(split_into_rounds(t1_msgs)) == 2
    assert isolate_begin_dialogs_messages(t1_msgs, t1_sys) == (t1_msgs, t1_sys)

    # Context.tool_loop_agent preserves Message._is_begin_dialog into runner.reset().
    runner = ToolLoopAgentRunner()

    async def no_steps(_max_steps):
        for item in ():
            yield item

    monkeypatch.setattr(runner, "step_until_done", no_steps)
    monkeypatch.setattr(
        runner, "get_final_llm_resp", lambda: LLMResponse("assistant", "ok")
    )
    monkeypatch.setattr("astrbot.core.star.context.ToolLoopAgentRunner", lambda: runner)
    prov = MagicMock(spec=Provider, provider_config={"id": "p", "modalities": ["text"]})
    prov.get_model.return_value = "gpt-4o"
    pmgr = SimpleNamespace(get_provider_by_id=AsyncMock(return_value=prov))
    ctx, ev = (
        SimpleNamespace(provider_manager=pmgr),
        SimpleNamespace(unified_msg_origin="t:p:1"),
    )
    await Context.tool_loop_agent(
        ctx,
        event=ev,
        chat_provider_id="p",
        prompt="Task",
        system_prompt="Sub",
        contexts=even_bd,
        agent_context=SimpleNamespace(context=ctx, event=ev),
    )
    assert BEGIN_DIALOGS_SYSTEM_TAG in runner.run_context.messages[0].content
    assert runner.run_context.messages[3].content == BEGIN_DIALOGS_BOUNDARY_USER_CONTENT

    odd_msgs, odd_sys = isolate_begin_dialogs_messages(
        [*load_messages([bd("user", "Odd U")]), live], "Base sys"
    )
    assert odd_msgs[1].role == "assistant"
    assert odd_msgs[1].content == BEGIN_DIALOGS_BOUNDARY_ODD_ASSISTANT_CONTENT

    # Later marked examples after an earlier boundary still get a trailing boundary.
    later_msgs, _ = isolate_begin_dialogs_messages(
        [
            *t1_msgs[:4],
            *load_messages([bd("user", "Ex2"), bd("assistant", "A2")]),
            live,
        ],
        "Base sys",
    )
    assert later_msgs[6].content == BEGIN_DIALOGS_BOUNDARY_USER_CONTENT
    assert later_msgs[7].content == BEGIN_DIALOGS_BOUNDARY_ASSISTANT_CONTENT

    # Both request system_prompt and leading context system preserve Anthropic framing.
    dual_msgs, dual_sys = isolate_begin_dialogs_messages(
        [Message(role="system", content="Ctx sys"), *even_bd, live], "Req sys"
    )
    anth_dual_sys, _ = ProviderAnthropic.__new__(ProviderAnthropic)._prepare_payload(
        Provider._ensure_message_to_dicts(
            object(), [Message(role="system", content=dual_sys), *dual_msgs]
        )
    )
    assert BEGIN_DIALOGS_SYSTEM_TAG in dual_sys
    assert BEGIN_DIALOGS_SYSTEM_TAG in anth_dual_sys

    internal = {"_no_save", "_turn_continuation", "_is_begin_dialog"}
    for msgs, sys_prompt in ((t1_msgs, t1_sys), (odd_msgs, odd_sys)):
        full = [Message(role="system", content=sys_prompt), *msgs]
        oai_p, _ = await make_oai(
            ProviderOpenAIOfficial, "gpt-4o"
        )._prepare_chat_payload(None, contexts=full)
        oai_roles = [m["role"] for m in oai_p["messages"]]
        assert (
            oai_roles[0] == "system"
            and "system" not in oai_roles[1:]
            and alt(oai_roles[1:])
        )
        assert all(not internal.intersection(m) for m in oai_p["messages"])

        resp_p, _ = await make_oai(
            ProviderOpenAIResponses, "gpt-5"
        )._prepare_chat_payload(None, contexts=msgs, system_prompt=sys_prompt)
        assert BEGIN_DIALOGS_SYSTEM_TAG in resp_p["instructions"]
        assert alt([item["role"] for item in resp_p["input"]])

        anth = ProviderAnthropic.__new__(ProviderAnthropic)
        anth_sys, anth_msgs = anth._prepare_payload(anth._ensure_message_to_dicts(full))
        anth_payload = {"messages": anth_msgs}
        anth._sanitize_assistant_messages(anth_payload)
        anth_roles = [m["role"] for m in anth_payload["messages"]]
        assert (
            BEGIN_DIALOGS_SYSTEM_TAG in anth_sys
            and len(anth_roles) == len(msgs)
            and alt(anth_roles)
        )

        gem = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
        gem_contents = await gem._prepare_conversation(
            {
                "model": "gemini-2.5-flash",
                "messages": gem._ensure_message_to_dicts(full),
            }
        )
        gem_roles = [
            "user" if isinstance(c, genai_types.UserContent) else "model"
            for c in gem_contents
        ]
        assert len(gem_roles) == len(msgs) and alt(gem_roles)
