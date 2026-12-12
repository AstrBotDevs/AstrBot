"""Programmatic agent inputs integrated with Core policy and output delivery."""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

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
    AgentSessionRef,
    AgentTurn,
    InputReceipt,
    RuntimeEvent,
    SessionState,
    TurnResult,
)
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
from astrbot.core.utils.trace import trace_execution

if TYPE_CHECKING:
    from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
    from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.star.context import Context


@dataclass(frozen=True, slots=True)
class AgentSessionStatus:
    """Read-only execution state sampled from the owning runtime session."""

    ref: AgentSessionRef
    state: SessionState
    pending_turn_count: int
    active_turn_id: str | None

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
        options: dict | None,
        content: Sequence[InputComponent],
    ) -> None:
        """Bind a submission to its runtime and Core output policy.

        Args:
            service: Core input and output integration services.
            event: Authorized source and target of this programmatic turn.
            send_to_user: Whether Core and runtime-managed tools deliver output.
            runtime_name: Registered runtime selected for this submission.
            options: New-session configuration, or None when restoring a session.
            content: Explicit portable input, retained for execution-time admission.
        """
        self._service = service
        self._event = event
        self.send_to_user = send_to_user
        self._runtime_name = runtime_name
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
        session = self._turn.session
        active_turn = session.active_turn
        return AgentSessionStatus(
            ref=AgentSessionRef(session.runtime_name, session.id),
            state=session.state,
            pending_turn_count=session.pending_turn_count,
            active_turn_id=active_turn.id if active_turn is not None else None,
        )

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
        return await self._service.run_turn(
            umo=session.umo,
            input_message=input_message,
            send_to_user=self.send_to_user if send_to_user is None else send_to_user,
            source_event=self._event,
            conversation_id=session.id,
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
            self._turn.session.umo,
            input_message,
            self._event,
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
            input.send_to_user = self.send_to_user
            return self._turn.steer(input)


class _PluginBackgroundEvent(AgentWakeupEvent):
    """Run a plugin task without emitting messages to its originating session."""

    async def send(self, message: MessageChain) -> None:
        """Suppress direct event delivery; the result remains queryable.

        Args:
            message: Message chain requested by a background hook.
        """

    async def send_streaming(
        self, generator: AsyncGenerator[MessageChain], use_fallback: bool = False
    ) -> None:
        """Close the stream without producing or delivering output.

        Args:
            generator: Stream requested by a background hook.
            use_fallback: Compatibility argument; neither mode delivers output.
        """
        await generator.aclose()


_PLUGIN_SUBAGENT_FIELDS = (
    "agent_id",
    "name",
    "runtime",
    "sender",
    "turn_id",
    "state",
    "task",
    "created_at",
    "started_at",
    "finished_at",
    "completed_steps",
    "updated_at",
    "result",
    "error",
    "cancel_requested",
)


def _plugin_subagent_snapshot(snapshot: dict) -> dict:
    """Project a task snapshot onto the public plugin SDK contract."""
    return {key: snapshot[key] for key in _PLUGIN_SUBAGENT_FIELDS if key in snapshot}


class AgentService:
    """Core integration shared by programmatic agent callers."""

    def __init__(self, context: Context, runtimes: dict[str, AgentRuntime]) -> None:
        """Bind plugin-facing agent operations to lifecycle-owned runtime instances.

        Args:
            context: Core input preparation and platform delivery services.
            runtimes: Registry shared with execution and configuration management.
        """
        self.context = context
        self._runtimes = runtimes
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

    def _make_event(
        self,
        umo: str,
        content: Sequence[InputComponent],
        source_event: AstrMessageEvent | None,
    ) -> AgentWakeupEvent:
        """Adapt portable input to plugin event contracts without owning execution.

        Args:
            umo: Already resolved target, including conversation isolation.
            content: Ordered immutable plain, image and file components.
            source_event: Optional trusted source of caller identity.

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
        permissions = (
            AgentPermissions.from_event(source_event)
            if source_event is not None
            else AgentPermissions()
        )
        event = AgentWakeupEvent(
            context=self.context,
            session=session,
            platform_meta=platform.meta(),
            prompt=format_input_content(content),
            source="plugin",
            role=permissions.role.value,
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

    async def _background_caller(self) -> tuple[AstrAgentRuntime, SubAgentContext]:
        """Bind a live plugin event to its existing native main conversation."""
        from astrbot.core.agent.tool import ToolSet
        from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
        from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
        from astrbot.core.astr_agent_runtime.subagents.store import AgentScope

        if self._closed:
            raise RuntimeError("Agent service is unavailable")
        event = current_message_event.get()
        if (
            event is None
            or not event._execution_active
            or isinstance(event, AgentWakeupEvent)
        ):
            raise ValueError("A live incoming plugin event is required")
        umo = event.unified_msg_origin
        cfg = self.context.get_config(umo=umo)
        agent = cfg.get("agent", {})
        limits = agent.get("config", {}).get("subagents", {})
        runtime = self._runtimes.get("astrbot")
        if (
            agent.get("runtime", "astrbot") != "astrbot"
            or not isinstance(runtime, AstrAgentRuntime)
            or not limits.get("enabled", False)
            or cfg.get("provider_settings", {}).get("enable") is False
        ):
            raise ValueError("Native background agents are disabled for this profile")
        cid = await self.context.conversation_manager.get_curr_conversation_id(umo)
        if not cid:
            raise ValueError("An existing main conversation is required")
        parent = await runtime.open_session(umo, session_id=cid)
        current_id = await self.context.conversation_manager.get_curr_conversation_id(
            umo
        )
        if self._closed:
            raise RuntimeError("Agent service is unavailable")
        if not event._execution_active or current_message_event.get() is not event:
            raise ValueError("A live incoming plugin event is required")
        if current_id != parent.id:
            raise ValueError("The active main conversation changed")
        return runtime, SubAgentContext(
            context=self.context,
            event=event,
            permissions=AgentPermissions.from_event(event),
            agent_session=AgentSessionRef("astrbot", parent.id),
            _runtime=runtime,
            subagent_scope=AgentScope(umo, parent.id),
            delegable_tools=ToolSet(),
            plugin_tools=ToolSet(),
            plugin_skills=[],
            send_to_user=False,
            sdk_limits=deepcopy(limits),
        )

    async def spawn_subagent(self, *, text: str, name: str | None = None) -> dict:
        """Submit a text task without running or waking the main agent.

        Args:
            text: Nonempty task prompt.
            name: Optional nonempty display name for the worker.

        Returns:
            Initial task snapshot including `agent_id` and `state`.
            The worker may still be queued when this returns.

        Raises:
            ValueError: If the prompt or name is invalid, there is no
                live incoming message with a sender ID, native
                subagents are unavailable for the profile, or the main
                conversation is missing or changes during admission.
            RuntimeError: If the agent service is closed or the plugin task queue
                is full (`queue_full`).
            PermissionError: If called from a subagent execution.
        """
        from astrbot.core.astr_agent_runtime.subagents.context import (
            in_subagent_execution,
        )

        if in_subagent_execution.get():
            raise PermissionError("Subagents cannot create background subagents")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Nonempty task text is required")
        runtime, caller = await self._background_caller()
        source = caller.event
        if active_event_registry.get_background_stop_signal(source).is_set():
            raise ValueError("Cannot use subagents after the session was stopped")
        permissions = AgentPermissions.from_event(source)
        event = _PluginBackgroundEvent(
            context=self.context,
            session=MessageSession.from_str(source.unified_msg_origin),
            platform_meta=source.platform_meta,
            prompt=text,
            source="plugin",
            role=permissions.role.value,
        )
        event.message_obj.sender.user_id = source.get_sender_id()
        event.message_obj.sender.nickname = source.get_sender_name()
        event.message_obj.self_id = source.get_self_id()
        event.message_obj.group_id = source.get_group_id()
        event.plugins_name = (
            None if source.plugins_name is None else list(source.plugins_name)
        )
        persona_id = source.get_extra("_trace_persona_id")
        if isinstance(persona_id, str):
            event.set_extra("_trace_persona_id", persona_id)
        snapshot = await runtime.spawn_agent(
            replace(caller, event=event, permissions=permissions),
            [{"type": "plain", "text": text}],
            name=name,
        )
        return _plugin_subagent_snapshot(snapshot)

    async def list_subagents(self) -> list[dict]:
        """List tasks in the current native conversation.

        Returns:
            Task metadata and state snapshots, without result text.

        Raises:
            ValueError: If there is no live incoming message, native
                subagents are unavailable for the profile, or the main
                conversation is missing or changes during admission.
            RuntimeError: If the agent service is closed.
        """
        runtime, caller = await self._background_caller()
        return [
            _plugin_subagent_snapshot(snapshot)
            for snapshot in runtime.subagents.list(caller)
        ]

    async def get_subagent_result(self, agent_id: str) -> dict:
        """Read task state and result without acknowledging delivery.

        Args:
            agent_id: Task ID returned by `spawn_subagent` or `list_subagents`.

        Returns:
            Current task snapshot, including result text or an error when
            available. Reading does not change the native delivery state.

        Raises:
            ValueError: If there is no live incoming message, native
                subagents are unavailable for the profile, or the main
                conversation is missing or changes during admission. Also raised if
                the agent ID is unknown in the current conversation.
            RuntimeError: If the agent service is closed.
        """
        runtime, caller = await self._background_caller()
        return _plugin_subagent_snapshot(
            runtime.subagents.inspect_result(caller, agent_id)
        )

    async def cancel_subagent(self, agent_id: str) -> dict:
        """Cancel a plugin task started by the current sender without deleting it.

        Args:
            agent_id: Task ID returned by `spawn_subagent` or `list_subagents`.

        Returns:
            The resulting task snapshot with `cancel_requested`. If the task
            was already terminal, use `state` to read its actual outcome.

        Raises:
            ValueError: If there is no live incoming message, native
                subagents are unavailable for the profile, or the main
                conversation is missing or changes during admission. Also raised if
                the agent ID is unknown in the current conversation.
            PermissionError: If the task was not started by the current sender
                through the plugin API.
            RuntimeError: If the agent service is closed.
        """
        runtime, caller = await self._background_caller()
        snapshot = await runtime.subagents.cancel(caller, agent_id)
        return _plugin_subagent_snapshot(snapshot)

    async def run_turn(
        self,
        *,
        umo: str,
        input_message: Sequence[InputComponent],
        send_to_user: bool = True,
        source_event: AstrMessageEvent | None = None,
        conversation_id: str | None = None,
        metadata: dict[str, JsonValue] | None = None,
        session_id: str | None = None,
    ) -> AgentRun:
        """Submit a configured runtime turn without waiting for model execution.

        Args:
            umo: Target conversation source, including existing isolation.
            input_message: Portable plain, image and file content.
            send_to_user: Automatically present runtime output and allow native
                send_message_to_user delivery. False exposes prepared messages
                through output.ready events instead. Explicit plugin sends are
                unaffected. History is saved regardless of this setting.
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
        if self._closed:
            raise RuntimeError("Agent service is unavailable")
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
        if runtime_name not in self._runtimes:
            raise RuntimeError(f"Agent runtime unavailable: {runtime_name}")
        options = (
            {"config": deepcopy(config.get("config", {}))}
            if conversation_id is None
            else None
        )
        content = tuple(input_message)
        event = self._make_event(umo, content, source_event)
        event.set_extra(
            "agent_metadata", deepcopy(metadata) if metadata is not None else {}
        )
        run = AgentRun(self, event, send_to_user, runtime_name, options, content)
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
                    event=event,
                    permissions=AgentPermissions.from_event(event),
                    content=run._content,
                    streaming=False,
                    send_to_user=run.send_to_user,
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
                    input.plugin_tools = prepared.plugin_tools
                    input.plugin_skills = prepared.plugin_skills
                    return True

                runtime = self._runtimes.get(run._runtime_name)
                if runtime is None:
                    raise RuntimeError(
                        f"Agent runtime unavailable: {run._runtime_name}"
                    )
                session = await runtime.open_session(
                    event.unified_msg_origin,
                    session_id=session_id,
                    input=input,
                    options=run._options,
                )
                session.runtime_name = run._runtime_name
                event.agent_session = AgentSessionRef(run._runtime_name, session.id)
                turn = await session.run_turn(input, admit=admit)
                active_event_registry.register_agent_stop_callback(
                    event, turn.request_stop
                )
                run._ready.set_result(turn)
                if run.send_to_user:
                    try:
                        await deliver_agent_turn(self.context, turn)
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
        """Stop accepted SDK calls and output handlers before host shutdown."""
        self._closed = True
        tasks = [run._task for run in self._runs if run._task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
