import uuid
from typing import ClassVar

from sqlmodel import JSON, Field, Text

from .base import TableNameMixin, TimestampMixin


class AgentConfigRecord(TableNameMixin, TimestampMixin, table=True):
    """Reusable agent configuration; session state is stored by its runtime."""

    table_name: ClassVar[str] = "agent_configs"

    config_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    name: str = Field(max_length=128, nullable=False)
    description: str = Field(default="", sa_type=Text)
    enabled: bool = True
    runtime: str = Field(nullable=False)
    config: dict = Field(default_factory=dict, sa_type=JSON)
