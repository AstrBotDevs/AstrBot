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
async def test_process_disconnect_preserves_partial_reply_and_finishes_once():
    """A broken connection must settle the follow-up and preserve replay."""
    service = AgentService(context=None, runtimes={})
    runtime = _ProcessRuntime()
    service.register_runtime("test", runtime)
    try:
        async with asyncio.timeout(10):
            session = await service.open_session(runtime="test")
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


@pytest.mark.asyncio
async def test_unregister_runtime_closes_live_sessions_and_guards_instance_identity():
    """Plugin unload tears down only the matching runtime generation and allows reload."""
    from astrbot.core.utils.plugin_scope import plugin_scope

    entered_open = asyncio.Event()
    release_open = asyncio.Event()
    late_closed = False

    class _SlowOpenSession(AgentSession):
        async def execute_turn(self, turn: AgentTurn) -> TurnResult:
            return TurnResult()

        async def history(self) -> list[dict]:
            return []

        async def close(self) -> None:
            nonlocal late_closed
            late_closed = True
            await super().close()

    class _SlowOpenRuntime(AgentRuntime):
        closed = False

        async def open_session(self, *, session_id=None, options=None) -> AgentSession:
            entered_open.set()
            await release_open.wait()
            return _SlowOpenSession("late", runtime_name="slow")

        async def close(self) -> None:
            self.closed = True

    runtimes: dict[str, AgentRuntime] = {}
    service = AgentService(context=None, runtimes=runtimes)
    builtin = _ProcessRuntime()
    first = _ProcessRuntime()
    replacement = _ProcessRuntime()
    slow = _SlowOpenRuntime()
    owned = _SlowOpenRuntime()
    service.register_runtime("astrbot", builtin)
    service.register_runtime("test", first)
    service.register_runtime("slow", slow)
    with plugin_scope("author/demo"):
        service.register_runtime("owned", owned)
    event = SimpleNamespace(
        unified_msg_origin="im:FriendMessage:alice", get_extra=lambda key: None
    )
    try:
        async with asyncio.timeout(10):
            with pytest.raises(ValueError, match="astrbot"):
                await service.unregister_runtime("astrbot")
            with pytest.raises(ValueError, match="Invalid"):
                await service.unregister_runtime(" test ")
            assert await service.unregister_runtime("missing") is False

            # An in-flight open_session racing unregister_runtime must close and reject.
            opening = asyncio.create_task(
                service.open_chat_session(event.unified_msg_origin, "slow", event=event)
            )
            await entered_open.wait()
            assert await service.unregister_runtime("slow", runtime=slow) is True
            release_open.set()
            with pytest.raises(RuntimeError, match="unavailable"):
                await opening
            assert late_closed and slow.closed
            assert ("slow", event.unified_msg_origin) not in service._external_chats

            # Cross-plugin unregistration is rejected, while the owner plugin succeeds.
            with plugin_scope("author/other"):
                with pytest.raises(PermissionError, match="does not own"):
                    await service.unregister_runtime("owned")
            assert "owned" in runtimes
            await service._remove_plugin_runtimes("author/other")
            assert "owned" in runtimes
            with plugin_scope("author/demo"):
                assert await service.unregister_runtime("owned", runtime=owned) is True
            assert "owned" not in runtimes and owned.closed
            assert "astrbot" in runtimes

            with bind_chat_event(event):
                session = await service.open_chat_session(
                    event.unified_msg_origin, "test", event=event
                )
            assert not session.closed
            assert ("test", event.unified_msg_origin) in service._external_chats

            # Mismatched runtime identity must not evict an active replacement.
            assert (
                await service.unregister_runtime("test", runtime=replacement) is False
            )
            assert runtimes["test"] is first
            assert not session.closed

            assert await service.unregister_runtime("test", runtime=first) is True
            assert "test" not in runtimes
            assert ("test", event.unified_msg_origin) not in service._external_chats
            assert session.closed
            assert first.session is not None and first.session.process.returncode == 0
            with pytest.raises(RuntimeError, match="unavailable"):
                await service.open_session(runtime="test")

            # Re-registering the same runtime name succeeds after unregistration,
            # and plugin teardown still closes the runtime after service.close().
            replacement_closed = False
            original_close = replacement.close

            async def track_close() -> None:
                nonlocal replacement_closed
                replacement_closed = True
                await original_close()

            replacement.close = track_close  # type: ignore[method-assign]
            service.register_runtime("test", replacement)
            reopened = await service.open_session(runtime="test")
            await service.close()
            assert not replacement_closed
            assert await service.unregister_runtime("test", runtime=replacement) is True
            assert "test" not in runtimes
            assert reopened.closed and replacement_closed
    finally:
        release_open.set()
        await service.close()
        await builtin.close()
        await first.close()
        await replacement.close()
