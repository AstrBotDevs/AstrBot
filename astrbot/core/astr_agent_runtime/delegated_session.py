"""Configuration and committed state for delegated native conversations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from astrbot.core.agent.message import Message, dump_messages, load_messages
from astrbot.core.astr_agent_runtime.session import NativeAgentSession
from astrbot.core.resource_settings import PersonaSelection

if TYPE_CHECKING:
    from astrbot.core.agent.prompt import PromptSection
    from astrbot.core.agent.runners.tool_loop_agent_runner import ContextUsageSnapshot
    from astrbot.core.db import BaseDatabase


@dataclass
class NativeConversation:
    """An open child conversation with resolved settings and committed history."""

    conversation_id: str
    provider_id: str
    instructions: str
    tools: PersonaSelection
    skills: PersonaSelection = None
    initial_dialogs: list[Message] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    runtime_config: dict = field(default_factory=dict)
    token_usage: int = 0


class DelegatedAgentSession(NativeAgentSession):
    """A private native conversation; scheduling is inherited from AgentSession."""

    def __init__(self, session_id: str, *, db: BaseDatabase) -> None:
        super().__init__(session_id, db=db)
        self.store = db.conversation_store
        self.conversation: NativeConversation | None = None
        self._usage_snapshot: ContextUsageSnapshot | None = None

    async def _commit_history(
        self,
        history: list[dict],
        token_usage: int | None,
        *,
        system_sections: tuple[PromptSection, ...] | None = None,
    ) -> None:
        """Commit the filtered history to the private conversation journal.

        Args:
            history: Canonical messages already filtered by native history handling.
            system_sections: Named instructions for this child.
            token_usage: Latest context usage, if available.
        """
        conversation = self.conversation
        if conversation is None:
            raise RuntimeError("Child conversation has not been prepared")
        await self.store.append(
            self.id,
            [
                {
                    "type": "conversation.updated",
                    "payload": {"changes": {}, "token_usage": token_usage or 0},
                }
            ],
            history=history,
            system_sections=system_sections,
            origin="system",
            link_display=False,
        )
        conversation.messages = load_messages(history)
        conversation.token_usage = token_usage or 0

    async def history(self) -> list[dict]:
        """Read the last complete persisted conversation state.

        Returns:
            Serialized messages including portable image data.
        """
        conversation = self.conversation
        return dump_messages(conversation.messages) if conversation else []
