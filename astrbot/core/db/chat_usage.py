"""Read historical turn totals alongside the request-level chat ledger."""

from sqlalchemy import func, literal, select, union_all
from sqlmodel import col

from .models import ChatRequestStat, ProviderStat

# Native turns stopped writing ProviderStat when the request ledger was added.
# Historical rows retain their original per-turn measurements.
chat_usage = union_all(
    select(
        col(ChatRequestStat.created_at),
        col(ChatRequestStat.umo),
        col(ChatRequestStat.conversation_id),
        col(ChatRequestStat.plugin_id),
        col(ChatRequestStat.provider_id),
        col(ChatRequestStat.provider_model),
        col(ChatRequestStat.token_input_other),
        col(ChatRequestStat.token_input_cached),
        col(ChatRequestStat.token_output),
        col(ChatRequestStat.status),
        col(ChatRequestStat.duration),
        col(ChatRequestStat.time_to_first_token),
        literal(True).label("is_request"),
    ),
    select(
        col(ProviderStat.created_at),
        col(ProviderStat.umo),
        col(ProviderStat.conversation_id),
        literal(None).label("plugin_id"),
        col(ProviderStat.provider_id),
        col(ProviderStat.provider_model),
        col(ProviderStat.token_input_other),
        col(ProviderStat.token_input_cached),
        col(ProviderStat.token_output),
        col(ProviderStat.status),
        (col(ProviderStat.end_time) - col(ProviderStat.start_time)).label("duration"),
        func.nullif(col(ProviderStat.time_to_first_token), 0).label(
            "time_to_first_token"
        ),
        literal(False).label("is_request"),
    ).where(col(ProviderStat.agent_type) == "internal"),
).subquery("chat_usage")
