import asyncio
import base64
import copy
import json
import logging
import os
import random
import re
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import aiofiles
import botpy
import botpy.errors
import botpy.message
import botpy.types
import botpy.types.message
from botpy import Client
from botpy.http import Route
from botpy.interaction import Interaction
from botpy.types import message
from botpy.types.message import MarkdownPayload, Media
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import (
    ActionRow,
    At,
    Button,
    File,
    Image,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.api.platform import AstrBotMessage, Group, PlatformMetadata
from astrbot.core.platform.button_interaction import encode_button_callback
from astrbot.core.platform.sources.qqofficial.qqofficial_chunked_upload import (
    QQOFFICIAL_CHUNKED_UPLOAD_THRESHOLD,
    QQOfficialChunkedUploader,
)
from astrbot.core.utils.media_utils import MediaResolver, file_uri_to_path, is_file_uri

from .qqofficial_group_info import get_qq_group


class APIReturnNoneError(Exception):
    pass


_IMAGE_UPLOAD_MAX_ATTEMPTS = 3


def _patch_qq_botpy_formdata() -> None:
    """Patch qq-botpy for aiohttp>=3.12 compatibility.

    qq-botpy 1.2.1 defines botpy.http._FormData._gen_form_data() and expects
    aiohttp.FormData to have a private flag named _is_processed, which is no
    longer present in newer aiohttp versions.
    """

    try:
        from botpy.http import _FormData  # type: ignore

        if not hasattr(_FormData, "_is_processed"):
            setattr(_FormData, "_is_processed", False)
    except Exception:
        logger.debug("[QQOfficial] Skip botpy FormData patch.")


_patch_qq_botpy_formdata()


def _qqofficial_retry(max_attempts: int = 5, *, log_retries: bool = True):
    """Retry decorator for QQ Official API transient errors (HTTP 500/504)"""
    return retry(
        retry=retry_if_exception_type(
            (
                botpy.errors.ServerError,
                botpy.errors.SequenceNumberError,
                OSError,
                asyncio.TimeoutError,
                APIReturnNoneError,
            )
        ),
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=2, min=2, max=30),
        before_sleep=before_sleep_log(logger, logging.WARNING) if log_retries else None,
        reraise=True,
    )


_QQOFFICIAL_SEND_API_ERRORS = (
    botpy.errors.ForbiddenError,
    botpy.errors.MethodNotAllowedError,
    botpy.errors.NotFoundError,
    botpy.errors.SequenceNumberError,
    botpy.errors.ServerError,
)


class _UserInfoRoute(Route):
    # Scope the current production API domain to the new user lookup.
    DOMAIN = "api.bot.qq.com"


