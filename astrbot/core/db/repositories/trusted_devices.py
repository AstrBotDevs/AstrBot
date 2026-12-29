"""Trusted device records associated with dashboard sign-in."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, select

from astrbot.core.db.models import DashboardTrustedDevice


@dataclass(slots=True)
class TrustedDeviceRepository:
    """Store only token and secret hashes for a time-limited device grant."""

    _session: AsyncSession

    async def is_valid(self, token_hash: str, secret_hash: str, now: datetime) -> bool:
        """Require an unexpired grant for the current TOTP secret."""
        query = select(DashboardTrustedDevice.id).where(
            DashboardTrustedDevice.token_hash == token_hash,
            DashboardTrustedDevice.totp_secret_hash == secret_hash,
            col(DashboardTrustedDevice.expires_at) > now,
        )
        return await self._session.scalar(query) is not None

    async def issue(
        self, token_hash: str, secret_hash: str, expires_at: datetime
    ) -> None:
        """Replace a previous grant for the same token in the current transaction."""
        await self._session.execute(
            delete(DashboardTrustedDevice).where(
                col(DashboardTrustedDevice.token_hash) == token_hash
            )
        )
        self._session.add(
            DashboardTrustedDevice(
                token_hash=token_hash,
                totp_secret_hash=secret_hash,
                expires_at=expires_at,
            )
        )

    async def remove_expired(self, now: datetime) -> None:
        """Discard expired grants, including those expiring at the cutoff."""
        await self._session.execute(
            delete(DashboardTrustedDevice).where(
                col(DashboardTrustedDevice.expires_at) <= now
            )
        )

    async def revoke_all(self) -> None:
        """Invalidate every device grant after a credential change."""
        await self._session.execute(delete(DashboardTrustedDevice))
