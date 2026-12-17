from __future__ import annotations

import base64
import mimetypes
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from astrbot_sdk.assets import AssetRef
from astrbot_sdk.chatui import ViewResult as SDKViewResult
from astrbot_sdk.context import PluginInfo, PluginRuntimeKind
from astrbot_sdk.errors import InvalidRequest
from astrbot_sdk.events import (
    UMO,
    CommandInvocation,
    IncomingMessage,
    MessageEvent,
    MessageType,
    PlatformInfo,
    Sender,
    SenderRole,
)
from astrbot_sdk.message_components import (
    ActionRow,
    At,
    AtAll,
    Button,
    ButtonInteraction,
    ButtonStyle,
    CallbackAction,
    Face,
    File,
    Forward,
    Image,
    Node,
    Nodes,
    Plain,
    Record,
    Reply,
    UIInteraction,
    UnknownSegment,
    UrlAction,
    Video,
    ViewContext,
)
from astrbot_sdk.messages import MessageChain
from astrbot_sdk.results import EventResult, MessageResult, Propagation

from astrbot.core.message import components as core_comp
from astrbot.core.message.interactive_ui import ViewResult
from astrbot.core.message.message_event_result import MessageEventResult
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType as CoreMessageType
from astrbot.core.star.star import StarMetadata

SDK_EVENT_EXTRA_KEY = "_sdk_event_extra"
_MAX_CHAIN_DEPTH = 8

_SDK_TO_CORE_MESSAGE_TYPE = {
    MessageType.PRIVATE: CoreMessageType.FRIEND_MESSAGE,
    MessageType.GROUP: CoreMessageType.GROUP_MESSAGE,
    MessageType.OTHER: CoreMessageType.OTHER_MESSAGE,
}
_CORE_TO_SDK_MESSAGE_TYPE = {
    value: key for key, value in _SDK_TO_CORE_MESSAGE_TYPE.items()
}


def to_sdk_plugin_info(metadata: StarMetadata) -> PluginInfo:
    """Build the same plugin snapshot for inspection and lifecycle hooks.

    Args:
        metadata: Core registration of the plugin being described.

    Returns:
        Public plugin information with the same runtime kind as Core.
    """
    return PluginInfo(
        metadata.plugin_id,
        metadata.name or "",
        metadata.version or "",
        PluginRuntimeKind(metadata.runtime_kind),
        author=metadata.author,
        desc=metadata.desc,
        activated=metadata.activated,
    )


def to_core_message_type(message_type: MessageType) -> CoreMessageType:
    """Map an SDK message type onto the core enum."""
    return _SDK_TO_CORE_MESSAGE_TYPE[message_type]


def to_umo_string(umo: UMO) -> str:
    """Serialize an SDK UMO into the core unified_msg_origin string."""
    return f"{umo.platform_id}:{to_core_message_type(umo.message_type).value}:{umo.session_id}"


