import asyncio
import json
import re
from collections.abc import Awaitable, Callable

from pydantic import ValidationError

from astrbot import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, AtAll, Image, Plain, Reply
from astrbot.api.platform import (
    AstrBotMessage,
    Group,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
    register_platform_adapter,
)
from astrbot.core.message.components import (
    BaseMessageComponent,
    ButtonInteraction,
    File,
    PrivateAttr,
    Record,
    Video,
)
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.platform.button_interaction import decode_button_callback
from astrbot.core.utils.media_utils import MediaResolver

from .kook_client import KookClient
from .kook_config import KookConfig
from .kook_event import KookEvent
from .kook_roles_record import KookRolesRecord
from .kook_types import (
    ContainerModule,
    FileModule,
    HeaderModule,
    ImageGroupModule,
    KmarkdownElement,
    KookCardMessageContainer,
    KookChannelType,
    KookMarkdownMentionRolePart,
    KookMentionTagName,
    KookMessageEventData,
    KookMessageType,
    KookModuleType,
    KookRoleExtraType,
    PlainTextElement,
    SectionModule,
    VoiceModule,
)

KOOK_AT_SELECTOR_REGEX = re.compile(r"\((met|rol)\)([^()]+)\(\1\)")
AT_MENTION_PREFIX_REGEX = re.compile(r"^@[^\s]+(\s*-\s*[^\s]+)?\s*")


class _KookVoiceRecord(Record):
    """Represents a KOOK voice card whose audio is fetched on first read."""

    _get_voice_url: Callable[[], Awaitable[str]] = PrivateAttr()

    def __init__(
        self, client: KookClient, event: KookMessageEventData, media_id: int
    ) -> None:
        super().__init__(file=None)

        # Session waiters copy message components without copying the HTTP client.
        async def get_voice_url() -> str:
            return await client.get_voice_url(event, media_id)

        self._get_voice_url = get_voice_url

    async def _resolve_file_source(self) -> str:
        """Downloads audio from a temporary playback URL on first read.

        Returns:
            The local audio path.
        """
        if self.file is None:
            url = await self._get_voice_url()
            self.file = await Record(file=url).convert_to_file_path()
        return self.file


