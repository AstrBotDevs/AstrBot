"""Add token usage to the legacy conversation table before importing its rows."""

from sqlalchemy import text

from astrbot.core.db.database import SQLAlchemyDatabase
from astrbot.core.db.repositories.preferences import PreferenceRepository

_MIGRATION_KEY = "migration_done_token_usage_1"


async def migrate_token_usage(db_helper: SQLAlchemyDatabase) -> None:
    """Apply the legacy SQLite column change and its marker atomically.

    Args:
        db_helper: Host database containing both legacy data and preferences.
    """
    async with db_helper.write_transaction() as session:
        preferences = PreferenceRepository(session)
        if await preferences.get("global", "global", _MIGRATION_KEY):
            return

        columns = await session.execute(text("PRAGMA table_info(conversations)"))
        names = {column[1] for column in columns}
        if names and "token_usage" not in names:
            await session.execute(
                text(
                    "ALTER TABLE conversations "
                    "ADD COLUMN token_usage INTEGER NOT NULL DEFAULT 0"
                )
            )
        await preferences.set("global", "global", _MIGRATION_KEY, {"val": True})
