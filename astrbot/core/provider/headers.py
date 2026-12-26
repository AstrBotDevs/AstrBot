from astrbot import __version__

from . import command_code

DEFAULT_USER_AGENT = f"astrbot/{__version__}"
CONVERSATION_ID_HEADER = "x-astrbot-conversation-id"


def build_provider_headers(custom_headers: object = None) -> dict[str, str]:
    """Build provider headers with an overridable AstrBot user agent.

    Args:
        custom_headers: Optional header mapping from provider configuration.

    Returns:
        A new header dictionary with string values and one User-Agent header.
    """
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if isinstance(custom_headers, dict):
        for name, value in custom_headers.items():
            name, value = str(name), str(value)
            if name.lower() == "user-agent":
                if value.strip():
                    headers["User-Agent"] = value
            else:
                headers[name] = value
    return headers


def build_conversation_headers(
    conversation_id: str | None, provider_config: dict | None = None
) -> dict[str, str]:
    """Build request headers for a provider conversation.

    Args:
        conversation_id: AstrBot conversation ID to associate with the request.
        provider_config: Source settings for endpoint-specific session headers.

    Returns:
        Per-request headers, without mutating the shared SDK client.
    """
    headers = {CONVERSATION_ID_HEADER: str(conversation_id)} if conversation_id else {}
    if provider_config and command_code.is_command_code(provider_config):
        original = headers.get(CONVERSATION_ID_HEADER)
        # Keep correlation independent of Command Code's length and value rules.
        # Do not give the HTTP client an invalid header or invent a correlation ID.
        if original and not (
            original.isascii()
            and original.isprintable()
            and original == original.strip()
        ):
            del headers[CONVERSATION_ID_HEADER]
        custom = provider_config.get("custom_headers")
        if not isinstance(custom, dict) or not any(
            str(key).lower() == command_code.SESSION_HEADER.lower() for key in custom
        ):
            headers[command_code.SESSION_HEADER] = command_code.session_id(original)
    return headers
