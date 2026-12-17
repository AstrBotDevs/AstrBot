from __future__ import annotations

import json
import re
from typing import Any, TypedDict

from astrbot.core.message.components import (
    At,
    AtAll,
    Face,
    File,
    Forward,
    Image,
    Node,
    Nodes,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.utils.string_utils import normalize_and_dedupe_strings

from .image_refs import looks_like_image_file_name
from .settings import SETTINGS, QuotedMessageParserSettings

_FORWARD_PLACEHOLDER_PATTERN = re.compile(
    r"^(?:[\(\[]?[^\]:\)]*[\)\]]?\s*:\s*)?\[(?:forward message|转发消息|合并转发)\]$",
    flags=re.IGNORECASE,
)


class ParsedOneBotPayload(TypedDict):
    text: str | None
    forward_ids: list[str]
    image_refs: list[str]


def _build_parsed_payload(
    text: str | None,
    forward_ids: list[str] | None = None,
    image_refs: list[str] | None = None,
) -> ParsedOneBotPayload:
    return {
        "text": text,
        "forward_ids": forward_ids or [],
        "image_refs": image_refs or [],
    }


def _join_text_parts(parts: list[str]) -> str | None:
    text = "".join(parts).strip()
    return text or None


def _find_first_reply_component(event: AstrMessageEvent) -> Reply | None:
    for comp in event.message_obj.message:
        if isinstance(comp, Reply):
            return comp
    return None


def _is_forward_placeholder_only_text(text: str | None) -> bool:
    if not isinstance(text, str):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    return all(_FORWARD_PLACEHOLDER_PATTERN.match(line) for line in lines)


def _extract_image_refs_from_component_chain(
    chain: list[Any] | None,
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> list[str]:
    if not isinstance(chain, list) or depth > settings.max_component_chain_depth:
        return []

    image_refs: list[str] = []
    for seg in chain:
        if isinstance(seg, Image):
            for candidate in (seg.url, seg.file, seg.path):
                if isinstance(candidate, str) and candidate.strip():
                    image_refs.append(candidate.strip())
                    break
        elif isinstance(seg, Reply):
            image_refs.extend(
                _extract_image_refs_from_reply_component(
                    seg,
                    depth=depth + 1,
                    settings=settings,
                )
            )
        elif isinstance(seg, Node):
            image_refs.extend(
                _extract_image_refs_from_component_chain(
                    seg.content,
                    depth=depth + 1,
                    settings=settings,
                )
            )
        elif isinstance(seg, Nodes):
            for node in seg.nodes:
                image_refs.extend(
                    _extract_image_refs_from_component_chain(
                        node.content,
                        depth=depth + 1,
                        settings=settings,
                    )
                )

    return normalize_and_dedupe_strings(image_refs)


def _extract_text_from_component_chain(
    chain: list[Any] | None,
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> str | None:
    if not isinstance(chain, list) or depth > settings.max_component_chain_depth:
        return None

    parts: list[str] = []
    for seg in chain:
        if isinstance(seg, Plain):
            if seg.text:
                parts.append(seg.text)
        elif isinstance(seg, At):
            if seg.name:
                parts.append(f"@{seg.name}")
            elif seg.qq:
                parts.append(f"@{seg.qq}")
        elif isinstance(seg, AtAll):
            parts.append("@all")
        elif isinstance(seg, Image):
            parts.append("[Image]")
        elif isinstance(seg, Video):
            parts.append("[Video]")
        elif isinstance(seg, Record):
            parts.append("[Audio]")
        elif isinstance(seg, Face):
            parts.append("[Face]")
        elif isinstance(seg, File):
            file_name = seg.name or "file"
            parts.append(f"[File:{file_name}]")
        elif isinstance(seg, Forward):
            parts.append("[Forward Message]")
        elif isinstance(seg, Reply):
            nested = _extract_text_from_reply_component(
                seg,
                depth=depth + 1,
                settings=settings,
            )
            if nested:
                parts.append(nested)
        elif isinstance(seg, Node):
            node_sender = seg.name or seg.uin or "Unknown User"
            node_text = _extract_text_from_component_chain(
                seg.content,
                depth=depth + 1,
                settings=settings,
            )
            if node_text:
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
                parts.append(f"{node_sender}: {node_text}")
        elif isinstance(seg, Nodes):
            node_lines: list[str] = []
            for node in seg.nodes:
                node_sender = node.name or node.uin or "Unknown User"
                node_text = _extract_text_from_component_chain(
                    node.content,
                    depth=depth + 1,
                    settings=settings,
                )
                if node_text:
                    node_lines.append(f"{node_sender}: {node_text}")
            if node_lines:
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
                parts.append("\n".join(node_lines))

    return _join_text_parts(parts)


def _extract_image_refs_from_reply_component(
    reply: Reply,
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> list[str]:
    for attr in ("chain", "message", "origin", "content"):
        payload = getattr(reply, attr, None)
        image_refs = _extract_image_refs_from_component_chain(
            payload,
            depth=depth,
            settings=settings,
        )
        if image_refs:
            return image_refs
    return []


def _extract_text_from_reply_component(
    reply: Reply,
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> str | None:
    for attr in ("chain", "message", "origin", "content"):
        payload = getattr(reply, attr, None)
        text = _extract_text_from_component_chain(
            payload,
            depth=depth,
            settings=settings,
        )
        if text:
            return text

    if reply.message_str and reply.message_str.strip():
        return reply.message_str.strip()
    return None


def _unwrap_onebot_data(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    return payload


def _extract_text_from_multimsg_json(raw_json: str) -> str | None:
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return None

    if not isinstance(parsed, dict):
        return None
    if parsed.get("app") != "com.tencent.multimsg":
        return None
    config = parsed.get("config")
    if not isinstance(config, dict):
        return None
    if config.get("forward") != 1:
        return None

    meta = parsed.get("meta")
    if not isinstance(meta, dict):
        return None
    detail = meta.get("detail")
    if not isinstance(detail, dict):
        return None
    news_items = detail.get("news")
    if not isinstance(news_items, list):
        return None

    texts: list[str] = []
    for item in news_items:
        if not isinstance(item, dict):
            continue
        text_content = item.get("text")
        if not isinstance(text_content, str):
            continue
        cleaned = text_content.strip().replace("[图片]", "").strip()
        if cleaned:
            texts.append(cleaned)

    return "\n".join(texts).strip() or None


def parse_onebot_segments(
    segments: list[Any],
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> ParsedOneBotPayload:
    text_parts: list[str] = []
    forward_ids: list[str] = []
    image_refs: list[str] = []

    for seg in segments:
        if not isinstance(seg, dict):
            continue

        seg_type = seg.get("type")
        seg_data = seg.get("data", {}) if isinstance(seg.get("data"), dict) else {}

        if seg_type in ("text", "plain"):
            text = seg_data.get("text")
            if isinstance(text, str) and text:
                text_parts.append(text)
        elif seg_type == "at":
            qq = seg_data.get("qq")
            name = seg_data.get("name")
            if str(qq) == "all":
                text_parts.append("@all")
            elif isinstance(name, str) and name.strip():
                text_parts.append(f"@{name.strip()}")
            elif qq is not None and str(qq).strip():
                text_parts.append(f"@{str(qq).strip()}")
        elif seg_type == "image":
            text_parts.append("[Image]")
            candidate = seg_data.get("url") or seg_data.get("file")
            if isinstance(candidate, str) and candidate.strip():
                image_refs.append(candidate.strip())
        elif seg_type == "video":
            text_parts.append("[Video]")
        elif seg_type == "record":
            text_parts.append("[Audio]")
        elif seg_type == "face":
            text_parts.append("[Face]")
        elif seg_type == "mface":
            summary = seg_data.get("summary")
            text_parts.append(
                summary.strip()
                if isinstance(summary, str) and summary.strip()
                else "[Sticker]"
            )
            candidate_url = seg_data.get("url")
            if isinstance(candidate_url, str) and candidate_url.strip():
                image_refs.append(candidate_url.strip())
        elif seg_type == "file":
            file_name = (
                seg_data.get("name")
                or seg_data.get("file_name")
                or seg_data.get("file")
                or "file"
            )
            text_parts.append(f"[File:{file_name}]")
            candidate_url = seg_data.get("url", "")
            if (
                isinstance(candidate_url, str)
                and candidate_url.strip()
                and looks_like_image_file_name(candidate_url)
            ):
                image_refs.append(candidate_url.strip())
            candidate_file = seg_data.get("file")
            if (
                isinstance(candidate_file, str)
                and candidate_file.strip()
                and looks_like_image_file_name(
                    seg_data.get("name") or seg_data.get("file_name") or candidate_file
                )
            ):
                image_refs.append(candidate_file.strip())
        elif seg_type in ("forward", "forward_msg", "nodes"):
            nested_nodes = seg_data.get("content")
            if isinstance(nested_nodes, list) and nested_nodes:
                nested_text, nested_forward_ids, nested_images = (
                    _extract_text_forward_ids_and_images_from_forward_nodes(
                        nested_nodes,
                        depth=depth + 1,
                        settings=settings,
                    )
                )
                if nested_text:
                    text_parts.append(nested_text)
                if nested_forward_ids:
                    forward_ids.extend(nested_forward_ids)
                if nested_images:
                    image_refs.extend(nested_images)
            else:
                fid = seg_data.get("id") or seg_data.get("message_id")
                if isinstance(fid, (str, int)) and str(fid).strip():
                    forward_ids.append(str(fid).strip())
        elif seg_type == "json":
            raw_json = seg_data.get("data")
            if isinstance(raw_json, str) and raw_json.strip():
                raw_json = raw_json.replace("&#44;", ",")
                multimsg_text = _extract_text_from_multimsg_json(raw_json)
                if multimsg_text:
                    text_parts.append(multimsg_text)

    return _build_parsed_payload(
        _join_text_parts(text_parts),
        forward_ids,
        normalize_and_dedupe_strings(image_refs),
    )


_parse_onebot_segments = parse_onebot_segments


def extract_onebot_forward_nodes(payload: dict[str, Any]) -> list[Any]:
    """Unwrap a OneBot ``get_forward_msg`` payload into its raw node list."""
    data = _unwrap_onebot_data(payload)
    nodes = (
        data.get("messages")
        or data.get("message")
        or data.get("nodes")
        or data.get("nodeList")
    )
    return nodes if isinstance(nodes, list) else []


def extract_onebot_node_fields(node: dict[str, Any]) -> tuple[str, list[Any]]:
    """Extract normalized ``(sender_name, segments)`` from one OneBot forward node.

    Supports both flat message dicts (``{"sender": ..., "message": ...}``) and
    OneBot v11 node segment dicts (``{"type": "node", "data": {...}}``).
    """
    node_data = node.get("data") if isinstance(node.get("data"), dict) else node
    sender = node.get("sender") if isinstance(node.get("sender"), dict) else None
    if sender is None and isinstance(node_data.get("sender"), dict):
        sender = node_data.get("sender")
    if not isinstance(sender, dict):
        sender = {}

    sender_name = str(
        sender.get("nickname")
        or sender.get("card")
        or sender.get("user_id")
        or node_data.get("nickname")
        or node_data.get("name")
        or node_data.get("user_id")
        or node_data.get("uin")
        or "Unknown User"
    )

    raw_content = (
        node.get("message")
        or node.get("content")
        or node_data.get("message")
        or node_data.get("content")
        or []
    )
    chain: list[Any] = []
    if isinstance(raw_content, list):
        chain = raw_content
    elif isinstance(raw_content, str):
        raw_content = raw_content.strip()
        if raw_content:
            try:
                parsed = json.loads(raw_content)
            except Exception:
                parsed = None
            if isinstance(parsed, list):
                chain = parsed
            else:
                chain = [{"type": "text", "data": {"text": raw_content}}]

    return sender_name, chain


def _extract_text_forward_ids_and_images_from_forward_nodes(
    nodes: list[Any],
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> tuple[str | None, list[str], list[str]]:
    if not isinstance(nodes, list) or depth > settings.max_forward_node_depth:
        return None, [], []

    texts: list[str] = []
    forward_ids: list[str] = []
    image_refs: list[str] = []
    indent = "  " * depth

    for node in nodes:
        if not isinstance(node, dict):
            continue

        sender_name, chain = extract_onebot_node_fields(node)
        parsed_segments = parse_onebot_segments(
            chain,
            depth=depth,
            settings=settings,
        )
        node_text = parsed_segments["text"]
        node_forward_ids = parsed_segments["forward_ids"]
        node_images = parsed_segments["image_refs"]
        if node_text:
            texts.append(f"{indent}{sender_name}: {node_text}")
        if node_forward_ids:
            forward_ids.extend(node_forward_ids)
        if node_images:
            image_refs.extend(node_images)

    return (
        "\n".join(texts).strip() or None,
        normalize_and_dedupe_strings(forward_ids),
        normalize_and_dedupe_strings(image_refs),
    )


def _parse_onebot_get_msg_payload(
    payload: dict[str, Any],
    *,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> ParsedOneBotPayload:
    data = _unwrap_onebot_data(payload)
    segments = data.get("message") or data.get("messages")
    if isinstance(segments, list):
        return parse_onebot_segments(segments, settings=settings)

    text: str | None = None
    if isinstance(segments, str) and segments.strip():
        text = segments.strip()
    else:
        raw = data.get("raw_message")
        if isinstance(raw, str) and raw.strip():
            text = raw.strip()
    return _build_parsed_payload(text)


def _parse_onebot_get_forward_payload(
    payload: dict[str, Any],
    *,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> ParsedOneBotPayload:
    nodes = extract_onebot_forward_nodes(payload)
    if not nodes:
        return _build_parsed_payload(None)

    text, forward_ids, image_refs = (
        _extract_text_forward_ids_and_images_from_forward_nodes(
            nodes,
            settings=settings,
        )
    )
    return _build_parsed_payload(text, forward_ids, image_refs)


class ReplyChainParser:
    def __init__(self, settings: QuotedMessageParserSettings = SETTINGS):
        self._settings = settings

    @staticmethod
    def find_first_reply_component(event: AstrMessageEvent) -> Reply | None:
        return _find_first_reply_component(event)

    @staticmethod
    def is_forward_placeholder_only_text(text: str | None) -> bool:
        return _is_forward_placeholder_only_text(text)

    def extract_text_from_reply_component(
        self,
        reply: Reply,
        *,
        depth: int = 0,
    ) -> str | None:
        return _extract_text_from_reply_component(
            reply,
            depth=depth,
            settings=self._settings,
        )

    def format_embedded_replies(self, event: AstrMessageEvent) -> str:
        """Format locally available replies for text-only Agent input.

        Args:
            event: Message containing the quoted components.

        Returns:
            Quoted text with sender labels, or an empty string when unavailable.
        """
        quotes = []
        for component in event.message_obj.message:
            if isinstance(component, Reply) and (
                text := self.extract_text_from_reply_component(component)
            ):
                sender = (
                    f"({component.sender_nickname}): "
                    if component.sender_nickname
                    else ""
                )
                quotes.append(f"<Quoted Message>\n{sender}{text}\n</Quoted Message>")
        return "\n\n".join(quotes)

    def extract_image_refs_from_reply_component(
        self,
        reply: Reply,
        *,
        depth: int = 0,
    ) -> list[str]:
        return _extract_image_refs_from_reply_component(
            reply,
            depth=depth,
            settings=self._settings,
        )


class OneBotPayloadParser:
    def __init__(self, settings: QuotedMessageParserSettings = SETTINGS):
        self._settings = settings

    def parse_get_msg_payload(self, payload: dict[str, Any]) -> ParsedOneBotPayload:
        return _parse_onebot_get_msg_payload(payload, settings=self._settings)

    def parse_get_forward_payload(
        self,
        payload: dict[str, Any],
    ) -> ParsedOneBotPayload:
        return _parse_onebot_get_forward_payload(payload, settings=self._settings)
