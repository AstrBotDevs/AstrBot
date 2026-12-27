"""Own all built-in sessions; Core never owns their runners or history writes."""

from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING

from astrbot import logger
from astrbot.core.agent.runtime import AgentRuntime, AgentSession

from .delegated_session import DelegatedAgentSession
from .main_session import MainAgentSession
from .subagents.caller import AgentCaller

if TYPE_CHECKING:
    from astrbot.core.agent.config_store import AgentConfigStore
    from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.star.context import Context


class AstrAgentRuntime(AgentRuntime):
    """AstrBot host services around native main and delegated execution."""

    uses_conversation_store = True

    def __init__(
        self,
        context: Context,
        *,
        agent_configs: AgentConfigStore,
        subagents: SubAgentService,
    ) -> None:
        """Bind native execution to explicit configuration and delegation services.

        Args:
            context: Host provider, plugin, platform and conversation services.
            agent_configs: Shared storage for reusable agent configurations.
            subagents: Delegation scheduler sharing the application's runtime registry.
        """
        self.context = context
        self.agent_configs = agent_configs
        self.subagents = subagents
        self._sessions: dict[
            tuple[str, str], MainAgentSession | DelegatedAgentSession
        ] = {}
        self._opening = asyncio.Lock()
        self._closed = False

    def normalize_config(self, config: dict, *, delegated: bool = False) -> dict:
        """Validate native options and apply role-appropriate defaults.

        Args:
            config: Native model, persona, execution and delegation options.
            delegated: Whether to retain only reusable persona/model overrides.

        Returns:
            Validated native configuration.
        """
        from astrbot.core.config.agent import normalize_agent

        return normalize_agent(
            {"runtime": "astrbot", "config": config}, delegated=delegated
        )["config"]

    def referenced_config_ids(self, config: dict) -> list[str]:
        """Return configured delegation targets, including disabled selections.

        Args:
            config: Native runtime configuration.

        Returns:
            Stable agent_config IDs referenced by this configuration.
        """
        return list(config.get("subagents", {}).get("config_ids", []))

    async def spawn_agent(
        self,
        context: SubAgentContext,
        messages: list[dict],
        *,
        config_id: str | None = None,
        name: str | None = None,
    ) -> dict:
        """Resolve this runtime's delegation policy before opening another agent.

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
            self.context.get_config(umo=context.event.unified_msg_origin)
            .get("agent", {})
            .get("config", {})
        )
        policy = config.get("subagents", {})
        if not policy.get("enabled", False):
            raise ValueError("Subagents are disabled for this configuration profile")
        selected_runtime = "astrbot"
        selected_config = self.normalize_config({}, delegated=True)
        if config_id is not None:
            if config_id not in policy.get("config_ids", []):
                raise ValueError(
                    f"Agent configuration is not selected by this profile: {config_id}"
                )
            agent_config = await self.agent_configs.get(config_id)
            if not agent_config.enabled:
                raise ValueError(f"Agent configuration is disabled: {config_id}")
            selected_runtime, selected_config = (
                agent_config.runtime,
                agent_config.config,
            )
            name = name or agent_config.name
        runtime = self.subagents.runtimes.get(selected_runtime)
        if runtime is None:
            raise ValueError(f"Agent runtime unavailable: {selected_runtime}")
        selected_config = runtime.normalize_config(selected_config, delegated=True)
        return await self.subagents.spawn(
            context,
            messages,
            runtime=selected_runtime,
            config=selected_config,
            config_id=config_id,
            name=name,
        )

    async def initialize(self) -> None:
        """Initialize native execution environments before plugins can use them."""
        if sys.platform == "win32" and any(
            config.get("provider_settings", {}).get("computer_use_runtime") == "local"
            for config in self.context.astrbot_config_mgr.confs.values()
        ):
            try:
                from .computer.process_sandbox.windows_setup import (
                    initialize_windows_sandbox,
                )

                await asyncio.to_thread(initialize_windows_sandbox)
            except Exception as exc:
                logger.warning(f"Windows Local sandbox is unavailable: {exc}")

    async def open_session(
        self,
        *,
        session_id: str | None = None,
        options: dict | None = None,
    ) -> AgentSession:
        """Open an exact chat or worker, or create an independent execution.

        Args:
            session_id: Persisted identity already selected by the host.
            options: Explicit worker or standalone configuration.

        Returns:
            The live owner of the requested native conversation.

        Raises:
            ValueError: If the runtime is closed or the requested session is invalid.
        """
        if self._closed:
            raise ValueError("AstrBot agent runtime is closed")
        options = options or {}
        profile = options.get("profile", "main")
        if profile == "main" and session_id is None:
            from .standalone_session import StandaloneAgentSession

            session = await StandaloneAgentSession.create(self.context, options)
            if self._closed:
                await session.close()
                raise ValueError("AstrBot agent runtime closed during session creation")
            return session
        if profile not in {"main", "subagent"}:
            raise ValueError(f"Unknown built-in agent session profile: {profile}")
        if profile == "main" and options.keys() - {"profile"}:
            raise ValueError("Cannot override an existing chat session's configuration")
        caller = options.get("caller")
        async with self._opening:
            if self._closed:
                raise ValueError("AstrBot agent runtime is closed")
            if session_id is not None:
                session = self._sessions.get((profile, session_id))
                if session is not None:
                    if not session.closed:
                        if caller is not None and session.umo != caller.scope.umo:
                            raise ValueError("Agent session belongs to another UMO")
                        return session
                    await session.close()
            if profile == "subagent":
                if not isinstance(caller, AgentCaller):
                    raise ValueError("Opening a child requires an owning caller")
                session = await DelegatedAgentSession.open(
                    self, caller, options, session_id=session_id
                )
            else:
                assert session_id is not None
                store = self.context.conversation_manager.db.conversation_store
                record = await store.get_metadata(session_id)
                if (
                    record is None
                    or self.subagents.store.find_native_conversation(
                        record.umo, session_id
                    )
                    is not None
                ):
                    raise ValueError(
                        "Agent conversation is missing or belongs to another UMO"
                    )
                session = MainAgentSession(self, session_id, record.umo)
            if self._closed:
                await session.close()
                raise ValueError("AstrBot agent runtime closed during session creation")
            self._sessions[(profile, session.id)] = session
            return session

    async def close(self) -> None:
        """Stop all sessions before releasing the runtime's host services."""
        from .computer.computer_client import shutdown_local_booter

        self._closed = True
        async with self._opening:
            sessions = list(self._sessions.values())
        try:
            await asyncio.gather(*(session.close() for session in sessions))
        finally:
            self._sessions.clear()
            await shutdown_local_booter()
