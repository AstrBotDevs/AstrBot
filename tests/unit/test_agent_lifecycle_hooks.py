"""Plugin registration and delivery contracts for Agent lifecycle hooks."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
from astrbot.core.pipeline import context_utils
from astrbot.core.star.star import StarMetadata, star_map
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    StarHandlerRegistry,
)


def test_agent_hooks_preserve_registration_order_for_equal_priorities(monkeypatch):
    """Priority ties must keep their original order after filtering plugins."""
    registry = StarHandlerRegistry()
    for name, priority in zip("abcde", (0, 4, -1, 4, 0), strict=True):
        monkeypatch.setitem(star_map, name, StarMetadata(name=name))
        registry.append(
            StarHandlerMetadata(
                event_type=EventType.OnAgentDoneEvent,
                handler_full_name=name,
                handler_name="cleanup",
                handler_module_path=name,
                handler=AsyncMock(),
                event_filters=[],
                extras_configs={"priority": priority} if priority else {},
            )
        )
    assert [h.handler_full_name for h in registry] == ["b", "d", "a", "e", "c"]
    hooks = registry.get_handlers_by_event_type(
        EventType.OnAgentDoneEvent, plugins_name=["e", "d", "b"]
    )
    assert [h.handler_full_name for h in hooks] == ["b", "d", "e"]


@pytest.mark.asyncio
async def test_done_notifies_all_cleanup_handlers_on_stopped_event(monkeypatch):
    """A session stop must not short-circuit the remaining completion handlers."""
    registry = StarHandlerRegistry()
    monkeypatch.setattr(context_utils, "star_handlers_registry", registry)
    hooks = []
    for index in range(2):
        module = f"test_done.{index}"
        monkeypatch.setitem(star_map, module, StarMetadata(name=module))
        handler = AsyncMock()
        hooks.append(handler)
        registry.append(
            StarHandlerMetadata(
                event_type=EventType.OnAgentDoneEvent,
                handler_full_name=module,
                handler_name="cleanup",
                handler_module_path=module,
                handler=handler,
                event_filters=[],
            )
        )
    event = MagicMock(plugins_name=None)
    event.is_stopped.return_value = True
    rc = ContextWrapper(
        context=SimpleNamespace(event=event), run_end_reason="cancelled"
    )
    await MainAgentHooks().on_agent_done(rc, None)
    for handler in hooks:
        handler.assert_awaited_once_with(event, rc, None)


@pytest.mark.asyncio
async def test_plugin_hook_dispatch_preserves_task_cancellation(monkeypatch):
    """The event dispatcher must not swallow cancellation inside a plugin hook."""
    registry = StarHandlerRegistry()
    monkeypatch.setattr(context_utils, "star_handlers_registry", registry)
    module = "test_cancellable_hook"
    monkeypatch.setitem(star_map, module, StarMetadata(name=module))
    started = asyncio.Event()

    async def handler(event, rc, response):
        started.set()
        await asyncio.Future()

    registry.append(
        StarHandlerMetadata(
            event_type=EventType.OnAgentDoneEvent,
            handler_full_name=module,
            handler_name="cleanup",
            handler_module_path=module,
            handler=handler,
            event_filters=[],
        )
    )
    event = MagicMock(plugins_name=None)
    event.is_stopped.return_value = False
    rc = ContextWrapper(context=SimpleNamespace(event=event))
    task = asyncio.create_task(MainAgentHooks().on_agent_done(rc, None))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_reload_keeps_inflight_hook_samples_on_the_matching_registration():
    """A late completion must update the new proxy but not a different event."""
    from dataclasses import replace

    from astrbot.core.star.hook_timing import hook_timing

    registry = StarHandlerRegistry()
    original = StarHandlerMetadata(
        EventType.OnAgentDoneEvent, "plugin_done", "done", "plugin", AsyncMock(), []
    )
    registry.append(original)
    inflight = hook_timing(original)
    async with registry.preserve_hook_timings():
        registry.remove(original)
        replacement = replace(original)
        registry.append(replacement)
        hook_timing(replacement).record(1_000_000)
    registry.remove(original)
    assert registry.get_handler_by_full_name(original.handler_full_name) is replacement
    assert list(registry) == [replacement]
    inflight.record(3_000_000)
    assert hook_timing(replacement).average_ms == 2.0
    async with registry.preserve_hook_timings():
        registry.clear()
        changed = replace(original, event_type=EventType.OnAgentBeginEvent)
        registry.append(changed)
    assert hook_timing(changed).count == 0
