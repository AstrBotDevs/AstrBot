import asyncio
from collections.abc import Awaitable, Callable
from weakref import WeakKeyDictionary, WeakSet

from astrbot import logger


class WebChatQueueMgr:
    def __init__(self, queue_maxsize: int = 128, back_queue_maxsize: int = 512) -> None:
        self.queues: dict[str, asyncio.Queue] = {}
        """Conversation ID to asyncio.Queue mapping"""
        self.back_queues: dict[str, asyncio.Queue] = {}
        """Request ID to asyncio.Queue mapping for responses"""
        self._back_queue_close_events: dict[str, asyncio.Event] = {}
        self._back_queue_instance_close_events: WeakKeyDictionary[
            asyncio.Queue, asyncio.Event
        ] = WeakKeyDictionary()
        self._deleted_back_queues: WeakSet[asyncio.Queue] = WeakSet()
        self._conversation_back_requests: dict[str, set[str]] = {}
        self._request_conversation: dict[str, str] = {}
        self._queue_close_events: dict[str, asyncio.Event] = {}
        self._listener_tasks: dict[str, asyncio.Task] = {}
        self._listener_callback: Callable[[tuple], Awaitable[None]] | None = None
        self.queue_maxsize = queue_maxsize
        self.back_queue_maxsize = back_queue_maxsize

    def get_or_create_queue(self, conversation_id: str) -> asyncio.Queue:
        """Get or create a queue for the given conversation ID"""
        if conversation_id not in self.queues:
            self.queues[conversation_id] = asyncio.Queue(maxsize=self.queue_maxsize)
            self._queue_close_events[conversation_id] = asyncio.Event()
            self._start_listener_if_needed(conversation_id)
        return self.queues[conversation_id]

    def get_or_create_back_queue(
        self,
        request_id: str,
        conversation_id: str | None = None,
    ) -> asyncio.Queue:
        """Get or create a back queue for the given request ID"""
        if request_id not in self.back_queues:
            queue = asyncio.Queue(maxsize=self.back_queue_maxsize)
            close_event = asyncio.Event()
            self.back_queues[request_id] = queue
            self._back_queue_close_events[request_id] = close_event
            self._back_queue_instance_close_events[queue] = close_event
        if conversation_id:
            self._request_conversation[request_id] = conversation_id
            if conversation_id not in self._conversation_back_requests:
                self._conversation_back_requests[conversation_id] = set()
            self._conversation_back_requests[conversation_id].add(request_id)
        return self.back_queues[request_id]

    async def put_back_queue(self, request_id: str, data: object) -> bool:
        """Write a response while the request queue remains active.

        Args:
            request_id: Response request identifier.
            data: Payload to enqueue.

        Returns:
            Whether an active response queue accepted the payload.
        """
        queue = self.back_queues.get(request_id)
        close_event = self._back_queue_close_events.get(request_id)
        if queue is None or close_event is None or close_event.is_set():
            return False

        try:
            queue.put_nowait(data)
            return True
        except asyncio.QueueFull:
            pass

        put_task = asyncio.create_task(queue.put(data))
        close_task = asyncio.create_task(close_event.wait())
        try:
            done, _ = await asyncio.wait(
                {put_task, close_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if close_task in done:
                return False
            await put_task
            return True
        finally:
            for task in (put_task, close_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(put_task, close_task, return_exceptions=True)

    async def get_back_queue(self, queue: asyncio.Queue) -> tuple[bool, object]:
        """Read the next response item unless the queue has been removed.

        Args:
            queue: Response queue returned by ``get_or_create_back_queue``.

        Returns:
            A ``(ok, item)`` pair where ``ok`` is ``False`` once the queue is
            closed and drained.
        """
        try:
            return True, queue.get_nowait()
        except asyncio.QueueEmpty:
            pass

        close_event = self._back_queue_instance_close_events.get(queue)
        if close_event is None:
            return True, await queue.get()
        if close_event.is_set():
            return False, None

        get_task = asyncio.create_task(queue.get())
        close_task = asyncio.create_task(close_event.wait())
        try:
            done, _ = await asyncio.wait(
                {get_task, close_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if get_task in done:
                return True, get_task.result()
        finally:
            for task in (get_task, close_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(get_task, close_task, return_exceptions=True)

        if get_task.done() and not get_task.cancelled():
            return True, get_task.result()
        try:
            return True, queue.get_nowait()
        except asyncio.QueueEmpty:
            return False, None

    def remove_back_queue(self, request_id: str):
        """Remove back queue for the given request ID"""
        close_event = self._back_queue_close_events.pop(request_id, None)
        if close_event is not None:
            close_event.set()
        self.back_queues.pop(request_id, None)
        conversation_id = self._request_conversation.pop(request_id, None)
        if conversation_id:
            request_ids = self._conversation_back_requests.get(conversation_id)
            if request_ids is not None:
                request_ids.discard(request_id)
                if not request_ids:
                    self._conversation_back_requests.pop(conversation_id, None)

    def is_back_queue_deleted(self, queue: asyncio.Queue) -> bool:
        """Return whether a back queue was closed due to conversation deletion."""
        return queue in self._deleted_back_queues

    def remove_queues(self, conversation_id: str) -> None:
        """Remove queues for the given conversation ID"""
        for request_id in list(
            self._conversation_back_requests.get(conversation_id, set())
        ):
            queue = self.back_queues.get(request_id)
            if queue is not None:
                self._deleted_back_queues.add(queue)
            self.remove_back_queue(request_id)
        self._conversation_back_requests.pop(conversation_id, None)
        self.remove_queue(conversation_id)

    def remove_queue(self, conversation_id: str):
        """Remove input queue and listener for the given conversation ID"""
        self.queues.pop(conversation_id, None)

        close_event = self._queue_close_events.pop(conversation_id, None)
        if close_event is not None:
            close_event.set()

        task = self._listener_tasks.pop(conversation_id, None)
        if task is not None:
            task.cancel()

    def list_back_request_ids(self, conversation_id: str) -> list[str]:
        """List active back-queue request IDs for a conversation."""
        return list(self._conversation_back_requests.get(conversation_id, set()))

    def has_queue(self, conversation_id: str) -> bool:
        """Check if a queue exists for the given conversation ID"""
        return conversation_id in self.queues

    def set_listener(
        self,
        callback: Callable[[tuple], Awaitable[None]],
    ):
        self._listener_callback = callback
        for conversation_id in list(self.queues.keys()):
            self._start_listener_if_needed(conversation_id)

    async def clear_listener(self) -> None:
        self._listener_callback = None
        for close_event in list(self._queue_close_events.values()):
            close_event.set()
        self._queue_close_events.clear()

        listener_items = list(self._listener_tasks.items())
        for _, task in listener_items:
            task.cancel()
        if listener_items:
            await asyncio.gather(
                *(task for _, task in listener_items), return_exceptions=True
            )
        for conversation_id, task in listener_items:
            if self._listener_tasks.get(conversation_id) is task:
                self._listener_tasks.pop(conversation_id, None)

    def _start_listener_if_needed(self, conversation_id: str):
        if self._listener_callback is None:
            return
        if conversation_id in self._listener_tasks:
            task = self._listener_tasks[conversation_id]
            if not task.done():
                return
        queue = self.queues.get(conversation_id)
        if queue is None:
            return
        close_event = self._queue_close_events.get(conversation_id)
        if close_event is None or close_event.is_set():
            close_event = asyncio.Event()
            self._queue_close_events[conversation_id] = close_event
        task = asyncio.create_task(
            self._listen_to_queue(conversation_id, queue, close_event),
            name=f"webchat_listener_{conversation_id}",
        )
        self._listener_tasks[conversation_id] = task

        def _cleanup_listener(done_task: asyncio.Task) -> None:
            if self._listener_tasks.get(conversation_id) is done_task:
                self._listener_tasks.pop(conversation_id, None)

        task.add_done_callback(_cleanup_listener)
        logger.debug(f"Started listener for conversation: {conversation_id}")

    async def _listen_to_queue(
        self,
        conversation_id: str,
        queue: asyncio.Queue,
        close_event: asyncio.Event,
    ):
        while not close_event.is_set():
            get_task = asyncio.create_task(queue.get())
            close_task = asyncio.create_task(close_event.wait())
            data = None
            delivered = False
            try:
                done, pending = await asyncio.wait(
                    {get_task, close_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if get_task in done and not get_task.cancelled():
                    data = get_task.result()
                if close_task in done and data is None:
                    break
                if data is None or self._listener_callback is None:
                    continue
                try:
                    await self._listener_callback(data)
                    delivered = True
                except Exception as e:
                    logger.exception(
                        f"Error processing message from conversation {conversation_id}: {e}"
                    )
                    _, _, payload = data
                    request_id = payload.get("message_id")
                    if not request_id:
                        continue
                    # Only expose known, actionable failures to the client.
                    error_code = "messageProcessingFailed"
                    error_message = "Message processing failed. Check the AstrBot logs and try again."
                    if str(e) == "ffmpeg not found":
                        error_code = "ffmpegNotFound"
                        error_message = (
                            "Audio processing failed: FFmpeg was not found in the AstrBot "
                            "runtime environment. Install FFmpeg and ensure it is in PATH, "
                            "then try again."
                        )
                    try:
                        async with asyncio.timeout(2.0):
                            await self.put_back_queue(
                                str(request_id),
                                {
                                    "type": "error",
                                    "data": {
                                        "code": error_code,
                                        "message": error_message,
                                    },
                                    "streaming": False,
                                    "message_id": str(request_id),
                                },
                            )
                    except Exception:
                        logger.exception(
                            "Failed to send error frame from queue listener."
                        )
            except asyncio.CancelledError:
                break
            finally:
                try:
                    for task in (get_task, close_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(get_task, close_task, return_exceptions=True)
                finally:
                    if (
                        data is None
                        and get_task.done()
                        and not get_task.cancelled()
                        and get_task.exception() is None
                    ):
                        data = get_task.result()
                    if data is not None and not delivered:
                        _, _, payload = data
                        request_id = payload.get("message_id")
                        if request_id:
                            try:
                                async with asyncio.timeout(2.0):
                                    await self.put_back_queue(
                                        str(request_id),
                                        {
                                            "type": "end",
                                            "data": "",
                                            "streaming": False,
                                            "message_id": str(request_id),
                                        },
                                    )
                            except BaseException as exc:
                                self.remove_back_queue(str(request_id))
                                if isinstance(exc, Exception):
                                    logger.exception(
                                        "Failed to send closing frame from queue listener."
                                    )
                                else:
                                    raise


webchat_queue_mgr = WebChatQueueMgr()
