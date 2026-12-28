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


def test_native_command_annotations_and_greedy_tail():
    async def publish(
        self, event, retries: int | None, target: int | str, text: GreedyStr
    ):
        pass

    command = CommandFilter("publish", handler_md=SimpleNamespace(handler=publish))
    assert command.validate_and_convert_params(
        ["2", "room", "hello", "world"], command.handler_params
    ) == {"retries": 2, "target": "room", "text": "hello world"}
