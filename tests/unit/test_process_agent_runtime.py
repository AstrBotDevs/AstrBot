"""Exercise a registered runtime across a real process boundary without IM."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from astrbot.core.agent.events import (
    AgentSessionRef,
    RuntimeExecutionError,
    TextDelta,
    TurnFinished,
    TurnResult,
    TurnStatus,
)
from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentRuntime,
    AgentSession,
    AgentTurn,
)
from astrbot.core.agent_chat import bind_chat_event
from astrbot.core.agent_service import AgentService
from astrbot.core.platform.astr_message_event import current_message_event

# Complete the first reply, then exit mid-reply on the same connection.
_CHILD = """
import json
import sys

for index, line in enumerate(sys.stdin):
    print(json.dumps({"text": "echo: " + json.loads(line)["text"]}))
    if index:
        break
    print(json.dumps({"done": True}))
"""


class _ProcessSession(AgentSession):
    process: asyncio.subprocess.Process

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        """Exchange JSON lines with the child until a reply is complete.

        Args:
            turn: Active turn carrying a single text component.

        Returns:
            The child's completed reply.

        Raises:
            RuntimeExecutionError: If the child exits before marking the reply done.
        """
        assert current_message_event.get() is None
        assert not hasattr(turn, "host")
        reader, writer = self.process.stdout, self.process.stdin
        assert reader and writer and turn.input.content
        writer.write(turn.input.content[0].model_dump_json().encode() + b"\n")
        await writer.drain()
        text = ""
        while line := await reader.readline():
            message = json.loads(line)
            if message.get("done"):
                return TurnResult(content=(PlainOutput(text=text),))
            text += message["text"]
            turn.emit(TextDelta(message_id=turn.id, part_index=0, text=message["text"]))
        raise RuntimeExecutionError(
            "disconnected", "Child exited before reply completion"
        )

    async def history(self) -> list[dict]:
        """Return an empty history for this transient process."""
        return []

    async def close(self) -> None:
        """Signal EOF and reap the child even if the test failed mid-turn."""
        await super().close()
        assert self.process.stdin
        self.process.stdin.close()
        await self.process.wait()


class _ProcessRuntime(AgentRuntime):
    session: _ProcessSession | None = None

    async def open_session(self, *, session_id=None, options=None) -> _ProcessSession:
        """Start a single local worker.

        Args:
            session_id: Optional identity supplied by the host.
            options: Unused runtime configuration.

        Returns:
            The session owning both pipes.
        """
        assert current_message_event.get() is None
        if session_id is not None:
            if not self.session or self.session.id != session_id or self.session.closed:
                raise ValueError("Unknown worker session")
            return self.session
        if options or self.session:
            raise ValueError("Test worker supports one unconfigured session")
        session = _ProcessSession("local", runtime_name="test")
        session.process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            _CHILD,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        self.session = session
        return session

    async def close(self) -> None:
        """Release the worker if it started."""
        if self.session and not self.session.closed:
            await self.session.close()


@pytest.mark.asyncio
async def test_standalone_process_disconnect_preserves_partial_reply_and_finishes_once():
    """A broken connection must settle the follow-up and preserve replay."""
    service = AgentService(context=None, runtimes={}, standalone_runtime="test")
    runtime = _ProcessRuntime()
    service.register_runtime("test", runtime)
    try:
        async with asyncio.timeout(10):
            session = await service.open_session()
            first = await session.run_turn(
                AgentInput(
                    permissions=AgentPermissions(), content=[PlainInput(text="first")]
                )
            )
            result = await first.result()
            assert result.status == TurnStatus.COMPLETED
            assert result.text == "echo: first"
            assert [
                event.payload
                async for event in first.events()
                if event.type == "turn.finished"
            ] == [TurnFinished(result=result)]

            second = await first.follow_up(
                AgentInput(
                    permissions=AgentPermissions(), content=[PlainInput(text="second")]
                )
            )
            events = [event async for event in second.events()]
            failed = await second.result()
            assert failed.status == TurnStatus.FAILED
            assert failed.error and failed.error.code == "disconnected"
            assert "Child exited" in failed.error.message
            assert [event.type for event in events] == [
                "turn.started",
                "text.delta",
                "turn.finished",
            ]
            assert events[1].session == AgentSessionRef("test", "local")
            assert events[1].payload == TextDelta(
                message_id=second.id, part_index=0, text="echo: second"
            )
            assert events[-1].payload == TurnFinished(result=failed)
            assert [event async for event in second.events()] == events
    finally:
        await service.close()
        await runtime.close()
    assert runtime.session and runtime.session.process.returncode == 0


@pytest.mark.asyncio
async def test_chat_process_gets_only_admitted_content():
    """Core retains the live event across admission, execution and presentation."""
    service = AgentService(context=None, runtimes={})
    runtime = _ProcessRuntime()
    service.register_runtime("test", runtime)
    event = SimpleNamespace(
        unified_msg_origin="im:FriendMessage:alice", get_extra=lambda key: None
    )
    data = AgentInput(permissions=AgentPermissions())

    async def admit():
        assert current_message_event.get() is event
        data.content = [PlainInput(text="admitted")]
        return True

    try:
        async with asyncio.timeout(10):
            with bind_chat_event(event):
                session = await service.open_chat_session(
                    event.unified_msg_origin, "test", event=event
                )
                turn = await service.start_chat_turn(session, data, event, admit=admit)
                assert (await turn.result()).text == "echo: admitted"
                assert current_message_event.get() is event
            assert service.chat_for(turn) is None
            replies = [
                item.payload
                async for item in turn.events()
                if item.type == "output.ready"
            ]
            assert len(replies) == 1
            assert replies[0].target_umo == event.unified_msg_origin
    finally:
        await service.close()
        await runtime.close()
