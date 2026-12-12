from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrbot.core.star.filter.command import CommandFilter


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


async def bool_params_handler(self, event, enabled: bool, notify: bool | None) -> None:
    pass


def test_command_filter_parses_bool_params_without_default():
    command_filter = CommandFilter(
        "probe",
        handler_md=SimpleNamespace(handler=bool_params_handler),
    )
    params = command_filter.handler_params

    result = command_filter.validate_and_convert_params(["false", "no"], params)
    assert result == {"enabled": False, "notify": False}
    assert all(isinstance(value, bool) for value in result.values())
    result = command_filter.validate_and_convert_params(["0", "true"], params)
    assert result == {"enabled": False, "notify": True}
    assert all(isinstance(value, bool) for value in result.values())
    with pytest.raises(ValueError, match="参数 enabled 类型错误"):
        command_filter.validate_and_convert_params(["maybe", "true"], params)
    with pytest.raises(ValueError, match="参数 notify 类型错误"):
        command_filter.validate_and_convert_params(["true", "maybe"], params)
