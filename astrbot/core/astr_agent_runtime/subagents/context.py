"""Main/worker ownership passed through the native AstrBot tool context."""

from contextvars import ContextVar

from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_runtime.context import AstrAgentContext

from .store import AgentScope

in_subagent_execution: ContextVar[bool] = ContextVar(
    "in_subagent_execution", default=False
)


@dataclass
class SubAgentContext(AstrAgentContext):
    """An execution's owner and delegable tools, without a synthetic parent agent ID."""

    subagent_scope: AgentScope | None = None
    delegable_tools: ToolSet = Field(default_factory=ToolSet)
    is_subagent: bool = False
    sdk_limits: dict | None = None
    """Programmatic calls use profile limits without replacing the delivery caller."""
