"""Build Core handler metadata and Runner callables without publishing them."""

from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from contextlib import aclosing
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from astrbot_sdk.chatui import ViewResult as SDKViewResult
from astrbot_sdk.errors import InvalidRequest
from astrbot_sdk.registration import HandlerKind
from astrbot_sdk.tools import ToolCallContext

from astrbot.core.agent.delta_buffer import DEFAULT_BATCHING, validate_batching
from astrbot.core.star.filter.button_action import ButtonActionFilter
from astrbot.core.star.filter.command import CommandFilter, CommandParameter
from astrbot.core.star.filter.event_message_type import EventMessageType
from astrbot.core.star.filter.ui_action import UIActionFilter
from astrbot.core.star.star_handler import EventType, StarHandlerMetadata

from .convert import apply_sdk_result, to_core_view_result, to_sdk_event
from .hooks import (
    apply_hook_result,
    is_metadata_stage,
    snapshot_stage,
    stage_event_type,
)

if TYPE_CHECKING:
    from astrbot_sdk.runtime.client import HandlerDescriptor

    from .host import PluginHost


_PARAM_TYPES = {"str": str, "int": int, "float": float, "bool": bool}
_MESSAGE_TYPES = {
    "private": EventMessageType.PRIVATE_MESSAGE,
    "group": EventMessageType.GROUP_MESSAGE,
    "other": EventMessageType.OTHER_MESSAGE,
}


def make_tool_stub(host: PluginHost, handler_id: str) -> Any:
    """Build the same executor for static and dynamic tools.

    Args:
        host: Runtime providing the current client and event scope.
        handler_id: Tool implementation on the Runner.

    Returns:
        An asynchronous Core tool handler.
    """

    async def stub(event, **kwargs):
        client = host.client()
        sdk_event = None
        if isinstance(getattr(event, "unified_msg_origin", None), str):
            sdk_event = to_sdk_event(event, asset_store=host.assets)
        with host.event_scope(event, sdk_event) as source:
            call = ToolCallContext(
                id=f"call_{uuid4().hex[:12]}",
                umo=source.umo if source is not None else None,
                event=source,
            )
            result = await client.invoke_tool(handler_id, call, kwargs)
            return (
                to_core_view_result(result)
                if isinstance(result, SDKViewResult)
                else result
            )

    return stub


def _make_hook_stub(host: PluginHost, handler_id: str, stage: str) -> Any:
    """Marshal a hook snapshot, then apply authorized writes to Core objects."""

    async def stub(event, *args):
        client = host.client()
        if stage == "llm_chunk":
            (chunks,) = args
            sdk_event = to_sdk_event(event, asset_store=host.assets)
            with host.event_scope(event, sdk_event) as source:
                async with host.llm_requests.stream_scope(chunks) as payload:
                    # One event snapshot per stream. Observers cannot edit the output.
                    await client.invoke_hook(handler_id, source, stage, payload)
            return
        if stage == "llm_request":
            (request,) = args
            sdk_event = to_sdk_event(event, asset_store=host.assets)
            with (
                host.event_scope(event, sdk_event) as source,
                host.llm_requests.scope(event, request) as payload,
            ):
                result = await client.invoke_hook(handler_id, source, stage, payload)
            if writes := result.get("writes"):
                host.authorize("llm.modify")
                with host.assets.call_scope(event):
                    await host.llm_requests.apply(request, writes)
            return
        if is_metadata_stage(stage):
            # Plugin lifecycle hooks receive metadata instead of an event.
            payload = snapshot_stage(stage, None, (event,))
            sdk_event = None
        else:
            payload = snapshot_stage(stage, event, args, store=host.assets)
            sdk_event = to_sdk_event(event, asset_store=host.assets)
        with host.event_scope(event, sdk_event) as source:
            result = await client.invoke_hook(handler_id, source, stage, payload)
        with host.assets.call_scope(event, result=True):
            await apply_hook_result(
                stage,
                event,
                args,
                result,
                authorize=host.authorize,
                store=host.assets,
                logger=host.logger,
            )

    return stub


def _make_message_stub(
    host: PluginHost, handler_id: str, command_path: str | None
) -> Any:
    """Invoke a message or command and keep its event alive through the last yield."""

    async def stub(event, **kwargs):
        client = host.client()
        if command_path is None:
            kwargs = {}
        sdk_event = to_sdk_event(
            event,
            command_path=command_path,
            arguments=kwargs,
            asset_store=host.assets,
        )
        with host.event_scope(event, sdk_event) as source:
            async with aclosing(client.invoke(handler_id, source, **kwargs)) as results:
                async for result in results:
                    if isinstance(result, SDKViewResult):
                        yield to_core_view_result(result)
                        continue
                    if result is not None:
                        with host.assets.call_scope(event, result=True):
                            await host.assets.prepare_references(result)
                            apply_sdk_result(
                                event, result, resolve_asset=host.assets.resolve_result
                            )
                    yield

    return stub


