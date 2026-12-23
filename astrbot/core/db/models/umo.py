from typing import ClassVar

from sqlmodel import Field, UniqueConstraint

from .base import TableNameMixin, TimestampMixin


class UmoAlias(TableNameMixin, TimestampMixin, table=True):
    """User-facing names for unified message origins."""

    table_name: ClassVar[str] = "umo_aliases"

    id: int | None = Field(
        primary_key=True,
        sa_column_kwargs={"autoincrement": True},
        default=None,
    )
    umo: str = Field(nullable=False, max_length=512)
    creator_sender_id: str = Field(nullable=False, max_length=255)
    auto_name: str | None = Field(default=None, max_length=255)
    user_alias: str | None = Field(default=None, max_length=255)

    __table_args__ = (
        UniqueConstraint(
            "umo",
            name="uix_umo_alias_umo",
        ),
    )


class UmoSender(TableNameMixin, TimestampMixin, table=True):
    """Latest sender names observed within each unified message origin."""

    table_name: ClassVar[str] = "umo_senders"

    id: int | None = Field(default=None, primary_key=True)
    umo: str = Field(nullable=False, max_length=512)
    sender_id: str = Field(nullable=False, max_length=255)
    sender_name: str = Field(default="", nullable=False, max_length=255)

    __table_args__ = (UniqueConstraint("umo", "sender_id", name="uix_umo_sender"),)
