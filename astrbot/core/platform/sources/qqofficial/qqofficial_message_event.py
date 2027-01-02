import asyncio
import base64
import copy
import os
import re
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from qqbot import (
    APIError,
    C2CMessage,
    ChannelMessage,
    Client,
    DirectMessage,
    GroupMessage,
    Interaction,
)
from qqbot.types import Markdown, MessageReceipt, UploadedFile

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
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.media_utils import MediaResolver, file_uri_to_path, is_file_uri

from .qqofficial_group_info import get_qq_group

_INLINE_LIMIT = 5 * 1024**2


class QQOfficialMediaSender:
    """Share QQ chat uploads between event replies and session sends."""

    IMAGE_FILE_TYPE = 1
    VIDEO_FILE_TYPE = 2
    VOICE_FILE_TYPE = 3
    FILE_FILE_TYPE = 4

    def __init__(self, bot: Client) -> None:
        self.bot = bot

    async def attach_media(
        self,
        payload: dict[str, Any],
        text: str,
        *,
        image: str | None,
        voice: str | None,
        video: str | None,
        file: str | None,
        filename: str | None,
        openid: str | None = None,
        group_openid: str | None = None,
    ) -> None:
        """Upload the one attachment in a split chat message and keep its caption."""
        target = {"group_openid": group_openid} if group_openid else {"openid": openid}
        if image:
            media = await self.upload_group_and_c2c_image(
                image, self.IMAGE_FILE_TYPE, **target
            )
        elif voice:
            media = await self.upload_group_and_c2c_media(
                voice, self.VOICE_FILE_TYPE, **target
            )
        elif video:
            media = await self.upload_group_and_c2c_media(
                video, self.VIDEO_FILE_TYPE, **target
            )
        elif file:
            media = await self.upload_group_and_c2c_media(
                file, self.FILE_FILE_TYPE, file_name=filename, **target
            )
        else:
            return
        payload.pop("markdown", None)
        payload.update(media=media, msg_type=7, content=text or None)

    async def upload_group_and_c2c_image(
        self,
        image_base64: str,
        file_type: int,
        *,
        openid: str | None = None,
        group_openid: str | None = None,
    ) -> UploadedFile:
        """Send inline images and use chunked upload above the QQ inline limit."""
        if bool(group_openid) == bool(openid):
            raise ValueError("Specify one user or group")
        upload = (
            self.bot.files.upload_group if group_openid else self.bot.files.upload_c2c
        )
        target = group_openid or openid
        data = await asyncio.to_thread(base64.b64decode, image_base64, validate=True)
        ext = (
            "png"
            if data.startswith(b"\x89PNG")
            else "gif"
            if data.startswith(b"GIF8")
            else "webp"
            if data[8:12] == b"WEBP"
            else "jpg"
        )
        name = f"image.{ext}"
        if len(data) <= _INLINE_LIMIT:
            return await upload(
                target, file_type, file_data=image_base64, file_name=name
            )
        with TemporaryDirectory(dir=get_astrbot_temp_path()) as directory:
            path = Path(directory) / name
            await asyncio.to_thread(path.write_bytes, data)
            return await upload(target, file_type, path=path)

    async def upload_group_and_c2c_media(
        self,
        file_source: str,
        file_type: int,
        srv_send_msg: bool = False,
        file_name: str | None = None,
        *,
        openid: str | None = None,
        group_openid: str | None = None,
    ) -> UploadedFile:
        """Let the SDK upload a local file or a publicly reachable URL."""
        if bool(group_openid) == bool(openid):
            raise ValueError("Specify one user or group")
        upload = (
            self.bot.files.upload_group if group_openid else self.bot.files.upload_c2c
        )
        target = group_openid or openid
        if file_source.startswith(("https://", "http://")):
            return await upload(
                target,
                file_type,
                url=file_source,
                file_name=file_name,
                srv_send_msg=srv_send_msg,
            )
        path = Path(file_source)
        if (await asyncio.to_thread(path.stat)).st_size <= _INLINE_LIMIT:
            return await upload(
                target,
                file_type,
                file_data=await asyncio.to_thread(path.read_bytes),
                file_name=file_name or path.name,
                srv_send_msg=srv_send_msg,
            )
        return await upload(
            target,
            file_type,
            path=path,
            file_name=file_name or path.name,
            srv_send_msg=srv_send_msg,
        )


