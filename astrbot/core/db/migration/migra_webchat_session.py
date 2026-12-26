"""Backfill WebChat sessions from the legacy display history."""

from sqlalchemy import func, select
from sqlmodel import col

from astrbot.core.db.database import SQLAlchemyDatabase
from astrbot.core.db.models import (
    ConversationV3,
    PlatformMessageHistory,
    PlatformSession,
)


async def migrate_webchat_session(db_helper: SQLAlchemyDatabase) -> None:
    """Import missing WebChat sessions without modifying existing ones.

    Args:
        db_helper: Database containing both historical messages and current sessions.
    """
    async with db_helper.write_transaction() as session:
        # Older WebChat conversations used the default dashboard username in the UMO.
        prefix = "webchat:FriendMessage:webchat!astrbot!"
        title = (
            select(col(ConversationV3.title))
            .where(
                col(ConversationV3.umo) == prefix + col(PlatformMessageHistory.user_id)
            )
            .order_by(col(ConversationV3.id).desc())
            .limit(1)
            .scalar_subquery()
        )
        existing = (
            select(col(PlatformSession.session_id))
            .where(
                col(PlatformSession.session_id) == col(PlatformMessageHistory.user_id)
            )
            .exists()
        )
        rows = await session.execute(
            select(
                col(PlatformMessageHistory.user_id),
                col(PlatformMessageHistory.sender_name),
                func.min(PlatformMessageHistory.created_at),
                func.max(PlatformMessageHistory.updated_at),
                title,
            )
            .where(
                col(PlatformMessageHistory.platform_id) == "webchat",
                col(PlatformMessageHistory.sender_id) != "bot",
                ~existing,
            )
            .group_by(col(PlatformMessageHistory.user_id))
        )
        session.add_all(
            PlatformSession(
                session_id=user_id,
                platform_id="webchat",
                creator=sender_name or "guest",
                is_group=0,
                created_at=created_at,
                updated_at=updated_at,
                display_name=display_name,
            )
            for user_id, sender_name, created_at, updated_at, display_name in rows
        )
