import asyncio
import datetime
import json
import random
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from astrbot import logger
from astrbot.api import star
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import (
    At,
    AtAll,
    Face,
    File,
    Forward,
    Image,
    Json,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.api.platform import MessageType
from astrbot.api.provider import Provider, ProviderRequest
from astrbot.core.agent.message import TextPart
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager

"""
Group chat context awareness.
"""

GROUP_HISTORY_HEADER = (
    "<system_reminder>"
    "You are in a group chat. "
    "Below is the recent undelivered group chat context:\n"
    "--- BEGIN CONTEXT---\n"
)
GROUP_HISTORY_FOOTER = "\n--- END CONTEXT ---\n</system_reminder>"
DEFAULT_GROUP_MESSAGE_MAX_CNT = 1000
# One grace period for the whole request, regardless of the number of images.
_CAPTION_WAIT_SECONDS = 2.0


@dataclass(slots=True)
class _PendingCaption:
    parts: list[str]
    done: asyncio.Future[None]


class GroupChatContext:
    def __init__(self, acm: AstrBotConfigManager, context: star.Context) -> None:
        self.acm = acm
        self.context = context
        self.raw_records: dict[str, deque[str]] = defaultdict(deque)
        self._record_ids: dict[str, deque[str]] = defaultdict(deque)
        self._record_seqs: dict[str, deque[int]] = defaultdict(deque)
        self._max_records: dict[str, int] = {}
        self._next_seq: int = 0
        self._pending_captions: dict[str, _PendingCaption] = {}

    def cfg(self, event: AstrMessageEvent):
        cfg = self.context.get_config(umo=event.unified_msg_origin)
        group_context_cfg = cfg["provider_ltm_settings"]
        image_caption_prompt = group_context_cfg.get("image_caption_prompt")
        if (
            not isinstance(image_caption_prompt, str)
            or not image_caption_prompt.strip()
        ):
            image_caption_prompt = cfg["provider_settings"]["image_caption_prompt"]
        image_caption_provider_id = group_context_cfg.get("image_caption_provider_id")
        image_caption = group_context_cfg["image_caption"] and bool(
            image_caption_provider_id
        )
        active_reply = group_context_cfg["active_reply"]
        enable_active_reply = active_reply.get("enable", False)
        ar_method = active_reply["method"]
        ar_possibility = active_reply["possibility_reply"]
        ar_prompt = active_reply.get("prompt", "")
        ar_whitelist = active_reply.get("whitelist", [])
        return {
            "group_message_max_cnt": _positive_int(
                group_context_cfg.get(
                    "group_message_max_cnt",
                    DEFAULT_GROUP_MESSAGE_MAX_CNT,
                ),
                DEFAULT_GROUP_MESSAGE_MAX_CNT,
            ),
            "image_caption": image_caption,
            "image_caption_prompt": image_caption_prompt,
            "image_caption_provider_id": image_caption_provider_id,
            "enable_active_reply": enable_active_reply,
            "ar_method": ar_method,
            "ar_possibility": ar_possibility,
            "ar_prompt": ar_prompt,
            "ar_whitelist": ar_whitelist,
        }

    async def get_image_caption(
        self,
        image_url: str,
        image_caption_provider_id: str,
        image_caption_prompt: str,
    ) -> str:
        if not image_caption_provider_id:
            provider = await self.context.get_using_provider_async()
        else:
            provider = self.context.get_provider_by_id(image_caption_provider_id)
            if not provider:
                raise Exception(f"没有找到 ID 为 {image_caption_provider_id} 的提供商")
        if not isinstance(provider, Provider):
            raise Exception(f"提供商类型错误({type(provider)})，无法获取图片描述")
        # Passive group image captioning is best-effort; fail fast on errors.
        response = await provider.text_chat(
            prompt=image_caption_prompt,
            session_id=uuid.uuid4().hex,
            image_urls=[image_url],
            persist=False,
            request_max_retries=1,
        )
        return response.completion_text

    async def need_active_reply(self, event: AstrMessageEvent) -> bool:
        cfg = self.cfg(event)
        if not cfg["enable_active_reply"]:
            return False
        if event.get_message_type() != MessageType.GROUP_MESSAGE:
            return False
        if event.is_at_or_wake_command:
            return False
        if cfg["ar_whitelist"] and (
            event.unified_msg_origin not in cfg["ar_whitelist"]
            and (
                event.get_group_id() and event.get_group_id() not in cfg["ar_whitelist"]
            )
        ):
            return False
        match cfg["ar_method"]:
            case "possibility_reply":
                return random.random() < cfg["ar_possibility"]
        return False

    async def remove_session(self, event: AstrMessageEvent) -> int:
        return self.clear_session(event.unified_msg_origin)

    def clear_session(self, umo: str) -> int:
        """Discard pending observations for one message origin.

        Args:
            umo: Unified message origin whose conversation was cleared.

        Returns:
            Number of discarded observations.
        """
        records = self.raw_records.pop(umo, None)
        self._record_ids.pop(umo, None)
        self._record_seqs.pop(umo, None)
        self._max_records.pop(umo, None)
        return len(records) if records else 0

    def clear_platform(self, platform_id: str) -> None:
        """Discard all buffered observations owned by one adapter instance.

        Args:
            platform_id: Exact platform instance ID being cleaned up.
        """
        for umo in list(self.raw_records):
            if umo.partition(":")[0] == platform_id:
                self.clear_session(umo)

    async def handle_message(self, event: AstrMessageEvent) -> None:
        if event.get_message_type() != MessageType.GROUP_MESSAGE:
            return

        umo = event.unified_msg_origin
        cfg = self.cfg(event)
        max_cnt = cfg["group_message_max_cnt"]
        self._max_records[umo] = max_cnt
        parts, images = self._format_message(event)
        final_message = "".join(parts)
        records = self.raw_records[umo]
        record_ids = self._record_ids[umo]
        seqs = self._record_seqs[umo]
        record_id = uuid.uuid4().hex
        self._next_seq += 1
        records.append(final_message)
        record_ids.append(record_id)
        seqs.append(self._next_seq)
        _trim_left(records, max_cnt, record_ids, seqs)
        event.set_extra("_group_context_record_id", record_id)

        if images and cfg["image_caption"]:
            pending = _PendingCaption(
                parts=parts,
                done=asyncio.get_running_loop().create_future(),
            )
            self._pending_captions[record_id] = pending
            try:
                for index, image in images:
                    if self.raw_records.get(umo) is not records:
                        break
                    url = image.url or image.file
                    if not url:
                        logger.error("Missing URL for group image caption.")
                        continue
                    try:
                        caption = await self.get_image_caption(
                            url,
                            cfg["image_caption_provider_id"],
                            cfg["image_caption_prompt"],
                        )
                    except Exception as e:
                        logger.error("Failed to caption a group image: %s", e)
                        continue
                    if self.raw_records.get(umo) is not records:
                        break
                    if caption:
                        parts[index] = f" [Image: {caption}]"
                        final_message = "".join(parts)
                        if record_id in record_ids:
                            records[record_ids.index(record_id)] = final_message
            finally:
                self._pending_captions.pop(record_id, None)
                if not pending.done.done():
                    pending.done.set_result(None)

        logger.debug(f"group_chat_context | {umo} | {final_message}")

    async def on_req_llm(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        umo = event.unified_msg_origin
        record_id = event.get_extra("_group_context_record_id", None)
        record_ids = self._record_ids.get(umo)
        if (
            not isinstance(record_id, str)
            or not record_ids
            or record_id not in record_ids
        ):
            return

        # Reserve this request's prefix before waiting so concurrent requests
        # only claim newer messages and avoid duplicate injection.
        records = self.raw_records[umo]
        seqs = self._record_seqs[umo]
        claimed: list[tuple[int, str, str, _PendingCaption | None]] = []
        while True:
            source_id = record_ids.popleft()
            text = records.popleft()
            seq = seqs.popleft() if seqs else 0
            claimed.append(
                (seq, source_id, text, self._pending_captions.get(source_id))
            )
            if source_id == record_id:
                break

        context_entries = claimed[:-1]
        wait_futures = [
            pending.done
            for _, _, _, pending in context_entries
            if pending is not None and not pending.done.done()
        ]

        if wait_futures:
            try:
                await asyncio.wait(
                    wait_futures,
                    timeout=_CAPTION_WAIT_SECONDS,
                )
            except BaseException:
                # Roll back only the waiting-phase reservation before anything
                # is appended to `req`; post-delivery LLM failures are outside
                # GroupChatContext's scope.
                if self.raw_records.get(umo) is records:
                    restored = [
                        (
                            seq,
                            source_id,
                            "".join(pending.parts) if pending is not None else text,
                        )
                        for seq, source_id, text, pending in claimed
                    ]
                    existing = [
                        (
                            seqs.popleft() if seqs else 0,
                            record_ids.popleft(),
                            records.popleft(),
                        )
                        for _ in range(len(record_ids))
                    ]
                    for seq, source_id, text in sorted(
                        (*restored, *existing),
                        key=lambda item: item[0],
                    ):
                        seqs.append(seq)
                        record_ids.append(source_id)
                        records.append(text)
                    _trim_left(
                        records,
                        self._max_records.get(umo, DEFAULT_GROUP_MESSAGE_MAX_CNT),
                        record_ids,
                        seqs,
                    )
                raise

            if self.raw_records.get(umo) is not records:
                return

        if context_entries:
            records_to_inject = [
                "".join(pending.parts) if pending is not None else text
                for _, _, text, pending in context_entries
            ]
            req.extra_user_content_parts.append(
                TextPart(text=_format_group_history_block(records_to_inject))
            )

    def _format_message(
        self, event: AstrMessageEvent
    ) -> tuple[list[str], list[tuple[int, Image]]]:
        datetime_str = datetime.datetime.now().strftime("%H:%M:%S")
        parts = [f"[{event.message_obj.sender.nickname}/{datetime_str}]: "]
        images: list[tuple[int, Image]] = []

        for comp in event.get_messages():
            if isinstance(comp, Plain):
                parts.append(f" {comp.text}")
            elif isinstance(comp, Image):
                images.append((len(parts), comp))
                parts.append(" [Image]")
            elif isinstance(comp, Json):
                card_data = comp.data
                if isinstance(card_data, dict) and isinstance(
                    card_data.get("data"), str
                ):
                    try:
                        nested_data = json.loads(card_data["data"])
                        if isinstance(nested_data, dict):
                            card_data = nested_data
                    except json.JSONDecodeError:
                        pass

                detail = {}
                if isinstance(card_data, dict):
                    meta = card_data.get("meta")
                    if isinstance(meta, dict):
                        candidate = meta.get("detail_1") or meta.get("news")
                        if isinstance(candidate, dict):
                            detail = candidate

                fields = []
                for label, value in (
                    ("Title", detail.get("title")),
                    ("Description", detail.get("desc")),
                    ("URL", detail.get("qqdocurl") or detail.get("jumpUrl")),
                ):
                    if isinstance(value, str) and value.strip():
                        normalized = " ".join(value.split())
                        fields.append(f"{label}: {_truncate_reply_text(normalized)}")
                suffix = f": {'; '.join(fields)}" if fields else ""
                parts.append(f" [Shared Card{suffix}]")
            elif isinstance(comp, At):
                is_at_self = str(comp.qq) in (
                    event.get_self_id(),
                    "all",
                )
                if is_at_self:
                    parts[0] += "⚠️[DIRECTED AT YOU] "
                parts.append(f" [At: {comp.name}]")
            elif isinstance(comp, Reply):
                if comp.message_str:
                    parts.append(
                        f" [Quote({comp.sender_nickname}: {_truncate_reply_text(comp.message_str)})]"
                    )
                elif comp.chain:
                    chain_desc = _describe_chain(comp.chain)
                    parts.append(f" [Quote({comp.sender_nickname}: {chain_desc})]")
                else:
                    parts.append(" [Quote]")

        return parts, images


_MAX_REPLY_TEXT_LENGTH = 200


def _describe_chain(chain: list) -> str:
    """Summarize message chain content for quoted reply display."""
    desc = []
    for c in chain:
        if isinstance(c, Plain) and getattr(c, "text", None):
            desc.append(c.text)
        elif isinstance(c, Image):
            desc.append("[Image]")
        elif isinstance(c, At):
            name = getattr(c, "name", "") or getattr(c, "qq", "")
            desc.append(f"[At: {name}]")
        elif isinstance(c, Record):
            desc.append("[Voice]")
        elif isinstance(c, Video):
            desc.append("[Video]")
        elif isinstance(c, File):
            desc.append(f"[File: {getattr(c, 'name', '') or ''}]")
        elif isinstance(c, Forward):
            desc.append("[Forward]")
        elif isinstance(c, AtAll):
            desc.append("[At: All]")
        elif isinstance(c, Face):
            desc.append(f"[Sticker: {getattr(c, 'id', '')}]")
        elif isinstance(c, Reply):
            desc.append("[Quote]")
        else:
            desc.append(f"[{c.__class__.__name__}]")
    return "".join(desc) or "[Unknown]"


def _truncate_reply_text(text: str) -> str:
    """Truncate overly long quoted reply text."""
    if len(text) <= _MAX_REPLY_TEXT_LENGTH:
        return text
    return text[:_MAX_REPLY_TEXT_LENGTH] + "..."


def _positive_int(value, fallback: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _trim_left(
    records: deque[str],
    max_records: int,
    record_ids: deque[str] | None = None,
    record_seqs: deque[int] | None = None,
) -> None:
    while len(records) > max_records:
        records.popleft()
        if record_ids:
            record_ids.popleft()
        if record_seqs:
            record_seqs.popleft()


def _format_group_history_block(records: list[str]) -> str:
    return GROUP_HISTORY_HEADER + "\n".join(records) + GROUP_HISTORY_FOOTER
