from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from astrbot import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from .settings import SETTINGS, QuotedMessageParserSettings


def _unwrap_action_response(ret: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(ret, dict):
        return {}
    data = ret.get("data")
    if isinstance(data, dict):
        return data
    return ret


def _is_failed_action_response(ret: dict[str, Any]) -> bool:
    status = ret.get("status")
    if isinstance(status, str) and status.lower() == "failed":
        return True
    retcode = ret.get("retcode")
    if isinstance(retcode, int) and not isinstance(retcode, bool) and retcode != 0:
        return True
    return False


def _has_forward_nodes(ret: dict[str, Any]) -> bool:
    if _is_failed_action_response(ret):
        return False
    data = _unwrap_action_response(ret)
    for key in ("messages", "message", "nodes", "nodeList"):
        nodes = data.get(key)
        if isinstance(nodes, list) and len(nodes) > 0:
            return True
    return False


class CallAction(Protocol):
    def __call__(self, action: str, **params: Any) -> Awaitable[Any] | Any: ...


class OneBotClient:
    def __init__(
        self,
        event: AstrMessageEvent,
        settings: QuotedMessageParserSettings = SETTINGS,
    ):
        self._call_action = self._resolve_call_action(event)
        self._routing_params = self._resolve_routing_params(event)
        self._settings = settings

    @staticmethod
    def _resolve_routing_params(event: AstrMessageEvent) -> dict[str, Any]:
        msg_obj = getattr(event, "message_obj", None)
        self_id = getattr(msg_obj, "self_id", None)
        if self_id is None:
            return {}
        if isinstance(self_id, str):
            stripped = self_id.strip()
            if not stripped or stripped.lower() == "astrbot":
                return {}
            return {"self_id": stripped}
        return {"self_id": self_id}

    @staticmethod
    def _resolve_call_action(event: AstrMessageEvent) -> CallAction | None:
        bot = getattr(event, "bot", None)
        api = getattr(bot, "api", None)
        call_action = getattr(api, "call_action", None)
        if not callable(call_action):
            return None
        return call_action

    async def _call_action_try_params(
        self,
        action: str,
        params_list: list[dict[str, Any]],
        *,
        warn_on_all_failed: bool | None = None,
        result_validator: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any] | None:
        if self._call_action is None:
            return None
        if warn_on_all_failed is None:
            warn_on_all_failed = self._settings.warn_on_action_failure

        last_error: Exception | None = None
        fallback_result: dict[str, Any] | None = None
        for params in params_list:
            call_params = (
                {**self._routing_params, **params}
                if self._routing_params and "self_id" not in params
                else params
            )
            try:
                result = await self._call_action(action, **call_params)
            except TypeError as exc:
                if "self_id" in call_params and "self_id" not in params:
                    try:
                        result = await self._call_action(action, **params)
                    except Exception as retry_exc:
                        last_error = retry_exc
                        logger.debug(
                            "quoted_message_parser: action %s failed (%s)",
                            action,
                            type(retry_exc).__name__,
                        )
                        continue
                else:
                    last_error = exc
                    logger.debug(
                        "quoted_message_parser: action %s failed (%s)",
                        action,
                        type(exc).__name__,
                    )
                    continue
            except Exception as exc:
                last_error = exc
                logger.debug(
                    "quoted_message_parser: action %s failed (%s)",
                    action,
                    type(exc).__name__,
                )
                continue

            if isinstance(result, dict):
                if _is_failed_action_response(result):
                    continue
                if result_validator is None or result_validator(result):
                    return result
                fallback_result = result
        if fallback_result is not None:
            return fallback_result
        if warn_on_all_failed and last_error is not None:
            logger.warning(
                "quoted_message_parser: all attempts failed for action %s (%s)",
                action,
                type(last_error).__name__,
            )
        return None

    async def call(
        self,
        action: str,
        params: dict[str, Any],
        *,
        warn_on_all_failed: bool = False,
        unwrap_data: bool = True,
    ) -> dict[str, Any] | None:
        ret = await self._call_action_try_params(
            action,
            [params],
            warn_on_all_failed=warn_on_all_failed,
        )
        if not unwrap_data:
            return ret
        return _unwrap_action_response(ret)

    async def _call_action_compat(
        self,
        action: str,
        message_id: str | int,
    ) -> dict[str, Any] | None:
        message_id_str = str(message_id).strip()
        if not message_id_str:
            return None

        params_list: list[dict[str, Any]] = [
            {"message_id": message_id_str},
            {"id": message_id_str},
        ]
        if message_id_str.removeprefix("-").isdigit():
            int_id = int(message_id_str)
            params_list.extend([{"message_id": int_id}, {"id": int_id}])
        return await self._call_action_try_params(action, params_list)

    async def get_msg(self, message_id: str | int) -> dict[str, Any] | None:
        return await self._call_action_compat("get_msg", message_id)

    async def get_forward_msg(self, forward_id: str | int) -> dict[str, Any] | None:
        forward_id_str = str(forward_id).strip()
        if not forward_id_str:
            return None

        params_list: list[dict[str, Any]] = []
        if forward_id_str.removeprefix("-").isdigit():
            int_id = int(forward_id_str)
            params_list.extend(
                [
                    {"message_id": int_id},
                    {"id": int_id},
                    {"message_id": forward_id_str},
                    {"id": forward_id_str},
                    {"resid": forward_id_str},
                    {"res_id": forward_id_str},
                ]
            )
        else:
            params_list.extend(
                [
                    {"id": forward_id_str},
                    {"message_id": forward_id_str},
                    {"resid": forward_id_str},
                    {"res_id": forward_id_str},
                ]
            )
        return await self._call_action_try_params(
            "get_forward_msg",
            params_list,
            result_validator=_has_forward_nodes,
        )