class QQOfficialMessageEvent(AstrMessageEvent, QQOfficialMediaSender):
    MARKDOWN_NOT_ALLOWED_ERROR = 40034012
    STREAM_MARKDOWN_NEWLINE_ERROR = 40034017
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
        is_c2c = isinstance(message_obj.raw_message, C2CMessage)
        platform_meta = copy.copy(platform_meta)
        platform_meta.support_streaming_message = is_c2c
        super().__init__(message_str, message_obj, platform_meta, session_id)
        # Flush pending C2C text before a potentially long tool call.
        self.requires_stream_break_on_tool_start = is_c2c
        QQOfficialMediaSender.__init__(self, bot)
        self._reply_numbers = count(1)
        self.send_buffer = None
        source = getattr(message_obj, "raw_message", None)
        self._allow_at_everyone = isinstance(source, GroupMessage | ChannelMessage) or (
            isinstance(source, Interaction) and source.scene in ("group", "guild")
        )
        if isinstance(source, (C2CMessage, GroupMessage)):
            if source.author.union_openid:
                self.set_extra("union_openid", source.author.union_openid)
            if source.message_scene:
                self.set_extra("message_scene", source.message_scene)
            avatar = getattr(source.author, "avatar", None)
            if isinstance(avatar, str) and avatar.strip():
                self.set_extra("sender_avatar", avatar)

    def get_sender_group_nickname(self) -> str | None:
        """Get the sender's nickname in the current QQ group.

        Returns:
            The nickname supplied by the group event, or None if unavailable.
        """
        source = getattr(self.message_obj, "raw_message", None)
        if isinstance(source, GroupMessage):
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

        try:
            response = await asyncio.wait_for(
                self.bot.users.get(user_openid),
                timeout=3,
            )
        except Exception as exc:
            logger.debug(
                "[QQOfficial] User info request failed: %s", type(exc).__name__
            )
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

        if isinstance(source, GroupMessage):
            return await get_qq_group(self.bot, group)

        if isinstance(source, ChannelMessage):
            try:
                channel = await self.bot.channels.get(target_id)
                if not isinstance(channel, dict):
                    logger.warning(
                        "[QQOfficial] Channel API returned an invalid response for %s",
                        target_id,
                    )
                    return group

                group.group_name = channel.get("name") or group.group_name
                guild_id = channel.get("guild_id") or getattr(source, "guild_id", None)
                if guild_id:
                    guild = await self.bot.guilds.get(str(guild_id))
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
        source = self.message_obj.raw_message
        if not isinstance(source, C2CMessage):
            await super().send_streaming(generator, use_fallback)
            return None

        stream_payload = {"state": 1, "id": None, "index": 0}
        last_edit_time = 0.0
        buffered_length = 0
        try:
            async for chain in generator:
                # Buttons and rich media go to the ordinary endpoint. Never use
                # its message ID to continue a stream (including after a tool).
                is_text = all(isinstance(component, Plain) for component in chain.chain)
                if chain.type == "break" or not is_text:
                    await self._close_stream_segment(stream_payload)
                    stream_payload = {"state": 1, "id": None, "index": 0}
                    last_edit_time = 0.0
                    buffered_length = 0
                    if chain.type != "break":
                        await self.send(chain)
                    continue

                self._append_stream_delta(chain)
                buffered_length += sum(len(part.text) for part in chain.chain)
                if buffered_length >= self.QQ_MAX_LENGTH:
                    # Close in order and reserve space for the final newline.
                    assert self.send_buffer is not None
                    buffer = self.send_buffer
                    text = "".join(part.text for part in buffer.chain)
                    limit = self.QQ_MAX_LENGTH - 1
                    offset = 0
                    while len(text) - offset > limit:
                        end = offset + limit
                        if text[end] == "\n":
                            end += 1
                        self.send_buffer = buffer.derive([Plain(text[offset:end])])
                        await self._close_stream_segment(stream_payload)
                        stream_payload = {"state": 1, "id": None, "index": 0}
                        offset = end
                    buffered_length = len(text) - offset
                    last_edit_time = 0.0
                    if not buffered_length:
                        continue
                    self.send_buffer = buffer.derive([Plain(text[offset:])])
                if asyncio.get_running_loop().time() - last_edit_time >= 1.0:
                    receipt = await self._post_send(stream=stream_payload)
                    buffered_length = 0
                    if receipt is not None:
                        stream_id = self._extract_response_message_id(receipt)
                        if not stream_id:
                            raise ValueError("QQ streaming reply missing id")
                        stream_payload["id"] = stream_id
                        stream_payload["index"] += 1
                    last_edit_time = asyncio.get_running_loop().time()

            await self._close_stream_segment(stream_payload)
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
        return str(ret["id"]) if isinstance(ret, dict) and ret.get("id") else None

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
            ChannelMessage | GroupMessage | DirectMessage | C2CMessage | Interaction,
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
                "markdown": Markdown(content=plain_text) if plain_text else None,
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
            ChannelMessage | DirectMessage,
        ) and not (isinstance(source, Interaction) and source.scene == "guild"):
            payload["msg_seq"] = next(self._reply_numbers)

        # 出站引用回复：消息链里存在 Reply 组件时填 message_reference。
        _reply_id = next(
            (
                str(_component.id).strip()
                for _component in (getattr(message_to_send, "chain", None) or [])
                if isinstance(_component, Reply) and str(_component.id or "").strip()
            ),
            "",
        )
        if _reply_id:
            # Chat quotes use msg_idx. Channel quotes use the message ID.
            if isinstance(source, GroupMessage | C2CMessage):
                _ref_idx = (
                    _reply_id
                    if _reply_id.startswith("REFIDX_")
                    else source.reference_id
                )
            else:
                _ref_idx = _reply_id
            if _ref_idx:
                payload["message_reference"] = {"message_id": _ref_idx}

        ret = None

        match source:
            case GroupMessage() | Interaction(scene="group"):
                if not source.group_openid:
                    raise ValueError("[QQOfficial] Group reply has no group_openid.")

                await self.attach_media(
                    payload,
                    plain_text,
                    image=image_base64,
                    voice=record_file_path,
                    video=video_file_source,
                    file=file_source,
                    filename=file_name,
                    group_openid=source.group_openid,
                )
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.messages.send_group(
                        group_openid=source.group_openid,  # type: ignore
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case C2CMessage() | Interaction(scene="c2c"):
                openid = (
                    source.user_openid
                    if isinstance(source, Interaction)
                    else source.sender_id
                )
                if not openid:
                    raise ValueError("[QQOfficial] C2C reply has no user_openid.")

                await self.attach_media(
                    payload,
                    plain_text,
                    image=image_base64,
                    voice=record_file_path,
                    video=video_file_source,
                    file=file_source,
                    filename=file_name,
                    openid=openid,
                )
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda reply: self.post_c2c_message(
                        openid=openid,
                        stream=stream,
                        **reply,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case ChannelMessage() | Interaction(scene="guild"):
                if not source.channel_id:
                    raise ValueError("[QQOfficial] Channel reply has no channel_id.")
                if image_path:
                    payload["file_image"] = image_path
                # Guild text-channel send API (/channels/{channel_id}/messages) does not use v2 msg_type.
                payload.pop("msg_type", None)
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.messages.send_channel(
                        channel_id=source.channel_id,
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                    stream=stream,
                )

            case DirectMessage():
                if not getattr(source, "guild_id", None):
                    raise ValueError(
                        "[QQOfficial] Direct message reply has no guild_id."
                    )
                if image_path:
                    payload["file_image"] = image_path
                # Guild DM send API (/dms/{guild_id}/messages) does not use v2 msg_type.
                payload.pop("msg_type", None)
                ret = await self._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.bot.messages.send_dm(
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
        except APIError as err:
            # Change the request only on explicit reference errors. Quota,
            # rejection, timeouts and permission failures must propagate.
            if (payload.get("msg_id") or payload.get("event_id")) and err.code in {
                304026,
                304027,
                40034005,
                40034025,
                40034026,
                40034036,
            }:
                proactive = payload.copy()
                proactive.pop("msg_id", None)
                proactive.pop("event_id", None)
                try:
                    return await send_func(proactive)
                except APIError as followup:
                    # Further Markdown fallback must use the accepted reply mode.
                    err = followup
                    payload = proactive

            if (
                stream
                and err.code == QQOfficialMessageEvent.STREAM_MARKDOWN_NEWLINE_ERROR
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
                err.code
                not in {50056, QQOfficialMessageEvent.MARKDOWN_NOT_ALLOWED_ERROR}
                or not payload.get("markdown")
                or not plain_text
            ):
                raise err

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

    async def post_c2c_message(
        self,
        openid: str,
        *,
        stream: dict | None = None,
        **payload: Any,
    ) -> MessageReceipt:
        """Route ordinary messages and incremental text to their respective APIs."""
        if stream is None:
            return await self.bot.messages.send_c2c(openid, **payload)
        markdown = payload.get("markdown")
        receipt = await self.bot.messages.send_stream(
            openid,
            markdown["content"] if markdown else payload["content"],
            index=stream["index"],
            input_state=stream["state"],
            stream_msg_id=stream.get("id"),
            content_type=stream.get("content_type", "markdown" if markdown else "text"),
            msg_id=payload.get("msg_id"),
            event_id=payload.get("event_id"),
            msg_seq=payload["msg_seq"],
        )
        stream.setdefault("content_type", "markdown" if markdown else "text")
        return receipt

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
