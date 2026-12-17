"""Local, content-free measurements of final chat request components."""

import hashlib
import json
import secrets
from collections.abc import Sequence

from pydantic import BaseModel

# Process-scoped so neither account identifiers nor unsalted prompt digests
# survive in usage records. A restart starts a new comparison window.
_SECRET = secrets.token_bytes(32)
_MEDIA = frozenset(
    {
        "image",
        "image_url",
        "input_image",
        "input_audio",
        "audio",
        "video",
        "input_file",
        "document",
    }
)
_METADATA = frozenset(
    {"id", "type", "role", "name", "tool_call_id", "call_id", "signature"}
)


def _plain(value):
    return (
        value.model_dump(exclude_none=True) if isinstance(value, BaseModel) else value
    )


def _encode(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    raise TypeError("Unsupported request metadata")


def _fingerprint(value, key: bytes) -> bytes:
    encoded = json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), default=_encode
    )
    return hashlib.blake2b(encoded.encode("utf-8"), key=key, digest_size=16).digest()


def _tool_order(tools):
    for tool in tools or ():
        if isinstance(tool, dict):
            declaration = tool.get("function", tool)
            yield declaration.get("name") or tool.get("type")
        elif declarations := getattr(tool, "function_declarations", None):
            yield from (function.name for function in declarations)
        else:
            yield tuple(_plain(tool))


def _measure(value) -> tuple[int, int]:
    """Count content characters and media separately, without encoding binary bodies."""
    if isinstance(value, str):
        return len(value), 0
    if isinstance(value, dict):
        if (
            value.get("type") in _MEDIA
            or "inline_data" in value
            or "file_data" in value
        ):
            return 0, 1
        items = (part for name, part in value.items() if name not in _METADATA)
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        return 0, 0
    chars = media = 0
    for part in items:
        count, images = _measure(part)
        chars += count
        media += images
    return chars, media


def _user_input(message: dict) -> bool:
    if message.get("role") != "user":
        return False
    parts = message.get("parts", message.get("content"))
    return not (
        isinstance(parts, list)
        and parts
        and all(
            isinstance(part, dict)
            and ("function_response" in part or part.get("type") == "tool_result")
            for part in parts
        )
    )


def measure_wire_profile(
    messages: Sequence[object] | str,
    tools: Sequence[object] | None,
    system: object,
    *,
    scope: tuple,
    cached_content: str | None = None,
) -> dict:
    """Measure an adapter's final payload before handing it to the SDK.

    Args:
        messages: Native history, including the current input.
        tools: Actual ordered declarations after adapter overrides.
        system: Native system instructions, when separate from history.
        scope: Local route, audience, permission and persona identifiers.
        cached_content: Optional provider-owned prefix reference.

    Returns:
        Keyed static fingerprints and counts before and after the last user
        input. Character counts exclude media bodies and structural labels.
        These measurements do not imply a cache hit or a billable token count.
    """
    key = _fingerprint(scope, _SECRET)
    instructions = [_plain(system)] if system is not None else []
    history = tail = media = history_messages = tail_messages = 0
    if isinstance(messages, str):
        messages = ({"role": "user", "content": messages},)
    for item in messages:
        message = _plain(item)
        if isinstance(message, dict):
            if message.get("role") in ("system", "developer"):
                instructions.append(message)
                continue
            if _user_input(message):
                history += tail
                history_messages += tail_messages
                tail = tail_messages = 0
        chars, attachments = _measure(message)
        tail += chars
        media += attachments
        tail_messages += 1

    system_chars, _ = _measure(instructions)
    return {
        "system": _fingerprint((instructions, cached_content), key).hex(),
        "system_chars": system_chars,
        "tool_order": _fingerprint(list(_tool_order(tools)), key).hex(),
        "tools": _fingerprint(tools, key).hex(),
        "cached_reference": bool(cached_content),
        "history_messages": history_messages,
        "history_chars": history,
        "tail_messages": tail_messages,
        "tail_chars": tail,
        "media_parts": media,
    }
