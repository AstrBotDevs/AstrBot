"""Protocol boundaries: typed snapshots, media round trips and presentation."""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from pydantic import ValidationError

from astrbot.core.agent.events import (
    MessageCompleted,
    ReasoningDelta,
    RuntimeEvent,
    RuntimeTokenUsage,
    TextDelta,
    ToolStarted,
    TurnFinished,
    TurnResult,
    WebSearchSources,
)
from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.output import ExtensionOutput, PlainOutput, ReasoningOutput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentSession,
    AgentTurn,
)
from astrbot.core.agent_output import present_turn
from astrbot.core.agent_output_content import chain_from_content, content_from_chain
from astrbot.core.agent_service import AgentService
from astrbot.core.message import components as Comp
from astrbot.core.message.message_event_result import MessageChain


class OutputSession(AgentSession):
    """A deterministic runtime with real independent turn scheduling."""

    async def execute_turn(self, turn):
        payload = ToolStarted(
            execution_id="execution",
            call_id="call",
            name="tool",
            arguments={"nested": {"value": 1}},
        )
        turn.emit(payload)
        payload.arguments["nested"]["value"] = 999
        return TurnResult(
            content=(
                PlainOutput(text="Final"),
                ExtensionOutput(namespace="test", name="nested", value={"value": 1}),
            )
        )

    async def history(self):
        return []


def make_input():
    return AgentInput(permissions=AgentPermissions(), content=[PlainInput(text="Hi")])


@pytest.mark.asyncio
async def test_runtime_events_are_replayable_detached_and_json_serializable():
    session = OutputSession("session", runtime_name="test")
    source = MagicMock(unified_msg_origin="test:FriendMessage:user")
    service = AgentService(context=None, runtimes={})
    turn = await service.start_chat_turn(
        session, make_input(), source, admit=AsyncMock(return_value=True)
    )
    result = await turn.result()  # Execution and settlement need no subscriber.
    first = [event async for event in turn.events()]
    first[1].payload.arguments["nested"]["value"] = 42
    result.content[1].value["value"] = 42
    second = [event async for event in turn.events()]
    assert second[1].payload.arguments == {"nested": {"value": 1}}
    assert (await turn.result()).content[1].value == {"value": 1}
    assert second[-2].type == "output.ready"
    assert second[-2].payload.target_umo == source.unified_msg_origin
    assert [event.event_id for event in first] == [event.event_id for event in second]
    for event in second:
        assert UUID(event.event_id)
        assert event.session.session_id == session.id
        assert event.turn_id == turn.id
        assert event.created_at.utcoffset().total_seconds() == 0
        assert RuntimeEvent.model_validate_json(event.model_dump_json()) == event
    assert second[-1].payload.result == await turn.result()
    with pytest.raises(RuntimeError, match="after turn.finished"):
        turn.emit(TextDelta(message_id="late", part_index=0, text="Late"))


@pytest.mark.asyncio
async def test_delta_batches_preserve_boundaries_and_drain_during_silence():
    """Live readers and late subscribers must see the same journal."""
    session = OutputSession("session", runtime_name="test")
    turn = AgentTurn(session, make_input())
    stream = turn.events()
    for text in "123456789abcdefg!":
        turn.emit(ReasoningDelta(message_id="m", part_index=0, text=text))
    for text in "abcdefghijk":
        turn.emit(TextDelta(message_id="m", part_index=0, text=text))
    # No further provider output is required for the buffered tail to arrive.
    async with asyncio.timeout(1):
        head = [await anext(stream) for _ in range(6)]
    assert [event.payload.text for event in head[:3]] == ["1", "23456789abcdefg", "!"]
    assert [event.payload.text for event in head[3:]] == ["a", "bcdefghij", "k"]

    # A repeated flush after the timer drained the tail must be a no-op.
    turn._deltas.finish()

    # A slow provider's next delta also starts a new batch immediately.
    await asyncio.sleep(0.08)
    for delta, message, part in (
        (TextDelta, "m", 0),
        (TextDelta, "m", 1),
        (TextDelta, "n", 1),
        (ReasoningDelta, "n", 1),
    ):
        for text in "xy":
            turn.emit(delta(message_id=message, part_index=part, text=text))
    explicit = TextDelta(type="text.delta", message_id="z", part_index=0, text="z")
    turn.emit(explicit)
    turn.emit(TurnFinished(result=TurnResult()))
    tail = [event async for event in stream]
    assert [event.payload.text for event in tail[:-1]] == list("xy" * 4 + "z")
    assert "type" not in head[0].payload.model_fields_set
    assert tail[-2].payload.model_fields_set == explicit.model_fields_set
    replay = [event async for event in turn.events()]
    assert head + tail == replay
    for _ in range(2):
        with pytest.raises(RuntimeError, match="Cannot publish after turn.finished"):
            turn.emit(explicit)
    for live, recorded in zip(head + tail, replay, strict=True):
        assert live.payload is not recorded.payload
        assert live.session is not recorded.session


