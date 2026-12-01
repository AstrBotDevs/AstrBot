"""Version 1 of the one-shot command protocol, also the trusted worker entry point."""

import json
import os
import runpy
import sys
from typing import Literal, TypedDict

MAX_FRAME = 64 * 1024


class CommandRequest(TypedDict):
    v: Literal[1]
    text: str


class CommandReply(TypedDict):
    v: Literal[1]
    reply: str | None


class CommandError(TypedDict):
    v: Literal[1]
    error: Literal["entry", "handler", "reply"]


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate isolated command protocol field.")
        fields[key] = value
    return fields


def encode(message: CommandRequest | CommandReply | CommandError) -> bytes:
    """Encode a single bounded UTF-8 JSON frame, terminated by EOF.

    Args:
        message: Command request or reply.

    Returns:
        Serialized frame.

    Raises:
        ValueError: The frame exceeds the protocol limit.
    """
    if any(
        isinstance(value, str) and len(value) > MAX_FRAME for value in message.values()
    ):
        raise ValueError("Isolated command frame exceeds 64 KiB.")
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_FRAME:
        raise ValueError("Isolated command frame exceeds 64 KiB.")
    return data


def decode(data: bytes | bytearray, field: Literal["text", "reply"]) -> str | None:
    """Validate the entire envelope before exposing its payload.

    Args:
        data: One complete frame.
        field: Expected payload field for this direction.

    Returns:
        Argument text, reply text or an explicit no-reply value.

    Raises:
        ValueError: The frame does not match the v1 protocol.
        RuntimeError: The worker reported a plugin failure.
    """
    if len(data) > MAX_FRAME:
        raise ValueError("Isolated command frame exceeds 64 KiB.")
    frame = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    if (
        not isinstance(frame, dict)
        or type(frame.get("v")) is not int
        or frame["v"] != 1
    ):
        raise ValueError("Invalid isolated command envelope.")
    if (
        field == "reply"
        and frame.keys() == {"v", "error"}
        and frame["error"] in ("entry", "handler", "reply")
    ):
        raise RuntimeError(f"Isolated command failed during {frame['error']}.")
    if frame.keys() != {"v", field}:
        raise ValueError("Invalid isolated command envelope.")
    value = frame[field]
    if not isinstance(value, str) and not (field == "reply" and value is None):
        raise ValueError("Invalid isolated command payload.")
    return value


if __name__ == "__main__":
    # Keep normal plugin output (including native writes to fd 1) off the wire.
    with os.fdopen(os.dup(1), "wb") as channel:
        os.dup2(2, 1)
        text = decode(sys.stdin.buffer.read(MAX_FRAME + 1), "text")
        error = "entry"
        try:
            handle = runpy.run_path("isolated.py")["handle"]
            error = "handler"
            reply = handle(text)
            error = "reply"
            if reply is not None and not isinstance(reply, str):
                raise TypeError("handle(text) must return str or None.")
            response = encode({"v": 1, "reply": reply})
        except Exception:
            # No plugin-controlled tracebacks or exception messages cross into the bot.
            response = encode({"v": 1, "error": error})
        channel.write(response)
