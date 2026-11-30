import asyncio
from datetime import datetime as real_datetime
from datetime import timedelta

import pytest

from astrbot.core.pipeline.rate_limit_check import stage as rate_limit_stage


class FakeEvent:
    """Minimal message event used by the rate-limit stage tests."""

    session_id = "test-session"
    unified_msg_origin = "test-platform:GroupMessage:test-session"

    def __init__(
        self,
        session_id: str = session_id,
        unified_msg_origin: str = unified_msg_origin,
    ) -> None:
        """Initialize a fake event with scoped and unscoped session IDs.

        Args:
            session_id: Platform-local session identifier.
            unified_msg_origin: Platform-scoped message origin.
        """
        self.session_id = session_id
        self.unified_msg_origin = unified_msg_origin
        self.stopped = False

    def stop_event(self) -> None:
        """Stop event propagation for discard-strategy compatibility."""
        self.stopped = True


@pytest.mark.asyncio
async def test_different_platforms_do_not_share_rate_limit_state():
    """Ensure identical session IDs remain isolated across platform instances."""
    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 1
    limiter.rate_limit_time = timedelta(seconds=60)
    limiter.rl_strategy = "discard"

    first_event = FakeEvent(
        session_id="same-session",
        unified_msg_origin="platform-a:GroupMessage:same-session",
    )
    second_event = FakeEvent(
        session_id="same-session",
        unified_msg_origin="platform-b:GroupMessage:same-session",
    )

    await limiter.process(first_event)
    await limiter.process(second_event)

    expected_keys = {
        first_event.unified_msg_origin,
        second_event.unified_msg_origin,
    }
    assert not first_event.stopped
    assert not second_event.stopped
    assert set(limiter.event_timestamps) == expected_keys
    assert set(limiter.locks) == expected_keys


@pytest.mark.asyncio
async def test_stalled_concurrent_events_use_current_time_after_lock(monkeypatch):
    """Ensure queued events do not reuse timestamps captured before lock waits."""
    virtual_seconds = 0.0
    sleep_durations: list[float] = []
    real_sleep = asyncio.sleep
    base_time = real_datetime(2026, 1, 1)

    class FakeDateTime(real_datetime):
        """Subclass of datetime with a deterministic now()."""

        @classmethod
        def now(cls) -> real_datetime:
            """Return the current virtual wall-clock time.

            Returns:
                Current virtual time.
            """
            return base_time + timedelta(seconds=virtual_seconds)

    async def fake_sleep(duration: float) -> None:
        """Advance virtual time after allowing concurrent tasks to queue.

        Args:
            duration: Requested sleep duration in seconds.
        """
        nonlocal virtual_seconds
        sleep_durations.append(duration)
        target_time = virtual_seconds + duration
        await real_sleep(0)
        virtual_seconds = target_time

    monkeypatch.setattr(rate_limit_stage, "datetime", FakeDateTime)
    monkeypatch.setattr(rate_limit_stage.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(rate_limit_stage.logger, "info", lambda *args, **kwargs: None)

    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 2
    limiter.rate_limit_time = timedelta(seconds=60)
    limiter.rl_strategy = "stall"

    await asyncio.gather(*(limiter.process(FakeEvent()) for _ in range(5)))

    margin = 0.3
    expected_stall = limiter.rate_limit_time.total_seconds() + margin
    assert sleep_durations == pytest.approx([expected_stall, expected_stall])
    timestamps = list(limiter.event_timestamps[FakeEvent.unified_msg_origin])
    assert timestamps == sorted(timestamps)


@pytest.mark.asyncio
async def test_expired_idle_sessions_and_selection_cache_are_evicted(monkeypatch):
    """Evict expired unheld rate-limit keys and bound ConversationManager's LRU cache."""
    from astrbot.core import conversation_mgr

    virtual_seconds = 0.0
    base_time = real_datetime(2026, 1, 1)

    class FakeDateTime(real_datetime):
        @classmethod
        def now(cls) -> real_datetime:
            return base_time + timedelta(seconds=virtual_seconds)

    monkeypatch.setattr(rate_limit_stage, "datetime", FakeDateTime)
    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 2
    limiter.rate_limit_time = timedelta(seconds=60)
    limiter.rl_strategy = "discard"

    stale_umo = "platform-a:GroupMessage:stale"
    active_umo = "platform-a:GroupMessage:active"
    await limiter.process(FakeEvent(unified_msg_origin=stale_umo))
    assert stale_umo in limiter.event_timestamps and stale_umo in limiter.locks

    virtual_seconds = 65.0
    await limiter.process(FakeEvent(unified_msg_origin=active_umo))
    assert stale_umo not in limiter.event_timestamps
    assert stale_umo not in limiter.locks
    assert set(limiter.event_timestamps) == {active_umo}

    monkeypatch.setattr(conversation_mgr, "SESSION_CONVERSATIONS_MAX_CACHE_SIZE", 2)
    mgr = conversation_mgr.ConversationManager(None)  # type: ignore[arg-type]
    mgr._remember_selection("umo-1", "c1")
    mgr._remember_selection("umo-2", "c2")
    monkeypatch.setattr(conversation_mgr.sp, "session_get", lambda *_a, **_k: None)
    assert await mgr._load_selection("umo-1") == "c1"
    mgr._remember_selection("umo-3", "c3")
    assert dict(mgr.session_conversations) == {"umo-1": "c1", "umo-3": "c3"}
