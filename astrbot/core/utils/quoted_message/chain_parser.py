from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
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
_XML_UNSAFE_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", flags=re.IGNORECASE)
_XML_MSG_TAG_RE = re.compile(r"<msg\b([^>]*)>", flags=re.IGNORECASE | re.DOTALL)
_XML_SOURCE_TAG_RE = re.compile(r"<source\b([^>]*)>", flags=re.IGNORECASE | re.DOTALL)
_XML_ATTR_RE = re.compile(r'([A-Za-z_][\w:-]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
_XML_TITLE_RE = re.compile(
    r"<title\b[^>]*>(.*?)</title>", flags=re.IGNORECASE | re.DOTALL
)
_XML_SUMMARY_RE = re.compile(
    r"<summary\b[^>]*>(.*?)</summary>", flags=re.IGNORECASE | re.DOTALL
)
_FORWARD_ID_FIELD_ALIASES = ("id", "message_id", "resid", "res_id", "forward_id")


class ParsedOneBotPayload(TypedDict):
    text: str | None
    forward_ids: list[str]
    image_refs: list[str]
    forward_previews: list[tuple[list[str], str]]


def _build_parsed_payload(
    text: str | None,
    forward_ids: list[str] | None = None,
    image_refs: list[str] | None = None,
    forward_previews: list[tuple[list[str], str]] | None = None,
) -> ParsedOneBotPayload:
    return {
        "text": text,
        "forward_ids": forward_ids or [],
        "image_refs": image_refs or [],
        "forward_previews": forward_previews or [],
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
            if (
                not (isinstance(seg.id, str) and seg.id.strip())
                and isinstance(getattr(seg, "preview_text", None), str)
                and seg.preview_text.strip()
            ):
                parts.append(seg.preview_text.strip())
            else:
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


def extract_forward_id_candidates(seg_data: Mapping[str, Any] | None) -> list[str]:
    """Extract ordered, deduplicated candidate forward IDs from a segment data dict."""
    if not isinstance(seg_data, Mapping):
        return []
    candidates: list[str] = []
    for key in _FORWARD_ID_FIELD_ALIASES:
        raw = seg_data.get(key)
        if isinstance(raw, (str, int)) and not isinstance(raw, bool):
            text = str(raw).strip()
            if text:
                candidates.append(text)
    return normalize_and_dedupe_strings(candidates)


def _format_card_preview(
    *,
    source: str,
    lines: list[str],
    summary: str,
    fallback: str = "",
) -> str | None:
    clean_source = source.strip()
    clean_summary = summary.strip()
    clean_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if clean_source and stripped == clean_source:
            continue
        if stripped not in clean_lines:
            clean_lines.append(stripped)

    if clean_source or clean_lines or clean_summary:
        header = (
            f"[嵌套聊天记录（卡片摘要）: {clean_source}]"
            if clean_source
            else "[嵌套聊天记录（卡片摘要）]"
        )
        parts = [header, *clean_lines]
        if clean_summary and clean_summary not in clean_lines:
            parts.append(f"（{clean_summary}）")
        return "\n".join(parts)

    clean_fallback = fallback.strip()
    if clean_fallback:
        return f"[嵌套聊天记录（卡片摘要）: {clean_fallback}]"
    return None


def parse_multimsg_json_card(
    raw_json: str | Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Parse a QQ ``com.tencent.multimsg`` JSON card into forward IDs and structured preview."""
    if isinstance(raw_json, Mapping):
        parsed: Any = raw_json
    elif isinstance(raw_json, str) and raw_json.strip():
        cleaned = raw_json.replace("&#44;", ",").strip()
        try:
            parsed = json.loads(cleaned)
        except Exception:
            return None
    else:
        return None

    if not isinstance(parsed, Mapping):
        return None

    app = parsed.get("app")
    config = parsed.get("config")
    meta = parsed.get("meta")
    detail = meta.get("detail") if isinstance(meta, Mapping) else None

    is_multimsg = app == "com.tencent.multimsg" or (
        isinstance(config, Mapping) and config.get("forward") == 1
    )
    if not is_multimsg:
        return None

    forward_ids: list[str] = []
    if isinstance(detail, Mapping):
        for key in ("resid", "resId", "res_id", "uniseq"):
            val = detail.get(key)
            if isinstance(val, (str, int)) and not isinstance(val, bool):
                text = str(val).strip()
                if text:
                    forward_ids.append(text)

    extra_raw = parsed.get("extra")
    extra_obj: Mapping[str, Any] | None = None
    if isinstance(extra_raw, Mapping):
        extra_obj = extra_raw
    elif isinstance(extra_raw, str) and extra_raw.strip():
        try:
            decoded_extra = json.loads(extra_raw.replace("&#44;", ","))
            if isinstance(decoded_extra, Mapping):
                extra_obj = decoded_extra
        except Exception:
            extra_obj = None
    if isinstance(extra_obj, Mapping):
        for key in ("resid", "res_id", "filename"):
            val = extra_obj.get(key)
            if isinstance(val, (str, int)) and not isinstance(val, bool):
                text = str(val).strip()
                if text:
                    forward_ids.append(text)

    forward_ids = normalize_and_dedupe_strings(forward_ids)

    source = ""
    news_lines: list[str] = []
    summary = ""
    if isinstance(detail, Mapping):
        raw_source = detail.get("source")
        if isinstance(raw_source, str):
            source = raw_source.strip()
        raw_summary = detail.get("summary")
        if isinstance(raw_summary, str):
            summary = raw_summary.strip()
        raw_news = detail.get("news")
        if isinstance(raw_news, list):
            for item in raw_news:
                if not isinstance(item, Mapping):
                    continue
                text_val = item.get("text")
                if isinstance(text_val, str) and text_val.strip():
                    news_lines.append(text_val.strip())

    fallback_label = ""
    for key in ("prompt", "desc"):
        val = parsed.get(key)
        if isinstance(val, str) and val.strip():
            fallback_label = val.strip()
            break

    preview_text = _format_card_preview(
        source=source,
        lines=news_lines,
        summary=summary,
        fallback=fallback_label,
    )
    if not forward_ids and not preview_text:
        return None
    return {
        "forward_ids": forward_ids,
        "source": source,
        "news": news_lines,
        "summary": summary,
        "preview_text": preview_text,
    }


def _extract_xml_attrs(attr_text: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for key, dbl, sgl in _XML_ATTR_RE.findall(attr_text):
        attrs[key] = html.unescape(dbl if dbl else sgl).strip()
    return attrs


def parse_multimsg_xml_card(raw_xml: str | None) -> dict[str, Any] | None:
    """Safely parse a QQ ``serviceID="35"`` / ``viewMultiMsg`` XML forward card.

    Rejects DTD/ENTITY declarations before XML parsing and falls back to regex
    extraction when QQ XML contains unescaped characters.
    """
    if not isinstance(raw_xml, str) or not raw_xml.strip():
        return None
    text = raw_xml.replace("&#44;", ",").strip()
    if "<msg" not in text.lower():
        return None

    msg_attrs: dict[str, str] = {}
    source_name = ""
    titles: list[str] = []
    summaries: list[str] = []

    parsed_ok = False
    if not _XML_UNSAFE_DECL_RE.search(text):
        try:
            root = ET.fromstring(text)
            if root.tag.lower().endswith("msg"):
                parsed_ok = True
                msg_attrs = {k: str(v).strip() for k, v in root.attrib.items()}
                for elem in root.iter():
                    tag = elem.tag.rsplit("}", 1)[-1].lower()
                    if tag == "title" and elem.text and elem.text.strip():
                        titles.append(elem.text.strip())
                    elif tag == "summary" and elem.text and elem.text.strip():
                        summaries.append(elem.text.strip())
                    elif tag == "source":
                        name_attr = elem.attrib.get("name", "").strip()
                        if name_attr and not source_name:
                            source_name = name_attr
        except ET.ParseError:
            parsed_ok = False

    if not parsed_ok:
        msg_match = _XML_MSG_TAG_RE.search(text)
        if not msg_match:
            return None
        msg_attrs = _extract_xml_attrs(msg_match.group(1))
        src_match = _XML_SOURCE_TAG_RE.search(text)
        if src_match:
            source_name = _extract_xml_attrs(src_match.group(1)).get("name", "")
        titles = [
            html.unescape(m).strip()
            for m in _XML_TITLE_RE.findall(text)
            if html.unescape(m).strip()
        ]
        summaries = [
            html.unescape(m).strip()
            for m in _XML_SUMMARY_RE.findall(text)
            if html.unescape(m).strip()
        ]

    service_id = msg_attrs.get("serviceID", "") or msg_attrs.get("serviceid", "")
    action = (msg_attrs.get("action", "") or "").lower()
    m_resid = msg_attrs.get("m_resid", "") or msg_attrs.get("resid", "")
    m_filename = msg_attrs.get("m_fileName", "") or msg_attrs.get("m_filename", "")
    brief = msg_attrs.get("brief", "")

    is_multimsg = (
        service_id == "35"
        or action == "viewmultimsg"
        or bool(m_resid)
        or (
            "聊天记录" in brief
            and bool(m_filename or titles or summaries or source_name)
        )
    )
    if not is_multimsg:
        return None

    forward_ids = normalize_and_dedupe_strings(
        [val for val in (m_resid, m_filename) if val]
    )
    preview_text = _format_card_preview(
        source=source_name,
        lines=titles,
        summary=summaries[0] if summaries else "",
        fallback=brief,
    )
    if not forward_ids and not preview_text:
        return None
    return {
        "forward_ids": forward_ids,
        "source": source_name,
        "titles": titles,
        "summaries": summaries,
        "preview_text": preview_text,
    }


def extract_xml_card_preview(raw_xml: str | None) -> str | None:
    """Extract a concise readable preview from a non-multimsg XML card if available."""
    if not isinstance(raw_xml, str) or not raw_xml.strip():
        return None
    text = raw_xml.replace("&#44;", ",").strip()
    msg_match = _XML_MSG_TAG_RE.search(text)
    brief = _extract_xml_attrs(msg_match.group(1)).get("brief", "") if msg_match else ""
    titles = [
        html.unescape(m).strip()
        for m in _XML_TITLE_RE.findall(text)
        if html.unescape(m).strip()
    ]
    summaries = [
        html.unescape(m).strip()
        for m in _XML_SUMMARY_RE.findall(text)
        if html.unescape(m).strip()
    ]
    parts: list[str] = []
    if titles:
        parts.append(titles[0])
    if summaries and summaries[0] not in parts:
        parts.append(summaries[0])
    if not parts and brief:
        parts.append(brief)
    return " - ".join(parts).strip() or None


def _extract_text_from_multimsg_json(raw_json: str) -> str | None:
    card = parse_multimsg_json_card(raw_json)
    if card is None:
        return None
    return card.get("preview_text")


def parse_onebot_segments(
    segments: list[Any],
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> ParsedOneBotPayload:
    text_parts: list[str] = []
    forward_ids: list[str] = []
    image_refs: list[str] = []
    forward_previews: list[tuple[list[str], str]] = []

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
        elif seg_type in ("forward", "forward_msg", "node", "nodes"):
            nested_nodes = seg_data.get("content")
            if seg_type == "node" and (
                nested_nodes is not None or seg_data.get("message") is not None
            ):
                nested_text, nested_forward_ids, nested_images, nested_previews = (
                    _extract_text_forward_ids_and_images_from_forward_nodes(
                        [seg],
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
                if nested_previews:
                    forward_previews.extend(nested_previews)
            elif isinstance(nested_nodes, list) and nested_nodes:
                nested_text, nested_forward_ids, nested_images, nested_previews = (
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
                if nested_previews:
                    forward_previews.extend(nested_previews)
            else:
                forward_ids.extend(extract_forward_id_candidates(seg_data))
        elif seg_type == "json":
            raw_json = seg_data.get("data")
            card = parse_multimsg_json_card(raw_json)
            if card is not None:
                if card["forward_ids"]:
                    forward_ids.extend(card["forward_ids"])
                    if card["preview_text"]:
                        forward_previews.append(
                            (list(card["forward_ids"]), card["preview_text"])
                        )
                elif card["preview_text"]:
                    text_parts.append(card["preview_text"])
            elif isinstance(raw_json, str) and raw_json.strip():
                try:
                    ark = json.loads(raw_json.replace("&#44;", ","))
                except Exception:
                    ark = None
                if isinstance(ark, dict):
                    prompt = ark.get("prompt") or ark.get("desc")
                    if isinstance(prompt, str) and prompt.strip():
                        text_parts.append(prompt.strip())
        elif seg_type == "xml":
            raw_xml = seg_data.get("data") or seg_data.get("xml")
            card = (
                parse_multimsg_xml_card(raw_xml) if isinstance(raw_xml, str) else None
            )
            if card is not None:
                if card["forward_ids"]:
                    forward_ids.extend(card["forward_ids"])
                    if card["preview_text"]:
                        forward_previews.append(
                            (list(card["forward_ids"]), card["preview_text"])
                        )
                elif card["preview_text"]:
                    text_parts.append(card["preview_text"])
            elif isinstance(raw_xml, str):
                xml_preview = extract_xml_card_preview(raw_xml)
                if xml_preview:
                    text_parts.append(xml_preview)

    return _build_parsed_payload(
        _join_text_parts(text_parts),
        forward_ids,
        normalize_and_dedupe_strings(image_refs),
        forward_previews,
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
            elif (
                isinstance(parsed, dict)
                and parse_multimsg_json_card(parsed) is not None
            ):
                chain = [{"type": "json", "data": {"data": raw_content}}]
            elif (
                raw_content.lstrip().lower().startswith(("<?xml", "<msg"))
                and parse_multimsg_xml_card(raw_content) is not None
            ):
                chain = [{"type": "xml", "data": {"data": raw_content}}]
            else:
                chain = [{"type": "text", "data": {"text": raw_content}}]

    return sender_name, chain


def _extract_text_forward_ids_and_images_from_forward_nodes(
    nodes: list[Any],
    *,
    depth: int = 0,
    settings: QuotedMessageParserSettings = SETTINGS,
) -> tuple[str | None, list[str], list[str], list[tuple[list[str], str]]]:
    if not isinstance(nodes, list) or depth > settings.max_forward_node_depth:
        return None, [], [], []

    texts: list[str] = []
    forward_ids: list[str] = []
    image_refs: list[str] = []
    forward_previews: list[tuple[list[str], str]] = []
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
        node_previews = parsed_segments["forward_previews"]
        if node_text:
            texts.append(f"{indent}{sender_name}: {node_text}")
        if node_forward_ids:
            forward_ids.extend(node_forward_ids)
        if node_images:
            image_refs.extend(node_images)
        if node_previews:
            forward_previews.extend(node_previews)

    return (
        "\n".join(texts).strip() or None,
        normalize_and_dedupe_strings(forward_ids),
        normalize_and_dedupe_strings(image_refs),
        forward_previews,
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

    text, forward_ids, image_refs, forward_previews = (
        _extract_text_forward_ids_and_images_from_forward_nodes(
            nodes,
            settings=settings,
        )
    )
    return _build_parsed_payload(text, forward_ids, image_refs, forward_previews)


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
