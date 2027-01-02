import inspect
import re
import types
import typing
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from astrbot.core.config import AstrBotConfig
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from ..star_handler import StarHandlerMetadata
from . import HandlerFilter
from .custom_filter import CustomFilter


class GreedyStr(str):
    """标记指令完成其他参数接收后的所有剩余文本。"""


def unwrap_optional(annotation) -> tuple:
    """去掉 Optional[T] / Union[T, None] / T|None，返回 T"""
    args = typing.get_args(annotation)
    non_none_args = [a for a in args if a is not type(None)]
    if len(non_none_args) == 1:
        return (non_none_args[0],)
    if len(non_none_args) > 1:
        return tuple(non_none_args)
    return ()


@dataclass(frozen=True, slots=True)
class CommandParameter:
    """A command argument independent of its handler's calling convention."""

    name: str
    annotation: Any
    default: Any = inspect.Parameter.empty


# 标准指令受到 wake_prefix 的制约。
class CommandFilter(HandlerFilter):
    """标准指令过滤器"""

    def __init__(
        self,
        command_name: str,
        alias: set | None = None,
        handler_md: StarHandlerMetadata | None = None,
        parent_command_names: list[str] | None = None,
        *,
        parameters: Iterable[CommandParameter] | None = None,
    ) -> None:
        self.command_name = command_name
        self.alias = alias if alias else set()
        self._original_command_name = command_name
        self.parent_command_names = (
            parent_command_names if parent_command_names is not None else [""]
        )
        if handler_md is not None:
            self.init_handler_md(handler_md, parameters=parameters)
        self.custom_filter_list: list[CustomFilter] = []

        # Cache for complete command names list
        self._cmpl_cmd_names: list | None = None

    def print_types(self):
        parts = []
        for k, v in self.handler_params.items():
            if isinstance(v, type):
                parts.append(f"{k}({v.__name__}),")
            elif isinstance(v, types.UnionType) or typing.get_origin(v) is typing.Union:
                parts.append(f"{k}({v}),")
            else:
                parts.append(f"{k}({type(v).__name__})={v},")
        result = "".join(parts).rstrip(",")
        return result

    def init_handler_md(
        self,
        handle_md: StarHandlerMetadata,
        *,
        parameters: Iterable[CommandParameter] | None = None,
    ) -> None:
        """Bind the command once, before any events are matched.

        Args:
            handle_md: Owning Core handler.
            parameters: Explicit arguments in command order, including an empty
                sequence for a zero-argument command. Only native handlers omit
                this and expose their arguments after self and event.
        """
        self.handler_md = handle_md
        if parameters is None:
            signature = inspect.signature(handle_md.handler, eval_str=True)
            parameters = (
                CommandParameter(p.name, p.annotation, p.default)
                for p in list(signature.parameters.values())[2:]
            )
        # Keep the type-or-default mapping used by command help and conversion.
        self.handler_params = {
            param.name: param.annotation
            if param.default is inspect.Parameter.empty
            else param.default
            for param in parameters
        }

    def get_handler_md(self) -> StarHandlerMetadata:
        return self.handler_md

    def add_custom_filter(self, custom_filter: CustomFilter) -> None:
        self.custom_filter_list.append(custom_filter)

    def custom_filter_ok(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        for custom_filter in self.custom_filter_list:
            if not custom_filter.filter(event, cfg):
                return False
        return True

    def validate_and_convert_params(
        self,
        params: list[Any],
        param_type: dict[str, type],
        locale: str = "zh-CN",
    ) -> dict[str, Any]:
        """Convert command arguments and localize validation errors.

        Args:
            params: Raw command arguments.
            param_type: Parameter types or default values.
            locale: Bot reply language for validation errors.

        Returns:
            Converted arguments keyed by parameter name.

        Raises:
            ValueError: An argument is missing, invalid, or incorrectly declared.
        """
        result = {}
        param_items = list(param_type.items())
        for i, (param_name, param_type_or_default_val) in enumerate(param_items):
            is_greedy = param_type_or_default_val is GreedyStr

            if is_greedy:
                # GreedyStr 必须是最后一个参数
                if i != len(param_items) - 1:
                    raise ValueError(
                        translate("greedy_param_not_last", locale, name=param_name),
                    )

                # 将剩余的所有部分合并成一个字符串
                remaining_params = params[i:]
                result[param_name] = " ".join(remaining_params)
                break
            # 没有 GreedyStr 的情况
            if i >= len(params):
                if (
                    isinstance(param_type_or_default_val, type | types.UnionType)
                    or typing.get_origin(param_type_or_default_val) is typing.Union
                    or param_type_or_default_val is inspect.Parameter.empty
                ):
                    # 是类型
                    raise ValueError(
                        translate(
                            "missing_required_param", locale, params=self.print_types()
                        ),
                    )
                # 是默认值
                result[param_name] = param_type_or_default_val
            else:
                # 尝试强制转换
                try:
                    if param_type_or_default_val is None:
                        if params[i].isdigit():
                            result[param_name] = int(params[i])
                        else:
                            result[param_name] = params[i]
                    elif isinstance(param_type_or_default_val, str):
                        # 如果 param_type_or_default_val 是字符串，直接赋值
                        result[param_name] = params[i]
                    elif param_type_or_default_val is bool or isinstance(
                        param_type_or_default_val, bool
                    ):
                        # 处理布尔类型
                        lower_param = str(params[i]).lower()
                        if lower_param in ["true", "yes", "1"]:
                            result[param_name] = True
                        elif lower_param in ["false", "no", "0"]:
                            result[param_name] = False
                        else:
                            raise ValueError(
                                translate(
                                    "invalid_boolean_param", locale, name=param_name
                                ),
                            )
                    elif isinstance(param_type_or_default_val, int):
                        result[param_name] = int(params[i])
                    elif isinstance(param_type_or_default_val, float):
                        result[param_name] = float(params[i])
                    else:
                        origin = typing.get_origin(param_type_or_default_val)
                        if origin in (typing.Union, types.UnionType):
                            # 注解是联合类型
                            # NOTE: 目前没有处理联合类型嵌套相关的注解写法
                            nn_types = unwrap_optional(param_type_or_default_val)
                            if len(nn_types) == 1:
                                # 只有一个非 NoneType 类型
                                result[param_name] = nn_types[0](params[i])
                            else:
                                # 没有或者有多个非 NoneType 类型，这里我们暂时直接赋值为原始值。
                                # NOTE: 目前还没有做类型校验
                                result[param_name] = params[i]
                        else:
                            result[param_name] = param_type_or_default_val(params[i])
                except ValueError:
                    raise ValueError(
                        translate(
                            "invalid_param_type",
                            locale,
                            name=param_name,
                            params=self.print_types(),
                        ),
                    )
        return result

    def get_complete_command_names(self):
        if self._cmpl_cmd_names is not None:
            return self._cmpl_cmd_names
        self._cmpl_cmd_names = [
            f"{parent} {cmd}" if parent else cmd
            for cmd in [self.command_name] + list(self.alias)
            for parent in self.parent_command_names or [""]
        ]
        return self._cmpl_cmd_names

    def equals(self, message_str: str) -> bool:
        for full_cmd in self.get_complete_command_names():
            if message_str == full_cmd:
                return True
        return False

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        if not event.is_at_or_wake_command:
            return False

        if not self.custom_filter_ok(event, cfg):
            return False

        # 检查是否以指令开头
        message_str = re.sub(r"\s+", " ", event.get_message_str().strip())
        ok = False
        # Try the longest name first so that when several complete command names
        # share a prefix (e.g. an alias "show" and "show all"), the most specific
        # one wins and the match is stable. get_complete_command_names() is built
        # from a set, so its own order is not deterministic; sort here rather than
        # there because other callers rely on [0] being the primary command name.
        for full_cmd in sorted(
            self.get_complete_command_names(), key=lambda name: (-len(name), name)
        ):
            if message_str.startswith(f"{full_cmd} ") or message_str == full_cmd:
                ok = True
                message_str = message_str[len(full_cmd) :].strip()
                break
        if not ok:
            return False

        # 分割为列表
        ls = message_str.split(" ")
        # 去除空字符串
        ls = [param for param in ls if param]
        params = {}
        try:
            params = self.validate_and_convert_params(
                ls, self.handler_params, locale=get_config_locale(cfg)
            )
        except ValueError as e:
            raise e

        event.set_extra("parsed_params", params)

        return True
