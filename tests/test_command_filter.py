from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrbot.core.star.filter.command import CommandFilter, GreedyStr


async def postponed_annotations_handler(
    self,
    event,
    machine: str,
    retries: int = 1,
) -> None:
    pass


def test_command_filter_resolves_postponed_annotations():
    command_filter = CommandFilter(
        "probe",
        handler_md=SimpleNamespace(handler=postponed_annotations_handler),
    )

    assert command_filter.handler_params == {"machine": str, "retries": 1}
    assert command_filter.validate_and_convert_params(
        ["server-1", "2"],
        command_filter.handler_params,
    ) == {"machine": "server-1", "retries": 2}


def test_command_filter_rejects_missing_postponed_required_param():
    command_filter = CommandFilter(
        "probe",
        handler_md=SimpleNamespace(handler=postponed_annotations_handler),
    )

    with pytest.raises(ValueError, match="必要参数缺失"):
        command_filter.validate_and_convert_params([], command_filter.handler_params)


def _run_filter(command_name: str, alias: set, message: str):
    cmd_filter = CommandFilter(command_name=command_name, alias=set(alias))
    # A single greedy parameter captures everything after the command name.
    cmd_filter.handler_params = {"query": GreedyStr}
    extras: dict = {}
    event = SimpleNamespace(
        is_at_or_wake_command=True,
        get_message_str=lambda: message,
        set_extra=lambda key, value: extras.__setitem__(key, value),
    )
    ok = cmd_filter.filter(event, {"platform_settings": {"locale": "en-US"}})
    return ok, extras.get("parsed_params")


def test_command_filter_keeps_argument_matching_an_alias():
    # Invoking a command by one name with a first argument that happens to equal
    # another alias of the same command must not strip that argument a second time.
    ok, params = _run_filter("search", {"find"}, "search find keyword")
    assert ok
    assert params == {"query": "find keyword"}


def test_command_filter_keeps_sole_argument_matching_an_alias():
    ok, params = _run_filter("add", {"new"}, "add new")
    assert ok
    assert params == {"query": "new"}


def test_command_filter_normal_argument_unaffected():
    ok, params = _run_filter("search", {"find"}, "search cat photo")
    assert ok
    assert params == {"query": "cat photo"}


def test_command_filter_prefers_longest_overlapping_command_name():
    # When a command name and one of its aliases share a prefix ("show" vs
    # "show all"), the most specific one must win regardless of the set's
    # iteration order, so only the longer name is stripped and the rest is the
    # argument. Without the longest-first ordering, "show" would match first and
    # leak "all" into the argument.
    ok, params = _run_filter("show", {"show all"}, "show all photos")
    assert ok
    assert params == {"query": "photos"}


def test_native_command_annotations_and_greedy_tail():
    async def publish(
        self, event, retries: int | None, target: int | str, text: GreedyStr
    ):
        pass

    command = CommandFilter("publish", handler_md=SimpleNamespace(handler=publish))
    assert command.validate_and_convert_params(
        ["2", "room", "hello", "world"], command.handler_params
    ) == {"retries": 2, "target": "room", "text": "hello world"}
