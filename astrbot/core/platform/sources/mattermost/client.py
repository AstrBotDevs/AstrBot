import asyncio
import json
import mimetypes
from pathlib import Path
from typing import Any

import aiohttp

from astrbot.api import logger
from astrbot.api.event import MessageChain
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
from astrbot.core.platform.button_interaction import encode_button_callback
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from astrbot.core.utils.media_utils import MediaResolver, detect_image_mime_type_async


class MattermostClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        action_callback_url: str = "",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.action_callback_url = action_callback_url
        self._session: aiohttp.ClientSession | None = None

    async def ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def get_json(self, path: str) -> dict[str, Any]:
        session = await self.ensure_session()
        url = f"{self.base_url}/api/v4/{path.lstrip('/')}"
        async with session.get(url, headers=self._headers()) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost GET {path} failed: {resp.status} {body}"
                )
            data = await resp.json()
            if not isinstance(data, dict):
                raise RuntimeError(f"Mattermost GET {path} returned non-object JSON")
            return data

    async def post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self.ensure_session()
        url = f"{self.base_url}/api/v4/{path.lstrip('/')}"
        async with session.post(url, headers=self._headers(), json=payload) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost POST {path} failed: {resp.status} {body}"
                )
            data = await resp.json()
            if not isinstance(data, dict):
                raise RuntimeError(f"Mattermost POST {path} returned non-object JSON")
            return data

    async def get_me(self) -> dict[str, Any]:
        return await self.get_json("users/me")

    async def get_channel(self, channel_id: str) -> dict[str, Any]:
        return await self.get_json(f"channels/{channel_id}")

    async def get_channel_stats(self, channel_id: str) -> dict[str, Any]:
        """Gets aggregate statistics for a channel.

        Args:
            channel_id: Mattermost channel identifier.

        Returns:
            Channel statistics returned by Mattermost.
        """
        return await self.get_json(f"channels/{channel_id}/stats")

    async def get_channel_members(
        self,
        channel_id: str,
        *,
        page: int,
        per_page: int,
    ) -> list[dict[str, Any]]:
        """Gets one page of channel membership records.

        Args:
            channel_id: Mattermost channel identifier.
            page: Zero-based page index.
            per_page: Maximum records requested per page.

        Returns:
            Channel membership records for the requested page.

        Raises:
            RuntimeError: If Mattermost rejects the request or returns invalid JSON.
        """
        session = await self.ensure_session()
        path = f"channels/{channel_id}/members"
        url = f"{self.base_url}/api/v4/{path}"
        async with session.get(
            url,
            headers=self._headers(),
            params={"page": page, "per_page": per_page},
        ) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost GET {path} failed: {resp.status} {body}"
                )
            data = await resp.json()
            if not isinstance(data, list):
                raise RuntimeError(f"Mattermost GET {path} returned non-list JSON")
            return [item for item in data if isinstance(item, dict)]

    async def get_users_by_ids(
        self,
        user_ids: list[str],
    ) -> list[dict[str, Any]]:
        """Gets user profiles in one Mattermost batch request.

        Args:
            user_ids: Mattermost user identifiers to resolve.

        Returns:
            User profiles visible to the bot.

        Raises:
            RuntimeError: If Mattermost rejects the request or returns invalid JSON.
        """
        session = await self.ensure_session()
        path = "users/ids"
        url = f"{self.base_url}/api/v4/{path}"
        async with session.post(url, headers=self._headers(), json=user_ids) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost POST {path} failed: {resp.status} {body}"
                )
            data = await resp.json()
            if not isinstance(data, list):
                raise RuntimeError(f"Mattermost POST {path} returned non-list JSON")
            return [item for item in data if isinstance(item, dict)]

    async def get_file_info(self, file_id: str) -> dict[str, Any]:
        return await self.get_json(f"files/{file_id}/info")

    async def download_file(self, file_id: str) -> bytes:
        session = await self.ensure_session()
        url = f"{self.base_url}/api/v4/files/{file_id}"
        async with session.get(url, headers=self._auth_headers()) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost download file {file_id} failed: {resp.status} {body}"
                )
            return await resp.read()

    async def upload_file(
        self,
        channel_id: str,
        file_bytes: bytes,
        filename: str,
        content_type: str,
    ) -> str:
        session = await self.ensure_session()
        url = f"{self.base_url}/api/v4/files"
        form = aiohttp.FormData()
        form.add_field("channel_id", channel_id)
        form.add_field(
            "files",
            file_bytes,
            filename=filename,
            content_type=content_type,
        )
        async with session.post(url, headers=self._auth_headers(), data=form) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(
                    f"Mattermost upload file failed: {resp.status} {body}"
                )
            data = await resp.json()
            file_infos = data.get("file_infos", [])
            if not file_infos:
                raise RuntimeError("Mattermost upload file returned no file_infos")
            file_id = file_infos[0].get("id", "")
            if not file_id:
                raise RuntimeError("Mattermost upload file returned empty file id")
            return str(file_id)

    async def create_post(
        self,
        channel_id: str,
        message: str,
        *,
        file_ids: list[str] | None = None,
        root_id: str | None = None,
        props: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel_id": channel_id,
            "message": message,
        }
        if file_ids:
            payload["file_ids"] = file_ids
        if root_id:
            payload["root_id"] = root_id
        if props:
            payload["props"] = props
        return await self.post_json("posts", payload)

    async def ws_connect(self) -> aiohttp.ClientWebSocketResponse:
        session = await self.ensure_session()
        ws_url = self.base_url.replace("https://", "wss://", 1).replace(
            "http://", "ws://", 1
        )
        ws_url = f"{ws_url}/api/v4/websocket"
        return await session.ws_connect(ws_url, heartbeat=30.0)

    async def send_message_chain(
        self,
        channel_id: str,
        message_chain: MessageChain,
    ) -> dict[str, Any]:
        text_parts: list[str] = []
        file_ids: list[str] = []
        attachments: list[dict[str, Any]] = []
        root_id: str | None = None

        for row_index, segment in enumerate(message_chain.chain):
            if isinstance(segment, Plain):
                text_parts.append(segment.text)
            elif isinstance(segment, At):
                mention_name = str(segment.name or segment.qq or "").strip()
                if mention_name:
                    text_parts.append(f"@{mention_name}")
            elif isinstance(segment, Reply):
                if segment.id:
                    # Mattermost only accepts an existing thread root as root_id,
                    # so resolve replies inside a thread to their root and post
                    # unthreaded when the replied post cannot be resolved.
                    try:
                        replied_post = await self.get_json(f"posts/{segment.id}")
                        root_id = str(replied_post.get("root_id") or segment.id)
                    except Exception as exc:
                        root_id = None
                        logger.warning(
                            "Mattermost could not resolve thread root for post %s: %s",
                            segment.id,
                            exc,
                        )
            elif isinstance(segment, Image):
                path = await segment.convert_to_file_path()
                file_path = Path(path)
                file_bytes = await asyncio.to_thread(file_path.read_bytes)
                mime_type = (
                    await detect_image_mime_type_async(
                        file_bytes,
                        default_mime_type=None,
                    )
                    or mimetypes.guess_type(file_path.name)[0]
                )
                file_ids.append(
                    await self.upload_file(
                        channel_id,
                        file_bytes,
                        file_path.name,
                        mime_type or "image/jpeg",
                    )
                )
            elif isinstance(segment, (File, Record, Video)):
                if isinstance(segment, File):
                    path = await segment.get_file()
                    filename = segment.name or Path(path).name
                else:
                    path = await segment.convert_to_file_path()
                    filename = Path(path).name
                file_path = Path(path)
                file_bytes = await asyncio.to_thread(file_path.read_bytes)
                file_ids.append(
                    await self.upload_file(
                        channel_id,
                        file_bytes,
                        filename,
                        mimetypes.guess_type(filename)[0] or "application/octet-stream",
                    )
                )
            elif isinstance(segment, ActionRow):
                attachments.append(
                    await asyncio.to_thread(
                        self._build_action_row_attachment, segment, row_index
                    )
                )
            else:
                logger.debug(
                    "Mattermost send_message_chain skipped unsupported segment: %s",
                    segment.type,
                )

        return await self.create_post(
            channel_id,
            "".join(text_parts).strip(),
            file_ids=file_ids or None,
            root_id=root_id,
            props={"attachments": attachments} if attachments else None,
        )

    def _build_action_row_attachment(
        self,
        row: ActionRow,
        row_index: int,
    ) -> dict[str, Any]:
        """Map one portable action row to a Mattermost attachment.

        Args:
            row: Portable button row to render.
            row_index: Component index used to produce unique native action IDs.

        Returns:
            Mattermost message attachment containing actions and link fallbacks.
        """
        actions: list[dict[str, Any]] = []
        link_parts: list[str] = []
        unavailable_callbacks: list[str] = []
        for button_index, button in enumerate(row.buttons):
            if isinstance(button.action, Button.UrlAction):
                link_parts.append(f"[{button.label}]({button.action.url})")
                continue
            if not isinstance(button.action, Button.CallbackAction):
                continue
            if not self.action_callback_url:
                unavailable_callbacks.append(button.label)
                continue
            actions.append(
                {
                    "id": f"astrbot{row_index}b{button_index}",
                    "type": "button",
                    "name": button.label,
                    "style": button.style.value,
                    "integration": {
                        "url": self.action_callback_url,
                        "context": {
                            "astrbot_callback": encode_button_callback(
                                button.id,
                                button.action.data,
                                expires_at=row.action_expires_at,
                            ),
                        },
                    },
                }
            )

        fallback = row.fallback_text or " / ".join(
            button.label for button in row.buttons
        )
        attachment: dict[str, Any] = {"fallback": fallback}
        attachment_text: list[str] = []
        if row.fallback_text:
            attachment_text.append(row.fallback_text)
        if link_parts:
            attachment_text.append(" · ".join(link_parts))
        if unavailable_callbacks:
            attachment_text.append(" / ".join(unavailable_callbacks))
            logger.warning(
                "Mattermost callback buttons require callback_api_base and "
                "webhook_uuid; rendered labels as fallback text."
            )
        if attachment_text:
            attachment["text"] = "\n".join(attachment_text)
        if actions:
            attachment["actions"] = actions
        return attachment

    async def parse_post_attachments(
        self,
        file_ids: list[str],
    ) -> tuple[list[Any], list[str]]:
        components: list[Any] = []
        temp_paths: list[str] = []

        for file_id in file_ids:
            try:
                info = await self.get_file_info(file_id)
                file_bytes = await self.download_file(file_id)
            except Exception as exc:
                logger.warning(
                    "Mattermost fetch attachment failed %s: %s", file_id, exc
                )
                continue

            filename = str(info.get("name") or f"file_{file_id}")
            mime_type = str(info.get("mime_type") or "application/octet-stream")
            suffix = Path(filename).suffix
            file_path = Path(get_astrbot_temp_path()) / f"mattermost_{file_id}{suffix}"
            try:
                await asyncio.to_thread(file_path.write_bytes, file_bytes)
            except OSError as exc:
                logger.warning(
                    "Mattermost write attachment failed %s -> %s: %s",
                    file_id,
                    file_path,
                    exc,
                )
                continue
            temp_paths.append(str(file_path))

            if mime_type.startswith("image/"):
                components.append(Image.fromFileSystem(str(file_path)))
            elif mime_type.startswith("audio/"):
                path_wav = await MediaResolver(
                    str(file_path),
                    media_type="audio",
                    default_suffix=".wav",
                ).to_path(target_format="wav")
                components.append(Record(file=path_wav, url=path_wav))
            elif mime_type.startswith("video/"):
                components.append(Video.fromFileSystem(str(file_path)))
            else:
                components.append(File(name=filename, file=str(file_path)))

        return components, temp_paths

    @staticmethod
    def parse_websocket_post(raw_post: str) -> dict[str, Any] | None:
        try:
            parsed = json.loads(raw_post)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, dict):
            return None
        return parsed