@register_platform_adapter(
    "kook",
    "KOOK 适配器",
    support_streaming_message=False,
)
class KookPlatformAdapter(Platform):
    def __init__(
        self, platform_config: dict, platform_settings: dict, event_queue: asyncio.Queue
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.kook_config = KookConfig.from_dict(platform_config)
        logger.debug(f"[KOOK] 配置: {self.kook_config.pretty_jsons()}")
        self.settings = platform_settings
        self.client = KookClient(self.kook_config, self._on_received)
        self._reconnect_task = None
        self.running = False
        self._main_task = None
        self._roles_cache = KookRolesRecord("", self.client.http_client)

    async def send_by_session(
        self, session: MessageSesion, message_chain: MessageChain
    ):
        inner_message = AstrBotMessage()
        inner_message.session_id = session.session_id
        inner_message.type = session.message_type
        inner_message.message_str = message_chain.get_plain_text()
        message_event = self.create_event(inner_message)
        await message_event.send(message_chain)

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            name="kook",
            description="KOOK 适配器",
            id=self.kook_config.id,
            support_streaming_message=False,
        )

    def _should_ignore_event_by_bot_nickname(self, author_id: str) -> bool:
        return self.client.bot_id == author_id

    async def _on_received(self, event: KookMessageEventData):
        logger.debug(
            f'[KOOK] 收到来自"{event.channel_type.name}"渠道的消息, 消息类型为: {event.type.name}({event.type.value})'
        )
        event_type = event.type
        if event_type in (
            KookMessageType.KMARKDOWN,
            KookMessageType.CARD,
            KookMessageType.IMAGE,
            KookMessageType.FILE,
            KookMessageType.AUDIO,
            KookMessageType.VIDEO,
        ):
            if self._should_ignore_event_by_bot_nickname(event.author_id):
                logger.debug("[KOOK] 判断此消息为来自机器人自身的消息, 忽略此消息")
                return
            try:
                abm = await self.convert_message(event)
                await self.handle_msg(abm)
            except Exception as e:
                logger.error(f"[KOOK] 消息处理异常: {e}")
        elif event_type == KookMessageType.SYSTEM:
            match event.extra.type:
                case "message_btn_click":
                    try:
                        abm = await self.convert_message(event)
                        if abm is not None:
                            await self.handle_msg(abm)
                    except Exception as e:
                        logger.error(f"[KOOK] Failed to process button click: {e}")
                case KookRoleExtraType():
                    # 此时 target_id 就是频道id(guild_id)
                    guild_id = event.target_id
                    logger.info(
                        f'[KOOK] 收到频道"{guild_id}"的角色更新通知, 类型为"{event.extra.type.value}", 刷新角色id缓存'
                    )
                    self._roles_cache.clear_guild_roles_cache(int(guild_id))
                case _:
                    logger.debug(
                        f'[KOOK] 判断此消息为"{event.extra.type}"类型的系统通知, 因未实现此消息的处理流程而忽略此消息, 原始消息数据: {event.to_json()}'
                    )

    async def run(self):
        """主运行循环"""
        self.running = True
        logger.info("[KOOK] 启动KOOK适配器")

        # 启动主循环
        self._main_task = asyncio.create_task(self._main_loop())

        try:
            await self._main_task
        except asyncio.CancelledError:
            logger.info("[KOOK] 适配器被取消")
        except Exception as e:
            logger.error(f"[KOOK] 适配器运行异常: {e}")
        finally:
            self.running = False
            await self._cleanup()

    async def _main_loop(self):
        """主循环，处理连接和重连"""
        consecutive_failures = 0
        max_consecutive_failures = self.kook_config.max_consecutive_failures
        max_retry_delay = self.kook_config.max_retry_delay

        while self.running:
            try:
                logger.info("[KOOK] 尝试连接KOOK服务器...")

                # 尝试连接
                await self.client.get_bot_info()
                self._roles_cache.set_bot_id(self.client.bot_id)
                success = await self.client.connect()

                if success:
                    logger.info("[KOOK] 连接成功，开始监听消息")
                    consecutive_failures = 0  # 重置失败计数

                    # 等待连接结束（可能是正常关闭或异常）
                    while self.client.running and self.running:
                        try:
                            # 等待 client 内部触发 _stop_event，或者超时 1 秒后重试
                            # 使用 wait_for 配合 timeout 是为了防止极端情况下 self.running 变化没被察觉
                            await asyncio.wait_for(
                                self.client.wait_until_closed(), timeout=1.0
                            )
                        except TimeoutError:
                            # 正常超时，继续下一轮 while 检查
                            continue

                    if self.running:
                        logger.warning("[KOOK] 连接断开，准备重连")

                else:
                    consecutive_failures += 1
                    logger.error(
                        f"[KOOK] 连接失败，连续失败次数: {consecutive_failures}"
                    )

                    if consecutive_failures >= max_consecutive_failures:
                        logger.error("[KOOK] 连续失败次数过多，停止重连")
                        break

                    # 等待一段时间后重试
                    wait_time = min(
                        2**consecutive_failures, max_retry_delay
                    )  # 指数退避
                    logger.info(f"[KOOK] 等待 {wait_time} 秒后重试...")
                    await asyncio.sleep(wait_time)

            except Exception as e:
                consecutive_failures += 1
                logger.error(f"[KOOK] 主循环异常: {e}")

                if consecutive_failures >= max_consecutive_failures:
                    logger.error("[KOOK] 连续异常次数过多，停止重连")
                    break

                await asyncio.sleep(5)

    async def _cleanup(self):
        """清理资源"""
        logger.info("[KOOK] 开始清理资源")

        if self.client:
            try:
                await self.client.close()
            except Exception as e:
                logger.error(f"[KOOK] 关闭客户端异常: {e}")

        if self._main_task and not self._main_task.done():
            self._main_task.cancel()
            try:
                await self._main_task
            except asyncio.CancelledError:
                pass

        logger.info("[KOOK] 资源清理完成")

    async def _convert_text_message_to_component(
        self,
        content: str,
        raw_content: str,
        mention_role_part: list[KookMarkdownMentionRolePart] | None = None,
        guild_id: str | None = None,
        mention_name_map: dict[str, str] | None = None,
    ) -> tuple[list[BaseMessageComponent], str]:
        # kook平台有一个角色(role)的概念,他表示拥有某一类权限的许多用户
        # 且角色本身也有一个自己的id,与正常用户id不同
        # 而在频道中是可以`@`角色的,而想要知道bot是否属于某个角色
        # 需要通过 `/user/view` 接口获取当前bot账号的某个频道下所属角色的id
        # 为了解决 https://github.com/AstrBotDevs/AstrBot/issues/7539
        # 在确定机器人需要响应某个`(rol)xxx(rol)`时,需要将角色id替换装当前的bot id
        # 包装成`At`机器人自己,而`At`的name就保留角色名称
        # 如果没有查询到角色id或者bot不属于某类角色, 则不处理此`(rol)xxx(rol)`
        # 暂时想不到能在不修改原有消息内容的情况下处理这个角色mention的方案

        message_str = raw_content
        bot_id = self.client.bot_id
        bot_nickname = self.client.bot_nickname
        bot_username = self.client.bot_username
        components: list[BaseMessageComponent] = []
        if mention_name_map is None:
            mention_name_map = {}
        cursor = 0

        role_mention_counter = -1

        for match in KOOK_AT_SELECTOR_REGEX.finditer(content):
            if match.start() > cursor:
                plain_text = content[cursor : match.start()].strip(" ")
                if plain_text:
                    components.append(Plain(text=plain_text))

            tag_name = match.group(1)
            mention_target = match.group(2).strip()
            if tag_name == KookMentionTagName.MENTION and mention_target == "all":
                components.append(AtAll())
            elif tag_name == KookMentionTagName.ROLE:
                role_mention_counter += 1
                role_id = 0
                role_mention_name = mention_target
                if mention_role_part is not None:
                    if len(mention_role_part) > role_mention_counter:
                        role_mention_name = mention_role_part[role_mention_counter].name
                        role_id = mention_role_part[role_mention_counter].role_id
                        if (
                            bot_nickname == role_mention_name
                            or bot_username == role_mention_name
                        ):
                            components.append(
                                At(
                                    qq=bot_id,
                                    name=role_mention_name,  # 保留角色名称
                                )
                            )
                            continue
                if not mention_target.isdigit() and role_id == 0:
                    continue

                role_id = role_id or int(mention_target)
                if not guild_id:
                    continue

                if not guild_id.isdigit():
                    continue

                if not await self._roles_cache.has_role_in_channel(
                    role_id, int(guild_id)
                ):
                    continue

                components.append(
                    At(
                        qq=bot_id,
                        name=role_mention_name,  # 保留角色名称
                    )
                )

            elif mention_target:
                components.append(
                    At(
                        qq=mention_target,
                        name=mention_name_map.get(mention_target, ""),
                    )
                )
            cursor = match.end()

        if cursor < len(content):
            tail_text = content[cursor:].strip(" ")
            if tail_text:
                components.append(Plain(text=tail_text))

        message_str = raw_content.strip()
        if components:
            for comp in components:
                if isinstance(comp, Plain):
                    if not comp.text.strip():
                        continue
                    break
                if isinstance(comp, At):
                    if str(comp.qq) == str(self.client.bot_id):
                        message_str = AT_MENTION_PREFIX_REGEX.sub(
                            "",
                            message_str,
                            count=1,
                        ).strip()
                    break
        if not components:
            if message_str:
                components = [Plain(text=message_str)]
            else:
                components = []

        return components, message_str

    async def _parse_kmarkdown_message(
        self, data: KookMessageEventData
    ) -> tuple[list[BaseMessageComponent], str]:
        kmarkdown = data.extra.kmarkdown
        guild_id = data.extra.guild_id
        mention_role_part = None
        if kmarkdown:
            mention_role_part = kmarkdown.mention_role_part
        # 无法处理可能会收到的道具消息content,只能保留原样
        content = str(data.content) or ""
        if kmarkdown is None:
            logger.error(
                f'[KOOK] 无法转换"{KookMessageType.KMARKDOWN.name}"消息, 消息中找不到kmarkdown字段'
            )
            logger.error(f"[KOOK] 原始消息内容: {data.to_json()}")
            return [], ""

        raw_content = kmarkdown.raw_content or content

        mention_name_map: dict[str, str] = {}
        mention_part = kmarkdown.mention_part
        for item in mention_part:
            mention_id = item.id
            if mention_id is None:
                continue
            mention_name_map[str(mention_id)] = str(item.username)

        return await self._convert_text_message_to_component(
            content, raw_content, mention_role_part, guild_id, mention_name_map
        )

    async def _parse_card_message(
        self, data: KookMessageEventData, *, quoted: bool = False
    ) -> tuple[list[BaseMessageComponent], str]:
        """Convert a KOOK card into AstrBot components and readable text.

        Args:
            data: Card message with its original message ID and conversation.
            quoted: Keep quoted audio as a remote reference for request collection.

        Returns:
            Message components and their text summary.
        """
        card_list = KookCardMessageContainer.from_dict(json.loads(str(data.content)))

        text_parts: list[str] = []
        images: list[str] = []
        files: list[tuple[KookModuleType, str, str] | _KookVoiceRecord] = []

        for card in card_list:
            for module in card.modules:
                match module:
                    case SectionModule():
                        if content := self._handle_section_text(module):
                            text_parts.append(content)

                    case ContainerModule() | ImageGroupModule():
                        urls = self._handle_image_group(module)
                        images.extend(urls)
                        text_parts.append(" [image]" * len(urls))

                    case HeaderModule():
                        text_parts.append(module.text.content)

                    case FileModule() if module.src.startswith(("http://", "https://")):
                        files.append((module.type, module.title, module.src))
                        text_parts.append(f" [{module.type.value}]")

                    case VoiceModule(media_id=int()):
                        files.append(
                            _KookVoiceRecord(self.client, data, module.media_id)
                        )
                        text_parts.append(" [voice]")

                    case VoiceModule(src=str(url)) if url.startswith(
                        ("http://", "https://")
                    ):
                        files.append((module.type, "", url))
                        text_parts.append(" [voice]")

                    case _:
                        logger.debug(f"[KOOK] 跳过或未处理模块: {module.type}")

        text = "".join(text_parts)
        message: list[BaseMessageComponent] = []

        if text:
            component_parts, text = await self._convert_text_message_to_component(
                text, text, guild_id=data.extra.guild_id
            )
            message.extend(component_parts)

        for img_url in images:
            message.append(Image(file=img_url))
        for file in files:
            if isinstance(file, _KookVoiceRecord):
                message.append(file)
                continue
            file_type, file_name, file_url = file
            if file_type == KookModuleType.FILE:
                message.append(File(name=file_name, url=file_url))
            elif file_type == KookModuleType.VIDEO:
                message.append(Video(file=file_url))
            elif file_type == KookModuleType.VOICE or (
                quoted and file_type == KookModuleType.AUDIO
            ):
                message.append(Record(file=file_url, url=file_url))
            elif file_type == KookModuleType.AUDIO:
                path_wav = await MediaResolver(
                    file_url,
                    media_type="audio",
                    default_suffix=".wav",
                ).to_path(target_format="wav")
                message.append(Record(file=path_wav, url=path_wav))
            else:
                logger.warning(f"[KOOK] 跳过未知文件类型: {file_type.name}")

        return message, text

    def _handle_section_text(self, module: SectionModule) -> str:
        """专门处理 Section 里的文本提取"""
        if isinstance(module.text, (KmarkdownElement, PlainTextElement)):
            return module.text.content or ""
        return ""

    def _handle_image_group(
        self, module: ContainerModule | ImageGroupModule
    ) -> list[str]:
        """专门处理图片组/容器里的合法 URL 提取"""
        valid_urls = []
        for el in module.elements:
            image_src = el.src
            if not el.src.startswith(("http://", "https://")):
                logger.warning(f"[KOOK] 屏蔽非http图片url: {image_src}")
                continue
            valid_urls.append(el.src)
        return valid_urls

    def _convert_button_interaction(
        self,
        data: KookMessageEventData,
    ) -> AstrBotMessage | None:
        """Convert a KOOK button system event into a portable interaction.

        Args:
            data: Parsed KOOK system event with a ``message_btn_click`` body.

        Returns:
            A normalized AstrBot message, or ``None`` for malformed or foreign
            callback payloads.
        """
        body = data.extra.body
        if not isinstance(body, dict):
            logger.debug("[KOOK] Ignored a button click without an event body.")
            return None

        callback_payload = body.get("value")
        if not isinstance(callback_payload, str):
            logger.debug("[KOOK] Ignored a button click without a callback value.")
            return None
        try:
            action_id, callback_data = decode_button_callback(
                callback_payload, allow_expired=True
            )
        except ValueError:
            logger.debug("[KOOK] Ignored a button click not created by AstrBot.")
            return None

        user_id = str(body.get("user_id") or "").strip()
        if not user_id:
            logger.debug("[KOOK] Ignored a button click without a user id.")
            return None

        target_id = str(body.get("target_id") or data.target_id or "unknown")
        user_info = body.get("user_info")
        if not isinstance(user_info, dict):
            user_info = {}
        nickname = str(
            user_info.get("nickname") or user_info.get("username") or user_id
        )

        abm = AstrBotMessage()
        abm.raw_message = data.to_dict()
        abm.self_id = str(self.client.bot_id)
        abm.sender = MessageMember(user_id=user_id, nickname=nickname)
        abm.message_id = data.msg_id or "unknown"
        abm.timestamp = (
            data.msg_timestamp // 1000
            if data.msg_timestamp > 10_000_000_000
            else data.msg_timestamp
        )
        if data.channel_type == KookChannelType.GROUP:
            abm.type = MessageType.GROUP_MESSAGE
            abm.group_id = target_id
            abm.session_id = target_id
        elif data.channel_type == KookChannelType.PERSON:
            abm.type = MessageType.FRIEND_MESSAGE
            abm.session_id = user_id
        else:
            abm.type = MessageType.OTHER_MESSAGE
            abm.group_id = target_id
            abm.session_id = target_id

        abm.message_str = action_id
        abm.message = [
            ButtonInteraction(
                action_id=action_id,
                data=callback_data,
                interaction_id=abm.message_id,
                source_message_id=str(body.get("msg_id") or "") or None,
                callback_data=callback_payload,
            )
        ]
        return abm

    async def convert_message(
        self,
        data: KookMessageEventData,
    ) -> AstrBotMessage | None:
        if data.type == KookMessageType.SYSTEM:
            if data.extra.type == "message_btn_click":
                return await asyncio.to_thread(self._convert_button_interaction, data)
            return None

        abm = AstrBotMessage()
        abm.raw_message = data.to_dict()
        abm.self_id = self.client.bot_id

        channel_type = data.channel_type
        author_id = data.author_id
        # channel_type定义: https://developer.kookapp.cn/doc/event/event-introduction
        match channel_type:
            case KookChannelType.GROUP:
                session_id = data.target_id or "unknown"
                abm.type = MessageType.GROUP_MESSAGE
                abm.group = Group(
                    group_id=session_id,
                    group_name=data.extra.channel_name or None,
                )
                abm.session_id = session_id
            case KookChannelType.PERSON:
                abm.type = MessageType.FRIEND_MESSAGE
                abm.group_id = ""
                abm.session_id = data.author_id or "unknown"
            case KookChannelType.BROADCAST:
                session_id = data.target_id or "unknown"
                abm.type = MessageType.OTHER_MESSAGE
                abm.group_id = session_id
                abm.session_id = session_id
            case _:
                raise ValueError(f"不支持的频道类型: {channel_type}")

        abm.sender = MessageMember(
            user_id=author_id,
            nickname=data.extra.author.username if data.extra.author else "unknown",
        )

        abm.message_id = data.msg_id or "unknown"

        if data.type == KookMessageType.KMARKDOWN:
            abm.message, abm.message_str = await self._parse_kmarkdown_message(data)
        elif data.type == KookMessageType.CARD:
            try:
                abm.message, abm.message_str = await self._parse_card_message(data)
            except Exception as exp:
                logger.error(f"[KOOK] 卡片消息解析失败: {exp}")
                logger.error(f"[KOOK] 原始消息内容: {data.to_json()}")
                abm.message_str = "[卡片消息解析失败]"
                abm.message = [Plain(text="[卡片消息解析失败]")]
        elif data.type in (
            KookMessageType.IMAGE,
            KookMessageType.FILE,
            KookMessageType.AUDIO,
            KookMessageType.VIDEO,
        ):
            content = str(data.content)
            abm.message_str = f"[{data.type.name.lower()}]"
            if data.type == KookMessageType.IMAGE:
                abm.message = [Image(file=content)]
            elif data.type == KookMessageType.FILE:
                attachments = getattr(data.extra, "attachments", None)
                file_name = (
                    attachments.get("name") if isinstance(attachments, dict) else None
                )
                abm.message = [File(name=file_name or "file", url=content)]
            elif data.type == KookMessageType.AUDIO:
                abm.message = [Record(file=content, url=content)]
            else:
                abm.message = [Video(file=content)]
        else:
            logger.warning(f'[KOOK] 不支持的kook消息类型: "{data.type.name}"')
            abm.message_str = "[不支持的消息类型]"
            abm.message = [Plain(text="[不支持的消息类型]")]

        quote = data.extra.quote
        if quote is not None:
            quoted_chain: list[BaseMessageComponent] = []
            quoted_text = quote.content
            match quote.type:
                case KookMessageType.TEXT | KookMessageType.KMARKDOWN:
                    quoted_chain.append(Plain(text=quote.content))
                case KookMessageType.CARD:
                    try:
                        quoted_chain, summary = await self._parse_card_message(
                            data.model_copy(
                                update={"msg_id": quote.id, "content": quote.content}
                            ),
                            quoted=True,
                        )
                        quoted_text = summary or quote.content
                    except (json.JSONDecodeError, ValidationError) as exc:
                        logger.debug(
                            "Could not parse quoted KOOK card %s: %s", quote.id, exc
                        )
                case KookMessageType.IMAGE:
                    quoted_chain.append(Image(file=quote.content))
                case KookMessageType.AUDIO:
                    quoted_chain.append(Record(file=quote.content, url=quote.content))
                case KookMessageType.VIDEO:
                    quoted_chain.append(Video(file=quote.content))
                case KookMessageType.FILE:
                    quoted_chain.append(File(name="file", url=quote.content))
            abm.message.insert(
                0,
                Reply(
                    id=quote.id,
                    sender_id=quote.author.id,
                    sender_nickname=quote.author.nickname,
                    time=quote.create_at // 1000,
                    message_str=quoted_text,
                    chain=quoted_chain,
                ),
            )
        return abm

    def create_event(self, message: AstrBotMessage) -> KookEvent:
        """Creates a KOOK message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created KOOK message event.
        """
        return KookEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            client=self.client,
        )

    async def handle_msg(self, message: AstrBotMessage):
        self.commit_event(self.create_event(message))
