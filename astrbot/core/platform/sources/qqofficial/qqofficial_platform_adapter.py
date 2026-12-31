from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections import OrderedDict
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from qqbot import (
    C2CMessage,
    ChannelMessage,
    Client,
    DirectMessage,
    Event,
    EventType,
    GroupEvent,
    GroupMessage,
    Intents,
    Interaction,
    Ready,
    ReconnectInfo,
    WebSocketOptions,
)
from qqbot.types import Markdown

if TYPE_CHECKING:
    from ..qqofficial_webhook.qo_webhook_adapter import QQOfficialWebhookPlatformAdapter

from astrbot import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    ActionRow,
    At,
    ButtonInteraction,
    File,
    Image,
    Plain,
    Record,
    Reply,
    Video,
)
from astrbot.api.platform import (
    AstrBotMessage,
    Group,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.message.components import BaseMessageComponent
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.platform.button_interaction import decode_button_callback
from astrbot.core.utils.media_utils import MediaResolver

from ...register import register_platform_adapter
from .qqofficial_group_info import get_qq_group
from .qqofficial_message_event import (
    QQGroupMemberNotice,
    QQOfficialMediaSender,
    QQOfficialMessageEvent,
)
from .qqofficial_plugin_api import QQOfficialPluginAPI

_MEMBER_EVENT_TTL = 60.0
_MEMBER_EVENT_LIMIT = 1024


async def _handle_interaction_create(client: Any, interaction: Interaction) -> None:
    """Acknowledge and dispatch a QQ button or quick-menu interaction.

    Args:
        client: QQ websocket or webhook bot client.
        interaction: QQ interaction payload parsed by the QQ SDK.
    """
    if not interaction.needs_ack:
        return
    try:
        abm = await asyncio.to_thread(
            QQOfficialPlatformAdapter._parse_interaction_from_qqofficial, interaction
        )
    except ValueError as exc:
        logger.warning("[QQOfficial] Ignore invalid button interaction: %s", exc)
        await interaction.ack(1)
        return

    await interaction.ack()
    client.platform.remember_session_scene(abm.session_id, interaction.scene)
    client.platform.commit_event(client.platform.create_event(abm))


class QQOfficialClient(Client):
    """Use one event mapping for WebSocket and signed HTTP callbacks."""

    def __init__(
        self,
        app_id: str,
        secret: str,
        platform: QQOfficialPlatformAdapter | QQOfficialWebhookPlatformAdapter,
        **client_options: Any,
    ) -> None:
        client_options.setdefault("timeout", 20)
        super().__init__(app_id, secret, **client_options)
        self.platform = platform
        self.bot_user_id = app_id
        self.api = QQOfficialPluginAPI(self)
        self.dm_guild_ids: dict[str, str] = {}
        self.proactive_sequences = count(1)
        self.on(EventType.READY)(self.on_ready)
        self.on(EventType.RESUMED)(self.on_ready)
        self.on(EventType.GROUP_AT_MESSAGE_CREATE)(self.on_group_at_message_create)
        self.on(EventType.GROUP_MESSAGE_CREATE)(self.on_group_message_create)
        self.on(EventType.AT_MESSAGE_CREATE)(self.on_at_message_create)
        self.on(EventType.DIRECT_MESSAGE_CREATE)(self.on_direct_message_create)
        self.on(EventType.C2C_MESSAGE_CREATE)(self.on_c2c_message_create)
        self.on_interaction(self.on_interaction_create)

    async def on_ready(self, event: Event) -> None:
        """Remember the bot account across resumes and clear transient errors.

        Args:
            event: Gateway READY or RESUMED event.
        """
        if isinstance(event, Ready) and event.user.get("id"):
            self.bot_user_id = str(event.user["id"])
        if self.websocket.ready:
            self.platform.clear_errors()

    # 收到群消息
    async def on_group_at_message_create(self, message: GroupMessage) -> None:
        await self.on_group_message_create(message, force_group_mention=True)

    async def on_group_message_create(
        self, message: GroupMessage, *, force_group_mention: bool = False
    ) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.GROUP_MESSAGE,
            force_group_mention=force_group_mention,
            bot=self,
        )
        abm.group_id = cast(str, message.group_openid)
        abm.session_id = abm.group_id
        self.platform.remember_session_scene(abm.session_id, "group")
        self._commit(abm)

    # 收到频道消息
    async def on_at_message_create(self, message: ChannelMessage) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.GROUP_MESSAGE,
        )
        abm.group_id = message.channel_id
        abm.session_id = abm.group_id
        self.platform.remember_session_scene(abm.session_id, "channel")
        self._commit(abm)

    # 收到私聊消息
    async def on_direct_message_create(self, message: DirectMessage) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.FRIEND_MESSAGE,
        )
        abm.session_id = abm.sender.user_id
        # AstrBot keys friend sessions by sender, while QQ expects the
        # virtual DM guild ID for subsequent sends through send_by_session.
        self.dm_guild_ids[abm.session_id] = message.guild_id
        self.platform.remember_session_scene(abm.session_id, "dm")
        self._commit(abm)

    # 收到 C2C 消息
    async def on_c2c_message_create(self, message: C2CMessage) -> None:
        abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
            message,
            MessageType.FRIEND_MESSAGE,
        )
        abm.session_id = abm.sender.user_id
        self.dm_guild_ids.pop(abm.session_id, None)
        self.platform.remember_session_scene(abm.session_id, "friend")
        self._commit(abm)

    async def on_interaction_create(self, interaction: Interaction) -> None:
        """Handle a QQ inline-keyboard click.

        Args:
            interaction: QQ interaction payload parsed by the QQ SDK.
        """
        await _handle_interaction_create(self, interaction)

    def _commit(self, abm: AstrBotMessage) -> None:
        self.platform.remember_session_message_id(abm.session_id, abm.message_id)
        self.platform.commit_event(self.platform.create_event(abm))


