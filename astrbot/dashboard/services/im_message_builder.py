"""Build IM message chains from OpenAPI message payloads.

The WebChat message-part format only covers plain text, attachments, replies
and button interactions.  The public IM endpoint targets arbitrary platform
adapters, so it accepts the full set of outbound message components in
addition to the legacy WebChat parts.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import Any

from astrbot.core.db.po import Attachment
from astrbot.core.message import components as Comp
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.button_interaction import decode_button_callback_async

AttachmentGetter = Callable[[str], Awaitable[Attachment | None]]

_SUPPORTED_PART_TYPE_LABELS = (
    "plain (alias: text)",
    "image",
    "record (alias: audio)",
    "video",
    "file",
    "reply",
    "button_interaction",
    "at",
    "at_all",
    "face",
    "node",
    "nodes",
    "poke",
    "json",
    "actionrow",
    "button",
    "share",
    "location",
    "music",
    "contact",
    "forward",
    "rps",
    "dice",
    "shake",
)

_TYPE_ALIASES = {
    "text": "plain",
    "audio": "record",
}
_MARKUP_UNSAFE_CHARS = frozenset("\"'<>&")
_SUPPORTED_KINDS = frozenset(
    {
        "plain",
        "image",
        "record",
        "video",
        "file",
        "reply",
        "buttoninteraction",
        "at",
        "atall",
        "face",
        "node",
        "nodes",
        "poke",
        "json",
        "actionrow",
        "button",
        "share",
        "location",
        "music",
        "contact",
        "forward",
        "rps",
        "dice",
        "shake",
    }
)
_MEDIA_PART_TYPES = frozenset({"image", "record", "video", "file"})


def _normalize_part_type(value: Any) -> str:
    """Normalize a part type to its canonical comparison key.

    Args:
        value: Raw ``type`` value from the payload.

    Returns:
        Canonical lowercase key, or an empty string for non-string values.
    """
    if not isinstance(value, str):
        return ""
    key = re.sub(r"[^a-z0-9]", "", value.lower())
    return _TYPE_ALIASES.get(key, key)


def _safe_display_filename(filename: Any) -> str:
    """Return a safe display basename for attachment payloads.

    Args:
        filename: Candidate filename from the request payload.

    Returns:
        Sanitized basename, or an empty string when unusable.
    """
    if not isinstance(filename, str) or not filename:
        return ""
    basename = (
        PurePosixPath(filename.replace("\\", "/")).name.replace("\x00", "").strip()
    )
    return "" if basename in {"", ".", ".."} else basename


def _require_markup_safe(value: Any, label: str) -> str:
    """Validate values that adapters may interpolate into markup attributes.

    Args:
        value: Raw field value.
        label: Human-readable field label for error messages.

    Returns:
        The value coerced to a string.

    Raises:
        ValueError: If the value contains markup-breaking or control characters.
    """
    text = str(value)
    if any(ch in _MARKUP_UNSAFE_CHARS or ord(ch) < 32 for ch in text):
        raise ValueError(f"{label} contains unsupported characters")
    return text


def _component_subtype(fields: dict[str, Any], default: str) -> str:
    """Resolve a wrapped component's serialized subtype.

    Args:
        fields: Component fields, possibly from an unwrapped ``toDict()`` payload.
        default: Fallback subtype when none is provided.

    Returns:
        The subtype string.
    """
    for key in ("_type", "type", "platform"):
        value = fields.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return default


def _require_value(fields: dict[str, Any], key: str, part_type: str) -> Any:
    value = fields.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"{part_type} missing {key}")
    return value


def _require_http_url(fields: dict[str, Any], part_type: str) -> str:
    url = _require_value(fields, "url", part_type)
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValueError(f"{part_type} url must start with http:// or https://")
    return url


def _build_button(raw_button: Any, row_index: int, button_index: int) -> Comp.Button:
    if not isinstance(raw_button, dict):
        raise ValueError(f"actionrow part buttons[{button_index}] must be an object")
    button_fields = dict(raw_button)
    button_type = _normalize_part_type(button_fields.pop("type", None))
    nested = button_fields.pop("data", None)
    if not button_fields and isinstance(nested, dict) and button_type in {"", "button"}:
        button_fields = dict(nested)
    try:
        return Comp.Button(**button_fields)
    except ValueError as exc:
        raise ValueError(
            f"invalid actionrow part buttons[{button_index}] at row {row_index}: {exc}"
        ) from exc


def _build_action_row(fields: dict[str, Any], part_index: int) -> Comp.ActionRow:
    raw_buttons = fields.get("buttons")
    if not isinstance(raw_buttons, list) or not raw_buttons:
        raise ValueError(
            f"message part #{part_index} (actionrow) requires a non-empty buttons array"
        )
    buttons = [
        _build_button(raw_button, part_index, button_index)
        for button_index, raw_button in enumerate(raw_buttons)
    ]
    button_ids = [button.id for button in buttons]
    if len(button_ids) != len(set(button_ids)):
        raise ValueError(
            f"message part #{part_index} (actionrow) contains duplicate button ids"
        )
    kwargs: dict[str, Any] = {"buttons": buttons}
    fallback_text = fields.get("fallback_text")
    if fallback_text is not None:
        if not isinstance(fallback_text, str):
            raise ValueError("actionrow part fallback_text must be a string")
        kwargs["fallback_text"] = fallback_text
    action_timeout = fields.get("action_timeout")
    if action_timeout is not None:
        try:
            kwargs["action_timeout"] = float(action_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("actionrow part action_timeout must be a number") from exc
    try:
        return Comp.ActionRow(**kwargs)
    except ValueError as exc:
        raise ValueError(f"invalid actionrow part: {exc}") from exc


async def _build_media_component(
    part_type: str,
    fields: dict[str, Any],
    part_index: int,
    get_attachment_by_id: AttachmentGetter,
) -> Comp.BaseMessageComponent:
    attachment_id = fields.get("attachment_id")
    if not attachment_id:
        raise ValueError(
            f"message part #{part_index} ({part_type}) requires attachment_id; "
            "upload files through POST /api/v1/file first"
        )
    attachment = await get_attachment_by_id(str(attachment_id))
    if not attachment:
        raise ValueError(f"attachment not found: {attachment_id}")
    attachment_path = Path(attachment.path)
    if not attachment_path.exists():
        raise ValueError(f"file not found: {attachment_path}")
    file_path_str = str(attachment_path.resolve())
    if part_type == "image":
        return Comp.Image.fromFileSystem(file_path_str)
    if part_type == "record":
        return Comp.Record.fromFileSystem(file_path_str)
    if part_type == "video":
        return Comp.Video.fromFileSystem(file_path_str)
    display_name = (
        _safe_display_filename(fields.get("filename")) or attachment_path.name
    )
    return Comp.File(name=display_name, file=file_path_str)


async def _build_node(
    fields: dict[str, Any],
    part_index: int,
    get_attachment_by_id: AttachmentGetter,
) -> Comp.Node:
    raw_content = fields.get("content")
    if not isinstance(raw_content, list) or not raw_content:
        raise ValueError(
            f"message part #{part_index} (node) requires a non-empty content array"
        )
    content, has_content = await _build_parts(raw_content, get_attachment_by_id)
    if not content or not has_content:
        raise ValueError(
            f"message part #{part_index} (node) content has no sendable components"
        )
    node_name = fields.get("name") or fields.get("nickname") or ""
    node_uin = fields.get("uin", fields.get("user_id", "0")) or "0"
    kwargs: dict[str, Any] = {
        "content": content,
        "name": _require_markup_safe(
            node_name, f"message part #{part_index} (node) name"
        ),
        "uin": _require_markup_safe(node_uin, f"message part #{part_index} (node) uin"),
    }
    if fields.get("id") is not None:
        kwargs["id"] = fields["id"]
    if fields.get("time") is not None:
        kwargs["time"] = fields["time"]
    if fields.get("seq") is not None:
        kwargs["seq"] = fields["seq"]
    return Comp.Node(**kwargs)


async def _build_component(
    kind: str,
    fields: dict[str, Any],
    part_index: int,
    get_attachment_by_id: AttachmentGetter,
) -> Comp.BaseMessageComponent | None:
    label = f"message part #{part_index} ({kind})"

    if kind == "plain":
        text = fields.get("text")
        if not isinstance(text, str):
            raise ValueError(f"{label} missing text")
        if not text:
            return None
        return Comp.Plain(text=text)

    if kind == "reply":
        message_id = fields.get("message_id", fields.get("id"))
        if message_id is None:
            raise ValueError(f"{label} missing message_id")
        selected_text = str(
            fields.get("selected_text", fields.get("message_str", "")) or ""
        )
        kwargs: dict[str, Any] = {
            "id": str(message_id),
            "message_str": selected_text,
            "chain": [Comp.Plain(text=selected_text)] if selected_text else [],
        }
        for key in ("sender_id", "sender_nickname", "time"):
            if fields.get(key) is not None:
                kwargs[key] = fields[key]
        return Comp.Reply(**kwargs)

    if kind == "buttoninteraction":
        callback_payload = fields.get("callback_data")
        if not isinstance(callback_payload, str):
            raise ValueError(f"{label} missing callback_data")
        try:
            action_id, data = await decode_button_callback_async(
                callback_payload, allow_expired=True
            )
        except ValueError as exc:
            raise ValueError(f"{label} invalid callback_data: {exc}") from exc
        source_message_id = fields.get("source_message_id")
        return Comp.ButtonInteraction(
            action_id=action_id,
            data=data,
            interaction_id=str(fields.get("interaction_id") or uuid.uuid4().hex),
            source_message_id=(
                str(source_message_id) if source_message_id is not None else None
            ),
            callback_data=callback_payload,
        )

    if kind in _MEDIA_PART_TYPES:
        return await _build_media_component(
            kind, fields, part_index, get_attachment_by_id
        )

    if kind == "at":
        qq = _require_value(fields, "qq", label)
        return Comp.At(
            qq=_require_markup_safe(qq, f"{label} qq"),
            name=_require_markup_safe(fields.get("name") or "", f"{label} name"),
        )

    if kind == "atall":
        return Comp.AtAll()

    if kind == "face":
        face_id = _require_value(fields, "id", label)
        try:
            return Comp.Face(id=int(face_id))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} id must be an integer") from exc

    if kind == "poke":
        poke_type = fields.get("poke_type")
        if poke_type is None:
            poke_type = _component_subtype(fields, "126")
        target_id = fields.get("id", fields.get("qq"))
        kwargs = {"poke_type": poke_type}
        if target_id is not None:
            kwargs["id"] = target_id
            kwargs["qq"] = target_id
        if poke_type in (None, ""):
            poke_type = "126"
        component = Comp.Poke(**kwargs)
        if str(poke_type) not in ("poke", "Poke", "126"):
            # Pydantic ignores leading-underscore arguments, so keep the
            # serialized subtype reachable by adapters and toDict().
            component.__dict__["_type"] = str(poke_type)
        return component

    if kind == "json":
        data = fields.get("data")
        if data is None:
            raise ValueError(f"{label} missing data")
        try:
            return Comp.Json(data=data)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid json part data: {exc}") from exc

    if kind == "share":
        url = _require_http_url(fields, label)
        title = _require_value(fields, "title", label)
        return Comp.Share(
            url=url,
            title=str(title),
            content=str(fields.get("content") or ""),
            image=str(fields.get("image") or ""),
        )

    if kind == "location":
        lat = _require_value(fields, "lat", label)
        lon = _require_value(fields, "lon", label)
        try:
            return Comp.Location(
                lat=float(lat),
                lon=float(lon),
                title=str(fields.get("title") or ""),
                content=str(fields.get("content") or ""),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} lat/lon must be numbers") from exc

    if kind == "music":
        music_type = _component_subtype(fields, "custom")
        component = Comp.Music(
            _type=music_type,
            id=fields.get("id"),
            url=str(fields.get("url") or ""),
            audio=str(fields.get("audio") or ""),
            title=str(fields.get("title") or ""),
            content=str(fields.get("content") or ""),
            image=str(fields.get("image") or ""),
        )
        component.__dict__["_type"] = music_type
        return component

    if kind == "contact":
        contact_type = _component_subtype(fields, "qq")
        contact_id = fields.get("id")
        try:
            contact_id = int(contact_id) if contact_id is not None else 0
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} id must be an integer") from exc
        component = Comp.Contact(_type=contact_type, id=contact_id)
        component.__dict__["_type"] = contact_type
        return component

    if kind == "node":
        return await _build_node(fields, part_index, get_attachment_by_id)

    if kind == "nodes":
        raw_nodes = fields.get("nodes")
        if not isinstance(raw_nodes, list) or not raw_nodes:
            raise ValueError(f"{label} requires a non-empty nodes array")
        nodes: list[Comp.Node] = []
        for node_index, raw_node in enumerate(raw_nodes):
            if not isinstance(raw_node, dict):
                raise ValueError(f"{label} nodes[{node_index}] must be an object")
            node_fields = dict(raw_node)
            node_fields.pop("type", None)
            nested = node_fields.pop("data", None)
            if not node_fields and isinstance(nested, dict):
                node_fields = dict(nested)
            try:
                node = await _build_node(node_fields, part_index, get_attachment_by_id)
            except ValueError as exc:
                raise ValueError(f"{label} nodes[{node_index}]: {exc}") from exc
            nodes.append(node)
        return Comp.Nodes(nodes=nodes)

    if kind == "forward":
        forward_id = _require_value(fields, "id", label)
        return Comp.Forward(id=str(forward_id))

    if kind == "rps":
        return Comp.RPS()

    if kind == "dice":
        return Comp.Dice()

    if kind == "shake":
        return Comp.Shake()

    if kind == "actionrow":
        return _build_action_row(fields, part_index)

    if kind == "button":
        return Comp.ActionRow(buttons=[_build_button(fields, part_index, 0)])

    raise ValueError(f"{label} has unsupported type")


async def _build_parts(
    message_payload: list[Any],
    get_attachment_by_id: AttachmentGetter,
) -> tuple[list[Comp.BaseMessageComponent], bool]:
    components: list[Comp.BaseMessageComponent] = []
    has_content = False
    for part_index, part in enumerate(message_payload):
        if not isinstance(part, dict):
            raise ValueError(f"message part #{part_index} must be an object")
        raw_type = part.get("type")
        kind = _normalize_part_type(raw_type)
        if not kind:
            raise ValueError(f"message part #{part_index} missing type")
        if kind not in _SUPPORTED_KINDS:
            raise ValueError(
                f"message part #{part_index} has unsupported type: {raw_type!r}. "
                f"Supported types: {', '.join(_SUPPORTED_PART_TYPE_LABELS)}"
            )
        fields = dict(part)
        fields.pop("type", None)
        nested_data = fields.get("data")
        if set(fields.keys()) == {"data"} and isinstance(nested_data, dict):
            if kind != "json":
                fields = dict(nested_data)
            elif set(nested_data.keys()) == {"data"} and isinstance(
                nested_data["data"], dict
            ):
                # Unwrap BaseMessageComponent.toDict() for Json components.
                fields = {"data": nested_data["data"]}
        try:
            component = await _build_component(
                kind, fields, part_index, get_attachment_by_id
            )
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                f"invalid message part #{part_index} ({kind}): {exc}"
            ) from exc
        if component is None:
            continue
        components.append(component)
        if not isinstance(component, Comp.Reply):
            has_content = True
    return components, has_content


async def build_im_message_chain_from_payload(
    message_payload: str | list,
    *,
    get_attachment_by_id: AttachmentGetter,
    platform_name: str | None = None,
) -> MessageChain:
    """Build a MessageChain for the public IM message endpoint.

    Args:
        message_payload: A plain string or a list of message parts.  Each part
            may use the flat shape (``{"type": "at", "qq": "123"}``) or the
            component ``toDict`` shape (``{"type": "at", "data": {...}}``).
        get_attachment_by_id: Resolver for uploaded attachment IDs.
        platform_name: Optional target platform adapter name for clearer errors.

    Returns:
        The parsed message chain.

    Raises:
        ValueError: If the payload is invalid or contains no sendable content.
    """
    if isinstance(message_payload, str):
        text = message_payload.strip()
        if not text:
            raise ValueError("Message content is empty")
        return MessageChain(chain=[Comp.Plain(text=text)])

    if not isinstance(message_payload, list):
        raise ValueError("message must be a string or a list of message parts")

    try:
        components, has_content = await _build_parts(
            message_payload, get_attachment_by_id
        )
    except ValueError as exc:
        if platform_name and "has unsupported type" in str(exc):
            raise ValueError(
                f"{exc} (target platform: {platform_name}). Message parts only "
                "cover portable component types; platform-native segments must "
                "be sent through plugins or adapters that support them."
            ) from exc
        raise
    if not components or not has_content:
        raise ValueError("Message content is empty (reply only is not allowed)")
    return MessageChain(chain=components)


__all__ = ["build_im_message_chain_from_payload"]
