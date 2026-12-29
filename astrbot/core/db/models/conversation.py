import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, Index, desc, text
from sqlmodel import JSON, Field, SQLModel, UniqueConstraint

from astrbot.core.utils.event_id import new_event_id

from .base import TableNameMixin, TimestampMixin


@dataclass(frozen=True, slots=True)
class ConversationRevision:
    """Derived event head and context position observed by a reader."""

    head_seq: int
    leaf_event_id: str | None


class ConversationData(TimestampMixin):
    """Conversation fields retained by the legacy plugin-facing read API."""

    inner_conversation_id: int | None = Field(
        default=None,
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
    )
    conversation_id: str = Field(
        max_length=36,
        nullable=False,
        unique=True,
        default_factory=lambda: str(uuid.uuid4()),
    )
    platform_id: str = Field(nullable=False)
    user_id: str = Field(nullable=False)
    content: list | None = Field(default=None, sa_type=JSON)

    title: str | None = Field(default=None, max_length=255)
    persona_id: str | None = Field(default=None)
    token_usage: int = Field(default=0, nullable=False)
    """Last reported token count. Zero falls back to an estimate."""


class ConversationRead(ConversationData):
    """Detached result with no content when history was not requested."""

    revision: ConversationRevision


class ConversationV2(TableNameMixin, ConversationData, table=True):
    """Legacy table mapping used only to migrate existing data and backups."""

    table_name: ClassVar[str] = "conversations"

    __table_args__ = (
        Index(
            "ix_conversations_created_at_inner_id",
            desc("created_at"),
            desc("inner_conversation_id"),
        ),
        Index(
            "ix_conversations_platform_created_at_inner_id",
            "platform_id",
            desc("created_at"),
            desc("inner_conversation_id"),
        ),
        UniqueConstraint(
            "conversation_id",
            name="uix_conversation_id",
        ),
    )


class ConversationV3(TableNameMixin, TimestampMixin, table=True):
    """Conversation metadata; event positions are derived from the journal."""

    table_name: ClassVar[str] = "conversations_v3"

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: str = Field(default_factory=lambda: str(uuid.uuid4()), unique=True)
    platform_id: str | None = None
    umo: str | None = Field(default=None, index=True)
    plugin_id: str | None = None
    title: str | None = None
    persona_id: str | None = None

    __table_args__ = (
        CheckConstraint(
            "(plugin_id IS NULL AND umo IS NOT NULL AND platform_id IS NOT NULL)"
            " OR (plugin_id IS NOT NULL AND plugin_id <> '' AND umo IS NULL AND platform_id IS NULL)",
            name="ck_conversation_owner",
        ),
        Index("ix_conversations_v3_created_id", "created_at", "id"),
        Index(
            "ix_conversations_v3_platform_created_id", "platform_id", "created_at", "id"
        ),
    )


class ConversationEvent(TableNameMixin, SQLModel, table=True):
    """A context or execution record with reclaimable plugin rebase bodies."""

    table_name: ClassVar[str] = "conversation_events"

    conversation_ref: int = Field(foreign_key="conversations_v3.id", primary_key=True)
    seq: int = Field(primary_key=True, sa_type=BigInteger)
    event_id: str = Field(default_factory=new_event_id, unique=True)
    type: str
    version: int = Field(default=1)
    payload: dict | None = Field(
        default_factory=dict, sa_column=Column(JSON(none_as_null=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime,
    )

    __table_args__ = (
        CheckConstraint("seq > 0"),
        CheckConstraint("version > 0"),
        Index("ix_conversation_events_type_seq", "conversation_ref", "type", "seq"),
        Index(
            "ix_conversation_events_context_seq",
            "conversation_ref",
            "seq",
            sqlite_where=text("type IN ('message.appended', 'context.rebased')"),
        ),
    )


@dataclass
class Conversation:
    """Plugin conversation with a JSON history and an optional revision."""

    platform_id: str
    user_id: str
    cid: str
    """Public conversation UUID."""
    history: str = ""
    """JSON-encoded message list."""
    title: str | None = ""
    persona_id: str | None = ""
    created_at: int = 0
    updated_at: int = 0
    token_usage: int = 0
    """Last reported token count, or zero if unknown."""
    revision: ConversationRevision | None = None
    """Read revision, absent for conversations constructed by legacy plugins."""
