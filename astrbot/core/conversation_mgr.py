"""Manage conversations and the selected conversation for each message origin."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Unpack

from deprecated import deprecated

if TYPE_CHECKING:
    from astrbot.core.astrbot_config_mgr import AstrBotConfigManager

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.agent.message import (
    AssistantMessageSegment,
    ContentPart,
    Message,
    UserMessageSegment,
    dump_messages,
)
from astrbot.core.db import Database, UnitOfWork
from astrbot.core.db.conversation import (
    ConversationConflictError,
    ConversationSnapshot,
    ConversationStore,
)
from astrbot.core.db.models import (
    Conversation,
    ConversationData,
    ConversationRead,
    ConversationRevision,
)
from astrbot.core.db.repositories.conversations import ConversationFilters
from astrbot.core.session_overrides import override_transaction, patch_overrides
from astrbot.core.utils.datetime_utils import to_utc_timestamp
from astrbot.core.utils.session_lock import SessionLockManager
from astrbot.core.utils.shared_preferences import SharedPreferences

# Allow SQLite's 30-second busy timeout to settle before cancelling a delete.
DELETION_TIMEOUT_SECONDS = 35


class ConversationNotFoundError(ValueError):
    """The requested conversation is missing or inaccessible to the session."""


class ConversationManager:
    """负责管理会话与 LLM 的对话，某个会话当前正在用哪个对话。"""

    def __init__(
        self,
        db_helper: Database,
        acm: "AstrBotConfigManager | None" = None,
        *,
        preferences: SharedPreferences | None = None,
    ) -> None:
        self.session_conversations: dict[str, str] = {}
        self._selection_locks = SessionLockManager(
            acquisition_timeout=DELETION_TIMEOUT_SECONDS
        )
        self.on_current_conversation_deleted: Callable[[str], object] | None = None
        self.on_platform_conversations_deleted: Callable[[str], None] | None = None
        self.db = db_helper
        self.event_store = ConversationStore(db_helper)
        self._preferences = (
            preferences if preferences is not None else (acm.sp if acm else None)
        )
        self.acm = acm
        self.save_interval = 60

        # Run cascading cleanup only after the deletion commits.
        self._on_session_deleted_callbacks: list[Callable[[str], Awaitable[None]]] = []

    async def create_event_writer(
        self,
        conversation_id: str,
        *,
        unified_msg_origin: str | None = None,
        plugin_id: str | None = None,
        expected_revision: ConversationRevision | None = None,
        snapshot: ConversationSnapshot | None = None,
        link_display: bool = True,
        include_history: bool = True,
    ) -> ConversationEventWriter:
        """Create a writer for an explicitly selected conversation revision.

        Args:
            conversation_id: Public conversation identity.
            unified_msg_origin: Optional explicit owner UMO for host access checks.
            plugin_id: Host-resolved owner for independent plugin sessions only.
            expected_revision: Revision used to prepare the host's request.
            snapshot: Optional projection already loaded for this execution.
                Its current position is checked without replaying message bodies.
            link_display: Whether the host maintains display rows for this run.
            include_history: Load the existing messages for a live turn. Standalone
                appends only need the current revision and the committed event ID.

        Returns:
            A new writer owned by the caller, independent of other executions.

        Raises:
            ValueError: The identity is invalid, missing, or owned by another UMO.
            ConversationConflictError: The prepared revision is no longer current.
        """
        if not isinstance(conversation_id, str) or not conversation_id:
            raise ValueError("Provide a nonempty cid explicitly")
        if snapshot is None:
            snapshot = await self.event_store.read(
                conversation_id, include_history=include_history, plugin_id=plugin_id
            )
        else:
            current = await self.event_store.read(
                conversation_id, include_history=False, plugin_id=plugin_id
            )
            if (
                current is None
                or snapshot.conversation.conversation_id != conversation_id
                or snapshot.conversation.umo != current.conversation.umo
            ):
                raise ValueError("Conversation is not accessible")
            if current.revision.leaf_event_id != snapshot.revision.leaf_event_id:
                raise ConversationConflictError(
                    "Conversation changed while preparing the request"
                )
        if (
            snapshot is None
            or snapshot.conversation.plugin_id != plugin_id
            or (
                unified_msg_origin is not None
                and snapshot.conversation.umo != unified_msg_origin
            )
        ):
            raise ValueError("Conversation is not accessible")
        writer = ConversationEventWriter(
            self.event_store,
            snapshot,
            link_display=link_display,
            include_history=include_history,
        )
        if (
            expected_revision is not None
            and expected_revision.leaf_event_id != writer.leaf_event_id
        ):
            raise ConversationConflictError(
                "Conversation changed while preparing the request"
            )
        return writer

    async def append_message(
        self,
        content: str | list[ContentPart | dict],
        *,
        cid: str,
        message_id: str | None = None,
    ) -> str:
        """Append plugin-supplied content as a user message.

        Args:
            content: Text or AstrBot content parts. The host supplies the user role.
            cid: Explicit target conversation. This operation does not modify
                any running agent's working context.
            message_id: Optional stable identity for idempotent submission retries.

        Returns:
            Identity of the committed message.

        Raises:
            ValueError: The conversation is inaccessible or the input is invalid.
            ConversationConflictError: The conversation changed before the write.
            ConversationPersistenceError: The write could not be acknowledged.
        """
        if message_id is not None and (
            not isinstance(message_id, str) or not message_id
        ):
            raise ValueError("message_id must be a nonempty string")
        if not isinstance(content, (str, list)):
            raise ValueError("content must be text or a list of content parts")
        message = UserMessageSegment.model_validate({"content": content})
        serialized = dump_messages([message], include_temporary=True)[0]
        writer = await self.create_event_writer(cid, include_history=False)
        saved = await writer.append_message(serialized, event_id=message_id)
        return saved.event_id

    async def append_plugin_event(
        self,
        event_type: str,
        data: dict,
        *,
        cid: str,
        event_id: str | None = None,
    ) -> str:
        """Persist a custom conversation record without changing model context.

        Args:
            event_type: Plugin-prefixed name, such as ``my_plugin.retrieval_completed``.
            data: JSON-serializable object containing the plugin's event data.
            cid: Explicit target conversation. This operation does not modify
                any running agent's working context.
            event_id: Optional stable identity for idempotent submission retries.

        Returns:
            Identity of the committed plugin event.

        Raises:
            ValueError: The conversation is inaccessible or the input is invalid.
            ConversationConflictError: The conversation changed before the write.
            ConversationPersistenceError: The write could not be acknowledged.
        """
        if (
            not isinstance(event_type, str)
            or not event_type
            or any(
                not (c.isascii() and (c.isalnum() or c in "_.-")) for c in event_type
            )
        ):
            raise ValueError("event_type must be a nonempty plugin-prefixed name")
        if not isinstance(data, dict):
            raise ValueError("data must be a JSON object")
        if event_id is not None and (not isinstance(event_id, str) or not event_id):
            raise ValueError("event_id must be a nonempty string")
        writer = await self.create_event_writer(cid, include_history=False)
        saved = await writer.append(f"plugin.{event_type}", data, event_id=event_id)
        return saved.event_id

    async def fork_conversation(
        self, unified_msg_origin: str, source_event_id: str
    ) -> str:
        """Create a side conversation with an independent context snapshot.

        Args:
            unified_msg_origin: Owner UMO.
            source_event_id: Accessible historical position to copy.

        Returns:
            Public identity of the new conversation; selection is unchanged.
        """
        conv = await self.event_store.create(
            umo=unified_msg_origin,
            platform_id=unified_msg_origin.split(":", 1)[0],
            source_event_id=source_event_id,
        )
        return conv.conversation_id

    def register_on_session_deleted(
        self,
        callback: Callable[[str], Awaitable[None]],
    ) -> None:
        """注册会话删除回调函数.

        其他模块可以注册回调来响应会话删除事件，实现级联清理。
        例如：知识库模块可以注册回调来清理会话的知识库配置。

        Args:
            callback: 回调函数，接收会话ID (unified_msg_origin) 作为参数

        """
        self._on_session_deleted_callbacks.append(callback)

    async def _trigger_session_deleted(self, unified_msg_origin: str) -> None:
        """触发会话删除回调.

        Args:
            unified_msg_origin: 会话ID

        """
        for callback in self._on_session_deleted_callbacks:
            try:
                await callback(unified_msg_origin)
            except Exception as e:
                from astrbot.core import logger

                logger.error(
                    "Session deletion callback failed for %s: %s",
                    unified_msg_origin,
                    e,
                )

    def to_legacy_conversation(
        self,
        record: ConversationData,
        include_history: bool = True,
    ) -> Conversation:
        """Convert a database read result into the plugin-facing conversation.

        Args:
            record: Detached database read result or legacy conversation data.
            include_history: Whether to access and serialize the full history.

        Returns:
            Legacy-compatible conversation object.
        """
        created_ts = to_utc_timestamp(record.created_at)
        updated_ts = to_utc_timestamp(record.updated_at)
        created_at = int(created_ts) if created_ts is not None else 0
        updated_at = int(updated_ts) if updated_ts is not None else 0
        return Conversation(
            platform_id=record.platform_id,
            user_id=record.user_id,
            cid=record.conversation_id,
            history=json.dumps(record.content or [], ensure_ascii=False)
            if include_history
            else "[]",
            title=record.title,
            persona_id=record.persona_id,
            created_at=created_at,
            updated_at=updated_at,
            token_usage=record.token_usage,
            revision=record.revision if isinstance(record, ConversationRead) else None,
        )

    @asynccontextmanager
    async def _selection_write(self, umo: str) -> AsyncIterator[UnitOfWork]:
        # Drain legacy writes before taking the writer lock. The selection and
        # its conversation must commit together, including on cancellation.
        if self._preferences is not None:
            await self._preferences.release_key("umo", umo, "sel_conv_id")
        async with self.db.write() as uow:
            yield uow

    async def new_conversation(
        self,
        unified_msg_origin: str,
        platform_id: str | None = None,
        content: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
    ) -> str:
        """新建对话，并将当前会话的对话转移到新对话.

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
        Returns:
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串

        """
        if not platform_id:
            # Derive the platform from a well-formed origin.
            parts = unified_msg_origin.split(":")
            if len(parts) >= 3:
                platform_id = parts[0]
        if not platform_id:
            platform_id = "unknown"
        async with self._selection_locks.acquire_lock(unified_msg_origin):
            async with self._selection_write(unified_msg_origin) as uow:
                conv = await uow.conversation_events.create(
                    umo=unified_msg_origin,
                    platform_id=platform_id,
                    content=content,
                    title=title,
                    persona_id=persona_id,
                )
                await uow.preferences.select_conversation(
                    unified_msg_origin, conv.conversation_id
                )
            self.session_conversations[unified_msg_origin] = conv.conversation_id
            return conv.conversation_id

    async def switch_conversation(
        self, unified_msg_origin: str, conversation_id: str
    ) -> None:
        """切换会话的对话

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串

        """
        async with self._selection_locks.acquire_lock(unified_msg_origin):
            async with self._selection_write(unified_msg_origin) as uow:
                owner = await uow.conversations.main_owner(conversation_id)
                if owner is None or owner != unified_msg_origin:
                    raise ConversationNotFoundError(
                        "Conversation not found or inaccessible"
                    )
                await uow.preferences.select_conversation(
                    unified_msg_origin, conversation_id
                )
            self.session_conversations[unified_msg_origin] = conversation_id

    async def delete_conversation(
        self,
        unified_msg_origin: str,
        conversation_id: str | None = None,
    ) -> None:
        """删除会话的对话，当 conversation_id 为 None 时删除会话当前的对话

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串

        """
        async with self._selection_locks.acquire_lock(unified_msg_origin):
            curr_cid = await asyncio.wait_for(
                self._load_selection(unified_msg_origin), DELETION_TIMEOUT_SECONDS
            )
            conversation_id = conversation_id or curr_cid
            if not conversation_id:
                return
            await self._delete_records(
                unified_msg_origin, conversation_id, curr_cid == conversation_id
            )
            if curr_cid == conversation_id:
                if self.on_current_conversation_deleted:
                    self.on_current_conversation_deleted(unified_msg_origin)
                self.session_conversations.pop(unified_msg_origin, None)

    async def delete_conversations_by_user_id(self, unified_msg_origin: str) -> None:
        """删除会话的所有对话

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id

        """
        async with self._selection_locks.acquire_lock(unified_msg_origin):
            await self._delete_records(unified_msg_origin, None, True)
            if self.on_current_conversation_deleted:
                self.on_current_conversation_deleted(unified_msg_origin)
            self.session_conversations.pop(unified_msg_origin, None)

        # Callbacks may open another transaction.
        await self._trigger_session_deleted(unified_msg_origin)

    async def _delete_records(
        self, umo: str, cid: str | None, clears_current: bool
    ) -> None:
        """Delete records and reconcile a timeout at the commit boundary.

        Args:
            umo: Owner of the deleted conversations.
            cid: Single conversation ID, or None for the entire origin.
            clears_current: Whether pending observations belong to the deletion.

        Raises:
            TimeoutError: Deletion timed out and its outcome requires a retry.
        """
        try:
            async with (
                asyncio.timeout(DELETION_TIMEOUT_SECONDS),
                self._selection_write(umo) as uow,
            ):
                if cid is None:
                    await uow.conversations.delete_for_user(umo)
                else:
                    await uow.conversations.delete(cid, owner=umo)
                if clears_current:
                    await uow.preferences.remove("umo", umo, "sel_conv_id")
        except TimeoutError as exc:
            # Cancellation can race a commit. Check the rows before changing the selection.
            try:
                remaining = await asyncio.wait_for(
                    self.event_store.has_records(umo=umo, cid=cid),
                    DELETION_TIMEOUT_SECONDS,
                )
            except Exception as recovery_error:
                # Discard potentially deleted context if storage is unavailable.
                if clears_current and self.on_current_conversation_deleted:
                    self.on_current_conversation_deleted(umo)
                raise TimeoutError(
                    "Deletion outcome unknown. Refresh and retry."
                ) from recovery_error
            if remaining:
                raise TimeoutError(
                    "Conversation deletion timed out. Please retry."
                ) from exc
            # Rows are gone. The caller can now finish selection and buffer cleanup.

    async def get_curr_conversation_id(self, unified_msg_origin: str) -> str | None:
        """获取会话当前的对话 ID

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
        Returns:
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串

        """
        async with self._selection_locks.acquire_lock(unified_msg_origin):
            return await self._load_selection(unified_msg_origin)

    async def _load_selection(self, unified_msg_origin: str) -> str | None:
        """Read through the selection cache while holding the origin's lock.

        Args:
            unified_msg_origin: Origin whose selected conversation is requested.

        Returns:
            The selected conversation ID, if present.
        """
        ret = self.session_conversations.get(unified_msg_origin, None)
        if not ret:
            if self._preferences is not None:
                ret = await self._preferences.session_get(
                    unified_msg_origin, "sel_conv_id"
                )
            else:
                async with self.db.read() as uow:
                    entry = await uow.preferences.get(
                        "umo", unified_msg_origin, "sel_conv_id"
                    )
                    ret = entry.value.get("val") if entry else None
            if ret:
                self.session_conversations[unified_msg_origin] = ret
        return ret

    async def get_conversation_record(
        self, conversation_id: str
    ) -> ConversationRead | None:
        """Read the current history and revision from the same snapshot.

        Args:
            conversation_id: Public identity of a main conversation.

        Returns:
            A detached record, or None if it no longer exists.
        """
        async with self.db.read(consistent_read=True) as uow:
            return await uow.conversations.get(conversation_id)

    async def get_conversation(
        self,
        unified_msg_origin: str,
        conversation_id: str,
        create_if_not_exists: bool = False,
    ) -> Conversation | None:
        """获取会话的对话.

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串
            create_if_not_exists (bool): 如果对话不存在,是否创建一个新的对话
        Returns:
            conversation (Conversation): 对话对象

        """
        conv = await self.get_conversation_record(conversation_id)
        if not conv and create_if_not_exists:
            conversation_id = await self.new_conversation(unified_msg_origin)
            conv = await self.get_conversation_record(conversation_id)
        conv_res = None
        if conv:
            conv_res = self.to_legacy_conversation(conv)
        return conv_res

    async def get_conversations(
        self,
        unified_msg_origin: str | None = None,
        platform_id: str | None = None,
    ) -> list[Conversation]:
        """获取对话列表.

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id，可选
            platform_id (str): 平台 ID, 可选参数, 用于过滤对话
        Returns:
            conversations (List[Conversation]): 对话对象列表

        """
        async with self.db.read(consistent_read=True) as uow:
            convs = await uow.conversations.list_for_user(
                user_id=unified_msg_origin,
                platform_id=platform_id,
            )
        convs_res = []
        for conv in convs:
            conv_res = self.to_legacy_conversation(conv)
            convs_res.append(conv_res)
        return convs_res

    async def get_filtered_conversations(
        self,
        page: int = 1,
        page_size: int = 20,
        platform_ids: list[str] | None = None,
        search_query: str = "",
        include_history: bool = True,
        **kwargs: Unpack[ConversationFilters],
    ) -> tuple[list[Conversation], int]:
        """获取过滤后的对话列表.

        Args:
            page (int): 页码, 默认为 1
            page_size (int): 每页大小, 默认为 20
            platform_ids (list[str]): 平台 ID 列表, 可选
            search_query (str): 搜索查询字符串, 可选
            include_history (bool): Whether to load the full conversation history.
        Returns:
            conversations (list[Conversation]): 对话对象列表

        """
        async with self.db.read(consistent_read=True) as uow:
            convs, cnt = await uow.conversations.search(
                page=page,
                page_size=page_size,
                platform_ids=platform_ids,
                search_query=search_query,
                include_history=include_history,
                **kwargs,
            )
        convs_res = []
        for conv in convs:
            conv_res = self.to_legacy_conversation(
                conv,
                include_history=include_history,
            )
            convs_res.append(conv_res)
        return convs_res, cnt

    async def update_conversation(
        self,
        unified_msg_origin: str,
        conversation_id: str | None = None,
        history: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
        token_usage: int | None = None,
        *,
        expected_revision: ConversationRevision | None = None,
    ) -> None:
        """更新会话的对话.

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串
            history (List[Dict]): 对话历史记录, 是一个字典列表, 每个字典包含 role 和 content 字段
            token_usage (int | None): token 使用量。None 表示不更新
            expected_revision: Optional required event log revision for the write.

        """
        if not conversation_id:
            conversation_id = await self.get_curr_conversation_id(unified_msg_origin)
        if not conversation_id and persona_id is None:
            return

        changes = {}
        if persona_id is not None:
            runtime = (
                self.acm.get_conf(unified_msg_origin).get("agent", {}).get("runtime")
                if self.acm
                else "astrbot"
            )
            path = (
                "agent.config.persona.persona_id"
                if runtime == "astrbot"
                else "agent.config.persona_id"
            )
            changes[path] = persona_id or None
        transaction = (
            override_transaction(unified_msg_origin, self.db, self._preferences)
            if changes
            else self.db.write()
        )
        async with transaction as uow:
            if changes:
                await patch_overrides(uow.preferences, unified_msg_origin, changes)
            if conversation_id:
                await uow.conversations.update(
                    cid=conversation_id,
                    title=title,
                    persona_id=persona_id,
                    content=history,
                    token_usage=token_usage,
                    expected_revision=expected_revision,
                    return_result=False,
                )

    @deprecated(reason="Use update_conversation() with the title parameter instead.")
    async def update_conversation_title(
        self,
        unified_msg_origin: str,
        title: str,
        conversation_id: str | None = None,
    ) -> None:
        """Update the title of a conversation.

        Args:
            unified_msg_origin: Message origin that identifies the session.
            title: New conversation title.
            conversation_id: Target conversation ID or None for the current one.
        """
        await self.update_conversation(
            unified_msg_origin=unified_msg_origin,
            conversation_id=conversation_id,
            title=title,
        )

    @deprecated(
        reason="Use update_conversation() with the persona_id parameter instead."
    )
    async def update_conversation_persona_id(
        self,
        unified_msg_origin: str,
        persona_id: str,
        conversation_id: str | None = None,
    ) -> None:
        """Update the persona through the current session override API.

        Args:
            unified_msg_origin: Message origin that identifies the session.
            persona_id: Persona to use for the session.
            conversation_id: Target conversation ID or None for the current one.
        """
        await self.update_conversation(
            unified_msg_origin=unified_msg_origin,
            conversation_id=conversation_id,
            persona_id=persona_id,
        )

    async def add_message_pair(
        self,
        cid: str,
        user_message: UserMessageSegment | dict,
        assistant_message: AssistantMessageSegment | dict,
    ) -> None:
        """Add a user-assistant message pair to the conversation history.

        Args:
            cid (str): Conversation ID
            user_message (UserMessageSegment | dict): OpenAI-format user message object or dict
            assistant_message (AssistantMessageSegment | dict): OpenAI-format assistant message object or dict

        Raises:
            Exception: If the conversation with the given ID is not found
        """
        snapshot = await self.event_store.read(cid, include_history=False)
        if snapshot is None:
            raise ValueError(f"Conversation with id {cid} not found")
        messages = [
            dump_messages([m], include_temporary=True)[0]
            if isinstance(m, Message)
            else m
            for m in (user_message, assistant_message)
        ]
        await self.event_store.append(
            cid,
            [
                {"type": "message.appended", "payload": {"message": message}}
                for message in messages
            ],
            expected_leaf=snapshot.revision.leaf_event_id,
        )

    async def get_human_readable_context(
        self,
        unified_msg_origin: str,
        conversation_id: str,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[str], int]:
        """获取人类可读的上下文.

        Args:
            unified_msg_origin (str): 统一的消息来源字符串。格式为 platform_name:message_type:session_id
            conversation_id (str): 对话 ID, 是 uuid 格式的字符串
            page (int): 页码
            page_size (int): 每页大小

        """
        conversation = await self.get_conversation_record(conversation_id)
        if not conversation:
            return [], 0
        history = conversation.content or []

        # contexts_groups 存放按顺序的段落（每个段落是一个 str 列表），
        # 之后会被展平成一个扁平的 str 列表返回。
        contexts_groups: list[list[str]] = []
        temp_contexts: list[str] = []
        for record in history:
            if record["role"] == "user":
                temp_contexts.append(f"User: {record['content']}")
            elif record["role"] == "assistant":
                if record.get("content"):
                    temp_contexts.append(f"Assistant: {record['content']}")
                elif "tool_calls" in record:
                    tool_calls_str = json.dumps(
                        record["tool_calls"],
                        ensure_ascii=False,
                    )
                    temp_contexts.append(f"Assistant: [函数调用] {tool_calls_str}")
                else:
                    temp_contexts.append("Assistant: [未知的内容]")
                contexts_groups.insert(0, temp_contexts)
                temp_contexts = []

        # 展平分组后的 contexts 列表为单层字符串列表
        contexts = [item for sublist in contexts_groups for item in sublist]

        # 计算分页
        paged_contexts = contexts[(page - 1) * page_size : page * page_size]
        total_pages = len(contexts) // page_size
        if len(contexts) % page_size != 0:
            total_pages += 1

        return paged_contexts, total_pages
