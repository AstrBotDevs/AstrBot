"""Named system instructions and the working text visible to request hooks."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from astrbot.core.utils.plugin_scope import current_plugin_id


class UpdateStrategy(StrEnum):
    """Core policy for projecting an instruction change into model input."""

    REPLACE = "replace"
    APPEND = "append"


@dataclass(frozen=True, slots=True)
class PromptSection:
    """One instruction owned by Core or by a specific plugin."""

    name: str
    text: str
    owner: str | None = None

    @property
    def strategy(self) -> UpdateStrategy:
        """Return the policy selected by Core for this source."""
        if self.owner is not None or self.name == "skills":
            return UpdateStrategy.APPEND
        return UpdateStrategy.REPLACE


def render_sections(sections: Iterable[PromptSection]) -> str:
    """Join ordered sections, preserving Core and legacy text verbatim.

    Args:
        sections: The declared sections or the current hook's working blocks.

    Returns:
        Prompt text with a paragraph boundary before each plugin contribution.
    """
    parts = []
    for section in sections:
        if section.owner is not None and parts:
            parts.append("\n\n")
        parts.append(section.text)
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class SystemPrompt:
    """Immutable prompt state shared safely by shallow request copies.

    Attributes:
        sections: Named declarations eligible for storage.
        blocks: Visible instructions, including temporary legacy edits.
        text: Last rendered value, used to detect direct string writes.
    """

    sections: tuple[PromptSection, ...] = ()
    blocks: tuple[PromptSection, ...] = ()
    text: str = ""

    def visible(self, current: str) -> tuple[PromptSection, ...]:
        """Account for direct writes since the last structured edit.

        Args:
            current: The request's current system prompt string.

        Returns:
            Working blocks preserving any legacy suffix. An arbitrary rewrite
            hides previous blocks for this request without changing declarations.
        """
        if current == self.text:
            return self.blocks
        if current.startswith(self.text):
            return (*self.blocks, PromptSection("legacy", current[len(self.text) :]))
        return (PromptSection("legacy", current),) if current else ()

    def edit(
        self,
        current: str,
        name: str,
        text: str | None,
        *,
        core: bool = False,
        prepend: bool = False,
    ) -> SystemPrompt:
        """Apply one scoped edit to both declarations and visible blocks.

        Args:
            current: The request's current system prompt string.
            name: Stable name within the caller's namespace.
            text: New text, or None for removal.
            core: Indicates an internal instruction from the agent builder.
            prepend: Place a new Core instruction before the existing prompt.

        Returns:
            Updated state with freshly rendered working text.

        Raises:
            RuntimeError: No plugin owns the current callback.
            ValueError: A plugin supplied an invalid section name or text.
        """
        owner = None
        if not core:
            owner = current_plugin_id.get()
            if not owner:
                raise RuntimeError("System section edits require an active plugin")
            if not isinstance(name, str) or not re.fullmatch(
                r"[a-zA-Z0-9_-]{1,64}", name
            ):
                raise ValueError("Invalid system section name")
            if text is not None and (
                not isinstance(text, str)
                or not text.strip()
                or len(text.encode("utf-8")) > 65536
            ):
                raise ValueError("Invalid system section text")

        section = (PromptSection(name, text, owner),) if text is not None else ()

        def apply(blocks: tuple[PromptSection, ...]) -> tuple[PromptSection, ...]:
            for index, block in enumerate(blocks):
                if block.owner == owner and block.name == name:
                    return blocks[:index] + section + blocks[index + 1 :]
            return section + blocks if prepend else blocks + section

        visible = self.visible(current)
        sections = apply(self.sections)
        # Share the tuple until a legacy handler writes directly to the string.
        blocks = sections if visible is self.sections else apply(visible)
        return SystemPrompt(sections, blocks, render_sections(blocks))
