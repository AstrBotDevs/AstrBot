import uuid
from typing import ClassVar

from sqlmodel import Field, SQLModel, UniqueConstraint

from .base import TableNameMixin, TimestampMixin


class ChatUIProject(TableNameMixin, TimestampMixin, table=True):
    """This class represents projects for organizing ChatUI conversations.

    Projects allow users to group related conversations together.
    """

    table_name: ClassVar[str] = "chatui_projects"

    inner_id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    project_id: str = Field(
        max_length=36,
        nullable=False,
        unique=True,
        default_factory=lambda: str(uuid.uuid4()),
    )
    creator: str = Field(nullable=False)
    """Username of the project creator"""
    emoji: str | None = Field(default="📁", max_length=10)
    """Emoji icon for the project"""
    title: str = Field(nullable=False, max_length=255)
    """Title of the project"""
    description: str | None = Field(default=None, max_length=1000)
    """Description of the project"""
    workspace_type: str = Field(default="session", nullable=False, max_length=32)
    """Workspace mode: session, project, or custom"""
    workspace_path: str | None = Field(default=None, max_length=1024)
    """Custom workspace path"""

    __table_args__ = (
        UniqueConstraint(
            "project_id",
            name="uix_chatui_project_id",
        ),
    )


class SessionProjectRelation(TableNameMixin, SQLModel, table=True):
    """This class represents the relationship between platform sessions and ChatUI projects."""

    table_name: ClassVar[str] = "session_project_relations"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    session_id: str = Field(nullable=False, max_length=100)
    """Session ID from PlatformSession"""
    project_id: str = Field(nullable=False, max_length=36)
    """Project ID from ChatUIProject"""

    __table_args__ = (
        UniqueConstraint(
            "session_id",
            name="uix_session_project_relation",
        ),
    )
