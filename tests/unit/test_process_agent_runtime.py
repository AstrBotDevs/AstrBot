"""Exercise a registered runtime across a real process boundary without IM."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from astrbot import logger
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
@pytest.mark.parametrize("first_close", ["service", "cancel", "session"])
async def test_service_close_drains_the_process_even_if_a_waiter_leaves(first_close):
    """Every shutdown caller must see the same final process cleanup."""
    service = AgentService(context=None, runtimes={})
    runtime = _ProcessRuntime()
    service.register_runtime("test", runtime)
    session = await service.open_session(runtime="test")
    assert isinstance(session, _ProcessSession)
    replied = asyncio.Event()
    cleaning = asyncio.Event()
    release = asyncio.Event()

    async def dispatch(turn):
        result = await turn.execute()
        replied.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()
        return result

    first = None
    try:
        async with asyncio.timeout(10):
            turn = await session.run_turn(
                AgentInput(
                    permissions=AgentPermissions(), content=[PlainInput(text="first")]
                ),
                dispatch=dispatch,
            )
            await replied.wait()
            first = asyncio.create_task(
                session.close() if first_close == "session" else service.close()
            )
            await cleaning.wait()
            if first_close == "cancel":
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first

            closing = asyncio.create_task(service.close())
            done, _ = await asyncio.wait({closing}, timeout=0.05)
            assert not done
            release.set()
            await closing
            assert session.process.returncode == 0
            assert (await turn.result()).status == TurnStatus.CANCELLED
    finally:
        release.set()
        if first is not None:
            await asyncio.gather(first, return_exceptions=True)
        await session.close()


@pytest.mark.asyncio
async def test_service_reports_close_failure_only_after_other_sessions_drain():
    service = AgentService(context=None, runtimes={})
    for name in ("slow", "broken"):
        service.register_runtime(name, _ProcessRuntime())
    slow = await service.open_session(runtime="slow")
    broken = await service.open_session(runtime="broken")
    assert isinstance(slow, _ProcessSession) and isinstance(broken, _ProcessSession)
    release = asyncio.Event()
    failed = asyncio.Event()
    close_slow, close_broken = slow.close, broken.close

    async def drain():
        await release.wait()
        await close_slow()

    async def fail():
        await close_broken()
        failed.set()
        raise OSError("runtime cleanup failed")

    slow.close = drain
    broken.close = fail
    closing = asyncio.create_task(service.close())
    try:
        await asyncio.wait_for(failed.wait(), 5)
        done, _ = await asyncio.wait({closing}, timeout=0.05)
        assert not done
        release.set()
        with pytest.raises(OSError, match="runtime cleanup failed"):
            await asyncio.wait_for(closing, 5)
        assert slow.process.returncode == 0
    finally:
        release.set()
        await asyncio.gather(closing, return_exceptions=True)
        await close_slow()
        await close_broken()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "cancel_opener", "cleanup_error"])
async def test_service_close_waits_for_a_late_open_to_release_its_child(outcome):
    service = AgentService(context=None, runtimes={})
    runtime = _ProcessRuntime()
    service.register_runtime("test", runtime)
    created = asyncio.Event()
    publish = asyncio.Event()
    cleaning = asyncio.Event()
    release = asyncio.Event()
    open_session = runtime.open_session

    async def slow_open(**kwargs):
        session = await open_session(**kwargs)
        close = session.close

        async def slow_close():
            cleaning.set()
            await release.wait()
            await close()
            if outcome == "cleanup_error":
                raise OSError("late session failed")

        session.close = slow_close
        created.set()
        await publish.wait()
        return session

    runtime.open_session = slow_open
    opening = asyncio.create_task(service.open_session(runtime="test"))
    closing = None
    try:
        async with asyncio.timeout(10):
            await created.wait()
            closing = asyncio.create_task(service.close())
            await asyncio.sleep(0)
            publish.set()
            await cleaning.wait()
            if outcome == "cancel_opener":
                opening.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await opening
            done, _ = await asyncio.wait({closing}, timeout=0.05)
            assert not done
            release.set()
            if outcome == "cleanup_error":
                with pytest.raises(OSError, match="late session failed"):
                    await closing
                with pytest.raises(OSError, match="late session failed"):
                    await opening
            else:
                await closing
                if outcome == "success":
                    with pytest.raises(RuntimeError, match="unavailable"):
                        await opening
            assert runtime.session.process.returncode == 0
    finally:
        publish.set()
        release.set()
        await asyncio.gather(opening, return_exceptions=True)
        if closing is not None:
            await asyncio.gather(closing, return_exceptions=True)
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_on_completion", [False, True])
async def test_service_reports_an_unobserved_shutdown_failure(cancel_on_completion):
    service = AgentService(context=None, runtimes={})
    service.register_runtime("test", _ProcessRuntime())
    session = await service.open_session(runtime="test")
    closing = asyncio.Event()
    release = asyncio.Event()
    close = session.close
    failure = OSError("shutdown lost its waiter")
    logged = asyncio.Event()

    def observe(record):
        if record.exc_info and record.exc_info[1] is failure:
            logged.set()
        return True

    async def fail():
        closing.set()
        await release.wait()
        await close()
        raise failure

    session.close = fail
    logger.addFilter(observe)
    waiter = asyncio.create_task(service.close())
    try:
        await asyncio.wait_for(closing.wait(), 5)
        if cancel_on_completion:
            # Cancel after the drain fails, before the shielded waiter resumes.
            service._close_task.add_done_callback(lambda _: waiter.cancel())
            release.set()
        else:
            waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        await asyncio.wait_for(logged.wait(), 2)
        with pytest.raises(OSError, match="shutdown lost its waiter"):
            await service.close()
    finally:
        logger.removeFilter(observe)
        release.set()
        await asyncio.gather(waiter, return_exceptions=True)
        await close()
