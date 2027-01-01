import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from astrbot import logger
from astrbot.core.agent.runtime import Principal, PrincipalType
from astrbot.core.db import BaseDatabase
from astrbot.core.db.po import CronJob
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


def job_principal(job: CronJob) -> Principal:
    """Resolve a task owner without attributing legacy tasks to an SDK plugin.

    Args:
        job: Persisted task, including legacy sender-only records.

    Returns:
        The saved owner, original chat user, or a job-specific system identity.
    """
    payload = job.payload or {}
    if job.job_type == "active_agent" and "principal" in payload:
        return Principal(**payload["principal"])
    sender = payload.get("sender_id")
    if sender is not None and str(sender) and payload.get("origin") != "api":
        return Principal(PrincipalType.USER, str(sender))
    return Principal(PrincipalType.SYSTEM, job.job_id)


_CRONTAB_WEEKDAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_CRONTAB_WEEKDAY_PATTERN = re.compile(r"^(?:(\*)|(\d+)(?:-(\d+))?)(?:/(\d+))?$")


PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT = (
    "<system_reminder>\n"
    "# CRON JOB CONTEXT\n"
    "The following object describes the scheduled task that triggered you:\n"
    "{cron_job}\n\n"
    "You are now responding to a scheduled task. "
    "Do not greet the user or ask questions unless strictly necessary. "
    "Use the existing conversation and available tools to complete the task. "
    "If contacting the user, explain why and refer to the task naturally. "
    "Proceed according to your system instructions. "
    "Output using same language as previous conversation. "
    "You can use `send_message_to_user` to send images, files, and other generated artifacts. "
    "Only messages sent through `send_message_to_user` are delivered to the user. "
    "Use it for all user-facing messages, including any necessary summary. "
    'When finished, respond only with "Task complete".'
    "\n</system_reminder>"
)


def _normalize_crontab_day_of_week(day_of_week: str) -> str:
    """Normalize standard crontab weekdays for APScheduler.

    APScheduler treats numeric weekdays as Monday=0, while standard crontab and
    AstrBot's WebUI use Sunday=0/7. Numeric weekday fields are expanded to
    weekday names so the scheduled day remains unambiguous.

    Args:
        day_of_week: The day-of-week field from a five-part crontab expression.

    Returns:
        A day-of-week field compatible with APScheduler.

    Raises:
        ValueError: If a numeric weekday value or step is outside the supported
            crontab range.
    """
    normalized_parts: list[str] = []
    for raw_part in day_of_week.split(","):
        part = raw_part.strip().lower()
        match = _CRONTAB_WEEKDAY_PATTERN.fullmatch(part)
        if not match:
            normalized_parts.append(part)
            continue

        wildcard, start_text, end_text, step_text = match.groups()
        step = int(step_text or "1")
        if step < 1:
            raise ValueError("day_of_week step must be greater than 0")

        if wildcard:
            if step == 1:
                normalized_parts.append("*")
                continue
            values = range(0, 7, step)
        else:
            start = int(start_text)
            end = int(end_text) if end_text is not None else None
            if start < 0 or start > 7 or (end is not None and (end < 0 or end > 7)):
                raise ValueError("day_of_week values must be between 0 and 7")
            if end is not None and start > end:
                raise ValueError("day_of_week range start must not exceed end")
            if end is None:
                end = 7 if step_text else start
            values = range(start, end + 1, step)

        weekdays: list[int] = []
        for value in values:
            weekday = 0 if value == 7 else value
            if weekday not in weekdays:
                weekdays.append(weekday)

        if len(weekdays) == 7:
            normalized_parts.append("*")
        else:
            normalized_parts.extend(_CRONTAB_WEEKDAY_NAMES[value] for value in weekdays)

    return ",".join(normalized_parts)


class CronJobSchedulingError(Exception):
    """Raised when a cron job fails to be scheduled."""

    pass


