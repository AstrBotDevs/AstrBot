from dataclasses import dataclass
from datetime import datetime
from typing import Final, NewType

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, desc, select, update

from astrbot.core.db.models import CronJob

CronFieldNotSet = NewType("CronFieldNotSet", object)
CRON_FIELD_NOT_SET: Final = CronFieldNotSet(object())


@dataclass(slots=True)
class CronJobRepository:
    """Store schedules and their most recent run state."""

    _session: AsyncSession

    async def create(
        self,
        name: str,
        job_type: str,
        cron_expression: str | None,
        *,
        interval_seconds: int | None = None,
        interval_anchor_at: datetime | None = None,
        timezone: str | None = None,
        payload: dict | None = None,
        description: str | None = None,
        enabled: bool = True,
        persistent: bool = True,
        run_once: bool = False,
        status: str | None = None,
        job_id: str | None = None,
    ) -> CronJob:
        """Create and persist a cron job definition."""
        job = CronJob(
            name=name,
            job_type=job_type,
            cron_expression=cron_expression,
            interval_seconds=interval_seconds,
            interval_anchor_at=interval_anchor_at,
            timezone=timezone,
            payload=payload or {},
            description=description,
            enabled=enabled,
            persistent=persistent,
            run_once=run_once,
            status=status or "scheduled",
        )
        if job_id:
            job.job_id = job_id
        self._session.add(job)
        await self._session.flush()
        await self._session.refresh(job)
        return job

    async def update(
        self,
        job_id: str,
        *,
        name: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        cron_expression: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        interval_seconds: int | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        interval_anchor_at: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        timezone: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        payload: dict | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        description: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        enabled: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        persistent: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        run_once: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        status: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        next_run_time: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        last_run_at: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        last_error: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
    ) -> CronJob | None:
        """Update fields of a cron job by job_id."""
        updates: dict[str, object] = {}
        for key, val in {
            "name": name,
            "cron_expression": cron_expression,
            "interval_seconds": interval_seconds,
            "interval_anchor_at": interval_anchor_at,
            "timezone": timezone,
            "payload": payload,
            "description": description,
            "enabled": enabled,
            "persistent": persistent,
            "run_once": run_once,
            "status": status,
            "next_run_time": next_run_time,
            "last_run_at": last_run_at,
            "last_error": last_error,
        }.items():
            if val is CRON_FIELD_NOT_SET:
                continue
            updates[key] = val

        stmt = (
            update(CronJob)
            .where(col(CronJob.job_id) == job_id)
            .values(**updates)
            .execution_options(synchronize_session="fetch")
        )
        await self._session.execute(stmt)
        result = await self._session.execute(
            select(CronJob).where(col(CronJob.job_id) == job_id)
        )
        return result.scalar_one_or_none()

    async def delete(self, job_id: str) -> None:
        """Delete a cron job by its public job_id."""
        await self._session.execute(
            delete(CronJob).where(col(CronJob.job_id) == job_id)
        )

    async def get(self, job_id: str) -> CronJob | None:
        """Fetch a cron job by job_id."""
        result = await self._session.execute(
            select(CronJob).where(col(CronJob.job_id) == job_id)
        )
        return result.scalar_one_or_none()

    async def list_jobs(self, job_type: str | None = None) -> list[CronJob]:
        """List cron jobs, optionally filtered by job_type."""
        query = select(CronJob)
        if job_type:
            query = query.where(col(CronJob.job_type) == job_type)
        query = query.order_by(desc(CronJob.created_at))
        result = await self._session.execute(query)
        return list(result.scalars().all())
