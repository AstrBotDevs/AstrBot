import abc
import asyncio
import copy
import hashlib
import os
import re
import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import time
from typing import Any

from deprecated import deprecated

from astrbot import logger
from astrbot.core.agent.tool import ToolSet
from astrbot.core.db.po import Conversation
from astrbot.core.message.components import (
    At,
    AtAll,
    BaseMessageComponent,
    ButtonInteraction,
    Face,
    Forward,
    Image,
    Plain,
    Reply,
    UIInteraction,
)
from astrbot.core.message.message_event_result import MessageChain, MessageEventResult
from astrbot.core.platform.message_type import MessageType
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.media_utils import EventMediaStore
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.trace import TraceSpan

from .astrbot_message import AstrBotMessage, Group
from .message_session import MessageSesion, MessageSession  # noqa
from .platform_metadata import PlatformMetadata
from .streaming import iter_stream_messages

streaming_response_event: ContextVar["AstrMessageEvent | None"] = ContextVar(
    "streaming_response_event", default=None
)
current_message_event: ContextVar["AstrMessageEvent | None"] = ContextVar(
    "current_message_event", default=None
)


@contextmanager
def event_context(event: "AstrMessageEvent") -> Iterator[None]:
    """Bind the current event and clean up event-owned resources.

    Logging and tracing scopes are owned separately by the framework entry
    point. Nested scopes do not unregister the event or clean up files early.

    Args:
        event: Event whose outermost scope owns registration and cleanup.

    Yields:
        Control while the event is active.
    """
    if event._execution_active:
        yield
        return
    event._execution_active = True
    event_token = current_message_event.set(event)
    active_event_registry.register(event)
    try:
        yield
    finally:
        try:
            active_event_registry.cleanup_or_defer_temp_files(event)
        finally:
            try:
                active_event_registry.unregister(event)
            finally:
                event._execution_active = False
                current_message_event.reset(event_token)


