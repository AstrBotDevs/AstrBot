"""Context Sanitizer for multi-turn conversations and agent execution.

Addresses Issue #10195:
- Strips historical reasoning chains (<think> blocks, unsigned ThinkPart) from prior completed turns.
- Compacts or truncates bulky historical tool call results (role='tool') from prior completed turns.
- Prunes historical image parts and heavy data URIs when sanitize_historical_images is enabled.
- Ensures the active/current turn retains full reasoning, tool execution, and multimedia content.
- Preserves OpenAI/Anthropic/Gemini protocol validity (tool_calls <-> role="tool" pairing).
- Operates non-destructively: returns new message objects without corrupting underlying persistent history.
- Supports both Message objects and raw dictionary formats.
"""

from __future__ import annotations

import re
from typing import Any

from ..message import Message, TextPart, ThinkPart
from .round_utils import starts_user_turn

_THINK_TAG_REGEX = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_DATA_URI_REGEX = re.compile(
    r"data:image\/[a-zA-Z0-9\+\-\.]+;base64,[A-Za-z0-9+/=]+",
    flags=re.IGNORECASE,
)


class ContextSanitizer:
    """Sanitizer for purifying historical messages before sending to LLM providers."""

    def __init__(
        self,
        sanitize_historical_thoughts: bool = True,
        sanitize_historical_tools: bool = False,
        max_historical_tool_result_chars: int = 500,
        sanitize_historical_images: bool = False,
    ) -> None:
        self.sanitize_historical_thoughts = sanitize_historical_thoughts
        self.sanitize_historical_tools = sanitize_historical_tools
        self.max_historical_tool_result_chars = max_historical_tool_result_chars
        self.sanitize_historical_images = sanitize_historical_images

    @staticmethod
    def find_last_user_index(
        messages: list[Message] | list[dict[str, Any]],
    ) -> int | None:
        """Find the last user input, excluding tool-generated continuation messages."""
        for i in range(len(messages) - 1, -1, -1):
            if starts_user_turn(messages[i]):
                return i
        return None

    def sanitize(
        self, messages: list[Message] | list[dict[str, Any]]
    ) -> list[Message] | list[dict[str, Any]]:
        """Sanitize historical messages while leaving the active/current turn intact.

        Args:
            messages: List of Message objects or dicts in the conversation context.

        Returns:
            A request view which reuses unchanged messages and the active turn.
        """
        if not messages:
            return messages

        if (
            not self.sanitize_historical_thoughts
            and not self.sanitize_historical_tools
            and not self.sanitize_historical_images
        ):
            return messages

        last_user_idx = self.find_last_user_index(messages)
        if last_user_idx is None or last_user_idx == 0:
            # No prior completed turns (e.g. first user turn or system-only)
            return messages

        result = messages
        for i in range(last_user_idx):
            projected = self._sanitize_historical_message(messages[i])
            if projected is not messages[i]:
                if result is messages:
                    result = messages.copy()
                result[i] = projected
        return result

    def _sanitize_historical_message(
        self, msg: Message | dict[str, Any]
    ) -> Message | dict[str, Any]:
        """Project a completed-turn message without changing its tool-call metadata."""
        if isinstance(msg, Message):
            role, content = msg.role, msg.content
        else:
            role, content = msg.get("role"), msg.get("content")
        strip_thoughts = role == "assistant" and self.sanitize_historical_thoughts
        result = content
        if role == "tool" and self.sanitize_historical_tools and content is not None:
            if isinstance(msg, Message) and isinstance(content, list):
                text = "".join(
                    p.text if isinstance(p, TextPart) else str(p) for p in content
                )
            else:
                text = str(content)
            if len(text) > self.max_historical_tool_result_chars:
                text = (
                    text[: self.max_historical_tool_result_chars]
                    + "\n... [historical tool output truncated to save context]"
                )
                result = (
                    [TextPart(text=text)]
                    if isinstance(msg, Message) and isinstance(content, list)
                    else text
                )

        if strip_thoughts or self.sanitize_historical_images:
            if isinstance(result, str):
                result = self._sanitize_text(result, strip_thoughts)
            elif isinstance(result, list):
                parts = []
                changed = False
                for part in result:
                    projected = self._sanitize_part(
                        part, strip_thoughts, isinstance(msg, dict)
                    )
                    if projected is not part:
                        changed = True
                    if projected is not None:
                        parts.append(projected)
                if changed:
                    result = parts

        removed_reasoning_field = (
            strip_thoughts
            and isinstance(msg, dict)
            and bool(msg.get("reasoning_content"))
        )
        if (
            strip_thoughts
            and (result is not content or removed_reasoning_field)
            and (not result or (isinstance(result, str) and not result.strip()))
        ):
            # Anthropic requires content on an assistant turn unless it has a tool call.
            tool_calls = (
                msg.tool_calls if isinstance(msg, Message) else msg.get("tool_calls")
            )
            result = None if tool_calls else "[historical thinking omitted]"

        if isinstance(msg, dict):
            if strip_thoughts and "reasoning_content" in msg:
                projected_msg = msg.copy()
                del projected_msg["reasoning_content"]
                if result is not content:
                    projected_msg["content"] = result
                return projected_msg
            return msg if result is content else {**msg, "content": result}

        return msg if result is content else msg.model_copy(update={"content": result})

    def _sanitize_text(self, text: str, strip_thoughts: bool) -> str:
        """Strip historical thought tags and inline image data according to the settings."""
        if strip_thoughts:
            cleaned, count = _THINK_TAG_REGEX.subn("", text)
            if count:
                text = cleaned.strip()
        if self.sanitize_historical_images:
            cleaned, count = _DATA_URI_REGEX.subn("[data:image omitted]", text)
            if count:
                text = cleaned
        return text

    def _sanitize_part(self, part: Any, strip_thoughts: bool, as_dict: bool) -> Any:
        """Project a single content part into the representation of its message."""
        kind = (
            part.get("type") if isinstance(part, dict) else getattr(part, "type", None)
        )
        if strip_thoughts and kind == "think":
            signed = part.get("encrypted") if isinstance(part, dict) else part.encrypted
            if not signed:
                return None
            if as_dict and isinstance(part, ThinkPart):
                return part.model_dump()
        if self.sanitize_historical_images and kind in ("image", "image_url"):
            text = "[historical image omitted]"
            return {"type": "text", "text": text} if as_dict else TextPart(text=text)
        if kind == "text":
            original = (
                str(part.get("text", "")) if isinstance(part, dict) else part.text
            )
            text = self._sanitize_text(original, strip_thoughts)
            if not text and text != original:
                return None
            if as_dict:
                if isinstance(part, dict):
                    return part if text == original else {**part, "text": text}
                return {**part.model_dump(), "text": text}
            if isinstance(part, TextPart):
                return (
                    part if text == original else part.model_copy(update={"text": text})
                )
            return TextPart(text=text)
        return part
