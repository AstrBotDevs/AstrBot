import asyncio
from types import SimpleNamespace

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
    limiter.rate_limit_time = 60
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
    excess = FakeEvent(unified_msg_origin=first_event.unified_msg_origin)
    await limiter.process(excess)

    expected_keys = {
        first_event.unified_msg_origin,
        second_event.unified_msg_origin,
    }
    assert not first_event.stopped
    assert not second_event.stopped
    assert excess.stopped
    assert set(limiter.event_timestamps) == expected_keys
    assert set(limiter.locks) == expected_keys


@pytest.mark.asyncio
async def test_discard_releases_only_the_expired_quota_at_the_deadline(monkeypatch):
    """Check both edges of a sliding window with staggered arrivals."""
    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 2
    limiter.rate_limit_time = 60
    limiter.rl_strategy = "discard"
    monkeypatch.setattr(rate_limit_stage, "monotonic", lambda: now)

    for now, discarded in [(0, False), (30, False), (59.99, True), (60, False), (61, True)]:
        event = FakeEvent()
        await limiter.process(event)
        assert event.stopped is discarded


@pytest.mark.asyncio
async def test_stalled_concurrent_events_use_current_time_after_lock(monkeypatch):
    """Ensure queued events do not reuse timestamps captured before lock waits."""
    virtual_seconds = 0.0
    sleep_durations: list[float] = []

    async def fake_sleep(duration: float) -> None:
        """Advance virtual time after allowing concurrent tasks to queue.

        Args:
            duration: Requested sleep duration in seconds.
        """
        nonlocal virtual_seconds
        assert duration > 0
        sleep_durations.append(duration)
        await asyncio.sleep(0)
        # Wake early once to verify the remaining time is checked again.
        virtual_seconds += duration - (0.125 if len(sleep_durations) == 1 else 0)

    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 2
    limiter.rate_limit_time = 60
    limiter.rl_strategy = "stall"
    monkeypatch.setattr(rate_limit_stage, "monotonic", lambda: virtual_seconds)
    monkeypatch.setattr(rate_limit_stage, "asyncio", SimpleNamespace(sleep=fake_sleep))

    await asyncio.gather(*(limiter.process(FakeEvent()) for _ in range(5)))

    assert sleep_durations == [60, 0.125, 60]
    assert list(limiter.event_timestamps[FakeEvent.unified_msg_origin]) == [120]


@pytest.mark.asyncio
async def test_control_event_skips_chat_stall():
    limiter = rate_limit_stage.RateLimitStage()
    limiter.rate_limit_count = 1
    limiter.rate_limit_time = 60
    limiter.rl_strategy = "stall"
    await limiter.process(FakeEvent())
    control = FakeEvent()
    control.requires_reliable_admission = True
    await asyncio.wait_for(limiter.process(control), 1)
    assert not control.stopped
