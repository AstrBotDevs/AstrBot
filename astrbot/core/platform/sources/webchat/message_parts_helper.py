import asyncio
import json
import mimetypes
import shutil
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from astrbot.core.db.po import Attachment
from astrbot.core.message import interactive_ui
from astrbot.core.message.components import (
    ActionRow,
    Button,
    ButtonInteraction,
    File,
    Image,
    InteractiveView,
    Json,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.core.message.interactive_ui import ViewError, resolve_view_spec
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.button_interaction import (
    decode_button_callback_async,
    encode_button_callback_async,
)
from astrbot.core.utils.datetime_utils import generate_timestamp_id
from astrbot.core.utils.media_utils import MediaResolver

AttachmentGetter = Callable[[str], Awaitable[Attachment | None]]
AttachmentInserter = Callable[[str, str, str], Awaitable[Attachment | None]]
ReplyHistoryGetter = Callable[
    [Any],
    Awaitable[tuple[list[dict], str | None, str | None] | None],
]


def resolve_view(
    module: str, name: str, version: int | None = None, *, target: str | None = None
):
    """Resolve the HTML entry for a view rendered by the dashboard.

    Args:
        module: Module that owns the view.
        name: View name declared by the plugin.
        version: Required version of a persisted view.
        target: Dashboard host to validate, or None for interactive messages.

    Returns:
        The plugin, its declaration, and the resolved HTML path.

    Raises:
        ViewError: If the view or its HTML entry is unavailable.
    """
    plugin, spec = resolve_view_spec(module, name, version, target=target)
    root = Path(plugin.module.__file__).resolve().parent
    entry = (root / spec.entry).resolve()
    if spec.target == "plugin_page" and not entry.is_file():
        legacy_entry_file = getattr(spec, "_legacy_entry_file", None)
        if legacy_entry_file:
            for base_dir in ("pages", "views"):
                page_root = (root / base_dir / spec.name).resolve()
                candidate = (page_root / legacy_entry_file).resolve()
                if (
                    page_root.is_relative_to(root)
                    and candidate.is_relative_to(page_root)
                    and candidate.is_file()
                ):
                    entry = candidate
                    break
        if not entry.is_file():
            entry = (root / "pages" / spec.name / "index.html").resolve()
    if not entry.is_relative_to(root) or not entry.is_file():
        raise ViewError("VIEW_UNAVAILABLE", "The view or its version is unavailable.")
    return plugin, spec, entry


async def serialize_webchat_view(
    view: InteractiveView, session_id: str, history_platform_id: str
) -> dict:
    """Translate an interactive component into the WebChat view payload.

    Args:
        view: View reference sent by the message pipeline.
        session_id: Destination conversation identifier.
        history_platform_id: Destination history namespace.

    Returns:
        A WebChat message part with the card or its fallback text.
    """
    fallback = {"type": "plain", "text": view.fallback_text}
    try:
        record = await asyncio.to_thread(interactive_ui.view_store.get, view.view_id)
    except ViewError:
        return fallback
    if (
        record["platform_id"] != "webchat"
        or record["session_id"] != session_id
        or record["history_platform_id"] != history_platform_id
    ):
        return fallback
    plugin, spec = resolve_view_spec(
        record["module"], record["name"], record["version"]
    )
    return {
        "type": "view",
        "id": view.view_id,
        "name": spec.name,
        "text": view.fallback_text,
        "title": view.title,
        "target": spec.target,
        "view_metadata": {
            "name": spec.name,
            "title": spec.title,
            "description": spec.description,
            "i18n": {
                locale: {
                    prefix: {spec.name: translations[prefix][spec.name]}
                    for prefix in ("views", "pages")
                    if isinstance(translations.get(prefix), dict)
                    and isinstance(translations[prefix].get(spec.name), dict)
                }
                for locale, translations in plugin.i18n.items()
            },
        },
    }


MEDIA_PART_TYPES = {"image", "record", "file", "video"}


def _safe_display_filename(filename: str | None) -> str:
    """Return a safe basename for display-only filenames.

    Args:
        filename: Candidate filename from a message payload or component.

    Returns:
        Sanitized basename, or an empty string when the value is unusable.
    """
    if not filename:
        return ""
    basename = (
        PurePosixPath(str(filename).replace("\\", "/")).name.replace("\x00", "").strip()
    )
    return "" if basename in {"", ".", ".."} else basename


def strip_message_parts_path_fields(message_parts: list[dict]) -> list[dict]:
    return [{k: v for k, v in part.items() if k != "path"} for part in message_parts]


def webchat_message_parts_have_content(message_parts: list[dict]) -> bool:
    return any(
        (
            part.get("type") in ("plain", "image", "record", "file", "video")
            and (part.get("text") or part.get("attachment_id") or part.get("filename"))
        )
        or (part.get("type") == "button_interaction" and part.get("callback_data"))
        for part in message_parts
    )


async def parse_webchat_message_parts(
    message_parts: list,
    *,
    strict: bool = False,
    include_empty_plain: bool = False,
    verify_media_path_exists: bool = True,
    reply_history_getter: ReplyHistoryGetter | None = None,
    current_depth: int = 0,
    max_reply_depth: int = 0,
    cast_reply_id_to_str: bool = True,
) -> tuple[list, list[str], bool]:
    """Parse webchat message parts into components/text parts.

    Returns:
        tuple[list, list[str], bool]:
            (components, plain_text_parts, has_non_reply_content)
    """
    components = []
    text_parts: list[str] = []
    has_content = False

    for part in message_parts:
        if not isinstance(part, dict):
            if strict:
                raise ValueError("message part must be an object")
            continue

        part_type = str(part.get("type", "")).strip()
        if part_type == "plain":
            text = str(part.get("text", ""))
            if text or include_empty_plain:
                components.append(Plain(text=text))
                text_parts.append(text)
            if text:
                has_content = True
            continue

        if part_type == "reply":
            message_id = part.get("message_id")
            if message_id is None:
                if strict:
                    raise ValueError("reply part missing message_id")
                continue

            reply_chain = []
            reply_message_str = str(part.get("selected_text", ""))
            sender_id = None
            sender_name = None

            if reply_message_str:
                reply_chain = [Plain(text=reply_message_str)]
            elif (
                reply_history_getter
                and current_depth < max_reply_depth
                and message_id is not None
            ):
                reply_info = await reply_history_getter(message_id)
                if reply_info:
                    reply_parts, sender_id, sender_name = reply_info
                    (
                        reply_chain,
                        reply_text_parts,
                        _,
                    ) = await parse_webchat_message_parts(
                        reply_parts,
                        strict=strict,
                        include_empty_plain=include_empty_plain,
                        verify_media_path_exists=verify_media_path_exists,
                        reply_history_getter=reply_history_getter,
                        current_depth=current_depth + 1,
                        max_reply_depth=max_reply_depth,
                        cast_reply_id_to_str=cast_reply_id_to_str,
                    )
                    reply_message_str = "".join(reply_text_parts)

            reply_id = str(message_id) if cast_reply_id_to_str else message_id
            components.append(
                Reply(
                    id=reply_id,
                    message_str=reply_message_str,
                    chain=reply_chain,
                    sender_id=sender_id,
                    sender_nickname=sender_name,
                )
            )
            continue

        if part_type == "button_interaction":
            callback_payload = part.get("callback_data")
            if not isinstance(callback_payload, str):
                if strict:
                    raise ValueError("button_interaction part missing callback_data")
                continue
            try:
                action_id, data = await decode_button_callback_async(
                    callback_payload, allow_expired=True
                )
            except ValueError:
                if strict:
                    raise
                continue
            source_message_id = part.get("source_message_id")
            components.append(
                ButtonInteraction(
                    action_id=action_id,
                    data=data,
                    interaction_id=str(part.get("interaction_id") or uuid.uuid4().hex),
                    source_message_id=(
                        str(source_message_id)
                        if source_message_id is not None
                        else None
                    ),
                    callback_data=callback_payload,
                )
            )
            text_parts.append(action_id)
            has_content = True
            continue

        if part_type not in MEDIA_PART_TYPES:
            if strict:
                raise ValueError(f"unsupported message part type: {part_type}")
            continue

        path = part.get("path")
        if not path:
            if strict:
                raise ValueError(f"{part_type} part missing path")
            continue

        file_path = Path(str(path))
        if verify_media_path_exists and not file_path.exists():
            if strict:
                raise ValueError(f"file not found: {file_path!s}")
            continue

        file_path_str = (
            str(file_path.resolve()) if verify_media_path_exists else str(file_path)
        )
        has_content = True
        if part_type == "image":
            components.append(Image.fromFileSystem(file_path_str))
        elif part_type == "record":
            path_wav = await MediaResolver(
                file_path_str,
                media_type="audio",
                default_suffix=".wav",
            ).to_path(target_format="wav")
            components.append(Record(file=path_wav, url=path_wav))
        elif part_type == "video":
            components.append(Video.fromFileSystem(file_path_str))
        else:
            filename = str(part.get("filename", "")).strip() or file_path.name
            components.append(File(name=filename, file=file_path_str))

    return components, text_parts, has_content


async def build_webchat_message_parts(
    message_payload: str | list,
    *,
    get_attachment_by_id: AttachmentGetter,
    strict: bool = False,
) -> list[dict]:
    if isinstance(message_payload, str):
        text = message_payload.strip()
        return [{"type": "plain", "text": text}] if text else []

    if not isinstance(message_payload, list):
        if strict:
            raise ValueError("message must be a string or list")
        return []

    message_parts: list[dict] = []
    for part in message_payload:
        if not isinstance(part, dict):
            if strict:
                raise ValueError("message part must be an object")
            continue

        part_type = str(part.get("type", "")).strip()
        if part_type == "plain":
            text = str(part.get("text", ""))
            if text:
                message_parts.append({"type": "plain", "text": text})
            continue

        if part_type == "reply":
            message_id = part.get("message_id")
            if message_id is None:
                if strict:
                    raise ValueError("reply part missing message_id")
                continue
            message_parts.append(
                {
                    "type": "reply",
                    "message_id": message_id,
                    "selected_text": str(part.get("selected_text", "")),
                }
            )
            continue

        if part_type == "button_interaction":
            callback_payload = part.get("callback_data")
            if not isinstance(callback_payload, str):
                if strict:
                    raise ValueError("button_interaction part missing callback_data")
                continue
            try:
                await decode_button_callback_async(callback_payload, allow_expired=True)
            except ValueError:
                if strict:
                    raise
                continue
            message_parts.append(
                {
                    "type": "button_interaction",
                    "callback_data": callback_payload,
                    "source_message_id": part.get("source_message_id"),
                    "interaction_id": uuid.uuid4().hex,
                }
            )
            continue

        if part_type not in MEDIA_PART_TYPES:
            if strict:
                raise ValueError(f"unsupported message part type: {part_type}")
            continue

        attachment_id = part.get("attachment_id")
        if not attachment_id:
            if strict:
                raise ValueError(f"{part_type} part missing attachment_id")
            continue

        attachment = await get_attachment_by_id(str(attachment_id))
        if not attachment:
            if strict:
                raise ValueError(f"attachment not found: {attachment_id}")
            continue

        attachment_path = Path(attachment.path)
        display_name = (
            _safe_display_filename(part.get("filename")) or attachment_path.name
        )
        message_parts.append(
            {
                "type": attachment.type,
                "attachment_id": attachment.attachment_id,
                "filename": display_name,
                "path": str(attachment_path),
            }
        )
        if display_name != attachment_path.name:
            message_parts[-1]["stored_filename"] = attachment_path.name

    return message_parts


def webchat_message_parts_to_message_chain(
    message_parts: list[dict],
    *,
    strict: bool = False,
) -> MessageChain:
    components = []
    has_content = False

    for part in message_parts:
        if not isinstance(part, dict):
            if strict:
                raise ValueError("message part must be an object")
            continue

        part_type = str(part.get("type", "")).strip()
        if part_type == "plain":
            text = str(part.get("text", ""))
            if text:
                components.append(Plain(text=text))
                has_content = True
            continue

        if part_type == "reply":
            message_id = part.get("message_id")
            if message_id is None:
                if strict:
                    raise ValueError("reply part missing message_id")
                continue
            components.append(
                Reply(
                    id=str(message_id),
                    message_str=str(part.get("selected_text", "")),
                    chain=[],
                )
            )
            continue

        if part_type not in MEDIA_PART_TYPES:
            if strict:
                raise ValueError(f"unsupported message part type: {part_type}")
            continue

        path = part.get("path")
        if not path:
            if strict:
                raise ValueError(f"{part_type} part missing path")
            continue

        file_path = Path(str(path))
        if not file_path.exists():
            if strict:
                raise ValueError(f"file not found: {file_path!s}")
            continue

        file_path_str = str(file_path.resolve())
        has_content = True
        if part_type == "image":
            components.append(Image.fromFileSystem(file_path_str))
        elif part_type == "record":
            components.append(Record.fromFileSystem(file_path_str))
        elif part_type == "video":
            components.append(Video.fromFileSystem(file_path_str))
        else:
            filename = str(part.get("filename", "")).strip() or file_path.name
            components.append(File(name=filename, file=file_path_str))

    if strict and (not components or not has_content):
        raise ValueError("Message content is empty (reply only is not allowed)")

    return MessageChain(chain=components)


async def build_message_chain_from_payload(
    message_payload: str | list,
    *,
    get_attachment_by_id: AttachmentGetter,
    strict: bool = True,
) -> MessageChain:
    message_parts = await build_webchat_message_parts(
        message_payload,
        get_attachment_by_id=get_attachment_by_id,
        strict=strict,
    )
    components, _, has_content = await parse_webchat_message_parts(
        message_parts,
        strict=strict,
    )
    if strict and (not components or not has_content):
        raise ValueError("Message content is empty (reply only is not allowed)")
    return MessageChain(chain=components)


async def create_attachment_part_from_existing_file(
    filename: str,
    *,
    attach_type: str,
    insert_attachment: AttachmentInserter,
    attachments_dir: str | Path,
    fallback_dirs: Sequence[str | Path] = (),
    display_name: str | None = None,
) -> dict | None:
    basename = Path(filename).name
    candidate_paths = [Path(attachments_dir) / basename]
    candidate_paths.extend(Path(p) / basename for p in fallback_dirs)

    file_path = next((path for path in candidate_paths if path.exists()), None)
    if not file_path:
        return None

    mime_type, _ = mimetypes.guess_type(str(file_path))
    attachment = await insert_attachment(
        str(file_path),
        attach_type,
        mime_type or "application/octet-stream",
    )
    if not attachment:
        return None

    safe_display_name = _safe_display_filename(display_name)
    part = {
        "type": attach_type,
        "attachment_id": attachment.attachment_id,
        "filename": safe_display_name or file_path.name,
    }
    if part["filename"] != file_path.name:
        part["stored_filename"] = file_path.name
    return part


async def message_chain_to_storage_message_parts(
    message_chain: MessageChain,
    *,
    session_id: str,
    history_platform_id: str = "webchat",
    insert_attachment: AttachmentInserter,
    attachments_dir: str | Path,
) -> list[dict]:
    target_dir = Path(attachments_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    parts: list[dict] = []
    for comp in message_chain.chain:
        if isinstance(comp, Plain):
            if comp.text:
                parts.append({"type": "plain", "text": comp.text})
            continue

        if isinstance(comp, InteractiveView):
            parts.append(
                await serialize_webchat_view(comp, session_id, history_platform_id)
            )
            continue

        if isinstance(comp, Json):
            parts.append(
                {"type": "plain", "text": json.dumps(comp.data, ensure_ascii=False)}
            )
            continue

        if isinstance(comp, ActionRow):
            row_data = comp.toDict()["data"]
            for button, serialized_button in zip(
                comp.buttons,
                row_data["buttons"],
                strict=True,
            ):
                if isinstance(button.action, Button.CallbackAction):
                    serialized_button["action"][
                        "callback_data"
                    ] = await encode_button_callback_async(
                        button.id,
                        button.action.data,
                        expires_at=comp.action_expires_at,
                    )
                    serialized_button["action"].pop("data", None)
            parts.append({"type": "actionrow", **row_data})
            continue

        if isinstance(comp, Image):
            file_path = await comp.convert_to_file_path()
            attachment_part = await _copy_file_to_attachment_part(
                file_path=file_path,
                attach_type="image",
                insert_attachment=insert_attachment,
                attachments_dir=target_dir,
            )
            if attachment_part:
                parts.append(attachment_part)
            continue

        if isinstance(comp, Record):
            file_path = await comp.convert_to_file_path()
            attachment_part = await _copy_file_to_attachment_part(
                file_path=file_path,
                attach_type="record",
                insert_attachment=insert_attachment,
                attachments_dir=target_dir,
            )
            if attachment_part:
                parts.append(attachment_part)
            continue

        if isinstance(comp, Video):
            file_path = await comp.convert_to_file_path()
            attachment_part = await _copy_file_to_attachment_part(
                file_path=file_path,
                attach_type="video",
                insert_attachment=insert_attachment,
                attachments_dir=target_dir,
            )
            if attachment_part:
                parts.append(attachment_part)
            continue

        if isinstance(comp, File):
            file_path = await comp.get_file()
            attachment_part = await _copy_file_to_attachment_part(
                file_path=file_path,
                attach_type="file",
                insert_attachment=insert_attachment,
                attachments_dir=target_dir,
                display_name=comp.name,
            )
            if attachment_part:
                parts.append(attachment_part)
            continue

    return parts


async def _copy_file_to_attachment_part(
    *,
    file_path: str,
    attach_type: str,
    insert_attachment: AttachmentInserter,
    attachments_dir: Path,
    display_name: str | None = None,
) -> dict | None:
    src_path = Path(file_path)
    if not src_path.exists() or not src_path.is_file():
        return None

    suffix = src_path.suffix
    target_path = attachments_dir / f"{generate_timestamp_id()}{suffix}"
    shutil.copy2(src_path, target_path)

    mime_type, _ = mimetypes.guess_type(target_path.name)
    attachment = await insert_attachment(
        str(target_path),
        attach_type,
        mime_type or "application/octet-stream",
    )
    if not attachment:
        return None

    part = {
        "type": attach_type,
        "attachment_id": attachment.attachment_id,
        "filename": _safe_display_filename(display_name) or src_path.name,
    }
    if part["filename"] != target_path.name:
        part["stored_filename"] = target_path.name
    return part
