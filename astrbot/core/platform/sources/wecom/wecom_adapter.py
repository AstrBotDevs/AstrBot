import asyncio
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, cast, override
from urllib.parse import unquote

import requests
from fastapi.responses import Response as FastAPIResponse
from wechatpy.enterprise import WeChatClient, parse_message
from wechatpy.enterprise.crypto import WeChatCrypto
from wechatpy.enterprise.messages import ImageMessage, TextMessage, VoiceMessage
from wechatpy.exceptions import InvalidSignatureException
from wechatpy.messages import BaseMessage

from astrbot.api.event import MessageChain
from astrbot.api.message_components import ButtonInteraction, File, Image, Plain, Record
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
    register_platform_adapter,
)
from astrbot.core import logger, sp
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.platform.button_interaction import decode_button_callback_async
from astrbot.core.platform.webhook_server import FastAPIWebhookServer
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.media_utils import (
    MEDIA_MIME_EXTENSIONS,
    MediaResolver,
    detect_image_mime_type_async,
)
from astrbot.core.utils.webhook_utils import log_webhook_info

from .wecom_event import WecomPlatformEvent
from .wecom_kf import WeChatKF
from .wecom_kf_message import WeChatKFMessage


def _stripped(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _extract_wecom_media_filename(disposition: str | None) -> str | None:
    if not disposition:
        return None

    for part in disposition.split(";"):
        token = part.strip()
        token_lower = token.lower()
        if token_lower.startswith("filename*="):
            value = token.split("=", 1)[1].strip().strip('"')
            if value.lower().startswith("utf-8''"):
                value = value[7:]
            filename = Path(unquote(value).replace("\\", "/")).name
            return filename or None
        if token_lower.startswith("filename="):
            value = token.split("=", 1)[1].strip().strip('"')
            filename = Path(value.replace("\\", "/")).name
            return filename or None

    return None


class WecomServer:
    def __init__(self, event_queue: asyncio.Queue, config: dict) -> None:
        self.server = FastAPIWebhookServer("wecom-webhook")
        self.port = int(cast(str, config.get("port")))
        self.callback_server_host = config.get("callback_server_host", "0.0.0.0")
        self.server.add_url_rule(
            "/callback/command",
            view_func=self.verify,
            methods=["GET"],
        )
        self.server.add_url_rule(
            "/callback/command",
            view_func=self.callback_command,
            methods=["POST"],
        )
        self.event_queue = event_queue

        self.crypto = WeChatCrypto(
            config["token"].strip(),
            config["encoding_aes_key"].strip(),
            config["corpid"].strip(),
        )

        self.callback: Callable[[BaseMessage], Awaitable[None]] | None = None
        self.shutdown_event = asyncio.Event()

    async def verify(self, request):
        """内部服务器的 GET 验证入口"""
        return await self.handle_verify(request)

    async def handle_verify(self, request) -> FastAPIResponse:
        """处理验证请求，可被统一 webhook 入口复用

        Args:
            request: FastAPI webhook request 对象

        Returns:
            验证响应
        """
        logger.info(f"验证请求有效性: {request.args}")
        args = request.args
        try:
            echo_str = self.crypto.check_signature(
                args.get("msg_signature"),
                args.get("timestamp"),
                args.get("nonce"),
                args.get("echostr"),
            )
            logger.info("验证请求有效性成功。")
            return FastAPIResponse(content=echo_str, media_type="text/plain")
        except InvalidSignatureException:
            logger.error("验证请求有效性失败，签名异常，请检查配置。")
            raise

    async def callback_command(self, request):
        """内部服务器的 POST 回调入口"""
        return await self.handle_callback(request)

    async def handle_callback(self, request) -> str:
        """处理回调请求，可被统一 webhook 入口复用

        Args:
            request: FastAPI webhook request 对象

        Returns:
            响应内容
        """
        data = await request.get_data()
        msg_signature = request.args.get("msg_signature")
        timestamp = request.args.get("timestamp")
        nonce = request.args.get("nonce")
        try:
            xml = self.crypto.decrypt_message(data, msg_signature, timestamp, nonce)
        except InvalidSignatureException:
            logger.error("解密失败，签名异常，请检查配置。")
            raise
        if self.callback:
            await self.callback(cast(BaseMessage, parse_message(xml)))
        return "success"

    async def start_polling(self) -> None:
        logger.info(
            f"将在 {self.callback_server_host}:{self.port} 端口启动 企业微信 适配器。",
        )
        await self.server.run_task(
            host=self.callback_server_host,
            port=self.port,
            shutdown_trigger=self.shutdown_trigger,
        )

    async def shutdown_trigger(self) -> None:
        await self.shutdown_event.wait()


@dataclass
class _KFState:
    cutoff: int | None
    cursor: str | None = None
    dirty: bool = False
    pending_token: str = ""
    task: asyncio.Task[None] | None = None
    msgids: OrderedDict[str, None] = field(default_factory=OrderedDict)


@register_platform_adapter("wecom", "wecom 适配器", support_streaming_message=False)
class WecomPlatformAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.settingss = platform_settings
        self.api_base_url = platform_config.get(
            "api_base_url",
            "https://qyapi.weixin.qq.com/cgi-bin/",
        )
        self.unified_webhook_mode = platform_config.get("unified_webhook_mode", False)

        if not self.api_base_url:
            self.api_base_url = "https://qyapi.weixin.qq.com/cgi-bin/"

        self.api_base_url = self.api_base_url.removesuffix("/")
        if not self.api_base_url.endswith("/cgi-bin"):
            self.api_base_url += "/cgi-bin"

        if not self.api_base_url.endswith("/"):
            self.api_base_url += "/"

        self.server = WecomServer(self._event_queue, self.config)
        self.server.callback = self._on_message
        self.agent_id: str | None = None
        self._kf_states: dict[str, _KFState] = {}
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._wechat_kf_seen_text_messages: dict[tuple[str, str, str], float] = {}

        self.client = WeChatClient(
            self.config["corpid"].strip(),
            self.config["secret"].strip(),
            timeout=(5, 15),
        )
        # wechatpy's _fetch_access_token bypasses the client timeout.
        http = self.client._http
        http.request = partial(http.request, timeout=self.client.timeout)

        # 微信客服
        self.kf_name = self.config.get("kf_name", None)
        if self.kf_name:
            # inject
            self.wechat_kf_api = WeChatKF(client=self.client)
            self.wechat_kf_message_api = WeChatKFMessage(self.client)
            self.client.__setattr__("kf", self.wechat_kf_api)
            self.client.__setattr__("kf_message", self.wechat_kf_message_api)

        self.client.__setattr__("API_BASE_URL", self.api_base_url)

    async def _on_message(self, msg: BaseMessage) -> None:
        data = getattr(msg, "_data", None)
        if not isinstance(data, dict):
            return
        if msg.type != "unknown" or data.get("Event") != "kf_msg_or_event":
            await self.convert_message(msg)
            return
        if not self.kf_name or self.server.shutdown_event.is_set():
            return
        kfid = _stripped(data.get("OpenKfId"))
        token = _stripped(data.get("Token"))
        if not kfid or not token:
            return

        state = self._kf_states.get(kfid)
        if state is None:
            now = int(time.time())
            try:
                created = int(str(data.get("CreateTime")))
            except ValueError:
                created = now
            if not 0 < created <= now + 300:
                created = now
            state = self._kf_states[kfid] = _KFState(cutoff=created - 60)
        state.pending_token = token
        if state.task is None:
            state.task = asyncio.create_task(self._kf_worker(kfid, state))

    def _run_api(self, func: Callable, *args: Any) -> asyncio.Future:
        return asyncio.get_running_loop().run_in_executor(
            getattr(self, "_executor", None), func, *args
        )

    async def _kf_worker(self, kfid: str, state: _KFState) -> None:
        try:
            while state.pending_token:
                token, state.pending_token = state.pending_token, ""
                cursors: set[str] = set()
                for delay in (0, 1, 2, 4):
                    if delay and not state.pending_token:
                        await asyncio.sleep(delay)
                    if state.pending_token:
                        break
                    try:
                        await self._sync_pages(kfid, token, state, cursors)
                        break
                    except Exception as exc:
                        logger.warning("WeChat KF sync failed for %s: %s", kfid, exc)
        finally:
            # No await between checking for a new token and releasing the worker.
            state.task = None

    async def _sync_pages(
        self, kfid: str, token: str, state: _KFState, cursors: set[str]
    ) -> None:
        key = ("wecom_kf", f"{self.meta().id}:{self.client.corp_id}", f"cursor:{kfid}")
        if state.cursor is None:
            saved = await sp.get_async(*key)
            if isinstance(saved, dict) and isinstance(saved.get("cursor"), str):
                state.cursor = saved["cursor"]
                cutoff = saved.get("cutoff")
                state.cutoff = cutoff if type(cutoff) is int else None
            else:
                state.cursor, state.dirty = "", True

        more = True
        while True:
            # A failed put is visible through get_async. Retry it before fetching.
            if state.dirty:
                await sp.put_async(
                    *key, {"cursor": state.cursor, "cutoff": state.cutoff}
                )
                state.dirty = False
            if not more:
                return

            if state.cursor:
                cursors.add(state.cursor)
            page = await self._run_api(
                self.wechat_kf_api.sync_msg, token, kfid, state.cursor
            )
            match page:
                case {"has_more": int(more), "msg_list": list(items)} if more in (0, 1):
                    cursor = page.get("next_cursor", "")
                case _:
                    logger.warning("Invalid WeChat KF page for %s", kfid)
                    return
            if (
                not isinstance(cursor, str)
                or (more and not cursor)
                or ((more or cursor != state.cursor) and cursor in cursors)
            ):
                logger.warning("Invalid WeChat KF cursor for %s", kfid)
                return

            error = None
            for item in items:
                if not isinstance(item, dict) or item.get("origin") != 3:
                    continue
                account = item.get("open_kfid") or item.get("OpenKfId")
                user = _stripped(item.get("external_userid"))
                if not user or _stripped(account) not in ("", kfid):
                    continue
                sent = item.get("send_time")
                if state.cutoff is not None and (
                    type(sent) is not int or sent < state.cutoff
                ):
                    continue
                msgid = _stripped(item.get("msgid"))
                if msgid in state.msgids:
                    continue
                try:
                    message = await self.convert_wechat_kf_message(
                        {**item, "open_kfid": kfid}
                    )
                except Exception as exc:
                    error = exc
                    continue
                if message is not None and msgid:
                    state.msgids[msgid] = None
                    if len(state.msgids) > 2048:
                        state.msgids.popitem(last=False)

            if error is not None:
                raise error
            if not cursor:
                return
            next_cutoff = None if not more else state.cutoff
            if (cursor, next_cutoff) != (state.cursor, state.cutoff):
                state.cursor, state.cutoff, state.dirty = cursor, next_cutoff, True

    def _download_media(self, media_id: str) -> requests.Response:
        resp = requests.get(
            self.client.media.get_url(media_id), timeout=self.client.timeout
        )
        resp.raise_for_status()
        if resp.headers.get("Content-Type", "").lower().startswith("application/json"):
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("errcode", 0) != 0:
                raise RuntimeError(f"WeChat KF media error: {payload['errcode']}")
        return resp

    @override
    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        # 企业微信客服不支持主动发送
        if hasattr(self.client, "kf_message"):
            await super().send_by_session(session, message_chain)
            raise Exception("企业微信客服模式不支持 send_by_session 主动发送。")
        if not self.agent_id:
            await super().send_by_session(session, message_chain)
            raise Exception(
                f"send_by_session 失败：无法为会话 {session.session_id} 推断 agent_id。",
            )

        message_obj = AstrBotMessage()
        message_obj.self_id = self.agent_id
        message_obj.session_id = session.session_id
        message_obj.type = session.message_type
        message_obj.sender = MessageMember(session.session_id, session.session_id)
        message_obj.message = []
        message_obj.message_str = ""
        message_obj.message_id = uuid.uuid4().hex
        message_obj.raw_message = {"_proactive_send": True}

        event = self.create_event(message_obj)
        await event.send(message_chain)
        await super().send_by_session(session, message_chain)

    @override
    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            "wecom",
            "wecom 适配器",
            id=self.config.get("id", "wecom"),
            support_streaming_message=False,
            support_proactive_message=True,
        )

    @override
    async def run(self) -> None:
        if self.kf_name:
            try:
                accounts = await self._run_api(self.wechat_kf_api.get_account_list)
                acc_list = accounts.get("account_list", [])
                logger.debug(f"获取到微信客服列表: {acc_list!s}")
                for acc in acc_list:
                    name = acc.get("name", None)
                    if name != self.kf_name:
                        continue
                    open_kfid = acc.get("open_kfid", None)
                    if not open_kfid:
                        logger.error("获取微信客服失败，open_kfid 为空。")
                    logger.debug(f"Found open_kfid: {open_kfid!s}")
                    contact = await self._run_api(
                        self.wechat_kf_api.add_contact_way,
                        open_kfid,
                        "astrbot_placeholder",
                    )
                    kf_url = contact.get("url", "")
                    logger.info(
                        f"请打开以下链接，在微信扫码以获取客服微信: https://api.cl2wm.cn/api/qrcode/code?text={kf_url}",
                    )
            except Exception as e:
                logger.error(e)

        # 如果启用统一 webhook 模式，则不启动独立服务器
        webhook_uuid = self.config.get("webhook_uuid")
        if self.unified_webhook_mode and webhook_uuid:
            log_webhook_info(f"{self.meta().id}(企业微信)", webhook_uuid)
            # 保持运行状态，等待 shutdown
            await self.server.shutdown_event.wait()
        else:
            await self.server.start_polling()

    async def webhook_callback(self, request: Any) -> Any:
        """统一 Webhook 回调入口"""
        # 根据请求方法分发到不同的处理函数
        if request.method == "GET":
            return await self.server.handle_verify(request)
        else:
            return await self.server.handle_callback(request)

    async def convert_message(self, msg: BaseMessage) -> AstrBotMessage | None:
        abm = AstrBotMessage()
        if isinstance(msg, TextMessage):
            abm.message_str = msg.content
            abm.self_id = str(msg.agent)
            abm.message = [Plain(msg.content)]
            abm.type = MessageType.FRIEND_MESSAGE
            abm.sender = MessageMember(
                cast(str, msg.source),
                cast(str, msg.source),
            )
            abm.message_id = str(msg.id)
            abm.timestamp = int(cast(int | str, msg.time))
            abm.session_id = abm.sender.user_id
            abm.raw_message = msg
        elif msg.type == "unknown" and msg._data.get("Event") == "template_card_event":
            callback_payload = msg._data.get("EventKey")
            if not isinstance(callback_payload, str):
                logger.debug("Ignored a WeCom template card callback without EventKey.")
                return None
            try:
                action_id, data = await decode_button_callback_async(
                    callback_payload, allow_expired=True
                )
            except ValueError:
                logger.debug("Ignored a template card callback not created by AstrBot.")
                return None

            sender_id = str(msg._data.get("FromUserName", ""))
            if not sender_id:
                logger.debug("Ignored a WeCom template card callback without a sender.")
                return None
            response_code = str(msg._data.get("ResponseCode") or "")
            task_id = str(msg._data.get("TaskId") or "")
            interaction_id = response_code or task_id or uuid.uuid4().hex
            abm.message_str = action_id
            abm.self_id = str(msg._data.get("AgentID", ""))
            abm.message = [
                ButtonInteraction(
                    action_id=action_id,
                    data=data,
                    interaction_id=interaction_id,
                    source_message_id=task_id or None,
                    callback_data=callback_payload,
                )
            ]
            abm.type = MessageType.FRIEND_MESSAGE
            abm.sender = MessageMember(sender_id, sender_id)
            abm.message_id = interaction_id
            create_time = msg._data.get("CreateTime")
            if create_time:
                abm.timestamp = int(cast(int | str, create_time))
            abm.session_id = sender_id
            abm.raw_message = msg
        elif isinstance(msg, ImageMessage):
            abm.message_str = "[图片]"
            abm.self_id = str(msg.agent)
            abm.message = [Image(file=msg.image, url=msg.image)]
            abm.type = MessageType.FRIEND_MESSAGE
            abm.sender = MessageMember(
                cast(str, msg.source),
                cast(str, msg.source),
            )
            abm.message_id = str(msg.id)
            abm.timestamp = int(cast(int | str, msg.time))
            abm.session_id = abm.sender.user_id
            abm.raw_message = msg
        elif isinstance(msg, VoiceMessage):
            resp = await self._run_api(self._download_media, msg.media_id)
            temp_dir = get_astrbot_temp_path()
            path = os.path.join(temp_dir, f"wecom_{msg.media_id}.amr")
            await asyncio.to_thread(Path(path).write_bytes, resp.content)

            try:
                path_wav = await MediaResolver(
                    path,
                    media_type="audio",
                    default_suffix=".wav",
                ).to_path(target_format="wav")
            except Exception as e:
                logger.error(f"转换音频失败: {e}。如果没有安装 ffmpeg 请先安装。")
                path_wav = path
                return

            abm.message_str = ""
            abm.self_id = str(msg.agent)
            abm.message = [Record(file=path_wav, url=path_wav)]
            abm.type = MessageType.FRIEND_MESSAGE
            abm.sender = MessageMember(
                cast(str, msg.source),
                cast(str, msg.source),
            )
            abm.message_id = str(msg.id)
            abm.timestamp = int(cast(int | str, msg.time))
            abm.session_id = abm.sender.user_id
            abm.raw_message = msg
        else:
            logger.warning(f"暂未实现的事件: {msg.type}")
            return

        self.agent_id = abm.self_id
        logger.info(f"abm: {abm}")
        await self.handle_msg(abm)
        return abm

    async def convert_wechat_kf_message(self, msg: dict) -> AstrBotMessage | None:
        msgtype = msg.get("msgtype")
        if msgtype not in ("text", "image", "voice", "file"):
            logger.warning("Unsupported WeChat KF message type: %s", msgtype)
            return None
        body = msg.get(msgtype)
        external_userid = _stripped(msg.get("external_userid"))
        if not external_userid or not isinstance(body, dict):
            return None
        msgid = _stripped(msg.get("msgid"))
        abm = AstrBotMessage()
        abm.raw_message = msg
        abm.raw_message["_wechat_kf_flag"] = None  # 方便处理
        abm.self_id = msg.get("open_kfid") or msg.get("OpenKfId") or ""
        abm.sender = MessageMember(external_userid, external_userid)
        abm.session_id = external_userid
        abm.type = MessageType.FRIEND_MESSAGE
        abm.message_id = msgid or uuid.uuid4().hex[:8]
        abm.message_str = ""
        cache = getattr(self, "_wechat_kf_seen_text_messages", {})
        text_key = None
        if msgtype == "text":
            menu_id = body.get("menu_id")
            if isinstance(menu_id, str) and menu_id:
                try:
                    action_id, data = await decode_button_callback_async(
                        menu_id, allow_expired=True
                    )
                except ValueError:
                    if menu_id.startswith("astrbot:"):
                        logger.debug(
                            "Ignored an expired or invalid AstrBot menu action."
                        )
                        return None
                    logger.debug(
                        "Treating an unrecognized WeCom customer-service menu "
                        "callback as a regular text message."
                    )
                else:
                    abm.message = [
                        ButtonInteraction(
                            action_id=action_id,
                            data=data,
                            interaction_id=abm.message_id,
                            source_message_id=None,
                            callback_data=menu_id,
                        )
                    ]
                    abm.message_str = action_id
                    await self.handle_msg(abm)
                    return abm
            text = _stripped(body.get("content"))
            if not msgid and text:
                text_key = (abm.self_id, external_userid, text)
                now = time.monotonic()
                for key in [k for k, expiry in cache.items() if expiry <= now]:
                    del cache[key]
                if text_key in cache:
                    return None
            abm.message = [Plain(text=text)]
            abm.message_str = text
        else:
            media_id = _stripped(body.get("media_id"))
            if not media_id:
                return None
            resp = await self._run_api(self._download_media, media_id)
            temp_dir = Path(get_astrbot_temp_path())
            if msgtype == "image":
                mime = await detect_image_mime_type_async(resp.content)
                suffix = MEDIA_MIME_EXTENSIONS.get(mime or "", ".jpg")
                path = temp_dir / f"weixinkefu_{media_id}{suffix}"
                await asyncio.to_thread(path.write_bytes, resp.content)
                abm.message = [Image(file=str(path), url=str(path))]
            elif msgtype == "voice":
                path = temp_dir / f"weixinkefu_{media_id}.amr"
                await asyncio.to_thread(path.write_bytes, resp.content)
                try:
                    wav = await MediaResolver(
                        str(path), media_type="audio", default_suffix=".wav"
                    ).to_path(target_format="wav")
                except Exception as exc:
                    logger.error(f"转换音频失败: {exc}。如果没有安装 ffmpeg 请先安装。")
                    return None
                abm.message = [Record(file=wav, url=wav)]
            else:
                name = _extract_wecom_media_filename(
                    resp.headers.get("Content-Disposition")
                )
                name = name or f"weixinkefu_{media_id}.bin"
                path = temp_dir / f"weixinkefu_{uuid.uuid4().hex}_{name}"
                await asyncio.to_thread(path.write_bytes, resp.content)
                abm.message = [File(name=name, file=str(path))]
        await self.handle_msg(abm)
        if text_key:
            cache[text_key] = time.monotonic() + 15
        return abm

    def create_event(self, message: AstrBotMessage) -> WecomPlatformEvent:
        """Creates a WeCom message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created WeCom message event.
        """
        return WecomPlatformEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            client=self.client,
        )

    async def handle_msg(self, message: AstrBotMessage) -> None:
        self.commit_event(self.create_event(message))

    def get_client(self) -> WeChatClient:
        return self.client

    async def terminate(self) -> None:
        self.server.shutdown_event.set()
        tasks = [state.task for state in self._kf_states.values() if state.task]
        for task in tasks:
            task.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await self.server.server.shutdown()
        except Exception as _:
            pass
        logger.info("企业微信 适配器已被关闭")