class CronJobManager:
    """Central scheduler for BasicCronJob and ActiveAgentCronJob."""

    def __init__(self, db: BaseDatabase) -> None:
        self.db = db
        self.scheduler = AsyncIOScheduler()
        self._basic_handlers: dict[str, Callable[..., Any]] = {}
        self._lock = asyncio.Lock()
        self._job_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._started = False
        # The scheduler may start early via _schedule_job; track DB sync separately.
        self._db_synced = False
        # Each task records its schedule revision and whether it is a manual run.
        self._running_tasks: dict[str, dict[asyncio.Task, tuple[str | None, bool]]] = {}
        self._schedules: dict[str, Job] = {}
        # Ref-counted deletion markers. A run must not register after deletion
        # has started, and nested/concurrent deletes must not clear the marker
        # before the last deletion finishes.
        self._deleting_jobs: dict[str, int] = {}

    async def start(self, ctx: "Context") -> None:
        self.ctx: Context = ctx  # star context
        async with self._lock:
            if self._db_synced:
                return
            if not self._started:
                self.scheduler.start()
                self._started = True
            await self.sync_from_db()
            self._db_synced = True

    async def shutdown(self) -> None:
        async with self._lock:
            if not self._started:
                return
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)
            self._started = False
            self._db_synced = False

    async def sync_from_db(self) -> None:
        jobs = await self.db.list_cron_jobs()
        for snapshot in jobs:
            if not snapshot.enabled or not snapshot.persistent:
                continue
            async with self._job_lock(snapshot.job_id):
                # The list can predate an edit or deletion of this job.
                if snapshot.job_id in self._deleting_jobs:
                    continue
                job = await self.db.get_cron_job(snapshot.job_id)
                if not job or not job.enabled or not job.persistent:
                    continue
                scheduled = self._schedules.get(job.job_id)
                if scheduled is not None and (
                    self.scheduler.get_job(scheduled.id) is not None
                    or (
                        job.run_once
                        and (scheduled.kwargs["revision"], False)
                        in self._running_tasks.get(job.job_id, {}).values()
                    )
                ):
                    # Keep live schedules and scheduled one-shot callbacks that
                    # own cleanup. Manual runs still need their schedule restored.
                    continue
                if job.job_type == "basic" and job.job_id not in self._basic_handlers:
                    logger.warning(
                        "Skip scheduling basic cron job %s due to missing handler.",
                        job.job_id,
                    )
                    continue
                try:
                    self._schedule_job(job)
                except CronJobSchedulingError:
                    continue  # Error already logged in _schedule_job

    async def add_basic_job(
        self,
        *,
        name: str,
        cron_expression: str,
        handler: Callable[..., Any | Awaitable[Any]],
        description: str | None = None,
        timezone: str | None = None,
        payload: dict | None = None,
        enabled: bool = True,
        persistent: bool = False,
    ) -> CronJob:
        job = await self.db.create_cron_job(
            name=name,
            job_type="basic",
            cron_expression=cron_expression,
            timezone=timezone,
            payload=payload or {},
            description=description,
            enabled=enabled,
            persistent=persistent,
        )
        self._basic_handlers[job.job_id] = handler
        if enabled:
            self._schedule_job(job)
        return job

    async def add_active_job(
        self,
        *,
        name: str,
        cron_expression: str | None,
        payload: dict,
        description: str | None = None,
        timezone: str | None = None,
        enabled: bool = True,
        persistent: bool = True,
        run_once: bool = False,
        run_at: datetime | None = None,
        interval_seconds: int | None = None,
    ) -> CronJob:
        # If run_once with run_at, store run_at in payload for later reference.
        if run_once and run_at:
            payload = {**payload, "run_at": run_at.isoformat()}
        interval_anchor_at = None
        if interval_seconds is not None:
            interval_anchor_at = datetime.now(UTC)
            self._build_trigger(
                CronJob(
                    name=name,
                    job_type="active_agent",
                    cron_expression=cron_expression,
                    run_once=run_once,
                    payload=payload,
                    interval_seconds=interval_seconds,
                    interval_anchor_at=interval_anchor_at,
                )
            )
        job = await self.db.create_cron_job(
            name=name,
            job_type="active_agent",
            cron_expression=cron_expression,
            timezone=timezone,
            payload=payload,
            description=description,
            enabled=enabled,
            persistent=persistent,
            run_once=run_once,
            interval_seconds=interval_seconds,
            interval_anchor_at=interval_anchor_at,
        )
        if enabled:
            self._schedule_job(job)
        return job

    def _job_lock(self, job_id: str) -> asyncio.Lock:
        # Waiters and holders keep the lock alive without retaining idle entries.
        lock = self._job_locks.get(job_id)
        if lock is None:
            lock = self._job_locks[job_id] = asyncio.Lock()
        return lock

    async def update_job(
        self, job_id: str, *, payload_patch: dict | None = None, **kwargs
    ) -> CronJob | None:
        """Apply a partial edit to the latest job and its live schedule together.

        Args:
            job_id: Job to edit.
            payload_patch: Individual payload fields to merge. A null session
                or run_at clears that field.
            **kwargs: Explicit job fields, including any schedule changes.

        Returns:
            The updated job, or None if it no longer exists.

        Raises:
            CronJobSchedulingError: If the resulting schedule is invalid.
        """
        async with self._job_lock(job_id):
            if job_id in self._deleting_jobs:
                return None
            current_job = await self.db.get_cron_job(job_id)
            if not current_job:
                return None

            patch = dict(payload_patch or {})
            interval = kwargs.get("interval_seconds", current_job.interval_seconds)
            schedule_changed = "run_at" in patch or not {
                "run_once",
                "cron_expression",
                "interval_seconds",
            }.isdisjoint(kwargs)
            reschedule = schedule_changed or not {
                "payload",
                "enabled",
                "timezone",
            }.isdisjoint(kwargs)

            # Clear the other mode's fields only on a schedule edit. An
            # interval must be explicitly cleared before switching modes.
            if (
                schedule_changed
                and current_job.job_type == "active_agent"
                and interval is None
            ):
                if kwargs.get("run_once", current_job.run_once):
                    kwargs["cron_expression"] = None
                elif current_job.run_once or "run_at" in patch:
                    patch["run_at"] = None

            if patch:
                payload = dict(kwargs.get("payload", current_job.payload) or {})
                for key, value in patch.items():
                    if key in ("session", "run_at") and value is None:
                        payload.pop(key, None)
                    else:
                        payload[key] = value
                kwargs["payload"] = payload
            if not kwargs:
                return current_job

            if interval != current_job.interval_seconds:
                kwargs["interval_anchor_at"] = (
                    datetime.now(UTC) if interval is not None else None
                )
            candidate = current_job.model_copy(update=kwargs)
            keep_trigger = False
            if candidate.enabled or interval is not None or schedule_changed:
                # Invalid edits must not overwrite the durable job or remove its
                # working schedule. Disabled legacy jobs can still be corrected.
                trigger = self._build_trigger(candidate)
                scheduled = self._schedules.get(job_id)
                # A consumed date trigger must not be registered again at the
                # same deadline. Its current run still owns cleanup.
                keep_trigger = (
                    candidate.enabled
                    and self._started
                    and isinstance(trigger, DateTrigger)
                    and scheduled is not None
                    and isinstance(scheduled.trigger, DateTrigger)
                    and trigger.run_date == scheduled.trigger.run_date
                    and self.scheduler.get_job(scheduled.id) is None
                )
            if reschedule and not candidate.enabled:
                kwargs["next_run_time"] = None
            if (
                reschedule
                and candidate.enabled
                and not keep_trigger
                and current_job.status == "running"
            ):
                kwargs["status"] = "scheduled"
            job = await self.db.update_cron_job(job_id, **kwargs)
            if not job:
                return None
            if reschedule and not keep_trigger:
                if job.enabled:
                    self._schedule_job(job)
                else:
                    self._remove_scheduled(job_id)
            return job

    async def delete_job(
        self, job_id: str, *, expected_schedule: str | None = None
    ) -> None:
        """Remove a schedule and drain its active runs before deleting its row.

        Runs that have already started are cancelled and drained. Runs that
        start after deletion begins return without executing.

        Args:
            job_id: Job to delete, including any currently executing run.
            expected_schedule: Restrict automatic cleanup to the triggering schedule.
        """
        async with self._job_lock(job_id):
            if expected_schedule is not None and (
                self._get_schedule_revision(job_id) != expected_schedule
                or job_id in self._deleting_jobs
            ):
                return
            self._deleting_jobs[job_id] = self._deleting_jobs.get(job_id, 0) + 1
            self._remove_scheduled(job_id)
            self._basic_handlers.pop(job_id, None)
        try:
            tasks = [
                task
                for task, (schedule, _) in self._running_tasks.get(job_id, {}).items()
                if task is not asyncio.current_task()
                and not task.done()
                and (expected_schedule is None or schedule == expected_schedule)
            ]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.db.delete_cron_job(job_id)
        finally:
            remaining = self._deleting_jobs.get(job_id, 0) - 1
            if remaining > 0:
                self._deleting_jobs[job_id] = remaining
            else:
                self._deleting_jobs.pop(job_id, None)

    async def list_jobs(self, job_type: str | None = None) -> list[CronJob]:
        return await self.db.list_cron_jobs(job_type)

    def _remove_scheduled(self, job_id: str) -> None:
        scheduled = self._schedules.pop(job_id, None)
        if scheduled is not None and self.scheduler.get_job(scheduled.id):
            self.scheduler.remove_job(scheduled.id)

    def _get_schedule_revision(self, job_id: str) -> str | None:
        scheduled = self._schedules.get(job_id)
        return scheduled.kwargs["revision"] if scheduled else None

    def _build_trigger(
        self, job: CronJob
    ) -> CronTrigger | DateTrigger | IntervalTrigger:
        """Validate a job's timing without modifying stored or scheduled jobs.

        Args:
            job: Candidate job definition, including one-shot payload fields.

        Returns:
            A trigger using the same timezone and weekday rules as scheduling.

        Raises:
            CronJobSchedulingError: If the schedule cannot be parsed.
        """
        try:
            tzinfo = None
            if job.timezone:
                try:
                    tzinfo = ZoneInfo(job.timezone)
                except Exception:
                    logger.warning(
                        "Invalid timezone %s for cron job %s, fallback to system.",
                        job.timezone,
                        job.job_id,
                    )
            if job.interval_seconds is not None:
                seconds = job.interval_seconds
                if (
                    type(seconds) is not int
                    or not 60 <= seconds <= 2_147_483_647
                    or seconds % 60
                ):
                    raise ValueError(
                        "interval_seconds must be an integer multiple of 60 "
                        "between 60 and 2147483647"
                    )
                if job.run_once or job.cron_expression or job.payload.get("run_at"):
                    raise ValueError("interval cannot be combined with cron or run_at")
                anchor = job.interval_anchor_at
                if anchor is None:
                    raise ValueError("interval job missing interval_anchor_at")
                # SQLite returns naive UTC timestamps. Keep elapsed durations
                # independent of the display timezone and daylight saving time.
                if anchor.tzinfo is None:
                    anchor = anchor.replace(tzinfo=UTC)
                anchor = anchor.astimezone(UTC)
                trigger = IntervalTrigger(
                    seconds=seconds,
                    start_date=anchor + timedelta(seconds=seconds),
                    timezone=UTC,
                )
            elif job.run_once:
                run_at_str = None
                if isinstance(job.payload, dict):
                    run_at_str = job.payload.get("run_at")
                run_at_str = run_at_str or job.cron_expression
                if not run_at_str:
                    raise ValueError("run_once job missing run_at timestamp")
                run_at = datetime.fromisoformat(run_at_str)
                if run_at.tzinfo is None and tzinfo is not None:
                    run_at = run_at.replace(tzinfo=tzinfo)
                trigger = DateTrigger(run_date=run_at, timezone=tzinfo)
            else:
                if not job.cron_expression:
                    raise ValueError("recurring job missing cron_expression")
                minute, hour, day, month, day_of_week = job.cron_expression.split()
                normalized_cron_expression = " ".join(
                    [
                        minute,
                        hour,
                        day,
                        month,
                        _normalize_crontab_day_of_week(day_of_week),
                    ]
                )
                trigger = CronTrigger.from_crontab(
                    normalized_cron_expression, timezone=tzinfo
                )
            return trigger
        except (ValueError, TypeError) as e:
            logger.exception("Failed to build trigger for cron job %s", job.job_id)
            raise CronJobSchedulingError(str(e)) from e

    def _schedule_job(self, job: CronJob) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        try:
            trigger = self._build_trigger(job)
            self._remove_scheduled(job.job_id)
            revision = uuid4().hex
            # Replacement one-shots get their own executor slot. Recurring
            # jobs keep their normal limit across edits.
            self._schedules[job.job_id] = self.scheduler.add_job(
                self._run_job,
                id=revision if job.run_once else job.job_id,
                trigger=trigger,
                args=[job.job_id],
                kwargs={"revision": revision},
                misfire_grace_time=300,
            )
            asyncio.create_task(self._store_next_run_time(job.job_id, revision))
        except (ValueError, TypeError) as e:
            logger.exception("Failed to schedule cron job %s", job.job_id)
            raise CronJobSchedulingError(str(e)) from e

    async def _store_next_run_time(self, job_id: str, revision: str) -> None:
        """Persist the live deadline only while this schedule still owns it.

        Args:
            job_id: Task whose next deadline is being stored.
            revision: Scheduler entry created for this task definition.
        """
        async with self._job_lock(job_id):
            if self._get_schedule_revision(job_id) == revision:
                await self.db.update_cron_job(
                    job_id, next_run_time=self.get_next_run_time(job_id)
                )

    def get_next_run_time(self, job_id: str) -> datetime | None:
        """Read the live next-run time straight from the scheduler.

        The DB copy of ``next_run_time`` is written via a fire-and-forget
        task in ``_schedule_job``, so it can still be stale/None right after
        ``add_active_job``/``update_job`` return. The scheduler itself is
        updated synchronously, so callers that need an immediate answer
        should use this instead of the job row's ``next_run_time`` field.

        Args:
            job_id: The scheduled job's ID.

        Returns:
            The job's next scheduled run time in UTC, or None if the job
            is not currently scheduled.
        """
        scheduled = self._schedules.get(job_id)
        aps_job = self.scheduler.get_job(scheduled.id) if scheduled else None
        if not aps_job or aps_job.next_run_time is None:
            return None
        return aps_job.next_run_time.astimezone(UTC)

    async def run_job_now(self, job_id: str) -> None:
        await self._run_job(job_id, manual=True)

    async def _run_job(
        self,
        job_id: str,
        *,
        manual: bool = False,
        revision: str | None = None,
    ) -> None:
        task = asyncio.current_task()
        if task is None or job_id in self._deleting_jobs:
            return
        # Register before the first await so delete_job always snapshots a run
        # that has passed the deletion-marker check.
        if revision is None:
            revision = self._get_schedule_revision(job_id)
        self._running_tasks.setdefault(job_id, {})[task] = (revision, manual)
        try:
            job = await self.db.get_cron_job(job_id)
            async with self._job_lock(job_id):
                if job_id in self._deleting_jobs:
                    return
                current_schedule = self._get_schedule_revision(job_id)
                if revision != current_schedule:
                    if not manual:
                        return
                    # A manual run follows the latest saved definition.
                    job = await self.db.get_cron_job(job_id)
                    revision = current_schedule
                    self._running_tasks[job_id][task] = (revision, manual)
                elif job is not None and job.run_once:
                    # Same-deadline edits keep the revision but may change the
                    # payload after the initial lookup, so refresh under the lock.
                    job = await self.db.get_cron_job(job_id)
                if not job or (not job.enabled and not manual):
                    return
                start_time = datetime.now(UTC)
                await self.db.update_cron_job(
                    job_id, status="running", last_run_at=start_time, last_error=None
                )
            status = "completed"
            last_error = None
            try:
                if job.job_type == "basic":
                    await self._run_basic_job(job)
                elif job.job_type == "active_agent":
                    await self._run_active_agent_job(job, start_time=start_time)
                    status = "dispatched"
                else:
                    raise ValueError(f"Unknown cron job type: {job.job_type}")
            except asyncio.CancelledError:
                status = "cancelled"
                raise
            except Exception as e:  # noqa: BLE001
                status = "failed"
                last_error = str(e)
                logger.error(f"Cron job {job_id} failed: {e!s}", exc_info=True)
            finally:
                async with self._job_lock(job_id):
                    owns_status = revision == self._get_schedule_revision(job_id)
                    if not owns_status and job_id not in self._deleting_jobs:
                        current = await self.db.get_cron_job(job_id)
                        # Restarting or disabling may replace/remove the schedule.
                        # An edit marks it scheduled; a newer run changes last_run_at.
                        owns_status = (
                            current is not None
                            and current.status == "running"
                            and current.last_run_at is not None
                            and current.last_run_at.replace(tzinfo=UTC) == start_time
                        )
                    if owns_status:
                        await self.db.update_cron_job(
                            job_id,
                            status=status,
                            last_run_at=start_time,
                            last_error=last_error,
                            next_run_time=self.get_next_run_time(job_id),
                        )
                if (
                    revision is not None
                    and job.run_once
                    and not manual
                    and status != "cancelled"
                ):
                    await self.delete_job(job_id, expected_schedule=revision)
        finally:
            running = self._running_tasks.get(job_id)
            if running is not None:
                running.pop(task, None)
                if not running:
                    del self._running_tasks[job_id]

    async def _run_basic_job(self, job: CronJob) -> None:
        handler = self._basic_handlers.get(job.job_id)
        if not handler:
            raise RuntimeError(f"Basic cron job handler not found for {job.job_id}")
        payload = job.payload or {}
        result = handler(**payload) if payload else handler()
        if asyncio.iscoroutine(result):
            await result

    async def _run_active_agent_job(self, job: CronJob, start_time: datetime) -> None:
        payload = job.payload or {}
        delivery_umo = str(payload.get("session") or "").strip()
        umo = delivery_umo or str(
            MessageSession(
                platform_name="cron",
                message_type=MessageType.OTHER_MESSAGE,
                session_id=job.job_id,
            )
        )
        note = payload.get("note") or job.description or job.name

        extras = {
            "cron_job": {
                "id": job.job_id,
                "name": job.name,
                "type": job.job_type,
                "run_once": job.run_once,
                "description": job.description,
                "note": note,
                "run_started_at": start_time.isoformat(),
                "run_at": (
                    job.payload.get("run_at") if isinstance(job.payload, dict) else None
                ),
                "session": delivery_umo,
            },
            "cron_payload": payload,
        }

        from astrbot.core.agent_wakeup import wake_main_agent

        cfg = self.ctx.get_config(umo=umo)
        principal = job_principal(job)
        admin = payload.get("allow_admin_role") is not False and (
            (principal.type == PrincipalType.SYSTEM and payload.get("origin") == "api")
            or (
                principal.type == PrincipalType.USER
                and principal.id in (cfg.get("admins_id") or [])
            )
        )
        await wake_main_agent(
            self.ctx,
            umo=umo,
            source="cron",
            source_id=job.job_id,
            user_prompt=PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT.format(
                cron_job=json.dumps(extras["cron_job"], ensure_ascii=False)
            ),
            role="admin" if admin else "member",
            principal=principal,
            targetless=not delivery_umo,
        )


__all__ = ["CronJobManager"]
