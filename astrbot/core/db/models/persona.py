import uuid
from typing import ClassVar, TypedDict

from sqlmodel import JSON, Field, Text, UniqueConstraint

from .base import TableNameMixin, TimestampMixin


class PersonaFolder(TableNameMixin, TimestampMixin, table=True):
    """A folder in the persona hierarchy."""

    table_name: ClassVar[str] = "persona_folders"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    folder_id: str = Field(
        max_length=36,
        nullable=False,
        unique=True,
        default_factory=lambda: str(uuid.uuid4()),
    )
    name: str = Field(max_length=255, nullable=False)
    parent_id: str | None = Field(default=None, max_length=36)
    """None denotes a root folder."""
    description: str | None = Field(default=None, sa_type=Text)
    sort_order: int = Field(default=0)

    __table_args__ = (
        UniqueConstraint(
            "folder_id",
            name="uix_persona_folder_id",
        ),
    )


class Persona(TableNameMixin, TimestampMixin, table=True):
    """Persona is a set of instructions for LLMs to follow.

    It can be used to customize the behavior of LLMs.
    """

    table_name: ClassVar[str] = "personas"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    persona_id: str = Field(max_length=255, nullable=False)
    system_prompt: str = Field(sa_type=Text, nullable=False)
    begin_dialogs: list | None = Field(default=None, sa_type=JSON)
    """a list of strings, each representing a dialog to start with"""
    tools: list | None = Field(default=None, sa_type=JSON)
    """None means use ALL tools for default, empty list means no tools, otherwise a list of tool names."""
    skills: list | None = Field(default=None, sa_type=JSON)
    """None means use ALL skills for default, empty list means no skills, otherwise a list of skill names."""
    custom_error_message: str | None = Field(default=None, sa_type=Text)
    """Optional custom error message sent to end users when the agent request fails."""
    folder_id: str | None = Field(default=None, max_length=36)
    """None denotes a persona at the root."""
    sort_order: int = Field(default=0)
    """Display order within the folder."""

    __table_args__ = (
        UniqueConstraint(
            "persona_id",
            name="uix_persona_id",
        ),
    )


class Personality(TypedDict):
    """Legacy plugin representation of a persona."""

    prompt: str
    name: str
    begin_dialogs: list[str]
    mood_imitation_dialogs: list[str]
    """Deprecated since v4.0.0."""
    tools: list[str | dict] | None
    """None selects all tools. An empty list disables tools."""
    skills: list[str | dict] | None
    """None selects all skills. An empty list disables skills."""
    custom_error_message: str | None
    """Optional override for the default error response."""

    _begin_dialogs_processed: list[dict]
    _mood_imitation_dialogs_processed: str
