import uuid
from datetime import datetime
from typing import ClassVar

from sqlalchemy import DateTime
from sqlmodel import JSON, Field, UniqueConstraint

from .base import TableNameMixin, TimestampMixin


class ApiKey(TableNameMixin, TimestampMixin, table=True):
    """API keys used by external developers to access Open APIs."""

    table_name: ClassVar[str] = "api_keys"

    inner_id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    key_id: str = Field(
        max_length=36,
        nullable=False,
        unique=True,
        default_factory=lambda: str(uuid.uuid4()),
    )
    name: str = Field(max_length=255, nullable=False)
    key_hash: str = Field(max_length=128, nullable=False, unique=True)
    key_prefix: str = Field(max_length=24, nullable=False)
    scopes: list | None = Field(default=None, sa_type=JSON)
    created_by: str = Field(max_length=255, nullable=False)
    last_used_at: datetime | None = Field(default=None, sa_type=DateTime)
    expires_at: datetime | None = Field(default=None, sa_type=DateTime)
    revoked_at: datetime | None = Field(default=None, sa_type=DateTime)

    __table_args__ = (
        UniqueConstraint(
            "key_id",
            name="uix_api_key_id",
        ),
        UniqueConstraint(
            "key_hash",
            name="uix_api_key_hash",
        ),
    )


class DashboardTrustedDevice(TableNameMixin, TimestampMixin, table=True):
    """Trusted dashboard device token used to skip TOTP for a limited time."""

    table_name: ClassVar[str] = "dashboard_trusted_devices"

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
    )
    token_hash: str = Field(max_length=64, nullable=False, unique=True, index=True)
    totp_secret_hash: str = Field(max_length=64, nullable=False, index=True)
    expires_at: datetime = Field(nullable=False, index=True, sa_type=DateTime)
