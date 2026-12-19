import asyncio
import json
import math
import threading
import time
import uuid
from concurrent.futures import CancelledError as FutureCancelledError
from pathlib import Path
from typing import Literal, NoReturn, cast

import aiohttp
import dingtalk_stream
from dingtalk_stream import AckMessage

from astrbot import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    ActionRow,
    At,
    Button,
    ButtonInteraction,
    File,
    Image,
    Plain,
    Record,
    Video,
)
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core import sp
from astrbot.core.platform.astr_message_event import MessageSesion
from astrbot.core.platform.button_interaction import (
    decode_button_callback,
    encode_button_callback_async,
)
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.io import download_file
from astrbot.core.utils.media_utils import (
    MediaResolver,
    convert_audio_format,
    convert_video_format,
    extract_video_cover,
    get_media_duration,
)

from ...register import register_platform_adapter
from .dingtalk_event import DingtalkMessageEvent

DINGTALK_RECONNECT_INITIAL_DELAY = 10
DINGTALK_RECONNECT_MAX_DELAY = 300
DINGTALK_RECONNECT_STABLE_SECONDS = 300
DINGTALK_PROACTIVE_CARD_MAX_UPDATES = 20
DINGTALK_CARD_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)
DINGTALK_CARD_FALLBACK_NOTICE = "卡片输出失败，完整回复已通过普通消息发送。"
DINGTALK_BUTTON_CARD_TEMPLATE_ID = "382e4302-551d-4880-bf29-a30acfab2e71.schema"
DINGTALK_CARD_CALLBACK_TOPIC = "/v1.0/card/instances/callback"


def _dingtalk_reconnect_delay(retry_count: int) -> int:
    safe_retry_count = max(retry_count, 1)
    return min(
        DINGTALK_RECONNECT_INITIAL_DELAY * 2 ** (safe_retry_count - 1),
        DINGTALK_RECONNECT_MAX_DELAY,
    )


class MyEventHandler(dingtalk_stream.EventHandler):
    async def process(self, event: dingtalk_stream.EventMessage):
        print(
            "2",
            event.headers.event_type,
            event.headers.event_id,
            event.headers.event_born_time,
            event.data,
        )
        return AckMessage.STATUS_OK, "OK"