@register_platform_adapter("qq_official", "QQ 机器人官方 API 适配器")
class QQOfficialPlatformAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)

        self.appid = platform_config["appid"]
        self.secret = platform_config["secret"]
        qq_group = platform_config["enable_group_c2c"]
        guild_dm = platform_config["enable_guild_direct_message"]
        self.intents = Intents.PUBLIC_GUILD_MESSAGES | Intents.INTERACTION
        if qq_group:
            self.intents |= Intents.GROUP_AND_C2C_EVENT
            if platform_config.get("enable_group_member_event", False):
                self.intents |= Intents.GROUP_MEMBER_EVENT
        if guild_dm:
            self.intents |= Intents.DIRECT_MESSAGE
        self.client = QQOfficialClient(str(self.appid), self.secret, self)
        if self.intents & Intents.GROUP_MEMBER_EVENT:
            self._member_events: OrderedDict[str, float] = OrderedDict()
            self.client.on(EventType.GROUP_MEMBER_ADD)(self._on_member_event)
            self.client.on(EventType.GROUP_MEMBER_REMOVE)(self._on_member_event)

        self._session_last_message_id: dict[str, str] = {}
        self._session_scene: dict[str, str] = {}
        self._allow_group_proactive_send = True

        self.test_mode = os.environ.get("TEST_MODE", "off") == "on"

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        await self._send_by_session_common(session, message_chain)

    async def _send_by_session_common(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        """Send a message after resolving the QQ Official delivery session.

        Args:
            session: Persisted session used to route the message.
            message_chain: Message content to send.

        Returns:
            None.
        """
        if session.message_type == MessageType.GROUP_MESSAGE:
            session = MessageSesion(
                session.platform_id,
                session.message_type,
                session.session_id.rsplit("_", 1)[-1],
            )

        msg_id = self._session_last_message_id.get(session.session_id)
        message_chains = QQOfficialMessageEvent._split_message_chain_by_media(
            message_chain
        )
        for chunk in message_chains:
            await QQOfficialPlatformAdapter._send_session_chunk(
                self, session, chunk, msg_id
            )

    async def _send_session_chunk(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
        msg_id: str | None,
    ) -> None:
        (
            plain_text,
            image_base64,
            image_path,
            record_file_path,
            video_file_source,
            file_source,
            file_name,
        ) = await QQOfficialMessageEvent._parse_to_qqofficial(
            message_chain,
            allow_at_everyone=session.message_type == MessageType.GROUP_MESSAGE,
        )
        keyboard = None
        if any(isinstance(part, ActionRow) for part in message_chain.chain):
            keyboard = await asyncio.to_thread(
                QQOfficialMessageEvent._parse_keyboard, message_chain
            )
        if keyboard and not plain_text:
            plain_text = next(
                (
                    row.fallback_text
                    for row in message_chain.chain
                    if isinstance(row, ActionRow) and row.fallback_text
                ),
                "",
            ) or " / ".join(
                button.label
                for row in message_chain.chain
                if isinstance(row, ActionRow)
                for button in row.buttons
            )
        if (
            not plain_text
            and not image_path
            and not image_base64
            and not record_file_path
            and not video_file_source
            and not file_source
            and not keyboard
        ):
            return

        # 主动推送不需要 msg_id，见 https://github.com/AstrBotDevs/AstrBot/issues/7904
        scene = self._session_scene.get(session.session_id)
        allow_group_proactive_send = (
            session.message_type == MessageType.GROUP_MESSAGE
            and scene == "group"
            and getattr(self, "_allow_group_proactive_send", False)
        )
        if (
            not msg_id
            and session.message_type != MessageType.FRIEND_MESSAGE
            and not allow_group_proactive_send
        ):
            logger.warning(
                "[QQOfficial] No cached msg_id for session: %s, skip send_by_session",
                session.session_id,
            )
            return

        use_md = getattr(message_chain, "use_markdown_", None)
        if use_md is False:
            payload: dict[str, Any] = {"content": plain_text}
        else:
            payload = {
                "markdown": Markdown(content=plain_text) if plain_text else None,
                "msg_type": 2,
            }
        if keyboard:
            payload["keyboard"] = keyboard
        if msg_id and not allow_group_proactive_send:
            payload["msg_id"] = msg_id
        ret: Any = None
        media_sender = QQOfficialMediaSender(self.client)

        if session.message_type == MessageType.GROUP_MESSAGE:
            if scene == "group":
                payload["msg_seq"] = next(self.client.proactive_sequences)
                await media_sender.attach_media(
                    payload,
                    plain_text,
                    image=image_base64,
                    voice=record_file_path,
                    video=video_file_source,
                    file=file_source,
                    filename=file_name,
                    group_openid=session.session_id,
                )
                ret = await QQOfficialMessageEvent._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.client.messages.send_group(
                        group_openid=session.session_id,
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                )
            else:
                if image_path:
                    payload["file_image"] = image_path
                # Guild text-channel send API does not use the QQ v2 msg_type field.
                payload.pop("msg_type", None)
                ret = await QQOfficialMessageEvent._send_with_markdown_fallback(
                    send_func=lambda retry_payload: self.client.messages.send_channel(
                        channel_id=session.session_id,
                        **retry_payload,
                    ),
                    payload=payload,
                    plain_text=plain_text,
                )

        elif session.message_type == MessageType.FRIEND_MESSAGE and scene == "dm":
            guild_id = self.client.dm_guild_ids.get(session.session_id)
            if not guild_id or not msg_id:
                logger.warning("[QQOfficial] Missing guild DM session context")
                return
            if image_path:
                payload["file_image"] = image_path
            payload.pop("msg_type", None)
            ret = await QQOfficialMessageEvent._send_with_markdown_fallback(
                send_func=lambda retry_payload: self.client.messages.send_dm(
                    guild_id=guild_id, **retry_payload
                ),
                payload=payload,
                plain_text=plain_text,
            )
        elif session.message_type == MessageType.FRIEND_MESSAGE:
            # Standalone C2C sends are subject to the user's proactive quota.
            payload.pop("msg_id", None)
            payload["msg_seq"] = next(self.client.proactive_sequences)
            await media_sender.attach_media(
                payload,
                plain_text,
                image=image_base64,
                voice=record_file_path,
                video=video_file_source,
                file=file_source,
                filename=file_name,
                openid=session.session_id,
            )
            ret = await QQOfficialMessageEvent._send_with_markdown_fallback(
                send_func=lambda retry_payload: self.client.messages.send_c2c(
                    session.session_id,
                    **retry_payload,
                ),
                payload=payload,
                plain_text=plain_text,
            )
        else:
            logger.warning(
                "[QQOfficial] Unsupported message type for send_by_session: %s",
                session.message_type,
            )
            return

        sent_message_id = self._extract_message_id(ret)
        # Guild replies require the most recent inbound ID. An outbound
        # receipt cannot serve as the user's reply context.
        if sent_message_id and scene not in {"dm", "channel", "guild"}:
            self.remember_session_message_id(session.session_id, sent_message_id)
        await Platform.send_by_session(self, session, message_chain)

    async def _on_member_event(self, event: GroupEvent) -> None:
        # The SDK also coerces numeric IDs to strings; QQ OpenIDs must be strings.
        for key in ("group_openid", "member_openid"):
            value = event.raw_data.get(key)
            if not isinstance(value, str) or not value.strip():
                logger.warning(
                    "[QQOfficial] Ignoring %s with invalid %s", event.name, key
                )
                return

        if event.event_id is not None and not isinstance(event.event_id, str):
            logger.warning("[QQOfficial] Ignoring %s with invalid event ID", event.name)
            return
        seen = self._member_events
        now = time.monotonic()
        while seen and next(iter(seen.values())) < now - _MEMBER_EVENT_TTL:
            seen.popitem(last=False)
        if event.event_id and event.event_id in seen:
            return

        timestamp = (
            event.timestamp
            if event.timestamp and event.timestamp > 0
            else int(time.time())
        )
        notice = QQGroupMemberNotice(event, timestamp, self.client.bot_user_id)
        message = AstrBotMessage()
        message.timestamp = timestamp
        message.raw_message = notice
        message.message_id = notice.event_id or uuid.uuid4().hex
        message.self_id = notice.self_id
        message.type = MessageType.GROUP_MESSAGE
        message.session_id = notice.group_openid
        message.group = Group(group_id=notice.group_openid)
        message.sender = MessageMember(user_id=notice.member_openid)
        message.message = []
        message.message_str = ""
        # A notice must not replace the last replyable group message ID.
        self.remember_session_scene(message.session_id, "group")
        self.commit_event(self.create_event(message))
        if event.event_id:
            seen[event.event_id] = now
            if len(seen) > _MEMBER_EVENT_LIMIT:
                seen.popitem(last=False)

    def remember_session_message_id(self, session_id: str, message_id: str) -> None:
        if not session_id or not message_id:
            return
        self._session_last_message_id[session_id] = message_id

    def remember_session_scene(self, session_id: str, scene: str) -> None:
        if not session_id or not scene:
            return
        self._session_scene[session_id] = scene

    def _extract_message_id(self, ret: Any) -> str | None:
        if isinstance(ret, dict):
            message_id = ret.get("id")
            return str(message_id) if message_id else None
        message_id = getattr(ret, "id", None)
        if message_id:
            return str(message_id)
        return None

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            name="qq_official",
            description="QQ 机器人官方 API 适配器",
            id=cast(str, self.config.get("id")),
            support_proactive_message=True,
        )

    def create_event(self, message: AstrBotMessage) -> QQOfficialMessageEvent:
        """Creates a QQ Official message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created QQ Official message event.
        """
        return QQOfficialMessageEvent(
            message.message_str,
            message,
            self.meta(),
            message.session_id,
            self.client,
        )

    @staticmethod
    def _parse_interaction_from_qqofficial(
        interaction: Interaction,
    ) -> AstrBotMessage:
        """Convert a QQ button interaction into an AstrBot message.

        Args:
            interaction: QQ inline-keyboard interaction.

        Returns:
            Normalized AstrBot message carrying a ButtonInteraction component.

        Raises:
            ValueError: The interaction lacks a routable button or session target.
        """
        button_id = (
            interaction.feature_id if interaction.type == 12 else interaction.button_id
        )
        button_data = interaction.button_data
        try:
            action_id, data = decode_button_callback(button_data, allow_expired=True)
        except ValueError:
            if button_data.startswith("astrbot:"):
                raise
            action_id = button_id or button_data
            data = button_data or None
        if not action_id:
            raise ValueError("QQ button interaction has no button identifier.")

        abm = AstrBotMessage()
        abm.timestamp = int(time.time())
        abm.raw_message = interaction
        abm.message_id = str(interaction.id)
        abm.self_id = str(interaction.application_id or "qq_official")
        if interaction.scene == "group":
            abm.type = MessageType.GROUP_MESSAGE
            abm.session_id = str(interaction.group_openid or "")
            abm.group_id = abm.session_id
            sender_id = str(interaction.group_member_openid or "")
        elif interaction.scene == "guild":
            abm.type = MessageType.GROUP_MESSAGE
            abm.session_id = str(interaction.channel_id or "")
            abm.group_id = abm.session_id
            sender_id = interaction.user_id
        else:
            abm.type = MessageType.FRIEND_MESSAGE
            abm.session_id = str(interaction.user_openid or "")
            sender_id = abm.session_id
        if not abm.session_id or not sender_id:
            raise ValueError("QQ button interaction has no session or sender target.")

        component = ButtonInteraction(
            action_id=action_id,
            data=data,
            interaction_id=str(interaction.id),
            source_message_id=interaction.message_id or None,
            callback_data=button_data if button_data.startswith("astrbot:") else None,
        )
        abm.sender = MessageMember(sender_id)
        abm.message = [component]
        abm.message_str = ""
        return abm

    @staticmethod
    def _normalize_attachment_url(url: str | None) -> str:
        if not url:
            return ""
        if url.startswith("http://") or url.startswith("https://"):
            return url
        return f"https://{url}"

    @staticmethod
    async def _prepare_audio_attachment(
        url: str,
        filename: str,
    ) -> Record:
        ext = Path(filename).suffix.lower()
        source_ext = ext or ".audio"
        path_wav = await MediaResolver(
            url,
            media_type="audio",
            default_suffix=source_ext,
        ).to_path(target_format="wav")

        return Record(file=path_wav, url=path_wav)

    @staticmethod
    async def _append_attachments(
        msg: list[BaseMessageComponent],
        attachments: list | None,
    ) -> None:
        if not attachments:
            return

        for attachment in attachments:
            if isinstance(attachment, dict):
                content_type = str(
                    attachment.get("content_type")
                    or attachment.get("contentType")
                    or "",
                ).lower()
                url = QQOfficialPlatformAdapter._normalize_attachment_url(
                    cast(str | None, attachment.get("url"))
                )
                filename = cast(
                    str,
                    attachment.get("filename")
                    or attachment.get("name")
                    or "attachment",
                )
            else:
                content_type = (getattr(attachment, "content_type", "") or "").lower()
                url = QQOfficialPlatformAdapter._normalize_attachment_url(
                    getattr(attachment, "url", None)
                )
                filename = cast(
                    str,
                    getattr(attachment, "filename", None)
                    or getattr(attachment, "name", None)
                    or "attachment",
                )
            wav_url = (
                attachment.get("voice_wav_url")
                if isinstance(attachment, dict)
                else getattr(attachment, "voice_wav_url", None)
            )
            if wav_url:
                url = QQOfficialPlatformAdapter._normalize_attachment_url(wav_url)
                content_type = "audio/wav"
                filename = "voice.wav"
            if not url:
                continue

            if content_type.startswith("image"):
                msg.append(Image.fromURL(url))
            else:
                ext = Path(filename).suffix.lower()
                image_exts = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
                audio_exts = {
                    ".mp3",
                    ".wav",
                    ".ogg",
                    ".m4a",
                    ".amr",
                    ".silk",
                }
                video_exts = {
                    ".mp4",
                    ".mov",
                    ".avi",
                    ".mkv",
                    ".webm",
                }

                if content_type.startswith(("voice", "audio/")) or ext in audio_exts:
                    try:
                        msg.append(
                            await QQOfficialPlatformAdapter._prepare_audio_attachment(
                                url,
                                filename,
                            )
                        )
                    except Exception as e:
                        logger.warning(
                            "[QQOfficial] Failed to prepare audio attachment: %s",
                            type(e).__name__,
                        )
                        msg.append(Record.fromURL(url))
                elif content_type.startswith("video") or ext in video_exts:
                    msg.append(Video.fromURL(url))
                elif content_type.startswith("image") or ext in image_exts:
                    msg.append(Image.fromURL(url))
                else:
                    msg.append(File(name=filename, file=url, url=url))

    @staticmethod
    def _parse_face_message(content: str) -> str:
        """Parse QQ official face message format and convert to readable text.

        QQ official face message format:
        <faceType=4,faceId="",ext="eyJ0ZXh0IjoiW+a7oeWktOmXruWPt10ifQ==">

        The ext field contains base64-encoded JSON with a 'text' field
        describing the emoji (e.g., '[满头问号]').

        Args:
            content: The message content that may contain face tags.

        Returns:
            Content with face tags replaced by readable emoji descriptions.
        """
        import base64
        import json
        import re

        def replace_face(match):
            face_tag = match.group(0)
            # Extract ext field from the face tag
            ext_match = re.search(r'ext="([^"]*)"', face_tag)
            if ext_match:
                try:
                    ext_encoded = ext_match.group(1)
                    # Decode base64 and parse JSON
                    ext_decoded = base64.b64decode(ext_encoded).decode("utf-8")
                    ext_data = json.loads(ext_decoded)
                    emoji_text = ext_data.get("text", "")
                    if emoji_text:
                        return f"[表情:{emoji_text}]"
                except Exception:
                    pass
            # Fallback if parsing fails
            return "[表情]"

        # Match face tags: <faceType=...>
        return re.sub(r"<faceType=\d+[^>]*>", replace_face, content)

    @staticmethod
    def _strip_bot_mention_markup(content: str | None, mention_id: str) -> str:
        """Remove the current bot's QQ mention markup from incoming text.

        Args:
            content: Raw QQ message content.
            mention_id: OpenID of the mentioned bot.

        Returns:
            Message content with current and legacy bot mention markup removed.
        """
        import re

        escaped_id = re.escape(mention_id)
        markup_pattern = (
            rf'(?:<qqbot-at-user\s+id="{escaped_id}"\s*/>|<@!?{escaped_id}>)'
        )
        return re.sub(rf"(?:[ \t]*{markup_pattern}[ \t]*)+", " ", content or "")

    @staticmethod
    def _parse_ordered_mentions(
        content: str | None,
        mention_names: dict[str, str],
    ) -> list[BaseMessageComponent]:
        """Split group text into ordered Plain/At components at mention tags.

        Args:
            content: Raw QQ message content containing mention markup.
            mention_names: Known mention identifiers mapped to usernames.

        Returns:
            Ordered components with each confirmed mention kept at its original position.
        """
        import re

        content = content or ""
        if not mention_names:
            components: list[BaseMessageComponent] = []
            parsed = QQOfficialPlatformAdapter._parse_face_message(content)
            if parsed:
                components.append(Plain(parsed))
            return components
        tag_pattern = re.compile(
            "|".join(
                rf'(?:<qqbot-at-user\s+id="{re.escape(mention_id)}"\s*/>|'
                rf"<@!?{re.escape(mention_id)}>)"
                for mention_id in sorted(mention_names, key=len, reverse=True)
            )
        )
        components = []
        cursor = 0
        for match in tag_pattern.finditer(content):
            text = content[cursor : match.start()]
            if text:
                components.append(
                    Plain(QQOfficialPlatformAdapter._parse_face_message(text))
                )
            tag = match.group(0)
            if tag.startswith("<qqbot-at-user"):
                mention_id = re.search(r'id="([^"]*)"', tag).group(1)
            else:
                mention_id = tag[2:].lstrip("!")[:-1]
            components.append(At(qq=mention_id, name=mention_names.get(mention_id, "")))
            cursor = match.end()
        tail = content[cursor:]
        if tail:
            components.append(
                Plain(QQOfficialPlatformAdapter._parse_face_message(tail))
            )
        return components

    @staticmethod
    async def _parse_from_qqofficial(
        message: ChannelMessage | GroupMessage | DirectMessage | C2CMessage,
        message_type: MessageType,
        *,
        force_group_mention: bool = False,
        bot: Client | None = None,
    ) -> AstrBotMessage:
        """Parse a QQ message and optionally enrich its group before event creation.

        Args:
            message: Incoming QQ message with preserved raw payload fields.
            message_type: AstrBot message type for this event.
            force_group_mention: Treat a GROUP_AT_MESSAGE_CREATE event as a bot mention.
            bot: Authenticated client used for cached QQ group metadata lookups.

        Returns:
            Parsed message with available sender, group and message components.
        """
        abm = AstrBotMessage()
        abm.type = message_type
        abm.timestamp = int(time.time())
        abm.raw_message = message
        abm.message_id = message.id
        # abm.tag = "qq_official"
        msg: list[BaseMessageComponent] = []
        message_reference = getattr(message, "message_reference", None)
        quoted_message_id = getattr(message_reference, "message_id", None)
        raw_message_type = getattr(message, "message_type", None)
        try:
            is_quoted_message = int(raw_message_type or 0) == 103
        except (TypeError, ValueError):
            is_quoted_message = False
        msg_elements = getattr(message, "msg_elements", None)
        quoted_message_str = ""
        quoted_element_message_id = ""
        quoted_chain: list[BaseMessageComponent] = []
        if is_quoted_message and isinstance(msg_elements, list) and msg_elements:
            quoted_element = msg_elements[0]
            if isinstance(quoted_element, dict):
                quoted_content = quoted_element.get("content")
                quoted_attachments = quoted_element.get("attachments")
                quoted_element_message_id = str(
                    quoted_element.get("id") or quoted_element.get("message_id") or "",
                )
            else:
                quoted_content = getattr(quoted_element, "content", None)
                quoted_attachments = getattr(quoted_element, "attachments", None)
                quoted_element_message_id = str(
                    getattr(quoted_element, "id", None)
                    or getattr(quoted_element, "message_id", None)
                    or "",
                )

            quoted_message_str = QQOfficialPlatformAdapter._parse_face_message(
                str(quoted_content or "").strip()
            )
            if quoted_message_str:
                quoted_chain.append(Plain(quoted_message_str))
            if isinstance(quoted_attachments, list):
                await QQOfficialPlatformAdapter._append_attachments(
                    quoted_chain,
                    quoted_attachments,
                )
        if quoted_message_id or quoted_element_message_id or quoted_chain:
            msg.append(
                Reply(
                    id=str(quoted_message_id or quoted_element_message_id or ""),
                    chain=quoted_chain,
                    message_str=quoted_message_str,
                    text=quoted_message_str,
                )
            )

        if isinstance(message, GroupMessage) or isinstance(
            message,
            C2CMessage,
        ):
            if isinstance(message, GroupMessage):
                abm.sender = MessageMember(
                    message.sender_id,
                    getattr(message.author, "member_nickname", "")
                    or getattr(message.author, "username", "")
                    or "",
                )
                raw_data = getattr(message, "raw_data", {})
                group_name = getattr(message, "group_name", None)
                if not group_name and isinstance(raw_data, dict):
                    group_name = raw_data.get("group_name")
                abm.group = Group(
                    group_id=message.group_openid,
                    group_name=str(group_name) if group_name else None,
                )
                if bot is not None:
                    await get_qq_group(bot, abm.group)
                mentions = getattr(message, "mentions", None) or []
                bot_mentions = [
                    mention
                    for mention in mentions
                    if getattr(mention, "is_you", False) is True
                    and getattr(mention, "id", None) is not None
                ]
                bot_mention_ids = [str(mention.id) for mention in bot_mentions]
                plain_content_raw = message.content or ""
                for mention_id in bot_mention_ids:
                    plain_content_raw = (
                        QQOfficialPlatformAdapter._strip_bot_mention_markup(
                            plain_content_raw,
                            mention_id,
                        )
                    )
                abm.message_str = QQOfficialPlatformAdapter._parse_face_message(
                    plain_content_raw.strip()
                )
                abm.self_id = bot_mention_ids[0] if bot_mention_ids else "qq_official"
                mention_names = {
                    str(mention.id): str(getattr(mention, "username", "") or "")
                    for mention in mentions
                    if getattr(mention, "id", None) is not None
                }
                components = QQOfficialPlatformAdapter._parse_ordered_mentions(
                    message.content, mention_names
                )
                # QQ may signal a bot mention without including an inline tag.
                if (force_group_mention or bot_mentions) and not any(
                    isinstance(component, At) and component.qq == abm.self_id
                    for component in components
                ):
                    msg.append(
                        At(qq=abm.self_id, name=mention_names.get(abm.self_id, ""))
                    )
                msg.extend(components)
                if not msg:
                    msg.append(Plain(""))
            else:
                abm.sender = MessageMember(
                    message.sender_id,
                    getattr(message.author, "username", "") or "",
                )
                abm.message_str = QQOfficialPlatformAdapter._parse_face_message(
                    (message.content or "").strip()
                )
                abm.self_id = "unknown_selfid"
                msg.append(At(qq="qq_official"))
                msg.append(Plain(abm.message_str))
            await QQOfficialPlatformAdapter._append_attachments(
                msg, message.attachments
            )
            abm.message = msg

        elif isinstance(message, ChannelMessage) or isinstance(
            message,
            DirectMessage,
        ):
            if isinstance(message, ChannelMessage):
                abm.self_id = (
                    str(message.mentions[0].id) if message.mentions else "qq_official"
                )
            else:
                abm.self_id = ""

            plain_content = QQOfficialPlatformAdapter._parse_face_message(
                QQOfficialPlatformAdapter._strip_bot_mention_markup(
                    message.content,
                    str(abm.self_id),
                ).strip()
            )

            await QQOfficialPlatformAdapter._append_attachments(
                msg, message.attachments
            )
            abm.message = msg
            abm.message_str = plain_content
            abm.sender = MessageMember(
                str(message.author.id),
                str(message.author.username),
            )
            if isinstance(message, DirectMessage):
                msg.append(At(qq="qq_official"))
            msg.append(Plain(plain_content))

            if isinstance(message, ChannelMessage):
                raw_data = getattr(message, "raw_data", {})
                channel_name = getattr(message, "channel_name", None)
                if not channel_name and isinstance(raw_data, dict):
                    channel_name = raw_data.get("channel_name")
                abm.group = Group(
                    group_id=message.channel_id,
                    group_name=str(channel_name) if channel_name else None,
                )
        else:
            raise ValueError(f"Unknown message type: {message_type}")
        if not abm.self_id:
            abm.self_id = "qq_official"
        return abm

    def _on_reconnect(self, info: ReconnectInfo) -> None:
        if not self.last_error:
            self.record_error(
                f"QQ gateway reconnecting (shard={info.shard_id}, code={info.code})"
            )

    async def run(self) -> None:
        """Delegate reconnects, shard admission and resume to the SDK."""
        await self.client.start(
            self.intents, options=WebSocketOptions(on_reconnect=self._on_reconnect)
        )

    def get_client(self) -> QQOfficialClient:
        return self.client

    async def terminate(self) -> None:
        await self.client.close()
        logger.info("QQ 官方机器人接口 适配器已被关闭")
