from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, desc, or_, select, update

from astrbot.core.db.models import ApiKey


@dataclass(slots=True)
class ApiKeyRepository:
    """Manage external API keys and their last-use timestamps."""

    _session: AsyncSession

    async def create(
        self,
        name: str,
        key_hash: str,
        key_prefix: str,
        scopes: list[str] | None,
        created_by: str,
        expires_at: datetime | None = None,
    ) -> ApiKey:
        """Create a new API key record."""
        api_key = ApiKey(
            name=name,
            key_hash=key_hash,
            key_prefix=key_prefix,
            scopes=scopes,
            created_by=created_by,
            expires_at=expires_at,
        )
        self._session.add(api_key)
        await self._session.flush()
        await self._session.refresh(api_key)
        return api_key

    async def list_all(self) -> list[ApiKey]:
        """List all API keys."""
        result = await self._session.execute(
            select(ApiKey).order_by(desc(ApiKey.created_at))
        )
        return list(result.scalars().all())

    async def get(self, key_id: str) -> ApiKey | None:
        """Get an API key by key_id."""
        result = await self._session.execute(
            select(ApiKey).where(ApiKey.key_id == key_id)
        )
        return result.scalar_one_or_none()

    async def get_active_by_hash(self, key_hash: str) -> ApiKey | None:
        """Get an active API key by hash (not revoked, not expired)."""
        now = datetime.now(UTC)
        query = select(ApiKey).where(
            ApiKey.key_hash == key_hash,
            col(ApiKey.revoked_at).is_(None),
            or_(col(ApiKey.expires_at).is_(None), col(ApiKey.expires_at) > now),
        )
        result = await self._session.execute(query)
        return result.scalar_one_or_none()

    async def touch(self, key_id: str) -> None:
        """Update last_used_at of an API key."""
        await self._session.execute(
            update(ApiKey)
            .where(col(ApiKey.key_id) == key_id)
            .values(last_used_at=datetime.now(UTC)),
        )

    async def revoke(self, key_id: str) -> bool:
        """Revoke an API key."""
        query = (
            update(ApiKey)
            .where(col(ApiKey.key_id) == key_id)
            .values(revoked_at=datetime.now(UTC))
        )
        result = await self._session.execute(query)
        assert isinstance(result, CursorResult)
        return result.rowcount > 0

    async def delete(self, key_id: str) -> bool:
        """Delete an API key."""
        result = await self._session.execute(
            delete(ApiKey).where(col(ApiKey.key_id) == key_id)
        )
        assert isinstance(result, CursorResult)
        return result.rowcount > 0
