from __future__ import annotations

import asyncio
import sys
import types

import pytest

from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    StarHandlerRegistry,
)


def _make_handler(
    module: str,
    name: str,
    *,
    event_type: EventType = EventType.OnLLMRequestEvent,
    priority: int = 0,
    enabled: bool = True,
) -> StarHandlerMetadata:
    async def _noop(*args, **kwargs):
        return None

    return StarHandlerMetadata(
        event_type=event_type,
        handler_full_name=f"{module}_{name}",
        handler_name=name,
        handler_module_path=module,
        handler=_noop,
        event_filters=[],
        desc=f"desc:{name}",
        extras_configs={"priority": priority},
        enabled=enabled,
    )


@pytest.fixture
def isolated_registry(monkeypatch):
    reg = StarHandlerRegistry()
    local_star_map: dict[str, StarMetadata] = {}
    monkeypatch.setattr("astrbot.core.star.star_handler.star_map", local_star_map)
    return reg, local_star_map


def _register_plugin(
    local_star_map: dict[str, StarMetadata],
    module: str,
    name: str,
    *,
    activated: bool = True,
    reserved: bool = False,
) -> None:
    local_star_map[module] = StarMetadata(
        name=name,
        author="tester",
        desc="test",
        version="1.0.0",
        module_path=module,
        activated=activated,
        reserved=reserved,
    )


def test_fast_path_without_overrides_preserves_default_order(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")
    _register_plugin(local_star_map, "plug_c.main", "plug_c")

    reg.append(_make_handler("plug_a.main", "h_a", priority=0))
    reg.append(_make_handler("plug_b.main", "h_b", priority=5))
    reg.append(_make_handler("plug_c.main", "h_c", priority=0))

    res = reg.get_handlers_by_event_type(EventType.OnLLMRequestEvent)
    assert [h.handler_name for h in res] == ["h_b", "h_a", "h_c"]


def test_sparse_priority_override_and_sub_order_tuning(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")
    _register_plugin(local_star_map, "plug_c.main", "plug_c")
    _register_plugin(local_star_map, "plug_d.main", "plug_d")

    reg.append(_make_handler("plug_a.main", "h_a", priority=0))
    reg.append(_make_handler("plug_b.main", "h_b", priority=0))
    reg.append(_make_handler("plug_c.main", "h_c", priority=1))
    reg.append(_make_handler("plug_d.main", "h_d", priority=0))

    # Same-tier tuning: move h_d before h_a within priority=0 without jumping above h_c(1)
    overrides = {
        "plug_d.main_h_d": {"sub_order": 100},
    }
    res = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=overrides,
    )
    assert [h.handler_name for h in res] == ["h_c", "h_d", "h_a", "h_b"]

    # Cross-tier promotion: promote h_b above h_c(1)
    overrides_cross = {
        "plug_b.main_h_b": {"priority": 5},
        "plug_d.main_h_d": {"sub_order": 100},
    }
    res_cross = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=overrides_cross,
    )
    assert [h.handler_name for h in res_cross] == ["h_b", "h_c", "h_d", "h_a"]


def test_newly_installed_plugin_inserts_naturally_by_default_priority(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")

    reg.append(_make_handler("plug_a.main", "h_a", priority=0))
    reg.append(_make_handler("plug_b.main", "h_b", priority=10))

    # User only tuned plug_a slightly within priority=0
    overrides = {"plug_a.main_h_a": {"sub_order": 100}}

    # Newly installed plugin with priority=5 should land naturally between 10 and 0
    _register_plugin(local_star_map, "plug_new.main", "plug_new")
    reg.append(_make_handler("plug_new.main", "h_new", priority=5))

    res = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=overrides,
    )
    assert [h.handler_name for h in res] == ["h_b", "h_new", "h_a"]