def _command_parameters(entries: list[Any]) -> list[CommandParameter]:
    """Decode command arguments without evaluating Runner-supplied annotations.

    Args:
        entries: Ordered parameter declarations from the handshake.

    Returns:
        Core command parameters, including explicit falsy defaults.

    Raises:
        InvalidRequest: The declarations are invalid or ambiguous.
    """
    if not isinstance(entries, list):
        raise InvalidRequest("Command parameters must be a list")
    parameters = []
    names = {"self", "event", "handler", "handler_id"}
    has_default = False
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise InvalidRequest("Invalid command parameter declaration")
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not name.isidentifier()
            or keyword.iskeyword(name)
            or name in names
        ):
            raise InvalidRequest(f"Invalid or duplicate command parameter: {name!r}")
        names.add(name)
        kind = entry.get("type")
        required = entry.get("required", True)
        default = entry.get("default")
        if (
            not isinstance(kind, str)
            or kind not in _PARAM_TYPES
            or not isinstance(required, bool)
        ):
            raise InvalidRequest(f"Invalid declaration for command parameter {name!r}")
        annotation = _PARAM_TYPES[kind]
        if required:
            if has_default or default is not None:
                raise InvalidRequest(f"Invalid required command parameter {name!r}")
            parameters.append(CommandParameter(name, annotation))
        else:
            if type(default) is not annotation:
                raise InvalidRequest(f"Invalid default for command parameter {name!r}")
            has_default = True
            parameters.append(CommandParameter(name, annotation, default))
    return parameters


def _set_message_filters(
    descriptor: HandlerDescriptor, handler: StarHandlerMetadata
) -> None:
    """Translate a Runner declaration into Core message filters.

    Args:
        descriptor: Registration from the Runner handshake.
        handler: Unpublished Core metadata.

    Raises:
        InvalidRequest: The filter or command declaration is invalid.
    """
    details = descriptor.details
    if descriptor.kind is HandlerKind.BUTTON_ACTION:
        handler.event_filters.append(ButtonActionFilter(details.get("action_id")))
        return
    if descriptor.kind is HandlerKind.UI_ACTION:
        handler.event_filters.append(UIActionFilter(details.get("action_id")))
        return

    for field in ("message_types", "platforms", "roles", "aliases"):
        values = details.get(field, [])
        if not isinstance(values, list) or not all(
            isinstance(v, str) and v.strip() for v in values
        ):
            raise InvalidRequest(f"Invalid {field} for handler {descriptor.id!r}")

    types = EventMessageType(0)
    for value in details.get("message_types", []):
        if value not in _MESSAGE_TYPES:
            raise InvalidRequest(f"Unknown message type: {value!r}")
        types |= _MESSAGE_TYPES[value]

    command = None
    if descriptor.kind is HandlerKind.COMMAND:
        parent, _, name = details["path"].rpartition(" ")
        aliases = set()
        for alias in details.get("aliases", []):
            alias_parent, _, leaf = alias.rpartition(" ")
            if alias_parent != parent or alias != " ".join(alias.split()):
                raise InvalidRequest(
                    f"alias {alias!r} must share the parent path of {details['path']!r}",
                )
            aliases.add(leaf)
        command = CommandFilter(
            name,
            aliases,
            handler,
            parent_command_names=[parent],
            parameters=_command_parameters(details.get("params", [])),
        )

    try:
        regex = details.get("regex") if command is None else None
        handler.add_message_filters(
            message_types=types or (None if command else EventMessageType.ALL),
            platforms=frozenset(details.get("platforms", [])) or None,
            roles=frozenset(details.get("roles", [])),
            regex=re.compile(regex, details.get("regex_flags", 0)) if regex else None,
            command=command,
        )
    except (TypeError, ValueError, re.error) as exc:
        raise InvalidRequest(
            f"Invalid filters for handler {descriptor.id!r}: {exc}"
        ) from exc


def build_handler(
    host: PluginHost, descriptor: HandlerDescriptor
) -> StarHandlerMetadata:
    """Construct a callable and its filters without mutating the Core registries.

    Args:
        host: Runtime providing the current client and event scope.
        descriptor: Handler declared in the Runner handshake.

    Returns:
        A handler ready to publish in the Core pipeline.

    Raises:
        InvalidRequest: The declaration cannot map to a Core handler.
    """
    kind = descriptor.kind
    name = descriptor.id
    if kind is HandlerKind.TOOL:
        name = descriptor.details.get("name")
        if not isinstance(name, str) or not name:
            raise InvalidRequest(f"tool handler {descriptor.id} has no name")
        event_type = EventType.OnCallingFuncToolEvent
        stub = make_tool_stub(host, descriptor.id)
    elif kind.value.startswith("hook."):
        # Never let the details select a stage different from the authorized kind.
        stage = kind.value.removeprefix("hook.")
        if descriptor.details.get("stage") != stage:
            raise InvalidRequest(f"Hook stage does not match {kind.value}")
        event_type = stage_event_type(stage)
        stub = _make_hook_stub(host, descriptor.id, stage)
    elif kind in (
        HandlerKind.COMMAND,
        HandlerKind.MESSAGE,
        HandlerKind.UI_ACTION,
        HandlerKind.BUTTON_ACTION,
    ):
        path = None
        if kind is HandlerKind.COMMAND:
            path = descriptor.details.get("path")
            if not isinstance(path, str) or not path or path != " ".join(path.split()):
                raise InvalidRequest(
                    f"command handler {descriptor.id} has an invalid path"
                )
        event_type = EventType.AdapterMessageEvent
        stub = _make_message_stub(host, descriptor.id, path)
    else:
        raise InvalidRequest(f"Unknown handler kind: {kind.value}")

    handler = StarHandlerMetadata.create(
        event_type,
        stub,
        module_path=host.module_path,
        handler_id=descriptor.id,
        name=name,
        desc=descriptor.description or "",
        extras={"priority": descriptor.priority},
    )
    if event_type is EventType.AdapterMessageEvent:
        _set_message_filters(descriptor, handler)
    elif event_type is EventType.OnLLMChunkEvent:
        try:
            handler.extras_configs["batching"] = validate_batching(
                descriptor.details.get("batching", DEFAULT_BATCHING)
            )
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
    return handler
