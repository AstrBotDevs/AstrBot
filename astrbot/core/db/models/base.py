from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy import DateTime, Table
from sqlalchemy.orm import declared_attr
from sqlmodel import Field, SQLModel


class TableNameMixin:
    """Use explicit table names without overriding SQLModel's descriptor with a string."""

    __table__: ClassVar[Table]
    table_name: ClassVar[str]

    @declared_attr.directive
    def __tablename__(cls) -> str:
        return cls.table_name


class TimestampMixin(SQLModel):
    # Preserve legacy storage instead of SQLModel's inferred UTCDateTime type.
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime,
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_type=DateTime,
        sa_column_kwargs={"onupdate": lambda: datetime.now(UTC)},
    )
