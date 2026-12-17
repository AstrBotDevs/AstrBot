import asyncio
import inspect
import itertools
import logging
import os
import time
import uuid
from collections.abc import Awaitable
from typing import Any, cast

from aiocqhttp import CQHttp, Event
from aiocqhttp.exceptions import ActionFailed
from quart import websocket

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import *
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.utils.quoted_message.chain_parser import (
    extract_xml_card_preview,
    parse_multimsg_xml_card,
)

from ...register import register_platform_adapter
from .aiocqhttp_message_event import *
from .aiocqhttp_message_event import AiocqhttpMessageEvent


class _SafeCQHttp(CQHttp):
    """CQHttp subclass that removes reverse-WS API clients only by connection identity.

    Upstream aiocqhttp deletes ``self._wsr_api_clients[self_id]`` unconditionally on
    disconnect. During a half-open reconnect where the new connection registers before
    the old handler exits, that evicts the active connection and leaves outbound API
    calls failing with ``ApiNotAvailable`` until restart or another reconnect.
    """

    def _remove_wsr_api_client(self) -> None:
        ws = websocket._get_current_object()
        self_id = websocket.headers["X-Self-ID"]
        if self._wsr_api_clients.get(self_id) is ws:
            del self._wsr_api_clients[self_id]


@register_platform_adapter(
    "aiocqhttp",
    "适用于 OneBot V11 标准的消息平台适配器，支持反向 WebSockets。",
    support_streaming_message=False,
)
class AiocqhttpAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)

        self.settings = platform_settings
        self.host = platform_config["ws_reverse_host"]
        self.port = platform_config["ws_reverse_port"]

        self.metadata = PlatformMetadata(
            name="aiocqhttp",
            description="适用于 OneBot 标准的消息平台适配器，支持反向 WebSockets。",
            id=cast(str, self.config.get("id")),
            support_streaming_message=False,
        )

        self.bot = _SafeCQHttp(
            use_ws_reverse=True,
            import_name="aiocqhttp",
            api_timeout_sec=180,
            access_token=platform_config.get(
                "ws_reverse_token",
            ),  # 以防旧版本配置不存在
        )

        @self.bot.on_request()
        async def request(event: Event) -> None:
            try:
                abm = await self.convert_message(event)
                if not abm:
                    return
                await self.handle_msg(abm)
            except Exception as e:
                logger.exception(f"Handle request message failed: {e}")
                return

        @self.bot.on_notice()
        async def notice(event: Event) -> None:
            try:
                abm = await self.convert_message(event)
                if abm:
                    await self.handle_msg(abm)
            except Exception as e:
                logger.exception(f"Handle notice message failed: {e}")
                return

        @self.bot.on_message("group")
        async def group(event: Event) -> None:
            try:
                abm = await self.convert_message(event)
                if abm:
                    await self.handle_msg(abm)
            except Exception as e:
                logger.exception(f"Handle group message failed: {e}")
                return

        @self.bot.on_message("private")
        async def private(event: Event) -> None:
            try:
                abm = await self.convert_message(event)
                if abm:
                    await self.handle_msg(abm)
            except Exception as e:
                logger.exception(f"Handle private message failed: {e}")
                return

        @self.bot.on_websocket_connection
        def on_websocket_connection(_) -> None:
            logger.info("aiocqhttp(OneBot v11) 适配器已连接。")

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        is_group = session.message_type == MessageType.GROUP_MESSAGE
        if is_group:
            session_id = session.session_id.split("_")[-1]
        else:
            session_id = session.session_id
        await AiocqhttpMessageEvent.send_message(
            bot=self.bot,
            message_chain=message_chain,
            event=None,  # 这里不需要 event，因为是通过 session 发送的
            is_group=is_group,
            session_id=session_id,
        )
        await super().send_by_session(session, message_chain)

    async def convert_message(self, event: Event) -> AstrBotMessage | None:
        logger.debug(f"[aiocqhttp] RawMessage {event}")

        if event["post_type"] == "message":
            abm = await self._convert_handle_message_event(event)
            if abm.sender.user_id == "2854196310":
                # 屏蔽 QQ 管家的消息
                return None
        elif event["post_type"] == "notice":
            abm = await self._convert_handle_notice_event(event)
        elif event["post_type"] == "request":
            abm = await self._convert_handle_request_event(event)

        return abm

    async def _convert_handle_request_event(self, event: Event) -> AstrBotMessage:
        """OneBot V11 请求类事件"""
        abm = AstrBotMessage()
        abm.self_id = str(event.self_id)
        abm.sender = MessageMember(
            user_id=str(event.user_id), nickname=str(event.user_id)
        )
        abm.type = MessageType.OTHER_MESSAGE
        if event.get("group_id"):
            abm.type = MessageType.GROUP_MESSAGE
            abm.group_id = str(event.group_id)
        else:
            abm.type = MessageType.FRIEND_MESSAGE
        abm.session_id = (
            str(event.group_id)
            if abm.type == MessageType.GROUP_MESSAGE
            else abm.sender.user_id
        )
        abm.message_str = ""
        abm.message = []
        abm.timestamp = int(time.time())
        abm.message_id = uuid.uuid4().hex
        abm.raw_message = event
        return abm

    async def _convert_handle_notice_event(self, event: Event) -> AstrBotMessage:
        """OneBot V11 通知类事件"""
        abm = AstrBotMessage()
        abm.self_id = str(event.self_id)
        abm.sender = MessageMember(
            user_id=str(event.user_id), nickname=str(event.user_id)
        )
        abm.type = MessageType.OTHER_MESSAGE
        if event.get("group_id"):
            abm.group_id = str(event.group_id)
            abm.type = MessageType.GROUP_MESSAGE
        else:
            abm.type = MessageType.FRIEND_MESSAGE
        abm.session_id = (
            str(event.group_id)
            if abm.type == MessageType.GROUP_MESSAGE
            else abm.sender.user_id
        )
        abm.message_str = ""
        abm.message = []
        abm.raw_message = event
        abm.timestamp = int(time.time())
        abm.message_id = uuid.uuid4().hex

        if "sub_type" in event:
            if event["sub_type"] == "poke" and "target_id" in event:
                abm.message.append(Poke(id=str(event["target_id"])))

        return abm

    async def _convert_handle_message_event(
        self,
        event: Event,
        get_reply=True,
    ) -> AstrBotMessage:
        """OneBot V11 消息类事件

        @param event: 事件对象
        @param get_reply: 是否获取回复消息。这个参数是为了防止多个回复嵌套。
        """
        assert event.sender is not None
        abm = AstrBotMessage()
        abm.self_id = str(event.self_id)
        abm.sender = MessageMember(
            str(event.sender["user_id"]),
            event.sender.get("card") or event.sender.get("nickname", "N/A"),
        )
        if event["message_type"] == "group":
            abm.type = MessageType.GROUP_MESSAGE
            abm.group_id = str(event.group_id)
            abm.group = Group(str(event.group_id))
            abm.group.group_name = event.get("group_name")
        elif event["message_type"] == "private":
            abm.type = MessageType.FRIEND_MESSAGE
        abm.session_id = (
            str(event.group_id)
            if abm.type == MessageType.GROUP_MESSAGE
            else abm.sender.user_id
        )

        abm.message_id = str(event.message_id)
        abm.message = []

        message_str = ""
        if not isinstance(event.message, list):
            err = f"aiocqhttp: 无法识别的消息类型: {event.message!s}，此条消息将被忽略。如果您在使用 go-cqhttp，请将其配置文件中的 message.post-format 更改为 array。"
            logger.critical(err)
            try:
                await self.bot.send(event, err)
            except BaseException as e:
                logger.error(f"回复消息失败: {e}")
            raise ValueError(err)

        # 按消息段类型类型适配
        routing_params = {"self_id": event.self_id} if event.self_id else {}
        for t, m_group in itertools.groupby(event.message, key=lambda x: x["type"]):
            a = None
            if t == "text":
                current_text = "".join(m["data"]["text"] for m in m_group).strip()
                if not current_text:
                    # 如果文本段为空，则跳过
                    continue
                message_str += current_text
                a = ComponentTypes[t](text=current_text)
                abm.message.append(a)

            elif t == "file":
                for m in m_group:
                    if m["data"].get("url") and m["data"].get("url").startswith("http"):
                        # Lagrange
                        logger.info("guessing lagrange")
                        # 检查多个可能的文件名字段
                        file_name = (
                            m["data"].get("file_name", "")
                            or m["data"].get("name", "")
                            or m["data"].get("file", "")
                            or "file"
                        )
                        abm.message.append(File(name=file_name, url=m["data"]["url"]))
                    else:
                        try:
                            # Napcat
                            ret = None
                            if abm.type == MessageType.GROUP_MESSAGE:
                                ret = await self.bot.call_action(
                                    action="get_group_file_url",
                                    file_id=m["data"]["file_id"],
                                    group_id=event.group_id,
                                    **routing_params,
                                )
                            elif abm.type == MessageType.FRIEND_MESSAGE:
                                ret = await self.bot.call_action(
                                    action="get_private_file_url",
                                    file_id=m["data"]["file_id"],
                                    **routing_params,
                                )
                            if ret and "url" in ret:
                                file_url = ret["url"]  # https
                                # 优先从 API 返回值获取文件名，其次从原始消息数据获取
                                file_name = (
                                    ret.get("file_name", "")
                                    or ret.get("name", "")
                                    or m["data"].get("file", "")
                                    or m["data"].get("file_name", "")
                                )
                                a = File(name=file_name, url=file_url)
                                abm.message.append(a)
                            else:
                                logger.error(f"获取文件失败: {ret}")

                        except ActionFailed as e:
                            logger.error(f"获取文件失败: {e}，此消息段将被忽略。")
                        except BaseException as e:
                            logger.error(f"获取文件失败: {e}，此消息段将被忽略。")

            elif t == "image":
                for m in m_group:
                    data = dict(m.get("data") or {})
                    raw_url = data.get("url")
                    raw_file = data.get("file")
                    has_usable_url = isinstance(
                        raw_url, str
                    ) and raw_url.strip().lower().startswith(
                        ("http://", "https://", "base64://", "data:image/", "file://")
                    )
                    has_local_file = False
                    if isinstance(raw_file, str) and raw_file.strip():
                        stripped_file = raw_file.strip()
                        if stripped_file.lower().startswith(
                            (
                                "http://",
                                "https://",
                                "base64://",
                                "data:image/",
                                "file://",
                            )
                        ):
                            has_local_file = True
                        else:
                            try:
                                has_local_file = os.path.isfile(stripped_file)
                            except OSError:
                                has_local_file = False

                    if (
                        not has_usable_url
                        and not has_local_file
                        and isinstance(raw_file, str)
                        and raw_file.strip()
                    ):
                        try:
                            img_ret = await self.bot.call_action(
                                action="get_image",
                                file=raw_file.strip(),
                                **routing_params,
                            )
                            if isinstance(img_ret, dict):
                                payload = (
                                    img_ret.get("data")
                                    if isinstance(img_ret.get("data"), dict)
                                    else img_ret
                                )
                                resolved_url = payload.get("url")
                                resolved_b64 = payload.get("base64")
                                resolved_file = payload.get("file")
                                if (
                                    isinstance(resolved_url, str)
                                    and resolved_url.strip()
                                ):
                                    data["url"] = resolved_url.strip()
                                elif (
                                    isinstance(resolved_b64, str)
                                    and resolved_b64.strip()
                                ):
                                    b64_val = resolved_b64.strip()
                                    if not b64_val.lower().startswith(
                                        ("base64://", "data:image/")
                                    ):
                                        b64_val = f"base64://{b64_val}"
                                    data["url"] = b64_val
                                    data["file"] = b64_val
                                elif (
                                    isinstance(resolved_file, str)
                                    and resolved_file.strip()
                                ):
                                    data["file"] = resolved_file.strip()
                        except Exception as exc:
                            logger.debug(
                                "OneBot get_image lookup failed (%s)",
                                type(exc).__name__,
                            )
                    try:
                        abm.message.append(ComponentTypes[t](**data))
                    except Exception as exc:
                        logger.warning(
                            "Unsupported OneBot segment (%s)", type(exc).__name__
                        )
                        abm.message.append(
                            Unknown(text="[Unsupported message segment]")
                        )

            elif t == "reply":
                for m in m_group:
                    if not get_reply:
                        a = ComponentTypes[t](**m["data"])
                        abm.message.append(a)
                    else:
                        try:
                            reply_event_data = await self.bot.call_action(
                                action="get_msg",
                                message_id=int(m["data"]["id"]),
                                **routing_params,
                            )
                            # 添加必要的 post_type 字段，防止 Event.from_payload 报错
                            reply_event_data["post_type"] = "message"
                            new_event = Event.from_payload(reply_event_data)
                            if not new_event:
                                logger.error(
                                    f"无法从回复消息数据构造 Event 对象: {reply_event_data}",
                                )
                                continue
                            abm_reply = await self._convert_handle_message_event(
                                new_event,
                                get_reply=False,
                            )

                            reply_seg = Reply(
                                id=abm_reply.message_id,
                                chain=abm_reply.message,
                                sender_id=abm_reply.sender.user_id,
                                sender_nickname=abm_reply.sender.nickname,
                                time=abm_reply.timestamp,
                                message_str=abm_reply.message_str,
                                text=abm_reply.message_str,  # for compatibility
                                qq=abm_reply.sender.user_id,  # for compatibility
                            )

                            abm.message.append(reply_seg)
                        except BaseException as e:
                            logger.error(f"获取引用消息失败: {e}。")
                            a = ComponentTypes[t](**m["data"])
                            abm.message.append(a)
            elif t == "at":
                first_at_self_processed = False
                # Accumulate @ mention text for efficient concatenation
                at_parts = []

                for m in m_group:
                    data = m.get("data")
                    qq_raw = data.get("qq") if isinstance(data, dict) else None
                    if qq_raw in (None, ""):
                        continue
                    qq = str(qq_raw)
                    if qq == "all":
                        abm.message.append(At(qq="all", name="全体成员"))
                        continue
                    try:
                        user_id = int(qq)
                    except ValueError:
                        continue

                    nickname = ""
                    at_info = None
                    try:
                        at_info = await self.bot.call_action(
                            action="get_group_member_info",
                            group_id=event.group_id,
                            user_id=user_id,
                            no_cache=False,
                            **routing_params,
                        )
                        if at_info:
                            nickname = at_info.get("card") or ""
                            if not nickname:
                                try:
                                    stranger_info = (
                                        await self.bot.call_action(
                                            action="get_stranger_info",
                                            user_id=user_id,
                                            no_cache=False,
                                            **routing_params,
                                        )
                                        or {}
                                    )
                                except Exception as e:
                                    logger.warning(
                                        f"Failed to fetch stranger info for @ mention ({qq}): {e}; falling back to group member nickname."
                                    )
                                    stranger_info = {}
                                nickname = (
                                    stranger_info.get("nick")
                                    or stranger_info.get("nickname")
                                    or at_info.get("nickname")
                                    or ""
                                )
                    except Exception as e:
                        logger.warning(
                            f"Failed to fetch member info for @ mention ({qq}): {e}; keeping @ segment without nickname."
                        )

                    abm.message.append(At(qq=qq, name=nickname))
                    if qq == abm.self_id and not first_at_self_processed:
                        first_at_self_processed = True
                    elif at_info:
                        at_parts.append(f" @{nickname}({qq}) ")

                message_str += "".join(at_parts)
            elif t == "mface":
                for m in m_group:
                    data = m.get("data") if isinstance(m.get("data"), dict) else {}
                    raw_url = data.get("url")
                    if isinstance(raw_url, str) and raw_url.strip():
                        url = raw_url.strip()
                        abm.message.append(Image(file=url, url=url))
                    else:
                        summary = data.get("summary")
                        if isinstance(summary, str) and summary.strip():
                            text = summary.strip()
                            abm.message.append(Plain(text=text))
                            message_str += text
            elif t == "inline_keyboard":
                logger.debug(
                    f"Ignoring unsupported aiocqhttp message segment type: {t}, "
                    f"count={sum(1 for _ in m_group)}"
                )
                continue
            elif t == "forward":
                for m in m_group:
                    data = m.get("data") if isinstance(m.get("data"), dict) else {}
                    try:
                        abm.message.append(Forward(**data))
                    except Exception as exc:
                        logger.warning(
                            "Unsupported OneBot forward segment (%s)",
                            type(exc).__name__,
                        )
                        abm.message.append(
                            Unknown(text="[Unsupported message segment]")
                        )
            elif t == "xml":
                for m in m_group:
                    data = m.get("data") if isinstance(m.get("data"), dict) else {}
                    raw_xml = data.get("data") or data.get("xml")
                    card = (
                        parse_multimsg_xml_card(raw_xml)
                        if isinstance(raw_xml, str)
                        else None
                    )
                    if card is not None:
                        forward_ids = card["forward_ids"]
                        preview_text = card.get("preview_text")
                        if forward_ids:
                            abm.message.append(
                                Forward(
                                    id=forward_ids[0],
                                    fallback_ids=forward_ids[1:] or None,
                                    preview_text=preview_text,
                                )
                            )
                        elif isinstance(preview_text, str) and preview_text.strip():
                            abm.message.append(Plain(text=preview_text))
                            message_str += preview_text
                        else:
                            abm.message.append(
                                Unknown(text="[Unsupported message segment]")
                            )
                    else:
                        xml_preview = (
                            extract_xml_card_preview(raw_xml)
                            if isinstance(raw_xml, str)
                            else None
                        )
                        if xml_preview:
                            abm.message.append(Plain(text=xml_preview))
                            message_str += xml_preview
                        else:
                            abm.message.append(
                                Unknown(text="[Unsupported message segment]")
                            )
            elif t == "markdown":
                for m in m_group:
                    text = m["data"].get("markdown") or m["data"].get("content", "")
                    abm.message.append(Plain(text=text))
                    message_str += text
            else:
                for m in m_group:
                    try:
                        if t not in ComponentTypes:
                            logger.warning(
                                f"不支持的消息段类型，已忽略: {t}, data={m['data']}"
                            )
                            continue
                        a = ComponentTypes[t](**m["data"])
                        abm.message.append(a)
                    except Exception as e:
                        logger.exception(
                            f"消息段解析失败: type={t}, data={m['data']}. {e}"
                        )
                        continue

        abm.timestamp = int(time.time())
        abm.message_str = message_str
        abm.raw_message = event

        return abm

    def run(self) -> Awaitable[Any]:
        if not self.host or not self.port:
            logger.warning(
                "aiocqhttp: 未配置 ws_reverse_host 或 ws_reverse_port，将使用默认值：http://0.0.0.0:6199",
            )
            self.host = "0.0.0.0"
            self.port = 6199

        coro = self.bot.run_task(
            host=self.host,
            port=int(self.port),
            shutdown_trigger=self.shutdown_trigger_placeholder,
        )

        for handler in logging.root.handlers[:]:
            logging.root.removeHandler(handler)
        logging.getLogger("aiocqhttp").setLevel(logging.ERROR)
        self.shutdown_event = asyncio.Event()
        return coro

    async def terminate(self) -> None:
        if hasattr(self, "shutdown_event"):
            self.shutdown_event.set()
        await self._close_reverse_ws_connections()

    async def _close_reverse_ws_connections(self) -> None:
        api_clients = getattr(self.bot, "_wsr_api_clients", None)
        event_clients = getattr(self.bot, "_wsr_event_clients", None)

        ws_clients: set[Any] = set()
        if isinstance(api_clients, dict):
            ws_clients.update(api_clients.values())
        if isinstance(event_clients, set):
            ws_clients.update(event_clients)

        close_tasks: list[Awaitable[Any]] = []
        for ws in ws_clients:
            close_func = getattr(ws, "close", None)
            if not callable(close_func):
                continue
            try:
                close_result = close_func(code=1000, reason="Adapter shutdown")
            except TypeError:
                close_result = close_func()
            except Exception:
                continue

            if inspect.isawaitable(close_result):
                close_tasks.append(close_result)

        if close_tasks:
            await asyncio.gather(*close_tasks, return_exceptions=True)

        if isinstance(api_clients, dict):
            api_clients.clear()
        if isinstance(event_clients, set):
            event_clients.clear()

    async def shutdown_trigger_placeholder(self) -> None:
        await self.shutdown_event.wait()
        logger.info("aiocqhttp 适配器已被关闭")

    def meta(self) -> PlatformMetadata:
        return self.metadata

    def create_event(self, message: AstrBotMessage) -> AiocqhttpMessageEvent:
        """Creates an aiocqhttp message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created aiocqhttp message event.
        """
        return AiocqhttpMessageEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            bot=self.bot,
        )

    async def handle_msg(self, message: AstrBotMessage) -> None:
        self.commit_event(self.create_event(message))

    def get_client(self) -> CQHttp:
        return self.bot
