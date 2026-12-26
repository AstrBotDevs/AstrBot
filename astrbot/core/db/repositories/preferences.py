from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, func, select

from astrbot.core.db.models import Preference


@dataclass(slots=True)
class PreferenceRepository:
    """Store values by scope, owner and key."""

    _session: AsyncSession

    async def select_conversation(self, umo: str, cid: str) -> None:
        """Preserve the preference format consumed by existing plugins."""
        await self.set("umo", umo, "sel_conv_id", {"val": cid})

    async def set(self, scope: str, scope_id: str, key: str, value: dict) -> Preference:
        """Insert a new preference record or update if it exists."""
        existing_preference = await self.get(scope, scope_id, key)
        if existing_preference:
            existing_preference.value = value
            return existing_preference
        new_preference = Preference(
            scope=scope,
            scope_id=scope_id,
            key=key,
            value=value,
        )
        self._session.add(new_preference)
        return new_preference

    async def get(self, scope: str, scope_id: str, key: str) -> Preference | None:
        """Get a preference by key."""
        query = select(Preference).where(
            Preference.scope == scope,
            Preference.scope_id == scope_id,
            Preference.key == key,
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def list_entries(
        self,
        scope: str | None = None,
        scope_id: str | None = None,
        key: str | None = None,
    ) -> list[Preference]:
        """Get preferences, optionally filtered by scope, scope ID, or key."""
        query = select(Preference)
        if scope is not None:
            query = query.where(Preference.scope == scope)
        if scope_id is not None:
            query = query.where(Preference.scope_id == scope_id)
        if key is not None:
            query = query.where(Preference.key == key)
        result = await self._session.execute(query)
        return list(result.scalars())

    async def remove(self, scope: str, scope_id: str, key: str) -> None:
        """Remove a preference by scope ID and key."""
        await self._session.execute(
            delete(Preference).where(
                col(Preference.scope) == scope,
                col(Preference.scope_id) == scope_id,
                col(Preference.key) == key,
            ),
        )

    async def clear(self, scope: str, scope_id: str) -> None:
        """Clear all preferences for a specific scope ID."""
        await self._session.execute(
            delete(Preference).where(
                col(Preference.scope) == scope,
                col(Preference.scope_id) == scope_id,
            ),
        )

    async def list_for_platform(
        self, platform_id: str, scope: str, key: str
    ) -> list[Preference]:
        """Load one kind of binding from an exact, case-sensitive platform segment."""
        prefix = f"{platform_id}:"
        query = select(Preference).where(
            Preference.scope == scope,
            Preference.key == key,
            func.substr(col(Preference.scope_id), 1, len(prefix)) == prefix,
        )
        return list(await self._session.scalars(query))

    async def remove_for_platform(
        self,
        platform_id: str,
        scope: str,
        *,
        only_keys: Collection[str] | None = None,
        preserve_keys: Collection[str] = (),
    ) -> None:
        """Remove matching preferences without loading their JSON payloads.

        Args:
            platform_id: Literal platform segment, including any wildcard characters.
            scope: Preference category whose owner begins with this platform.
            only_keys: Restrict deletion to these keys. An empty set deletes nothing.
            preserve_keys: Additional keys that must survive the deletion.
        """
        prefix = f"{platform_id}:"
        statement = delete(Preference).where(
            col(Preference.scope) == scope,
            func.substr(col(Preference.scope_id), 1, len(prefix)) == prefix,
        )
        if only_keys is not None:
            statement = statement.where(col(Preference.key).in_(only_keys))
        if preserve_keys:
            statement = statement.where(col(Preference.key).not_in(preserve_keys))
        await self._session.execute(statement)

    async def keys(self, scope: str, scope_id: str) -> list[str]:
        """List keys in ascending order without loading large JSON values."""
        query = (
            select(Preference.key)
            .where(Preference.scope == scope, Preference.scope_id == scope_id)
            .order_by(col(Preference.key))
        )
        return list(await self._session.scalars(query))

    async def count(self, scope: str, scope_id: str, key: str | None = None) -> int:
        """Count matching entries without fetching their values."""
        query = (
            select(func.count())
            .select_from(Preference)
            .where(Preference.scope == scope, Preference.scope_id == scope_id)
        )
        if key is not None:
            query = query.where(Preference.key == key)
        return (await self._session.execute(query)).scalar_one()

    async def replace_scope_key(
        self, scope: str, key: str, values: dict[str, dict]
    ) -> None:
        """Replace all records for a key with the supplied owner-to-value mapping."""
        await self._session.execute(
            delete(Preference).where(
                col(Preference.scope) == scope,
                col(Preference.key) == key,
            )
        )
        self._session.add_all(
            Preference(scope=scope, scope_id=target, key=key, value=value)
            for target, value in values.items()
        )
