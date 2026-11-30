from typing import cast

from ..message import ContentPart, ImageURLPart, Message, TextPart
from .round_utils import split_into_rounds

DEFAULT_AGED_IMAGE_PLACEHOLDER = "[Historical image omitted]"


class ContextTruncator:
    """Context truncator."""

    def _has_tool_calls(self, message: Message) -> bool:
        """Check if a message contains tool calls."""
        return (
            message.role == "assistant"
            and message.tool_calls is not None
            and len(message.tool_calls) > 0
        )

    @staticmethod
    def _split_system_rest(
        messages: list[Message],
    ) -> tuple[list[Message], list[Message]]:
        """Split messages into system messages and the rest.

        Returns:
            tuple: (system_messages, non_system_messages)
        """
        first_non_system = len(messages)
        for i, msg in enumerate(messages):
            if msg.role != "system":
                first_non_system = i
                break
        return messages[:first_non_system], messages[first_non_system:]

    @staticmethod
    def _ensure_user_message(
        system_messages: list[Message],
        truncated: list[Message],
        original_messages: list[Message],
    ) -> list[Message]:
        """Ensure the result always contains the first user message right after
        system messages. This is required by many LLM APIs (e.g. Zhipu) that
        mandate a ``user`` message immediately following the ``system`` message.
        """
        if truncated and truncated[0].role == "user":
            return system_messages + truncated

        # Locate the first user message from the *original* list.
        first_user = next((m for m in original_messages if m.role == "user"), None)
        if first_user is None:
            return system_messages + truncated

        return system_messages + [first_user] + truncated

    def fix_messages(self, messages: list[Message]) -> list[Message]:
        """Fix the message list to ensure the validity of tool call and tool response pairing.

        This method ensures that:
        1. Each `tool` message is preceded by an `assistant` message containing `tool_calls`.
        2. Each `assistant` message containing `tool_calls` is followed by corresponding `

        This is a requirement of the OpenAI Chat Completions API specification (Gemini enforces this strictly).
        """
        if not messages:
            return messages

        fixed_messages: list[Message] = []
        pending_assistant: Message | None = None
        pending_tools: list[Message] = []

        def flush_pending_if_valid() -> None:
            nonlocal pending_assistant, pending_tools
            if pending_assistant is not None and pending_tools:
                fixed_messages.append(pending_assistant)
                fixed_messages.extend(pending_tools)
            pending_assistant = None
            pending_tools = []

        for msg in messages:
            if msg.role == "tool":
                # Only record tool responses when there is a pending assistant(tool_calls)
                if pending_assistant is not None:
                    pending_tools.append(msg)
                # Isolated tool messages without a preceding assistant(tool_calls) are ignored
                continue

            if self._has_tool_calls(msg):
                # When encountering a new assistant(tool_calls), first process the old pending chain
                flush_pending_if_valid()
                pending_assistant = msg
                continue

            # Non-tool messages that do not contain tool_calls will break the pending chain.
            # Flush any pending chain first, then append the current message normally.
            flush_pending_if_valid()
            fixed_messages.append(msg)

        # Flush the last pending chain at the end,
        # ensuring that any remaining valid assistant(tool_calls) and its tools are included in the final list.
        flush_pending_if_valid()

        return fixed_messages

    def truncate_by_turns(
        self,
        messages: list[Message],
        keep_most_recent_turns: int,
        drop_turns: int = 1,
    ) -> list[Message]:
        """Keep the most recent complete user turns when the limit is exceeded.

        A turn starts at a user input and includes all subsequent assistant
        messages, tool calls, tool results and generated user-role messages
        until the next user input. A pre-user fragment does not count as a turn
        and is discarded when truncation occurs.
        The current, possibly unfinished turn counts towards the limit and is
        always retained along with the leading system messages.

        Args:
            messages: The original list of messages in the context.
            keep_most_recent_turns: The number of most recent turns to keep. If set to -1, it means keeping all turns (no truncation).
            drop_turns: Additional retention reduction on overflow. Retains
                ``keep_most_recent_turns - drop_turns + 1`` turns, with a minimum
                of one so the current task is not discarded.

        Returns:
            The truncated list of messages.
        """
        if keep_most_recent_turns < 0:
            return messages

        system_messages, non_system_messages = self._split_system_rest(messages)
        rounds = cast(list[list[Message]], split_into_rounds(non_system_messages))
        if rounds and (rounds[0][0].role != "user" or rounds[0][0]._turn_continuation):
            rounds = rounds[1:]

        if len(rounds) <= max(1, keep_most_recent_turns):
            return messages

        effective_drop = max(0, drop_turns)
        num_to_keep = max(1, keep_most_recent_turns - effective_drop + 1)
        result = system_messages + [msg for rnd in rounds[-num_to_keep:] for msg in rnd]
        return self.fix_messages(result)

    @staticmethod
    def _age_message_images(
        message: Message,
        placeholder: str,
    ) -> tuple[Message, bool]:
        """Return a copy of ``message`` with image parts replaced by text.

        Never mutates ``message`` or its content parts in place, and never
        modifies ``system`` messages regardless of position.

        Args:
            message: Single conversation message to inspect.
            placeholder: Compact text placeholder substituted for aged images.

        Returns:
            Tuple of ``(updated_message, changed)``, returning
            ``(message, False)`` when ``message`` is a system message or
            contains no image parts.
        """
        if (
            message.role == "system"
            or not isinstance(message.content, list)
            or not message.content
        ):
            return message, False

        changed = False
        new_parts: list[ContentPart] = []
        for part in message.content:
            if isinstance(part, ImageURLPart):
                changed = True
                image_id = part.image_url.id if part.image_url else None
                text = (
                    f"{placeholder[:-1]}: {image_id}]"
                    if image_id and placeholder.endswith("]")
                    else (f"{placeholder} ({image_id})" if image_id else placeholder)
                )
                replacement = TextPart(text=text)
                if getattr(part, "_no_save", False):
                    replacement.mark_as_temp()
                new_parts.append(replacement)
            else:
                new_parts.append(part)

        if not changed:
            return message, False

        copied = message.model_copy(update={"content": new_parts})
        copied._no_save = message._no_save
        copied._turn_continuation = message._turn_continuation
        return copied, True

    def age_historical_images(
        self,
        messages: list[Message],
        retain_recent_turns: int,
        *,
        placeholder: str = DEFAULT_AGED_IMAGE_PLACEHOLDER,
    ) -> list[Message]:
        """Replace historical image parts older than recent ``K`` turns with text.

        System messages and messages within the most recent ``max(1, K)``
        complete user turns are never modified. Negative values disable aging
        and return ``messages`` unchanged. If no images exist in older turns,
        the exact original ``messages`` list object is returned.

        Args:
            messages: Conversation messages, optionally prefixed by system messages.
            retain_recent_turns: Number of most recent user turns whose raw
                images are kept. ``< 0`` disables aging; ``0`` or ``1`` keeps
                only the current active turn's raw images.
            placeholder: Compact text placeholder substituted for aged images.

        Returns:
            Message list with older image parts replaced, or the original list
            when aging is disabled or makes no changes.
        """
        if retain_recent_turns < 0 or not messages:
            return messages

        system_messages, non_system_messages = self._split_system_rest(messages)
        if not non_system_messages:
            return messages

        rounds = cast(list[list[Message]], split_into_rounds(non_system_messages))
        has_leading_fragment = bool(
            rounds and (rounds[0][0].role != "user" or rounds[0][0]._turn_continuation)
        )
        leading_fragment = rounds[0] if has_leading_fragment else []
        user_rounds = rounds[1:] if has_leading_fragment else rounds

        keep_turns = max(1, retain_recent_turns)
        if len(user_rounds) <= keep_turns and not leading_fragment:
            return messages

        split_idx = max(0, len(user_rounds) - keep_turns)
        aged_rounds = user_rounds[:split_idx]
        recent_rounds = user_rounds[split_idx:]
        # Only age leading pre-user fragments once conversation reaches the
        # retention threshold (or when retain_recent_turns == 0).
        age_leading = bool(leading_fragment) and (
            retain_recent_turns == 0 or len(user_rounds) >= keep_turns
        )

        any_changed = False
        rebuilt: list[Message] = list(system_messages)
        if leading_fragment:
            if age_leading:
                for msg in leading_fragment:
                    updated, changed = self._age_message_images(msg, placeholder)
                    any_changed = any_changed or changed
                    rebuilt.append(updated)
            else:
                rebuilt.extend(leading_fragment)

        for rnd in aged_rounds:
            for msg in rnd:
                updated, changed = self._age_message_images(msg, placeholder)
                any_changed = any_changed or changed
                rebuilt.append(updated)

        for rnd in recent_rounds:
            rebuilt.extend(rnd)

        return rebuilt if any_changed else messages

    def truncate_by_dropping_oldest_turns(
        self,
        messages: list[Message],
        drop_turns: int = 1,
    ) -> list[Message]:
        """Drop the oldest complete user turns while preserving the latest one.

        A pre-user fragment is discarded along with the removed turns and
        does not count towards the number of turns dropped.

        Args:
            messages: Context including any leading system messages.
            drop_turns: Number of oldest turns to remove. Nonpositive values
                disable truncation; at least the latest complete turn is kept.

        Returns:
            Context with leading system messages and the retained turns.
        """
        if drop_turns <= 0:
            return messages

        system_messages, non_system_messages = self._split_system_rest(messages)
        rounds = cast(list[list[Message]], split_into_rounds(non_system_messages))
        if rounds and (rounds[0][0].role != "user" or rounds[0][0]._turn_continuation):
            rounds = rounds[1:]

        if len(rounds) <= 1:
            return messages

        num_to_drop = min(drop_turns, len(rounds) - 1)
        result = system_messages + [msg for rnd in rounds[num_to_drop:] for msg in rnd]
        return self.fix_messages(result)

    def truncate_by_halving(
        self,
        messages: list[Message],
    ) -> list[Message]:
        """Halve the number of messages, keeping the most recent ones."""
        if len(messages) <= 2:
            return messages

        system_messages, non_system_messages = self._split_system_rest(messages)

        messages_to_delete = len(non_system_messages) // 2
        if messages_to_delete == 0:
            return messages

        truncated_non_system = non_system_messages[messages_to_delete:]

        # Find the first user message
        index = next(
            (i for i, item in enumerate(truncated_non_system) if item.role == "user"),
            None,
        )
        if index is not None:
            truncated_non_system = truncated_non_system[index:]

        result = self._ensure_user_message(
            system_messages, truncated_non_system, messages
        )
        return self.fix_messages(result)
