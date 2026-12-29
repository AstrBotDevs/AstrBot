from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from deprecated import deprecated
from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel, UniqueConstraint

from .base import TableNameMixin, TimestampMixin


class PlatformStat(TableNameMixin, SQLModel, table=True):
    """This class represents the statistics of bot usage across different platforms.

    Note: In astrbot v4, we moved `platform` table to here.
    """

    table_name: ClassVar[str] = "platform_stats"

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
    )
    timestamp: datetime = Field(nullable=False, sa_type=DateTime)
    platform_id: str = Field(nullable=False)
    platform_type: str = Field(nullable=False)  # such as "aiocqhttp", "slack", etc.
    count: int = Field(default=0, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "timestamp",
            "platform_id",
            "platform_type",
            name="uix_platform_stats",
        ),
    )


class ProviderStat(TableNameMixin, TimestampMixin, table=True):
    """Deprecated per-turn statistics retained for historical totals and backups.

    See https://github.com/AstrBotDevs/AstrBot/issues/11400 for the migration plan.
    """

    table_name: ClassVar[str] = "provider_stats"

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
    )
    agent_type: str = Field(default="internal", nullable=False, index=True)
    status: str = Field(default="completed", nullable=False, index=True)
    umo: str = Field(nullable=False, index=True)
    conversation_id: str | None = Field(default=None, index=True)
    provider_id: str = Field(nullable=False, index=True)
    provider_model: str | None = Field(default=None, index=True)
    token_input_other: int = Field(default=0, nullable=False)
    token_input_cached: int = Field(default=0, nullable=False)
    token_output: int = Field(default=0, nullable=False)
    start_time: float = Field(default=0.0, nullable=False)
    end_time: float = Field(default=0.0, nullable=False)
    time_to_first_token: float = Field(default=0.0, nullable=False)


class ChatRequestStat(TableNameMixin, SQLModel, table=True):
    """Usage reported for one upstream chat request attempt."""

    table_name: ClassVar[str] = "chat_request_stats"

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(sa_type=DateTime, index=True)
    provider_id: str
    provider_model: str
    umo: str | None = Field(default=None, index=True)
    conversation_id: str | None = Field(default=None, index=True)
    plugin_id: str | None = None
    status: str
    token_input_other: int | None = None
    token_input_cached: int | None = None
    token_output: int | None = None
    duration: float
    time_to_first_token: float | None = None


@deprecated(version="4.0.0", reason="Use PlatformStat instead.")
@dataclass
class Platform:
    """Legacy platform usage counter."""

    name: str
    count: int
    timestamp: int


@deprecated(version="4.0.0", reason="Use get_platform_stats() instead.")
@dataclass
class Stats:
    platform: list[Platform] = field(default_factory=list)
