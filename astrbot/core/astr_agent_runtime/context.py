from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import (
    AgentPermissions,
    AgentSessionRef,
)
from astrbot.core.agent.tool import ToolSet
from astrbot.core.agent_chat import ActiveChat
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.computer import Computer
from astrbot.core.execution_services import ExecutionContext
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.skills.skill_manager import SkillInfo
from astrbot.core.star.context import Context


@dataclass
class AstrAgentContext:
    __pydantic_config__ = {"arbitrary_types_allowed": True}

    context: Context
    """The star context instance"""
    event: AstrMessageEvent
    """The message event associated with the agent context."""
    extra: dict[str, str] = Field(default_factory=dict)
    """Customized extra data."""
    permissions: AgentPermissions | None = None
    """Authorization captured for this input; independent of the session owner."""
    execution: ExecutionContext | None = None
    """Core authorization for this dispatch, including delegated tasks."""
    plugin_tools: ToolSet | None = None
    """Core-authorized plugin tools, separate from native runtime capabilities."""
    plugin_skills: list[SkillInfo] | None = None
    """Core-authorized plugin skills available for delegation."""
    agent_session: AgentSessionRef | None = None
    """The current agent's runtime address, retained when it delegates work."""
    _subagents: SubAgentService | None = None
    """Host delegation service available to authorized tools."""
    send_to_user: bool = True
    """Whether runtime-managed tools may deliver messages to platforms."""
    _output_chat: ActiveChat | None = None
    """Core delivery policy collecting prepared tool output, retained across native handoffs."""

    @property
    def computer(self) -> Computer:
        """Return a lazy view that rechecks this input's permissions on use."""
        from .computer_access import computer_for_context

        return computer_for_context(ContextWrapper(context=self))

    def __post_init__(self) -> None:
        """Resolve legacy SDK callers through the same authorization boundary."""
        if self.permissions is None:
            self.permissions = AgentPermissions.from_event(self.event)


AgentContextWrapper = ContextWrapper[AstrAgentContext]
