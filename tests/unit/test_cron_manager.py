"""Tests for CronJobManager."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from astrbot.core.cron.manager import (
    CronJobManager,
    CronJobSchedulingError,
    _normalize_crontab_day_of_week,
)
from astrbot.core.db.po import CronJob
from astrbot.core.platform.platform_metadata import PlatformMetadata


@pytest.fixture
def mock_db():
    """Create a mock database."""
    db = MagicMock()
    db.create_cron_job = AsyncMock()
    db.get_cron_job = AsyncMock()
    db.update_cron_job = AsyncMock()
    db.delete_cron_job = AsyncMock()
    db.list_cron_jobs = AsyncMock(return_value=[])
    return db


@pytest.fixture
def mock_context():
    """Create a mock Context."""
    ctx = MagicMock()
    ctx.get_platform_inst.return_value = SimpleNamespace(
        meta=lambda: PlatformMetadata(
            id="test", name="test_platform", description="Test"
        )
    )
    ctx.get_config = MagicMock(return_value={"admins_id": []})
    ctx.conversation_manager = MagicMock()
    return ctx


@pytest.fixture
def cron_manager(mock_db):
    """Create a CronJobManager instance."""
    return CronJobManager(mock_db)


@pytest.fixture
def sample_cron_job():
    """Create a sample CronJob."""
    return CronJob(
        job_id="test-job-id",
        name="Test Job",
        job_type="basic",
        cron_expression="0 9 * * *",
        timezone="UTC",
        payload={"key": "value"},
        description="A test job",
        enabled=True,
        persistent=True,
        run_once=False,
        status="pending",
    )


class TestCronJobManagerInit:
    """Tests for CronJobManager initialization."""

    def test_init(self, mock_db):
        """Test CronJobManager initialization."""
        manager = CronJobManager(mock_db)

        assert manager.db == mock_db
        assert manager._basic_handlers == {}
        assert manager._started is False
        assert manager._db_synced is False
        assert manager._deleting_jobs == {}


class TestCronJobManagerStart:
    """Tests for CronJobManager.start method."""

    @pytest.mark.asyncio
    async def test_start(self, cron_manager, mock_db, mock_context):
        """Test starting the cron manager."""
        mock_db.list_cron_jobs.return_value = []

        await cron_manager.start(mock_context)

        assert cron_manager._started is True
        assert cron_manager.ctx == mock_context

    @pytest.mark.asyncio
    async def test_start_idempotent(self, cron_manager, mock_db, mock_context):
        """Test that start is idempotent."""
        mock_db.list_cron_jobs.return_value = []

        await cron_manager.start(mock_context)
        await cron_manager.start(mock_context)

        # Should only sync once
        assert mock_db.list_cron_jobs.call_count == 1

    @pytest.mark.asyncio
    async def test_start_resyncs_after_shutdown(
        self, cron_manager, mock_db, mock_context
    ):
        """Test that restarting the manager resyncs the database."""
        mock_db.list_cron_jobs.return_value = []

        await cron_manager.start(mock_context)
        await cron_manager.shutdown()

        assert cron_manager._started is False
        assert cron_manager._db_synced is False

        await cron_manager.start(mock_context)

        assert mock_db.list_cron_jobs.call_count == 2
        assert cron_manager._started is True
        assert cron_manager._db_synced is True

        await cron_manager.shutdown()

    @pytest.mark.asyncio
    async def test_start_syncs_after_scheduler_started_early(
        self, cron_manager, mock_db, mock_context, sample_cron_job
    ):
        """Test that early scheduler startup does not skip database sync."""
        mock_db.create_cron_job.return_value = sample_cron_job
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        await cron_manager.add_basic_job(
            name="Early Job",
            cron_expression="0 9 * * *",
            handler=MagicMock(),
            enabled=True,
            persistent=False,
        )

        await cron_manager.start(mock_context)

        assert cron_manager._started is True
        assert cron_manager._db_synced is True
        assert cron_manager.scheduler.get_job(sample_cron_job.job_id) is not None
        assert mock_db.list_cron_jobs.call_count == 1

        await cron_manager.shutdown()


class TestCronJobManagerShutdown:
    """Tests for CronJobManager.shutdown method."""

    @pytest.mark.asyncio
    async def test_shutdown(self, cron_manager, mock_db, mock_context):
        """Test shutting down the cron manager."""
        mock_db.list_cron_jobs.return_value = []
        await cron_manager.start(mock_context)

        await cron_manager.shutdown()

        assert cron_manager._started is False

    @pytest.mark.asyncio
    async def test_shutdown_when_not_started(self, cron_manager):
        """Test shutdown when not started."""
        # Should not raise
        await cron_manager.shutdown()


class TestAddBasicJob:
    """Tests for add_basic_job method."""

    @pytest.mark.asyncio
    async def test_add_basic_job(self, cron_manager, mock_db, sample_cron_job):
        """Test adding a basic cron job."""
        mock_db.create_cron_job.return_value = sample_cron_job

        handler = MagicMock()

        result = await cron_manager.add_basic_job(
            name="Test Job",
            cron_expression="0 9 * * *",
            handler=handler,
            description="A test job",
            enabled=True,
        )

        assert result == sample_cron_job
        assert sample_cron_job.job_id in cron_manager._basic_handlers
        mock_db.create_cron_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_add_basic_job_disabled(self, cron_manager, mock_db, sample_cron_job):
        """Test adding a disabled basic cron job."""
        sample_cron_job.enabled = False
        mock_db.create_cron_job.return_value = sample_cron_job

        handler = MagicMock()

        result = await cron_manager.add_basic_job(
            name="Test Job",
            cron_expression="0 9 * * *",
            handler=handler,
            enabled=False,
        )

        assert result == sample_cron_job
        assert sample_cron_job.job_id in cron_manager._basic_handlers

    @pytest.mark.asyncio
    async def test_add_basic_job_with_timezone(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """Test adding a basic job with timezone."""
        mock_db.create_cron_job.return_value = sample_cron_job

        handler = MagicMock()

        await cron_manager.add_basic_job(
            name="Test Job",
            cron_expression="0 9 * * *",
            handler=handler,
            timezone="Asia/Shanghai",
        )

        mock_db.create_cron_job.assert_called_once()
        call_kwargs = mock_db.create_cron_job.call_args.kwargs
        assert call_kwargs["timezone"] == "Asia/Shanghai"


class TestAddActiveJob:
    """Tests for add_active_job method."""

    @pytest.mark.asyncio
    async def test_add_active_job(self, cron_manager, mock_db, sample_cron_job):
        """Test adding an active agent cron job."""
        sample_cron_job.job_type = "active_agent"
        mock_db.create_cron_job.return_value = sample_cron_job

        result = await cron_manager.add_active_job(
            name="Test Active Job",
            cron_expression="0 9 * * *",
            payload={"session": "test:group:123"},
        )

        assert result == sample_cron_job
        mock_db.create_cron_job.assert_called_once()

    @pytest.mark.asyncio
    async def test_add_active_job_run_once(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """Test adding a run-once active job with an invalid returned job."""
        sample_cron_job.job_type = "active_agent"
        sample_cron_job.run_once = True
        mock_db.create_cron_job.return_value = sample_cron_job

        run_at = datetime.now(UTC) + timedelta(days=30)

        with pytest.raises(CronJobSchedulingError, match="Invalid isoformat string"):
            await cron_manager.add_active_job(
                name="Test Run Once Job",
                cron_expression=None,
                payload={"session": "test:group:123"},
                run_once=True,
                run_at=run_at,
            )

        call_kwargs = mock_db.create_cron_job.call_args.kwargs
        assert call_kwargs["run_once"] is True
        assert call_kwargs["payload"]["run_at"] == run_at.isoformat()


class TestUpdateJob:
    """Tests for update_job method."""

    @pytest.mark.asyncio
    async def test_update_job(self, cron_manager, mock_db, sample_cron_job):
        """Test updating a cron job."""
        updated_job = CronJob(
            job_id="test-job-id",
            name="Updated Job",
            job_type="basic",
            cron_expression="0 10 * * *",
            enabled=False,  # Disabled to avoid scheduling
        )
        mock_db.update_cron_job.return_value = updated_job
        mock_db.get_cron_job.return_value = sample_cron_job

        result = await cron_manager.update_job("test-job-id", name="Updated Job")

        assert result == updated_job
        mock_db.update_cron_job.assert_called()

    @pytest.mark.asyncio
    async def test_update_job_not_found(self, cron_manager, mock_db):
        """Test updating a non-existent job."""
        mock_db.get_cron_job.return_value = None
        mock_db.update_cron_job.return_value = None

        result = await cron_manager.update_job("non-existent", name="Updated")

        assert result is None


class TestDeleteJob:
    """Tests for delete_job method."""

    @pytest.mark.asyncio
    async def test_delete_job(self, cron_manager, mock_db):
        """Test deleting a cron job."""
        cron_manager._basic_handlers["test-job-id"] = MagicMock()

        await cron_manager.delete_job("test-job-id")

        mock_db.delete_cron_job.assert_called_once_with("test-job-id")
        assert "test-job-id" not in cron_manager._basic_handlers

    @pytest.mark.asyncio
    async def test_delete_job_cancels_run_blocked_in_row_lookup(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """A run that fetched the row must not escape deletion before registering."""
        lookup_started = asyncio.Event()
        allow_lookup = asyncio.Event()

        async def delayed_get(job_id):
            lookup_started.set()
            await allow_lookup.wait()
            return sample_cron_job

        mock_db.get_cron_job.side_effect = delayed_get
        handler = MagicMock()
        cron_manager._basic_handlers[sample_cron_job.job_id] = handler

        run_task = asyncio.create_task(cron_manager._run_job(sample_cron_job.job_id))
        await asyncio.wait_for(lookup_started.wait(), 2)
        await asyncio.wait_for(cron_manager.delete_job(sample_cron_job.job_id), 2)

        assert run_task.cancelled()
        allow_lookup.set()
        handler.assert_not_called()
        mock_db.delete_cron_job.assert_awaited_once_with(sample_cron_job.job_id)
        assert cron_manager._running_tasks == {}
        assert cron_manager._deleting_jobs == {}

    @pytest.mark.asyncio
    async def test_delete_job_blocks_run_starting_after_deletion_begins(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """A run must not start once the job deletion marker is set."""
        delete_started = asyncio.Event()
        allow_delete = asyncio.Event()

        async def delayed_delete(job_id):
            delete_started.set()
            await allow_delete.wait()

        mock_db.delete_cron_job.side_effect = delayed_delete
        mock_db.get_cron_job.return_value = sample_cron_job
        handler = MagicMock()
        cron_manager._basic_handlers[sample_cron_job.job_id] = handler

        delete_task = asyncio.create_task(
            cron_manager.delete_job(sample_cron_job.job_id)
        )
        await asyncio.wait_for(delete_started.wait(), 2)

        await asyncio.wait_for(cron_manager._run_job(sample_cron_job.job_id), 2)

        allow_delete.set()
        await asyncio.wait_for(delete_task, 2)

        handler.assert_not_called()
        mock_db.get_cron_job.assert_not_awaited()
        assert cron_manager._deleting_jobs == {}

    @pytest.mark.asyncio
    async def test_concurrent_deletes_keep_marker_until_last_finishes(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """One deletion finishing must not unblock runs while another is pending."""
        first_delete_started = asyncio.Event()
        second_delete_started = asyncio.Event()
        allow_first_delete = asyncio.Event()
        allow_second_delete = asyncio.Event()
        delete_calls = 0

        async def delayed_delete(job_id):
            nonlocal delete_calls
            delete_calls += 1
            if delete_calls == 1:
                first_delete_started.set()
                await allow_first_delete.wait()
            else:
                second_delete_started.set()
                await allow_second_delete.wait()

        mock_db.delete_cron_job.side_effect = delayed_delete
        mock_db.get_cron_job.return_value = sample_cron_job
        handler = MagicMock()
        cron_manager._basic_handlers[sample_cron_job.job_id] = handler

        first_delete = asyncio.create_task(
            cron_manager.delete_job(sample_cron_job.job_id)
        )
        second_delete = asyncio.create_task(
            cron_manager.delete_job(sample_cron_job.job_id)
        )
        await asyncio.wait_for(first_delete_started.wait(), 2)
        await asyncio.wait_for(second_delete_started.wait(), 2)

        allow_first_delete.set()
        await asyncio.wait_for(first_delete, 2)
        assert cron_manager._deleting_jobs == {sample_cron_job.job_id: 1}

        await asyncio.wait_for(cron_manager._run_job(sample_cron_job.job_id), 2)

        allow_second_delete.set()
        await asyncio.wait_for(second_delete, 2)

        handler.assert_not_called()
        mock_db.get_cron_job.assert_not_awaited()
        assert cron_manager._deleting_jobs == {}


class TestListJobs:
    """Tests for list_jobs method."""

    @pytest.mark.asyncio
    async def test_list_all_jobs(self, cron_manager, mock_db, sample_cron_job):
        """Test listing all jobs."""
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        result = await cron_manager.list_jobs()

        assert len(result) == 1
        mock_db.list_cron_jobs.assert_called_once_with(None)

    @pytest.mark.asyncio
    async def test_list_jobs_by_type(self, cron_manager, mock_db, sample_cron_job):
        """Test listing jobs by type."""
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        result = await cron_manager.list_jobs(job_type="basic")

        assert len(result) == 1
        mock_db.list_cron_jobs.assert_called_once_with("basic")


class TestSyncFromDb:
    """Tests for sync_from_db method."""

    @pytest.mark.asyncio
    async def test_sync_from_db_empty(self, cron_manager, mock_db):
        """Test syncing from empty database."""
        mock_db.list_cron_jobs.return_value = []

        await cron_manager.sync_from_db()

        mock_db.list_cron_jobs.assert_called_once()

    @pytest.mark.asyncio
    async def test_sync_from_db_skips_disabled(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """Test that sync skips disabled jobs."""
        sample_cron_job.enabled = False
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        with patch.object(cron_manager, "_schedule_job") as mock_schedule:
            await cron_manager.sync_from_db()

        mock_db.list_cron_jobs.assert_called_once()
        mock_schedule.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_from_db_skips_non_persistent(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """Test that sync skips non-persistent jobs."""
        sample_cron_job.persistent = False
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        with patch.object(cron_manager, "_schedule_job") as mock_schedule:
            await cron_manager.sync_from_db()

        mock_db.list_cron_jobs.assert_called_once()
        mock_schedule.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_from_db_basic_without_handler(
        self, cron_manager, mock_db, sample_cron_job
    ):
        """Test that sync warns for basic jobs without handlers."""
        mock_db.list_cron_jobs.return_value = [sample_cron_job]

        with patch("astrbot.core.cron.manager.logger") as mock_logger:
            await cron_manager.sync_from_db()

        mock_logger.warning.assert_called()


class TestRemoveScheduled:
    """Tests for _remove_scheduled method."""

    @pytest.mark.asyncio
    async def test_remove_scheduled_existing(self, cron_manager, mock_context):
        """Test removing a scheduled job."""
        # Start the scheduler first
        job = CronJob(
            job_id="test-job-id",
            name="Test",
            job_type="active_agent",
            cron_expression="0 9 * * *",
            enabled=True,
            persistent=True,
        )
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[job])
        await cron_manager.start(mock_context)

        # Then remove it
        cron_manager._remove_scheduled("test-job-id")

        # Should not raise

    def test_remove_scheduled_nonexistent(self, cron_manager):
        """Test removing a non-existent job."""
        # Should not raise
        cron_manager._remove_scheduled("non-existent")


class TestScheduleJob:
    """Tests for _schedule_job method."""

    def test_normalize_crontab_day_of_week(self):
        """Test standard crontab weekday numbers are normalized."""
        assert _normalize_crontab_day_of_week("0") == "sun"
        assert _normalize_crontab_day_of_week("7") == "sun"
        assert _normalize_crontab_day_of_week("1-5") == "mon,tue,wed,thu,fri"
        assert _normalize_crontab_day_of_week("*/2") == "sun,tue,thu,sat"
        assert _normalize_crontab_day_of_week("0-6") == "*"
        assert _normalize_crontab_day_of_week("mon-fri") == "mon-fri"

    @pytest.mark.asyncio
    async def test_schedule_job_basic(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Test scheduling a basic job."""
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()
        await cron_manager.start(mock_context)
        cron_manager._schedule_job(sample_cron_job)

        # Verify job was added to scheduler
        assert cron_manager.scheduler.get_job("test-job-id") is not None

    @pytest.mark.asyncio
    async def test_schedule_job_uses_standard_crontab_weekday_numbers(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Test Sunday=0 crontab jobs are scheduled for Sunday."""
        sample_cron_job.cron_expression = "0 9 * * 0"
        sample_cron_job.timezone = "Asia/Shanghai"
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()

        await cron_manager.start(mock_context)
        cron_manager._schedule_job(sample_cron_job)

        aps_job = cron_manager.scheduler.get_job("test-job-id")
        assert aps_job is not None
        next_fire_time = aps_job.trigger.get_next_fire_time(
            None,
            datetime(2026, 6, 22, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        assert next_fire_time == datetime(
            2026, 6, 28, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")
        )

    @pytest.mark.asyncio
    async def test_schedule_job_with_timezone(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Test scheduling a job with timezone."""
        sample_cron_job.timezone = "America/New_York"
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()
        await cron_manager.start(mock_context)
        cron_manager._schedule_job(sample_cron_job)

        assert cron_manager.scheduler.get_job("test-job-id") is not None

    @pytest.mark.asyncio
    async def test_schedule_job_invalid_timezone(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Test scheduling a job with invalid timezone."""
        sample_cron_job.timezone = "Invalid/Timezone"
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()

        with patch("astrbot.core.cron.manager.logger") as mock_logger:
            await cron_manager.start(mock_context)
            cron_manager._schedule_job(sample_cron_job)

        # Should still schedule with system timezone
        assert cron_manager.scheduler.get_job("test-job-id") is not None
        mock_logger.warning.assert_called()

    @pytest.mark.asyncio
    async def test_schedule_job_run_once(self, cron_manager, mock_context):
        """Test scheduling a run-once job."""
        future_date = datetime.now(UTC) + timedelta(days=30)
        job = CronJob(
            job_id="run-once-job",
            name="Run Once",
            job_type="active_agent",
            cron_expression=None,
            enabled=True,
            run_once=True,
            payload={"run_at": future_date.isoformat()},
        )
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()
        await cron_manager.start(mock_context)
        cron_manager._schedule_job(job)

        assert cron_manager.scheduler.get_job("run-once-job") is not None


class TestRunJob:
    """Tests for _run_job method."""

    @pytest.mark.asyncio
    async def test_run_job_disabled(self, cron_manager, mock_db, sample_cron_job):
        """Test running a disabled job."""
        sample_cron_job.enabled = False
        mock_db.get_cron_job.return_value = sample_cron_job

        await cron_manager._run_job("test-job-id")

        # Should not update status
        mock_db.update_cron_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_job_not_found(self, cron_manager, mock_db):
        """Test running a non-existent job."""
        mock_db.get_cron_job.return_value = None

        await cron_manager._run_job("non-existent")

        # Should not update status
        mock_db.update_cron_job.assert_not_called()


class TestRunActiveAgentJob:
    """Tests for active agent cron job execution."""

    @pytest.mark.asyncio
    async def test_dispatches_each_unique_target_with_its_own_role(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Queue one wakeup per target and resolve permissions per conversation."""
        first = "test:GroupMessage:first"
        second = "test:GroupMessage:second"
        queue = asyncio.Queue()
        mock_context.get_event_queue.return_value = queue
        mock_context.get_config.side_effect = lambda *, umo: {
            "admins_id": ["alice"] if umo == first else [],
        }
        cron_manager.ctx = mock_context
        sample_cron_job.payload = {
            "sessions": [first, f" {first} ", second],
            "session": "test:GroupMessage:legacy",
            "sender_id": "alice",
        }

        await cron_manager._run_active_agent_job(sample_cron_job, datetime.now(UTC))

        assert queue.qsize() == 2
        for target, role in [(first, "admin"), (second, "member")]:
            event = queue.get_nowait()
            assert event.unified_msg_origin == target
            assert event.source_id == sample_cron_job.job_id
            assert event.role == role
            assert f'"session": "{target}"' in event.message_str

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sessions", "error", "status"),
        [
            (["invalid", "test:GroupMessage:valid"], "invalid", "dispatched"),
            (
                ["invalid", "missing:GroupMessage:valid"],
                "failed to dispatch to all 2 delivery sessions",
                "failed",
            ),
        ],
    )
    async def test_dispatch_status_with_invalid_targets(
        self,
        cron_manager,
        sample_cron_job,
        mock_context,
        mock_db,
        sessions,
        error,
        status,
    ):
        """An invalid target cannot prevent dispatch to other conversations."""
        queue = asyncio.Queue()
        mock_context.get_event_queue.return_value = queue
        platform = mock_context.get_platform_inst.return_value
        mock_context.get_platform_inst.side_effect = lambda platform_id: (
            platform if platform_id == "test" else None
        )
        cron_manager.ctx = mock_context
        sample_cron_job.job_type = "active_agent"
        sample_cron_job.payload = {"sessions": sessions}
        mock_db.get_cron_job.return_value = sample_cron_job

        await cron_manager._run_job(sample_cron_job.job_id)

        update = mock_db.update_cron_job.await_args.kwargs
        assert update["status"] == status
        assert error in update["last_error"]
        if status == "failed":
            assert queue.empty()
        else:
            assert "not enough values to unpack" in update["last_error"]
            assert queue.qsize() == 1
            assert queue.get_nowait().unified_msg_origin == sessions[-1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("allow_admin_role", [None, False, True])
    @pytest.mark.parametrize("still_admin", [False, True])
    async def test_job_respects_saved_permission_ceiling(
        self,
        cron_manager,
        sample_cron_job,
        mock_context,
        monkeypatch,
        allow_admin_role,
        still_admin,
    ):
        """Saved restrictions cap the role resolved from current administrator IDs."""
        wake = AsyncMock()
        monkeypatch.setattr("astrbot.core.agent_wakeup.wake_main_agent", wake)
        cron_manager.ctx = mock_context
        mock_context.get_config.return_value = {
            "admins_id": ["alice"] if still_admin else [],
        }
        sample_cron_job.payload = {
            "session": "target:GroupMessage:group-id",
            "sender_id": "alice",
            "origin": "tool",
        }
        if allow_admin_role is not None:
            sample_cron_job.payload["allow_admin_role"] = allow_admin_role
        await cron_manager._run_active_agent_job(
            sample_cron_job, datetime(2026, 11, 1, tzinfo=UTC)
        )
        expected = (
            "admin" if still_admin and allow_admin_role is not False else "member"
        )
        assert wake.await_args.kwargs["role"] == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize("session", [None, "", "   "])
    async def test_job_without_target_uses_isolated_cron_session(
        self, cron_manager, sample_cron_job, mock_context, monkeypatch, session
    ):
        """Run targetless jobs in their own session without a delivery destination.

        Args:
            cron_manager: Scheduler under test.
            sample_cron_job: Job whose payload lacks a usable target.
            mock_context: Agent services used to resolve the default profile.
            monkeypatch: Pytest patch manager.
            session: Missing or blank target session value.
        """
        wake = AsyncMock()
        monkeypatch.setattr("astrbot.core.agent_wakeup.wake_main_agent", wake)
        cron_manager.ctx = mock_context
        sample_cron_job.payload = {"session": session, "origin": "api"}
        await cron_manager._run_active_agent_job(
            sample_cron_job, datetime(2026, 11, 1, tzinfo=UTC)
        )

        wake.assert_awaited_once()
        kwargs = wake.await_args.kwargs
        assert kwargs["umo"] == "cron:OtherMessage:test-job-id"
        assert kwargs["source"] == "cron"
        assert kwargs["source_id"] == sample_cron_job.job_id
        assert kwargs["role"] == "admin"
        assert kwargs["targetless"] is True
        assert '"session": ""' in kwargs["user_prompt"]
        mock_context.get_config.assert_called_once_with(
            umo="cron:OtherMessage:test-job-id"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("origin", ["tool", "api"])
    async def test_job_supplies_its_wakeup_source(
        self, cron_manager, sample_cron_job, mock_context, mock_db, monkeypatch, origin
    ):
        """Keep job provenance separate from its delivery target and permissions.

        Args:
            cron_manager: Scheduler under test.
            sample_cron_job: Job carrying the target conversation.
            mock_context: Services resolving the caller's permissions.
            monkeypatch: Pytest patch manager.
            origin: Whether the task was created by an ordinary caller or the API.
        """
        wake = AsyncMock()
        monkeypatch.setattr("astrbot.core.agent_wakeup.wake_main_agent", wake)
        cron_manager.ctx = mock_context
        sample_cron_job.payload = {
            "session": "target:GroupMessage:group-id",
            "note": "Continue the scheduled task.",
            "origin": origin,
        }
        sample_cron_job.job_type = "active_agent"
        mock_db.get_cron_job.return_value = sample_cron_job
        await cron_manager._run_job(sample_cron_job.job_id)
        assert mock_db.update_cron_job.await_args.kwargs["status"] == "dispatched"
        kwargs = wake.await_args.kwargs
        assert kwargs["umo"] == "target:GroupMessage:group-id"
        assert kwargs["source"] == "cron"
        assert kwargs["source_id"] == sample_cron_job.job_id
        assert kwargs["role"] == ("admin" if origin == "api" else "member")
        assert "Continue the scheduled task." in kwargs["user_prompt"]
        assert kwargs["user_prompt"].startswith("<system_reminder>\n")
        assert kwargs["user_prompt"].endswith("\n</system_reminder>")

    """Tests for _run_basic_job method."""

    @pytest.mark.asyncio
    async def test_run_basic_job_sync_handler(self, cron_manager, sample_cron_job):
        """Test running a basic job with sync handler."""
        handler = MagicMock(return_value=None)
        cron_manager._basic_handlers["test-job-id"] = handler
        sample_cron_job.payload = {"arg1": "value1"}
        await cron_manager._run_basic_job(sample_cron_job)
        handler.assert_called_once_with(arg1="value1")

    @pytest.mark.asyncio
    async def test_run_basic_job_async_handler(self, cron_manager, sample_cron_job):
        """Test running a basic job with async handler."""
        async_handler = AsyncMock()
        cron_manager._basic_handlers["test-job-id"] = async_handler
        sample_cron_job.payload = {}
        await cron_manager._run_basic_job(sample_cron_job)
        async_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_run_basic_job_no_handler(self, cron_manager, sample_cron_job):
        """Test running a basic job without handler."""
        sample_cron_job.job_id = "no-handler-job"
        with pytest.raises(RuntimeError, match="handler not found"):
            await cron_manager._run_basic_job(sample_cron_job)


class TestGetNextRunTime:
    """Tests for _get_next_run_time method."""

    @pytest.mark.asyncio
    async def test_get_next_run_time_existing_job(
        self, cron_manager, sample_cron_job, mock_context
    ):
        """Test getting next run time for existing job."""
        mock_db = cron_manager.db
        mock_db.list_cron_jobs = AsyncMock(return_value=[])
        mock_db.update_cron_job = AsyncMock()
        await cron_manager.start(mock_context)
        cron_manager._schedule_job(sample_cron_job)

        next_run = cron_manager._get_next_run_time("test-job-id")

        assert next_run is not None

    def test_get_next_run_time_nonexistent(self, cron_manager):
        """Test getting next run time for non-existent job."""
        next_run = cron_manager._get_next_run_time("non-existent")

        assert next_run is None
