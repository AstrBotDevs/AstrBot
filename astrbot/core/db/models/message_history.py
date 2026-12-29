from typing import Any, ClassVar

from sqlalchemy import Index
from sqlmodel import JSON, Field

from .base import TableNameMixin, TimestampMixin


class PlatformMessageHistory(TableNameMixin, TimestampMixin, table=True):
    """This class represents the message history for a specific platform.

    It stores user, bot, and platform-specific messages independently from LLM
    conversation events.
    """

    table_name: ClassVar[str] = "platform_message_history"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    platform_id: str = Field(nullable=False)
    user_id: str = Field(nullable=False)  # An id of group, user in platform
    sender_id: str | None = Field(default=None)  # ID of the sender in the platform
    sender_name: str | None = Field(
        default=None,
    )  # Name of the sender in the platform
    content: list[dict[str, Any]] | dict[str, Any] = Field(
        sa_type=JSON, nullable=False
    )  # a message chain list
    turn_id: str | None = Field(default=None, index=True)
    context_event_id: str | None = Field(default=None, index=True)
    is_active: bool = Field(default=True)

    __table_args__ = (
        Index(
            "ix_platform_message_history_platform_user_id",
            "platform_id",
            "user_id",
            "id",
        ),
    )