class QQOfficialMessageEvent(AstrMessageEvent):
    MARKDOWN_NOT_ALLOWED_ERROR = "不允许发送原生 markdown"
    IMAGE_FILE_TYPE = 1
    VIDEO_FILE_TYPE = 2
    VOICE_FILE_TYPE = 3
    FILE_FILE_TYPE = 4
    STREAM_MARKDOWN_NEWLINE_ERROR = "流式消息md分片需要\\n结束"
    KEYBOARD_MAX_ROWS = 5
    KEYBOARD_MAX_BUTTONS_PER_ROW = 5
    KEYBOARD_LABEL_MAX_CHARS = 10
    KEYBOARD_ACTION_DATA_MAX_BYTES = 1024

    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        bot: Client,
    ) -> None:
        # Streaming support depends on the message source, not just the adapter.
        platform_meta = copy.copy(platform_meta)
        platform_meta.support_streaming_message = isinstance(
            message_obj.raw_message, botpy.message.C2CMessage
        )
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.bot = bot
        self.send_buffer = None
        source = getattr(message_obj, "raw_message", None)
        self._allow_at_everyone = isinstance(
            source, botpy.message.GroupMessage | botpy.message.Message
        ) or (isinstance(source, Interaction) and source.scene in ("group", "guild"))
        if isinstance(source, (botpy.message.C2CMessage, botpy.message.GroupMessage)):
            avatar = getattr(source.author, "avatar", None)
            if isinstance(avatar, str) and avatar.strip():
                self.set_extra("sender_avatar", avatar)

    def get_sender_group_nickname(self) -> str | None:
        """Get the sender's nickname in the current QQ group.

        Returns:
            The nickname supplied by the group event, or None if unavailable.
        """
        source = getattr(self.message_obj, "raw_message", None)
        if isinstance(source, botpy.message.GroupMessage):
            nickname = getattr(source.author, "member_nickname", None)
            if isinstance(nickname, str) and nickname.strip():
                return nickname
        return None

    async def get_user_info(self, user_openid: str) -> dict[str, Any] | None:
        """Fetch the basic profile of a QQ user on demand.

        Args:
            user_openid: The user's QQ OpenID in a C2C conversation.

        Returns:
            The profile payload, or None if the profile is unavailable.
        """
        if not user_openid.strip():
            return None

        route = _UserInfoRoute(
            "GET",
            "/v2/users/{user_openid}/info",
            user_openid=quote(user_openid, safe=""),
        )
        try:
            response = await asyncio.wait_for(
                self.bot.api._http.request(route),
                timeout=3,
            )
        except Exception as exc:
            logger.debug(
                "[QQOfficial] User info request failed: %s", type(exc).__name__
            )
            return None

        # qq-botpy returns text when the JSON content type includes a charset.
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except json.JSONDecodeError:
                return None

        if isinstance(response, dict) and any(
            field in response
            for field in ("username", "avatar", "allow_proactive_msg", "union_openid")
        ):
            return response
        return None

    async def get_group(self, group_id: str | None = None, **kwargs) -> Group | None:
        """Get QQ group or guild-channel information for this event.

        QQ group lookups share the inbound adapter's per-client cache. Metadata
        is restricted to allowlisted bots. When the API is
        unavailable, the basic group object attached to the incoming message is
        returned so callers can still rely on the group identifier.

        Args:
            group_id: Optional QQ group OpenID or guild channel ID. Defaults to
                the current message group identifier.
            **kwargs: Reserved for compatibility with the base event API.

        Returns:
            Available group information, or ``None`` for a private event without
            an explicit group identifier.
        """
        del kwargs
        target_id = group_id or self.message_obj.group_id
        if not target_id:
            return None

        current_group = self.message_obj.group
        group = (
            current_group
            if current_group and current_group.group_id == target_id
            else Group(group_id=target_id)
        )
        source = self.message_obj.raw_message

        if isinstance(source, botpy.message.GroupMessage):
            return await get_qq_group(self.bot, group)

        if isinstance(source, botpy.message.Message):
            try:
                channel = await self.bot.api.get_channel(target_id)
                if not isinstance(channel, dict):
                    logger.warning(
                        "[QQOfficial] Channel API returned an invalid response for %s",
                        target_id,
                    )
                    return group

                group.group_name = channel.get("name") or group.group_name
                guild_id = channel.get("guild_id") or getattr(source, "guild_id", None)
                if guild_id:
                    guild = await self.bot.api.get_guild(str(guild_id))
                    if isinstance(guild, dict):
                        # QQ subchannels have no independent avatar or member roster;
                        # these fields describe their parent guild while the ID and
                        # name above continue to identify the current subchannel.
                        group.group_avatar = guild.get("icon") or group.group_avatar
                        group.group_owner = guild.get("owner_id") or group.group_owner
                        member_count = guild.get("member_count")
                        if member_count is not None:
                            try:
                                group.member_count = int(member_count)
                            except (TypeError, ValueError):
                                logger.warning(
                                    "[QQOfficial] Guild API returned an invalid member_count for %s",
                                    guild_id,
                                )
            except Exception as exc:
                logger.warning(
                    "[QQOfficial] Failed to get channel info for %s: %s",
                    target_id,
                    exc,
                )
            return group

        return group

    async def send(self, message: MessageChain) -> None:
        self.send_buffer = message
        await self._post_send()

    async def _close_stream_segment(self, stream_payload: dict):
        """以 state=10 收尾当前流式段；流已开但 buffer 恰好为空时补最小收尾帧。

        QQ C2C 流式协议缺 state=10 会在超时后把整段回滚到首包（#10066）：
        中间分片已把全文发完、结尾没有剩余内容时也必须补一个 "\n" 收尾帧，
        否则客户端等不到结束帧，最终只显示首包几个字。
        """
        stream_payload["state"] = 10
        has_content = self.send_buffer is not None and any(
            (isinstance(c, Plain) and c.text) or not isinstance(c, Plain)
            for c in self.send_buffer.chain
        )
        if not has_content:
            # 只有空 Plain 的 buffer 也算空：_post_send_one 会拒掉空文本，
            # 收尾帧照样缺席（#10069 review）
            if stream_payload.get("id") is None:
                # 从未发出任何分片，无流可收
                return None
            self.send_buffer = MessageChain(chain=[Plain(text="\n")])
        return await self._post_send(stream=stream_payload)

    @staticmethod
    def _extract_self_ref_idx(message: object) -> str:
        """取本条消息自身的引用 ID（REFIDX_...），用于出站引用回复。

        QQ 官方文档：message_reference.message_id 对「非机器人发的消息」需从
        消息事件的 message_scene.ext 数组的 msg_idx 字段获取；它与 message.id
        （ROBOT1.0_...）不是同一个值，格式也不同。
        """
        try:
            raw = getattr(message, "raw_data", None)
            if not isinstance(raw, dict):
                return ""
            scene = raw.get("message_scene")
            if not isinstance(scene, dict):
                return ""
            for item in scene.get("ext") or []:
                text = str(item)
                if text.startswith("msg_idx="):
                    value = text[len("msg_idx=") :].strip()
                    if value:
                        return value
        except Exception:
            return ""
        return ""

    async def send_streaming(self, generator, use_fallback: bool = False):
        """Stream C2C replies or deliver ordinary messages for other sources.

        Args:
            generator: Message chains produced by the running agent.
            use_fallback: Whether non-C2C replies are sent at sentence boundaries.

        Raises:
            ValueError: If the event lacks a routable QQ message source or target.
            Exception: Propagates delivery or generator errors after clearing
                the accumulated buffer.
        """
        # 先标记事件层“已执行发送操作”，避免异常路径遗漏
        await super().send_streaming(generator, use_fallback)
        # QQ C2C 流式协议：开始/中间分片使用 state=1，结束分片使用 state=10
        stream_payload = {"state": 1, "id": None, "index": 0, "reset": False}
        last_edit_time = 0  # 上次发送分片的时间
        throttle_interval = 1  # 分片间最短间隔 (秒)
        ret = None
        source = (
            self.message_obj.raw_message
        )  # 提前获取，避免 generator 为空时 NameError
        try:
            if use_fallback and not isinstance(source, botpy.message.C2CMessage):
                buffer = ""
                pattern = re.compile(r"[^。？！~…]+[。？！~…]+")
                async for chain in generator:
                    if chain.type == "break":
                        if buffer.strip():
                            await self.send(MessageChain([Plain(buffer)]))
                        buffer = ""
                        continue
                    for comp in chain.chain:
                        if isinstance(comp, Plain):
                            buffer += comp.text
                            if any(mark in comp.text for mark in "。？！~…"):
                                buffer = await self.process_buffer(buffer, pattern)
                        else:
                            # Flush preceding text before media to preserve output order.
                            if buffer.strip():
                                await self.send(MessageChain([Plain(buffer)]))
                                buffer = ""
                            await self.send(chain.derive([comp]))
                            await asyncio.sleep(1.5)
                if buffer.strip():
                    await self.send(MessageChain([Plain(buffer)]))
                return None

            async for chain in generator:
                source = self.message_obj.raw_message

                if not isinstance(source, botpy.message.C2CMessage):
                    # 非 C2C 场景：直接累积，最后统一发（拷贝 delta，避免引用丢首字）
                    self._append_stream_delta(chain)
                    continue

                # ---- C2C 流式场景 ----

                # tool_call break 信号：工具开始执行，先把已有 buffer 以 state=10 结束当前流式段
                if chain.type == "break":
                    if (self.send_buffer and self.send_buffer.chain) or (
                        stream_payload.get("id") is not None
                    ):
                        ret = await self._close_stream_segment(stream_payload)
                        ret_id = self._extract_response_message_id(ret)
                        if ret_id is not None:
                            stream_payload["id"] = ret_id
                    # 重置 stream_payload，为下一段流式做准备
                    stream_payload = {
                        "state": 1,
                        "id": None,
                        "index": 0,
                        "reset": False,
                    }
                    last_edit_time = 0
                    continue

                # 累积内容（拷贝，避免上游复用 MessageChain 改写 buffer）
                self._append_stream_delta(chain)

                # 节流：按时间间隔发送中间分片
                current_time = asyncio.get_running_loop().time()
                if current_time - last_edit_time >= throttle_interval:
                    ret = cast(
                        message.Message,
                        await self._post_send(stream=stream_payload),
                    )
                    stream_payload["index"] += 1
                    ret_id = self._extract_response_message_id(ret)
                    if ret_id is not None:
                        stream_payload["id"] = ret_id
                    last_edit_time = asyncio.get_running_loop().time()
                    self.send_buffer = None  # 清空已发送的分片，避免下次重复发送旧内容

            if isinstance(source, botpy.message.C2CMessage):
                # 结束流式对话，发送 buffer 中剩余内容（空尾也要补收尾帧）
                ret = await self._close_stream_segment(stream_payload)
            else:
                ret = await self._post_send()

        except Exception as e:
            logger.error(f"Error sending streaming message: {e}", exc_info=True)
            raise
        finally:
            # Clear accumulated buffer to prevent replaying an already-posted prefix
            self.send_buffer = None

        return None

    def _append_stream_delta(self, chain: MessageChain) -> None:
        """Append stream delta into an owned buffer (copy components).

        Holding the yielded MessageChain by reference drops leading characters
        when upstream reuses/mutates the same chain between yields. Non-Plain
        components are deep-copied for the same reason.
        """
        if not self.send_buffer:
            self.send_buffer = MessageChain(
                use_t2i_=chain.use_t2i_,
                use_markdown_=chain.use_markdown_,
                type=chain.type,
            )
        for comp in chain.chain:
            if isinstance(comp, Plain):
                # Preserve original text value (do not coerce falsy with `or ""`).
                self.send_buffer.chain.append(Plain(text=comp.text))
            else:
                self.send_buffer.chain.append(copy.deepcopy(comp))

    @staticmethod
    def _extract_response_message_id(ret) -> str | None:
        """兼容 qq-botpy 返回 Message 对象或 dict 两种形态。"""
        if ret is None:
            return None
        if isinstance(ret, dict):
            ret_id = ret.get("id")
            return str(ret_id) if ret_id is not None else None
        ret_id = getattr(ret, "id", None)
        return str(ret_id) if ret_id is not None else None

    # QQ rejects text exceeding this limit with error code 40054007.
    QQ_MAX_LENGTH = 4000

    _SPLIT_PATTERNS = {
        "paragraph": re.compile(r"\n\n"),
        "line": re.compile(r"\n"),
        "sentence": re.compile(r"[.!?。！？]"),
        "word": re.compile(r"\s"),
    }

    @classmethod
    def _split_message(
        cls, text: str, *, first_chunk_limit: int | None = None
    ) -> list[str]:
        """Split text at paragraph, line, sentence, or word boundaries.

        Args:
            text: Text to split without dropping whitespace.
            first_chunk_limit: Space left in an existing chunk, including zero.
                Later chunks use the full QQ message limit.

        Returns:
            Ordered text chunks. The first may be empty when no space remains.
        """
        limit = cls.QQ_MAX_LENGTH if first_chunk_limit is None else first_chunk_limit
        if len(text) <= limit:
            return [text]

        chunks = []
        remaining = text
        while remaining:
            if len(remaining) <= limit:
                chunks.append(remaining)
                break

            split_point = limit
            segment = remaining[:limit]
            for _, pattern in cls._SPLIT_PATTERNS.items():
                if matches := list(pattern.finditer(segment)):
                    split_point = matches[-1].end()
                    break

            chunks.append(remaining[:split_point])
            remaining = remaining[split_point:]
            limit = cls.QQ_MAX_LENGTH

        return chunks

    @classmethod
    def _split_message_chain_by_length(
        cls, message_chains: list[MessageChain], *, allow_at_everyone: bool = False
    ) -> list[MessageChain]:
        """Split serialized text while keeping mentions intact and ordered.

        Args:
            message_chains: Media-separated chains to fit within the QQ limit.
            allow_at_everyone: Whether QQ renders group-wide mentions.

        Returns:
            Chains retaining media in the first chunk and the original send flags.

        Raises:
            ValueError: A single mention exceeds the entire message limit.
        """
        result: list[MessageChain] = []
        for chain in message_chains:
            text_components = []
            for component in chain.chain:
                if isinstance(component, Plain):
                    text_components.append((component, component.text))
                elif isinstance(component, At):
                    mention_id = str(component.qq) if component.qq else ""
                    # Match the mention serialization in _parse_to_qqofficial.
                    if mention_id == "all":
                        text = "<qqbot-at-everyone />" if allow_at_everyone else ""
                    else:
                        text = (
                            f'<qqbot-at-user id="{mention_id}" />' if mention_id else ""
                        )
                    if len(text) > cls.QQ_MAX_LENGTH:
                        raise ValueError("QQ mention exceeds the message length limit")
                    text_components.append((component, text))
            if sum(len(text) for _, text in text_components) <= cls.QQ_MAX_LENGTH:
                result.append(chain)
                continue

            # Media stays in the first chunk; text and mentions keep their order.
            current = [c for c in chain.chain if not isinstance(c, Plain | At)]
            current_length = 0
            for component, text in text_components:
                if isinstance(component, At):
                    if current_length + len(text) > cls.QQ_MAX_LENGTH:
                        result.append(chain.derive(current))
                        current = []
                        current_length = 0
                    current.append(component)
                    current_length += len(text)
                    continue
                parts = cls._split_message(
                    text, first_chunk_limit=cls.QQ_MAX_LENGTH - current_length
                )
                for index, part in enumerate(parts):
                    if index:
                        result.append(chain.derive(current))
                        current = []
                        current_length = 0
                    if part:
                        current.append(Plain(part))
                        current_length += len(part)
            if current:
                result.append(chain.derive(current))
        return result

    @staticmethod
    def _split_message_chain_by_media(message: MessageChain) -> list[MessageChain]:
        chunks: list[MessageChain] = []
        current_chain = []
        current_has_media = False

        for component in message.chain:
            is_media = isinstance(component, Image | Record | Video | File)
            if is_media and current_has_media:
                chunks.append(message.derive(current_chain))
                current_chain = []
                current_has_media = False

            current_chain.append(component)
            current_has_media = current_has_media or is_media

        if current_chain or not message.chain:
            chunks.append(message.derive(current_chain))

        return chunks

    async def _post_send(self, stream: dict | None = None):
        buffer = self.send_buffer
        if not buffer:
            return None

        ret = None
        try:
            media_chains = self._split_message_chain_by_media(buffer)
            if len(media_chains) > 1:
                stream = None
            message_chains = self._split_message_chain_by_length(
                media_chains, allow_at_everyone=self._allow_at_everyone
            )
            # Only the last text chunk continues or closes the C2C stream.
            for index, message_chain in enumerate(message_chains):
                chain_stream = stream if index == len(message_chains) - 1 else None
                ret = await self._post_send_one(message_chain, chain_stream)
        finally:
            if self.send_buffer is buffer:
                self.send_buffer = None

        return ret

    async def _post_send_one(
        self,
        message_to_send: MessageChain,
        stream: dict | None = None,
    ):
        if not message_to_send or not message_to_send.chain:
            return None

        source = self.message_obj.raw_message

        if not isinstance(
            source,
            botpy.message.Message
            | botpy.message.GroupMessage
            | botpy.message.DirectMessage
            | botpy.message.C2CMessage
            | Interaction,
        ):
            raise ValueError(
                f"[QQOfficial] Cannot send reply: unsupported raw_message type {type(source).__name__}"
            )

        (
            plain_text,
            image_base64,
            image_path,
            record_file_path,
            video_file_source,
            file_source,
            file_name,
        ) = await QQOfficialMessageEvent._parse_to_qqofficial(
            message_to_send,
            allow_at_everyone=self._allow_at_everyone,
        )
        keyboard = None
        if any(isinstance(part, ActionRow) for part in message_to_send.chain):
            keyboard = await asyncio.to_thread(
                QQOfficialMessageEvent._parse_keyboard, message_to_send
            )
        if keyboard and not plain_text:
            plain_text = next(
                (
                    row.fallback_text
                    for row in message_to_send.chain
                    if isinstance(row, ActionRow) and row.fallback_text
                ),
                "",
            ) or " / ".join(
                button.label
                for row in message_to_send.chain
                if isinstance(row, ActionRow)
                for button in row.buttons
            )

        # C2C 流式仅用于文本分片，富媒体时降级为普通发送，避免平台侧流式校验报错。
        if stream and (
            image_base64 or record_file_path or video_file_source or file_source
        ):
            logger.debug("[QQOfficial] 检测到富媒体，降级为非流式发送。")
            stream = None

        if (
            not plain_text
            and not image_base64
            and not image_path
            and not record_file_path
            and not video_file_source
            and not file_source
            and not keyboard
        ):
            return None

        # QQ C2C 流式 API 说明：
        # - 开始/中间分片（state=1）：增量追加内容，不需要 \n（加了会导致强制换行）
        # - 最终分片（state=10）：结束流，content 必须以 \n 结尾（QQ API 要求）
        if (
            stream
            and stream.get("state") == 10
            and plain_text
            and not plain_text.endswith("\n")
        ):
            plain_text = plain_text + "\n"

        # 根据消息链的 use_markdown_ 标记决定发送模式
        use_md = getattr(message_to_send, "use_markdown_", None)
        if use_md is False:
            payload: dict = {
                "content": plain_text,
                "msg_type": 0,
            }
        else:
            payload = {
                "markdown": MarkdownPayload(content=plain_text) if plain_text else None,
                "msg_type": 2,
            }
        if isinstance(source, Interaction):
            if source.event_id:
                payload["event_id"] = source.event_id
        else:
            payload["msg_id"] = self.message_obj.message_id
        if keyboard:
            payload["keyboard"] = keyboard

        if not isinstance(
            source,
            botpy.message.Message | botpy.message.DirectMessage,
        ) and not (isinstance(source, Interaction) and source.scene == "guild"):
            payload["msg_seq"] = random.randint(1, 10000)

        # 出站引用回复：消息链里存在 Reply 组件时填 message_reference。
        # 注意 botpy 在同时传 message_reference 与 file_image 时会主动去除前者（SDK 限制）。
        _reply_id = next(
            (
                str(_component.id).strip()
                for _component in (getattr(message_to_send, "chain", None) or [])
                if isinstance(_component, Reply) and str(_component.id or "").strip()
            ),
            "",
        )
        if _reply_id:
            # 调用方已经给出 REFIDX_... 时直接使用（插件可借此引用任意消息）；
            # 否则回退到本条消息自身的 msg_idx。注意 message.id（ROBOT1.0_...）
            # 不可直接用作 message_reference.message_id。
            _ref_idx = (
                _reply_id
                if _reply_id.startswith("REFIDX_")
                else QQOfficialMessageEvent._extract_self_ref_idx(
                    self.message_obj.raw_message
                )
            )
            if _ref_idx:
                payload["message_reference"] = {"message_id": _ref_idx}

        ret = None

        match source:
            case botpy.message.GroupMessage() | Interaction(scene="group"):
                if not source.group_openid:
                    raise ValueError("[QQOfficial] Group reply has no group_openid.")

                if image_base64:
                    media = await self.upload_group_and_c2c_image(
                        image_base64,
                        self.IMAGE_FILE_TYPE,
                        group_openid=source.group_openid,
                    )
                    payload["media"] = media
                    payload["msg_type"] = 7
                    payload.pop("markdown", None)
                    payload["content"] = plain_text or None
                if record_file_path:  # group record msg
                    media = await self.upload_group_and_c2c_media(
                        record_file_path,
                        self.VOICE_FILE_TYPE,
                        group_openid=source.group_openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                if video_file_source:
                    media = await self.upload_group_and_c2c_media(
                        video_file_source,
                        self.VIDEO_FILE_TYPE,
                        group_openid=source.group_openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                if file_source:
                    media = await self.upload_group_and_c2c_media(
                        file_source,
                        self.FILE_FILE_TYPE,
                        file_name=file_name,
                        group_openid=source.group_openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.api.post_group_message(
                        group_openid=source.group_openid,  # type: ignore
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case botpy.message.C2CMessage() | Interaction(scene="c2c"):
                openid = (
                    source.user_openid
                    if isinstance(source, Interaction)
                    else source.author.user_openid
                )
                if not openid:
                    raise ValueError("[QQOfficial] C2C reply has no user_openid.")

                if image_base64:
                    media = await self.upload_group_and_c2c_image(
                        image_base64,
                        self.IMAGE_FILE_TYPE,
                        openid=openid,
                    )
                    payload["media"] = media
                    payload["msg_type"] = 7
                    payload.pop("markdown", None)
                    payload["content"] = plain_text or None
                if record_file_path:  # c2c record
                    media = await self.upload_group_and_c2c_media(
                        record_file_path,
                        self.VOICE_FILE_TYPE,
                        openid=openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                if video_file_source:
                    media = await self.upload_group_and_c2c_media(
                        video_file_source,
                        self.VIDEO_FILE_TYPE,
                        openid=openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                if file_source:
                    media = await self.upload_group_and_c2c_media(
                        file_source,
                        self.FILE_FILE_TYPE,
                        file_name=file_name,
                        openid=openid,
                    )
                    if media:
                        payload["media"] = media
                        payload["msg_type"] = 7
                        payload.pop("markdown", None)
                        payload["content"] = plain_text or None
                if stream:
                    ret = await self._send_with_markdown_fallback(
                        send_func=lambda retry_payload: self.post_c2c_message(
                            openid=openid,
                            **retry_payload,
                            stream=stream,
                        ),
                        payload=payload,
                        plain_text=plain_text,
                        stream=stream,
                    )
                else:
                    ret = await self._send_with_markdown_fallback(
                        send_func=lambda retry_payload: self.post_c2c_message(
                            openid=openid,
                            **retry_payload,
                        ),
                        payload=payload,
                        plain_text=plain_text,
                        stream=stream,
                    )
                logger.debug(f"Message sent to C2C: {ret}")

            case botpy.message.Message() | Interaction(scene="guild"):
                if not source.channel_id:
                    raise ValueError("[QQOfficial] Channel reply has no channel_id.")
                if image_path:
                    payload["file_image"] = image_path
                # Guild text-channel send API (/channels/{channel_id}/messages) does not use v2 msg_type.
                payload.pop("msg_type", None)
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.api.post_message(
                        channel_id=source.channel_id,
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case botpy.message.DirectMessage():
                if not getattr(source, "guild_id", None):
                    raise ValueError(
                        "[QQOfficial] Direct message reply has no guild_id."
                    )
                if image_path:
                    payload["file_image"] = image_path
                # Guild DM send API (/dms/{guild_id}/messages) does not use v2 msg_type.
                payload.pop("msg_type", None)
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.api.post_dms(
                        guild_id=source.guild_id,
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case Interaction():
                raise ValueError(
                    "[QQOfficial] Cannot reply to button interaction without a scene target."
                )

            case _:
                raise ValueError(
                    f"[QQOfficial] Unsupported message source type: {type(source).__name__}"
                )

        await super().send(message_to_send)

        return ret

    @staticmethod
    async def _send_with_markdown_fallback(
        send_func,
        payload: dict,
        plain_text: str,
        stream: dict | None = None,
    ):
        try:
            return await send_func(payload)
        except _QQOFFICIAL_SEND_API_ERRORS as err:
            logger.info("[QQOfficial] 回复消息失败: %s, 尝试使用主动发送接口。", err)
            if payload.get("msg_id") or payload.get("event_id"):
                fallback_payload = payload.copy()
                fallback_payload.pop("msg_id", None)
                fallback_payload.pop("event_id", None)
                try:
                    ret = await send_func(fallback_payload)
                    logger.info("[QQOfficial] 使用主动发送接口发送成功。")
                    return ret
                except _QQOFFICIAL_SEND_API_ERRORS as fallback_err:
                    err = fallback_err
                    payload = fallback_payload

            if not isinstance(err, botpy.errors.ServerError):
                raise

            # QQ 流式 markdown 分片校验：内容必须以换行结尾。
            # 某些边界场景服务端仍可能判定失败，这里做一次修正重试。
            if stream and QQOfficialMessageEvent.STREAM_MARKDOWN_NEWLINE_ERROR in str(
                err
            ):
                retry_payload = payload.copy()

                markdown_payload = retry_payload.get("markdown")
                if isinstance(markdown_payload, dict):
                    md_content = cast(str, markdown_payload.get("content", "") or "")
                    if md_content and not md_content.endswith("\n"):
                        retry_payload["markdown"] = {"content": md_content + "\n"}

                content = cast(str | None, retry_payload.get("content"))
                if content and not content.endswith("\n"):
                    retry_payload["content"] = content + "\n"

                logger.warning(
                    "[QQOfficial] 流式 markdown 分片换行校验失败，已修正后重试一次。"
                )
                return await send_func(retry_payload)

            if (
                QQOfficialMessageEvent.MARKDOWN_NOT_ALLOWED_ERROR not in str(err)
                or not payload.get("markdown")
                or not plain_text
            ):
                raise

            logger.warning(
                "[QQOfficial] markdown 发送被拒绝，回退到 content 模式重试。"
            )
            fallback_payload = payload.copy()
            fallback_payload.pop("markdown", None)
            fallback_payload["content"] = plain_text
            if fallback_payload.get("msg_type") == 2:
                fallback_payload["msg_type"] = 0
            if stream:
                fallback_content = cast(str, fallback_payload.get("content") or "")
                if fallback_content and not fallback_content.endswith("\n"):
                    fallback_payload["content"] = fallback_content + "\n"
            return await send_func(fallback_payload)

    async def upload_group_and_c2c_image(
        self,
        image_base64: str,
        file_type: int,
        **kwargs,
    ) -> botpy.types.message.Media:
        payload = {
            "file_data": image_base64,
            "file_type": file_type,
            "srv_send_msg": False,
        }

        @_qqofficial_retry(_IMAGE_UPLOAD_MAX_ATTEMPTS, log_retries=False)
        async def _do_upload():
            if "openid" in kwargs:
                payload["openid"] = kwargs["openid"]
                route = Route(
                    "POST", "/v2/users/{openid}/files", openid=kwargs["openid"]
                )
            elif "group_openid" in kwargs:
                payload["group_openid"] = kwargs["group_openid"]
                route = Route(
                    "POST",
                    "/v2/groups/{group_openid}/files",
                    group_openid=kwargs["group_openid"],
                )
            else:
                raise ValueError("Invalid upload parameters")

            result = await self.bot.api._http.request(route, json=payload)
            if result is None:
                err_msg = "上传图片API返回None，触发重试"
                raise APIReturnNoneError(err_msg)
            return result

        try:
            result = await _do_upload()
        except APIReturnNoneError:
            logger.warning(
                "[QQOfficial] 上传图片失败：API 返回 None（共尝试 %s 次），"
                "file_type=%s, target=%s, data_size=%s bytes",
                _IMAGE_UPLOAD_MAX_ATTEMPTS,
                file_type,
                kwargs.get("group_openid") or kwargs.get("openid") or "-",
                len(image_base64),
            )
            raise

        if not isinstance(result, dict):
            raise RuntimeError(
                f"Failed to upload image, response is not dict: {result}"
            )

        return Media(
            file_uuid=result["file_uuid"],
            file_info=result["file_info"],
            ttl=result.get("ttl", 0),
        )

    async def upload_group_and_c2c_media(
        self,
        file_source: str,
        file_type: int,
        srv_send_msg: bool = False,
        file_name: str | None = None,
        **kwargs,
    ) -> Media:
        """Upload media to a QQ group or C2C session.

        Args:
            file_source: Local file path or remote URL to upload.
            file_type: QQ media type identifier.
            srv_send_msg: Whether QQ should send the media immediately.
            file_name: Optional display name for the uploaded file.
            **kwargs: Recipient identifier as ``openid`` or ``group_openid``.

        Returns:
            Metadata for the uploaded media.

        Raises:
            ValueError: No supported recipient identifier was provided.
            Exception: The upload request fails or returns an invalid response.
        """
        local_file = Path(file_source)
        if (
            local_file.is_file()
            and local_file.stat().st_size > QQOFFICIAL_CHUNKED_UPLOAD_THRESHOLD
        ):
            openid = kwargs.get("openid")
            group_openid = None if openid else kwargs.get("group_openid")
            if not openid and not group_openid:
                raise ValueError("Invalid upload parameters")
            uploader = QQOfficialChunkedUploader(self.bot.api._http)
            if openid:
                return await uploader.upload_c2c(
                    file_path=local_file,
                    file_type=file_type,
                    file_name=file_name or local_file.name,
                    user_openid=openid,
                    srv_send_msg=srv_send_msg,
                )
            return await uploader.upload_group(
                file_path=local_file,
                file_type=file_type,
                file_name=file_name or local_file.name,
                group_openid=group_openid,
                srv_send_msg=srv_send_msg,
            )

        # 构建基础payload
        payload: dict = {"file_type": file_type, "srv_send_msg": srv_send_msg}
        if file_name:
            payload["file_name"] = file_name

        # 处理文件数据
        if os.path.exists(file_source):
            # 读取本地文件
            async with aiofiles.open(file_source, "rb") as f:
                file_content = await f.read()
                # use base64 encode
                payload["file_data"] = base64.b64encode(file_content).decode("utf-8")
        else:
            # 使用URL
            payload["url"] = file_source

        # 添加接收者信息和确定路由
        if "openid" in kwargs:
            payload["openid"] = kwargs["openid"]
            route = Route("POST", "/v2/users/{openid}/files", openid=kwargs["openid"])
        elif "group_openid" in kwargs:
            payload["group_openid"] = kwargs["group_openid"]
            route = Route(
                "POST",
                "/v2/groups/{group_openid}/files",
                group_openid=kwargs["group_openid"],
            )
        else:
            raise ValueError("Invalid upload parameters")

        @_qqofficial_retry()
        async def _do_upload():
            result = await self.bot.api._http.request(route, json=payload)
            if result is None:
                err_msg = "上传文件API返回None，触发重试"
                raise APIReturnNoneError(err_msg)
            return result

        try:
            result = await _do_upload()
        except APIReturnNoneError:
            logger.warning(
                "Media upload API returned None after 5 attempts: %s",
                file_source,
            )
            raise
        except (botpy.errors.ServerError, botpy.errors.SequenceNumberError):
            logger.error("Media upload failed after 5 attempts: %s", file_source)
            raise
        except Exception as exc:
            logger.error("Media upload request failed: %s", exc)
            raise

        if not isinstance(result, dict):
            raise RuntimeError(
                f"Failed to upload media, response is not dict: {result}"
            )

        return Media(
            file_uuid=result["file_uuid"],
            file_info=result["file_info"],
            ttl=result.get("ttl", 0),
        )

    async def post_c2c_message(
        self,
        openid: str,
        msg_type: int = 0,
        content: str | None = None,
        embed: message.Embed | None = None,
        ark: message.Ark | None = None,
        message_reference: message.Reference | None = None,
        media: message.Media | None = None,
        msg_id: str | None = None,
        msg_seq: int | None = 1,
        event_id: str | None = None,
        markdown: message.MarkdownPayload | None = None,
        keyboard: message.Keyboard | None = None,
        stream: dict | None = None,
    ) -> message.Message:
        """Send a C2C message via the QQ Official HTTP API with retries.

        Raises:
            APIReturnNoneError: If the API keeps returning ``None`` after retries.
            RuntimeError: If the API returns invalid JSON or a non-dict response.
        """
        payload = {
            key: value
            for key, value in locals().items()
            if key != "self" and value is not None
        }
        # QQ API does not accept stream.id=None; remove it when not yet assigned
        if "stream" in payload and payload["stream"] is not None:
            stream_data = dict(payload["stream"])
            if stream_data.get("id") is None:
                stream_data.pop("id", None)
            payload["stream"] = stream_data
        route = Route("POST", "/v2/users/{openid}/messages", openid=openid)

        retry_times = 3

        @_qqofficial_retry(retry_times)
        async def _do_request():
            result = await self.bot.api._http.request(route, json=payload)
            if result is None:
                err_msg = "发送消息API返回None，触发重试"
                raise APIReturnNoneError(err_msg)
            return result

        try:
            result = await _do_request()
        except APIReturnNoneError:
            logger.error(
                "[QQOfficial] post_c2c_message failed: API returned None after %d attempts",
                retry_times,
            )
            raise

        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "[QQOfficial] post_c2c_message returned invalid JSON string"
                ) from exc

        if not isinstance(result, dict):
            raise RuntimeError(
                f"[QQOfficial] post_c2c_message returned unexpected response type: {type(result).__name__}"
            )

        return message.Message(**result)

    @staticmethod
    def _parse_keyboard(message_chain: MessageChain) -> dict | None:
        """Convert portable action rows into a QQ inline keyboard.

        Args:
            message_chain: Portable message chain containing action rows.

        Returns:
            QQ keyboard payload, or None when no action rows are present.

        Raises:
            ValueError: The keyboard exceeds QQ limits or contains invalid data.
        """
        action_rows = [
            component
            for component in message_chain.chain
            if isinstance(component, ActionRow) and component.buttons
        ]
        if not action_rows:
            return None
        if len(action_rows) > QQOfficialMessageEvent.KEYBOARD_MAX_ROWS:
            raise ValueError("QQ inline keyboards support at most 5 rows.")

        rows = []
        button_ids: set[str] = set()
        style_map = {
            Button.Style.DEFAULT: 0,
            Button.Style.PRIMARY: 3,
            Button.Style.SUCCESS: 1,
            Button.Style.DANGER: 0,
        }
        for row in action_rows:
            if len(row.buttons) > QQOfficialMessageEvent.KEYBOARD_MAX_BUTTONS_PER_ROW:
                raise ValueError("QQ inline keyboard rows support at most 5 buttons.")
            buttons = []
            for button in row.buttons:
                if not button.id or button.id in button_ids:
                    raise ValueError(
                        "QQ inline keyboard button IDs must be non-empty and unique."
                    )
                if not button.label:
                    raise ValueError(
                        "QQ inline keyboard button labels cannot be empty."
                    )
                button_ids.add(button.id)

                if isinstance(button.action, Button.CallbackAction):
                    action_type = 1
                    action_data = encode_button_callback(
                        button.id, button.action.data, expires_at=row.action_expires_at
                    )
                elif isinstance(button.action, Button.UrlAction):
                    action_type = 0
                    action_data = button.action.url
                else:
                    raise ValueError("Unsupported QQ inline keyboard button action.")
                if (
                    len(action_data.encode("utf-8"))
                    > QQOfficialMessageEvent.KEYBOARD_ACTION_DATA_MAX_BYTES
                ):
                    raise ValueError(
                        "QQ inline keyboard button action data exceeds 1024 bytes."
                    )

                buttons.append(
                    {
                        "id": button.id,
                        "render_data": {
                            "label": button.label[
                                : QQOfficialMessageEvent.KEYBOARD_LABEL_MAX_CHARS
                            ],
                            "visited_label": button.label[
                                : QQOfficialMessageEvent.KEYBOARD_LABEL_MAX_CHARS
                            ],
                            "style": style_map[button.style],
                        },
                        "action": {
                            "type": action_type,
                            "permission": {"type": 2},
                            "data": action_data,
                        },
                    }
                )
            rows.append({"buttons": buttons})
        return {"content": {"rows": rows}}

    @staticmethod
    async def _parse_to_qqofficial(
        message: MessageChain,
        allow_at_everyone: bool = False,
    ):
        plain_text = ""
        image_base64 = None  # only one img supported
        image_file_path = None
        record_file_path = None
        video_file_source = None
        file_source = None
        file_name = None
        for i in message.chain:
            if isinstance(i, Plain):
                plain_text += i.text
            elif isinstance(i, At):
                mention_id = str(i.qq) if i.qq else ""
                if mention_id == "all":
                    if allow_at_everyone:
                        plain_text += "<qqbot-at-everyone />"
                elif mention_id:
                    plain_text += f'<qqbot-at-user id="{mention_id}" />'
            elif isinstance(i, Image) and not image_base64:
                if not i.file:
                    raise ValueError("Unsupported image file format")
                image_is_local = is_file_uri(i.file)
                if not image_is_local:
                    try:
                        image_is_local = os.path.exists(i.file)
                    except OSError:
                        image_is_local = False
                resolver = MediaResolver(i.file, media_type="image")
                if image_is_local:
                    async with resolver.as_path() as resolved:
                        image_file_path = str(resolved.path.resolve())
                        image_base64 = resolved.to_base64()
                else:
                    image_base64 = await resolver.to_base64()
            elif isinstance(i, Record):
                record_ref = i.url or i.file
                if record_ref:
                    try:
                        record_file_path = await MediaResolver(
                            record_ref,
                            media_type="audio",
                            default_suffix=".wav",
                        ).to_path(
                            target_format="tencent_silk",
                        )
                    except Exception as e:
                        logger.error(f"处理语音时出错: {e}")
                        record_file_path = None
            elif isinstance(i, Video) and not video_file_source:
                if is_file_uri(i.file):
                    video_file_source = file_uri_to_path(i.file)
                else:
                    video_file_source = i.file
            elif isinstance(i, File) and not file_source:
                file_name = i.name
                if i.file_:
                    file_path = i.file_
                    if is_file_uri(file_path):
                        file_path = file_uri_to_path(file_path)
                    file_source = file_path
                elif i.url:
                    file_source = i.url
            elif isinstance(i, ActionRow):
                continue
            else:
                logger.debug(f"qq_official 忽略 {i.type}")
        return (
            plain_text,
            image_base64,
            image_file_path,
            record_file_path,
            video_file_source,
            file_source,
            file_name,
        )
