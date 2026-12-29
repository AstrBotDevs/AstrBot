"""Persistence for named agent configurations."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from astrbot.core.agent.config import StoredAgentConfig
from astrbot.core.db.models import AgentConfigRecord


@dataclass(slots=True)
class AgentConfigRepository:
    """Translate between portable runtime configurations and stored records."""

    _session: AsyncSession

    async def list_all(self) -> list[StoredAgentConfig]:
        """Return configurations in stable creation order."""
        rows = await self._session.scalars(
            select(AgentConfigRecord).order_by(
                col(AgentConfigRecord.created_at), col(AgentConfigRecord.config_id)
            )
        )
        return [
            StoredAgentConfig.model_validate(row, from_attributes=True) for row in rows
        ]

    async def get(self, config_id: str) -> StoredAgentConfig | None:
        """Look up a detached configuration by its stable identity."""
        row = await self._session.get(AgentConfigRecord, config_id)
        if row is None:
            return None
        return StoredAgentConfig.model_validate(row, from_attributes=True)

    async def save(self, config: StoredAgentConfig) -> None:
        """Upsert runtime options while preserving the original creation time."""
        row = await self._session.get(AgentConfigRecord, config.config_id)
        if row is None:
            self._session.add(
                AgentConfigRecord.model_validate(config, from_attributes=True)
            )
        else:
            row.sqlmodel_update(config.model_dump())

    async def delete(self, config_id: str) -> bool:
        """Return whether a configuration was removed."""
        row = await self._session.get(AgentConfigRecord, config_id)
        if row is None:
            return False
        await self._session.delete(row)
        return True
