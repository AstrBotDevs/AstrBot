from __future__ import annotations

import hashlib
import json
import re
from contextlib import aclosing
from datetime import UTC
from functools import partial
from typing import TYPE_CHECKING, Any

from astrbot_plugin.conversations import (
    Conversation,
    ConversationEvent,
    ConversationEventPage,
    ConversationRevision,
)
from astrbot_plugin.errors import CapabilityDenied, Conflict, InvalidRequest, NotFound
from astrbot_plugin.events import UMO
from astrbot_plugin.protocol import MAX_FRAME_BYTES, encode_value

from astrbot.core.conversation_mgr import ConversationNotFoundError
from astrbot.core.db.conversation_context import (
    ConversationConflictError,
    persistent_messages,
)
from astrbot.core.db.models import ConversationRevision as CoreRevision
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.utils.datetime_utils import to_utc_timestamp

from ..convert import _resolve_part_source, to_umo_string
from .assets import AssetStore

if TYPE_CHECKING:
    from astrbot.core.conversation_mgr import ConversationManager
    from astrbot.core.db.models import ConversationEvent as StoredEvent
    from astrbot.core.db.models import ConversationRead
    from astrbot.core.star.context import Context


_PLUGIN_EVENT_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_PAGE_BYTES = MAX_FRAME_BYTES // 2
# New journal fields are private until explicitly exposed to plugins.
_EVENT_FIELDS = {
    "conversation.created": (
        "umo",
        "platform_id",
        "title",
        "persona_id",
        "forked_from_event_id",
    ),
    "conversation.updated": ("changes", "token_usage"),
    "message.appended": ("turn_id", "status", "usage"),
    "turn.started": ("base_leaf_event_id",),
    "turn.finished": ("turn_id", "status"),
    "context.rebased": ("reason", "origin", "turn_id", "source_event_id"),
}


def to_sdk_conversation(conv: ConversationRead) -> Conversation:
    """Convert a database result to the SDK's conversation metadata.

    Args:
        conv: Detached metadata and revision from the same database read.

    Returns:
        Public conversation fields with timestamps in Unix seconds.
    """
    return Conversation(
        platform_id=conv.platform_id,
        user_id=conv.user_id,
        cid=conv.conversation_id,
        title=conv.title,
        persona_id=conv.persona_id,
        created_at=int(to_utc_timestamp(conv.created_at) or 0),
        updated_at=int(to_utc_timestamp(conv.updated_at) or 0),
        token_usage=conv.token_usage,
        revision=ConversationRevision(
            conv.revision.head_seq, conv.revision.leaf_event_id
        ),
    )


class ConversationServiceBase:
    """Shared boundaries for conversation capability calls."""

    def __init__(self, context: Context, plugin_id: str) -> None:
        self._context = context
        self._event_namespace = hashlib.sha256(plugin_id.encode()).hexdigest()

    @property
    def _manager(self) -> ConversationManager:
        return self._context.conversation_manager

    @staticmethod
    def _umo(payload: dict[str, Any]) -> str:
        """Validate a Core session address or convert the Runner's ambient UMO.

        Args:
            payload: Operation arguments including the session address.

        Returns:
            The Core session address.

        Raises:
            InvalidRequest: The session address is missing or invalid.
        """
        value = payload.get("unified_msg_origin")
        if isinstance(value, UMO):
            value = to_umo_string(value)
        if isinstance(value, str):
            try:
                session = MessageSession.from_str(value)
                if session.platform_id and session.session_id:
                    return value
            except ValueError:
                pass
        raise InvalidRequest(
            "conversation operation requires a valid unified_msg_origin"
        )

    @staticmethod
    def _cid(value: Any) -> str:
        """Validate the requested conversation ID.

        Args:
            value: Argument supplied by the Runner.

        Returns:
            A nonempty conversation ID.

        Raises:
            InvalidRequest: The ID is not a nonempty string.
        """
        if not isinstance(value, str) or not value:
            raise InvalidRequest("conversation ID must be a non-empty string")
        return value


