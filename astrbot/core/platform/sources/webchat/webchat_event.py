import asyncio
import base64
import json
import os
import shutil
from pathlib import Path, PurePosixPath

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import (
    ActionRow,
    Button,
    File,
    Image,
    InteractiveView,
    Json,
    Plain,
    Record,
)
from astrbot.core.platform.button_interaction import encode_button_callback_async
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.datetime_utils import generate_timestamp_id
from astrbot.core.utils.media_utils import (
    MEDIA_MIME_EXTENSIONS,
    detect_audio_mime_type,
    detect_image_mime_type_async,
)

from .message_parts_helper import serialize_webchat_view
from .webchat_queue_mgr import webchat_queue_mgr

attachments_dir = os.path.join(get_astrbot_data_path(), "attachments")


class WebChatMessageEvent(AstrMessageEvent):
    def __init__(self, message_str, message_obj, platform_meta, session_id) -> None:
        super().__init__(message_str, message_obj, platform_meta, session_id)
        os.makedirs(attachments_dir, exist_ok=True)

    def discard_before_pipeline(
        self, reason: str, *, status: str = "discarded", error: str | None = None
    ) -> None:
        """Finalize dropped ingress and release its waiting response consumer."""
        super().discard_before_pipeline(reason, status=status, error=error)
        request_id = str(self.message_obj.message_id)
        queue = webchat_queue_mgr.back_queues.get(request_id)
        if queue is None:
            return
        frame = {"message_id": request_id, "streaming": False}
        if status != "cancelled" and queue.qsize() + 1 < queue.maxsize:
            queue.put_nowait(
                {
                    **frame,
                    "type": "error",
                    "data": {
                        "code": reason,
                        "message": "The message could not be processed.",
                    },
                }
            )
        if queue.full():
            queue.get_nowait()
            queue.task_done()
        queue.put_nowait({**frame, "type": "end", "data": ""})

    @staticmethod
    async def _send(
        message_id: str,
        message: MessageChain | None,
        session_id: str,
        streaming: bool = False,
        emit_complete: bool = False,
        *,
        history_platform_id: str = "webchat",
    ) -> str | None:
        request_id = str(message_id)
        if not message:
            await webchat_queue_mgr.put_back_queue(
                request_id,
                {
                    "type": "end",
                    "data": "",
                    "streaming": False,
                    "message_id": message_id,
                },  # end means this request is finished
            )
            return

        data = ""
        for comp in message.chain:
            if isinstance(comp, Plain):
                data = comp.text
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": "plain",
                        "data": data,
                        "streaming": streaming,
                        "chain_type": message.type,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, InteractiveView):
                part = await serialize_webchat_view(
                    comp, session_id, history_platform_id
                )
                part_type = part.pop("type")
                if part_type == "plain":
                    data = part["text"]
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": part_type,
                        "data": part if part_type == "view" else data,
                        "streaming": streaming,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, Json):
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": {
                            "chatui_error": "error",
                            "ui_action_result": "ui_action_result",
                        }.get(message.type, "plain"),
                        "data": comp.data
                        if message.type in {"ui_action_result", "chatui_error"}
                        else json.dumps(comp.data, ensure_ascii=False),
                        "streaming": streaming,
                        "chain_type": message.type,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, ActionRow):
                row_data = comp.toDict()["data"]
                for button, serialized_button in zip(
                    comp.buttons,
                    row_data["buttons"],
                    strict=True,
                ):
                    if isinstance(button.action, Button.CallbackAction):
                        serialized_button["action"][
                            "callback_data"
                        ] = await encode_button_callback_async(
                            button.id,
                            button.action.data,
                            expires_at=comp.action_expires_at,
                        )
                        serialized_button["action"].pop("data", None)
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": "actionrow",
                        "data": row_data,
                        "streaming": streaming,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, Image):
                # save image to local
                image_base64 = await comp.convert_to_base64()
                image_bytes = base64.b64decode(image_base64)
                mime_type = await detect_image_mime_type_async(
                    image_bytes,
                    default_mime_type=None,
                )
                suffix = MEDIA_MIME_EXTENSIONS.get(mime_type or "", ".jpg")
                filename = f"{generate_timestamp_id()}{suffix}"
                path = os.path.join(attachments_dir, filename)
                await asyncio.to_thread(Path(path).write_bytes, image_bytes)
                data = f"[IMAGE]{filename}"
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": "image",
                        "data": data,
                        "streaming": streaming,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, Record):
                # save record to local
                record_base64 = await comp.convert_to_base64()
                record_bytes = base64.b64decode(record_base64)
                # The payload keeps its original container (MP3 passthrough), so
                # derive the extension from the real bytes; the dashboard serves
                # the file with a Content-Type matching that extension.
                record_mime_type = detect_audio_mime_type(record_bytes)
                suffix = MEDIA_MIME_EXTENSIONS.get(record_mime_type, ".mp3")
                filename = f"{generate_timestamp_id()}{suffix}"
                path = os.path.join(attachments_dir, filename)
                await asyncio.to_thread(Path(path).write_bytes, record_bytes)
                data = f"[RECORD]{filename}"
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": "record",
                        "data": data,
                        "streaming": streaming,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            elif isinstance(comp, File):
                # save file to local
                file_path = await comp.get_file()
                raw_original_name = comp.name or os.path.basename(file_path)
                original_name = (
                    PurePosixPath(str(raw_original_name).replace("\\", "/"))
                    .name.replace("\x00", "")
                    .strip()
                )
                if original_name in {"", ".", ".."}:
                    original_name = os.path.basename(file_path) or "file"
                ext = os.path.splitext(original_name)[1] or ""
                filename = f"{generate_timestamp_id()}{ext}"
                dest_path = os.path.join(attachments_dir, filename)
                shutil.copy2(file_path, dest_path)
                data = f"[FILE]{filename}|{original_name}"
                accepted = await webchat_queue_mgr.put_back_queue(
                    request_id,
                    {
                        "type": "file",
                        "data": data,
                        "streaming": streaming,
                        "message_id": message_id,
                    },
                )
                if not accepted:
                    return None
            else:
                logger.debug(f"webchat 忽略: {comp.type}")

        if emit_complete:
            await webchat_queue_mgr.put_back_queue(
                request_id,
                {
                    "type": "complete",
                    "data": data,
                    "streaming": streaming,
                    "chain_type": message.type,
                    "message_id": message_id,
                },
            )

        return data

    async def send(self, message: MessageChain | None) -> None:
        message_id = self.message_obj.message_id
        session_id = self.get_extra("view_session_id", self.session_id)
        reasoning = self._extras.pop("_webchat_pending_reasoning", None)
        if message is not None and reasoning:
            await self._send(
                message_id,
                MessageChain(type="reasoning").message(reasoning),
                session_id,
            )
        follow_up_capture = self.get_extra("_follow_up_captured")
        if message is None and isinstance(follow_up_capture, dict):
            request_id = str(message_id)
            await webchat_queue_mgr.put_back_queue(
                request_id,
                {
                    "type": "follow_up_captured",
                    "data": follow_up_capture,
                    "streaming": False,
                    "message_id": message_id,
                },
            )
        await WebChatMessageEvent._send(
            message_id,
            message,
            session_id=session_id,
            history_platform_id=self.get_extra("view_history_platform_id", "webchat"),
        )
        await super().send(message if message is not None else MessageChain([]))

    async def send_typing(self) -> None:
        """Emit a run-start signal before an independent LLM request."""
        message_id = self.message_obj.message_id
        request_id = str(message_id)
        await webchat_queue_mgr.put_back_queue(
            request_id,
            {
                "type": "run_started",
                "data": {"run_id": request_id},
                "streaming": False,
                "message_id": message_id,
            },
        )

    async def send_streaming(self, generator, use_fallback: bool = False) -> None:
        final_data = ""
        reasoning_content = ""
        message_id = self.message_obj.message_id
        request_id = str(message_id)
        async for chain in generator:
            # 处理音频流（Live Mode）
            if chain.type == "audio_chunk":
                # 音频流数据，直接发送
                audio_b64 = ""
                text = None

                if chain.chain and isinstance(chain.chain[0], Plain):
                    audio_b64 = chain.chain[0].text

                if len(chain.chain) > 1 and isinstance(chain.chain[1], Json):
                    text = chain.chain[1].data.get("text")

                payload = {
                    "type": "audio_chunk",
                    "data": audio_b64,
                    "streaming": True,
                    "message_id": message_id,
                }
                if text:
                    payload["text"] = text

                accepted = await webchat_queue_mgr.put_back_queue(request_id, payload)
                if not accepted:
                    return
                continue

            # if chain.type == "break" and final_data:
            #     # 分割符
            #     await web_chat_back_queue.put(
            #         {
            #             "type": "break",  # break means a segment end
            #             "data": final_data,
            #             "streaming": True,
            #         },
            #     )
            #     final_data = ""
            #     continue

            r = await WebChatMessageEvent._send(
                message_id=message_id,
                message=chain,
                session_id=self.get_extra("view_session_id", self.session_id),
                streaming=True,
                history_platform_id=self.get_extra(
                    "view_history_platform_id", "webchat"
                ),
            )
            if not r:
                continue
            if chain.type == "reasoning":
                reasoning_content += chain.get_plain_text()
            else:
                final_data += r

        await webchat_queue_mgr.put_back_queue(
            request_id,
            {
                "type": "complete",  # complete means we return the final result
                "data": final_data,
                "reasoning": reasoning_content,
                "streaming": True,
                "message_id": message_id,
            },
        )
        await super().send_streaming(generator, use_fallback)
