"""Programmatic agent inputs integrated with Core policy and output delivery."""

from __future__ import annotations

import asyncio
import contextvars
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING
from weakref import ref

from pydantic import JsonValue

from astrbot import logger
from astrbot.core.agent.input import (
    FileInput,
    ImageInput,
    InputComponent,
    PlainInput,
    format_input_content,
)
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentRuntime,
    AgentSession,
    AgentSessionRef,
    AgentTurn,
    InputReceipt,
    RuntimeEvent,
    SessionState,
    TurnResult,
)
from astrbot.core.agent_chat import ActiveChat, bind_chat_event
from astrbot.core.agent_input import prepare_agent_input
from astrbot.core.agent_output import deliver_agent_turn
from astrbot.core.log import log_context
from astrbot.core.message import components as Comp
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
    event_context,
)
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.plugin_scope import current_plugin_id
from astrbot.core.utils.session_lock import SessionLockManager, session_lock_manager
from astrbot.core.utils.trace import trace_execution

if TYPE_CHECKING:
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.star.context import Context


@dataclass(frozen=True, slots=True)
class AgentSessionStatus:
    """Read-only execution state sampled from the owning runtime session."""

    ref: AgentSessionRef
    state: SessionState
    pending_turn_count: int
    active_turn_id: str | None

    @classmethod
    def from_session(cls, session: AgentSession) -> AgentSessionStatus:
        """Sample an Agent session without exposing its mutable handle.

        Args:
            session: The session that owns the requested turn.

        Returns:
            Current identity, execution state and queue depth.
        """
        active_turn = session.active_turn
        return cls(
            ref=AgentSessionRef(session.runtime_name, session.id),
            state=session.state,
            pending_turn_count=session.pending_turn_count,
            active_turn_id=active_turn.id if active_turn is not None else None,
        )

    @property
    def id(self) -> str:
        """Return the conversation's runtime session ID."""
        return self.ref.session_id


