"""QQ Official C2C full-text replacement replies."""

import asyncio
import time
from collections.abc import Iterator

from qqbot import Client, ProtocolError
from qqbot.types import StreamState

from astrbot.api import logger


class QQOfficialReplaceStream:
    """One C2C reply with a single writer and at most one pending replacement."""

    def __init__(
        self,
        bot: Client,
        openid: str,
        msg_id: str,
        *,
        reply_numbers: Iterator[int],
        expires_at: float,
    ) -> None:
        self._bot = bot
        self._openid = openid
        self._msg_id = msg_id
        self._reply_numbers = reply_numbers
        self._msg_seq: int | None = None
        self._expires_at = expires_at
        self._stream_id: str | None = None
        self._index = 0
        self._next_send = 0.0
        self._text = ""
        self._sent = ""
        self._closing = False
        self._writer: asyncio.Task[None] | None = None
        self._error: Exception | None = None

    async def update(self, text: str) -> None:
        """Queue a complete replacement, ignoring updates after finish.

        Args:
            text: Full text to display. Rapid updates replace pending text.

        Raises:
            ValueError: The replacement is empty.
            TimeoutError: The reply window has expired.
            Exception: A previous background send failed.
        """
        if self._closing:
            return
        writer = self._queue(text, final=False)
        # Do not expose the stream to the plugin until QQ assigns its ID.
        if not self._index:
            await writer
            if self._error:
                raise self._error

    async def finish(self, text: str | None = None) -> None:
        """Send one closing frame and wait for delivery, even on repeated calls.

        Args:
            text: Final full text. Omit to retain the latest queued text.

        Raises:
            ValueError: The final text is empty.
            TimeoutError: The reply window has expired.
            Exception: Delivery of a pending or final frame failed.
        """
        writer = self._queue(self._text if text is None else text, final=True)
        await asyncio.shield(writer)
        if self._error:
            raise self._error

    def _queue(self, text: str, *, final: bool) -> asyncio.Task[None]:
        if self._error:
            raise self._error
        if self._closing and self._writer is not None:
            return self._writer
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Expected non-empty C2C stream text")
        if time.time() >= self._expires_at:
            raise TimeoutError("QQ C2C reply window expired")

        # Reserve one reply number only after validation, before yielding control.
        if self._msg_seq is None:
            self._msg_seq = next(self._reply_numbers)
        self._text = text
        self._closing = final
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._flush())
        return self._writer

    async def _flush(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self._closing or self._sent != self._text:
                delay = self._next_send - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                if time.time() >= self._expires_at:
                    raise TimeoutError("QQ C2C reply window expired")

                # Snapshot after throttling. A finish during the request must
                # still send a separate closing frame with the latest full text.
                text, final = self._text, self._closing
                if not final and text == self._sent:
                    return
                receipt = await self._bot.messages.send_stream(
                    self._openid,
                    text,
                    index=self._index,
                    input_mode="replace",
                    input_state=StreamState.FINISHED
                    if final
                    else StreamState.GENERATING,
                    content_type="markdown",
                    stream_msg_id=self._stream_id,
                    msg_id=self._msg_id,
                    msg_seq=self._msg_seq,
                )
                if not self._index:
                    self._stream_id = receipt.get("id")
                    if not isinstance(self._stream_id, str) or not self._stream_id:
                        raise ProtocolError("QQ C2C stream response missing ID")
                self._index += 1
                self._sent = text
                self._next_send = loop.time() + 0.5
                if final:
                    return
        except Exception as exc:
            # Never retry an ambiguous delivery as a new message.
            self._error = exc
            logger.warning("QQ C2C replacement stream stopped: %s", exc)
