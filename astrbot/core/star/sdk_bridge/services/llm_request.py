"""Expose live model inputs and output streams to authorized SDK hooks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from copy import copy
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from astrbot_plugin.assets import AssetRef
from astrbot_plugin.conversations import (
    AudioPart,
    ContentPart,
    ImagePart,
    Message,
    TextPart,
)
from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.llm import ChatChunk
from astrbot_plugin.protocol.codec import encode_value

from astrbot.core.agent.message import ContentPart as CorePart
from astrbot.core.utils.media_utils import resolve_media_ref_to_base64_data
from astrbot.core.utils.plugin_scope import plugin_scope

from ..convert import request_text

if TYPE_CHECKING:
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.provider.entities import LLMChunk, ProviderRequest

    from ..host import PluginHost

# Leave room for RPC envelopes, escaping and the group Runner's outer frame.
_BATCH_BYTES = 1024 * 1024


class LLMRequestService:
    """Scope request access to the installation and the active hook invocation."""

    capability_id = "llm.observe"

    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self._active: dict[str, tuple[AstrMessageEvent, ProviderRequest]] = {}
        self._streams: dict[str, AsyncIterator[ChatChunk]] = {}
        self._readers: dict[str, asyncio.Task] = {}

    def clear(self) -> None:
        """Revoke open requests when the Runner disconnects."""
        self._active.clear()
        self._streams.clear()
        for reader in self._readers.values():
            if reader is not asyncio.current_task():
                reader.cancel()

    @asynccontextmanager
    async def stream_scope(
        self, chunks: AsyncIterator[LLMChunk]
    ) -> AsyncIterator[dict[str, str]]:
        """Bind one model stream to one hook invocation.

        Args:
            chunks: Ordered output from the observer's own subscription.

        Yields:
            A single-use stream handle for this installation.
        """
        key = uuid4().hex
        stream = (ChatChunk(c.delta, c.reasoning_delta) async for c in chunks)
        self._streams[key] = stream
        try:
            yield {"stream_id": key}
        finally:
            self._streams.pop(key, None)
            # A failing Runner can leave the nested RPC waiting for a chunk or ACK.
            reader = self._readers.pop(key, None)
            if (
                reader is not None
                and reader is not asyncio.current_task()
                and not reader.done()
            ):
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            await stream.aclose()

    def _parts(
        self, event: AstrMessageEvent, parts: list, *, trusted_local: bool = False
    ) -> Iterator[ContentPart]:
        """Project Core content onto SDK text and opaque media references.

        Args:
            event: Event that owns the media references.
            parts: Core message parts in their original order.
            trusted_local: Allow paths prepared for the current input by Core.

        Yields:
            Public content parts, excluding private thinking and signatures.
        """
        for part in parts:
            if isinstance(part, CorePart):
                part = part.model_dump()
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind == "text":
                text = part.get("text", "")
                if isinstance(text, str):
                    yield TextPart(request_text(text))
            elif kind in ("image_url", "audio_url"):
                source = part.get(kind)
                if isinstance(source, dict):
                    source = source.get("url")
                try:
                    if not isinstance(source, str) or not source:
                        raise InvalidRequest("missing media source")
                    ref = self.host.assets.lazy_media(
                        event, source, trusted_local=trusted_local
                    )
                except (InvalidRequest, OSError, ValueError):
                    yield TextPart(
                        "[Image unavailable]"
                        if kind == "image_url"
                        else "[Audio unavailable]"
                    )
                else:
                    yield ImagePart(ref) if kind == "image_url" else AudioPart(ref)

    @contextmanager
    def scope(
        self, event: AstrMessageEvent, request: ProviderRequest
    ) -> Iterator[dict[str, Any]]:
        """Bind a request without walking the history or accessing media bytes.

        Args:
            event: Current message event.
            request: Live Core request awaiting hook completion.

        Yields:
            The immediate input and an opaque handle for lazy reads.
        """
        prompt = request_text(request.prompt or "")
        extras = list(
            self._parts(
                event, request.extra_user_content_parts or [], trusted_local=True
            )
        )
        parts: list[ContentPart] = [TextPart(prompt)] if prompt else []
        parts.extend(extras)
        for kind, urls in (
            ("image_url", request.image_urls),
            ("audio_url", request.audio_urls),
        ):
            parts.extend(
                self._parts(
                    event,
                    [{"type": kind, kind: url} for url in urls or ()],
                    trusted_local=True,
                )
            )

        request_id = uuid4().hex
        self._active[request_id] = (event, request)
        try:
            yield {
                "request_id": request_id,
                "input": Message(
                    "user",
                    tuple(parts)
                    if extras or request.image_urls or request.audio_urls
                    else prompt,
                ),
                "has_prompt": bool(prompt),
                "input_extra_count": len(extras),
                "provider_id": request.provider_id,
                "model": request.model,
                "context_count": len(request.contexts or ()),
            }
        finally:
            self._active.pop(request_id, None)

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Read only from the request bound to this installation.

        Args:
            operation: Read operation issued by the SDK.
            payload: Stream ID or scoped request ID and optional history range.

        Returns:
            A system prompt, history batches, or model output chunks.

        Raises:
            NotFound: The invocation has ended or the operation is unknown.
            InvalidRequest: The requested range is invalid.
        """
        if operation == "stream_chunks":
            key = payload.get("stream_id")
            stream = self._streams.pop(key, None) if isinstance(key, str) else None
            if stream is None:
                raise NotFound("LLM stream is unavailable")
            # The capability request task drives both the iterator and the ACK loop.
            reader = asyncio.current_task()
            assert reader is not None
            self._readers[key] = reader
            return stream
        key = payload.get("request_id")
        if not isinstance(key, str) or key not in self._active:
            raise NotFound("LLM request is unavailable")
        if operation == "get_system_prompt":
            request = self._active[key][1]
            if payload.get("sections") is True:
                self.host.authorize("llm.modify")
                # Only the caller's sections need a name for local read-after-write.
                return [
                    [
                        block.name if block.owner == self.host.plugin_id else None,
                        block.text,
                        block.owner is not None,
                    ]
                    for block in request.prompt_blocks
                ]
            return request.system_prompt or ""
        if operation == "get_contexts":
            start, limit = payload.get("start"), payload.get("limit")
            if (
                type(start) is not int
                or start < 0
                or type(limit) is not int
                or limit <= 0
            ):
                raise InvalidRequest("invalid context range")
            return self._history(key, start, limit)
        raise NotFound(f"unknown llm.observe operation: {operation}")

    async def _history(self, key: str, start: int, limit: int) -> AsyncIterator[Any]:
        """Read the requested slice only, bounded by both message count and size.

        Args:
            key: Live request handle.
            start: Absolute index from the oldest message.
            limit: Maximum message count.

        Yields:
            Chronological batches or fragments of one oversized message.
        """
        if key not in self._active:
            raise NotFound("LLM request has ended")
        event, request = self._active[key]
        history = request.contexts or ()
        batch: list[Message] = []
        size = 0
        for index in range(start, min(start + limit, len(history))):
            if key not in self._active:
                raise NotFound("LLM request has ended")
            raw = history[index]
            content = raw.get("content")
            if isinstance(content, (list, tuple)):
                content = tuple(self._parts(event, content))
            elif isinstance(content, str):
                content = request_text(content)
            message = Message(
                role=raw["role"],
                content=content,
                tool_calls=raw.get("tool_calls"),
                tool_call_id=raw.get("tool_call_id"),
            )
            encoded = json.dumps(
                encode_value(message), ensure_ascii=False, separators=(",", ":")
            )
            length = len(encoded.encode())
            if batch and (size + length > _BATCH_BYTES or len(batch) >= 32):
                yield batch
                batch, size = [], 0
            if length > _BATCH_BYTES:
                step = _BATCH_BYTES // 4
                for offset in range(0, len(encoded), step):
                    if key not in self._active:
                        raise NotFound("LLM request has ended")
                    yield {
                        "fragment": encoded[offset : offset + step],
                        "final": offset + step >= len(encoded),
                    }
            else:
                batch.append(message)
                size += length
        if batch and key in self._active:
            yield batch

    async def _content(self, parts: tuple) -> list[dict]:
        """Validate additions and capture assets before their event can expire.

        Args:
            parts: SDK parts from an untrusted Runner.

        Returns:
            Portable Core content with no plugin-supplied URLs or local paths.

        Raises:
            InvalidRequest: A part is empty, not supported or unreadable.
        """
        result = []
        for part in parts:
            if isinstance(part, TextPart) and isinstance(part.text, str):
                result.append({"type": "text", "text": part.text})
            elif isinstance(part, (ImagePart, AudioPart)) and isinstance(
                part.source, AssetRef
            ):
                path = await self.host.assets.resolve_input(part.source)
                media = await resolve_media_ref_to_base64_data(
                    str(path),
                    media_type="image" if isinstance(part, ImagePart) else "audio",
                )
                if media is None:
                    raise InvalidRequest("unreadable request media")
                result.append(
                    {"type": part.type, part.type: {"url": media.to_data_url()}}
                )
            else:
                raise InvalidRequest("expected text or an AssetRef content part")
        if all(p["type"] == "text" and not p["text"].strip() for p in result):
            raise InvalidRequest("empty content")
        return result

    async def apply(self, request: ProviderRequest, writes: list[dict]) -> None:
        """Validate the complete edit batch before changing the live request.

        Args:
            request: Core request from the successful hook invocation.
            writes: Ordered edits from the Runner for this installation.

        Raises:
            CapabilityDenied: The plugin has no llm.modify grant.
            InvalidRequest: An operation or resulting provider selection is invalid.
        """
        from astrbot.core.astr_agent_runtime.main_agent.providers import (
            validate_request_provider,
        )

        self.host.authorize("llm.modify")
        if not isinstance(writes, list):
            raise InvalidRequest("expected a list of request edits")
        candidate = copy(request)
        candidate.extra_user_content_parts = list(
            request.extra_user_content_parts or ()
        )
        additions = []
        section_edits = 0
        for edit in writes:
            if not isinstance(edit, dict):
                raise InvalidRequest("invalid request edit")
            op, value = edit.get("op"), edit.get("value")
            if op in ("set_system_section", "remove_system_section"):
                section_edits += 1
                keys = (
                    {"op", "name", "value"}
                    if op == "set_system_section"
                    else {"op", "name"}
                )
                if section_edits > 128 or edit.keys() != keys:
                    raise InvalidRequest("invalid system section edit")
                try:
                    with plugin_scope(self.host.plugin_id):
                        if op == "set_system_section":
                            candidate.set_system_section(edit["name"], value)
                        else:
                            candidate.remove_system_section(edit["name"])
                except ValueError as exc:
                    raise InvalidRequest(str(exc)) from exc
            elif op in ("set_provider", "set_model"):
                if not request.provider_id:
                    raise InvalidRequest(
                        "this runtime does not support provider or model selection"
                    )
                if op == "set_model" and "value" not in edit:
                    raise InvalidRequest("missing model")
                if op == "set_provider":
                    provider_id = edit.get("provider_id")
                    if not isinstance(provider_id, str) or not provider_id.strip():
                        raise InvalidRequest("invalid provider_id")
                    candidate.provider_id = provider_id
                    candidate._provider_id_override = provider_id
                    value = edit.get("model")
                if value is not None and (
                    not isinstance(value, str) or not value.strip()
                ):
                    raise InvalidRequest("invalid model")
                candidate.model = value
            elif op == "set_prompt" and isinstance(value, str):
                candidate.prompt = value
            elif op == "append_user_content":
                (part,) = await self._content((value,))
                candidate.extra_user_content_parts.append(CorePart.model_validate(part))
            elif op == "append_context" and isinstance(value, Message):
                if (
                    value.role not in ("user", "assistant")
                    or value.tool_calls is not None
                    or value.tool_call_id is not None
                ):
                    raise InvalidRequest(
                        "expected user or assistant content without tool calls"
                    )
                content = value.content
                if isinstance(content, tuple):
                    content = await self._content(content)
                elif not isinstance(content, str) or not content.strip():
                    raise InvalidRequest("invalid context content")
                additions.append({"role": value.role, "content": content})
            else:
                raise InvalidRequest("unsupported LLM request edit")

        if candidate._provider_id_override:
            try:
                validate_request_provider(
                    self.host.context.get_provider_by_id(
                        candidate._provider_id_override
                    ),
                    candidate,
                )
            except ValueError as exc:
                raise InvalidRequest(str(exc)) from exc

        if section_edits:
            request._adopt_prompt(candidate)
        request.prompt = candidate.prompt
        request.model = candidate.model
        request.provider_id = candidate.provider_id
        request._provider_id_override = candidate._provider_id_override
        request.extra_user_content_parts = candidate.extra_user_content_parts
        if additions:
            if request.contexts is None:
                request.contexts = []
            request.contexts.extend(additions)
