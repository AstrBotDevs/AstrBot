"""Read historical turn totals alongside the request-level chat ledger."""

from sqlalchemy import literal, or_, union_all
from sqlalchemy.sql.selectable import Subquery
from sqlmodel import func, select

from astrbot.core.db.migration.migra_provider_stats import uses_legacy_provider_stats

from .po import ChatRequestStat, ProviderStat

# Native turns stopped writing ProviderStat when the request ledger was added.
# Historical rows retain their original per-turn measurements.
ledger_usage = select(
    ChatRequestStat.created_at,
    ChatRequestStat.umo,
    ChatRequestStat.conversation_id,
    ChatRequestStat.plugin_id,
    ChatRequestStat.provider_id,
    ChatRequestStat.provider_model,
    ChatRequestStat.token_input_other,
    ChatRequestStat.token_input_cached,
    ChatRequestStat.token_output,
    ChatRequestStat.status,
    ChatRequestStat.duration,
    ChatRequestStat.time_to_first_token,
    ChatRequestStat.legacy_agent_type.is_(None).label("is_request"),
).where(
    or_(
        ChatRequestStat.legacy_agent_type.is_(None),
        ChatRequestStat.legacy_agent_type == "internal",
    )
)

combined_usage = union_all(
    ledger_usage,
    select(
        ProviderStat.created_at,
        ProviderStat.umo,
        ProviderStat.conversation_id,
        literal(None).label("plugin_id"),
        ProviderStat.provider_id,
        ProviderStat.provider_model,
        ProviderStat.token_input_other,
        ProviderStat.token_input_cached,
        ProviderStat.token_output,
        ProviderStat.status,
        (ProviderStat.end_time - ProviderStat.start_time).label("duration"),
        func.nullif(ProviderStat.time_to_first_token, 0).label("time_to_first_token"),
        literal(False).label("is_request"),
    ).where(ProviderStat.agent_type == "internal"),
).subquery("chat_usage")


def get_chat_usage() -> Subquery:
    """Select the usage sources available in this release.

    Returns:
        A subquery combining chat requests and internal Agent turns.
    """
    return (
        combined_usage
        if uses_legacy_provider_stats()
        else ledger_usage.subquery("chat_usage")
    )
