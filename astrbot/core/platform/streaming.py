"""Shared stream buffering and sentence-splitting helpers for platform events."""

import copy
import re
from collections.abc import AsyncIterable, AsyncIterator

from astrbot.core.message.components import (
    ActionRow,
    BaseMessageComponent,
    Button,
    Plain,
    Reply,
)
from astrbot.core.message.message_event_result import MessageChain

_SENTENCE_END = re.compile(r"[。？！~…]+")
_ATTACHED = (ActionRow, Button, Reply)


def _same_meta(a: MessageChain, b: MessageChain) -> bool:
    return (a.use_t2i_, a.use_markdown_, a.type) == (
        b.use_t2i_,
        b.use_markdown_,
        b.type,
    )


async def _iter_stream(
    chunks: AsyncIterable[MessageChain],
    *,
    split_sentences: bool,
    split_segments: bool,
) -> AsyncIterator[MessageChain]:
    components: list[BaseMessageComponent] = []
    text_parts: list[str] = []
    has_body = False
    template: MessageChain | None = None
    iterator = chunks.__aiter__()

    def flush(*, clear_replies: bool = True) -> MessageChain | None:
        nonlocal has_body, template
        if text_parts:
            text = "".join(text_parts)
            text_parts.clear()
            has_body = False
            if text.strip() or (
                components
                and not all(
                    isinstance(c, Reply)
                    or (isinstance(c, Plain) and not c.text.strip())
                    for c in components
                )
            ):
                components.append(Plain(text))
        no_payload = all(
            isinstance(c, Reply) or (isinstance(c, Plain) and not c.text.strip())
            for c in components
        )
        if not components or template is None or no_payload:
            has_replies = any(isinstance(c, Reply) for c in components)
            if clear_replies or not has_replies:
                components.clear()
                template = None
            return None
        out = template.derive(list(components))
        components.clear()
        template = None
        return out

    def append_owned(chain_items: list[BaseMessageComponent]) -> None:
        for comp in chain_items:
            if isinstance(comp, Plain):
                if comp.text:
                    text_parts.append(comp.text)
            else:
                if text_parts:
                    components.append(Plain("".join(text_parts)))
                    text_parts.clear()
                components.append(copy.deepcopy(comp))

    try:
        async for chain in iterator:
            if not isinstance(chain, MessageChain):
                continue
            if chain.type == "break":
                if split_segments and (out := flush()) is not None:
                    yield out
                continue
            if not any(not isinstance(c, Plain) or c.text for c in chain.chain):
                continue

            meta = chain.derive()
            if (
                split_segments
                and template is not None
                and not _same_meta(meta, template)
            ):
                if (out := flush(clear_replies=not split_sentences)) is not None:
                    yield out
                if components:
                    template = meta

            if not split_sentences:
                if template is None:
                    template = meta
                append_owned(chain.chain)
                continue

            if any(isinstance(c, Reply) for c in chain.chain) and all(
                isinstance(c, Reply) or (isinstance(c, Plain) and not c.text.strip())
                for c in chain.chain
            ):
                if (out := flush(clear_replies=False)) is not None:
                    yield out
                components[:] = [
                    copy.deepcopy(c) for c in chain.chain if isinstance(c, Reply)
                ]
                template = meta
                continue

            if any(isinstance(c, _ATTACHED) for c in chain.chain):
                if (out := flush(clear_replies=False)) is not None:
                    yield out
                if any(isinstance(c, Reply) for c in chain.chain):
                    components.clear()
                template = meta
                append_owned(chain.chain)
                if (out := flush()) is not None:
                    yield out
                continue

            for comp in chain.chain:
                if not isinstance(comp, Plain):
                    if (out := flush(clear_replies=False)) is not None:
                        yield out
                    template = meta
                    components.append(copy.deepcopy(comp))
                    if (out := flush()) is not None:
                        yield out
                    continue
                text = comp.text
                if not text:
                    continue
                start = 0
                for match in _SENTENCE_END.finditer(text):
                    if match.start() > start:
                        text_parts.append(text[start : match.start()])
                        has_body = True
                    text_parts.append(match.group())
                    if template is None:
                        template = meta
                    if has_body and (out := flush()) is not None:
                        yield out
                    start = match.end()
                if start < len(text):
                    if template is None:
                        template = meta
                    text_parts.append(text[start:])
                    has_body = True

        if (out := flush()) is not None:
            yield out
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()


def iter_stream_messages(
    chunks: AsyncIterable[MessageChain],
    *,
    split_sentences: bool,
) -> AsyncIterator[MessageChain]:
    """Yield owned, ordered MessageChain objects from a stream of deltas.

    Args:
        chunks: Incoming async iterable of message deltas.
        split_sentences: When True, emit completed sentences incrementally and
            flush preceding text before non-text components. When False, buffer
            each segment until a ``break`` frame or metadata change.

    Returns:
        Async iterator yielding owned MessageChain objects for ``event.send()``.
    """
    return _iter_stream(chunks, split_sentences=split_sentences, split_segments=True)


async def collect_stream(
    chunks: AsyncIterable[MessageChain],
) -> MessageChain | None:
    """Collect a stream into a single owned MessageChain for single-message transports.

    Args:
        chunks: Incoming async iterable of message deltas.

    Returns:
        A single owned MessageChain, or None when the stream has no sendable content.
    """
    stream = _iter_stream(chunks, split_sentences=False, split_segments=False)
    try:
        async for message in stream:
            return message
        return None
    finally:
        await stream.aclose()
