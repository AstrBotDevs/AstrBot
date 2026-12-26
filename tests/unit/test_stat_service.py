import asyncio
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import astrbot.dashboard.services.stat_service as stat_service
from astrbot.core.astr_agent_runtime.computer import process_sandbox
from astrbot.core.astr_agent_runtime.computer.process_sandbox import (
    SandboxRunResult,
    SandboxTimeoutError,
)
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.utils import metrics
from astrbot.dashboard.services.stat_service import StatService


@pytest.fixture(autouse=True)
def reset_sandbox_probe():
    """Keep cached sandbox capability checks independent across tests."""
    process_sandbox.get_process_sandbox_status.cache_clear()
    yield
    process_sandbox.get_process_sandbox_status.cache_clear()


def _make_service(db) -> StatService:
    """Build a StatService with a real DB and a mocked core lifecycle."""
    core_lifecycle = MagicMock()
    core_lifecycle.star_context.get_all_stars.return_value = []
    core_lifecycle.platform_manager.get_insts.return_value = []
    core_lifecycle.start_time = int(time.time()) - 100
    return StatService(
        db_helper=db, core_lifecycle=core_lifecycle, config={}, demo_mode=False
    )


@pytest.mark.parametrize(
    ("system", "arch", "executable", "backend", "status"),
    [
        ("Linux", "x86_64", "/usr/bin/bwrap", "bubblewrap", "detected"),
        ("Linux", "aarch64", None, "bubblewrap", "missing"),
        ("Darwin", "arm64", "/usr/bin/sandbox-exec", "seatbelt", "detected"),
        ("Darwin", "x86_64", None, "seatbelt", "missing"),
        ("Darwin", "arm64", "/opt/bin/sandbox-exec", "seatbelt", "missing"),
        ("Windows", "AMD64", None, "appcontainer", "detected"),
        ("Windows", "ARM64", None, "appcontainer", "detected"),
        ("Windows", "AMD64", "/usr/bin/bwrap", "appcontainer", "detected"),
        ("FreeBSD", "", None, None, "unsupported"),
    ],
)
def test_runtime_detects_platform_dependencies(
    monkeypatch, tmp_path, system, arch, executable, backend, status
):
    """Only report a detected sandbox after its launch probe succeeds."""
    monkeypatch.setattr(
        stat_service,
        "platform",
        SimpleNamespace(system=lambda: system, machine=lambda: arch),
    )
    monkeypatch.setattr(process_sandbox, "platform", stat_service.platform)
    which = Mock(return_value=executable)
    monkeypatch.setattr(process_sandbox, "shutil", SimpleNamespace(which=which))
    sandbox = Mock()
    sandbox.run.return_value = SandboxRunResult(returncode=0)
    factory = Mock(return_value=sandbox)
    monkeypatch.setattr(process_sandbox, "create_process_sandbox", factory)
    monkeypatch.setattr(process_sandbox, "get_astrbot_temp_path", lambda: str(tmp_path))

    service = _make_service(MagicMock())

    assert service.runtime == {
        "os": system.lower(),
        "arch": arch,
        "sandbox": {"backend": backend, "status": status},
    }
    assert process_sandbox.get_process_sandbox_status() == service.runtime["sandbox"]
    if system == "Linux":
        which.assert_called_once_with("bwrap")
    elif system == "Darwin":
        which.assert_called_once_with("sandbox-exec", path="/usr/bin")
    else:
        which.assert_not_called()
    if status == "detected":
        factory.assert_called_once_with()
        sandbox.run.assert_called_once()
        args, kwargs = sandbox.run.call_args
        assert args[0] == (
            [sys.executable, "-I", "-c", "pass"]
            if system == "Windows"
            else ["/bin/sh", "-c", ":"]
        )
        assert args[1].filesystem_scope == "workspace"
        assert args[1].allow_network is False
        assert not args[1].workspace.exists()
        assert kwargs["timeout"] == 5
    else:
        factory.assert_not_called()


