"""Persistence for attachment metadata. File I/O belongs to the caller."""

from dataclasses import dataclass

from sqlalchemy import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, select, update

from astrbot.core.db.models import Attachment


@dataclass(slots=True)
class AttachmentRepository:
    """Manage attachment records within the caller's transaction."""

    _session: AsyncSession

    async def create(self, path: str, type: str, mime_type: str) -> Attachment:
        """Register an existing file and assign its public attachment ID."""
        attachment = Attachment(path=path, type=type, mime_type=mime_type)
        self._session.add(attachment)
        return attachment

    async def get(self, attachment_id: str) -> Attachment | None:
        """Look up an attachment by its public ID."""
        result = await self._session.execute(
            select(Attachment).where(Attachment.attachment_id == attachment_id)
        )
        return result.scalar_one_or_none()

    async def get_many(self, attachment_ids: list[str]) -> list[Attachment]:
        """Return the matching records, omitting unknown IDs."""
        if not attachment_ids:
            return []
        result = await self._session.scalars(
            select(Attachment).where(col(Attachment.attachment_id).in_(attachment_ids))
        )
        return list(result)

    async def update_path(self, attachment_id: str, path: str) -> None:
        """Rebase a restored attachment without loading its other fields."""
        await self._session.execute(
            update(Attachment)
            .where(col(Attachment.attachment_id) == attachment_id)
            .values(path=path)
        )

    async def delete(self, attachment_id: str) -> bool:
        """Return whether a record existed for this ID."""
        return await self.delete_many([attachment_id]) > 0

    async def delete_many(self, attachment_ids: list[str]) -> int:
        """Delete matching records and return the number removed."""
        if not attachment_ids:
            return 0
        result = await self._session.execute(
            delete(Attachment).where(col(Attachment.attachment_id).in_(attachment_ids))
        )
        assert isinstance(result, CursorResult)
        return result.rowcount
