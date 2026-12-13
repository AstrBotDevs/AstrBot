from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrbot.core.star.filter.command import CommandFilter, CommandParameter, GreedyStr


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


def test_explicit_parameters_do_not_require_an_inspectable_handler():
    metadata = SimpleNamespace(handler=object())
    empty = CommandFilter("ping", handler_md=metadata, parameters=())
    assert empty.handler_params == {}
    assert empty.get_handler_md() is metadata

    async def configure(
        self,
        event,
        active: bool,
        count: int = 0,
        confirm: bool = False,
        title: str = "",
    ):
        pass

    native = CommandFilter("set", handler_md=SimpleNamespace(handler=configure))
    explicit = CommandFilter(
        "set",
        handler_md=metadata,
        parameters=[
            CommandParameter("active", bool),
            CommandParameter("count", int, 0),
            CommandParameter("confirm", bool, False),
            CommandParameter("title", str, ""),
        ],
    )
    assert native.print_types() == explicit.print_types()
    for command in (native, explicit):
        assert command.validate_and_convert_params(
            ["false"], command.handler_params
        ) == {
            "active": False,
            "count": 0,
            "confirm": False,
            "title": "",
        }
        assert command.validate_and_convert_params(
            ["yes", "4", "1", "demo"], command.handler_params
        ) == {
            "active": True,
            "count": 4,
            "confirm": True,
            "title": "demo",
        }
        with pytest.raises(ValueError):
            command.validate_and_convert_params(["maybe"], command.handler_params)


def test_native_command_annotations_and_greedy_tail():
    async def publish(
        self, event, retries: int | None, target: int | str, text: GreedyStr
    ):
        pass

    command = CommandFilter("publish", handler_md=SimpleNamespace(handler=publish))
    assert command.validate_and_convert_params(
        ["2", "room", "hello", "world"], command.handler_params
    ) == {"retries": 2, "target": "room", "text": "hello world"}