class AstrMessageEvent(abc.ABC):
    event_kind: str = "message"
    trace_name: str = "AstrMessageEvent"
    requires_stream_break_on_tool_start: bool = False

    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        *,
        event_metadata: dict[str, str] | None = None,
    ) -> None:
        """Initialize shared event state and its initial trace record.

        Args:
            message_str: Text input associated with the event.
            message_obj: Message components and sender information.
            platform_meta: Metadata of the target platform.
            session_id: Target session identifier within the platform.
            event_metadata: Additional attributes for the initial trace record.
        """
        self.message_str = message_str
        """纯文本的消息"""
        self.message_obj = message_obj
        """消息对象, AstrBotMessage。带有完整的消息结构。"""
        self.platform_meta = platform_meta
        """消息平台的信息, 其中 name 是平台的类型，如 aiocqhttp"""
        self.role = "member"
        """用户是否是管理员。如果是管理员，这里是 admin"""
        self.is_wake = False
        """是否唤醒(是否通过 WakingStage)"""
        self.is_at_or_wake_command = False
        """是否是 At 机器人或者带有唤醒词或者是私聊(插件注册的事件监听器会让 is_wake 设为 True, 但是不会让这个属性置为 True)"""
        self._extras: dict[str, Any] = {}
        self._force_stopped: bool = False
        """独立的停止标志，不依赖 _result，不会被 clear_result() 重置"""
        message_type = getattr(message_obj, "type", None)
        if not isinstance(message_type, MessageType):
            try:
                message_type = MessageType(str(message_type))
            except (ValueError, TypeError, AttributeError):
                logger.warning(
                    f"Failed to convert message type {message_obj.type!r} to MessageType. "
                    f"Falling back to FRIEND_MESSAGE."
                )
                message_type = MessageType.FRIEND_MESSAGE
        self.session = MessageSession(
            platform_name=platform_meta.id,
            message_type=message_type,
            session_id=session_id,
        )
        # self.unified_msg_origin = str(self.session)
        """统一的消息来源字符串。格式为 platform_name:message_type:session_id"""
        self._result: MessageEventResult | None = None
        """消息事件的结果"""

        self.created_at = time()
        """事件创建时间(Unix timestamp)"""
        self.trace = TraceSpan(
            name=self.trace_name,
            umo=self.unified_msg_origin,
            sender_name=self.get_sender_name(),
            message_outline=self.get_message_outline(),
        )
        """用于记录事件处理的 TraceSpan 对象"""
        self.span = self.trace
        """事件级 TraceSpan(别名: span)"""
        self.trace.record(
            "event_received",
            **{
                **(event_metadata or {}),
                "kind": self.event_kind,
                "platform_id": platform_meta.id,
                "platform_name": platform_meta.name,
                "message_type": self.get_message_type().value,
                "message": self.get_message_outline(),
            },
        )

        self._has_send_oper = False
        """在此次事件中是否有过至少一次发送消息的操作"""
        self.call_llm = False
        """是否在此消息事件中禁止默认的 LLM 请求"""
        self._temporary_local_files: list[str] = []
        """Temporary local files created during this event and safe to delete when it finishes."""
        self._media = EventMediaStore()

        self.plugins_name: list[str] | None = None
        """该事件启用的插件名称列表。None 表示所有插件都启用。空列表表示没有启用任何插件。"""

        # back_compability
        self.platform = platform_meta
        self._execution_active = False

    @property
    def unified_msg_origin(self) -> str:
        """统一的消息来源字符串。格式为 platform_name:message_type:session_id"""
        return str(self.session)

    @unified_msg_origin.setter
    def unified_msg_origin(self, value: str) -> None:
        """设置统一的消息来源字符串。格式为 platform_name:message_type:session_id"""
        self.new_session = MessageSession.from_str(value)
        self.session = self.new_session

    @property
    def session_id(self) -> str:
        """用户的会话 ID。可以直接使用下面的 unified_msg_origin"""
        return self.session.session_id

    @session_id.setter
    def session_id(self, value: str) -> None:
        """设置用户的会话 ID。可以直接使用下面的 unified_msg_origin"""
        self.session.session_id = value

    def get_platform_name(self):
        """获取这个事件所属的平台的类型（如 aiocqhttp, slack, discord 等）。

        NOTE: 用户可能会同时运行多个相同类型的平台适配器。
        """
        return self.platform_meta.name

    def get_platform_id(self):
        """获取这个事件所属的平台的 ID。

        NOTE: 用户可能会同时运行多个相同类型的平台适配器，但能确定的是 ID 是唯一的。
        """
        return self.platform_meta.id

    def get_message_str(self) -> str:
        """获取消息字符串。"""
        return self.message_str

    def _outline_chain(self, chain: list[BaseMessageComponent] | None) -> str:
        if not chain:
            return ""

        parts = []
        for i in chain:
            if isinstance(i, Plain):
                parts.append(i.text)
            elif isinstance(i, Image):
                parts.append("[图片]")
            elif isinstance(i, Face):
                parts.append(f"[表情:{i.id}]")
            elif isinstance(i, AtAll):
                parts.append("[At:全体成员]")
            elif isinstance(i, At):
                parts.append(f"[At:{i.qq}]")
            elif isinstance(i, Forward):
                # 转发消息
                parts.append("[转发消息]")
            elif isinstance(i, Reply):
                # 引用回复
                if i.message_str:
                    parts.append(f"[引用消息({i.sender_nickname}: {i.message_str})]")
                else:
                    parts.append("[引用消息]")
            else:
                parts.append(f"[{i.type}]")
        return " ".join(parts)

    def get_message_outline(self) -> str:
        """获取消息概要。

        除了文本消息外，其他消息类型会被转换为对应的占位符。如图片消息会被转换为 [图片]。
        """
        return self._outline_chain(getattr(self.message_obj, "message", None))

    def get_messages(self) -> list[BaseMessageComponent]:
        """获取消息链。"""
        return getattr(self.message_obj, "message", [])

    def is_button_interaction(self) -> bool:
        """Return whether this event represents a portable button click."""
        return any(
            isinstance(component, ButtonInteraction)
            for component in self.get_messages()
        )

    def get_button_interaction(self) -> ButtonInteraction | None:
        """Return the normalized button click carried by this event, if any."""
        return next(
            (
                component
                for component in self.get_messages()
                if isinstance(component, ButtonInteraction)
            ),
            None,
        )

    def get_ui_interaction(self) -> UIInteraction | None:
        """Get the view action attached by the authenticated platform adapter.

        Returns:
            The current UI interaction, or None for other message types.
        """
        return next(
            (part for part in self.get_messages() if isinstance(part, UIInteraction)),
            None,
        )

    def view_result(
        self, *, data: dict, name: str | None = None, text: str = "", title: str = ""
    ):
        """Create a named card or update the current interaction's card.

        Args:
            data: JSON display data, fully replacing the previous snapshot.
            name: Registered view name for creation; omit to update a card.
            text: Model-visible text and fallback for a newly created card.
            title: Display title for a new view, including its workbench tab.

        Returns:
            A ViewResult to yield from a handler or return from a tool.

        Raises:
            ValueError: If an update lacks an interaction or data is invalid.
        """
        from astrbot.core.message.interactive_ui import ViewResult

        if name is None and (self.get_ui_interaction() is None or text):
            raise ValueError("A view update requires a UI interaction and no text.")
        if name is not None and (not name or not text.strip()):
            raise ValueError("Creating a view requires a name and fallback text.")
        return ViewResult(name=name, data=data, text=text, title=title)

    def get_message_type(self) -> MessageType:
        """获取消息类型。"""
        message_type = getattr(self.message_obj, "type", None)
        if isinstance(message_type, MessageType):
            return message_type
        return self.session.message_type

    def get_session_id(self) -> str:
        """获取会话id。"""
        return self.session_id

    def get_group_id(self) -> str:
        """获取群组id。如果不是群组消息，返回空字符串。"""
        return getattr(self.message_obj, "group_id", "")

    def get_self_id(self) -> str:
        """获取机器人自身的id。"""
        return getattr(self.message_obj, "self_id", "")

    def get_sender_id(self) -> str:
        """获取消息发送者的id。"""
        sender = getattr(self.message_obj, "sender", None)
        if sender and isinstance(getattr(sender, "user_id", None), str):
            return sender.user_id
        return ""

    def get_sender_name(self) -> str:
        """获取消息发送者的名称。(可能会返回空字符串)"""
        sender = getattr(self.message_obj, "sender", None)
        if not sender:
            return ""
        nickname = getattr(sender, "nickname", None)
        if nickname is None:
            return ""
        if isinstance(nickname, str):
            return nickname
        return str(nickname)

    def set_extra(self, key, value) -> None:
        """设置额外的信息。"""
        self._extras[key] = value

    def get_extra(self, key: str | None = None, default=None) -> Any:
        """获取额外的信息。"""
        if key is None:
            return self._extras
        return self._extras.get(key, default)

    def clear_extra(self) -> None:
        """清除额外的信息。"""
        logger.info(f"清除 {self.get_platform_name()} 的额外信息: {self._extras}")
        self._extras.clear()

    def track_temporary_local_file(self, path: str) -> None:
        if path and path not in self._temporary_local_files:
            self._temporary_local_files.append(path)

    def untrack_temporary_local_file(self, path: str) -> None:
        """Exclude a retained attachment from event-scoped cleanup."""
        if path in self._temporary_local_files:
            self._temporary_local_files.remove(path)

    def cleanup_temporary_local_files(self) -> None:
        if media := getattr(self, "_media", None):
            media.clear()
        paths = list(self._temporary_local_files)
        self._temporary_local_files.clear()
        for path in paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError as e:
                logger.warning(
                    "Failed to remove temporary local file %s: %s",
                    path,
                    e,
                )

    def is_private_chat(self) -> bool:
        """是否是私聊。"""
        return self.get_message_type() == MessageType.FRIEND_MESSAGE

    def is_wake_up(self) -> bool:
        """是否是唤醒机器人的事件。"""
        return self.is_wake

    def is_admin(self) -> bool:
        """是否是管理员。"""
        return self.role == "admin"

    _fallback_interval: float = 1.5

    async def process_buffer(self, buffer: str, pattern: re.Pattern) -> str:
        """将消息缓冲区中的文本按指定正则表达式分割后发送至消息平台，作为不支持流式输出平台的Fallback。"""
        while True:
            match = re.search(pattern, buffer)
            if not match or match.start() == match.end():
                break
            matched_text = match.group().strip()
            if matched_text:
                await self.send(MessageChain([Plain(matched_text)]))
                await asyncio.sleep(1.5)  # 限速
            buffer = buffer[match.end() :]
        return buffer

    def _record_streaming_send(self) -> None:
        """Record metrics and mark the event as sent for native streaming paths."""
        asyncio.create_task(
            Metric.upload(
                msg_event_tick=1,
                adapter_name=self.platform_meta.name,
                adapter_id=self.platform_meta.id,
            ),
        )
        self._has_send_oper = True

    async def send_streaming(
        self,
        generator: AsyncGenerator[MessageChain, None],
        use_fallback: bool = False,
    ) -> None:
        """Deliver streaming output via buffered or sentence-segmented fallback.

        Subclasses implementing native streaming protocols should override this
        method and call ``_record_streaming_send()`` instead of
        ``super().send_streaming()`` when they bypass ``self.send()``.

        Args:
            generator: Async generator yielding incremental MessageChain deltas.
            use_fallback: When True, emit completed sentences incrementally with
                inter-message pacing; when False, buffer each segment.
        """
        interval = self._fallback_interval if use_fallback else 0.0
        loop = asyncio.get_running_loop()
        next_send = 0.0

        stream = iter_stream_messages(
            generator,
            split_sentences=use_fallback,
        )
        try:
            async for message in stream:
                if interval:
                    remaining = next_send - loop.time()
                    if remaining > 0:
                        await asyncio.sleep(remaining)
                await self.send(message)
                if interval:
                    next_send = loop.time() + interval
        finally:
            try:
                aclose_stream = getattr(stream, "aclose", None)
                if aclose_stream is not None:
                    await aclose_stream()
            finally:
                aclose = getattr(generator, "aclose", None)
                if aclose is not None:
                    await aclose()

    async def send_typing(self) -> None:
        """发送输入中状态。

        默认实现为空，由具体平台按需重写。
        """

    async def stop_typing(self) -> None:
        """停止输入中状态。

        默认实现为空，由具体平台按需重写。
        """

    @deprecated(version="3.5.18", reason="No longer invoked by the message scheduler.")
    async def _pre_send(self) -> None:
        """调度器会在执行 send() 前调用该方法 deprecated in v3.5.18"""

    @deprecated(version="3.5.18", reason="No longer invoked by the message scheduler.")
    async def _post_send(self) -> None:
        """调度器会在执行 send() 后调用该方法 deprecated in v3.5.18"""

    def set_result(self, result: MessageEventResult | str) -> None:
        """设置消息事件的结果。

        Note:
            事件处理器可以通过设置结果来控制事件是否继续传播，并向消息适配器发送消息。

            如果没有设置 `MessageEventResult` 中的 result_type，默认为 CONTINUE。即事件将会继续向后面的 listener 或者 command 传播。

        Example:
        ```
        async def ban_handler(self, event: AstrMessageEvent):
            if event.get_sender_id() in self.blacklist:
                event.set_result(MessageEventResult().set_console_log("由于用户在黑名单，因此消息事件中断处理。")).set_result_type(EventResultType.STOP)
                return

        async def check_count(self, event: AstrMessageEvent):
            self.count += 1
            event.set_result(MessageEventResult().set_console_log("数量已增加", logging.DEBUG).set_result_type(EventResultType.CONTINUE))
            return
        ```

        """
        if isinstance(result, str):
            result = MessageEventResult().message(result)
        # 兼容外部插件或调用方传入的 chain=None 的情况，确保为可迭代列表
        if isinstance(result, MessageEventResult) and result.chain is None:
            result.chain = []
        self._result = result

    def stop_event(self) -> None:
        """终止事件传播。"""
        self._force_stopped = True
        if self._result is None:
            self.set_result(MessageEventResult().stop_event())
        else:
            self._result.stop_event()

    def continue_event(self) -> None:
        """继续事件传播。"""
        self._force_stopped = False
        if self._result is None:
            self.set_result(MessageEventResult().continue_event())
        else:
            self._result.continue_event()

    def is_stopped(self) -> bool:
        """是否终止事件传播。"""
        if self._force_stopped:
            return True
        if self._result is None:
            return False  # 默认是继续传播
        return self._result.is_stopped()

    def should_call_llm(self, call_llm: bool) -> None:
        """是否在此消息事件中禁止默认的 LLM 请求。

        只会阻止 AstrBot 默认的 LLM 请求链路，不会阻止插件中的 LLM 请求。
        """
        self.call_llm = call_llm

    def get_result(self) -> MessageEventResult | None:
        """获取消息事件的结果。"""
        return self._result

    def clear_result(self) -> None:
        """清除消息事件的结果。"""
        self._result = None

    """消息链相关"""

    def make_result(self) -> MessageEventResult:
        """创建一个空的消息事件结果。

        Example:
        ```python
        # 纯文本回复
        yield event.make_result().message("Hi")
        # 发送图片
        yield event.make_result().url_image("https://example.com/image.jpg")
        yield event.make_result().file_image("image.jpg")
        ```

        """
        return MessageEventResult()

    def plain_result(self, text: str) -> MessageEventResult:
        """创建一个空的消息事件结果，只包含一条文本消息。"""
        return MessageEventResult().message(text)

    def image_result(self, url_or_path: str) -> MessageEventResult:
        """创建一个空的消息事件结果，只包含一条图片消息。

        根据开头是否包含 http 来判断是网络图片还是本地图片。
        """
        if url_or_path.startswith("http"):
            return MessageEventResult().url_image(url_or_path)
        return MessageEventResult().file_image(url_or_path)

    def chain_result(self, chain: list[BaseMessageComponent]) -> MessageEventResult:
        """创建一个空的消息事件结果，包含指定的消息链。"""
        mer = MessageEventResult()
        mer.chain = chain
        return mer

    """LLM 请求相关"""

    def request_llm(
        self,
        prompt: str,
        func_tool_manager=None,
        tool_set: ToolSet | None = None,
        session_id: str = "",
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        contexts: list | None = None,
        system_prompt: str = "",
        conversation: Conversation | None = None,
    ) -> ProviderRequest:
        """创建一个 LLM 请求。

        Examples:
        ```py
        yield event.request_llm(prompt="hi")
        ```
        prompt: 提示词

        system_prompt: 系统提示词

        session_id: 已经过时，留空即可

        image_urls: 可以是 base64:// 或者 http:// 开头的图片链接，也可以是本地图片路径。

        audio_urls: 音频 URL 列表，也支持本地路径。

        contexts: 当指定 contexts 时，将会使用 contexts 作为上下文。如果同时传入了 conversation，将会忽略 conversation。

        func_tool_manager: [Deprecated] 函数工具管理器，用于调用函数工具。用 self.context.get_llm_tool_manager() 获取。已过时，请使用 tool_set 参数代替。

        conversation: 可选。如果指定，将在指定的对话中进行 LLM 请求。对话的人格会被用于 LLM 请求，并且结果将会被记录到对话中。

        """
        if image_urls is None:
            image_urls = []
        if audio_urls is None:
            audio_urls = []
        if contexts is None:
            contexts = []
        if len(contexts) > 0 and conversation:
            conversation = None

        return ProviderRequest(
            prompt=prompt,
            session_id=session_id,
            image_urls=image_urls,
            audio_urls=audio_urls,
            # func_tool=func_tool_manager,
            func_tool=tool_set,
            contexts=contexts,
            system_prompt=system_prompt,
            conversation=conversation,
        )

    def select_agent_runtime(
        self,
        runtime: str,
        config: dict[str, Any] | None = None,
    ) -> None:
        """Select the agent runtime for this event's AI execution.

        Args:
            runtime: Registered agent runtime or built-in runner name.
            config: Optional per-event runtime configuration. When omitted,
                reuse the active profile's configuration when ``runtime``
                matches the profile runtime, or default configuration otherwise.

        Raises:
            ValueError: If ``runtime`` is empty or has surrounding whitespace.
            TypeError: If ``config`` is provided and is not a dictionary.
        """
        if (
            not isinstance(runtime, str)
            or not runtime.strip()
            or runtime != runtime.strip()
        ):
            raise ValueError(f"Invalid agent runtime name: {runtime!r}")
        if config is not None and not isinstance(config, dict):
            raise TypeError("config must be a dict or None")
        selection: dict[str, Any] = {"runtime": runtime}
        if config is not None:
            selection["config"] = copy.deepcopy(config)
        self.set_extra("selected_agent_runtime", selection)

    """平台适配器"""

    async def send(self, message: MessageChain) -> None:
        """发送消息到消息平台。

        Args:
            message (MessageChain): 消息链，具体使用方式请参考文档。

        """
        if (
            message is not None
            and message.chain
            and streaming_response_event.get() is not self
        ):
            self.trace.record(
                "response_sent",
                kind="response",
                message=self._outline_chain(message.chain),
                component_types=[str(component.type) for component in message.chain],
                component_count=len(message.chain),
                message_type=message.type,
            )
        # Leverage BLAKE2 hash function to generate a non-reversible hash of the sender ID for privacy.
        hash_obj = hashlib.blake2b(self.get_sender_id().encode("utf-8"), digest_size=16)
        sid = str(uuid.UUID(bytes=hash_obj.digest()))
        asyncio.create_task(
            Metric.upload(
                msg_event_tick=1,
                adapter_name=self.platform_meta.name,
                adapter_id=self.platform_meta.id,
                sid=sid,
            ),
        )
        self._has_send_oper = True

    async def react(self, emoji: str) -> None:
        """对消息添加表情回应。

        默认实现为发送一条包含该表情的消息。
        注意：此实现并不一定符合所有平台的原生“表情回应”行为。
        如需支持平台原生的消息反应功能，请在对应平台的子类中重写本方法。
        """
        await self.send(MessageChain([Plain(emoji)]))

    async def get_group(self, group_id: str | None = None, **kwargs) -> Group | None:
        """Get group information.

        Platform event subclasses can enrich the result through their APIs. The
        default implementation returns inbound group data, or an ID-only object
        when an explicit group is queried.

        Args:
            group_id: Group ID to query. Defaults to the current message group.
            **kwargs: Extra platform-specific query options.

        Returns:
            Group information, or ``None`` for a private message without an
            explicit group ID.
        """
        resolved_group_id = group_id or self.get_group_id()
        if not resolved_group_id:
            return None
        resolved_group_id = str(resolved_group_id)
        if (
            self.message_obj.group
            and self.message_obj.group.group_id == resolved_group_id
        ):
            return self.message_obj.group
        return Group(group_id=resolved_group_id)
