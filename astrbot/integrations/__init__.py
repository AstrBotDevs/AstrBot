"""Optional SDK tools for the main agent, independent of Computer capabilities."""

from . import shipyard_neo

SANDBOX_TOOL_EXTENSIONS = {"shipyard_neo": shipyard_neo.add_agent_tools}
