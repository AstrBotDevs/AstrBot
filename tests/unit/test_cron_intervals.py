"""Regression tests for fixed-interval scheduling, concurrency, and migration."""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from pydantic import ValidationError

from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
from astrbot.core.cron.manager import CronJobManager, CronJobSchedulingError
from astrbot.core.db.po import CronJob
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.dashboard.api.cron import _create_job, _payload_dict, _update_job
from astrbot.dashboard.schemas import CronJobRequest
from astrbot.dashboard.services.cron_service import CronService, CronServiceError


@pytest_asyncio.fixture
async def interval_store(tmp_path):
    db = SQLiteDatabase(str(tmp_path / "cron.db"))
    await db.initialize()
    mgr = CronJobManager(db)
    await mgr.start(SimpleNamespace())
    mgr.scheduler.pause()
    svc = CronService(
        SimpleNamespace(
            cron_manager=mgr,
            astrbot_config_mgr=SimpleNamespace(get_conf=lambda _: {"timezone": "UTC"}),
        )
    )
    try:
        yield db, mgr, svc
    finally:
        await asyncio.sleep(0)
        await mgr.shutdown()
        await db.engine.dispose()


def test_interval_fire_times_dst_and_restart_phase():
    mgr, anchor = CronJobManager(MagicMock()), datetime(2026, 3, 7, 14, tzinfo=UTC)
    for sec in (40 * 60, 60 * 60, 24 * 3600):
        job = CronJob(
            name="R",
            job_type="active_agent",
            timezone="America/New_York",
            interval_seconds=sec,
            interval_anchor_at=anchor,
        )
        trig = mgr._build_trigger(job)
        first = trig.get_next_fire_time(None, anchor)
        assert isinstance(trig, IntervalTrigger) and first == anchor + timedelta(
            seconds=sec
        )
        assert (trig.get_next_fire_time(first, first) - first).total_seconds() == sec
        after = anchor + timedelta(seconds=sec * 10 + 1)
        assert mgr._build_trigger(job).get_next_fire_time(
            None, after
        ) == anchor + timedelta(seconds=sec * 11)
        if sec == 86400:
            ny = ZoneInfo("America/New_York")
            assert first.astimezone(ny).hour != anchor.astimezone(ny).hour


@pytest.mark.asyncio
async def test_interval_lifecycle_validation_and_transitions(interval_store):
    db, mgr, svc = interval_store
    for bad in (0, -60, True, 60.0, 61, 2**31):
        with pytest.raises(ValidationError):
            CronJobRequest(interval_seconds=bad)
        with pytest.raises(CronServiceError):
            await svc.create_job({"interval_seconds": bad, "enabled": False})
    with pytest.raises(CronServiceError):
        await svc.create_job(
            {"interval_seconds": 2400, "cron_expression": "*/40 * * * *"}
        )
    assert await db.list_cron_jobs() == []

    created = await svc.create_job({"name": "R", "interval_seconds": 2400})
    jid, anchor = (
        created["job_id"],
        datetime.fromisoformat(created["interval_anchor_at"]),
    )
    assert mgr.get_next_run_time(jid) == anchor + timedelta(seconds=2400)

    for patch in (
        {"name": "N"},
        {"enabled": False},
        {"enabled": True},
        {"interval_seconds": 2400},
    ):
        assert (await svc.update_job(jid, patch))["interval_anchor_at"] == created[
            "interval_anchor_at"
        ]

    await mgr.shutdown()
    await mgr.start(SimpleNamespace())
    mgr.scheduler.pause()
    assert mgr.get_next_run_time(jid) == anchor + timedelta(seconds=2400)

    changed = await svc.update_job(jid, {"interval_seconds": 3600})
    new_anchor = datetime.fromisoformat(changed["interval_anchor_at"])
    assert new_anchor > anchor and mgr.get_next_run_time(jid) == new_anchor + timedelta(
        hours=1
    )

    with pytest.raises(CronServiceError):
        await svc.update_job(jid, {"interval_seconds": 61, "name": "Bad"})
    assert (await db.get_cron_job(jid)).interval_seconds == 3600

    assert _payload_dict(CronJobRequest(name="Only")) == {"name": "Only"}
    clear = _payload_dict(
        CronJobRequest(interval_seconds=None, cron_expression="0 9 * * *")
    )
    assert (await svc.update_job(jid, clear))["interval_anchor_at"] is None
    assert isinstance(mgr.scheduler.get_job(jid).trigger, CronTrigger)

    basic = await mgr.add_basic_job(
        name="B", cron_expression="0 * * * *", handler=lambda: None, enabled=False
    )
    with pytest.raises(CronServiceError):
        await svc.update_job(basic.job_id, {"interval_seconds": 600})