@pytest.mark.parametrize("system", ["Linux", "Darwin", "Windows"])
@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        (
            SandboxRunResult(
                returncode=1,
                stderr=b"bwrap: Creating new namespace failed: Operation not permitted\n",
            ),
            "bwrap: Creating new namespace failed: Operation not permitted",
        ),
        (
            SandboxRunResult(
                returncode=1, stderr=b"bwrap: setting up uid map: Permission denied\n"
            ),
            "bwrap: setting up uid map: Permission denied",
        ),
        (
            SandboxRunResult(
                returncode=1,
                stderr=b"bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\n",
            ),
            "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted",
        ),
        (SandboxRunResult(returncode=2), "Sandbox probe exited with code 2."),
        (PermissionError("Operation not permitted"), "Operation not permitted"),
        (SandboxTimeoutError("Sandbox probe timed out."), "Sandbox probe timed out."),
        (SandboxTimeoutError(), "SandboxTimeoutError"),
        (TimeoutError("Sandbox probe timed out."), "Sandbox probe timed out."),
        (TimeoutError(), "TimeoutError"),
        (RuntimeError("Sandbox launch failed."), "Sandbox launch failed."),
    ],
)
def test_runtime_reports_sandbox_startup_failure(
    monkeypatch, tmp_path, system, outcome, error
):
    """Distinguish installed but unusable sandboxes without preventing startup."""
    monkeypatch.setattr(stat_service.platform, "system", lambda: system)
    monkeypatch.setattr(
        process_sandbox,
        "shutil",
        SimpleNamespace(which=lambda name, **kwargs: f"/usr/bin/{name}"),
    )
    sandbox = Mock()
    if isinstance(outcome, Exception):
        sandbox.run.side_effect = outcome
    else:
        sandbox.run.return_value = outcome
    monkeypatch.setattr(process_sandbox, "create_process_sandbox", lambda: sandbox)
    monkeypatch.setattr(process_sandbox, "get_astrbot_temp_path", lambda: str(tmp_path))

    service = _make_service(MagicMock())

    assert service.runtime["sandbox"] == {
        "backend": {
            "Linux": "bubblewrap",
            "Darwin": "seatbelt",
            "Windows": "appcontainer",
        }[system],
        "status": "unavailable",
        "error": error,
    }
    assert process_sandbox.get_process_sandbox_status() == service.runtime["sandbox"]
    sandbox.run.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_get_stat_aggregates_platform_stats(temp_db):
    """Seeded rows must aggregate into windowed platform sums and a global total."""
    now = datetime.now()
    seed = [
        ("minecraft-bot", "minecraft", 3, now - timedelta(hours=1)),
        ("minecraft-bot", "minecraft", 5, now - timedelta(hours=1, minutes=30)),
        ("qqofficial", "qq_official", 2, now - timedelta(hours=2)),
        ("webchat", "webchat", 7, now - timedelta(minutes=10)),
        # Outside the 24h window: counted in the total but not in window stats.
        ("minecraft-bot", "minecraft", 4, now - timedelta(hours=26)),
    ]
    for platform_id, platform_type, count, ts in seed:
        await temp_db.insert_platform_stats(platform_id, platform_type, count, ts)

    result = await _make_service(temp_db).get_stat(86400)

    # Global total counts every row, including the one outside the window.
    assert result["message_count"] == 21
    # Windowed message totals are reflected in the platform breakdown below;
    # the response keeps upstream's exact field set (no range_* top-level keys).

    # Windowed per-instance sums include the adapter type for icon lookup.
    platform = {
        entry["name"]: (entry["platform_type"], entry["count"])
        for entry in result["platform"]
    }
    assert platform == {
        "minecraft-bot": ("minecraft", 8),
        "qqofficial": ("qq_official", 2),
        "webchat": ("webchat", 7),
    }
    for entry in result["platform"]:
        assert set(entry) == {"name", "platform_type", "count", "timestamp"}

    # Hourly buckets cover [now - offset, now) in ascending order.
    series = result["message_time_series"]
    assert len(series) == 24
    bucket_ends = [bucket_end for bucket_end, _ in series]
    assert bucket_ends == sorted(bucket_ends)
    assert all(count >= 0 for _, count in series)
    # Rows within the current partial hour are not bucketed yet, so the
    # series sum never exceeds the windowed total of 17.
    assert sum(count for _, count in series) <= 17

    assert set(result) == {
        "platform",
        "message_count",
        "platform_count",
        "plugin_count",
        "plugins",
        "message_time_series",
        "running",
        "memory",
        "cpu_percent",
        "thread_count",
        "start_time",
        "daily_usage",
        "system",
    }