def test_usage_distinguishes_unknown_zero_and_cache_subset():
    assert RuntimeTokenUsage().total_tokens is None
    usage = RuntimeTokenUsage(input_tokens=0, output_tokens=0, cached_input_tokens=0)
    assert usage.total_tokens == 0
    assert (
        RuntimeTokenUsage(
            input_tokens=10, output_tokens=2, cached_input_tokens=8
        ).total_tokens
        == 12
    )
    with pytest.raises(ValidationError):
        RuntimeTokenUsage(input_tokens=-1)
    with pytest.raises(ValidationError):
        ExtensionOutput(namespace="test", name="object", value=object())


@pytest.mark.parametrize(
    "component",
    [
        Comp.Plain("text"),
        Comp.Image(file="https://example.com/image.png"),
        Comp.File(name="report.pdf", file="/tmp/report.pdf"),
        Comp.Record(file="base64://YXVkaW8="),
        Comp.Video(file="/tmp/video.mp4"),
        Comp.At(qq="user"),
        Comp.Json(data={"html": "<div>GenUI</div>"}),
        Comp.Node(
            content=[Comp.Plain("Forwarded"), Comp.At(qq="user")],
            name="Author",
            uin="1",
        ),
    ],
)
def test_platform_content_round_trip_without_io(component):
    restored = chain_from_content(content_from_chain(MessageChain(chain=[component])))
    assert restored.chain[0].dict() == component.dict()


def test_unknown_extensions_fail_explicitly_at_presentation_boundary():
    content = (
        ExtensionOutput(namespace="vendor.example", name="unknown", value={"key": 1}),
    )
    assert content[0].value == {"key": 1}
    with pytest.raises(ValueError, match="Unsupported output extension"):
        chain_from_content(content)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("reasoning_only_delta", [False, True])
async def test_message_snapshot_does_not_repeat_deltas_or_hide_unstreamed_text(
    streaming, reasoning_only_delta
):
    class MessageSession(OutputSession):
        async def execute_turn(self, turn):
            turn.emit(ReasoningDelta(message_id="reply", part_index=0, text="Thinking"))
            if not reasoning_only_delta:
                turn.emit(TextDelta(message_id="reply", part_index=1, text="Reply"))
            turn.emit(
                MessageCompleted(
                    message_id="reply",
                    content=(
                        ReasoningOutput(text="Thinking"),
                        PlainOutput(text="Reply"),
                    ),
                )
            )
            return TurnResult(content=(PlainOutput(text="Reply"),))

    session = MessageSession("session", runtime_name="test")
    turn = await session.run_turn(make_input())
    event = MagicMock()
    event.get_platform_name.return_value = "test"
    chains = [
        chain
        async for chain in present_turn(
            turn, event=event, streaming=streaming, show_reasoning=True
        )
    ]
    assert [
        chain.get_plain_text() for chain in chains if chain.type != "reasoning"
    ] == ["Reply"]
    assert [
        chain.get_plain_text() for chain in chains if chain.type == "reasoning"
    ] == (["Thinking"] if streaming else [])


