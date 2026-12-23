import uuid
from datetime import datetime
from typing import ClassVar

from sqlalchemy import DateTime
from sqlmodel import JSON, Field, Text

from .base import TableNameMixin, TimestampMixin


class CronJob(TableNameMixin, TimestampMixin, table=True):
    """Cron job definition for scheduler and WebUI management."""

    table_name: ClassVar[str] = "cron_jobs"

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
    )
    job_id: str = Field(
        max_length=64,
        nullable=False,
        unique=True,
        default_factory=lambda: str(uuid.uuid4()),
    )
    name: str = Field(max_length=255, nullable=False)
    description: str | None = Field(default=None, sa_type=Text)
    job_type: str = Field(max_length=32, nullable=False)  # basic | active_agent
    cron_expression: str | None = Field(default=None, max_length=255)
    interval_seconds: int | None = Field(default=None)
    interval_anchor_at: datetime | None = Field(default=None, sa_type=DateTime)
    timezone: str | None = Field(default=None, max_length=64)
    payload: dict = Field(default_factory=dict, sa_type=JSON)
    enabled: bool = Field(default=True)
    persistent: bool = Field(default=True)
    run_once: bool = Field(default=False)
    status: str = Field(default="scheduled", max_length=32)
    last_run_at: datetime | None = Field(default=None, sa_type=DateTime)
    next_run_time: datetime | None = Field(default=None, sa_type=DateTime)
    last_error: str | None = Field(default=None, sa_type=Text)
