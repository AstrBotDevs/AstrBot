"""Project named system instructions separately from ordinary chat history."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from itertools import groupby
from operator import itemgetter

from astrbot.core.agent.message import Message, TextPart
from astrbot.core.agent.prompt import PromptSection, UpdateStrategy, render_sections

PROMPT_TYPES = {"system_prompt.snapshot", "system_prompt.updated"}


@dataclass(frozen=True, slots=True)
class PromptHistory:
    """One branch's initial instructions, current declarations and anchored changes."""

    sections: tuple[PromptSection, ...] = ()
    head: str = ""
    updates: tuple[tuple[int, str], ...] = ()

    def change(
        self, sections: tuple[PromptSection, ...], offset: int
    ) -> tuple[str, dict] | None:
        """Compare declarations before provider dispatch, independently of legacy text.

        Args:
            sections: Core and plugin declarations for this request.
            offset: Number of durable messages preceding the new input.

        Returns:
            A complete snapshot or a batch of changed sections, if needed.
        """
        if sections == self.sections:
            return None

        # Removal must withdraw the original text. Reordering or an insertion
        # before an existing section also requires a fresh ordered prefix.
        if self.sections and offset > 0 and len(sections) >= len(self.sections):
            changes = []
            for index, section in enumerate(sections):
                if index < len(self.sections):
                    previous = self.sections[index]
                    if previous == section:
                        continue
                    if (previous.owner, previous.name) != (section.owner, section.name):
                        break
                    if section.owner is None and section.name == "skills":
                        # Never replay paths or instructions of a revoked skill.
                        if not set(previous.text.splitlines()).issubset(
                            section.text.splitlines()
                        ):
                            break
                if section.strategy == UpdateStrategy.REPLACE:
                    break
                changes.append(asdict(section))
            else:
                return "system_prompt.updated", {"offset": offset, "sections": changes}
        return "system_prompt.snapshot", {"sections": [asdict(s) for s in sections]}

    def apply(self, kind: str, payload: dict) -> PromptHistory:
        """Replay a persisted change without consulting current plugin or persona data.

        Args:
            kind: System prompt event type.
            payload: Ordered declarations or an update at a durable message boundary.

        Returns:
            The prompt state at this point in the branch.

        Raises:
            ValueError: The event cannot be applied to this prompt.
        """
        changes = decode_sections(payload)
        if kind == "system_prompt.snapshot":
            # Only the provider view needs labels. Legacy hooks still read the
            # unmodified prompt string and skills already have an enclosing tag.
            head = render_sections(
                replace(
                    section,
                    text=f"[plugin/{section.owner}/{section.name}]\n{section.text}",
                )
                if section.owner is not None
                else section
                for section in changes
            )
            return PromptHistory(changes, head)

        offset = payload.get("offset")
        if (
            kind != "system_prompt.updated"
            or not self.head
            or not changes
            or type(offset) is not int
            or offset <= 0
            or (self.updates and offset < self.updates[-1][0])
        ):
            raise ValueError("Invalid system prompt update")
        current = {(s.owner, s.name): s for s in self.sections}
        notices = []
        for section in changes:
            if section.strategy != UpdateStrategy.APPEND:
                raise ValueError("This section requires a system prompt snapshot")
            key = (section.owner, section.name)
            action = "Replace" if key in current else "Add"
            current[key] = section
            label = (
                f"[plugin/{section.owner}/{section.name}]"
                if section.owner
                else "<skills_instructions>"
            )
            notices.append(
                f"{action} the instructions for {label} in full.\n{section.text}"
            )
        # Keep literal closing tags in a section from ending the reminder early.
        notice = re.sub(
            r"(?i)</system-reminder\s*>", r"<\\/system-reminder>", "\n\n".join(notices)
        )
        update = (offset, notice)
        return PromptHistory(
            tuple(current.values()), self.head, (*self.updates, update)
        )

    def project(self, messages: list[Message]) -> list[Message]:
        """Prefix section updates to their original user inputs for the model call.

        Args:
            messages: Full current prompt and working history after hooks.

        Returns:
            Updated provider input, or the original full prompt for temporary
            overrides, missing anchors or an interrupted tool exchange.
        """
        if not messages or messages[0].role != "system":
            return messages
        if not self.updates and messages[0].content == self.head:
            return messages
        if messages[0].content != render_sections(self.sections):
            return messages

        # Only the provider sees these edits. Keep the runner's messages intact
        # for retries, hooks, compaction and storage.
        result = messages.copy()
        result[0] = messages[0].model_copy(update={"content": self.head})
        index = 1
        seen = 0
        for offset, updates in groupby(self.updates, key=itemgetter(0)):
            # Transient persona examples do not count toward durable offsets.
            while index < len(messages) and (seen < offset or messages[index]._no_save):
                if not messages[index]._no_save:
                    seen += 1
                index += 1
            if (
                index >= len(messages)
                or messages[index].role != "user"
                or messages[index]._turn_continuation
                or messages[index - 1].tool_calls
            ):
                return messages
            user = messages[index]
            notice = "\n\n".join(text for _, text in updates)
            prefix = f"<system-reminder>\n{notice}\n</system-reminder>\n\n"
            content = user.content
            if isinstance(content, list):
                content = [TextPart(text=prefix), *content]
            else:
                content = prefix + (content or "")
            result[index] = user.model_copy(update={"content": content})
        return result


def decode_sections(payload: dict) -> tuple[PromptSection, ...]:
    """Validate a private event before appending or restoring it.

    Args:
        payload: Conversation event body.

    Returns:
        Unique, ordered instructions with Core-derived update strategies.

    Raises:
        ValueError: A section has invalid content or a duplicate identity.
    """
    sections = payload.get("sections")
    if not isinstance(sections, list):
        raise ValueError("Missing system prompt sections")
    result = {}
    for item in sections:
        if not isinstance(item, dict) or set(item) != {"name", "text", "owner"}:
            raise ValueError("Invalid system prompt section")
        name, owner = item["name"], item["owner"]
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(item["text"], str)
            or (owner is not None and (not isinstance(owner, str) or not owner))
            or (owner, name) in result
        ):
            raise ValueError("Invalid system prompt section")
        result[owner, name] = PromptSection(**item)
    return tuple(result.values())
