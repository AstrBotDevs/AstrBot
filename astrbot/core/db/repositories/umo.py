from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, func, or_, select

from astrbot.core.db.models import ConversationV3, UmoAlias, UmoSender


@dataclass(slots=True)
class UmoRepository:
    """Resolve session aliases and sender metadata."""

    _session: AsyncSession

    async def list_known(self) -> list[str]:
        """Order origins by the latest conversation, sender or alias update."""
        sources = (
            select(col(ConversationV3.umo), col(ConversationV3.updated_at))
            .union_all(
                select(UmoSender.umo, UmoSender.updated_at),
                select(UmoAlias.umo, UmoAlias.updated_at),
            )
            .subquery()
        )
        query = (
            select(sources.c.umo)
            .where(sources.c.umo.is_not(None), sources.c.umo != "")
            .group_by(sources.c.umo)
            .order_by(func.max(sources.c.updated_at).desc(), sources.c.umo.asc())
        )
        return list(await self._session.scalars(query))

    async def delete_for_platform(self, platform_id: str) -> None:
        """Delete aliases and senders whose exact platform segment matches."""
        prefix = f"{platform_id}:"
        for model in (UmoAlias, UmoSender):
            await self._session.execute(
                delete(model).where(
                    func.substr(col(model.umo), 1, len(prefix)) == prefix
                )
            )

    async def upsert_alias(
        self,
        umo: str,
        creator_sender_id: str,
        auto_name: str | None,
        user_alias: str | None,
    ) -> UmoAlias:
        """Create or replace user-controlled alias metadata for a UMO.

        Args:
            umo: Unified message origin to name.
            creator_sender_id: Sender responsible for the manual alias update.
            auto_name: Latest name discovered from platform metadata.
            user_alias: User-controlled display alias.

        Returns:
            Persisted UMO alias record.
        """
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoAlias).values(
            umo=umo,
            creator_sender_id=creator_sender_id,
            auto_name=auto_name,
            user_alias=user_alias,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoAlias.umo],
            set_={
                "creator_sender_id": statement.excluded.creator_sender_id,
                "auto_name": statement.excluded.auto_name,
                "user_alias": statement.excluded.user_alias,
                "updated_at": now,
            },
        )
        await self._session.execute(statement)
        result = await self._session.execute(
            select(UmoAlias)
            .where(col(UmoAlias.umo) == umo)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def upsert_auto_name(
        self, umo: str, creator_sender_id: str, auto_name: str
    ) -> None:
        """Persist an automatic UMO name without changing its manual alias.

        Args:
            umo: Unified message origin to name.
            creator_sender_id: Sender that first caused the UMO to be recorded.
            auto_name: Name discovered from the inbound platform message.
        """
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoAlias).values(
            umo=umo,
            creator_sender_id=creator_sender_id,
            auto_name=auto_name,
            user_alias=None,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoAlias.umo],
            set_={
                "auto_name": statement.excluded.auto_name,
                "updated_at": now,
            },
            where=col(UmoAlias.auto_name).is_distinct_from(
                statement.excluded.auto_name
            ),
        )
        await self._session.execute(statement)

    async def get_alias(self, umo: str) -> UmoAlias | None:
        """Get alias metadata for one UMO."""
        result = await self._session.execute(
            select(UmoAlias)
            .where(col(UmoAlias.umo) == umo)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_aliases(self, umos: list[str] | None = None) -> list[UmoAlias]:
        """Get alias metadata, optionally restricted to a UMO list."""
        if umos is not None and not umos:
            return []

        query = select(UmoAlias).execution_options(populate_existing=True)
        if umos is not None:
            query = query.where(col(UmoAlias.umo).in_(umos))
        result = await self._session.execute(query)
        return list(result.scalars().all())

    async def upsert_sender(self, umo: str, sender_id: str, sender_name: str) -> None:
        """Insert a sender or update a changed, nonempty name.

        Args:
            umo: Unified message origin containing the sender.
            sender_id: Sender identifier reported by the platform.
            sender_name: Latest display name, or an empty string if unavailable.
        """
        if not sender_id:
            return
        now = datetime.now(UTC)
        statement = sqlite_insert(UmoSender).values(
            umo=umo,
            sender_id=sender_id,
            sender_name=sender_name,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[UmoSender.umo, UmoSender.sender_id],
            set_={"sender_name": statement.excluded.sender_name, "updated_at": now},
            where=(statement.excluded.sender_name != "")
            & col(UmoSender.sender_name).is_distinct_from(
                statement.excluded.sender_name
            ),
        )
        await self._session.execute(statement)

    async def list_senders(
        self,
        search: str = "",
        limit: int = 50,
        sender_ids: list[str] | None = None,
        offset: int = 0,
    ) -> list[tuple[UmoSender, UmoAlias | None]]:
        """Search sender metadata joined to session aliases.

        Args:
            search: Literal substring matched against sender and session metadata.
            limit: Maximum number of results to return.
            sender_ids: Resolve the latest record per exact sender ID when provided.
            offset: Number of deduplicated results to skip.

        Returns:
            The latest matching sender and optional alias per platform and sender
            ID, most recently updated first. Exact ID resolution returns one
            record per ID instead.
        """
        query = (
            select(UmoSender, UmoAlias)
            .execution_options(populate_existing=True)
            .outerjoin(UmoAlias, col(UmoSender.umo) == col(UmoAlias.umo))
        )
        if sender_ids is not None:
            if not sender_ids:
                return []
            query = query.where(col(UmoSender.sender_id).in_(sender_ids))
        if search:
            query = query.where(
                or_(
                    *(
                        column.icontains(search, autoescape=True)
                        for column in (
                            col(UmoSender.sender_id),
                            col(UmoSender.sender_name),
                            col(UmoSender.umo),
                            col(UmoAlias.auto_name),
                            col(UmoAlias.user_alias),
                        )
                    )
                )
            )
        # Derive the instance ID from UMO; deduplicate before limiting results.
        platform_id = func.substr(
            UmoSender.umo, 1, func.instr(col(UmoSender.umo) + ":", ":") - 1
        )
        ranked = query.with_only_columns(
            col(UmoSender.id),
            func.row_number()
            .over(
                partition_by=(
                    [UmoSender.sender_id]
                    if sender_ids is not None
                    else [platform_id, UmoSender.sender_id]
                ),
                order_by=(col(UmoSender.updated_at).desc(), col(UmoSender.id).desc()),
            )
            .label("rank"),
        ).subquery()
        query = query.where(
            col(UmoSender.id).in_(select(ranked.c.id).where(ranked.c.rank == 1))
        )
        query = (
            query.order_by(col(UmoSender.updated_at).desc(), col(UmoSender.id).desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self._session.execute(query)
        return [(sender, alias) for sender, alias in result.all()]
