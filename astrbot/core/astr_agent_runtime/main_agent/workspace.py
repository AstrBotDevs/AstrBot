"""Session workspace resolution and workspace-provided instructions."""

from __future__ import annotations

from pathlib import Path

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.context import Context
from astrbot.core.workspace import Workspace, resolve_session_root


async def resolve_workspace_path(umo: str, plugin_context: Context) -> Path:
    """Resolve the workspace path for the current request.

    Args:
        umo: Unified message origin.
        plugin_context: Star context containing the database instance.

    Returns:
        Workspace path used as cwd.
    """
    return await resolve_session_root(umo, getattr(plugin_context, "_db", None))


async def apply_workspace_instructions(
    event: AstrMessageEvent,
    req: ProviderRequest,
    plugin_context: Context,
) -> None:
    """Append the current workspace's EXTRA_PROMPT.md instructions when present.

    Args:
        event: Event identifying the workspace's session.
        req: Request receiving the workspace instructions.
        plugin_context: Workspace resolution services.
    """
    workspace_root = await resolve_workspace_path(
        event.unified_msg_origin,
        plugin_context,
    )
    extra_prompts: list[str] = []
    extra_prompt_path = workspace_root / "EXTRA_PROMPT.md"
    if extra_prompt_path.is_file():
        try:
            extra_prompt = (
                await Workspace.local(workspace_root).read("EXTRA_PROMPT.md")
            ).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to read workspace extra prompt for umo=%s from %s: %s",
                event.unified_msg_origin,
                extra_prompt_path,
                exc,
            )
        else:
            if extra_prompt:
                extra_prompts.append(f"From `{extra_prompt_path}`:\n{extra_prompt}")

    if not extra_prompts:
        return

    extra_prompt_text = "\n\n".join(extra_prompts)
    req._set_core_section(
        "workspace",
        "\n[Workspace Extra Prompt]\n"
        "The following instructions are loaded from the current workspace "
        "`EXTRA_PROMPT.md` file.\n"
        f"{extra_prompt_text}\n",
    )
