import asyncio
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from wechatpy.enterprise import WeChatClient
from wechatpy.exceptions import WeChatClientException

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import (
    ActionRow,
    Button,
    File,
    Image,
    Plain,
    Record,
    Video,
)
from astrbot.api.platform import AstrBotMessage, PlatformMetadata
from astrbot.core.platform.button_interaction import encode_button_callback_async
from astrbot.core.utils.media_utils import convert_audio_to_amr

from .wecom_kf_message import WeChatKFMessage

_BUTTON_STYLES = {
    Button.Style.DEFAULT: 1,
    Button.Style.PRIMARY: 2,
    Button.Style.DANGER: 3,
    Button.Style.SUCCESS: 4,
}


class WecomPlatformEvent(AstrMessageEvent):
    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        client: WeChatClient,
        *,
        run_api: Callable[..., Awaitable[Any]] = asyncio.to_thread,
    ) -> None:
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.client = client
        self._run_api = run_api

    @staticmethod
    async def send_with_client(
        client: WeChatClient,
        message: MessageChain,
        user_name: str,
    ) -> None:
        pass

    async def split_plain(self, plain: str) -> list[str]:
        """Split text at the last sentence boundary within each 2048-character window.

        Args:
            plain: Outgoing text.

        Returns:
            Ordered chunks retaining all punctuation and whitespace.
        """
        chunks = []
        start = 0
        while len(plain) - start > 2048:
            end = start + 2048
            for pos in range(end, start, -1):
                if plain[pos - 1] in "。！？.!?\n;；":
                    end = pos
                    break
            chunks.append(plain[start:end])
            start = end
        chunks.append(plain[start:])
        return chunks

    def _upload_media(self, kind: str, path: Path, temporary: bool) -> str:
        # Keep the stream open in the worker even if the awaiting task is cancelled.
        try:
            with path.open("rb") as stream:
                return self.client.media.upload(kind, stream)["media_id"]
        finally:
            if temporary:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Failed to remove temporary WeCom audio: %s", exc)

    async def send(self, message: MessageChain) -> None:
        """Send an application or customer service reply on the adapter's executor.

        Args:
            message: Ordered components to send to the current conversation.
        """
        kf = getattr(self.client, "kf_message", None)
        if kf is not None:
            if not isinstance(kf, WeChatKFMessage):
                logger.warning("Invalid WeChat KF message client.")
                return
            api = kf
            destination = (self.get_sender_id(), self.get_self_id())
        else:
            api = self.client.message
            destination = (self.message_obj.self_id, self.message_obj.session_id)

        for comp in message.chain:
            if isinstance(comp, Plain):
                for chunk in await self.split_plain(comp.text):
                    try:
                        await self._run_api(api.send_text, *destination, chunk)
                    except WeChatClientException as exc:
                        if kf is None or exc.errcode != 40096:
                            raise
                        logger.warning(
                            "Invalid KF user ID, falling back to the application API."
                        )
                        await self._run_api(
                            self.client.message.send_text,
                            self.get_self_id(),
                            self.get_sender_id(),
                            chunk,
                        )
                    await asyncio.sleep(0.5)
            elif isinstance(comp, (Image, Record, File, Video)):
                temporary = False
                if isinstance(comp, Record):
                    original = await comp.convert_to_file_path()
                    path = Path(await convert_audio_to_amr(original))
                    temporary = path != Path(original)
                    kind, label, send_media = "voice", "语音", api.send_voice
                elif isinstance(comp, File):
                    path = Path(await comp.get_file())
                    kind, label, send_media = "file", "文件", api.send_file
                else:
                    path = Path(await comp.convert_to_file_path())
                    if isinstance(comp, Image):
                        kind, label, send_media = "image", "图片", api.send_image
                    else:
                        kind, label, send_media = "video", "视频", api.send_video

                try:
                    media_id = await self._run_api(
                        self._upload_media, kind, path, temporary
                    )
                except Exception as exc:
                    logger.error("WeCom %s upload failed: %s", kind, type(exc).__name__)
                    platform = "微信客服" if kf is not None else "企业微信"
                    await self.send(
                        MessageChain().message(f"{platform}上传{label}失败。")
                    )
                    return
                await self._run_api(send_media, *destination, media_id)
            elif isinstance(comp, ActionRow):
                if not comp.buttons:
                    continue
                if kf is None and len(comp.buttons) > 6:
                    raise ValueError("WeCom template cards support at most 6 buttons.")

                buttons = []
                for button in comp.buttons:
                    action = button.action
                    if isinstance(action, Button.CallbackAction):
                        key = await encode_button_callback_async(
                            button.id, action.data, expires_at=comp.action_expires_at
                        )
                        if kf is None:
                            item = {"type": 0, "key": key}
                        else:
                            if len(key.encode()) > 64:
                                raise ValueError(
                                    "WeCom customer-service callback IDs cannot exceed 64 bytes."
                                )
                            click = {"id": key, "content": button.label}
                            item = {"type": "click", "click": click}
                    elif kf is None:
                        item = {"type": 1, "url": action.url}
                    else:
                        view = {"url": action.url, "content": button.label}
                        item = {"type": "view", "view": view}
                    if kf is None:
                        item.update(
                            text=button.label, style=_BUTTON_STYLES[button.style]
                        )
                    buttons.append(item)

                if kf is not None:
                    await self._run_api(
                        kf.send_msgmenu,
                        *destination,
                        comp.fallback_text or "",
                        buttons,
                        "",
                    )
                else:
                    card = {
                        "card_type": "button_interaction",
                        "main_title": {"title": comp.fallback_text or "请选择操作"},
                        "button_list": buttons,
                        "task_id": f"astrbot_{uuid.uuid4().hex}",
                    }
                    await self._run_api(
                        self.client.message.send,
                        *destination,
                        msg={"msgtype": "template_card", "template_card": card},
                    )
            else:
                logger.warning("Unsupported WeCom component: %s", comp.type)

        await super().send(message)

    async def send_streaming(self, generator, use_fallback: bool = False):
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
