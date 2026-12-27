from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.triggers.date import DateTrigger

from astrbot.core.db.po import CronJob
from astrbot.dashboard.services.cron_service import CronService


@pytest.mark.parametrize(
    (
        "include_timezone",
        "payload_timezone",
        "config_timezone",
        "session",
        "expected_timezone",
        "should_read_config",
    ),
    [
        (
            True,
            "America/New_York",
            "Asia/Shanghai",
            "test:private:session",
            "America/New_York",
            False,
        ),
        (
            True,
            "",
            "Asia/Shanghai",
            "test:private:session",
            "Asia/Shanghai",
            True,
        ),
        (
            False,
            None,
            "Asia/Shanghai",
            "test:private:session",
            "Asia/Shanghai",
            True,
        ),
        (False, None, "UTC", "", "UTC", True),
        (False, None, "", "", None, True),
    ],
)
@pytest.mark.asyncio
async def test_create_job_resolves_default_timezone(
    include_timezone: bool,
    payload_timezone: str | None,
    config_timezone: str,
    session: str,
    expected_timezone: str | None,
    should_read_config: bool,
) -> None:
    """Verify that new cron jobs inherit the configured timezone by default.

    Args:
        include_timezone: Whether the request includes the timezone field.
        payload_timezone: Timezone value supplied by the request.
        config_timezone: Timezone returned by the applicable AstrBot config.
        session: Target session supplied by the request.
        expected_timezone: Timezone expected by the cron manager.
        should_read_config: Whether configuration lookup should occur.
    """
    job = SimpleNamespace(
        job_id="job-1",
        name="test-job",
        payload={"note": "test"},
        run_once=False,
    )
    cron_manager = SimpleNamespace(
        add_active_job=AsyncMock(return_value=job),
    )
    config_manager = SimpleNamespace(
        get_conf=MagicMock(return_value={"timezone": config_timezone}),
    )
    service = CronService(
        SimpleNamespace(
            cron_manager=cron_manager,
            astrbot_config_mgr=config_manager,
        )
    )
    payload = {
        "name": "test-job",
        "note": "test",
        "cron_expression": "0 9 * * *",
        "session": session,
    }
    if include_timezone:
        payload["timezone"] = payload_timezone

    await service.create_job(payload)

    call_kwargs = cron_manager.add_active_job.await_args.kwargs
    assert call_kwargs["timezone"] == expected_timezone
    if should_read_config:
        config_manager.get_conf.assert_called_once_with(session or None)
    else:
        config_manager.get_conf.assert_not_called()


@pytest.mark.parametrize(
    ("timezone", "run_at", "expected"),
    [
        ("Asia/Shanghai", "2099-01-02T09:00:00", "2099-01-02T09:00:00+08:00"),
        ("Asia/Shanghai", "2099-01-02T01:00:00+00:00", "2099-01-02T01:00:00+00:00"),
        # JavaScript cannot parse Kolkata's historical +05:21:10 offset.
        ("Asia/Kolkata", "1900-01-02T09:00:00", "1900-01-02T03:38:50+00:00"),
        # A timestamp round trip for distant dates can fail on Windows.
        ("America/New_York", "4000-01-02T09:00:00", "4000-01-02T09:00:00-05:00"),
    ],
)
def test_one_shot_run_at_includes_the_job_offset(
    timezone: str, run_at: str, expected: str
) -> None:
    """The browser must see the same instant as the scheduler."""
    job = CronJob(
        name="Reminder",
        job_type="active_agent",
        run_once=True,
        timezone=timezone,
        payload={"run_at": run_at},
    )

    assert CronService.serialize_job(job)["run_at"] == expected
    assert job.payload["run_at"] == run_at


def test_one_shot_non_text_timezone_uses_system_fallback() -> None:
    run_at = "2099-01-02T09:00:00"
    job = SimpleNamespace(
        run_once=True, timezone=b"\xff", payload={"run_at": run_at}
    )

    data = CronService.serialize_job(job)

    expected = DateTrigger(run_date=datetime.fromisoformat(run_at)).run_date
    assert datetime.fromisoformat(data["run_at"]) == expected
    assert data["timezone"] is None
    assert job.timezone == b"\xff"