@pytest.mark.asyncio
async def test_recurring_cron_drops_run_at_and_switches_to_interval(interval_store):
    db, mgr, svc = interval_store
    created = (
        await _create_job(
            CronJobRequest(
                name="Recurring",
                note="Recurring job",
                cron_expression="0 9 * * *",
                run_at="2027-01-01T09:00:00+00:00",
                run_once=False,
            ),
            svc,
        )
    )["data"]
    assert created["run_at"] is None
    stored = await db.get_cron_job(created["job_id"])
    assert stored.run_once is False
    assert "run_at" not in stored.payload
    assert isinstance(mgr.scheduler.get_job(created["job_id"]).trigger, CronTrigger)

    legacy = await db.create_cron_job(
        name="Legacy recurring",
        job_type="active_agent",
        cron_expression="0 9 * * *",
        timezone="UTC",
        payload={
            "session": "test:FriendMessage:user",
            "note": "Legacy job",
            "run_at": "2026-12-17T09:00:00+00:00",
            "origin": "api",
        },
        description="Legacy job",
    )
    delta = CronJobRequest(
        run_once=False,
        cron_expression="",
        interval_seconds=3600,
    )
    assert "run_at" not in _payload_dict(delta)
    updated = (await _update_job(legacy.job_id, delta, svc))["data"]
    assert updated["run_at"] is None
    assert updated["run_once"] is False
    assert updated["cron_expression"] is None
    assert updated["interval_seconds"] == 3600
    assert "run_at" not in updated["payload"]
    stored = await db.get_cron_job(legacy.job_id)
    assert stored.interval_seconds == 3600
    assert stored.cron_expression is None
    assert stored.payload["note"] == "Legacy job"
    assert "run_at" not in stored.payload
    assert isinstance(mgr.scheduler.get_job(legacy.job_id).trigger, IntervalTrigger)


@pytest.mark.asyncio
async def test_run_once_keeps_date_trigger_and_still_switches_to_cron(interval_store):
    db, mgr, svc = interval_store
    deadline = "2099-01-01T00:00:00+00:00"
    created = (
        await _create_job(
            CronJobRequest(
                name="One-shot",
                note="One-shot job",
                run_once=True,
                run_at=deadline,
            ),
            svc,
        )
    )["data"]
    job_id = created["job_id"]
    assert created["run_at"] == deadline
    stored = await db.get_cron_job(job_id)
    assert stored.run_once is True
    assert stored.payload["run_at"] == deadline
    trigger = mgr.scheduler.get_job(job_id).trigger
    assert isinstance(trigger, DateTrigger)
    assert trigger.run_date == datetime.fromisoformat(deadline)

    switched = (
        await _update_job(
            job_id,
            CronJobRequest(
                run_once=False,
                cron_expression="0 9 * * *",
                run_at="",
            ),
            svc,
        )
    )["data"]
    assert switched["run_at"] is None
    stored = await db.get_cron_job(job_id)
    assert stored.run_once is False
    assert "run_at" not in stored.payload
    assert isinstance(mgr.scheduler.get_job(job_id).trigger, CronTrigger)


@pytest.mark.asyncio
async def test_explicit_run_at_on_existing_interval_is_rejected(interval_store):
    db, mgr, svc = interval_store
    created = await svc.create_job({"name": "Interval", "interval_seconds": 2400})
    job_id = created["job_id"]
    original = await db.get_cron_job(job_id)
    scheduled = mgr.scheduler.get_job(job_id)
    next_run = scheduled.next_run_time
    deadline = "2099-01-01T00:00:00+00:00"

    with pytest.raises(CronJobSchedulingError, match="interval cannot be combined"):
        await mgr.update_job(job_id, payload_patch={"run_at": deadline})
    with pytest.raises(CronServiceError, match="interval cannot be combined"):
        await svc.update_job(job_id, {"run_at": deadline})

    stored = await db.get_cron_job(job_id)
    assert stored.interval_seconds == 2400
    assert stored.interval_anchor_at == original.interval_anchor_at
    assert stored.payload == original.payload
    assert mgr.scheduler.get_job(job_id) is scheduled
    assert scheduled.next_run_time == next_run

    updated = await svc.update_job(job_id, {"run_at": "", "interval_seconds": 3600})
    assert updated["interval_seconds"] == 3600
    assert "run_at" not in updated["payload"]
    assert isinstance(mgr.scheduler.get_job(job_id).trigger, IntervalTrigger)