@pytest.mark.asyncio
async def test_metric_uploads_require_startup_and_respect_environment(monkeypatch):
    """Keep usage data local before startup and when uploads are disabled."""
    uploads = asyncio.Queue()
    monkeypatch.setattr(metrics.Metric, "_disabled", True)
    monkeypatch.setattr(metrics.Metric, "_add_pending_metrics", uploads.put)
    monkeypatch.delenv("ASTRBOT_DISABLE_METRICS", raising=False)

    await metrics.Metric.upload(et="standalone")
    metrics.Metric.configure(disabled=True)
    await metrics.Metric.upload(et="disabled")
    metrics.Metric.configure(disabled=False)
    await metrics.Metric.upload(et="enabled")
    monkeypatch.setenv("ASTRBOT_DISABLE_METRICS", "1")
    await metrics.Metric.upload(et="environment")
    monkeypatch.delenv("ASTRBOT_DISABLE_METRICS")
    metrics.Metric.configure(disabled=True)
    await metrics.Metric.upload(et="shutdown")

    assert uploads.get_nowait() == {"et": "enabled"}
    assert uploads.empty()


@pytest.mark.asyncio
async def test_platform_ranking_uses_the_instance_id_recorded_by_message_events(
    temp_db, monkeypatch
):
    """Keep same-type instances separate and preserve existing type-level totals."""
    pending_uploads: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    monkeypatch.setattr(metrics, "db_helper", temp_db)
    monkeypatch.setattr(metrics.Metric, "_is_disabled", lambda: False)
    monkeypatch.setattr(metrics.Metric, "_add_pending_metrics", pending_uploads.put)
    await temp_db.insert_platform_stats("minecraft", "unknown", 4)

    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.sender = MessageMember(user_id="sender")
    message.message = []
    for adapter_id in ("minecraft-bot", "minecraft-backup", "minecraft-bot"):
        event = AstrMessageEvent(
            message_str="Hello",
            message_obj=message,
            platform_meta=PlatformMetadata("minecraft", "Minecraft", adapter_id),
            session_id="session",
        )
        await event.send(MessageChain().message("Reply"))
        payload = await asyncio.wait_for(pending_uploads.get(), timeout=2)
        assert payload["adapter_name"] == "minecraft"
        assert "adapter_id" not in payload

    result = await _make_service(temp_db).get_stat(86400, sections="messages")

    assert result["message_count"] == 7
    assert {
        entry["name"]: (entry["platform_type"], entry["count"])
        for entry in result["platform"]
    } == {
        "minecraft": ("unknown", 4),
        "minecraft-bot": ("minecraft", 2),
        "minecraft-backup": ("minecraft", 1),
    }


@pytest.mark.asyncio
async def test_get_stat_empty_window(temp_db):
    """A window with no rows yields empty platform stats but keeps the total."""
    old_ts = datetime.now() - timedelta(hours=2)
    await temp_db.insert_platform_stats("aiocqhttp", "aiocqhttp", 4, old_ts)

    result = await _make_service(temp_db).get_stat(1)

    assert result["platform"] == []
    assert result["message_count"] == 4
    assert all(count == 0 for _, count in result["message_time_series"])


@pytest.mark.asyncio
async def test_get_stat_full_window_uses_daily_buckets(temp_db):
    """The all-time window (offset_sec=0) uses daily buckets and starts from the earliest platform record."""
    now = datetime.now()
    for days_ago in (10, 5, 0):
        await temp_db.insert_platform_stats(
            "webchat",
            "webchat",
            2,
            now - timedelta(days=days_ago),
        )

    result = await _make_service(temp_db).get_stat(0)

    series = result["message_time_series"]
    # Daily buckets: consecutive bucket ends are one day apart.
    assert len(series) >= 2
    assert all(b - a == 86400 for (a, _), (b, _) in zip(series, series[1:]))
    assert len(series) >= 10
    # Every record in the window must appear on the chart; bucketing must not drop data.
    assert sum(count for _, count in series) == 6


@pytest.mark.asyncio
async def test_get_stat_month_window_uses_daily_buckets(temp_db):
    """A 30-day window also uses daily buckets, yielding far fewer points than hourly buckets."""
    now = datetime.now()
    await temp_db.insert_platform_stats(
        "webchat",
        "webchat",
        5,
        now - timedelta(days=20),
    )

    result = await _make_service(temp_db).get_stat(30 * 86400)

    series = result["message_time_series"]
    assert len(series) == 30
    assert all(b - a == 86400 for (a, _), (b, _) in zip(series, series[1:]))
    assert sum(count for _, count in series) == 5


