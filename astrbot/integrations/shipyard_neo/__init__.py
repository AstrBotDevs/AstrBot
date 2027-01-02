"""Main-agent integration for the Shipyard Neo SDK."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.computer.base import ComputerBooter


def add_agent_tools(tools: ToolSet, session: ComputerBooter | None) -> str:
    """Add Neo's SDK tools without starting a sandbox.

    Args:
        tools: Main-agent tools for this request.
        session: Cached session, if the configured sandbox has started.

    Returns:
        Instructions for the tools added to this request.
    """
    if session is not None:
        from astrbot.core.computer.providers.shipyard_neo import ShipyardNeoBooter

        if not isinstance(session, ShipyardNeoBooter):
            return ""

    from . import tools as neo_tools

    for tool in (
        neo_tools.GetExecutionHistoryTool(),
        neo_tools.AnnotateExecutionTool(),
        neo_tools.CreateSkillPayloadTool(),
        neo_tools.GetSkillPayloadTool(),
        neo_tools.CreateSkillCandidateTool(),
        neo_tools.ListSkillCandidatesTool(),
        neo_tools.EvaluateSkillCandidateTool(),
        neo_tools.PromoteSkillCandidateTool(),
        neo_tools.ListSkillReleasesTool(),
        neo_tools.RollbackSkillReleaseTool(),
        neo_tools.SyncSkillReleaseTool(),
    ):
        tools.add_tool(tool)

    return (
        "\n## Skill Lifecycle Workflow\n"
        "When user asks to create/update a reusable skill, use lifecycle tools instead of directly writing local skill folders.\n"
        "Preferred sequence:\n"
        "1) Use `astrbot_create_skill_payload` to store canonical payload content and get `payload_ref`.\n"
        "2) Use `astrbot_create_skill_candidate` with `skill_key` + `source_execution_ids` (and optional `payload_ref`) to create a candidate.\n"
        "3) Use `astrbot_promote_skill_candidate` to release: `stage=canary` for trial; `stage=stable` for production.\n"
        "For stable release, set `sync_to_local=true` to sync `payload.skill_markdown` into local `SKILL.md`.\n"
        "Do not treat ad-hoc generated files as reusable skills unless they are captured via payload/candidate/release.\n"
        "To update an existing skill, create a new payload/candidate and promote a new release version; avoid patching old local folders directly.\n"
    )
