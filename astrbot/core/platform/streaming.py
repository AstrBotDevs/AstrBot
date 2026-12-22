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
_ATTACHED_COMPONENTS = (ActionRow, Button, Reply)


def _meta_key(chain: MessageChain) -> tuple[bool | None, bool | None, str | None]:
    return (chain.use_t2i_, chain.use_markdown_, chain.type)


def _has_content(chain: MessageChain) -> bool:
    return any(not isinstance(comp, Plain) or bool(comp.text) for comp in chain.chain)


def _is_reply_only(chain: MessageChain) -> bool:
    return any(isinstance(comp, Reply) for comp in chain.chain) and all(
        isinstance(comp, Reply) or (isinstance(comp, Plain) and not comp.text.strip())
        for comp in chain.chain
    )


def _append_owned_components(
    target: list[BaseMessageComponent],
    components: list[BaseMessageComponent],
    pending_text: list[str],
) -> None:
    """Append owned copies of components while coalescing adjacent Plain text."""
    for comp in components:
        if isinstance(comp, Plain):
            if comp.text:
                pending_text.append(comp.text)
            continue
        if pending_text:
            target.append(Plain("".join(pending_text)))
            pending_text.clear()
        target.append(copy.deepcopy(comp))


def _flush_buffered_components(
    components: list[BaseMessageComponent],
    pending_text: list[str],
    template: MessageChain | None,
) -> MessageChain | None:
    if pending_text:
        text = "".join(pending_text)
        pending_text.clear()
        if text.strip() or components:
            components.append(Plain(text))
    if (
        not components
        or template is None
        or all(isinstance(comp, Reply) for comp in components)
    ):
        components.clear()
        return None
    out = template.derive(list(components))
    components.clear()
    return out


async def _iter_buffered_messages(
    chunks: AsyncIterable[MessageChain],
    *,
    split_segments: bool,
) -> AsyncIterator[MessageChain]:
    """Collect adjacent Plain runs and owned components across chunks."""
    components: list[BaseMessageComponent] = []
    pending_text: list[str] = []
    template: MessageChain | None = None
    iterator = chunks.__aiter__()

    try:
        async for chain in iterator:
            if not isinstance(chain, MessageChain):
                continue
            if chain.type == "break":
                if split_segments:
                    flushed = _flush_buffered_components(
                        components, pending_text, template
                    )
                    template = None
                    if flushed is not None:
                        yield flushed
                continue
            if not _has_content(chain):
                continue
            if (
                split_segments
                and template is not None
                and _meta_key(chain) != _meta_key(template)
            ):
                flushed = _flush_buffered_components(components, pending_text, template)
                template = None
                if flushed is not None:
                    yield flushed
            if template is None:
                template = chain.derive()
            _append_owned_components(components, chain.chain, pending_text)

        flushed = _flush_buffered_components(components, pending_text, template)
        if flushed is not None:
            yield flushed
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()


async def iter_stream_messages(
    chunks: AsyncIterable[MessageChain],
    *,
    split_sentences: bool,
) -> AsyncIterator[MessageChain]:
    """Yield owned, ordered MessageChain objects from a stream of deltas.

    Args:
        chunks: Incoming async iterable of message deltas.
        split_sentences: When True, emit completed sentences incrementally and
            flush preceding text before non-text components. When False, buffer
            each segment until a ``break`` frame, metadata change, or
            end-of-stream while coalescing only adjacent Plain components.

    Yields:
        Owned MessageChain objects ready to pass to ``event.send()``.
    """
    if not split_sentences:
        async for message in _iter_buffered_messages(chunks, split_segments=True):
            yield message
        return

    text_parts: list[str] = []
    leading_punct: list[str] = []
    text_template: MessageChain | None = None
    pending_replies: list[BaseMessageComponent] = []
    iterator = chunks.__aiter__()

    def attach_replies(
        components: list[BaseMessageComponent],
    ) -> list[BaseMessageComponent]:
        if not pending_replies:
            return components
        out = [*pending_replies, *components]
        pending_replies.clear()
        return out

    def flush_text() -> MessageChain | None:
        nonlocal text_template
        if not leading_punct and not text_parts:
            text_template = None
            return None
        text = "".join(leading_punct) + "".join(text_parts)
        leading_punct.clear()
        text_parts.clear()
        tpl = text_template
        text_template = None
        if tpl is not None and text.strip():
            return tpl.derive(attach_replies([Plain(text)]))
        return None

    try:
        async for chain in iterator:
            if not isinstance(chain, MessageChain):
                continue
            if chain.type == "break":
                flushed = flush_text()
                pending_replies.clear()
                if flushed is not None:
                    yield flushed
                continue
            if not _has_content(chain):
                continue

            if _is_reply_only(chain):
                flushed = flush_text()
                if flushed is not None:
                    yield flushed
                pending_replies.extend(
                    copy.deepcopy(comp)
                    for comp in chain.chain
                    if isinstance(comp, Reply)
                )
                continue

            chain_meta = chain.derive()

            if any(isinstance(comp, _ATTACHED_COMPONENTS) for comp in chain.chain):
                flushed = flush_text()
                if flushed is not None:
                    yield flushed
                if any(isinstance(comp, Reply) for comp in chain.chain):
                    pending_replies.clear()
                owned: list[BaseMessageComponent] = []
                owned_text: list[str] = []
                _append_owned_components(owned, chain.chain, owned_text)
                attached = _flush_buffered_components(owned, owned_text, chain_meta)
                if attached is not None:
                    if pending_replies:
                        attached.chain = attach_replies(attached.chain)
                    yield attached
                continue

            if text_template is not None and _meta_key(chain_meta) != _meta_key(
                text_template
            ):
                flushed = flush_text()
                if flushed is not None:
                    yield flushed

            for comp in chain.chain:
                if isinstance(comp, Plain):
                    text = comp.text
                    if not text:
                        continue
                    if text_template is None:
                        text_template = chain_meta
                    start = 0
                    for match in _SENTENCE_END.finditer(text):
                        if match.start() > start:
                            text_parts.append(text[start : match.start()])
                        if text_parts:
                            sentence = (
                                "".join(leading_punct)
                                + "".join(text_parts)
                                + match.group()
                            )
                            leading_punct.clear()
                            text_parts.clear()
                            tpl = text_template or chain_meta
                            text_template = None
                            if sentence.strip():
                                yield tpl.derive(attach_replies([Plain(sentence)]))
                        else:
                            if text_template is None:
                                text_template = chain_meta
                            leading_punct.append(match.group())
                        start = match.end()
                    if start < len(text):
                        if text_template is None:
                            text_template = chain_meta
                        text_parts.append(text[start:])
                else:
                    flushed = flush_text()
                    if flushed is not None:
                        yield flushed
                    yield chain_meta.derive(attach_replies([copy.deepcopy(comp)]))

        flushed = flush_text()
        if flushed is not None:
            yield flushed
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()


async def collect_stream(
    chunks: AsyncIterable[MessageChain],
) -> MessageChain | None:
    """Collect a stream into a single owned MessageChain for single-message transports.

    Adjacent Plain components are coalesced without reordering text across
    non-text components, and ``break`` frames do not split the output.

    Args:
        chunks: Incoming async iterable of message deltas.

    Returns:
        A single owned MessageChain, or None when the stream has no sendable content.
    """
    async for message in _iter_buffered_messages(chunks, split_segments=False):
        return message
    return None