@pytest.mark.asyncio
async def test_provider_token_stats_custom_range_and_full_window(temp_db):
    """Custom ranges and the all-time window both return statistics correctly."""
    await temp_db.insert_provider_stat(
        umo="webchat:FriendMessage:session-1",
        provider_id="provider-1",
        stats={"token_usage": {"input_other": 1, "input_cached": 2, "output": 3}},
    )
    service = _make_service(temp_db)
    now = int(time.time())

    custom = await service.get_provider_token_stats(1, now - 86400, now + 60)
    assert custom["bucket_seconds"] == 3600
    assert custom["range_start"] <= now <= custom["range_end"]
    assert custom["range_total_tokens"] == 6
    assert custom["range_by_provider"][0]["provider_id"] == "provider-1"
    assert custom["range_by_provider"][0]["tokens"] == 6

    full = await service.get_provider_token_stats(0)
    assert full["range_start"] <= now
    assert full["range_total_tokens"] == 6


@pytest.mark.asyncio
async def test_get_stat_excludes_records_after_end_ts(temp_db):
    """Records newer than the requested window end stay out of the window."""
    await temp_db.insert_platform_stats("webchat", "webchat", 3, datetime.now())

    result = await _make_service(temp_db).get_stat(3600, int(time.time()) - 3600)

    assert sum(count for _, count in result["message_time_series"]) == 0
    assert all(entry["count"] == 0 for entry in result["platform"])


@pytest.mark.asyncio
async def test_provider_token_stats_excludes_records_after_end_ts(temp_db):
    """Provider records newer than the requested window end are ignored."""
    await temp_db.insert_provider_stat(
        umo="webchat:FriendMessage:session-1",
        provider_id="provider-1",
        stats={"token_usage": {"input_other": 1, "input_cached": 2, "output": 3}},
    )
    now = int(time.time())

    result = await _make_service(temp_db).get_provider_token_stats(
        2, now - 2 * 86400, now - 86400
    )

    assert result["range_total_tokens"] == 0
    assert sum(value for _, value in result["trend"]["total_series"]) == 0


@pytest.mark.asyncio
async def test_provider_token_daily_buckets_include_non_midnight_records(temp_db):
    """Daily buckets keep records even when their hour differs from the anchor."""
    await temp_db.insert_provider_stat(
        umo="webchat:FriendMessage:session-1",
        provider_id="provider-1",
        stats={"token_usage": {"input_other": 2, "input_cached": 0, "output": 4}},
    )
    now = int(time.time())
    # The custom picker sends a midnight start date, so the daily bucket
    # anchor hour differs from the record's hour.
    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    start_ts = int(today_start.timestamp()) - 20 * 86400

    result = await _make_service(temp_db).get_provider_token_stats(
        0, start_ts, now + 7200
    )

    assert result["bucket_seconds"] == 86400
    assert result["range_total_tokens"] == 6
    # The record must land in one of the daily buckets instead of vanishing.
    assert sum(value for _, value in result["trend"]["total_series"]) == 6


@pytest.mark.asyncio
async def test_provider_token_ranking_includes_umo_display_names(temp_db):
    """UMO token rankings should prefer aliases and fall back to raw identifiers."""
    aliased_umo = "qq:GroupMessage:group-1"
    raw_umo = "webchat:FriendMessage:session-2"
    await temp_db.insert_provider_stat(
        umo=aliased_umo,
        provider_id="provider-1",
        status="aborted",
        stats={
            "token_usage": {"input_other": 3, "input_cached": 4, "output": 5},
            "start_time": 100,
            "end_time": 102,
            "time_to_first_token": 0.25,
        },
    )
    await temp_db.insert_provider_stat(
        umo=raw_umo,
        provider_id="provider-1",
        status="error",
        stats={
            "token_usage": {"input_other": 1, "input_cached": 1, "output": 1},
            "start_time": 100,
            "end_time": 104,
        },
    )
    await temp_db.upsert_umo_alias(
        umo=aliased_umo,
        creator_sender_id="creator-1",
        auto_name="研发群",
        user_alias="产品讨论群",
    )

    service = _make_service(temp_db)
    service.config = {
        "platform": [{"id": "qq", "type": "qq_official"}],
    }
    result = await service.get_provider_token_stats(1)

    assert result["range_total_calls"] == 2
    assert result["range_success_rate"] == 0.5
    assert result["range_avg_ttft_ms"] == 250
    assert result["range_avg_duration_ms"] == 3000
    assert result["range_avg_tpm"] == 60
    assert result["range_by_umo"] == [
        {
            "umo": aliased_umo,
            "display_name": "产品讨论群",
            "platform_type": "qq_official",
            "tokens": 12,
        },
        {
            "umo": raw_umo,
            "display_name": raw_umo,
            "platform_type": "webchat",
            "tokens": 3,
        },
    ]