def test_multi_config_isolation_does_not_mutate_global_registry(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")

    reg.append(_make_handler("plug_a.main", "h_a", priority=0))
    reg.append(_make_handler("plug_b.main", "h_b", priority=0))

    cfg_a_overrides = {"plug_b.main_h_b": {"priority": 10}}
    cfg_b_overrides = {"plug_a.main_h_a": {"priority": 10}}

    res_a = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=cfg_a_overrides,
    )
    res_b = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=cfg_b_overrides,
    )
    res_default = reg.get_handlers_by_event_type(EventType.OnLLMRequestEvent)

    assert [h.handler_name for h in res_a] == ["h_b", "h_a"]
    assert [h.handler_name for h in res_b] == ["h_a", "h_b"]
    assert [h.handler_name for h in res_default] == ["h_a", "h_b"]


def test_reserved_plugin_cannot_be_overridden(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "astrbot.builtin", "astrbot", reserved=True)
    _register_plugin(local_star_map, "plug_a.main", "plug_a")

    reg.append(_make_handler("astrbot.builtin", "sys_h", priority=sys.maxsize))
    reg.append(_make_handler("plug_a.main", "h_a", priority=0))

    # Attempt to demote reserved handler should be ignored
    overrides = {
        "astrbot.builtin_sys_h": {"priority": -999},
        "plug_a.main_h_a": {"priority": 10},
    }
    res = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=overrides,
    )
    assert [h.handler_name for h in res] == ["sys_h", "h_a"]


def test_invalid_or_stale_overrides_are_safely_ignored(isolated_registry):
    reg, local_star_map = isolated_registry
    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")

    reg.append(_make_handler("plug_a.main", "h_a", priority=0))
    reg.append(_make_handler("plug_b.main", "h_b", priority=0))

    malformed = {
        "uninstalled.main_ghost": {"priority": 999},
        "plug_a.main_h_a": {"priority": True, "sub_order": "bad"},
        "plug_b.main_h_b": "not_a_dict",
    }
    res = reg.get_handlers_by_event_type(
        EventType.OnLLMRequestEvent,
        priority_overrides=malformed,
    )
    assert [h.handler_name for h in res] == ["h_a", "h_b"]


def test_call_event_hook_executes_in_override_order_and_respects_stop_event(
    isolated_registry, monkeypatch
):
    reg, local_star_map = isolated_registry
    monkeypatch.setattr("astrbot.core.pipeline.context_utils.star_handlers_registry", reg)
    monkeypatch.setattr("astrbot.core.pipeline.context_utils.star_map", local_star_map)

    _register_plugin(local_star_map, "plug_a.main", "plug_a")
    _register_plugin(local_star_map, "plug_b.main", "plug_b")

    executed: list[str] = []

    async def handler_a(event):
        executed.append("a")

    async def handler_b(event):
        executed.append("b")
        event.stop_event()

    h_a = _make_handler("plug_a.main", "h_a", priority=0)
    h_a.handler = handler_a
    h_b = _make_handler("plug_b.main", "h_b", priority=0)
    h_b.handler = handler_b
    reg.append(h_a)
    reg.append(h_b)

    def _make_fake_event(overrides):
        stopped = {"v": False}

        def _stop():
            stopped["v"] = True

        return types.SimpleNamespace(
            plugins_name=None,
            handler_priority_overrides=overrides,
            trace=types.SimpleNamespace(record=lambda *a, **k: None),
            is_stopped=lambda: stopped["v"],
            stop_event=_stop,
        )

    # Default order: a runs first, then b runs and stops propagation
    executed.clear()
    ev_default = _make_fake_event(None)
    assert asyncio.run(call_event_hook(ev_default, EventType.OnLLMRequestEvent)) is True
    assert executed == ["a", "b"]

    # Promoted order: b runs first and stops propagation before a executes
    executed.clear()
    ev_promoted = _make_fake_event({"plug_b.main_h_b": {"sub_order": 100}})
    assert (
        asyncio.run(call_event_hook(ev_promoted, EventType.OnLLMRequestEvent)) is True
    )
    assert executed == ["b"]
