"""Own native session identity, execution queues and shutdown."""

from __future__ import annotations

import asyncio
import sys
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

from astrbot import logger
from astrbot.core.agent.runtime import AgentRuntime, AgentSession
from astrbot.core.db.conversation import ConversationStore

from .delegated_session import DelegatedAgentSession
from .session import NativeAgentSession

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


class AstrAgentRuntime(AgentRuntime):
    """Own the native session queue and lifecycle for each conversation."""

    uses_conversation_store = True

    def __init__(self, context: Context) -> None:
        """Bind provider lookup, native storage and runtime initialization.

        Args:
            context: Core services for native model selection and persistence.
        """
        self.context = context
        self._sessions: dict[tuple[str, str], NativeAgentSession] = {}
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
            options: Explicit worker or in-memory conversation settings.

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
            from .in_memory import InMemoryConversation

            memory = await InMemoryConversation.create(self.context, options)
            session = NativeAgentSession(uuid4().hex, memory=memory)
            if self._closed:
                await session.close()
                raise ValueError("AstrBot agent runtime closed during session creation")
            return session
        if profile not in {"main", "subagent"}:
            raise ValueError(f"Unknown built-in agent session profile: {profile}")
        if options.keys() - {"profile"}:
            raise ValueError("Cannot override an existing chat session's configuration")
        async with self._opening:
            if self._closed:
                raise ValueError("AstrBot agent runtime is closed")
            if session_id is not None:
                session = self._sessions.get((profile, session_id))
                if session is not None:
                    if not session.closed:
                        return session
                    await session.close()
            store = (
                ConversationStore(self.context.get_db())
                if profile == "subagent"
                else self.context.conversation_manager.event_store
            )
            if session_id is not None and await store.get_metadata(session_id) is None:
                raise ValueError("Agent conversation is missing")
            if profile == "subagent":
                session = DelegatedAgentSession(session_id or uuid4().hex, store=store)
            else:
                assert session_id is not None
                session = NativeAgentSession(
                    session_id,
                    load_record=self.context.conversation_manager.get_conversation_record,
                )
            if self._closed:
                await session.close()
                raise ValueError("AstrBot agent runtime closed during session creation")
            key = (profile, session.id)
            self._sessions[key] = session
            session.on_close = partial(self._sessions.pop, key, None)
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
