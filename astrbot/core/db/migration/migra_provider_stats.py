"""Retire the per-turn provider table after its v4.30 deprecation period."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

import astrbot
from astrbot.core.utils.version_comparator import VersionComparator


def uses_legacy_provider_stats(version: str | None = None) -> bool:
    """Return whether a release uses the per-turn table.

    Args:
        version: AstrBot version to check. Defaults to the running version.

    Returns:
        True for releases before the v4.32 migration, including v4.30 and v4.31.
    """
    version = version or astrbot.__version__
    # Include v4.32 prereleases in the new schema.
    return VersionComparator.compare_version(version, "4.32.0-0") < 0


async def migrate_provider_stats(conn: AsyncConnection) -> None:
    """Copy, verify and drop the old table in the caller's write transaction.

    Args:
        conn: SQLite connection holding the write lock for startup or restore.

    Raises:
        RuntimeError: The inserted row count or any token subtotal differs.
    """
    if not await conn.scalar(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_stats'")
    ):
        return

    last_id = await conn.scalar(
        text("SELECT coalesce(max(id), 0) FROM chat_request_stats")
    )
    totals = """
        SELECT count(*), sum(token_input_other), sum(token_input_cached), sum(token_output)
    """
    expected = (await conn.execute(text(totals + " FROM provider_stats"))).one()
    # Let SQLite allocate fresh IDs. Old archives can contain both tables
    # with overlapping primary keys.
    await conn.execute(
        text("""
            INSERT INTO chat_request_stats (
                created_at, umo, conversation_id, provider_id, provider_model,
                token_input_other, token_input_cached, token_output, status,
                duration, time_to_first_token, legacy_agent_type
            )
            SELECT created_at, umo, conversation_id, provider_id, coalesce(provider_model, ''),
                token_input_other, token_input_cached, token_output, status,
                end_time - start_time, nullif(time_to_first_token, 0), agent_type
            FROM provider_stats
        """)
    )
    copied = (
        await conn.execute(
            text(totals + " FROM chat_request_stats WHERE id > :last_id"),
            {"last_id": last_id},
        )
    ).one()
    if copied != expected:
        raise RuntimeError("Historical provider usage failed verification")
    await conn.execute(text("DROP TABLE provider_stats"))