@pytest.mark.asyncio
async def test_concurrent_rename_and_running_oneshot_conversion(
    interval_store, monkeypatch
):
    db, mgr, svc = interval_store
    jid = (await svc.create_job({"name": "R", "interval_seconds": 2400}))["job_id"]
    orig_get, read, resume = db.get_cron_job, asyncio.Event(), asyncio.Event()

    async def pause_first_read(job_id):
        job = await orig_get(job_id)
        if not read.is_set():
            read.set()
            await resume.wait()
        return job

    monkeypatch.setattr(db, "get_cron_job", pause_first_read)
    async with asyncio.timeout(5):
        rename = asyncio.create_task(svc.update_job(jid, {"name": "Renamed"}))
        try:
            await read.wait()
            changed = await svc.update_job(
                jid, {"interval_seconds": 3600, "note": "New"}
            )
            next_run = mgr.get_next_run_time(jid)
        finally:
            resume.set()
            await rename
    monkeypatch.setattr(db, "get_cron_job", orig_get)

    stored = await db.get_cron_job(jid)
    assert (stored.name, stored.interval_seconds, stored.payload["note"]) == (
        "Renamed",
        3600,
        "New",
    )
    assert mgr.get_next_run_time(jid) == next_run
    assert stored.interval_anchor_at.replace(tzinfo=UTC) == datetime.fromisoformat(
        changed["interval_anchor_at"]
    )

    # Running one-shot converted to an interval must not be deleted on completion.
    once_id = (
        await svc.create_job(
            {"name": "O", "run_once": True, "run_at": "2099-01-01T00:00:00+00:00"}
        )
    )["job_id"]
    entered, release = asyncio.Event(), asyncio.Event()

    async def fake_run(job, start_time):
        entered.set()
        await release.wait()

    monkeypatch.setattr(mgr, "_run_active_agent_job", fake_run)
    async with asyncio.timeout(5):
        running = asyncio.create_task(mgr._run_job(once_id))
        try:
            await entered.wait()
            await svc.update_job(
                once_id, {"run_once": False, "run_at": "", "interval_seconds": 1800}
            )
        finally:
            release.set()
            await running

    converted = await db.get_cron_job(once_id)
    assert converted is not None and converted.interval_seconds == 1800
    assert isinstance(mgr.scheduler.get_job(once_id).trigger, IntervalTrigger)


@pytest.mark.asyncio
async def test_future_task_tool_and_legacy_migration(interval_store, tmp_path):
    db, mgr, _ = interval_store
    job = await mgr.add_active_job(
        name="R",
        cron_expression=None,
        payload={"session": "s", "sender_id": "u1", "note": "Hi"},
        interval_seconds=2400,
    )
    anchor = (await db.get_cron_job(job.job_id)).interval_anchor_at
    ctx = SimpleNamespace(
        context=SimpleNamespace(
            context=SimpleNamespace(cron_manager=mgr),
            event=SimpleNamespace(unified_msg_origin="s", get_sender_id=lambda: "u1"),
        )
    )
    tool = FutureTaskTool()
    assert "Updated" in await tool.call(
        ctx, action="edit", job_id=job.job_id, name="N", note="M"
    )
    stored = await db.get_cron_job(job.job_id)
    assert stored.interval_seconds == 2400 and stored.interval_anchor_at == anchor
    assert "Updated" in await tool.call(
        ctx, action="edit", job_id=job.job_id, cron_expression="0 9 * * *"
    )
    stored = await db.get_cron_job(job.job_id)
    assert stored.interval_seconds is None and stored.interval_anchor_at is None
    assert isinstance(mgr.scheduler.get_job(job.job_id).trigger, CronTrigger)

    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE cron_jobs (id INTEGER PRIMARY KEY, job_id VARCHAR(64) NOT NULL UNIQUE, "
            "name VARCHAR(255) NOT NULL, description TEXT, job_type VARCHAR(32) NOT NULL, "
            "cron_expression VARCHAR(255), timezone VARCHAR(64), payload JSON, enabled BOOLEAN, "
            "persistent BOOLEAN, run_once BOOLEAN, status VARCHAR(32), last_run_at DATETIME, "
            "next_run_time DATETIME, last_error TEXT, created_at DATETIME, updated_at DATETIME);"
            "INSERT INTO cron_jobs VALUES (1,'legacy','R',NULL,'active_agent','*/40 * * * *',"
            "'UTC','{}',1,1,0,'scheduled',NULL,NULL,NULL,'2026-10-01 00:00:00','2026-10-01 00:00:00');"
        )
    legacy_db = SQLiteDatabase(str(path))
    try:
        await legacy_db.initialize()
        await legacy_db.initialize()
        legacy = await legacy_db.get_cron_job("legacy")
        assert (
            legacy.cron_expression == "*/40 * * * *" and legacy.interval_seconds is None
        )
        assert isinstance(CronJobManager(legacy_db)._build_trigger(legacy), CronTrigger)
    finally:
        await legacy_db.engine.dispose()
