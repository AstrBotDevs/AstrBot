"""Command Code's compatible routes: https://commandcode.ai/docs/provider."""

from collections.abc import Iterable
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

SESSION_HEADER = "CommandCode-Session-Id"


def is_command_code(config: dict) -> bool:
    """Recognize the preset and existing direct sources without matching by ID.

    Args:
        config: Merged provider settings or a source used for model discovery.

    Returns:
        Whether to apply Command Code conventions, including on preset gateways.
    """
    if config.get("provider") == "commandcode":
        return True
    base = str(config.get("api_base") or "").strip().rstrip("/")
    return base in {
        "https://api.commandcode.ai/provider/v1",
        "https://api.commandcode.ai/provider",
    }


def session_id(conversation_id: str | None) -> str:
    """Return a provider-safe value before the request enters its retry loop.

    Args:
        conversation_id: AstrBot conversation ID, not the platform session ID.

    Returns:
        The explicit or active agent ID, a deterministic UUID for unsupported
        IDs, or a fresh UUID for a standalone call without a conversation.
    """
    if not conversation_id:
        from astrbot.core.platform.astr_message_event import current_message_event

        event = current_message_event.get()
        conversation_id = getattr(
            getattr(event, "agent_session", None), "session_id", None
        )
    if not conversation_id:
        return str(uuid4())
    conversation_id = str(conversation_id)
    if (
        conversation_id.isascii()
        and conversation_id.isprintable()
        and len(conversation_id) <= 256
        and conversation_id == conversation_id.strip()
        and conversation_id.lower() not in {"null", "undefined"}
    ):
        return conversation_id
    return str(uuid5(NAMESPACE_URL, f"astrbot:commandcode:{conversation_id}"))


def model_ids(models: Iterable[Any], endpoint: str) -> list[str]:
    """Select models for one Command Code protocol.

    Args:
        models: SDK models from the shared catalog.
        endpoint: Route relative to the v1 base, such as `/messages`.

    Returns:
        Sorted IDs, retaining models from gateways that omit route metadata.
    """
    return sorted(
        model.id
        for model in models
        if (routes := getattr(model, "supported_endpoints", None)) is None
        or endpoint in routes
    )
