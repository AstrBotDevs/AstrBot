"""AstrBot runtime delegation, scheduling, and result delivery across agent runtimes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from time import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from astrbot import logger
from astrbot.core.agent.events import UsageUpdated
from astrbot.core.agent.input import ImageInput, parse_input_content
from astrbot.core.agent.runtime import (
    AgentPermissions,
    AgentRuntime,
    AgentTurn,
    InputReceipt,
    TurnResult,
    TurnStatus,
)
from astrbot.core.agent_chat import ActiveChat, bind_chat_event
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.config_number import coerce_int_config
from astrbot.core.utils.session_lock import session_lock_manager

from .caller import AgentCaller
from .delivery import AgentResultDelivery
from .store import (
    AgentRecord,
    AgentScope,
    AgentState,
    DeliveryStage,
    SubAgentStore,
    TaskRecord,
)

if TYPE_CHECKING:
    from astrbot.core.agent.config import StoredAgentConfig
    from astrbot.core.agent.config_store import AgentConfigStore
    from astrbot.core.star.context import Context

    from .context import SubAgentContext


class SubAgentService:
    """Expose one session API while agent runtimes own their execution details."""

    def __init__(
        self,
        store: SubAgentStore,
        runtimes: dict[str, AgentRuntime],
        agent_configs: AgentConfigStore,
    ) -> None:
        self.agent_configs = agent_configs
        self.store = store
        self.runtimes = runtimes
        self._active: dict[str, ActiveChat] = {}
        self._workers: dict[str, asyncio.Task[None]] = {}
        self._deliveries: dict[str, dict[int, asyncio.Task[None]]] = {}
        self._callers: dict[AgentScope, AgentCaller] = {}
        self._task_callers: dict[tuple[str, int], AgentCaller] = {}
        self.delivery = AgentResultDelivery(store, self._callers)
        self._changed = asyncio.Condition()
        self._slots = asyncio.Condition()
        self._running: dict[str, int] = {}
        self._closing = False
        self._lifecycle_lock = asyncio.Lock()
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    async def start(self, context: Context) -> None:
        """Restore sessions and pending results without replaying interrupted inputs.

        Args:
            context: Application services with initialized platform adapters.
        """
        self.delivery.context = context
        await self.store.load()
        scopes = set()
        for agent in list(self.store.agents.values()):
            conversation = await context.conversation_manager.get_conversation(
                agent.scope.umo, agent.scope.conversation_id
            )
            if conversation is None:
                if agent.runtime == "astrbot":
                    await context._db.conversation_store.delete(
                        cid=agent.conversation_id, umo=agent.scope.umo
                    )
                await self.store.remove(agent)
                continue
            if conversation.user_id != agent.scope.umo:
                raise ValueError("Agent session belongs to another main conversation")
            if agent.runtime == "astrbot":
                metadata = await context._db.conversation_store.get_metadata(
                    agent.conversation_id
                )
                if metadata is None or metadata.umo != agent.scope.umo:
                    self.store.agents.pop(agent.agent_id)
                    continue
            for turn in agent.turns:
                if not turn.finished:
                    turn.state = AgentState.INTERRUPTED
                    turn.error = "Interrupted by restart. Completed steps were retained; inspect the input and use send_message to continue."
                    turn.finished_at = time()
            await self.store.save(agent)
            scopes.add(agent.scope)
        for scope in scopes:
            self.delivery.schedule(scope)

    def _caller(self, context: SubAgentContext) -> AgentCaller:
        """Resolve ownership and reject nested delegation or stopped sessions.

        Args:
            context: Main agent's bound tool context.

        Returns:
            Fresh caller services, scope, and tools.

        Raises:
            ValueError: If delegation is unavailable for this execution.
        """
        from .context import SubAgentContext

        if self._closing:
            raise ValueError("Cannot use subagents while AstrBot is shutting down")
        if not isinstance(context, SubAgentContext) or context.subagent_scope is None:
            raise ValueError("Subagent tools require a bound main conversation")
        permissions = context.permissions or AgentPermissions.from_event(context.event)
        if context.subagent_scope.principal != permissions.scope_principal:
            raise ValueError("Subagent scope belongs to another principal")
        if context.is_subagent:
            raise ValueError("Subagents cannot create or control further agents")
        if context.agent_session is None:
            raise ValueError("Subagent tools require an explicit parent agent session")
        if active_event_registry.get_background_stop_signal(context.event).is_set():
            raise ValueError("Cannot use subagents after the session was stopped")
        previous = self._callers.get(context.subagent_scope)
        caller = AgentCaller(
            context.context,
            context.event,
            context.subagent_scope,
            context.delegable_tools,
            context,
            limits=previous.limits if previous is not None else {},
        )
        self._callers[caller.scope] = caller
        return caller

    async def available_subagents(
        self, config_ids: list[str]
    ) -> list[StoredAgentConfig]:
        """Resolve enabled agents in profile order.

        Args:
            config_ids: Reusable configurations selected by this profile.

        Returns:
            Selected agents whose runtimes are registered.
        """
        if not config_ids:
            return []
        configs = await self.agent_configs.list(config_ids=config_ids)
        available = {}
        for item in configs:
            if not item.enabled:
                continue
            if item.runtime not in self.runtimes:
                logger.warning(
                    f"Skipping subagent configuration {item.config_id}: "
                    f"runtime {item.runtime!r} is unavailable"
                )
                continue
            available[item.config_id] = item
        return [available[key] for key in config_ids if key in available]

    async def spawn_configured(
        self,
        context: SubAgentContext,
        messages: list[dict],
        *,
        config_id: str | None = None,
        name: str | None = None,
    ) -> dict:
        """Resolve the chat's delegation policy before opening another agent.

        Args:
            context: Bound native parent execution and authorized capabilities.
            messages: Explicit structured task input.
            config_id: Optional reusable agent selected by the parent.
            name: Optional session display name.

        Returns:
            Public session identity and initial execution state.

        Raises:
            ValueError: If delegation, the agent_config, or its runtime is unavailable.
        """
        config = (
            context.context.get_config(umo=context.event.unified_msg_origin)
            .get("agent", {})
            .get("config", {})
        )
        policy = config.get("subagents", {})
        if not policy.get("enabled", False):
            raise ValueError("Subagents are disabled for this configuration profile")
        selection = policy.get("config_ids", [])
        agent_config = None
        if config_id is not None:
            if config_id not in selection:
                raise ValueError(
                    f"Agent configuration is not selected by this profile: {config_id}"
                )
            agent_config = await self.agent_configs.get(config_id)
            if not agent_config.enabled:
                raise ValueError(f"Agent configuration is disabled: {config_id}")
        elif not policy.get("allow_generic", True):
            available = await self.available_subagents(selection)
            if not available:
                raise ValueError("No specialized agents are available for this profile")
            if len(selection) != 1:
                choices = ", ".join(
                    f"{item.name} ({item.config_id})" for item in available
                )
                raise ValueError(f"Choose a config_id from: {choices}")
            agent_config = available[0]
            config_id = agent_config.config_id

        selected_runtime = "astrbot"
        selected_config = {}
        if agent_config is not None:
            selected_runtime, selected_config = (
                agent_config.runtime,
                agent_config.config,
            )
            name = name or agent_config.name
        runtime = self.runtimes.get(selected_runtime)
        if runtime is None:
            raise ValueError(f"Agent runtime unavailable: {selected_runtime}")
        selected_config = runtime.normalize_config(selected_config, delegated=True)
        result = await self.spawn(
            context,
            messages,
            runtime=selected_runtime,
            config=selected_config,
            config_id=config_id,
            name=name,
        )
        if config_id is not None:
            result["config_id"] = config_id
        return result

    async def spawn(
        self,
        context: SubAgentContext,
        messages: list[dict],
        *,
        runtime: str = "astrbot",
        config: dict | None = None,
        config_id: str | None = None,
        name: str | None = None,
    ) -> dict:
        """Accept a new agent session without waiting for its first model response.

        Args:
            context: Main execution owning the new session.
            messages: Explicit initial input components.
            runtime: Registered agent runtime name.
            config: Validated runtime configuration captured for this session.
            config_id: Optional source spec identity, retained as metadata.
            name: Optional display name.

        Returns:
            Public agent identity and initial execution metadata.

        Raises:
            ValueError: If input, runtime, or ownership is invalid.
        """
        caller = self._caller(context)
        parent = caller.agent_context.agent_session
        assert parent is not None
        content = parse_input_content(messages)
        messages = [item.model_dump(exclude_none=True) for item in content]
        if not isinstance(runtime, str) or runtime not in self.runtimes:
            raise ValueError(f"Unknown agent runtime: {runtime}")
        options: dict[str, Any] = {"config": deepcopy(config or {})}
        if config_id is not None:
            options["config_id"] = config_id
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name must be a nonempty string")
            options["name"] = name.strip()
        permissions = caller.agent_context.permissions or AgentPermissions.from_event(
            caller.event
        )
        send_to_user = caller.agent_context.send_to_user
        if runtime == "astrbot":
            from .native import open_native_child

            session = await open_native_child(
                self, caller, initial_config=options["config"]
            )
        else:
            with bind_chat_event(None):
                session = await self.runtimes[runtime].open_session(
                    options={"profile": "subagent", **options}
                )
        conversation_id = session.id
        async with self._lifecycle_lock:
            if not isinstance(conversation_id, str) or not conversation_id:
                raise ValueError("Agent runtime returned an empty conversation ID")
            if any(
                agent.runtime == runtime and agent.conversation_id == conversation_id
                for agent in self.store.agents.values()
            ):
                raise ValueError(
                    "Agent runtime returned a conversation already owned by another agent"
                )
            agent = AgentRecord(
                agent_id=uuid4().hex,
                scope=caller.scope,
                runtime=runtime,
                name=options.get("name") or "worker",
                options=options,
                conversation_id=conversation_id,
                owner=caller.owner_metadata(),
                parent=parent,
                turns=[
                    TaskRecord(
                        1,
                        messages,
                        permissions=permissions,
                        send_to_user=send_to_user,
                    )
                ],
                next_turn_id=2,
            )
            registered = False
            try:
                if self._closing:
                    raise ValueError(
                        "Cannot open an agent while AstrBot is shutting down"
                    )
                await self.store.save(agent)
                registered = True
                if runtime == "astrbot":
                    # Publish the mapping first so main listings never see the child.
                    await caller.context._db.conversation_store.create(
                        cid=conversation_id,
                        umo=caller.scope.umo,
                        platform_id=caller.event.get_platform_id(),
                    )
            except BaseException:
                try:
                    await session.close()
                    if registered:
                        await caller.context._db.conversation_store.delete(
                            cid=conversation_id, umo=caller.scope.umo
                        )
                        await self.store.remove(agent)
                except Exception:
                    logger.exception(
                        "Unable to clean up an unregistered agent conversation"
                    )
                raise
            self.store.agents[agent.agent_id] = agent
            self._bind_turn_caller(agent.agent_id, 1, caller)
            self._schedule(agent, caller)
            return agent.describe()

    async def send(
        self, context: SubAgentContext, agent_id: str, messages: list[dict]
    ) -> dict:
        """Accept follow-up input, merging only when its runtime confirms safe delivery.

        Args:
            context: Current main execution owning the agent.
            agent_id: Public agent ID.
            messages: Structured follow-up input.

        Returns:
            Acceptance metadata; execution continues asynchronously.
        """
        async with self._lifecycle_lock:
            caller = self._caller(context)
            content = parse_input_content(messages)
            messages = [item.model_dump(exclude_none=True) for item in content]
            agent = self.store.get(agent_id, caller.scope)
            policy = (
                caller.context.get_config(umo=caller.scope.umo)
                .get("agent", {})
                .get("config", {})
                .get("subagents", {})
            )
            if not policy.get("allow_generic", True):
                config_id = agent.options.get("config_id")
                if config_id is None:
                    raise ValueError("Generic subagents are disabled for this profile")
                if config_id not in policy.get("config_ids", []):
                    raise ValueError(
                        f"Agent configuration is not selected: {config_id}"
                    )
                selected = await self.agent_configs.get(config_id)
                if not selected.enabled or selected.runtime != agent.runtime:
                    raise ValueError(f"Agent configuration is unavailable: {config_id}")
            runtime = self.runtimes.get(agent.runtime)
            if runtime is None:
                raise ValueError(f"Agent runtime unavailable: {agent.runtime}")
            turn = TaskRecord(
                agent.next_turn_id,
                messages,
                permissions=caller.agent_context.permissions
                or AgentPermissions.from_event(caller.event),
                send_to_user=caller.agent_context.send_to_user,
            )
            previous = agent.turns[-1]
            # Image input needs a new native turn. Later text must not overtake it.
            queue_turn = agent.runtime == "astrbot" and (
                any(isinstance(item, ImageInput) for item in content)
                or (
                    previous.state == AgentState.PENDING
                    and previous.turn_id not in self._deliveries.get(agent.agent_id, {})
                )
            )
            owner = caller.owner_metadata()
            previous_owner = agent.owner
            agent.next_turn_id += 1
            agent.turns.append(turn)
            agent.owner = owner
            try:
                await self.store.save(agent)
            except BaseException:
                if turn in agent.turns:
                    agent.turns.remove(turn)
                agent.next_turn_id -= 1
                agent.owner = previous_owner
                raise
            self._bind_turn_caller(agent.agent_id, turn.turn_id, caller)
            chat = self._active.get(agent.agent_id)
            if (
                chat is not None
                and not queue_turn
                and (turn.send_to_user or chat.event is caller.event)
            ):
                receipt = chat.steer(
                    caller.build_input(content, turn.permissions),
                    caller.event,
                    send_to_user=turn.send_to_user,
                )
                if receipt is not None:
                    task = asyncio.create_task(
                        self._confirm_follow_up(agent, turn, receipt)
                    )
                    self._deliveries.setdefault(agent.agent_id, {})[turn.turn_id] = task
            self._schedule(agent, caller)
            return {**agent.describe(), "accepted": True}

    async def _confirm_follow_up(
        self, agent: AgentRecord, turn: TaskRecord, receipt: InputReceipt
    ) -> None:
        """Remove queued input only after its runtime has durably consumed it.

        Args:
            agent: Agent receiving the follow-up.
            turn: Queue entry retained until delivery is confirmed.
            receipt: Runtime's safe-boundary receipt.
        """
        try:
            if await receipt:
                agent.turns.remove(turn)
                self._release_turn_caller(agent.agent_id, turn.turn_id)
                await self.store.save(agent)
        finally:
            del self._deliveries[agent.agent_id][turn.turn_id]

    def list(self, context: SubAgentContext) -> list[dict]:
        """List sessions visible to the calling main conversation.

        Args:
            context: Bound main execution.

        Returns:
            Runtime-independent session metadata.
        """
        return [
            agent.describe() for agent in self.store.list(self._caller(context).scope)
        ]

    async def result(self, context: SubAgentContext, agent_id: str) -> dict:
        """Read and acknowledge a terminal result without deleting it.

        Args:
            context: Bound main execution.
            agent_id: Public agent ID.

        Returns:
            Current state and optional result with a history receipt.
        """
        agent = self.store.get(agent_id, self._caller(context).scope)
        turn = agent.current
        if turn.finished and turn.delivery != DeliveryStage.COMMITTED:
            turn.delivery = DeliveryStage.OBSERVED
            await self.store.save(agent)
        return agent.describe(turn, result=True)

    async def wait(
        self, context: SubAgentContext, agent_ids: list[str], timeout_ms: int, mode: str
    ) -> dict:
        """Wait for a fixed snapshot of executions without cancelling them on timeout.

        Args:
            context: Bound main execution.
            agent_ids: Nonempty list of owned agents.
            timeout_ms: Wait budget from zero to sixty seconds.
            mode: Whether any or all selected executions must finish.

        Returns:
            Finished results, timeout state, and result receipts.

        Raises:
            ValueError: If IDs or waiting options are invalid.
        """
        scope = self._caller(context).scope
        if (
            not agent_ids
            or not isinstance(agent_ids, list)
            or mode not in ("any", "all")
        ):
            raise ValueError("agent_ids must be nonempty and mode must be any or all")
        if (
            not isinstance(timeout_ms, int)
            or isinstance(timeout_ms, bool)
            or not 0 <= timeout_ms <= 60000
        ):
            raise ValueError("timeout_ms must be between 0 and 60000")
        selected = [
            (agent, agent.current)
            for agent in [
                self.store.get(agent_id, scope) for agent_id in dict.fromkeys(agent_ids)
            ]
        ]

        def ready() -> bool:
            return (all if mode == "all" else any)(
                turn.finished for _, turn in selected
            )

        timed_out = False
        async with self._changed:
            if not ready():
                try:
                    await asyncio.wait_for(
                        self._changed.wait_for(ready), timeout_ms / 1000
                    )
                except TimeoutError:
                    timed_out = True
        results = []
        for agent, turn in selected:
            if turn.finished:
                if turn.delivery != DeliveryStage.COMMITTED:
                    turn.delivery = DeliveryStage.OBSERVED
                    await self.store.save(agent)
            results.append(agent.describe(turn, result=True))
        return {
            "agents": results,
            "timed_out": timed_out,
            "receipts": [item["receipt"] for item in results if "receipt" in item],
        }

    async def cancel(self, context: SubAgentContext, agent_id: str) -> dict:
        """Cancel one agent's accepted inputs while keeping its conversation reusable.

        Args:
            context: Main execution owning the agent.
            agent_id: Public agent ID.

        Returns:
            Current result and cancellation status.
        """
        caller = self._caller(context)
        agent = self.store.get(agent_id, caller.scope)
        active = self._active.get(agent.agent_id)
        if active is not None:
            await active.turn.cancel()
        task = self._workers.get(agent_id)
        if task is not None:
            active_event_registry.cancel_background_task(task)
            await asyncio.gather(task, return_exceptions=True)
            if self._workers.get(agent_id) is task:
                self._workers.pop(agent_id)
        self._stop_pending(agent, AgentState.CANCELLED, "Cancelled by caller")
        await self.store.save(agent)
        self.delivery.schedule(agent.scope)
        async with self._changed:
            self._changed.notify_all()
        return {**agent.describe(result=True), "cancel_requested": True}

    def _schedule(self, agent: AgentRecord, caller: AgentCaller) -> None:
        """Retain one driver per agent, with all inputs serialized through that driver.

        Args:
            agent: Session with accepted pending input.
            caller: Current session owner and permissions.
        """
        task = self._workers.get(agent.agent_id)
        if task is None or task.done():
            task = asyncio.create_task(self._drive(agent, caller))
            self._workers[agent.agent_id] = task
            active_event_registry.register_background_task(caller.event, task)

            def completed(done: asyncio.Task[None]) -> None:
                if (
                    self._workers.get(agent.agent_id) is not done
                    or not done.cancelled()
                ):
                    return
                # A cancellation before coroutine entry cannot execute _drive's
                # finally. Mark its inputs synchronously before accepting more.
                self._workers.pop(agent.agent_id)
                state = (
                    AgentState.INTERRUPTED if self._closing else AgentState.CANCELLED
                )
                self._stop_pending(agent, state, "Stopped before execution started")
                cleanup = asyncio.create_task(self._flush_stopped(agent))
                self._cleanup_tasks.add(cleanup)
                cleanup.add_done_callback(self._cleanup_tasks.discard)

            task.add_done_callback(completed)

    def _bind_turn_caller(
        self, agent_id: str, turn_id: int, caller: AgentCaller
    ) -> None:
        self._task_callers[(agent_id, turn_id)] = caller
        active_event_registry.retain_temp_files(caller.event)

    def _release_turn_caller(self, agent_id: str, turn_id: int) -> None:
        caller = self._task_callers.pop((agent_id, turn_id), None)
        if caller is not None:
            active_event_registry.release_temp_files(caller.event)

    def _stop_pending(self, agent: AgentRecord, state: AgentState, error: str) -> None:
        """Terminate accepted inputs without resetting or discarding the conversation.

        Args:
            agent: Session whose unfinished inputs should stop.
            state: Cancellation or interruption outcome.
            error: Explanation retained with each unprocessed input.
        """
        for turn in agent.turns:
            if not turn.finished:
                turn.state, turn.error, turn.finished_at = state, error, time()
                self._release_turn_caller(agent.agent_id, turn.turn_id)

    async def _flush_stopped(self, agent: AgentRecord) -> None:
        """Persist cancellation that happened before driver startup.

        Args:
            agent: Session whose accepted inputs have already been terminated.
        """
        try:
            await self.store.save(agent)
            async with self._changed:
                self._changed.notify_all()
            self.delivery.schedule(agent.scope)
        except Exception:
            logger.exception("Unable to save cancelled agent %s", agent.agent_id)

    @asynccontextmanager
    async def _slot(self, umo: str, limit: int) -> AsyncIterator[None]:
        """Share execution capacity across agents and owner scopes in one UMO.

        Args:
            umo: Session whose capacity is limited.
            limit: Maximum simultaneous prompts.

        Yields:
            A held execution slot, released on every exit path.
        """
        async with self._slots:
            await self._slots.wait_for(lambda: self._running.get(umo, 0) < limit)
            self._running[umo] = self._running.get(umo, 0) + 1
        try:
            yield
        finally:
            async with self._slots:
                self._running[umo] -= 1
                if not self._running[umo]:
                    del self._running[umo]
                self._slots.notify_all()

    async def _execute(
        self, agent: AgentRecord, turn: TaskRecord, caller: AgentCaller, limit: int
    ) -> str:
        """Execute one accepted turn through its selected agent runtime.

        Args:
            agent: Stable public agent session.
            turn: Input being executed.
            caller: Current scope and permissions.
            limit: Concurrent prompt limit for the UMO.

        Returns:
            Final runtime response text.
        """
        async with self._slot(agent.scope.umo, limit):
            turn.state, turn.started_at = AgentState.RUNNING, time()
            await self.store.save(agent)
            if agent.runtime == "astrbot":
                from .native import open_native_child

                session = await open_native_child(
                    self, caller, session_id=agent.conversation_id
                )
            else:
                with bind_chat_event(None):
                    session = await self.runtimes[agent.runtime].open_session(
                        session_id=agent.conversation_id,
                        options={"profile": "subagent"},
                    )
            if session.id != agent.conversation_id:
                raise ValueError("Agent runtime returned a different session")
            session.runtime_name = agent.runtime

            async def dispatch(handle: AgentTurn) -> TurnResult:
                chat = ActiveChat(handle, caller.event, turn.send_to_user)
                self._active[agent.agent_id] = chat
                try:
                    if agent.runtime != "astrbot":
                        return await chat.execute()
                    from .native import run_native_child

                    async with session_lock_manager.acquire_lock(session.id):
                        with bind_chat_event(caller.event):
                            return await run_native_child(
                                session, caller, chat, turn.turn_id
                            )
                finally:
                    self._active.pop(agent.agent_id, None)

            with bind_chat_event(None):
                handle = await session.run_turn(
                    caller.build_input(
                        parse_input_content(turn.messages), turn.permissions
                    ),
                    dispatch=dispatch,
                )

            async def observe_progress() -> None:
                async for event in handle.events():
                    if not isinstance(event.payload, UsageUpdated):
                        continue
                    steps = event.payload.metrics.steps
                    if steps is None or steps == turn.completed_steps:
                        continue
                    turn.completed_steps = steps
                    try:
                        await self.store.save(agent)
                    except Exception:
                        logger.warning(
                            "Unable to persist progress for agent %s",
                            agent.agent_id,
                            exc_info=True,
                        )

            progress = asyncio.create_task(observe_progress())
            try:
                result = await handle.result()
                await progress
                if result.metrics.steps is not None:
                    turn.completed_steps = result.metrics.steps
                    await self.store.save(agent)
                if result.status == TurnStatus.CANCELLED:
                    raise asyncio.CancelledError()
                if result.status == TurnStatus.FAILED:
                    raise RuntimeError(
                        result.error.message
                        if result.error
                        else "Agent execution failed"
                    )
                return result.text
            except BaseException:
                progress.cancel()
                await asyncio.gather(progress, return_exceptions=True)
                await handle.cancel()
                raise

    async def _drive(self, agent: AgentRecord, caller: AgentCaller) -> None:
        """Own all execution transitions and route every outcome through one exit path.

        Args:
            agent: Session whose inputs should be drained serially.
            caller: Owner supplied when work was scheduled.
        """
        stopped = False
        try:
            while (
                turn := next(
                    (
                        item
                        for item in agent.turns
                        if item.state == AgentState.PENDING
                        and (agent.agent_id, item.turn_id) in self._task_callers
                    ),
                    None,
                )
            ) is not None:
                caller = self._task_callers[(agent.agent_id, turn.turn_id)]
                config = caller.limits
                limit = coerce_int_config(
                    config.get("max_concurrent_agents", 3),
                    default=3,
                    min_value=1,
                    field_name="subagent.max_concurrent_agents",
                )
                timeout = coerce_int_config(
                    config.get("task_timeout", 600),
                    default=600,
                    min_value=1,
                    field_name="subagent.task_timeout",
                )
                outcome, result, error = AgentState.FAILED, None, None
                try:
                    result = await asyncio.wait_for(
                        self._execute(agent, turn, caller, limit),
                        max(0, timeout - (time() - turn.created_at)),
                    )
                    outcome = AgentState.COMPLETED
                except TimeoutError:
                    outcome, error = (
                        AgentState.TIMED_OUT,
                        "Agent task timed out, including queue time",
                    )
                    active = self._active.get(agent.agent_id)
                    if active is not None:
                        await active.turn.cancel()
                except asyncio.CancelledError:
                    stopped = True
                    outcome = (
                        AgentState.INTERRUPTED
                        if self._closing
                        else AgentState.CANCELLED
                    )
                    error = (
                        "Interrupted by service shutdown"
                        if self._closing
                        else "Agent execution was cancelled"
                    )
                    active = self._active.get(agent.agent_id)
                    if active is not None:
                        await active.turn.cancel()
                    raise
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    logger.exception(
                        "Agent %s failed through runtime %s",
                        agent.agent_id,
                        agent.runtime,
                    )
                finally:
                    # Keep the active turn visible until steering receipts have
                    # retired their queue entries. Waiters must never snapshot
                    # an input that is about to merge into this turn.
                    try:
                        deliveries = list(
                            self._deliveries.get(agent.agent_id, {}).values()
                        )
                        if deliveries:
                            await asyncio.gather(*deliveries, return_exceptions=False)
                    finally:
                        turn.state, turn.result, turn.error = outcome, result, error
                        turn.finished_at = time()
                        self._release_turn_caller(agent.agent_id, turn.turn_id)
                        try:
                            await self.store.save(agent)
                        finally:
                            async with self._changed:
                                self._changed.notify_all()
                            self.delivery.schedule(agent.scope)
        finally:
            self._workers.pop(agent.agent_id, None)
            if (
                stopped
                or self._closing
                or active_event_registry.get_background_stop_signal(
                    caller.event
                ).is_set()
            ):
                self._stop_pending(
                    agent,
                    AgentState.INTERRUPTED if self._closing else AgentState.CANCELLED,
                    "Execution stopped before this input was processed",
                )
                await self.store.save(agent)
            elif any(
                item.state == AgentState.PENDING
                and (agent.agent_id, item.turn_id) in self._task_callers
                for item in agent.turns
            ):
                self._schedule(agent, self._callers.get(agent.scope, caller))

    async def close(self) -> None:
        """Stop active executions, flush records, then close agent runtime resources."""
        async with self._lifecycle_lock:
            if self._closing:
                return
            self._closing = True
        await self.delivery.close()
        tasks = list(self._workers.values())
        for task in tasks:
            active_event_registry.cancel_background_task(task)
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*self._cleanup_tasks, return_exceptions=True)
        for agent in self.store.agents.values():
            self._stop_pending(
                agent, AgentState.INTERRUPTED, "Interrupted by service shutdown"
            )
            await self.store.save(agent)
        for runtime in self.runtimes.values():
            await runtime.close()
