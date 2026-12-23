"""Database persistence for reusable agent configurations, separate from agent history."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from astrbot.core.agent.config import StoredAgentConfig

if TYPE_CHECKING:
    from astrbot.core.db import Database


class AgentConfigStore:
    """Read and persist configurations without interpreting runtime-owned options."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.lock = asyncio.Lock()

    async def list(self) -> list[StoredAgentConfig]:
        """Return reusable configurations in creation order.

        Returns:
            Detached portable records.
        """
        async with self.db.read() as uow:
            return await uow.agent_configs.list_all()

    async def get(self, config_id: str) -> StoredAgentConfig:
        """Find a configuration by stable identity.

        Args:
            config_id: Persistent agent_config identity.

        Returns:
            The detached configuration.

        Raises:
            ValueError: If the agent_config is missing.
        """
        async with self.db.read() as uow:
            config = await uow.agent_configs.get(config_id)
        if config is None:
            raise ValueError(f"Agent configuration not found: {config_id}")
        return config

    async def save(self, agent_config: StoredAgentConfig) -> StoredAgentConfig:
        """Atomically create or replace a configuration.

        Args:
            agent_config: Validated metadata and runtime configuration.

        Returns:
            The persisted record.
        """
        async with self.db.write() as uow:
            await uow.agent_configs.save(agent_config)
        return agent_config

    async def delete(self, config_id: str) -> None:
        """Delete a record after the caller has checked references.

        Args:
            config_id: Persistent agent_config identity.

        Raises:
            ValueError: If the record does not exist.
        """
        async with self.db.write() as uow:
            if not await uow.agent_configs.delete(config_id):
                raise ValueError(f"Agent configuration not found: {config_id}")
