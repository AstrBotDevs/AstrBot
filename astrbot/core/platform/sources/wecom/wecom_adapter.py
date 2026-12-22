import asyncio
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
from wechatpy.constants import WeChatErrorCode
from wechatpy.enterprise import WeChatClient, parse_message
from wechatpy.enterprise.crypto import WeChatCrypto
from wechatpy.enterprise.messages import ImageMessage, TextMessage, VoiceMessage
from wechatpy.exceptions import InvalidSignatureException, WeChatClientException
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

_KF_RECOVERY_DELAY = 60


class _UnavailableMedia(Exception):
    """The requested media is missing or its ID is invalid."""


def _error_summary(exc: Exception) -> str:
    # Request URLs and SDK error messages can include access tokens or secrets.
    details = [type(exc).__name__]
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        details.append(f"HTTP {status}")
    code = getattr(exc, "errcode", None)
    if isinstance(code, int):
        details.append(f"errcode={code}")
    return " ".join(details)


def _stripped(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _extract_wecom_media_filename(disposition: str | None) -> str | None:
    for part in (disposition or "").split(";"):
        key, sep, value = part.strip().partition("=")
        if not sep or key.lower() not in ("filename", "filename*"):
            continue
        value = value.strip().strip('"')
        if key.endswith("*"):
            value = unquote(value[7:] if value.lower().startswith("utf-8''") else value)
        return Path(value.replace("\\", "/")).name or None
    return None


class WecomServer(FastAPIWebhookServer):
    def __init__(
        self, config: dict, callback: Callable[[BaseMessage], Awaitable[None]]
    ) -> None:
        super().__init__("wecom-webhook")
        self.callback = callback
        self.shutdown_event = asyncio.Event()
        self.crypto = WeChatCrypto(
            config["token"].strip(),
            config["encoding_aes_key"].strip(),
            config["corpid"].strip(),
        )
        self.add_url_rule("/callback/command", self.handle_callback, ["GET", "POST"])

    async def handle_callback(self, request) -> FastAPIResponse | str:
        """Handle both standalone and unified WeCom webhooks.

        Args:
            request: Incoming verification or message request.

        Returns:
            The verification challenge or the message acknowledgement.

        Raises:
            InvalidSignatureException: The request signature is invalid.
        """
        args = request.args
        signature = args.get("msg_signature"), args.get("timestamp"), args.get("nonce")
        try:
            if request.method == "GET":
                echo = self.crypto.check_signature(*signature, args.get("echostr"))
                return FastAPIResponse(content=echo, media_type="text/plain")
            xml = self.crypto.decrypt_message(await request.get_data(), *signature)
        except InvalidSignatureException:
            logger.error(
                "Invalid WeCom webhook signature. Check the adapter configuration."
            )
            raise
        await self.callback(cast(BaseMessage, parse_message(xml)))
        return "success"


@dataclass
class _KFState:
    cutoff: int | None
    cursor: str | None = None
    dirty: bool = False
    pending_token: str | None = None
    task: asyncio.Task[None] | None = None
    retry_handle: asyncio.TimerHandle | None = None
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
        self.unified_webhook_mode = platform_config.get("unified_webhook_mode", False)
        base = platform_config.get("api_base_url") or WeChatClient.API_BASE_URL
        self.api_base_url = (
            base.removesuffix("/").removesuffix("/cgi-bin") + "/cgi-bin/"
        )

        self.server = WecomServer(self.config, self._on_message)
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
        http.get = partial(http.get, timeout=self.client.timeout)

        setattr(self.client, "API_BASE_URL", self.api_base_url)
        self.kf_name = self.config.get("kf_name")
        if self.kf_name:
            self.wechat_kf_api = WeChatKF(client=self.client)
            self.wechat_kf_message_api = WeChatKFMessage(self.client)
            setattr(self.client, "kf", self.wechat_kf_api)
            setattr(self.client, "kf_message", self.wechat_kf_message_api)

    async def _on_message(self, msg: BaseMessage) -> None:
        data = getattr(msg, "_data", None)
        if not isinstance(data, dict):
            return
        if msg.type != "unknown" or data.get("Event") != "kf_msg_or_event":
            await self.convert_message(msg)
            return
        kfid = _stripped(data.get("OpenKfId"))
        token = _stripped(data.get("Token"))
        if not self.kf_name or not kfid or not token:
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
        self._schedule_kf_sync(kfid, state, token)

    def _schedule_kf_sync(self, kfid: str, state: _KFState, token: str) -> None:
        if state.retry_handle is not None:
            state.retry_handle.cancel()
            state.retry_handle = None
        if self.server.shutdown_event.is_set():
            return
        state.pending_token = token
        if state.task is None:
            state.task = asyncio.create_task(self._kf_worker(kfid, state))

    async def _run_api(self, func: Callable, *args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self._executor, partial(func, *args, **kwargs)
            )
        except (requests.RequestException, WeChatClientException) as exc:
            # Send failures can also reach the pipeline's exception logger.
            # Preserve numeric codes for SDK consumers such as the 40096 fallback.
            code = getattr(exc, "errcode", None)
            raise WeChatClientException(
                code if isinstance(code, int) else None,
                _error_summary(exc),
                response=exc.response,
            ) from None

    async def _kf_worker(self, kfid: str, state: _KFState) -> None:
        try:
            while state.pending_token is not None:
                token, state.pending_token = state.pending_token, None
                cursors: set[str] = set()
                # Recovery runs without a short-lived callback token. WeCom
                # rate limits these requests more strictly, so try only once.
                delays = (0, 1, 2, 4) if token else (0,)
                for delay in delays:
                    if delay and state.pending_token is None:
                        await asyncio.sleep(delay)
                    if state.pending_token is not None:
                        break
                    try:
                        await self._sync_pages(kfid, token, state, cursors)
                        break
                    except Exception as exc:
                        logger.warning(
                            "WeChat KF sync failed for %s: %s",
                            kfid,
                            _error_summary(exc),
                        )
                else:
                    if state.pending_token is None:
                        state.retry_handle = asyncio.get_running_loop().call_later(
                            _KF_RECOVERY_DELAY, self._schedule_kf_sync, kfid, state, ""
                        )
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
                if _stripped(account) not in ("", kfid):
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
                except _UnavailableMedia as exc:
                    logger.warning(
                        "Skipping unavailable WeChat KF media for %s, msgid=%s: %s",
                        kfid,
                        msgid,
                        exc,
                    )
                    continue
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
        if resp.status_code in (404, 410):
            raise _UnavailableMedia(f"HTTP {resp.status_code}")
        resp.raise_for_status()
        mime = resp.headers.get("Content-Type", "").lower()
        if resp.headers.get("Content-Disposition") or not mime.startswith(
            "application/json"
        ):
            return resp

        payload = resp.json()
        if isinstance(payload, dict) and payload.get("errcode") not in (None, 0, "0"):
            code = int(payload["errcode"])
            if code in (
                WeChatErrorCode.INVALID_MEDIA_ID,
                WeChatErrorCode.MEDIA_DATA_NO_EXIST,
            ):
                raise _UnavailableMedia(f"errcode={code}")
            raise WeChatClientException(code, "WeCom media download failed")
        return resp

    async def _receive_media(
        self, kind: str, media_id: str, *, kf_msgid: str | None = None
    ) -> Image | File | Record | None:
        resp = await self._run_api(self._download_media, media_id)
        temp_dir = Path(get_astrbot_temp_path())
        if kind == "image":
            mime = await detect_image_mime_type_async(resp.content)
            suffix = MEDIA_MIME_EXTENSIONS.get(mime or "", ".jpg")
            path = temp_dir / f"weixinkefu_{media_id}{suffix}"
            await asyncio.to_thread(path.write_bytes, resp.content)
            return Image(file=str(path), url=str(path))

        if kind == "file":
            name = _extract_wecom_media_filename(
                resp.headers.get("Content-Disposition")
            )
            name = name or f"weixinkefu_{media_id}.bin"
            # Keep long display names out of the filesystem path.
            suffix = Path(name).suffix
            if len(suffix) > 16 or not suffix[1:].isalnum():
                suffix = ".bin"
            path = temp_dir / f"weixinkefu_{uuid.uuid4().hex}{suffix}"
            await asyncio.to_thread(path.write_bytes, resp.content)
            return File(name=name, file=str(path))

        prefix = "wecom" if kf_msgid is None else "weixinkefu"
        path = temp_dir / f"{prefix}_{media_id}.amr"
        await asyncio.to_thread(path.write_bytes, resp.content)
        resolver = MediaResolver(str(path), media_type="audio", default_suffix=".wav")
        for delay in (0, 1):
            if delay:
                await asyncio.sleep(delay)
            try:
                wav = await resolver.to_path(target_format="wav")
                return Record(file=wav, url=wav)
            except Exception as exc:
                reason = _error_summary(exc)
                if kf_msgid is None:
                    logger.error("WeCom voice conversion failed: %s", reason)
                    return None
                logger.warning(
                    "KF voice conversion failed for %s: %s", kf_msgid, reason
                )
        # Deliver the original recording if the KF retry also failed.
        return Record(file=str(path), url=str(path))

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
                for acc in accounts.get("account_list", []):
                    if acc.get("name") != self.kf_name:
                        continue
                    open_kfid = acc.get("open_kfid")
                    if not open_kfid:
                        logger.error(
                            "Missing open_kfid for the configured WeChat KF account."
                        )
                    contact = await self._run_api(
                        self.wechat_kf_api.add_contact_way,
                        open_kfid,
                        "astrbot_placeholder",
                    )
                    kf_url = contact.get("url", "")
                    logger.info(
                        f"请打开以下链接，在微信扫码以获取客服微信: https://api.cl2wm.cn/api/qrcode/code?text={kf_url}",
                    )
            except Exception as exc:
                logger.error("WeChat KF account setup failed: %s", _error_summary(exc))

        webhook_uuid = self.config.get("webhook_uuid")
        if self.unified_webhook_mode and webhook_uuid:
            log_webhook_info(f"{self.meta().id}(企业微信)", webhook_uuid)
            await self.server.shutdown_event.wait()
            return

        host = self.config.get("callback_server_host", "0.0.0.0")
        port = int(self.config["port"])
        logger.info("Starting WeCom webhook on %s:%s", host, port)
        await self.server.run_task(
            host=host, port=port, shutdown_trigger=self.server.shutdown_event.wait
        )

    @override
    async def webhook_callback(self, request: Any) -> FastAPIResponse | str:
        """Forward a request from the unified webhook endpoint."""
        return await self.server.handle_callback(request)

    async def convert_message(self, msg: BaseMessage) -> AstrBotMessage | None:
        abm = AstrBotMessage()
        if isinstance(msg, (TextMessage, ImageMessage, VoiceMessage)):
            sender_id = cast(str, msg.source)
            abm.self_id = str(msg.agent)
            abm.message_id = str(msg.id)
            abm.timestamp = int(cast(int | str, msg.time))
            if isinstance(msg, TextMessage):
                abm.message_str = msg.content
                abm.message = [Plain(msg.content)]
            elif isinstance(msg, ImageMessage):
                abm.message_str = "[图片]"
                abm.message = [Image(file=msg.image, url=msg.image)]
            else:
                record = await self._receive_media("voice", cast(str, msg.media_id))
                if record is None:
                    return None
                abm.message_str = ""
                abm.message = [record]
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
            abm.message_id = interaction_id
            create_time = msg._data.get("CreateTime")
            if create_time:
                abm.timestamp = int(cast(int | str, create_time))
        else:
            logger.warning("Unsupported WeCom event: %s", msg.type)
            return None

        abm.type = MessageType.FRIEND_MESSAGE
        abm.sender = MessageMember(sender_id, sender_id)
        abm.session_id = sender_id
        abm.raw_message = msg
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
                        logger.debug("Ignored an invalid AstrBot menu action.")
                        return None
                    logger.debug("Treating a foreign KF menu callback as text.")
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
                cache = self._wechat_kf_seen_text_messages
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
            media = await self._receive_media(msgtype, media_id, kf_msgid=msgid)
            if media is None:
                return None
            abm.message = [media]
        await self.handle_msg(abm)
        if text_key:
            self._wechat_kf_seen_text_messages[text_key] = time.monotonic() + 15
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
            run_api=self._run_api,
        )

    async def handle_msg(self, message: AstrBotMessage) -> None:
        self.commit_event(self.create_event(message))

    def get_client(self) -> WeChatClient:
        return self.client

    async def terminate(self) -> None:
        self.server.shutdown_event.set()
        tasks = []
        for state in self._kf_states.values():
            if state.retry_handle is not None:
                state.retry_handle.cancel()
                state.retry_handle = None
            if state.task is not None:
                state.task.cancel()
                tasks.append(state.task)
        self._executor.shutdown(wait=False, cancel_futures=True)
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.server.shutdown()
        logger.info("WeCom adapter stopped.")