class AgentRun:
    """SDK view of one runtime turn, including Core-managed output completion.

    Execution, identity, scheduling and history remain on the underlying turn.
    This adapter prepares subsequent SDK inputs and waits for output delivery.
    """

    def __init__(
        self,
        service: AgentService,
        event: AgentWakeupEvent,
        send_to_user: bool,
        runtime_name: str,
        runtime: AgentRuntime,
        options: dict | None,
        content: Sequence[InputComponent],
    ) -> None:
        """Bind a submission to its runtime and Core output policy.

        Args:
            service: Core input and output integration services.
            event: Authorized source and target of this programmatic turn.
            send_to_user: Whether Core and runtime-managed tools deliver output.
            runtime_name: Registered runtime selected for this submission.
            runtime: Exact runtime instance selected at submission time.
            options: New-session configuration, or None when restoring a session.
            content: Explicit portable input, retained for execution-time admission.
        """
        self._service = service
        self._event = event
        self.send_to_user = send_to_user
        self._runtime_name = runtime_name
        self._runtime = runtime
        self._options = options
        self._content = list(content)
        self._ready: asyncio.Future[AgentTurn] = (
            asyncio.get_running_loop().create_future()
        )
        self._task: asyncio.Task[TurnResult] | None = None

    @property
    def _turn(self) -> AgentTurn:
        """Return the existing runtime handle without copying execution state."""
        return self._ready.result()

    @property
    def id(self) -> str:
        """Return the runtime turn identity."""
        return self._turn.id

    async def get_session(self) -> AgentSessionStatus:
        """Sample the owning session's execution state for the caller.

        Returns:
            The session identity, execution state, queue size, and active turn.
        """
        return AgentSessionStatus.from_session(self._turn.session)

    @property
    def done(self) -> bool:
        """Whether execution and Core output handling have both finished."""
        return self._task is not None and self._task.done()

    async def result(self) -> TurnResult:
        """Wait for execution, history persistence and framework output handling.

        Returns:
            The runtime result; caller cancellation does not cancel execution.
        """
        assert self._task is not None
        try:
            return (await asyncio.shield(self._task)).model_copy(deep=True)
        except asyncio.CancelledError:
            if self._task.cancelled():
                return await self._turn.result()
            raise

    async def events(self) -> AsyncIterator[RuntimeEvent]:
        """Observe runtime output without changing explicit message sends.

        Yields:
            Replayable runtime events, then turn.finished after any automatic
            output presentation has completed.
        """
        async for event in self._turn.events():
            if event.type == "turn.finished":
                await self.result()
                yield event
                return
            yield event

    async def cancel(self) -> None:
        """Cancel this execution and its output handler, keeping the session open."""
        await self._turn.cancel()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def follow_up(
        self,
        *,
        input_message: Sequence[InputComponent],
        send_to_user: bool | None = None,
    ) -> AgentRun:
        """Queue another input in this exact session through Core admission.

        Args:
            input_message: New portable content, independent of this turn.
            send_to_user: Output policy, or None to inherit this run's policy.

        Returns:
            A new SDK handle backed by a separate runtime turn.
        """
        session = self._turn.session
        if session.closed:
            raise ValueError("Agent session is closed")
        return await self._service._run_turn(
            umo=self._event.unified_msg_origin,
            input_message=input_message,
            send_to_user=self.send_to_user if send_to_user is None else send_to_user,
            source_event=self._event,
            conversation_id=session.id,
            metadata=None,
            permissions=self._turn.input.permissions,
        )

    async def steer(
        self, *, input_message: Sequence[InputComponent]
    ) -> InputReceipt | None:
        """Prepare additional input and submit it to this exact active turn.

        Args:
            input_message: Additional content; attachments follow native steering
                semantics and are represented by their references as text.

        Returns:
            A durable-consumption receipt, or None when admission or steering
            rejects it. Await the returned receipt to confirm persistence.
        """
        if self._turn.done:
            return None
        event = self._service._make_event(
            self._event.unified_msg_origin,
            input_message,
            self._event,
            self._turn.input.permissions,
        )
        with (
            log_context(event.get_platform_id(), event.get_platform_name()),
            event_context(event),
            trace_execution(event.trace),
        ):
            input = await prepare_agent_input(
                self._service.context,
                event,
                streaming=False,
                content=list(input_message),
            )
            if input is None:
                return None
            chat = self._service.chat_for(self._turn)
            if chat is None:
                return None
            return chat.steer(input, event, send_to_user=self.send_to_user)


@dataclass(frozen=True, slots=True)
class _SessionBinding:
    """Keep chat ownership in Core without extending a runtime session's lifetime."""

    umo: str | None
    handle: ref[AgentSession]
    runtime: AgentRuntime