class ConversationReadService(ConversationServiceBase):
    """Expose Core's session-scoped reads to the Runner."""

    capability_id = "conversation.read"

    def __init__(
        self, context: Context, plugin_id: str = "", *, allow_create: bool = False
    ) -> None:
        super().__init__(context, plugin_id)
        self._allow_create = allow_create
        self._event_prefix = f"plugin.{self._event_namespace}."

    def _public_event(self, row: StoredEvent) -> ConversationEvent | None:
        """Expose only persistent messages, public metadata and this plugin's data."""
        kind = row.type
        payload = row.payload
        if kind.startswith(self._event_prefix):
            kind = "plugin." + kind.removeprefix(self._event_prefix)
        elif kind not in _EVENT_FIELDS:
            return None
        elif payload is not None:
            data = payload
            payload = {key: data[key] for key in _EVENT_FIELDS[kind] if key in data}
            if kind == "message.appended":
                message = data.get("message")
                if (
                    not data.get("include_in_context", True)
                    or not isinstance(message, dict)
                    or message.get("role") not in ("user", "assistant", "tool")
                ):
                    return None
                visible = persistent_messages([message], detach=False)
                if not visible:
                    return None
                public_message = {
                    key: visible[0][key]
                    for key in ("role", "content", "tool_calls", "tool_call_id", "name")
                    if key in visible[0]
                }
                content = public_message.get("content")
                if isinstance(content, list):
                    public_message["content"] = [
                        part
                        for part in content
                        if not isinstance(part, dict) or part.get("type") != "think"
                    ]
                payload["message"] = public_message
        return ConversationEvent(
            event_id=row.event_id,
            seq=row.seq,
            type=kind,
            version=row.version,
            payload=payload,
            created_at=row.created_at.replace(tzinfo=UTC),
        )

    async def _get_events(
        self, umo: str, payload: dict[str, Any]
    ) -> ConversationEventPage:
        """Page by sequence number, counting only events visible to this plugin."""
        cid = self._cid(payload.get("cid"))
        limit = payload.get("limit", 20)
        before, after = payload.get("before"), payload.get("after")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InvalidRequest("limit must be an integer from 1 to 100")
        if before is not None and after is not None:
            raise InvalidRequest("before and after are mutually exclusive")
        if before is not None and (type(before) is not int or not 1 <= before < 2**63):
            raise InvalidRequest("before must be a positive signed 64-bit integer")
        if after is not None and (type(after) is not int or not 0 <= after < 2**63):
            raise InvalidRequest("after must be a nonnegative signed 64-bit integer")
        kind = payload.get("event_type")
        if kind is not None:
            if not isinstance(kind, str):
                raise InvalidRequest("event_type must be a string")
            if kind.startswith("plugin."):
                name = kind.removeprefix("plugin.")
                if not _PLUGIN_EVENT_NAME.fullmatch(name):
                    raise InvalidRequest("invalid plugin event_type")
                kind = self._event_prefix + name
            elif kind not in _EVENT_FIELDS:
                raise InvalidRequest("unsupported conversation event_type")

        async with self._manager.db.read(consistent_read=True) as uow:
            if await uow.conversations.main_owner(cid) != umo:
                raise NotFound(f"conversation not found: {cid}")
            rows = uow.conversation_events.iter_events(
                cid,
                main_umo=umo,
                after_seq=after or 0,
                before_seq=before,
                event_type=kind,
                descending=after is None,
            )
            events: list[ConversationEvent] = []
            size = 0
            next_cursor = None
            async with aclosing(rows):
                async for row in rows:
                    event = self._public_event(row)
                    if event is None:
                        continue
                    size += len(
                        json.dumps(
                            encode_value(event),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ).encode()
                    )
                    if len(events) == limit or (events and size > _PAGE_BYTES):
                        next_cursor = events[-1].seq
                        break
                    # Keep room for the page and the response envelope.
                    if size > MAX_FRAME_BYTES - 1024:
                        raise InvalidRequest(
                            f"event {event.seq} exceeds the protocol frame limit"
                        )
                    events.append(event)
        if after is None:
            events.reverse()
        return ConversationEventPage(events=events, next_cursor=next_cursor)

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Dispatch Core-shaped conversation queries.

        Args:
            operation: Requested read method.
            payload: Runner-supplied method arguments.

        Returns:
            The selected ID, a conversation, a conversation list, or an event page.

        Raises:
            CapabilityDenied: The plugin tried to create without a write grant.
            InvalidRequest: The arguments are invalid.
            NotFound: The conversation or operation is inaccessible.
        """
        umo = self._umo(payload)
        if operation == "get_curr_conversation_id":
            return await self._manager.get_curr_conversation_id(umo)
        if operation == "get_conversation":
            cid = self._cid(payload.get("conversation_id"))
            create = payload.get("create_if_not_exists", False)
            if not isinstance(create, bool):
                raise InvalidRequest("create_if_not_exists must be a boolean")
            async with self._manager.db.read(consistent_read=True) as uow:
                conv = await uow.conversations.get(cid, include_history=False)
            if conv is None and create:
                if not self._allow_create:
                    raise CapabilityDenied(
                        "creating a conversation requires conversation.write"
                    )
                cid = await self._manager.new_conversation(umo)
                async with self._manager.db.read(consistent_read=True) as uow:
                    conv = await uow.conversations.get(cid, include_history=False)
            return (
                to_sdk_conversation(conv)
                if conv is not None and conv.user_id == umo
                else None
            )
        if operation == "get_conversations":
            async with self._manager.db.read(consistent_read=True) as uow:
                convs = await uow.conversations.list_for_user(
                    user_id=umo,
                    platform_id=payload.get("platform_id"),
                    include_history=False,
                )
            return [to_sdk_conversation(conv) for conv in convs]
        if operation == "get_events":
            return await self._get_events(umo, payload)
        raise NotFound(f"unknown conversation operation: {operation}")


class ConversationWriteService(ConversationServiceBase):
    """Forward SDK writes to Core's public conversation methods."""

    capability_id = "conversation.write"

    def __init__(
        self, context: Context, plugin_id: str = "", store: AssetStore | None = None
    ) -> None:
        super().__init__(context, plugin_id)
        self._resolve_asset = (
            partial(store.resolve_input, retain=True) if store is not None else None
        )

    async def _content(
        self, content: Any, existing_media: set[tuple[str, str]] | None = None
    ) -> Any:
        """Validate portable Core-style message content.

        Args:
            content: Text or serialized content parts from the Runner.
            existing_media: References already stored in the conversation being updated.

        Returns:
            Content with plugin-owned assets resolved for Core.

        Raises:
            InvalidRequest: Parts are invalid or reference unsupported media.
        """
        if content is None or isinstance(content, str):
            return content
        if not isinstance(content, list) or not all(
            isinstance(part, dict) for part in content
        ):
            raise InvalidRequest("content must be text or a list of content objects")
        parts = []
        for part in content:
            kind = part.get("type")
            if kind not in ("image_url", "audio_url"):
                parts.append(part)
                continue
            reference = part.get(kind)
            if not isinstance(reference, dict):
                raise InvalidRequest(f"{kind} must contain a URL or AssetRef")
            source = reference.get("url")
            media_type = "image" if kind == "image_url" else "audio"
            if not isinstance(source, str) or not (
                source.startswith(f"data:{media_type}/")
                or (existing_media is not None and (kind, source) in existing_media)
            ):
                source = await _resolve_part_source(source, self._resolve_asset)
            parts.append({**part, kind: {**reference, "url": source}})
        return parts

    async def _history(
        self, history: Any, *, previous_history: str | None = None
    ) -> list[dict] | None:
        """Normalize a Core-style list of message dictionaries.

        Args:
            history: Requested conversation history.
            previous_history: Core's prior history when updating the same conversation.

        Returns:
            Message dictionaries with portable media resolved, or None.

        Raises:
            InvalidRequest: History is not a list of message objects.
        """
        if history is None:
            return None
        if not isinstance(history, list) or not all(
            isinstance(msg, dict) for msg in history
        ):
            raise InvalidRequest(
                "conversation history must be a list of message objects"
            )
        existing_media = set()
        if previous_history:
            for message in json.loads(previous_history):
                parts = message.get("content") if isinstance(message, dict) else None
                if not isinstance(parts, list):
                    continue
                for part in parts:
                    kind = part.get("type") if isinstance(part, dict) else None
                    if kind not in ("image_url", "audio_url"):
                        continue
                    reference = part.get(kind)
                    url = reference.get("url") if isinstance(reference, dict) else None
                    if isinstance(url, str):
                        existing_media.add((kind, url))
        return [
            {**msg, "content": await self._content(msg["content"], existing_media)}
            if "content" in msg
            else msg
            for msg in history
        ]

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Dispatch a Core-shaped write within the conversation capability.

        Args:
            operation: Requested write method.
            payload: Runner-supplied method arguments.

        Returns:
            The committed ID for creation and event appends, or None.

        Raises:
            Conflict: The supplied write revision is stale.
            InvalidRequest: The input is invalid.
            NotFound: The conversation or operation is inaccessible.
        """
        try:
            if operation in {
                "add_message_pair",
                "append_message",
                "append_plugin_event",
            }:
                cid = self._cid(payload.get("cid"))
                ambient = payload.get("unified_msg_origin")
                umo = self._umo(payload) if ambient is not None else None
                async with self._manager.db.read() as uow:
                    owner = await uow.conversations.main_owner(cid)
                if owner is None or (umo is not None and owner != umo):
                    raise NotFound(f"conversation not found: {cid}")
                if operation == "add_message_pair":
                    pair = await self._history(
                        [payload.get("user_message"), payload.get("assistant_message")]
                    )
                    await self._manager.add_message_pair(cid, *pair)
                    return None
                if operation == "append_message":
                    return await self._manager.append_message(
                        await self._content(payload.get("content")),
                        cid=cid,
                        message_id=payload.get("message_id"),
                    )
                name = payload.get("event_type")
                if not isinstance(name, str) or not _PLUGIN_EVENT_NAME.fullmatch(name):
                    raise InvalidRequest("invalid plugin event_type")
                return await self._manager.append_plugin_event(
                    f"{self._event_namespace}.{name}",
                    payload.get("data"),
                    cid=cid,
                    event_id=payload.get("event_id"),
                )

            umo = self._umo(payload)
            if operation == "new_conversation":
                return await self._manager.new_conversation(
                    umo,
                    platform_id=payload.get("platform_id"),
                    content=await self._history(payload.get("content")),
                    title=payload.get("title"),
                    persona_id=payload.get("persona_id"),
                )
            if operation == "fork_conversation":
                source = payload.get("source_event_id")
                if not isinstance(source, str) or not source:
                    raise InvalidRequest("fork_conversation requires a source_event_id")
                return await self._manager.fork_conversation(umo, source)
            cid = payload.get("conversation_id")
            if operation == "switch_conversation":
                # The manager checks ownership while holding the selection lock.
                cid = self._cid(cid)
                try:
                    return await self._manager.switch_conversation(umo, cid)
                except ConversationNotFoundError as exc:
                    raise NotFound(f"conversation not found: {cid}") from exc
            if operation not in {"update_conversation", "delete_conversation"}:
                raise NotFound(f"unknown conversation operation: {operation}")

            cid = cid or await self._manager.get_curr_conversation_id(umo)
            history = (
                payload.get("history") if operation == "update_conversation" else None
            )
            previous_history = None
            if cid is not None:
                cid = self._cid(cid)
                if history:
                    # Existing media references can be reused only in this history.
                    conv = await self._manager.get_conversation(umo, cid)
                    owner = conv.user_id if conv else None
                    previous_history = conv.history if conv else None
                else:
                    async with self._manager.db.read() as uow:
                        owner = await uow.conversations.main_owner(cid)
                if owner != umo:
                    raise NotFound(f"conversation not found: {cid}")
            if operation == "update_conversation":
                revision = payload.get("expected_revision")
                if revision is not None and not isinstance(
                    revision, ConversationRevision
                ):
                    raise InvalidRequest(
                        "expected_revision must be a ConversationRevision"
                    )
                await self._manager.update_conversation(
                    umo,
                    cid,
                    history=await self._history(
                        history, previous_history=previous_history
                    ),
                    title=payload.get("title"),
                    persona_id=payload.get("persona_id"),
                    token_usage=payload.get("token_usage"),
                    expected_revision=(
                        CoreRevision(revision.head_seq, revision.leaf_event_id)
                        if revision is not None
                        else None
                    ),
                )
            elif cid is not None:
                await self._manager.delete_conversation(umo, cid)
            return None
        except ConversationConflictError as exc:
            raise Conflict(str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise InvalidRequest(str(exc)) from exc
