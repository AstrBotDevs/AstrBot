"""Manage the caller's remote MCP tasks."""

import json

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, MessageEventResult

from ..i18n import translate


class MCPTaskCommand:
    def __init__(self, context: star.Context) -> None:
        """Initialize the chat command.

        Args:
            context: AstrBot services for task lookup and localized replies.
        """
        self.context = context

    async def mcptask(self, event: AstrMessageEvent, args: str) -> None:
        """Route a task command to the caller's original session.

        Args:
            event: Command message with the caller and session identity.
            args: Action, local task handle and optional JSON input responses.
        """
        from astrbot.core.agent.mcp_tasks import manage_tasks

        parts = args.split(maxsplit=2) or ["list"]
        action = parts[0].lower()
        handle = parts[1] if len(parts) > 1 else ""
        responses = None
        error = None
        if action == "update" and len(parts) == 3:
            # GreedyStr collapses whitespace, including spaces inside JSON strings.
            try:
                payload = parts[2]
                if payload.startswith("{"):
                    raw = event.get_message_str()
                    payload = raw[raw.index("{") :]
                responses = json.loads(payload)
            except (ValueError, RecursionError):
                responses = None
            if not isinstance(responses, dict) or not responses:
                error = "mcptask_invalid_json"
        elif not (
            (action == "list" and len(parts) == 1)
            or (action in {"get", "cancel"} and len(parts) == 2)
        ):
            error = "mcptask_usage"

        if error:
            msg = translate(
                error, await self.context.get_locale(event.unified_msg_origin)
            )
        else:
            msg = await manage_tasks(self.context, event, action, handle, responses)
        event.set_result(MessageEventResult().message(msg).use_t2i(False))
