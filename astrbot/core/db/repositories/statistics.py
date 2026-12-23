from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import delete, insert, literal, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, desc, func

from astrbot.core.db.chat_usage import chat_usage
from astrbot.core.db.models import ChatRequestStat, PlatformStat, ProviderStat
from astrbot.core.db.models import (
    Platform as DeprecatedPlatformStat,
)
from astrbot.core.db.models import (
    Stats as DeprecatedStats,
)


@dataclass(frozen=True, slots=True)
class ConversationUsage:
    """Lifetime token totals for a single conversation."""

    record_count: int
    total_input_other: int
    total_input_cached: int
    total_output: int


@dataclass(frozen=True, slots=True)
class ChatUsage:
    """Common fields from current requests and historical turn statistics."""

    created_at: datetime
    umo: str | None
    conversation_id: str | None
    plugin_id: str | None
    provider_id: str
    provider_model: str | None
    token_input_other: int | None
    token_input_cached: int | None
    token_output: int | None
    status: str
    duration: float
    time_to_first_token: float | None
    is_request: bool


@dataclass(slots=True)
class StatisticsRepository:
    """Persist and aggregate platform and provider usage."""

    _session: AsyncSession

    async def record_requests(self, batch: list[ChatRequestStat]) -> None:
        """Write one batch of completed provider requests."""
        if batch:
            await self._session.execute(
                insert(ChatRequestStat),
                [record.model_dump(exclude={"id"}) for record in batch],
            )

    async def usage_since(self, start: datetime) -> list[ChatUsage]:
        """Fetch both generations of usage records from the UTC cutoff."""
        query = select(chat_usage).where(chat_usage.c.created_at >= start)
        rows = (await self._session.execute(query)).mappings()
        return [ChatUsage(**row) for row in rows]

    async def platform_since(self, start: datetime) -> list[PlatformStat]:
        """List hourly local counters in stable chronological order."""
        query = (
            select(PlatformStat)
            .where(col(PlatformStat.timestamp) >= start)
            .order_by(col(PlatformStat.timestamp), col(PlatformStat.id))
        )
        return list(await self._session.scalars(query))

    async def daily_usage(
        self, local_date: date, start_utc: datetime, end_utc: datetime
    ) -> tuple[int, int, int]:
        """Aggregate platform messages, tokens and distinct active sessions.

        Args:
            local_date: Local date of the platform counters.
            start_utc: Inclusive UTC boundary of the local day.
            end_utc: Exclusive UTC boundary of the next day.

        Returns:
            Counts of messages, tokens and sessions.
        """
        # Legacy counters may omit fractional seconds at midnight.
        messages = await self._session.scalar(
            select(func.coalesce(func.sum(col(PlatformStat.count)), 0)).where(
                func.date(col(PlatformStat.timestamp)) == local_date
            )
        )
        tokens = (
            func.coalesce(chat_usage.c.token_input_other, 0)
            + func.coalesce(chat_usage.c.token_input_cached, 0)
            + func.coalesce(chat_usage.c.token_output, 0)
        )
        query = select(
            func.coalesce(func.sum(tokens), 0),
            func.count(func.distinct(func.nullif(chat_usage.c.umo, ""))),
        ).where(chat_usage.c.created_at >= start_utc, chat_usage.c.created_at < end_utc)
        total, active = (await self._session.execute(query)).one()
        return messages or 0, total, active

    async def delete_usage_for_platform(self, platform_id: str) -> None:
        """Delete attributed records and preserve shared adapter counters."""
        prefix = f"{platform_id}:"
        for model in (ProviderStat, ChatRequestStat):
            await self._session.execute(
                delete(model).where(
                    func.substr(col(model.umo), 1, len(prefix)) == prefix
                )
            )

    async def conversation_usage(self, cid: str) -> ConversationUsage:
        """Sum the native request ledger and historical turn statistics."""
        query = select(
            func.count(),
            func.coalesce(func.sum(chat_usage.c.token_input_other), 0),
            func.coalesce(func.sum(chat_usage.c.token_input_cached), 0),
            func.coalesce(func.sum(chat_usage.c.token_output), 0),
        ).where(chat_usage.c.conversation_id == cid)
        count, other, cached, output = (await self._session.execute(query)).one()
        return ConversationUsage(count, other, cached, output)

    async def record_platform(
        self,
        platform_id: str,
        platform_type: str,
        count: int = 1,
        timestamp: datetime | None = None,
    ) -> None:
        """Insert a new platform statistic record."""
        if timestamp is None:
            timestamp = datetime.now().replace(
                minute=0,
                second=0,
                microsecond=0,
            )
        # sqlite3 stored whole seconds without a fractional suffix. Keep that
        # unique key so earlier counters are incremented in place after upgrade.
        statement = sqlite_insert(PlatformStat).values(
            timestamp=literal(timestamp.isoformat(" ")),
            platform_id=platform_id,
            platform_type=platform_type,
            count=count,
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    col(PlatformStat.timestamp),
                    col(PlatformStat.platform_id),
                    col(PlatformStat.platform_type),
                ],
                set_={"count": col(PlatformStat.count) + statement.excluded.count},
            )
        )

    async def count_platform(self) -> int:
        """Count the number of platform statistics records."""
        query = select(func.count()).select_from(PlatformStat)
        return (await self._session.execute(query)).scalar_one()

    async def aggregate_platform(self, offset_sec: int = 86400) -> list[PlatformStat]:
        """Get platform statistics within the specified offset in seconds.

        Rows are grouped by ``platform_id`` with ``count`` summed across the
        lookback window and ``id``, ``timestamp``, and ``platform_type`` taken
        from the latest row (``timestamp DESC, id DESC``).

        Args:
            offset_sec: Lookback window in seconds from the current local time.

        Returns:
            Aggregated ``PlatformStat`` rows grouped by ``platform_id``,
            ordered by latest timestamp descending.
        """
        now = datetime.now()
        start_time = now - timedelta(seconds=offset_sec)
        windowed = (
            select(
                col(PlatformStat.id).label("id"),
                col(PlatformStat.timestamp).label("timestamp"),
                col(PlatformStat.platform_id).label("platform_id"),
                col(PlatformStat.platform_type).label("platform_type"),
                func.sum(col(PlatformStat.count))
                .over(partition_by=col(PlatformStat.platform_id))
                .label("message_count"),
                func.row_number()
                .over(
                    partition_by=col(PlatformStat.platform_id),
                    order_by=(
                        desc(col(PlatformStat.timestamp)),
                        desc(col(PlatformStat.id)),
                    ),
                )
                .label("rn"),
            )
            .where(col(PlatformStat.timestamp) >= start_time)
            .subquery()
        )
        stmt = (
            select(
                windowed.c.id,
                windowed.c.timestamp,
                windowed.c.platform_id,
                windowed.c.platform_type,
                windowed.c.message_count,
            )
            .where(windowed.c.rn == 1)
            .order_by(desc(windowed.c.timestamp), desc(windowed.c.id))
        )
        result = await self._session.execute(stmt)
        return [
            PlatformStat(
                id=int(row.id),
                timestamp=row.timestamp,
                platform_id=row.platform_id,
                platform_type=row.platform_type,
                count=int(row.message_count or 0),
            )
            for row in result.all()
        ]

    async def record_provider(
        self,
        *,
        umo: str,
        provider_id: str,
        provider_model: str | None = None,
        conversation_id: str | None = None,
        status: str = "completed",
        stats: dict | None = None,
        agent_type: str = "internal",
    ) -> ProviderStat:
        """Insert a legacy provider statistic for an Agent turn."""
        stats = stats or {}
        token_usage = stats.get("token_usage", {})

        token_input_other = int(token_usage.get("input_other", 0) or 0)
        token_input_cached = int(token_usage.get("input_cached", 0) or 0)
        token_output = int(token_usage.get("output", 0) or 0)

        start_time = float(stats.get("start_time", 0.0) or 0.0)
        end_time = float(stats.get("end_time", 0.0) or 0.0)
        time_to_first_token = float(stats.get("time_to_first_token", 0.0) or 0.0)

        record = ProviderStat(
            agent_type=agent_type,
            status=status,
            umo=umo,
            conversation_id=conversation_id,
            provider_id=provider_id,
            provider_model=provider_model,
            token_input_other=token_input_other,
            token_input_cached=token_input_cached,
            token_output=token_output,
            start_time=start_time,
            end_time=end_time,
            time_to_first_token=time_to_first_token,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def base_stats(self, offset_sec: int = 86400) -> DeprecatedStats:
        """Get base statistics within the specified offset in seconds."""
        now = datetime.now()
        start_time = now - timedelta(seconds=offset_sec)
        result = await self._session.execute(
            select(PlatformStat).where(col(PlatformStat.timestamp) >= start_time),
        )
        deprecated_stats = DeprecatedStats()
        for data in result.scalars():
            deprecated_stats.platform.append(
                DeprecatedPlatformStat(
                    name=data.platform_id,
                    count=data.count,
                    timestamp=int(data.timestamp.timestamp()),
                ),
            )
        return deprecated_stats

    async def total_message_count(self) -> int:
        """Get the total message count from platform statistics."""
        result = await self._session.execute(
            select(func.sum(col(PlatformStat.count))).select_from(PlatformStat),
        )
        total_count = result.scalar_one_or_none()
        return total_count if total_count is not None else 0

    async def grouped_base_stats(self, offset_sec: int = 86400) -> DeprecatedStats:
        """Return historical message counts grouped by platform ID."""
        now = datetime.now()
        start_time = now - timedelta(seconds=offset_sec)
        result = await self._session.execute(
            select(col(PlatformStat.platform_id), func.sum(col(PlatformStat.count)))
            .where(col(PlatformStat.timestamp) >= start_time)
            .group_by(col(PlatformStat.platform_id)),
        )
        grouped_stats = result.all()
        deprecated_stats = DeprecatedStats()
        for platform_id, count in grouped_stats:
            deprecated_stats.platform.append(
                DeprecatedPlatformStat(
                    name=platform_id,
                    count=count,
                    timestamp=int(start_time.timestamp()),
                ),
            )
        return deprecated_stats
