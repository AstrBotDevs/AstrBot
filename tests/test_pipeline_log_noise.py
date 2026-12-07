"""Unit tests for WhitelistCheckStage per-session log throttling."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

import astrbot.core.core_lifecycle  # noqa: F401
import astrbot.core.pipeline.whitelist_check.stage as whitelist_mod
from astrbot.core.pipeline.whitelist_check.stage import WhitelistCheckStage
from astrbot.core.platform.message_type import MessageType


def _make_whitelist_stage(*, wl_log: bool = True) -> WhitelistCheckStage:
    stage = WhitelistCheckStage()
    stage.enable_whitelist_check = True
    stage.whitelist = {"allowed_group"}
    stage.wl_ignore_admin_on_group = False
    stage.wl_ignore_admin_on_friend = False
    stage.wl_log = wl_log
    stage._wl_log_state = {}
    return stage


def _make_group_event(umo: str, group_id: str) -> MagicMock:
    event = MagicMock()
    event.unified_msg_origin = umo
    event.role = "member"
    event.get_platform_name.return_value = "aiocqhttp"
    event.get_message_type.return_value = MessageType.GROUP_MESSAGE
    event.get_group_id.return_value = group_id
    return event


@pytest.mark.asyncio
async def test_whitelist_check_throttles_info_per_session_and_demotes_repeats_to_debug(
    monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger="astrbot")
    now = {"t": 1000.0}
    monkeypatch.setattr(whitelist_mod.time, "monotonic", lambda: now["t"])

    stage = _make_whitelist_stage(wl_log=True)

    # 10 repeated non-whitelisted messages from group A within 1h window
    for i in range(10):
        now["t"] = 1000.0 + i * 10.0
        ev = _make_group_event("onebot:GroupMessage:111", "111")
        await stage.process(ev)
        ev.stop_event.assert_called_once()

    # 1 message from a different non-whitelisted group B -> gets its own first INFO
    ev_b = _make_group_event("onebot:GroupMessage:222", "222")
    await stage.process(ev_b)
    ev_b.stop_event.assert_called_once()

    info_msgs = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.INFO
        and "not in the session allowlist" in rec.getMessage()
    ]
    debug_msgs = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
        and "not in the session allowlist" in rec.getMessage()
    ]
    assert len(info_msgs) == 2
    assert len(debug_msgs) == 9

    # After 1 hour window expires, group A emits 1 INFO summary reporting 9 suppressed messages
    now["t"] = 1000.0 + whitelist_mod.WHITELIST_LOG_INTERVAL_SECONDS + 5.0
    ev_after = _make_group_event("onebot:GroupMessage:111", "111")
    await stage.process(ev_after)
    ev_after.stop_event.assert_called_once()

    info_after = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.INFO
        and "not in the session allowlist" in rec.getMessage()
    ]
    assert len(info_after) == 3
    assert "suppressed 9 repeated messages" in info_after[-1]


@pytest.mark.asyncio
async def test_whitelist_check_respects_wl_log_false_and_caps_session_map(
    monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger="astrbot")
    stage_silent = _make_whitelist_stage(wl_log=False)
    ev = _make_group_event("onebot:GroupMessage:333", "333")
    await stage_silent.process(ev)
    ev.stop_event.assert_called_once()
    assert not any(
        "not in the session allowlist" in rec.getMessage() for rec in caplog.records
    )

    # Verify bounded session map LRU eviction and saturation INFO throttling
    monkeypatch.setattr(whitelist_mod, "WHITELIST_LOG_MAX_SESSIONS", 3)
    caplog.clear()
    stage_capped = _make_whitelist_stage(wl_log=True)
    for idx in range(5):
        await stage_capped.process(
            _make_group_event(f"onebot:GroupMessage:{idx}", str(idx))
        )
    assert list(stage_capped._wl_log_state) == [
        "onebot:GroupMessage:2",
        "onebot:GroupMessage:3",
        "onebot:GroupMessage:4",
    ]
    # Touch session 2 so it becomes most-recently-active; inserting 5 evicts 3.
    await stage_capped.process(_make_group_event("onebot:GroupMessage:2", "2"))
    await stage_capped.process(_make_group_event("onebot:GroupMessage:5", "5"))
    assert list(stage_capped._wl_log_state) == [
        "onebot:GroupMessage:4",
        "onebot:GroupMessage:2",
        "onebot:GroupMessage:5",
    ]
    # Saturation fallback caps INFO logs (3 initial + 1 saturated notice = 4, not 6).
    saturated_infos = [
        rec
        for rec in caplog.records
        if rec.levelno == logging.INFO
        and "not in the session allowlist" in rec.getMessage()
    ]
    assert len(saturated_infos) == 4
