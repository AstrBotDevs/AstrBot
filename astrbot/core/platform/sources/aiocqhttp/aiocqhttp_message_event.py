import asyncio
import pathlib
import re
import time
import urllib.parse
from collections import deque
from collections.abc import AsyncGenerator
from weakref import WeakKeyDictionary

from aiocqhttp import CQHttp, Event

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import (
    ActionRow,
    At,
    BaseMessageComponent,
    Button,
    File,
    Image,
    Node,
    Nodes,
    Plain,
    Record,
    Video,
)
from astrbot.api.platform import Group, MessageMember


class AiocqhttpMessageEvent(AstrMessageEvent):
    _SENT_PRIVATE_FILE_TTL = 1800.0
    _CONSUMED_ECHO_TTL = 300.0
    _sent_private_files_by_bot: WeakKeyDictionary[
        CQHttp, list[tuple[float, str, str, str, int | None]]
    ] = WeakKeyDictionary()
    _consumed_echo_ids_by_bot: WeakKeyDictionary[CQHttp, deque[tuple[float, str]]] = (
        WeakKeyDictionary()
    )

    @classmethod
    def _record_sent_private_file(
        cls,
        bot: CQHttp,
        self_id: str,
        user_id: str,
        seg: File,
        fallback_name: str = "",
    ) -> tuple[float, str, str, str, int | None] | None:
        file_path = seg.file or ""
        file_name = seg.name or fallback_name
        if not file_name and file_path:
            file_name = pathlib.Path(file_path).name
        if not file_name and seg.url:
            file_name = pathlib.Path(urllib.parse.urlparse(seg.url).path).name
        if not user_id or not file_name:
            return None
        file_size: int | None = None
        if file_path:
            try:
                path_obj = pathlib.Path(file_path)
                if path_obj.is_file():
                    file_size = path_obj.stat().st_size
            except OSError:
                file_size = None
        now = time.monotonic()
        records = cls._sent_private_files_by_bot.setdefault(bot, [])
        records[:] = [r for r in records if now - r[0] <= cls._SENT_PRIVATE_FILE_TTL]
        entry = (now, self_id, user_id, file_name, file_size)
        records.append(entry)
        return entry

    @classmethod
    def consume_sent_private_file(
        cls,
        bot: CQHttp,
        self_id: str,
        user_id: str,
        file_name: str,
        file_size: int | None,
        echo_id: str = "",
    ) -> bool:
        now = time.monotonic()
        consumed = cls._consumed_echo_ids_by_bot.get(bot)
        if consumed:
            while consumed and now - consumed[0][0] > cls._CONSUMED_ECHO_TTL:
                consumed.popleft()
            if echo_id and any(cid == echo_id for _, cid in consumed):
                return True
        if not user_id or not file_name:
            return False
        records = cls._sent_private_files_by_bot.get(bot)
        if not records:
            return False
        records[:] = [r for r in records if now - r[0] <= cls._SENT_PRIVATE_FILE_TTL]
        for idx, (_, rec_self_id, rec_user_id, rec_name, rec_size) in enumerate(
            records
        ):
            if (
                (not rec_self_id or rec_self_id == self_id)
                and rec_user_id == user_id
                and rec_name == file_name
                and (rec_size is None or file_size is None or rec_size == file_size)
            ):
                records.pop(idx)
                if echo_id:
                    cls._consumed_echo_ids_by_bot.setdefault(
                        bot, deque(maxlen=256)
                    ).append((now, echo_id))
                return True
        return False

    def __init__(
        self,
        message_str,
        message_obj,
        platform_meta,
        session_id,
        bot: CQHttp,
    ) -> None:
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.bot = bot

    @staticmethod
    async def _from_segment_to_dict(segment: BaseMessageComponent) -> dict:
        """修复部分字段"""
        if isinstance(segment, Image | Record):
            # For Image and Record segments, we convert them to base64
            bs64 = await segment.convert_to_base64()
            return {
                "type": segment.type.lower(),
                "data": {
                    "file": f"base64://{bs64}",
                },
            }
        if isinstance(segment, File):
            # For File segments, we need to handle the file differently
            d = await segment.to_dict()
            file_val = d.get("data", {}).get("file", "")
            if file_val:
                import pathlib

                try:
                    # 使用 pathlib 处理路径，能更好地处理 Windows/Linux 差异
                    path_obj = pathlib.Path(file_val)
                    # 如果是绝对路径且不包含协议头 (://)，则转换为标准的 file: URI
                    if path_obj.is_absolute() and "://" not in file_val:
                        d["data"]["file"] = path_obj.as_uri()
                except Exception:
                    # 如果不是合法路径（例如已经是特定的特殊字符串），则跳过转换
                    pass
            return d
        if isinstance(segment, Video):
            d = await segment.to_dict()
            return d
        # For other segments, we simply convert them to a dict by calling toDict
        return segment.toDict()

    @staticmethod
    async def _parse_onebot_json(message_chain: MessageChain):
        """解析成 OneBot json 格式"""
        ret = []
        for segment in message_chain.chain:
            if isinstance(segment, At):
                # At 组件后插入一个空格，避免与后续文本粘连
                d = await AiocqhttpMessageEvent._from_segment_to_dict(segment)
                ret.append(d)
                ret.append({"type": "text", "data": {"text": " "}})
            elif isinstance(segment, Plain):
                if not segment.text.strip():
                    continue
                d = await AiocqhttpMessageEvent._from_segment_to_dict(segment)
                ret.append(d)
            elif isinstance(segment, ActionRow | Button):
                # OneBot v11 has no portable button segment. Keep URL actions usable
                # as plain links and make callback degradation explicit.
                lines = []
                if isinstance(segment, ActionRow):
                    buttons = segment.buttons
                    if segment.fallback_text and segment.fallback_text.strip():
                        lines.append(segment.fallback_text.strip())
                else:
                    buttons = [segment]

                for button in buttons:
                    if isinstance(button.action, Button.UrlAction):
                        lines.append(f"{button.label}: {button.action.url}")
                    elif isinstance(button.action, Button.CallbackAction):
                        lines.append(f"[Button unavailable] {button.label}")

                if lines:
                    ret.append(
                        {
                            "type": "text",
                            "data": {"text": "\n".join(lines)},
                        }
                    )
            else:
                d = await AiocqhttpMessageEvent._from_segment_to_dict(segment)
                ret.append(d)
        return ret

    @classmethod
    async def _dispatch_send(
        cls,
        bot: CQHttp,
        event: Event | None,
        is_group: bool,
        session_id: str | None,
        messages: list[dict],
    ) -> None:
        # session_id 必须是纯数字字符串
        session_id_int = (
            int(session_id) if session_id and session_id.isdigit() else None
        )
        routing_params = {}
        if isinstance(event, Event) and event.get("self_id"):
            routing_params["self_id"] = event["self_id"]

        if is_group and isinstance(session_id_int, int):
            await bot.send_group_msg(
                group_id=session_id_int,
                message=messages,
                **routing_params,
            )
        elif not is_group and isinstance(session_id_int, int):
            await bot.send_private_msg(
                user_id=session_id_int,
                message=messages,
                **routing_params,
            )
        elif isinstance(event, Event):  # 最后兜底
            await bot.send(event=event, message=messages)
        else:
            raise ValueError(
                f"无法发送消息：缺少有效的数字 session_id({session_id}) 或 event({event})",
            )

    @classmethod
    async def send_message(
        cls,
        bot: CQHttp,
        message_chain: MessageChain,
        event: Event | None = None,
        is_group: bool = False,
        session_id: str | None = None,
    ) -> None:
        """发送消息至 QQ 协议端（aiocqhttp）。

        Args:
            bot (CQHttp): aiocqhttp 机器人实例
            message_chain (MessageChain): 要发送的消息链
            event (Event | None, optional): aiocqhttp 事件对象.
            is_group (bool, optional): 是否为群消息.
            session_id (str | None, optional): 会话 ID（群号或 QQ 号

        """
        # 转发消息、文件消息不能和普通消息混在一起发送
        send_one_by_one = any(
            isinstance(seg, Node | Nodes | File) for seg in message_chain.chain
        )
        if not send_one_by_one:
            ret = await cls._parse_onebot_json(message_chain)
            if not ret:
                return
            await cls._dispatch_send(bot, event, is_group, session_id, ret)
            return
        for seg in message_chain.chain:
            if isinstance(seg, Node | Nodes):
                # 合并转发消息
                if isinstance(seg, Node):
                    nodes = Nodes([seg])
                    seg = nodes

                payload = await seg.to_dict()

                if is_group:
                    payload["group_id"] = session_id
                    if isinstance(event, Event) and event.get("self_id"):
                        payload["self_id"] = event["self_id"]
                    await bot.call_action("send_group_forward_msg", **payload)
                else:
                    payload["user_id"] = session_id
                    if isinstance(event, Event) and event.get("self_id"):
                        payload["self_id"] = event["self_id"]
                    target_uid = str(
                        session_id
                        or (event.get("user_id") if isinstance(event, Event) else "")
                        or ""
                    )
                    bot_self_id = str(
                        event.get("self_id") if isinstance(event, Event) else ""
                    )
                    for node in seg.nodes:
                        for comp in node.content:
                            if isinstance(comp, File):
                                cls._record_sent_private_file(
                                    bot, bot_self_id, target_uid, comp
                                )
                    await bot.call_action("send_private_forward_msg", **payload)
            elif isinstance(seg, File):
                d = await cls._from_segment_to_dict(seg)
                if not is_group:
                    target_uid = str(
                        session_id
                        or (event.get("user_id") if isinstance(event, Event) else "")
                        or ""
                    )
                    bot_self_id = str(
                        event.get("self_id") if isinstance(event, Event) else ""
                    )
                    cls._record_sent_private_file(
                        bot,
                        bot_self_id,
                        target_uid,
                        seg,
                        fallback_name=str(d.get("data", {}).get("name") or ""),
                    )
                await cls._dispatch_send(bot, event, is_group, session_id, [d])
            else:
                messages = await cls._parse_onebot_json(MessageChain([seg]))
                if not messages:
                    continue
                await cls._dispatch_send(bot, event, is_group, session_id, messages)
                await asyncio.sleep(0.5)

    async def send(self, message: MessageChain) -> None:
        """发送消息"""
        event = getattr(self.message_obj, "raw_message", None)

        is_group = bool(self.get_group_id())
        session_id = self.get_group_id() if is_group else self.get_sender_id()

        await self.send_message(
            bot=self.bot,
            message_chain=message,
            event=event,  # 不强制要求一定是 Event
            is_group=is_group,
            session_id=session_id,
        )
        await super().send(message)

    async def send_streaming(
        self,
        generator: AsyncGenerator,
        use_fallback: bool = False,
    ):
        if not use_fallback:
            buffer = None
            async for chain in generator:
                if not buffer:
                    buffer = chain
                else:
                    buffer.chain.extend(chain.chain)
            if not buffer:
                return None
            buffer.squash_plain()
            await self.send(buffer)
            return await super().send_streaming(generator, use_fallback)

        text_parts: list[str] = []
        leading_punctuation: list[str] = []
        pattern = re.compile(r"[。？！~…]+")

        async for chain in generator:
            if isinstance(chain, MessageChain):
                for comp in chain.chain:
                    if isinstance(comp, Plain):
                        # Scan new text only; join unfinished fragments when sending.
                        text = comp.text
                        start = 0
                        for match in pattern.finditer(text):
                            if match.start() > start:
                                text_parts.append(text[start : match.start()])
                            if text_parts:
                                sentence = ("".join(text_parts) + match.group()).strip()
                                await self.send(MessageChain([Plain(sentence)]))
                                await asyncio.sleep(1.5)  # Rate limit.
                                text_parts.clear()
                                leading_punctuation.clear()
                            else:
                                # Preserve unmatched prefixes until a sentence completes.
                                leading_punctuation.append(match.group())
                            start = match.end()
                        if start < len(text):
                            text_parts.append(text[start:])
                    else:
                        await self.send(MessageChain(chain=[comp]))
                        await asyncio.sleep(1.5)  # 限速

        buffer = "".join(leading_punctuation + text_parts).strip()
        if buffer:
            await self.send(MessageChain([Plain(buffer)]))
        return await super().send_streaming(generator, use_fallback)

    async def get_group(self, group_id=None, **kwargs):
        """Get OneBot group details while preserving inbound data on failures.

        Args:
            group_id: Optional OneBot group identifier.
            **kwargs: Reserved compatibility arguments.

        Returns:
            Enriched group information, or a basic group when an API is unavailable.
        """
        resolved_group_id = group_id or self.get_group_id()
        if not resolved_group_id:
            return None
        resolved_group_id = str(resolved_group_id)
        api_group_id = (
            int(resolved_group_id) if resolved_group_id.isdigit() else resolved_group_id
        )

        current_group = self.message_obj.group
        group = (
            current_group
            if current_group and current_group.group_id == resolved_group_id
            else Group(group_id=resolved_group_id)
        )

        routing_params = {}
        if getattr(self.message_obj, "self_id", None):
            routing_params["self_id"] = self.message_obj.self_id

        try:
            info = await self.bot.call_action(
                "get_group_info",
                group_id=api_group_id,
                **routing_params,
            )
            if isinstance(info, dict):
                group.group_name = info.get("group_name") or group.group_name
                member_count = info.get("member_count")
                if member_count is not None:
                    try:
                        group.member_count = int(member_count)
                    except (TypeError, ValueError):
                        logger.warning(
                            "[aiocqhttp] Invalid member_count for group %s",
                            resolved_group_id,
                        )
        except Exception as exc:
            logger.warning(
                "[aiocqhttp] Failed to get group information for %s: %s",
                resolved_group_id,
                exc,
            )

        try:
            members = await self.bot.call_action(
                "get_group_member_list",
                group_id=api_group_id,
                **routing_params,
            )
        except Exception as exc:
            logger.warning(
                "[aiocqhttp] Failed to get members for group %s: %s",
                resolved_group_id,
                exc,
            )
            return group
        if not isinstance(members, list):
            return group

        owner_id = None
        admin_ids: list[str] = []
        for member in members:
            if not isinstance(member, dict) or member.get("user_id") is None:
                continue
            if member.get("role") == "owner":
                owner_id = str(member["user_id"])
            if member.get("role") == "admin":
                admin_ids.append(str(member["user_id"]))

        group.group_admins = admin_ids
        group.group_owner = owner_id
        group.members = [
            MessageMember(
                user_id=str(member["user_id"]),
                nickname=member.get("nickname") or member.get("card"),
            )
            for member in members
            if isinstance(member, dict) and member.get("user_id") is not None
        ]
        if group.member_count is None:
            group.member_count = len(group.members)
        return group
