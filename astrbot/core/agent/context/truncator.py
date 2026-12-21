from typing import cast

from ..message import Message
from .round_utils import split_into_rounds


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
        """Ensure a user message follows the system messages after truncation.

        Many LLM APIs (e.g. Zhipu) require a ``user`` message immediately after
        the ``system`` message. When the cut removed it, restore the user message
        that started the kept turn, so the model still sees the question the
        remaining tool calls are answering.

        Args:
            system_messages: Leading system messages of the original list.
            truncated: Kept non-system messages, always a suffix of
                ``original_messages``.
            original_messages: The full message list before truncation.

        Returns:
            The system messages, an optional restored user message, and the
            truncated messages.
        """
        if truncated and truncated[0].role == "user":
            return system_messages + truncated

        # The nearest user message before the cut is the one the kept turn answers.
        cut = len(original_messages) - len(truncated)
        last_user = next(
            (m for m in reversed(original_messages[:cut]) if m.role == "user"), None
        )
        if last_user is None:
            return system_messages + truncated

        return system_messages + [last_user] + truncated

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
        if keep_most_recent_turns == -1:
            return messages

        system_messages, non_system_messages = self._split_system_rest(messages)
        rounds = cast(list[list[Message]], split_into_rounds(non_system_messages))
        if rounds and (rounds[0][0].role != "user" or rounds[0][0]._turn_continuation):
            rounds = rounds[1:]

        if len(rounds) <= max(1, keep_most_recent_turns):
            return messages

        num_to_keep = max(1, keep_most_recent_turns - drop_turns + 1)
        result = system_messages + [msg for rnd in rounds[-num_to_keep:] for msg in rnd]
        return self.fix_messages(result)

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