@register_platform_adapter(
    "dingtalk", "钉钉机器人官方 API 适配器", support_streaming_message=True
)
class DingtalkPlatformAdapter(Platform):
    def __init__(
        self,
        platform_config: dict,
        platform_settings: dict,
        event_queue: asyncio.Queue,
    ) -> None:
        super().__init__(platform_config, event_queue)

        self.client_id = platform_config["client_id"]
        self.client_secret = platform_config["client_secret"]

        outer_self = self

        class AstrCallbackClient(dingtalk_stream.ChatbotHandler):
            async def process(self, message: dingtalk_stream.CallbackMessage):
                logger.debug(f"dingtalk: {message.data}")
                im = dingtalk_stream.ChatbotMessage.from_dict(message.data)
                abm = await outer_self.convert_msg(im)
                await outer_self.handle_msg(abm)

                return AckMessage.STATUS_OK, "OK"

        class AstrCardCallbackClient(dingtalk_stream.CallbackHandler):
            async def process(self, message: dingtalk_stream.CallbackMessage):
                abm = await asyncio.to_thread(outer_self.convert_card_callback, message)
                if abm is not None:
                    await outer_self.handle_msg(abm)
                return AckMessage.STATUS_OK, "OK"

        self.client = AstrCallbackClient()
        self.card_callback_client = AstrCardCallbackClient()

        credential = dingtalk_stream.Credential(self.client_id, self.client_secret)
        client = dingtalk_stream.DingTalkStreamClient(credential, logger=logger)
        client.register_all_event_handler(MyEventHandler())
        client.register_callback_handler(
            dingtalk_stream.ChatbotMessage.TOPIC,
            self.client,
        )
        client.register_callback_handler(
            DINGTALK_CARD_CALLBACK_TOPIC,
            self.card_callback_client,
        )
        self.client_ = client  # 用于 websockets 的 client
        self._shutdown_event = threading.Event()
        self._terminated_event = threading.Event()
        self.card_template_id = str(platform_config.get("card_template_id", "") or "")
        self.card_content_key = str(
            platform_config.get("card_content_key", "content") or "content"
        )
        self.card_update_interval = _safe_float(
            platform_config.get("card_update_interval", 0.35),
            0.35,
        )
        self.send_plain_text_as_card = _safe_bool(
            platform_config.get("send_plain_text_as_card", False),
            False,
        )
        self.animate_proactive_card = _safe_bool(
            platform_config.get("animate_proactive_card", True),
            True,
        )
        self._card_sessions: dict[str, str] = {}

    def _id_to_sid(self, dingtalk_id: str | None) -> str:
        if not dingtalk_id:
            return dingtalk_id or "unknown"
        prefix = "$:LWCP_v1:$"
        if dingtalk_id.startswith(prefix):
            return dingtalk_id[len(prefix) :]
        return dingtalk_id or "unknown"

    async def send_by_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        robot_code = self.client_id

        plain_text = self._message_chain_plain_text(message_chain)
        if (
            self.send_plain_text_as_card
            and plain_text
            and await self.send_text_card_by_session(session, plain_text)
        ):
            # The base method records metrics only; it does not send another
            # platform message.
            await super().send_by_session(session, message_chain)
            return

        if session.message_type == MessageType.GROUP_MESSAGE:
            open_conversation_id = session.session_id
            await self.send_message_chain_to_group(
                open_conversation_id=open_conversation_id,
                robot_code=robot_code,
                message_chain=message_chain,
            )
        else:
            staff_id = await self._get_sender_staff_id(session)
            if not staff_id:
                logger.warning(
                    "钉钉私聊会话缺少 staff_id 映射，回退使用 session_id 作为 userId 发送",
                )
                staff_id = session.session_id
            await self.send_message_chain_to_user(
                staff_id=staff_id,
                robot_code=robot_code,
                message_chain=message_chain,
            )

        await super().send_by_session(session, message_chain)

    async def send_with_session(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        await self.send_by_session(session, message_chain)

    async def send_with_sesison(
        self,
        session: MessageSesion,
        message_chain: MessageChain,
    ) -> None:
        # backward typo compatibility
        await self.send_by_session(session, message_chain)

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(
            name="dingtalk",
            description="钉钉机器人官方 API 适配器",
            id=cast(str, self.config.get("id")),
            support_streaming_message=True,
            support_proactive_message=True,
        )

    async def convert_msg(
        self,
        message: dingtalk_stream.ChatbotMessage,
    ) -> AstrBotMessage:
        abm = AstrBotMessage()
        abm.message = []
        abm.message_str = ""
        abm.timestamp = int(cast(int, message.create_at) / 1000)
        abm.type = (
            MessageType.GROUP_MESSAGE
            if message.conversation_type == "2"
            else MessageType.FRIEND_MESSAGE
        )
        abm.sender = MessageMember(
            user_id=self._id_to_sid(message.sender_id),
            nickname=message.sender_nick,
        )
        abm.self_id = self._id_to_sid(message.chatbot_user_id)
        abm.message_id = cast(str, message.message_id)
        abm.raw_message = message

        leading_at_is_self = False
        if abm.type == MessageType.GROUP_MESSAGE:
            # 处理所有被 @ 的用户（包括机器人自己，因 at_users 已包含）
            if message.at_users:
                for index, user in enumerate(message.at_users):
                    if id := self._id_to_sid(user.dingtalk_id):
                        abm.message.append(At(qq=id))
                        if index == 0 and id == abm.self_id:
                            leading_at_is_self = True
            abm.group_id = message.conversation_id
            if abm.group:
                abm.group.group_name = message.conversation_title
            abm.session_id = abm.group_id
        else:
            abm.session_id = abm.sender.user_id

        message_type: str = cast(str, message.message_type)
        robot_code = cast(str, message.robot_code or "")
        raw_content = cast(dict, message.extensions.get("content") or {})
        if not isinstance(raw_content, dict):
            raw_content = {}
        match message_type:
            case "text":
                abm.message_str = message.text.content.strip()
                abm.message.append(Plain(abm.message_str))
            case "picture":
                if not robot_code:
                    logger.error("钉钉图片消息解析失败: 回调中缺少 robotCode")
                    await self._remember_sender_binding(message, abm)
                    return abm
                image_content = cast(
                    dingtalk_stream.ImageContent | None,
                    message.image_content,
                )
                download_code = cast(
                    str, (image_content.download_code if image_content else "") or ""
                )
                if not download_code:
                    logger.warning("钉钉图片消息缺少 downloadCode，已跳过")
                else:
                    f_path = await self.download_ding_file(
                        download_code,
                        robot_code,
                        "jpg",
                    )
                    if f_path:
                        abm.message.append(Image.fromFileSystem(f_path))
                    else:
                        logger.warning("钉钉图片消息下载失败，无法解析为图片")
            case "richText":
                rtc: dingtalk_stream.RichTextContent = cast(
                    dingtalk_stream.RichTextContent, message.rich_text_content
                )
                contents: list[dict] = cast(list[dict], rtc.rich_text_list)
                plain_parts: list[str] = []
                for index, content in enumerate(contents):
                    if "text" in content:
                        plain_text = cast(str, content.get("text") or "")
                        if plain_text:
                            # HarmonyOS repeats the leading bot mention as a text
                            # segment even though atUsers already represents it.
                            if (
                                index == 0
                                and leading_at_is_self
                                and plain_text.lstrip().startswith("@")
                            ):
                                continue
                            plain_parts.append(plain_text)
                            abm.message.append(Plain(plain_text))
                    elif "type" in content and content["type"] == "picture":
                        download_code = cast(str, content.get("downloadCode") or "")
                        if not download_code:
                            logger.warning(
                                "钉钉富文本图片消息缺少 downloadCode，已跳过"
                            )
                            continue
                        if not robot_code:
                            logger.error(
                                "钉钉富文本图片消息解析失败: 回调中缺少 robotCode"
                            )
                            continue
                        f_path = await self.download_ding_file(
                            download_code,
                            robot_code,
                            "jpg",
                        )
                        if f_path:
                            abm.message.append(Image.fromFileSystem(f_path))
                abm.message_str = "".join(plain_parts).strip()
            case "audio" | "voice":
                download_code = cast(str, raw_content.get("downloadCode") or "")
                if not download_code:
                    logger.warning("钉钉语音消息缺少 downloadCode，已跳过")
                elif not robot_code:
                    logger.error("钉钉语音消息解析失败: 回调中缺少 robotCode")
                else:
                    voice_ext = cast(str, raw_content.get("fileExtension") or "")
                    if not voice_ext:
                        voice_ext = "amr"
                    voice_ext = voice_ext.lstrip(".")
                    f_path = await self.download_ding_file(
                        download_code,
                        robot_code,
                        voice_ext,
                    )
                    if f_path:
                        path_wav = await MediaResolver(
                            f_path,
                            media_type="audio",
                            default_suffix=".wav",
                        ).to_path(target_format="wav")
                        abm.message.append(Record(file=path_wav, url=path_wav))
            case "file":
                download_code = cast(str, raw_content.get("downloadCode") or "")
                if not download_code:
                    logger.warning("钉钉文件消息缺少 downloadCode，已跳过")
                elif not robot_code:
                    logger.error("钉钉文件消息解析失败: 回调中缺少 robotCode")
                else:
                    file_name = cast(str, raw_content.get("fileName") or "")
                    file_ext = Path(file_name).suffix.lstrip(".") if file_name else ""
                    if not file_ext:
                        file_ext = cast(str, raw_content.get("fileExtension") or "")
                    if not file_ext:
                        file_ext = "file"
                    f_path = await self.download_ding_file(
                        download_code,
                        robot_code,
                        file_ext,
                    )
                    if f_path:
                        if not file_name:
                            file_name = Path(f_path).name
                        abm.message.append(File(name=file_name, file=f_path))

        await self._remember_sender_binding(message, abm)
        return abm  # 别忘了返回转换后的消息对象

    def convert_card_callback(
        self,
        callback: dingtalk_stream.CallbackMessage,
    ) -> AstrBotMessage | None:
        """Convert a DingTalk interactive-card callback into an AstrBot event.

        Args:
            callback: Callback frame received from DingTalk Stream mode.

        Returns:
            A normalized AstrBot button event, or ``None`` for foreign or malformed
            card actions.
        """
        raw_data = callback.data
        if not isinstance(raw_data, dict):
            return None

        content = raw_data.get("content", {})
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except json.JSONDecodeError:
                logger.debug("忽略无效的钉钉卡片回调 content")
                return None
        if not isinstance(content, dict):
            return None

        card_private_data = content.get("cardPrivateData", {})
        if not isinstance(card_private_data, dict):
            return None
        action_ids = card_private_data.get("actionIds", [])
        if not isinstance(action_ids, list) or not action_ids:
            return None
        params = card_private_data.get("params", {})
        if not isinstance(params, dict):
            params = {}

        decoded_callback = None
        for native_action_id in action_ids:
            if not isinstance(native_action_id, str):
                continue
            for callback_payload in (
                params.get("id"),
                params.get(native_action_id),
                native_action_id,
            ):
                if not isinstance(callback_payload, str):
                    continue
                try:
                    decoded_callback = decode_button_callback(
                        callback_payload, allow_expired=True
                    )
                    break
                except ValueError:
                    continue
            if decoded_callback is not None:
                break
        if decoded_callback is None:
            logger.debug(
                "忽略非 AstrBot 生成的钉钉卡片回调: actionIds=%s, paramKeys=%s",
                action_ids,
                list(params),
            )
            return None
        action_id, data = decoded_callback

        interaction_id = cast(
            str,
            getattr(callback.headers, "message_id", None) or uuid.uuid4().hex,
        )
        user_id = cast(str, raw_data.get("userId") or "unknown")
        space_type = cast(str, raw_data.get("spaceType") or "")
        space_id = cast(str, raw_data.get("spaceId") or "")
        is_group = space_type == "IM_GROUP"

        abm = AstrBotMessage()
        abm.type = MessageType.GROUP_MESSAGE if is_group else MessageType.FRIEND_MESSAGE
        abm.self_id = self.client_id
        abm.sender = MessageMember(user_id=user_id, nickname=user_id)
        abm.session_id = space_id if is_group and space_id else user_id
        if is_group:
            abm.group_id = abm.session_id
        abm.message_id = interaction_id
        abm.message_str = action_id
        abm.message = [
            ButtonInteraction(
                action_id=action_id,
                data=data,
                interaction_id=interaction_id,
                source_message_id=cast(str | None, raw_data.get("outTrackId")),
                callback_data=callback_payload,
            )
        ]
        abm.raw_message = callback
        callback_time = getattr(callback.headers, "time", None)
        if isinstance(callback_time, int):
            abm.timestamp = callback_time // 1000
        return abm

    async def _remember_sender_binding(
        self,
        message: dingtalk_stream.ChatbotMessage,
        abm: AstrBotMessage,
    ) -> None:
        try:
            if abm.type == MessageType.FRIEND_MESSAGE:
                sender_id = abm.sender.user_id
                sender_staff_id = cast(str, message.sender_staff_id or "")
                if sender_staff_id:
                    umo = str(
                        MessageSesion(
                            platform_name=self.meta().id,
                            message_type=abm.type,
                            session_id=sender_id,
                        )
                    )
                    await sp.put_async(
                        "global",
                        umo,
                        "dingtalk_staffid",
                        sender_staff_id,
                    )
        except Exception as e:
            logger.warning(f"保存钉钉会话映射失败: {e}")

    async def download_ding_file(
        self,
        download_code: str,
        robot_code: str,
        ext: str,
    ) -> str:
        """下载钉钉文件

        :param access_token: 钉钉机器人的 access_token
        :param download_code: 下载码
        :param robot_code: 机器人码
        :param ext: 文件后缀
        :return: 文件路径
        """
        access_token = await self.get_access_token()
        headers = {
            "x-acs-dingtalk-access-token": access_token,
        }
        payload = {
            "downloadCode": download_code,
            "robotCode": robot_code,
        }
        temp_dir = Path(get_astrbot_temp_path())
        temp_dir.mkdir(parents=True, exist_ok=True)
        f_path = temp_dir / f"dingtalk_{uuid.uuid4()}.{ext}"
        async with (
            aiohttp.ClientSession() as session,
            session.post(
                "https://api.dingtalk.com/v1.0/robot/messageFiles/download",
                headers=headers,
                json=payload,
            ) as resp,
        ):
            if resp.status != 200:
                logger.error(
                    f"下载钉钉文件失败: {resp.status}, {await resp.text()}",
                )
                return ""
            resp_data = await resp.json()
            download_url = cast(
                str,
                (
                    resp_data.get("downloadUrl")
                    or resp_data.get("data", {}).get("downloadUrl")
                    or ""
                ),
            )
            if not download_url:
                logger.error(f"下载钉钉文件失败: 未找到 downloadUrl, 响应: {resp_data}")
                return ""
            await download_file(download_url, str(f_path))
        return str(f_path)

    async def get_access_token(self) -> str:
        try:
            access_token = await asyncio.get_running_loop().run_in_executor(
                None,
                self.client_.get_access_token,
            )
            if access_token:
                return access_token
        except Exception as e:
            logger.warning(f"通过 dingtalk_stream 获取 access_token 失败: {e}")

        payload = {"appKey": self.client_id, "appSecret": self.client_secret}
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://api.dingtalk.com/v1.0/oauth2/accessToken",
                json=payload,
            ) as resp:
                if resp.status != 200:
                    logger.error(
                        f"获取钉钉机器人 access_token 失败: {resp.status}, {await resp.text()}",
                    )
                    return ""
                data = await resp.json()
                return cast(str, data.get("data", {}).get("accessToken", ""))

    async def _get_sender_staff_id(self, session: MessageSesion) -> str:
        try:
            staff_id = await sp.get_async(
                "global",
                str(session),
                "dingtalk_staffid",
                "",
            )
            return cast(str, staff_id or "")
        except Exception as e:
            logger.warning(f"读取钉钉 staff_id 映射失败: {e}")
            return ""

    @staticmethod
    def _message_chain_plain_text(message_chain: MessageChain) -> str | None:
        if not message_chain or not message_chain.chain:
            return None

        parts: list[str] = []
        for segment in message_chain.chain:
            if not isinstance(segment, Plain):
                return None
            parts.append(segment.text)

        text = "".join(parts).strip()
        return text or None

    def _build_card_param_map(self, content: str) -> dict[str, str]:
        return {self.card_content_key: content}

    async def send_text_card_by_session(
        self,
        session: MessageSesion,
        content: str,
    ) -> bool:
        """Creates, delivers, and finalizes a proactive DingTalk AI card.

        Args:
            session: Target conversation session.
            content: Plain-text content to render inside the card.

        Returns:
            True if the card was delivered and finalized, False otherwise.
        """
        if not self.card_template_id or not content.strip():
            return False

        access_token = await self.get_access_token()
        if not access_token:
            logger.error("DingTalk interactive card send failed: empty access_token")
            return False

        out_track_id = f"astrbot-{uuid.uuid4().hex}"
        payload: dict[str, object] = {
            "cardTemplateId": self.card_template_id,
            "outTrackId": out_track_id,
            "cardData": {
                "cardParamMap": self._build_card_param_map(""),
            },
            "callbackType": "STREAM",
            "imGroupOpenSpaceModel": {"supportForward": False},
            "imRobotOpenSpaceModel": {"supportForward": False},
            "userIdType": 1,
        }

        if session.message_type == MessageType.GROUP_MESSAGE:
            payload["openSpaceId"] = f"dtv1.card//IM_GROUP.{session.session_id}"
            payload["imGroupOpenDeliverModel"] = {"robotCode": self.client_id}
        else:
            staff_id = await self._get_sender_staff_id(session)
            if not staff_id:
                return False
            payload["openSpaceId"] = f"dtv1.card//IM_ROBOT.{staff_id}"
            payload["imRobotOpenDeliverModel"] = {"spaceType": "IM_ROBOT"}

        headers = {
            "Content-Type": "application/json",
            "x-acs-dingtalk-access-token": access_token,
        }
        try:
            async with aiohttp.ClientSession() as http_session:
                async with http_session.post(
                    "https://api.dingtalk.com/v1.0/card/instances/createAndDeliver",
                    headers=headers,
                    json=payload,
                    timeout=DINGTALK_CARD_REQUEST_TIMEOUT,
                ) as resp:
                    resp_text = await resp.text()
                    if resp.status != 200:
                        logger.error(
                            "DingTalk interactive card send failed: %s, %s",
                            resp.status,
                            resp_text,
                        )
                        return False
                    try:
                        resp_data = json.loads(resp_text) if resp_text else {}
                    except json.JSONDecodeError:
                        logger.error(
                            "DingTalk interactive card send failed: invalid JSON response, %s",
                            resp_text,
                        )
                        return False
                    if (
                        isinstance(resp_data, dict)
                        and resp_data.get("success") is False
                    ):
                        logger.error(
                            "DingTalk interactive card send failed: %s", resp_data
                        )
                        return False

                finalized = await self._finalize_proactive_card(
                    http_session=http_session,
                    access_token=access_token,
                    out_track_id=out_track_id,
                    content=content,
                )
                if not finalized:
                    self._card_sessions[out_track_id] = out_track_id
                    await self.mark_message_card_failed(
                        card_token=out_track_id,
                        content=DINGTALK_CARD_FALLBACK_NOTICE,
                    )
                return finalized
        except Exception as e:
            logger.error("DingTalk proactive interactive card exception: %s", e)
            return False

    async def _finalize_proactive_card(
        self,
        http_session: aiohttp.ClientSession,
        access_token: str,
        out_track_id: str,
        content: str,
    ) -> bool:
        if not self.animate_proactive_card:
            return await self._put_card_streaming_content(
                http_session=http_session,
                access_token=access_token,
                out_track_id=out_track_id,
                content=content,
                is_final=True,
            )

        update_interval = max(0.1, self.card_update_interval)
        target_updates = min(
            DINGTALK_PROACTIVE_CARD_MAX_UPDATES,
            max(4, math.ceil(len(content) / 12)),
        )
        chunk_size = max(1, math.ceil(len(content) / target_updates))

        if not await self._put_card_streaming_content(
            http_session=http_session,
            access_token=access_token,
            out_track_id=out_track_id,
            content="",
            is_final=False,
        ):
            return False
        await asyncio.sleep(update_interval)

        for end in range(chunk_size, len(content), chunk_size):
            if not await self._put_card_streaming_content(
                http_session=http_session,
                access_token=access_token,
                out_track_id=out_track_id,
                content=content[:end],
                is_final=False,
            ):
                return False
            await asyncio.sleep(update_interval)

        return await self._put_card_streaming_content(
            http_session=http_session,
            access_token=access_token,
            out_track_id=out_track_id,
            content=content,
            is_final=True,
        )

    async def _put_card_streaming_content(
        self,
        http_session: aiohttp.ClientSession,
        access_token: str,
        out_track_id: str,
        content: str,
        is_final: bool,
    ) -> bool:
        payload = {
            "outTrackId": out_track_id,
            "guid": str(uuid.uuid4()),
            "key": self.card_content_key,
            "content": content,
            "isFull": True,
            "isFinalize": is_final,
            "isError": False,
        }
        headers = {
            "Content-Type": "application/json",
            "x-acs-dingtalk-access-token": access_token,
        }
        try:
            async with http_session.put(
                "https://api.dingtalk.com/v1.0/card/streaming",
                headers=headers,
                json=payload,
                timeout=DINGTALK_CARD_REQUEST_TIMEOUT,
            ) as resp:
                resp_text = await resp.text()
                if resp.status != 200:
                    logger.error(
                        "DingTalk AI card streaming update failed: final=%s, %s, %s",
                        is_final,
                        resp.status,
                        resp_text,
                    )
                    return False
                if resp_text:
                    try:
                        resp_data = json.loads(resp_text)
                    except json.JSONDecodeError:
                        logger.error(
                            "DingTalk AI card streaming update failed: invalid JSON response, %s",
                            resp_text,
                        )
                        return False
                    if (
                        isinstance(resp_data, dict)
                        and resp_data.get("success") is False
                    ):
                        logger.error(
                            "DingTalk AI card streaming update failed: %s", resp_data
                        )
                        return False
        except Exception as e:
            logger.error("DingTalk AI card streaming update exception: %s", e)
            return False
        return True

    async def send_text_card_with_incoming(
        self,
        incoming_message: dingtalk_stream.ChatbotMessage,
        message_id: str,
        content: str,
    ) -> bool:
        """Sends a non-streaming plain-text reply using a DingTalk AI card.

        Args:
            incoming_message: Original incoming DingTalk chatbot message.
            message_id: Incoming message identifier.
            content: Plain-text reply content.

        Returns:
            True if the card was created and finalized, False otherwise.
        """
        if not self.card_template_id or not content.strip():
            return False

        card_token = await self.create_message_card(message_id, incoming_message)
        if not card_token:
            return False
        succeeded = await self.send_card_message(
            card_token=card_token,
            content=content,
            is_final=True,
        )
        if not succeeded:
            await self.mark_message_card_failed(
                card_token=card_token,
                content=DINGTALK_CARD_FALLBACK_NOTICE,
            )
        return succeeded

    async def _send_group_message(
        self,
        open_conversation_id: str,
        robot_code: str,
        msg_key: str,
        msg_param: dict,
    ) -> None:
        access_token = await self.get_access_token()
        if not access_token:
            logger.error("钉钉群消息发送失败: access_token 为空")
            return

        payload = {
            "msgKey": msg_key,
            "msgParam": json.dumps(msg_param, ensure_ascii=False),
            "openConversationId": open_conversation_id,
            "robotCode": robot_code,
        }
        headers = {
            "Content-Type": "application/json",
            "x-acs-dingtalk-access-token": access_token,
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://api.dingtalk.com/v1.0/robot/groupMessages/send",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status != 200:
                    logger.error(
                        f"钉钉群消息发送失败: {resp.status}, {await resp.text()}",
                    )

    async def _send_private_message(
        self,
        staff_id: str,
        robot_code: str,
        msg_key: str,
        msg_param: dict,
    ) -> None:
        access_token = await self.get_access_token()
        if not access_token:
            logger.error("钉钉私聊消息发送失败: access_token 为空")
            return

        payload = {
            "robotCode": robot_code,
            "userIds": [staff_id],
            "msgKey": msg_key,
            "msgParam": json.dumps(msg_param, ensure_ascii=False),
        }
        headers = {
            "Content-Type": "application/json",
            "x-acs-dingtalk-access-token": access_token,
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status != 200:
                    logger.error(
                        f"钉钉私聊消息发送失败: {resp.status}, {await resp.text()}",
                    )

    async def _send_button_card(
        self,
        target_type: Literal["group", "user"],
        target_id: str,
        robot_code: str,
        content: str,
        rows: list[ActionRow],
    ) -> bool:
        """Send portable buttons through DingTalk's built-in dynamic card.

        Args:
            target_type: Whether the destination is a group or a user.
            target_id: Open conversation ID or staff ID.
            robot_code: DingTalk robot code used for group delivery.
            content: Markdown content displayed above the buttons.
            rows: Portable action rows to flatten into DingTalk's button list.

        Returns:
            Whether DingTalk accepted the interactive card.
        """
        colors = {
            Button.Style.DEFAULT: "gray",
            Button.Style.PRIMARY: "blue",
            Button.Style.SUCCESS: "green",
            Button.Style.DANGER: "red",
        }
        buttons: list[dict] = []
        for row in rows:
            for button in row.buttons:
                item = {
                    "text": button.label,
                    "color": colors[button.style],
                    "id": button.id,
                }
                if isinstance(button.action, Button.CallbackAction):
                    try:
                        item["id"] = await encode_button_callback_async(
                            button.id,
                            button.action.data,
                            expires_at=row.action_expires_at,
                        )
                    except ValueError as exc:
                        logger.warning(f"钉钉按钮卡片编码失败: {exc}")
                        return False
                    item["request"] = True
                elif isinstance(button.action, Button.UrlAction):
                    item["url"] = button.action.url
                    item["iosUrl"] = button.action.url
                buttons.append(item)
        if not buttons:
            return False

        access_token = await self.get_access_token()
        if not access_token:
            logger.warning("钉钉按钮卡片发送失败: access_token 为空")
            return False

        card_instance_id = uuid.uuid4().hex
        payload = {
            "cardTemplateId": DINGTALK_BUTTON_CARD_TEMPLATE_ID,
            "outTrackId": card_instance_id,
            "cardData": {
                "cardParamMap": {
                    "flowStatus": "3",
                    "staticMsgContent": content or " ",
                    "sys_full_json_obj": json.dumps(
                        {
                            "order": ["staticMsgContent", "msgButtons"],
                            "msgButtons": buttons,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                }
            },
            "callbackType": "STREAM",
            "imGroupOpenSpaceModel": {"supportForward": True},
            "imRobotOpenSpaceModel": {"supportForward": True},
        }
        if target_type == "group":
            payload["openSpaceId"] = f"dtv1.card//IM_GROUP.{target_id}"
            payload["imGroupOpenDeliverModel"] = {"robotCode": robot_code}
        else:
            payload["openSpaceId"] = f"dtv1.card//IM_ROBOT.{target_id}"
            payload["imRobotOpenDeliverModel"] = {"spaceType": "IM_ROBOT"}

        headers = {
            "Content-Type": "application/json",
            "x-acs-dingtalk-access-token": access_token,
        }
        try:
            async with (
                aiohttp.ClientSession() as session,
                session.post(
                    "https://api.dingtalk.com/v1.0/card/instances/createAndDeliver",
                    headers=headers,
                    json=payload,
                ) as resp,
            ):
                if 200 <= resp.status < 300:
                    return True
                logger.warning(
                    f"钉钉按钮卡片发送失败: {resp.status}, {await resp.text()}"
                )
                return False
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning(f"钉钉按钮卡片发送失败: {exc}")
            return False

    def _safe_remove_file(self, file_path: str | None) -> None:
        if not file_path:
            return
        try:
            p = Path(file_path)
            if p.exists() and p.is_file():
                p.unlink()
        except Exception as e:
            logger.warning(f"清理临时文件失败: {file_path}, {e}")

    async def _prepare_voice_for_dingtalk(self, input_path: str) -> tuple[str, bool]:
        """优先转换为 OGG(Opus)，不可用时回退 AMR。"""
        lower_path = input_path.lower()
        if lower_path.endswith((".amr", ".ogg")):
            return input_path, False

        try:
            converted = await convert_audio_format(input_path, "ogg")
            return converted, converted != input_path
        except Exception as e:
            logger.warning(f"钉钉语音转 OGG 失败，回退 AMR: {e}")
            converted = await convert_audio_format(input_path, "amr")
            return converted, converted != input_path

    async def upload_media(self, file_path: str, media_type: str) -> str:
        media_file_path = Path(file_path)
        access_token = await self.get_access_token()
        if not access_token:
            logger.error("钉钉媒体上传失败: access_token 为空")
            return ""

        form = aiohttp.FormData()
        form.add_field(
            "media",
            media_file_path.read_bytes(),
            filename=media_file_path.name,
            content_type="application/octet-stream",
        )
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"https://oapi.dingtalk.com/media/upload?access_token={access_token}&type={media_type}",
                data=form,
            ) as resp:
                if resp.status != 200:
                    logger.error(
                        f"钉钉媒体上传失败: {resp.status}, {await resp.text()}"
                    )
                    return ""
                data = await resp.json()
                if data.get("errcode") != 0:
                    logger.error(f"钉钉媒体上传失败: {data}")
                    return ""
                return cast(str, data.get("media_id", ""))

    async def upload_image(self, image: Image) -> str:
        image_file_path = await image.convert_to_file_path()
        return await self.upload_media(image_file_path, "image")

    async def _send_message_chain(
        self,
        target_type: Literal["group", "user"],
        target_id: str,
        robot_code: str,
        message_chain: MessageChain,
        at_str: str = "",
    ) -> None:
        async def send_message(msg_key: str, msg_param: dict) -> None:
            if target_type == "group":
                await self._send_group_message(
                    open_conversation_id=target_id,
                    robot_code=robot_code,
                    msg_key=msg_key,
                    msg_param=msg_param,
                )
            else:
                await self._send_private_message(
                    staff_id=target_id,
                    robot_code=robot_code,
                    msg_key=msg_key,
                    msg_param=msg_param,
                )

        action_rows = [
            segment for segment in message_chain.chain if isinstance(segment, ActionRow)
        ]
        if action_rows:
            card_content = "\n".join(
                segment.text.strip()
                for segment in message_chain.chain
                if isinstance(segment, Plain) and segment.text.strip()
            )
            card_content = f"{at_str} {card_content}".strip()
            if not card_content:
                card_content = "\n".join(
                    row.fallback_text for row in action_rows if row.fallback_text
                )
            card_sent = await self._send_button_card(
                target_type=target_type,
                target_id=target_id,
                robot_code=robot_code,
                content=card_content,
                rows=action_rows,
            )
            if not card_sent:
                fallback_parts = [card_content] if card_content else []
                for row in action_rows:
                    for button in row.buttons:
                        if isinstance(button.action, Button.UrlAction):
                            fallback_parts.append(
                                f"[{button.label}]({button.action.url})"
                            )
                        else:
                            fallback_parts.append(f"[{button.label}]")
                fallback_text = "\n".join(fallback_parts)
                if fallback_text:
                    await send_message(
                        msg_key="sampleMarkdown",
                        msg_param={"title": "AstrBot", "text": fallback_text},
                    )

        for segment in message_chain.chain:
            if isinstance(segment, ActionRow):
                continue
            if isinstance(segment, Plain):
                if action_rows:
                    continue
                text = segment.text.strip()
                if not text and not at_str:
                    continue
                text = f"{at_str} {text}".strip()
                if message_chain.use_markdown_ is False:
                    await send_message(
                        msg_key="sampleText",
                        msg_param={"content": text},
                    )
                else:
                    await send_message(
                        msg_key="sampleMarkdown",
                        msg_param={"title": "AstrBot", "text": text},
                    )
            elif isinstance(segment, Image):
                photo_url = segment.file or segment.url or ""
                if photo_url.startswith(("http://", "https://")):
                    pass
                else:
                    photo_url = await self.upload_image(segment)
                if not photo_url:
                    continue
                await send_message(
                    msg_key="sampleImageMsg",
                    msg_param={"photoURL": photo_url},
                )
            elif isinstance(segment, Record):
                converted_audio = None
                try:
                    audio_path = await segment.convert_to_file_path()
                    (
                        audio_path,
                        converted_audio,
                    ) = await self._prepare_voice_for_dingtalk(audio_path)
                    media_id = await self.upload_media(audio_path, "voice")
                    if not media_id:
                        continue
                    duration_ms = await get_media_duration(audio_path)
                    await send_message(
                        msg_key="sampleAudio",
                        msg_param={
                            "mediaId": media_id,
                            "duration": str(duration_ms or 1000),
                        },
                    )
                except Exception as e:
                    logger.warning(f"钉钉语音发送失败: {e}")
                    continue
                finally:
                    if converted_audio:
                        self._safe_remove_file(audio_path)
            elif isinstance(segment, Video):
                converted_video = False
                cover_path = None
                try:
                    source_video_path = await segment.convert_to_file_path()
                    video_path = source_video_path
                    if not video_path.lower().endswith(".mp4"):
                        video_path = await convert_video_format(video_path, "mp4")
                        converted_video = video_path != source_video_path
                    cover_path = await extract_video_cover(video_path)
                    video_media_id = await self.upload_media(video_path, "file")
                    pic_media_id = await self.upload_media(cover_path, "image")
                    if not video_media_id or not pic_media_id:
                        continue
                    duration_ms = await get_media_duration(video_path)
                    duration_sec = max(1, int((duration_ms or 1000) / 1000))
                    await send_message(
                        msg_key="sampleVideo",
                        msg_param={
                            "duration": str(duration_sec),
                            "videoMediaId": video_media_id,
                            "videoType": "mp4",
                            "picMediaId": pic_media_id,
                        },
                    )
                except Exception as e:
                    logger.warning(f"钉钉视频发送失败: {e}")
                    continue
                finally:
                    self._safe_remove_file(cover_path)
                    if converted_video:
                        self._safe_remove_file(video_path)
            elif isinstance(segment, File):
                try:
                    file_path = await segment.get_file()
                    if not file_path:
                        logger.warning("钉钉文件发送失败: 无法解析文件路径")
                        continue
                    media_id = await self.upload_media(file_path, "file")
                    if not media_id:
                        continue
                    file_name = segment.name or Path(file_path).name
                    file_type = Path(file_name).suffix.lstrip(".")
                    await send_message(
                        msg_key="sampleFile",
                        msg_param={
                            "mediaId": media_id,
                            "fileName": file_name,
                            "fileType": file_type,
                        },
                    )
                except Exception as e:
                    logger.warning(f"钉钉文件发送失败: {e}")
                    continue

    async def send_message_chain_to_group(
        self,
        open_conversation_id: str,
        robot_code: str,
        message_chain: MessageChain,
        at_str: str = "",
    ) -> None:
        await self._send_message_chain(
            target_type="group",
            target_id=open_conversation_id,
            robot_code=robot_code,
            message_chain=message_chain,
            at_str=at_str,
        )

    async def send_message_chain_to_user(
        self,
        staff_id: str,
        robot_code: str,
        message_chain: MessageChain,
        at_str: str = "",
    ) -> None:
        await self._send_message_chain(
            target_type="user",
            target_id=staff_id,
            robot_code=robot_code,
            message_chain=message_chain,
            at_str=at_str,
        )

    async def send_message_chain_with_incoming(
        self,
        incoming_message: dingtalk_stream.ChatbotMessage,
        message_chain: MessageChain,
    ) -> None:
        robot_code = self.client_id

        # at_list: list[str] = []
        sender_id = cast(str, incoming_message.sender_id or "")
        sender_staff_id = cast(str, incoming_message.sender_staff_id or "")
        normalized_sender_id = self._id_to_sid(sender_id)
        # 现在用的发消息接口不支持 at
        # for segment in message_chain.chain:
        #     if isinstance(segment, At):
        #         if (
        #             str(segment.qq) in {sender_id, normalized_sender_id}
        #             and sender_staff_id
        #         ):
        #             at_list.append(f"@{sender_staff_id}")
        #         else:
        #             at_list.append(f"@{segment.qq}")
        # at_str = " ".join(at_list)

        if incoming_message.conversation_type == "2":
            await self.send_message_chain_to_group(
                open_conversation_id=cast(str, incoming_message.conversation_id),
                robot_code=robot_code,
                message_chain=message_chain,
                # at_str=at_str,
            )
        else:
            session = MessageSesion(
                platform_name=self.meta().id,
                message_type=MessageType.FRIEND_MESSAGE,
                session_id=normalized_sender_id,
            )
            staff_id = sender_staff_id or await self._get_sender_staff_id(session)
            if not staff_id:
                logger.error("钉钉私聊回复失败: 缺少 sender_staff_id")
                return
            await self.send_message_chain_to_user(
                staff_id=staff_id,
                robot_code=robot_code,
                message_chain=message_chain,
                # at_str=at_str,
            )

    async def create_message_card(
        self,
        message_id: str,
        incoming_message: dingtalk_stream.ChatbotMessage,
    ) -> str:
        """Creates and delivers a DingTalk AI streaming card for an incoming message.

        Args:
            message_id: Incoming message identifier (kept for caller compatibility).
            incoming_message: Original DingTalk chatbot message.

        Returns:
            Unique card session token, or an empty string if creation failed.
        """
        if not self.card_template_id:
            return ""

        try:
            card_replier = dingtalk_stream.AICardReplier(
                self.client_,
                incoming_message,
            )
            card_instance_id = await card_replier.async_create_and_deliver_card(
                self.card_template_id,
                {self.card_content_key: ""},
            )
        except AttributeError as e:
            logger.error(
                "DingTalk streaming card creation failed: dingtalk_stream does not support AICardReplier: %s",
                e,
            )
            return ""
        except Exception as e:
            logger.error("DingTalk streaming card creation failed: %s", e)
            return ""

        if not card_instance_id:
            logger.error(
                "DingTalk streaming card creation failed: empty card_instance_id"
            )
            return ""

        # Use the unique card_instance_id as the session key so multiple cards
        # triggered by the same incoming message_id never overwrite each other.
        card_token = card_instance_id
        self._card_sessions[card_token] = card_instance_id
        return card_token

    async def send_card_message(
        self,
        card_token: str,
        content: str,
        is_final: bool,
    ) -> bool:
        """Updates a streaming DingTalk AI card with accumulated content.

        Args:
            card_token: Card session token returned by create_message_card.
            content: Full accumulated text content to render.
            is_final: Whether this is the final update that finishes the card.

        Returns:
            True if the update succeeded, False otherwise.
        """
        card_instance_id = self._card_sessions.get(card_token)
        if not card_instance_id:
            return False

        succeeded = False
        try:
            access_token = await self.get_access_token()
            if not access_token:
                logger.error(
                    "DingTalk streaming card update failed: empty access_token"
                )
                return False
            async with aiohttp.ClientSession() as http_session:
                succeeded = await self._put_card_streaming_content(
                    http_session=http_session,
                    access_token=access_token,
                    out_track_id=card_instance_id,
                    content=content,
                    is_final=is_final,
                )
        except Exception as e:
            logger.error("DingTalk streaming card update failed: %s", e)
            return False
        finally:
            if is_final and succeeded:
                self._card_sessions.pop(card_token, None)
        return succeeded

    async def mark_message_card_failed(
        self,
        card_token: str,
        content: str,
    ) -> bool:
        """Marks an AI card as FAILED and removes its tracked session.

        Args:
            card_token: Card session token to mark failed and clean up.
            content: Fallback notice text displayed inside the failed card.

        Returns:
            True if the DingTalk API accepted the status update, False otherwise.
        """
        card_instance_id = self._card_sessions.pop(card_token, None)
        if not card_instance_id:
            return False

        try:
            access_token = await self.get_access_token()
            if not access_token:
                logger.error(
                    "DingTalk streaming card failure-status update failed: empty access_token"
                )
                return False

            payload = {
                "outTrackId": card_instance_id,
                "cardData": {
                    "cardParamMap": {
                        self.card_content_key: content,
                        "flowStatus": dingtalk_stream.AICardStatus.FAILED.value,
                    },
                },
            }
            headers = {
                "Content-Type": "application/json",
                "x-acs-dingtalk-access-token": access_token,
            }
            async with (
                aiohttp.ClientSession() as http_session,
                http_session.put(
                    "https://api.dingtalk.com/v1.0/card/instances",
                    headers=headers,
                    json=payload,
                    timeout=DINGTALK_CARD_REQUEST_TIMEOUT,
                ) as resp,
            ):
                resp_text = await resp.text()
                if resp.status != 200:
                    logger.error(
                        "DingTalk streaming card failure-status update failed: %s, %s",
                        resp.status,
                        resp_text,
                    )
                    return False
        except Exception as e:
            logger.error(
                "DingTalk streaming card failure-status update exception: %s", e
            )
            return False
        return True

    def create_event(self, message: AstrBotMessage) -> DingtalkMessageEvent:
        """Creates a Dingtalk message event.

        Args:
            message: AstrBot message object to wrap.

        Returns:
            Created Dingtalk message event.
        """
        return DingtalkMessageEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            client=self.client,
            adapter=self,
        )

    async def handle_msg(self, abm: AstrBotMessage) -> None:
        self.commit_event(self.create_event(abm))

    async def run(self) -> None:
        # await self.client_.start()
        # 钉钉的 SDK 并没有实现真正的异步，start() 里面有堵塞方法。
        # SDK 内部已有 while True 重连循环，但需要监控 task 状态，
        # 如果 task 意外退出则重新启动。

        def start_client(loop: asyncio.AbstractEventLoop) -> None:
            retry_count = 0

            def handle_retry(error_msg: str, run_seconds: float) -> None:
                nonlocal retry_count
                logger.error(error_msg)
                if run_seconds >= DINGTALK_RECONNECT_STABLE_SECONDS:
                    retry_count = 0
                retry_count += 1
                delay = _dingtalk_reconnect_delay(retry_count)
                logger.info(
                    f"钉钉适配器将在 {delay} 秒后重连 (第 {retry_count} 次)...",
                )
                self._terminated_event.wait(delay)

            while not self._terminated_event.is_set():
                task = None
                should_cancel_task = False
                start_time = time.monotonic()
                try:
                    self._shutdown_event.clear()
                    if self._terminated_event.is_set():
                        return
                    task = asyncio.run_coroutine_threadsafe(self.client_.start(), loop)
                    # 当 task 完成时唤醒线程（无论是正常退出还是异常退出）
                    task.add_done_callback(lambda _: self._shutdown_event.set())
                    if self._terminated_event.is_set():
                        should_cancel_task = True
                        self._shutdown_event.set()
                    self._shutdown_event.wait()
                    if self._terminated_event.is_set():
                        return
                    if task.done():
                        try:
                            exc = task.exception()
                        except (asyncio.CancelledError, FutureCancelledError):
                            logger.info("钉钉适配器 task 已取消")
                            return
                        if exc:
                            if "Graceful shutdown" in str(exc):
                                logger.info("钉钉适配器已被关闭")
                                return
                            should_cancel_task = True
                            handle_retry(
                                f"钉钉 SDK task 异常退出: {exc}",
                                time.monotonic() - start_time,
                            )
                            continue
                    # task 仍在运行，shutdown_event 被设置（正常关闭）
                    return
                except Exception as e:
                    if "Graceful shutdown" in str(e):
                        logger.info("钉钉适配器已被关闭")
                        return
                    should_cancel_task = True
                    handle_retry(
                        f"钉钉机器人启动失败: {e}",
                        time.monotonic() - start_time,
                    )
                    continue
                finally:
                    # 仅在重试/失败路径取消 task，正常关闭不取消
                    if task is not None and not task.done() and should_cancel_task:
                        task.cancel()

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, start_client, loop)

    async def terminate(self) -> None:
        def monkey_patch_close() -> NoReturn:
            raise KeyboardInterrupt("Graceful shutdown")

        self._terminated_event.set()
        self._shutdown_event.set()
        if self.client_.websocket is not None:
            self.client_.open_connection = monkey_patch_close
            await self.client_.websocket.close(code=1000, reason="Graceful shutdown")

    def get_client(self):
        return self.client


def _safe_float(value: object, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default