class AgentService:
    """Core integration shared by programmatic agent callers."""

    def __init__(
        self,
        context: Context,
        runtimes: dict[str, AgentRuntime],
    ) -> None:
        """Bind plugin-facing agent operations to lifecycle-owned runtime instances.

        Args:
            context: Core input preparation and platform delivery services.
            runtimes: Registry shared with execution and configuration management.
        """
        self.context = context
        self._runtimes = runtimes
        self._runtime_owners: dict[str, str] = {}
        self.subagents: SubAgentService | None = None
        self._opening = SessionLockManager()
        self._sessions: dict[AgentSessionRef, _SessionBinding] = {}
        self._external_chats: dict[
            tuple[str, str], tuple[AgentRuntime, AgentSessionRef]
        ] = {}
        self._active_chats: dict[str, ActiveChat] = {}
        self._runs: set[AgentRun] = set()
        self._closed = False

    def register_runtime(self, name: str, runtime: AgentRuntime) -> None:
        """Register a runtime without exposing the mutable application registry.

        Args:
            name: Stable runtime name used by persisted AgentConfigs.
            runtime: Implementation responsible for its own sessions and history.

        Raises:
            RuntimeError: If the agent service is closed.
            ValueError: If the name is invalid or already registered.
            TypeError: If the implementation is not an AgentRuntime.
        """
        if self._closed:
            raise RuntimeError("Agent service is unavailable")
        if (
            not isinstance(name, str)
            or not name.strip()
            or name != name.strip()
            or name in self._runtimes
        ):
            raise ValueError(f"Agent runtime already registered or invalid: {name!r}")
        if not isinstance(runtime, AgentRuntime):
            raise TypeError("runtime must implement AgentRuntime")
        self._runtimes[name] = runtime
        if (plugin_id := current_plugin_id.get()) is not None and name != "astrbot":
            self._runtime_owners[name] = plugin_id

    async def unregister_runtime(
        self, name: str, *, runtime: AgentRuntime | None = None
    ) -> bool:
        """Unregister a plugin-owned runtime and close its live sessions.

        Args:
            name: Registered runtime name to remove.
            runtime: Expected instance; when provided, a different registered
                instance is left untouched.

        Returns:
            True if the runtime was removed, or False if it was not registered
            or did not match ``runtime``.

        Raises:
            PermissionError: If called from a plugin scope that does not own
                ``name``.
            ValueError: If ``name`` is invalid or refers to the built-in
                ``"astrbot"`` runtime.
        """
        return await self._unregister_runtime(name, runtime=runtime, check_owner=True)

    async def _unregister_runtime(
        self,
        name: str,
        *,
        runtime: AgentRuntime | None = None,
        check_owner: bool = True,
    ) -> bool:
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ValueError(f"Invalid agent runtime name: {name!r}")
        if name == "astrbot":
            raise ValueError("Cannot unregister built-in agent runtime 'astrbot'")
        current = self._runtimes.get(name)
        if current is None or (runtime is not None and current is not runtime):
            return False
        if check_owner and (caller := current_plugin_id.get()) is not None:
            if self._runtime_owners.get(name) != caller:
                raise PermissionError(
                    f"Plugin {caller!r} does not own agent runtime {name!r}"
                )
        del self._runtimes[name]
        self._runtime_owners.pop(name, None)
        sessions = [
            self._sessions.pop(address).handle()
            for address, entry in list(self._sessions.items())
            if entry.runtime is current
        ]
        for key, (bound_runtime, _) in list(self._external_chats.items()):
            if bound_runtime is current:
                del self._external_chats[key]
        tasks = [
            run._task
            for run in list(self._runs)
            if run._runtime is current and run._task is not None
        ]
        for task in tasks:
            task.cancel()
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            sessions.extend(
                self._sessions.pop(address).handle()
                for address, entry in list(self._sessions.items())
                if entry.runtime is current
            )
            await asyncio.gather(
                *(
                    session.close()
                    for session in sessions
                    if session is not None and not session.closed
                )
            )
        finally:
            await current.close()
        return True

    async def _remove_plugin_runtimes(self, plugin_id: str) -> None:
        """Unregister any remaining runtimes owned by a departing plugin."""
        owned = [
            (name, self._runtimes.get(name))
            for name, owner in list(self._runtime_owners.items())
            if owner == plugin_id
        ]
        for name, runtime in owned:
            if runtime is None:
                self._runtime_owners.pop(name, None)
                continue
            try:
                await self._unregister_runtime(name, runtime=runtime, check_owner=False)
            except Exception:
                logger.exception(
                    "Failed to unregister agent runtime %r owned by %s",
                    name,
                    plugin_id,
                )

    async def open_session(
        self, *, runtime: str, options: dict | None = None
    ) -> AgentSession:
        """Create a session on the runtime selected by the caller.

        Args:
            runtime: Registered runtime name chosen by the host for this call.
            options: Explicit session settings, without inherited chat state.

        Returns:
            A new session without a delivery target or ambient user authorization.

        Raises:
            RuntimeError: If the service or selected runtime is unavailable.
            ValueError: If the requested settings cannot be honored.
        """
        if options and "profile" in options:
            raise ValueError("Cannot select a chat profile when creating a session")
        return await asyncio.create_task(
            self._open_session(runtime, options=options), context=contextvars.Context()
        )

    async def _open_session(
        self,
        runtime_name: str,
        *,
        session_id: str | None = None,
        options: dict | None = None,
        umo: str | None = None,
        expected_runtime: AgentRuntime | None = None,
    ) -> AgentSession:
        """Open a new or already authorized session and track its live handle.

        Args:
            runtime_name: Registered runtime chosen at the call site.
            session_id: Exact identity validated by open_chat_session, if any.
            options: Creation options. Existing sessions keep their settings.
            umo: Authorized chat origin, if this session has a delivery target.
            expected_runtime: Optional runtime instance already selected by caller.

        Returns:
            The live session for this identity.

        Raises:
            RuntimeError: If the service or runtime is unavailable.
            ValueError: If the runtime changes or reuses a session identity.
        """
        runtime = self._runtimes.get(runtime_name)
        if (
            self._closed
            or runtime is None
            or (expected_runtime is not None and runtime is not expected_runtime)
        ):
            raise RuntimeError(
                "Agent service is unavailable"
                if self._closed
                else f"Agent runtime unavailable: {runtime_name}"
            )
        session = await runtime.open_session(
            session_id=session_id, options=options if session_id is None else None
        )
        if self._closed or self._runtimes.get(runtime_name) is not runtime:
            await session.close()
            raise RuntimeError(
                "Agent service is unavailable"
                if self._closed
                else f"Agent runtime unavailable: {runtime_name}"
            )
        if not isinstance(session.id, str) or not session.id or session.closed:
            raise ValueError("Agent runtime returned an invalid session")
        if session_id is not None and session.id != session_id:
            raise ValueError("Agent runtime returned a different session")

        address = AgentSessionRef(runtime_name, session.id)
        previous = self._sessions.get(address)
        if previous is not None and previous.runtime is runtime:
            current = previous.handle()
            if current is not None and not current.closed:
                if session_id is None or previous.umo != umo or current is not session:
                    raise ValueError("Agent runtime reused an existing session")
                return current
        if session_id is None:
            # An external chat keeps its ID even after its live handle is collected.
            if not runtime.uses_conversation_store and any(
                bound_runtime is runtime and bound_ref == address
                for bound_runtime, bound_ref in self._external_chats.values()
            ):
                raise ValueError("Agent runtime reused an existing chat ID")
            if umo is not None:
                self._external_chats[(runtime_name, umo)] = (runtime, address)

        def forget(handle: ref[AgentSession]) -> None:
            # Collecting an old handle must not evict a reopened session.
            entry = self._sessions.get(address)
            if entry is not None and entry.handle is handle:
                del self._sessions[address]

        session.runtime_name = runtime_name
        self._sessions[address] = _SessionBinding(umo, ref(session, forget), runtime)
        return session

    def chat_for(self, turn: AgentTurn | None) -> ActiveChat | None:
        """Find the chat for an executing turn without retaining settled events.

        Args:
            turn: Exact handle selected by the session scheduler.

        Returns:
            Core's active chat binding, if this is a running chat turn.
        """
        return self._active_chats.get(turn.id) if turn is not None else None

    async def start_chat_turn(
        self,
        session: AgentSession,
        input: AgentInput,
        event: AstrMessageEvent,
        *,
        admit: Callable[[], Awaitable[bool]],
        send_to_user: bool = True,
        use_event_content: bool = False,
        max_pending_turns: int | None = None,
    ) -> AgentTurn:
        """Queue one chat request and settle its output under the same lock.

        Args:
            session: The session already selected and checked by Core.
            input: Initial content and permissions for this turn.
            event: Source retained by Core for hooks and presentation.
            admit: Refresh authorization when the turn reaches the queue head.
            send_to_user: Whether to deliver the prepared result automatically.
            use_event_content: Collect the full original message including quotes.
            max_pending_turns: Optional upper bound on waiting requests.

        Returns:
            The runtime handle, which has no reference to the source event.
        """
        from astrbot.core.astr_agent_runtime.session import NativeAgentSession

        async def dispatch(turn: AgentTurn) -> TurnResult:
            native = isinstance(session, NativeAgentSession)
            lock = (
                session_lock_manager.acquire_lock(event.unified_msg_origin)
                if native
                else nullcontext()
            )
            async with lock:
                chat = ActiveChat(turn, event, send_to_user)
                self._active_chats[turn.id] = chat
                try:
                    with bind_chat_event(event):
                        admitted = await admit()
                        if turn.cancellation_requested or session.closed:
                            raise asyncio.CancelledError
                        if not admitted:
                            return TurnResult(reason="skipped")
                        if native:
                            from astrbot.core.astr_agent_runtime.main_agent.chat import (
                                run_native_chat,
                            )

                            result = await run_native_chat(
                                self.context,
                                session,
                                chat,
                                subagents=self.subagents,
                                use_event_content=use_event_content,
                            )
                        elif self.context is not None:
                            from astrbot.core.astr_agent_runtime.hooks import (
                                run_chat_with_hooks,
                            )

                            result = await run_chat_with_hooks(
                                chat, self.context, self.subagents
                            )
                        else:
                            result = await chat.execute()
                    chat.publish_reply(result)
                    return result
                finally:
                    self._active_chats.pop(turn.id, None)

        with bind_chat_event(None):
            return await session.run_turn(
                input, dispatch=dispatch, max_pending_turns=max_pending_turns
            )

    async def find_active_chat(
        self, event: AstrMessageEvent, runtime_name: str
    ) -> ActiveChat | None:
        """Find a live turn of the selected chat without creating a session.

        Args:
            event: Incoming message that may steer the current turn.
            runtime_name: Registered runtime selected for this message.

        Returns:
            The exact active chat turn, if any.
        """
        runtime = self._runtimes.get(runtime_name)
        if self._closed or runtime is None or not self._active_chats:
            return None
        umo = event.unified_msg_origin
        request = event.get_extra("provider_request")
        if request is not None and request.conversation is not None:
            session_id = request.conversation.cid
        elif runtime.uses_conversation_store:
            session_id = (
                await self.context.conversation_manager.get_curr_conversation_id(umo)
            )
        else:
            current = self._external_chats.get((runtime_name, umo))
            session_id = (
                current[1].session_id if current and current[0] is runtime else None
            )
        if session_id is None:
            return None
        entry = self._sessions.get(AgentSessionRef(runtime_name, session_id))
        if entry is None or entry.umo != umo or entry.runtime is not runtime:
            return None
        session = entry.handle()
        if session is None or session.closed:
            return None
        chat = self.chat_for(session.active_turn)
        if chat is not None and chat.event.unified_msg_origin == umo:
            return chat
        return None

    async def open_chat_session(
        self,
        umo: str,
        runtime_name: str,
        *,
        session_id: str | None = None,
        event: AstrMessageEvent | None = None,
        options: dict | None = None,
        expected_runtime: AgentRuntime | None = None,
    ) -> AgentSession:
        """Resolve and authorize a chat before handing its ID to the runtime.

        Args:
            umo: Authorized conversation source.
            runtime_name: Registered runtime selected by the host or an exact target.
            session_id: Optional pinned session. Missing targets never create chats.
            event: Live source for request overrides and platform identity.
            options: Runtime options for a newly created chat.
            expected_runtime: Optional runtime instance already selected by caller.

        Returns:
            The selected live session, with its registered runtime name.

        Raises:
            ValueError: If the requested session is missing or belongs elsewhere.
            RuntimeError: If the service or runtime is unavailable.
        """
        runtime = self._runtimes.get(runtime_name)
        if (
            self._closed
            or runtime is None
            or (expected_runtime is not None and runtime is not expected_runtime)
        ):
            raise RuntimeError(f"Agent runtime unavailable: {runtime_name}")
        if event is not None:
            if event.unified_msg_origin != umo:
                raise ValueError("Agent input belongs to another UMO")
            request = event.get_extra("provider_request")
            if (
                session_id is None
                and request is not None
                and request.conversation is not None
            ):
                session_id = request.conversation.cid
        # Serialize selection and first creation per chat, never model execution.
        async with self._opening.acquire_lock(umo):
            runtime = self._runtimes.get(runtime_name)
            if (
                self._closed
                or runtime is None
                or (expected_runtime is not None and runtime is not expected_runtime)
            ):
                raise RuntimeError(
                    "Agent service is unavailable"
                    if self._closed
                    else f"Agent runtime unavailable: {runtime_name}"
                )
            if runtime.uses_conversation_store:
                manager = self.context.conversation_manager
                select_current = session_id is None
                if select_current:
                    session_id = await manager.get_curr_conversation_id(umo)
                record = (
                    await manager.db.conversation_store.get_metadata(
                        session_id, main_only=True
                    )
                    if session_id is not None
                    else None
                )
                if select_current and record is None:
                    if self._closed or self._runtimes.get(runtime_name) is not runtime:
                        raise RuntimeError(f"Agent runtime unavailable: {runtime_name}")
                    session_id = await manager.new_conversation(
                        umo, platform_id=event.get_platform_id() if event else None
                    )
                elif record is None or record.umo != umo:
                    raise ValueError(
                        "Agent conversation is missing or belongs to another UMO"
                    )
                if not session_id:
                    raise ValueError("Agent conversation has no identity")
            else:
                current = self._external_chats.get((runtime_name, umo))
                bound_ref = current[1] if current and current[0] is runtime else None
                if session_id is not None and (
                    bound_ref is None or bound_ref.session_id != session_id
                ):
                    raise ValueError(
                        "Agent conversation is missing or belongs to another UMO"
                    )
                session_id = bound_ref.session_id if bound_ref else None

            with bind_chat_event(None):
                return await self._open_session(
                    runtime_name,
                    session_id=session_id,
                    options=options,
                    umo=umo,
                    expected_runtime=runtime,
                )

    def _make_event(
        self,
        umo: str,
        content: Sequence[InputComponent],
        source_event: AstrMessageEvent | None,
        permissions: AgentPermissions,
    ) -> AgentWakeupEvent:
        """Adapt portable input to plugin event contracts without owning execution.

        Args:
            umo: Already resolved target, including conversation isolation.
            content: Ordered immutable plain, image and file components.
            source_event: Optional message context, independent of authorization.
            permissions: Authority resolved at the caller boundary.

        Returns:
            A Core-owned programmatic event with current plugin selection.

        Raises:
            ValueError: If content, source identity or target adapter is invalid.
        """
        if not content or any(
            not isinstance(part, (PlainInput, ImageInput, FileInput))
            for part in content
        ):
            raise ValueError("input_message must contain plain, image or file inputs")
        session = MessageSession.from_str(umo)
        platform = self.context.get_platform_inst(session.platform_id)
        if platform is None:
            raise ValueError(f"Platform adapter {session.platform_id!r} not found")
        if source_event is not None and source_event.unified_msg_origin != umo:
            raise ValueError("Source event belongs to another UMO")
        event = AgentWakeupEvent(
            context=self.context,
            session=session,
            platform_meta=platform.meta(),
            prompt=format_input_content(content),
            source="plugin",
            role=permissions.role.value,
            principal=permissions.principal,
        )
        if source_event is not None:
            event.message_obj.sender.user_id = source_event.get_sender_id()
            event.message_obj.sender.nickname = source_event.get_sender_name()
            event.message_obj.self_id = source_event.get_self_id()
            event.message_obj.group_id = source_event.get_group_id()
            event.set_extra(
                "_api_key_allow_admin_role",
                source_event.get_extra("_api_key_allow_admin_role"),
            )
        event.message_obj.message = []
        for part in content:
            if isinstance(part, PlainInput):
                event.message_obj.message.append(Comp.Plain(part.text))
            elif isinstance(part, ImageInput):
                event.message_obj.message.append(
                    Comp.Image.fromFileSystem(part.path)
                    if part.path is not None
                    else Comp.Image.fromURL(part.source)
                )
            else:
                event.message_obj.message.append(
                    Comp.File(
                        name=part.text or "attachment",
                        file=part.path or "",
                        url=part.url or "",
                    )
                )
        enabled = self.context.get_config(umo=umo).get("plugin_set", ["*"])
        event.plugins_name = None if enabled == ["*"] else list(enabled)
        return event

    async def run_turn(
        self,
        *,
        umo: str,
        input_message: Sequence[InputComponent],
        send_to_user: bool = False,
        source_event: AstrMessageEvent | None = None,
        conversation_id: str | None = None,
        metadata: dict[str, JsonValue] | None = None,
        session_id: str | None = None,
    ) -> AgentRun:
        """Submit a configured runtime turn without waiting for model execution.

        Args:
            umo: Target conversation source, including existing isolation.
            input_message: Portable plain, image and file content.
            send_to_user: By default, collect prepared messages via output.ready
                without automatic delivery. True lets Core deliver replies and
                native tool messages. Once submitted, an auto-delivered turn
                skips the active source event's default LLM reply while other
                handlers can still run. Both modes save conversation history.
            source_event: Caller identity; defaults to the active same-UMO event.
            conversation_id: ID of the existing conversation to run in. Omit it
                to use the current conversation for `umo`.
            metadata: JSON-compatible plugin data, deep-copied into the wakeup
                event's "agent_metadata" extra before admission hooks run.
                Defaults to an empty dict; source-event metadata is not inherited.
                This data does not grant permissions or automatically enter the
                model prompt or conversation history.
            session_id: Deprecated alias for `conversation_id`. Use
                `conversation_id` in new code.

        Returns:
            An SDK view of the runtime turn with independent output observation.

        Raises:
            RuntimeError: If the service or selected runtime is unavailable.
            ValueError: If input or the conversation target is invalid, or if
                `conversation_id` and the deprecated `session_id` differ.
        """
        if session_id is not None:
            if conversation_id is not None and conversation_id != session_id:
                raise ValueError("conversation_id and deprecated session_id must match")
            warnings.warn(
                "session_id is deprecated. Use conversation_id instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            conversation_id = session_id
        if source_event is None:
            current = current_message_event.get()
            if (
                current is not None
                and current._execution_active
                and current.unified_msg_origin == umo
            ):
                source_event = current
        return await self._run_turn(
            umo=umo,
            input_message=input_message,
            send_to_user=send_to_user,
            source_event=source_event,
            conversation_id=conversation_id,
            metadata=metadata,
            permissions=(
                AgentPermissions.from_event(source_event)
                if source_event is not None
                else AgentPermissions()
            ),
        )

    async def _run_turn(
        self,
        *,
        umo: str,
        input_message: Sequence[InputComponent],
        send_to_user: bool,
        source_event: AstrMessageEvent | None,
        conversation_id: str | None,
        metadata: dict[str, JsonValue] | None,
        permissions: AgentPermissions,
    ) -> AgentRun:
        """Submit a turn after Core or the SDK host has resolved its authority."""
        if self._closed:
            raise RuntimeError("Agent service is unavailable")
        config = self.context.get_config(umo=umo).get("agent", {})
        target = (
            source_event.agent_session
            if isinstance(source_event, AgentWakeupEvent)
            else None
        )
        if (
            target is not None
            and conversation_id is not None
            and target.session_id == conversation_id
        ):
            runtime_name = target.runtime
        else:
            runtime_name = config.get("runtime", "astrbot")
        runtime = self._runtimes.get(runtime_name)
        if runtime is None:
            raise RuntimeError(f"Agent runtime unavailable: {runtime_name}")
        options = (
            {"config": deepcopy(config.get("config", {}))}
            if conversation_id is None
            else None
        )
        content = tuple(input_message)
        event = self._make_event(umo, content, source_event, permissions)
        event.set_extra(
            "agent_metadata", deepcopy(metadata) if metadata is not None else {}
        )
        run = AgentRun(
            self, event, send_to_user, runtime_name, runtime, options, content
        )
        self._runs.add(run)
        run._task = asyncio.create_task(self._execute(run, conversation_id))

        def completed(task: asyncio.Task[TurnResult]) -> None:
            """Release ownership and settle submissions cancelled before startup.

            Args:
                task: Completed Core scope and output task.
            """
            self._runs.discard(run)
            if task.cancelled():
                if not run._ready.done():
                    run._ready.cancel()
            elif (error := task.exception()) is not None:
                logger.error("Programmatic agent output failed: %s", error)

        run._task.add_done_callback(completed)
        try:
            await asyncio.shield(run._ready)
        except BaseException:
            run._task.cancel()
            await asyncio.gather(run._task, return_exceptions=True)
            raise
        if send_to_user and source_event is not None and source_event._execution_active:
            # Delivery uses a separate wakeup event. Suppress only the source
            # event's fallback reply once the turn has been accepted.
            source_event.should_call_llm(True)
        return run

    async def _execute(self, run: AgentRun, session_id: str | None) -> TurnResult:
        """Own Core scopes while the runtime drives and persists its turn.

        Args:
            run: SDK adapter receiving the actual runtime handle.
            session_id: Optional exact target, retained by subsequent inputs.

        Returns:
            The settled runtime result after framework presentation.
        """
        event = run._event
        turn = None

        try:
            with (
                log_context(event.get_platform_id(), event.get_platform_name()),
                event_context(event),
                trace_execution(event.trace),
            ):
                input = AgentInput(
                    sender_id=event.get_sender_id(),
                    permissions=AgentPermissions.from_event(event),
                    content=run._content,
                    streaming=False,
                )

                async def admit() -> bool:
                    """Resolve current Core policy after this queued turn acquires its lock.

                    Returns:
                        Whether the runtime may prepare and execute this input.
                    """
                    prepared = await prepare_agent_input(
                        self.context, event, streaming=False, content=run._content
                    )
                    if prepared is None:
                        return False
                    input.content = prepared.content
                    input.permissions = prepared.permissions
                    input.tools = prepared.tools
                    input.skills = prepared.skills
                    return True

                session = await self.open_chat_session(
                    event.unified_msg_origin,
                    run._runtime_name,
                    session_id=session_id,
                    event=event,
                    options=run._options,
                    expected_runtime=run._runtime,
                )
                event.agent_session = AgentSessionRef(run._runtime_name, session.id)
                turn = await self.start_chat_turn(
                    session, input, event, send_to_user=run.send_to_user, admit=admit
                )
                active_event_registry.register_agent_stop_callback(
                    event, turn.request_stop
                )
                run._ready.set_result(turn)
                if run.send_to_user:
                    try:
                        await deliver_agent_turn(self.context, turn, event)
                    except Exception:
                        # Presentation failure does not rewrite an executing runtime's outcome.
                        await turn.result()
                        raise
                return await turn.result()
        except BaseException as exc:
            if not run._ready.done():
                run._ready.set_exception(exc)
            raise
        finally:
            if turn is not None:
                active_event_registry.unregister_agent_stop_callback(
                    event, turn.request_stop
                )
                if not turn.done:
                    await turn.cancel()
            self._runs.discard(run)

    async def close(self) -> None:
        """Stop pending calls and close live sessions before host shutdown."""
        self._closed = True
        tasks = [run._task for run in self._runs if run._task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        sessions = [entry.handle() for entry in list(self._sessions.values())]
        self._sessions.clear()
        self._external_chats.clear()
        await asyncio.gather(
            *(
                session.close()
                for session in sessions
                if session is not None and not session.closed
            )
        )
