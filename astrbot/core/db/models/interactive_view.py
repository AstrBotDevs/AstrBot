from typing import ClassVar

from sqlmodel import Field, SQLModel, Text

from .base import TableNameMixin


class InteractiveViewRecord(TableNameMixin, SQLModel, table=True):
    """Persist the source and snapshot of an interactive message."""

    table_name: ClassVar[str] = "interactive_views"

    id: str = Field(primary_key=True)
    owner: str
    session_id: str
    platform_id: str
    history_platform_id: str
    module: str
    name: str
    version: int
    revision: int
    data: str = Field(sa_type=Text)
    text: str = Field(sa_type=Text)
    message_id: str | None = None
    run_id: str


class InteractiveViewActionRecord(TableNameMixin, SQLModel, table=True):
    """Persist an action reservation and its replayable receipt."""

    table_name: ClassVar[str] = "interactive_view_actions"

    view_id: str = Field(primary_key=True)
    id: str = Field(primary_key=True)
    request: str = Field(sa_type=Text)
    started: float
    status: str
    result: str | None = Field(default=None, sa_type=Text)