def _json_safe(value: Any) -> Any:
    """Keep only values that can cross the protocol boundary."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, (list | tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return str(value)


def request_text(text: str) -> str:
    """Hide Core-generated media locations in SDK request text.

    Args:
        text: Prompt, message text or attachment notice produced by Core.

    Returns:
        Text with attachment labels in place of private paths and URLs.
    """
    if "[" not in text:
        return text
    notice = re.fullmatch(
        r"\[((?:(?:Audio|File|Video) Attachment|Image (?:\d+|Attachment))"
        r"(?: in quoted message)?): (?:name .*?, )?(?:original path|path|ref) .*\]",
        text,
        re.DOTALL,
    )
    if notice:
        return f"[{notice[1]}]"
    # format_input_content includes the location after the optional caption.
    return re.sub(
        r"(?m)^(\[(?:image|file)\](?: [^\n]*?)?) (?:/|[A-Za-z]:[\\/]|https?://|file://|data:|base64://)[^\n]*",
        r"\1",
        text,
    )


def _http_source(component: Any) -> str | None:
    """Prefer an existing URL before accessing File.file, which can download it."""
    for field in ("url", "file_" if isinstance(component, core_comp.File) else "file"):
        candidate = getattr(component, field, None)
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            return candidate
    return None


def _local_media_payload(component: Any) -> tuple[bytes, str | None] | None:
    """Read a local media component's bytes for asset registration.

    Args:
        component: Core media component (Image/Record/Video/File).

    Returns:
        ``(data, filename)`` when the component points at a readable local
        file or carries ``base64://`` content, else None.
    """
    candidates = (
        getattr(component, "file", None),
        getattr(component, "url", None),
        getattr(component, "path", None),
    )
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.startswith("base64://"):
            try:
                return base64.b64decode(candidate[len("base64://") :]), None
            except Exception:
                continue
        if isinstance(candidate, str | Path) and candidate:
            path = Path(candidate)
            if path.is_file():
                try:
                    return path.read_bytes(), path.name
                except OSError:
                    continue
    return None


def to_sdk_chain(
    components: list,
    *,
    asset_store: Any = None,
    media_event: AstrMessageEvent | None = None,
    _ancestors: tuple[int, ...] = (),
) -> MessageChain:
    """Convert core inbound components into an SDK message chain.

    Args:
        components: Core message components.
        asset_store: Optional AssetStore; local media is registered into it
            and surfaces as an AssetRef the plugin can echo back or download.
        media_event: Event that owns deferred request-hook media, if any.
        _ancestors: Object identities on the current path through quoted and
            forwarded messages, allowing repeated siblings but stopping cycles.

    Returns:
        An immutable snapshot with deeply nested bodies truncated.
    """
    if len(_ancestors) > _MAX_CHAIN_DEPTH:
        return MessageChain()
    segments = []
    for component in components:
        if id(component) in _ancestors:
            continue
        if isinstance(component, core_comp.AtAll):
            segments.append(AtAll())
        elif isinstance(component, core_comp.At):
            segments.append(
                At(user_id=str(component.qq), name=component.name or None),
            )
        elif isinstance(component, core_comp.Plain):
            segments.append(
                Plain(
                    request_text(component.text)
                    if media_event is not None
                    else component.text
                )
            )
        elif isinstance(component, core_comp.Face):
            segments.append(Face(id=int(component.id)))
        elif isinstance(component, core_comp.Forward):
            segments.append(Forward(id=str(component.id)))
        elif isinstance(component, core_comp.Reply):
            segments.append(
                Reply(
                    id=str(component.id),
                    sender_id=str(component.sender_id),
                    sender_name=component.sender_nickname or None,
                    text=(
                        request_text(component.message_str or "")
                        if media_event is not None
                        else component.message_str
                    )
                    or None,
                    chain=to_sdk_chain(
                        component.chain or [],
                        asset_store=asset_store,
                        media_event=media_event,
                        _ancestors=(*_ancestors, id(component)),
                    ).segments,
                ),
            )
        elif isinstance(component, core_comp.Nodes):
            nodes = [
                Node(
                    sender_id=str(getattr(node, "uin", "") or ""),
                    sender_name=getattr(node, "name", "") or None,
                    content=to_sdk_chain(
                        getattr(node, "content", []) or [],
                        asset_store=asset_store,
                        media_event=media_event,
                        _ancestors=(*_ancestors, id(component)),
                    ),
                )
                for node in component.nodes
            ]
            segments.append(Nodes(nodes=nodes))
        elif isinstance(component, core_comp.Node):
            segments.append(
                Node(
                    sender_id=str(component.uin or ""),
                    sender_name=component.name or None,
                    content=to_sdk_chain(
                        component.content or [],
                        asset_store=asset_store,
                        media_event=media_event,
                        _ancestors=(*_ancestors, id(component)),
                    ),
                ),
            )
        elif isinstance(
            component,
            core_comp.Image | core_comp.Record | core_comp.Video | core_comp.File,
        ):
            source: Any = _http_source(component)
            if media_event is not None and asset_store is not None:
                is_file = isinstance(component, core_comp.File)
                for ref in (
                    source,
                    component.file_ if is_file else component.file,
                    component.url,
                    getattr(component, "path", None),
                ):
                    if not ref:
                        continue
                    try:
                        source = asset_store.lazy_media(
                            media_event,
                            ref,
                            filename=component.name if is_file else None,
                            trusted_local=True,
                        )
                        break
                    except (InvalidRequest, OSError, ValueError):
                        source = None
            elif source is None and asset_store is not None:
                payload = _local_media_payload(component)
                if payload is not None:
                    data, filename = payload
                    if isinstance(component, core_comp.File) and component.name:
                        filename = component.name
                    media_type = mimetypes.guess_type(filename)[0] if filename else None
                    try:
                        source = asset_store.put(
                            data,
                            filename=filename,
                            media_type=media_type,
                        )
                    except Exception:
                        source = None
            if source is None:
                # Unreadable local media: keep the segment visible but inert.
                segments.append(
                    UnknownSegment(
                        segment_type=component.type.name,
                        data={"reason": "local media is not supported yet"},
                    ),
                )
                continue
            if isinstance(component, core_comp.Image):
                segments.append(Image(source=source))
            elif isinstance(component, core_comp.Record):
                segments.append(Record(source=source))
            elif isinstance(component, core_comp.Video):
                segments.append(Video(source=source))
            else:
                segments.append(
                    File(
                        source=source,
                        filename=component.name or None,
                    ),
                )
        elif isinstance(component, core_comp.Button):
            action = component.action
            segments.append(
                Button(
                    id=component.id,
                    label=component.label,
                    action=(
                        CallbackAction(action.data)
                        if isinstance(action, core_comp.Button.CallbackAction)
                        else UrlAction(action.url)
                    ),
                    style=ButtonStyle(component.style.value),
                )
            )
        elif isinstance(component, core_comp.ActionRow):
            segments.append(
                ActionRow(
                    buttons=to_sdk_chain(
                        component.buttons,
                        asset_store=asset_store,
                        media_event=media_event,
                        _ancestors=(*_ancestors, id(component)),
                    ).segments,
                    fallback_text=component.fallback_text,
                    action_timeout=component.action_timeout,
                )
            )
        elif isinstance(component, core_comp.ButtonInteraction):
            segments.append(
                ButtonInteraction(
                    action_id=component.action_id,
                    interaction_id=component.interaction_id,
                    data=component.data,
                    source_message_id=component.source_message_id,
                )
            )
        elif isinstance(component, core_comp.UIInteraction):
            segments.append(
                UIInteraction(
                    action_id=component.action_id,
                    interaction_id=component.interaction_id,
                    data=component.data,
                    source_message_id=component.source_message_id,
                    view=ViewContext(
                        id=component.view.id,
                        name=component.view.name,
                        version=component.view.version,
                        revision=component.view.revision,
                        data=component.view.data,
                    ),
                )
            )
        else:
            data = {
                key: _json_safe(value)
                for key, value in vars(component).items()
                if not key.startswith("_")
            }
            segments.append(
                UnknownSegment(
                    segment_type=getattr(
                        component.type,
                        "name",
                        str(type(component).__name__),
                    ),
                    data=data,
                ),
            )
    return MessageChain(*segments)


def to_sdk_event(
    event: AstrMessageEvent,
    *,
    command_path: str | None = None,
    arguments: dict[str, Any] | None = None,
    asset_store: Any = None,
    lazy_media: bool = False,
) -> MessageEvent:
    """Convert a core message event into the immutable SDK event DTO."""
    platform_id, message_type_value, session_id = event.unified_msg_origin.split(
        ":",
        2,
    )
    try:
        sdk_message_type = _CORE_TO_SDK_MESSAGE_TYPE[
            CoreMessageType(message_type_value)
        ]
    except ValueError:
        sdk_message_type = MessageType.OTHER

    command = None
    if command_path is not None:
        command = CommandInvocation(
            path=command_path,
            arguments=arguments or {},
        )

    # AstrMessageEvent has no message_id attribute of its own; the platform
    # message id lives on the wrapped AstrBotMessage.
    message_id = str(getattr(event.message_obj, "message_id", "") or uuid4().hex)
    sent_at = getattr(event.message_obj, "timestamp", None)
    if not isinstance(sent_at, int | float):
        sent_at = event.created_at
    try:
        timestamp = datetime.fromtimestamp(sent_at, UTC)
    except (OSError, OverflowError, ValueError):
        timestamp = datetime.fromtimestamp(event.created_at, UTC)

    return MessageEvent(
        umo=UMO(platform_id, sdk_message_type, session_id),
        message=IncomingMessage(
            id=message_id,
            chain=to_sdk_chain(
                event.get_messages(),
                asset_store=asset_store,
                media_event=event if lazy_media else None,
            ),
            sender=Sender(id=event.get_sender_id(), name=event.get_sender_name()),
            timestamp=timestamp,
            type=_CORE_TO_SDK_MESSAGE_TYPE.get(
                event.get_message_type(), sdk_message_type
            ),
            role=SenderRole.ADMIN if event.role == "admin" else SenderRole.MEMBER,
        ),
        platform=PlatformInfo(
            id=event.get_platform_id(), type=event.get_platform_name()
        ),
        command=command,
        is_wake=event.is_wake,
        _extra={
            "agent_metadata": event.get_extra("agent_metadata", {}) or {},
            **event.get_extra(SDK_EVENT_EXTRA_KEY, {}),
        },
        _message_str=request_text(event.get_message_str())
        if lazy_media
        else event.get_message_str(),
    )


def to_core_chain(
    chain: MessageChain,
    *,
    resolve_asset: Any = None,
    quote_event: AstrMessageEvent | None = None,
) -> list:
    """Convert an SDK outbound chain into core components.

    Args:
        chain: SDK chain to convert.
        resolve_asset: Optional resolver mapping AssetRef to a local file.
        quote_event: Reference this event unless the chain already has a quote.

    Returns:
        Core components ready for delivery.

    Raises:
        ValueError: The chain contains segments the Host cannot send yet.
    """
    components = []
    for segment in chain:
        if isinstance(segment, Plain):
            components.append(core_comp.Plain(segment.text))
        elif isinstance(segment, AtAll):
            components.append(core_comp.AtAll())
        elif isinstance(segment, At):
            components.append(core_comp.At(qq=segment.user_id, name=segment.name or ""))
        elif isinstance(segment, Face):
            components.append(core_comp.Face(id=segment.id))
        elif isinstance(segment, Forward):
            components.append(core_comp.Forward(id=segment.id))
        elif isinstance(segment, Reply):
            # A quote references the original message. Never send its body again.
            components.append(
                core_comp.Reply(
                    id=segment.id,
                    sender_id=segment.sender_id or 0,
                    sender_nickname=segment.sender_name or "",
                    message_str=segment.text or "",
                ),
            )
        elif isinstance(segment, Image | Record | Video | File):
            source = segment.source
            if isinstance(source, AssetRef):
                if resolve_asset is None:
                    raise ValueError(
                        f"{segment.type} references an asset without a resolver",
                    )
                path = str(resolve_asset(source))
                if isinstance(segment, Image):
                    components.append(core_comp.Image.fromFileSystem(path))
                elif isinstance(segment, Record):
                    components.append(core_comp.Record.fromFileSystem(path))
                elif isinstance(segment, Video):
                    components.append(core_comp.Video.fromFileSystem(path))
                else:
                    components.append(
                        core_comp.File(name=segment.filename or "file", file=path),
                    )
            elif isinstance(source, str):
                if isinstance(segment, Image):
                    components.append(core_comp.Image.fromURL(source))
                elif isinstance(segment, Record):
                    components.append(core_comp.Record.fromURL(source))
                elif isinstance(segment, Video):
                    components.append(core_comp.Video.fromURL(source))
                else:
                    components.append(
                        core_comp.File(name=segment.filename or "file", url=source),
                    )
            else:
                raise ValueError(f"unsupported {segment.type} source: {source!r}")
        elif isinstance(segment, Nodes):
            components.append(
                core_comp.Nodes(
                    nodes=[
                        core_comp.Node(
                            content=to_core_chain(
                                MessageChain(*node.content),
                                resolve_asset=resolve_asset,
                            ),
                            name=node.sender_name or "",
                            uin=node.sender_id,
                        )
                        for node in segment.nodes
                    ],
                ),
            )
        elif isinstance(segment, Node):
            components.append(
                core_comp.Node(
                    content=to_core_chain(
                        MessageChain(*segment.content),
                        resolve_asset=resolve_asset,
                    ),
                    name=segment.sender_name or "",
                    uin=segment.sender_id,
                ),
            )
        elif isinstance(segment, Button):
            components.append(
                core_comp.Button(
                    id=segment.id,
                    label=segment.label,
                    style=segment.style.value,
                    action=(
                        core_comp.Button.CallbackAction(data=segment.action.data)
                        if isinstance(segment.action, CallbackAction)
                        else core_comp.Button.UrlAction(url=segment.action.url)
                    ),
                )
            )
        elif isinstance(segment, ActionRow):
            components.append(
                core_comp.ActionRow(
                    buttons=to_core_chain(MessageChain(*segment.buttons)),
                    fallback_text=segment.fallback_text,
                    action_timeout=segment.action_timeout,
                )
            )
        else:
            raise ValueError(f"unsupported outbound segment: {type(segment)!r}")
    if quote_event is not None and not any(
        isinstance(part, core_comp.Reply) for part in components
    ):
        message_id = getattr(quote_event.message_obj, "message_id", None)
        if message_id:
            components.insert(0, core_comp.Reply(id=message_id))
    return components


def _resolve_part_source(source: Any, resolve_asset: Any) -> str:
    """Resolve one content part source into a usable URL or file path."""
    if isinstance(source, AssetRef):
        if resolve_asset is None:
            raise ValueError("content part references an asset without a resolver")
        return str(resolve_asset(source))
    if isinstance(source, str) and source.startswith(("http://", "https://")):
        return source
    raise ValueError("content parts require an AssetRef or HTTP(S) URL")


def to_core_content(content: Any, *, resolve_asset: Any = None) -> Any:
    """Convert SDK message content into the core format (str or part dicts)."""
    if content is None or isinstance(content, str):
        return content
    from astrbot_sdk.conversations import AudioPart, ImagePart, TextPart

    parts = []
    for part in content:
        if isinstance(part, TextPart):
            parts.append({"type": "text", "text": part.text})
        elif isinstance(part, ImagePart):
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": _resolve_part_source(part.source, resolve_asset),
                    },
                },
            )
        elif isinstance(part, AudioPart):
            parts.append(
                {
                    "type": "audio_url",
                    "audio_url": {
                        "url": _resolve_part_source(part.source, resolve_asset),
                    },
                },
            )
        else:
            raise ValueError(f"unsupported content part: {type(part)!r}")
    return parts


def to_core_context_message(message: Any, *, resolve_asset: Any = None) -> dict:
    """Convert an SDK conversation Message into a core context dict."""
    item: dict[str, Any] = {
        "role": message.role,
        "content": to_core_content(message.content, resolve_asset=resolve_asset),
    }
    if message.tool_calls is not None:
        item["tool_calls"] = [dict(call) for call in message.tool_calls]
    if message.tool_call_id is not None:
        item["tool_call_id"] = message.tool_call_id
    return item


def to_core_view_result(result: SDKViewResult) -> ViewResult:
    """Convert an SDK result for Core's existing card delivery and update pipeline.

    Args:
        result: The view requested by the Runner.

    Returns:
        A validated Core view result.
    """
    return ViewResult(
        name=result.name, data=result.data, text=result.text, title=result.title
    )


def apply_sdk_result(
    event: AstrMessageEvent,
    result: EventResult,
    *,
    resolve_asset: Any = None,
) -> None:
    """Apply one SDK handler result onto the core event.

    Args:
        event: Core event being processed.
        result: SDK result produced by the remote handler.
        resolve_asset: Optional resolver mapping AssetRef to a local file.
    """
    if isinstance(result, MessageResult):
        event.set_result(
            MessageEventResult(
                chain=to_core_chain(
                    result.message,
                    resolve_asset=resolve_asset,
                    quote_event=event if result.quote else None,
                ),
            ),
        )
    if result.propagation is Propagation.STOP:
        event.stop_event()
