from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, select

from astrbot.core.db.models import CommandConfig, CommandConflict


@dataclass(slots=True)
class CommandRepository:
    """Persist command overrides and conflict resolutions."""

    _session: AsyncSession

    async def list_configs(self) -> list[CommandConfig]:
        """Get all stored command configurations."""
        result = await self._session.execute(select(CommandConfig))
        return list(result.scalars().all())

    async def get_config(self, handler_full_name: str) -> CommandConfig | None:
        """Fetch a single command configuration by handler."""
        return await self._session.get(CommandConfig, handler_full_name)

    async def upsert_config(
        self,
        handler_full_name: str,
        plugin_name: str,
        module_path: str,
        original_command: str,
        *,
        resolved_command: str | None = None,
        enabled: bool | None = None,
        keep_original_alias: bool | None = None,
        conflict_key: str | None = None,
        resolution_strategy: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_managed: bool | None = None,
    ) -> CommandConfig:
        """Create or update a command configuration."""
        config = await self._session.get(CommandConfig, handler_full_name)
        if config is None:
            config = CommandConfig(
                handler_full_name=handler_full_name,
                plugin_name=plugin_name,
                module_path=module_path,
                original_command=original_command,
                conflict_key=conflict_key or original_command,
            )
            self._session.add(config)
        else:
            config.plugin_name = plugin_name
            config.module_path = module_path
            config.original_command = original_command
            if conflict_key is not None:
                config.conflict_key = conflict_key

        if resolved_command is not None:
            config.resolved_command = resolved_command
        if enabled is not None:
            config.enabled = enabled
        if keep_original_alias is not None:
            config.keep_original_alias = keep_original_alias
        if resolution_strategy is not None:
            config.resolution_strategy = resolution_strategy
        if note is not None:
            config.note = note
        if extra_data is not None:
            config.extra_data = extra_data
        if auto_managed is not None:
            config.auto_managed = auto_managed

        await self._session.flush()
        await self._session.refresh(config)
        return config

    async def delete_config(self, handler_full_name: str) -> None:
        """Delete a single command configuration."""
        await self.delete_configs([handler_full_name])

    async def delete_configs(self, handler_full_names: list[str]) -> None:
        """Bulk delete command configurations."""
        if not handler_full_names:
            return

        await self._session.execute(
            delete(CommandConfig).where(
                col(CommandConfig.handler_full_name).in_(handler_full_names),
            ),
        )

    async def list_conflicts(self, status: str | None = None) -> list[CommandConflict]:
        """List recorded command conflict entries."""
        query = select(CommandConflict)
        if status:
            query = query.where(CommandConflict.status == status)
        result = await self._session.execute(query)
        return list(result.scalars().all())

    async def upsert_conflict(
        self,
        conflict_key: str,
        handler_full_name: str,
        plugin_name: str,
        *,
        status: str | None = None,
        resolution: str | None = None,
        resolved_command: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_generated: bool | None = None,
    ) -> CommandConflict:
        """Create or update a conflict record."""
        result = await self._session.execute(
            select(CommandConflict).where(
                CommandConflict.conflict_key == conflict_key,
                CommandConflict.handler_full_name == handler_full_name,
            ),
        )
        record = result.scalar_one_or_none()
        if record is None:
            record = CommandConflict(
                conflict_key=conflict_key,
                handler_full_name=handler_full_name,
                plugin_name=plugin_name,
                status=status or "pending",
            )
            self._session.add(record)
        else:
            record.plugin_name = plugin_name
            if status is not None:
                record.status = status

        if resolution is not None:
            record.resolution = resolution
        if resolved_command is not None:
            record.resolved_command = resolved_command
        if note is not None:
            record.note = note
        if extra_data is not None:
            record.extra_data = extra_data
        if auto_generated is not None:
            record.auto_generated = auto_generated

        await self._session.flush()
        await self._session.refresh(record)
        return record

    async def delete_conflicts(self, ids: list[int]) -> None:
        """Delete conflict records."""
        if not ids:
            return

        await self._session.execute(
            delete(CommandConflict).where(col(CommandConflict.id).in_(ids)),
        )