@pytest.mark.asyncio
async def test_cancelled_turn_retains_already_reported_usage():
    """Cancelling later work cannot erase charges from a completed request."""
    from astrbot.core.agent.events import ExecutionMetrics, TurnUsage, UsageUpdated

    entered = asyncio.Event()
    usage = TurnUsage(
        source="requests",
        complete=False,
        tokens=RuntimeTokenUsage(input_tokens=12, output_tokens=3),
    )

    class ChargedSession(OutputSession):
        async def execute_turn(self, turn):
            turn.emit(UsageUpdated(usage=usage, metrics=ExecutionMetrics(steps=1)))
            for text in ("First", " last"):
                turn.emit(TextDelta(message_id="m", part_index=0, text=text))
            entered.set()
            await asyncio.Event().wait()
            return TurnResult()

    session = ChargedSession("session", runtime_name="test")
    turn = await session.run_turn(make_input())
    await entered.wait()
    await turn.cancel()
    result = await turn.result()
    assert result.status == "cancelled"
    assert result.usage == usage
    assert result.metrics.steps == 1
    events = [event async for event in turn.events()]
    assert sum(event.type == "turn.finished" for event in events) == 1
    assert events[-2].payload.text == " last"
    assert events[-1].payload.result == result


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("platform", ["webchat", "test"])
@pytest.mark.parametrize(
    "code", ["noProvider", "provider_error", "unknown_runtime_error"]
)
async def test_failed_turn_preserves_error_identity_and_partial_reply(
    streaming, platform, code
):
    from astrbot.core.agent.events import RuntimeErrorInfo
    from astrbot.core.llm_error_messages import set_llm_error_message

    class FailedSession(OutputSession):
        async def execute_turn(self, turn):
            turn.emit(
                MessageCompleted(
                    message_id="partial", content=(PlainOutput(text="Partial reply"),)
                )
            )
            return TurnResult(
                status="failed",
                error=RuntimeErrorInfo(
                    code="runtime_error" if code == "noProvider" else code,
                    message="Failure detail",
                ),
            )

    session = FailedSession("session", runtime_name="test")
    event = MagicMock()
    extras = {"locale": "en-US"}
    event.get_extra.side_effect = extras.get
    event.set_extra.side_effect = extras.__setitem__
    event.get_platform_name.return_value = platform
    if code == "noProvider":
        set_llm_error_message(event, code)
    turn = await session.run_turn(make_input())
    chains = [
        chain async for chain in present_turn(turn, event=event, streaming=streaming)
    ]
    assert chains[0].get_plain_text() == "Partial reply"
    assert len(chains) == 2
    if platform == "webchat":
        assert chains[-1].type == "chatui_error"
        assert chains[-1].chain[0].data["code"] == code
        assert "Failure detail" in chains[-1].chain[0].data["message"]
    else:
        assert chains[-1].type is None
        assert "Failure detail" in chains[-1].get_plain_text()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "emit_output"),
    [("webchat", True), ("telegram", True), ("webchat", False)],
)
async def test_present_turn_forwards_web_search_sources_only_to_webchat(
    platform, emit_output
):
    sources = ({"index": "1", "url": "https://x.ai/news", "title": "xAI News"},)

    class SearchSession(OutputSession):
        async def execute_turn(self, turn):
            turn.emit(WebSearchSources(sources=sources))
            turn.emit(
                MessageCompleted(
                    message_id="reply",
                    content=(PlainOutput(text="Answer"),),
                )
            )
            return TurnResult(content=(PlainOutput(text="Answer"),))

    session = SearchSession("session", runtime_name="test")
    event = MagicMock()
    event.get_platform_name.return_value = platform
    event.send = AsyncMock()
    turn = await session.run_turn(make_input())

    chains = [
        chain
        async for chain in present_turn(
            turn, event=event, streaming=False, emit_output=emit_output
        )
    ]

    assert [chain.get_plain_text() for chain in chains] == (
        ["Answer"] if emit_output else []
    )
    if platform == "webchat" and emit_output:
        event.send.assert_awaited_once()
        sent_chain = event.send.await_args.args[0]
        assert sent_chain.type == "web_search_sources"
        assert sent_chain.chain[0].data == {"sources": list(sources)}
    else:
        event.send.assert_not_awaited()
