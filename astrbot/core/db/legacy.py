"""Compatibility for callers of the original flat database API."""

from datetime import datetime
from typing import Any, Unpack

from deprecated import deprecated

from astrbot.core.sentinels import NOT_GIVEN, NotGiven

from .database import SQLAlchemyDatabase
from .models import (
    ApiKey,
    Attachment,
    ChatUIProject,
    CommandConfig,
    CommandConflict,
    ConversationRead,
    ConversationRevision,
    CronJob,
    Persona,
    PersonaFolder,
    PlatformMessageHistory,
    PlatformSession,
    PlatformStat,
    Preference,
    ProviderStat,
    SessionProjectRelation,
    UmoAlias,
    UmoSender,
    WebChatThread,
)
from .repositories.conversations import ConversationFilters, SessionConversation
from .repositories.cron_jobs import CRON_FIELD_NOT_SET, CronFieldNotSet
from .repositories.platform_sessions import SessionWithProject


class BaseDatabase(SQLAlchemyDatabase):
    """Preserve historical database entry points for plugins.

    Application services depend on Database and compose operations in a unit
    of work. Each legacy call opens its own scope as before.
    """

    async def insert_platform_stats(
        self,
        platform_id: str,
        platform_type: str,
        count: int = 1,
        timestamp: datetime | None = None,
    ) -> None:
        """Insert a new platform statistic record."""
        async with self.write() as uow:
            return await uow.statistics.record_platform(
                platform_id, platform_type, count, timestamp
            )

    async def count_platform_stats(self) -> int:
        """Count the number of platform statistics records."""
        async with self.read() as uow:
            return await uow.statistics.count_platform()

    async def get_platform_stats(self, offset_sec: int = 86400) -> list[PlatformStat]:
        """Get platform statistics within the specified offset in seconds."""
        async with self.read() as uow:
            return await uow.statistics.aggregate_platform(offset_sec)

    @deprecated(
        version="4.30.0",
        reason="Managed Chat Providers record request usage automatically.",
    )
    async def insert_provider_stat(
        self,
        *,
        umo: str,
        provider_id: str,
        provider_model: str | None = None,
        conversation_id: str | None = None,
        status: str = "completed",
        stats: dict | None = None,
        agent_type: str = "internal",
    ) -> ProviderStat:
        """Insert a legacy provider statistic for an Agent turn."""
        async with self.write() as uow:
            return await uow.statistics.record_provider(
                umo=umo,
                provider_id=provider_id,
                provider_model=provider_model,
                conversation_id=conversation_id,
                status=status,
                stats=stats,
                agent_type=agent_type,
            )

    async def get_conversations(
        self,
        user_id: str | None = None,
        platform_id: str | None = None,
        *,
        include_history: bool = True,
    ) -> list[ConversationRead]:
        """List main conversations, optionally skipping message projection."""
        async with self.read(consistent_read=True) as uow:
            return await uow.conversations.list_for_user(
                user_id, platform_id, include_history=include_history
            )

    async def get_main_conversation_owner(self, cid: str) -> str | None:
        """Return the owning UMO for an accessible main conversation."""
        async with self.read() as uow:
            return await uow.conversations.main_owner(cid)

    async def get_conversation_by_id(
        self, cid: str, *, include_history: bool = True
    ) -> ConversationRead | None:
        """Get a specific conversation by its ID."""
        async with self.read(consistent_read=True) as uow:
            return await uow.conversations.get(cid, include_history=include_history)

    async def get_all_conversations(
        self, page: int = 1, page_size: int = 20
    ) -> list[ConversationRead]:
        """Get all conversations with pagination."""
        async with self.read(consistent_read=True) as uow:
            return await uow.conversations.list_all(page, page_size)

    async def get_filtered_conversations(
        self,
        page: int = 1,
        page_size: int = 20,
        platform_ids: list[str] | None = None,
        search_query: str = "",
        include_history: bool = True,
        **kwargs: Unpack[ConversationFilters],
    ) -> tuple[list[ConversationRead], int]:
        """Filter conversations by platform IDs and search text."""
        async with self.read(consistent_read=True) as uow:
            return await uow.conversations.search(
                page, page_size, platform_ids, search_query, include_history, **kwargs
            )

    async def get_conversation_platform_ids(self) -> list[str]:
        """Return distinct platform IDs referenced by conversation history."""
        async with self.read() as uow:
            return await uow.conversations.platform_ids()

    async def create_conversation(
        self,
        user_id: str,
        platform_id: str,
        content: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
        cid: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
    ) -> ConversationRead:
        """Create a new conversation."""
        async with self.write() as uow:
            return await uow.conversations.create(
                user_id,
                platform_id,
                content,
                title,
                persona_id,
                cid,
                created_at,
                updated_at,
            )

    async def update_conversation(
        self,
        cid: str,
        title: str | None = None,
        persona_id: str | None = None,
        content: list[dict] | None = None,
        token_usage: int | None = None,
        *,
        expected_revision: ConversationRevision | None = None,
        return_result: bool = True,
    ) -> ConversationRead | None:
        """Update a conversation and optionally read back its full history.

        Args:
            cid: Public conversation ID.
            title: New title, if provided.
            persona_id: New persona, if provided.
            content: Replacement history, if provided.
            token_usage: Updated token count, if provided.
            expected_revision: Optional required revision for this write.
            return_result: Whether to load the updated conversation after writing.

        Returns:
            The updated conversation, or None if missing or not requested.
        """
        async with self.write() as uow:
            return await uow.conversations.update(
                cid,
                title,
                persona_id,
                content,
                token_usage,
                expected_revision=expected_revision,
                return_result=return_result,
            )

    async def delete_conversation(self, cid: str) -> None:
        """Delete a conversation by its ID."""
        async with self.write() as uow:
            return await uow.conversations.delete(cid)

    async def delete_conversations_by_user_id(self, user_id: str) -> None:
        """Delete all conversations for a specific user."""
        async with self.write() as uow:
            return await uow.conversations.delete_for_user(user_id)

    async def insert_platform_message_history(
        self,
        platform_id: str,
        user_id: str,
        content: dict,
        sender_id: str | None = None,
        sender_name: str | None = None,
        turn_id: str | None = None,
        max_messages: int | None = None,
    ) -> PlatformMessageHistory:
        """Insert a new platform message history record."""
        async with self.write() as uow:
            return await uow.message_history.add(
                platform_id,
                user_id,
                content,
                sender_id,
                sender_name,
                turn_id,
                max_messages,
            )

    async def update_platform_message_history(
        self, message_id: int, content: dict | None = None, turn_id: str | None = None
    ) -> None:
        """Update a platform message history record."""
        async with self.write() as uow:
            return await uow.message_history.update(message_id, content, turn_id)

    async def delete_platform_message_history_by_id(self, message_id: int) -> None:
        """Delete a platform message history record by ID."""
        async with self.write() as uow:
            return await uow.message_history.delete(message_id)

    async def delete_platform_message_offset(
        self, platform_id: str, user_id: str, offset_sec: int = 86400
    ) -> None:
        """Delete platform message history records newer than the specified offset."""
        async with self.write() as uow:
            return await uow.message_history.delete_recent(
                platform_id, user_id, offset_sec
            )

    async def get_platform_message_history(
        self, platform_id: str, user_id: str, page: int = 1, page_size: int = 20
    ) -> list[PlatformMessageHistory]:
        """Get platform message history records."""
        async with self.read() as uow:
            return await uow.message_history.list_messages(
                platform_id, user_id, page, page_size
            )

    async def count_platform_message_history(
        self, platform_id: str, user_id: str
    ) -> int:
        """Count platform message history records for a scope."""
        async with self.read() as uow:
            return await uow.message_history.count(platform_id, user_id)

    async def get_platform_message_history_by_id(
        self, message_id: int
    ) -> PlatformMessageHistory | None:
        """Get a platform message history record by its ID."""
        async with self.read() as uow:
            return await uow.message_history.get(message_id)

    async def create_webchat_thread(
        self,
        creator: str,
        parent_session_id: str,
        parent_message_id: int,
        base_event_id: str,
        selected_text: str,
    ) -> WebChatThread:
        """Create a WebChat side thread."""
        async with self.write() as uow:
            return await uow.webchat_threads.create(
                creator,
                parent_session_id,
                parent_message_id,
                base_event_id,
                selected_text,
            )

    async def get_webchat_thread_by_id(self, thread_id: str) -> WebChatThread | None:
        """Get a WebChat side thread by thread_id."""
        async with self.read() as uow:
            return await uow.webchat_threads.get(thread_id)

    async def get_webchat_threads_by_parent_session(
        self, parent_session_id: str, creator: str | None = None
    ) -> list[WebChatThread]:
        """Get side threads for a parent WebChat session."""
        async with self.read() as uow:
            return await uow.webchat_threads.list_by_parent(parent_session_id, creator)

    async def get_webchat_thread_by_parent_message_and_text(
        self,
        parent_session_id: str,
        parent_message_id: int,
        selected_text: str,
        creator: str | None = None,
    ) -> WebChatThread | None:
        """Get an existing side thread for the same selected text."""
        async with self.read() as uow:
            return await uow.webchat_threads.find_by_selection(
                parent_session_id, parent_message_id, selected_text, creator
            )

    async def delete_webchat_thread(self, thread_id: str) -> None:
        """Delete a WebChat side thread."""
        async with self.write() as uow:
            return await uow.webchat_threads.delete(thread_id)

    async def delete_webchat_threads_by_parent_session(
        self, parent_session_id: str
    ) -> list[str]:
        """Delete side threads for a parent WebChat session."""
        async with self.write() as uow:
            return await uow.webchat_threads.delete_for_session(parent_session_id)

    async def delete_webchat_threads_by_parent_message_ids(
        self, parent_session_id: str, parent_message_ids: list[int]
    ) -> list[str]:
        """Delete side threads linked to parent message IDs."""
        async with self.write() as uow:
            return await uow.webchat_threads.delete_for_messages(
                parent_session_id, parent_message_ids
            )

    async def insert_attachment(
        self, path: str, type: str, mime_type: str
    ) -> Attachment:
        """Insert a new attachment record."""
        async with self.write() as uow:
            return await uow.attachments.create(path, type, mime_type)

    async def get_attachment_by_id(self, attachment_id: str) -> Attachment | None:
        """Get an attachment by its ID."""
        async with self.read() as uow:
            return await uow.attachments.get(attachment_id)

    async def get_attachments(self, attachment_ids: list[str]) -> list[Attachment]:
        """Get multiple attachments by their IDs."""
        if not attachment_ids:
            return []
        async with self.read() as uow:
            return await uow.attachments.get_many(attachment_ids)

    async def delete_attachment(self, attachment_id: str) -> bool:
        """Delete an attachment by its ID."""
        async with self.write() as uow:
            return await uow.attachments.delete(attachment_id)

    async def delete_attachments(self, attachment_ids: list[str]) -> int:
        """Delete multiple attachments by their IDs."""
        if not attachment_ids:
            return 0
        async with self.write() as uow:
            return await uow.attachments.delete_many(attachment_ids)

    async def create_api_key(
        self,
        name: str,
        key_hash: str,
        key_prefix: str,
        scopes: list[str] | None,
        created_by: str,
        expires_at: datetime | None = None,
    ) -> ApiKey:
        """Create a new API key record."""
        async with self.write() as uow:
            return await uow.api_keys.create(
                name, key_hash, key_prefix, scopes, created_by, expires_at
            )

    async def list_api_keys(self) -> list[ApiKey]:
        """List all API keys."""
        async with self.read() as uow:
            return await uow.api_keys.list_all()

    async def get_api_key_by_id(self, key_id: str) -> ApiKey | None:
        """Get an API key by key_id."""
        async with self.read() as uow:
            return await uow.api_keys.get(key_id)

    async def get_active_api_key_by_hash(self, key_hash: str) -> ApiKey | None:
        """Get an active API key by hash (not revoked, not expired)."""
        async with self.read() as uow:
            return await uow.api_keys.get_active_by_hash(key_hash)

    async def touch_api_key(self, key_id: str) -> None:
        """Update last_used_at of an API key."""
        async with self.write() as uow:
            return await uow.api_keys.touch(key_id)

    async def revoke_api_key(self, key_id: str) -> bool:
        """Revoke an API key."""
        async with self.write() as uow:
            return await uow.api_keys.revoke(key_id)

    async def delete_api_key(self, key_id: str) -> bool:
        """Delete an API key."""
        async with self.write() as uow:
            return await uow.api_keys.delete(key_id)

    async def insert_persona(
        self,
        persona_id: str,
        system_prompt: str,
        begin_dialogs: list[str] | None = None,
        tools: list[str | dict] | None = None,
        skills: list[str | dict] | None = None,
        custom_error_message: str | None = None,
        folder_id: str | None = None,
        sort_order: int = 0,
    ) -> Persona:
        """Insert a new persona record."""
        async with self.write() as uow:
            return await uow.personas.create(
                persona_id,
                system_prompt,
                begin_dialogs,
                tools,
                skills,
                custom_error_message,
                folder_id,
                sort_order,
            )

    async def get_persona_by_id(self, persona_id: str) -> Persona | None:
        """Get a persona by its ID."""
        async with self.read() as uow:
            return await uow.personas.get(persona_id)

    async def get_personas(self) -> list[Persona]:
        """Get all personas for a specific bot."""
        async with self.read() as uow:
            return await uow.personas.list_all()

    async def update_persona(
        self,
        persona_id: str,
        system_prompt: str | None = None,
        begin_dialogs: list[str] | None = None,
        tools: list[str | dict] | None | NotGiven = NOT_GIVEN,
        skills: list[str | dict] | None | NotGiven = NOT_GIVEN,
        custom_error_message: str | None | NotGiven = NOT_GIVEN,
    ) -> Persona | None:
        """Update a persona's system prompt or begin dialogs."""
        async with self.write() as uow:
            return await uow.personas.update(
                persona_id,
                system_prompt,
                begin_dialogs,
                tools,
                skills,
                custom_error_message,
            )

    async def delete_persona(self, persona_id: str) -> None:
        """Delete a persona by its ID."""
        async with self.write() as uow:
            return await uow.personas.delete(persona_id)

    async def insert_persona_folder(
        self,
        name: str,
        parent_id: str | None = None,
        description: str | None = None,
        sort_order: int = 0,
    ) -> PersonaFolder:
        """Insert a new persona folder."""
        async with self.write() as uow:
            return await uow.personas.create_folder(
                name, parent_id, description, sort_order
            )

    async def get_persona_folder_by_id(self, folder_id: str) -> PersonaFolder | None:
        """Get a persona folder by its folder_id."""
        async with self.read() as uow:
            return await uow.personas.get_folder(folder_id)

    async def get_persona_folders(
        self, parent_id: str | None = None
    ) -> list[PersonaFolder]:
        """Get all persona folders, optionally filtered by parent_id."""
        async with self.read() as uow:
            return await uow.personas.list_folders(parent_id)

    async def get_all_persona_folders(self) -> list[PersonaFolder]:
        """Get all persona folders."""
        async with self.read() as uow:
            return await uow.personas.list_all_folders()

    async def update_persona_folder(
        self,
        folder_id: str,
        name: str | None = None,
        parent_id: str | None | NotGiven = NOT_GIVEN,
        description: str | None | NotGiven = NOT_GIVEN,
        sort_order: int | None = None,
    ) -> PersonaFolder | None:
        """Update a persona folder."""
        async with self.write() as uow:
            return await uow.personas.update_folder(
                folder_id, name, parent_id, description, sort_order
            )

    async def delete_persona_folder(self, folder_id: str) -> None:
        """Delete a folder, moving its direct personas and child folders to root."""
        async with self.write() as uow:
            return await uow.personas.delete_folder(folder_id)

    async def move_persona_to_folder(
        self, persona_id: str, folder_id: str | None
    ) -> Persona | None:
        """Move a persona to a folder (or root if folder_id is None)."""
        async with self.write() as uow:
            return await uow.personas.move_to_folder(persona_id, folder_id)

    async def get_personas_by_folder(
        self, folder_id: str | None = None
    ) -> list[Persona]:
        """Get all personas in a specific folder."""
        async with self.read() as uow:
            return await uow.personas.list_by_folder(folder_id)

    async def batch_update_sort_order(self, items: list[dict]) -> None:
        """Batch update sort_order for personas and/or folders."""
        async with self.write() as uow:
            return await uow.personas.update_sort_order(items)

    async def insert_preference_or_update(
        self, scope: str, scope_id: str, key: str, value: dict
    ) -> Preference:
        """Insert a new preference record or update if it exists."""
        async with self.write() as uow:
            return await uow.preferences.set(scope, scope_id, key, value)

    async def get_preference(
        self, scope: str, scope_id: str, key: str
    ) -> Preference | None:
        """Get a preference by key."""
        async with self.read() as uow:
            return await uow.preferences.get(scope, scope_id, key)

    async def get_preferences(
        self,
        scope: str | None = None,
        scope_id: str | None = None,
        key: str | None = None,
    ) -> list[Preference]:
        """Get preferences, optionally filtered by scope, scope ID, or key."""
        async with self.read() as uow:
            return await uow.preferences.list_entries(scope, scope_id, key)

    async def get_preferences_page(
        self, scope: str, scope_id: str, after: str | None
    ) -> tuple[list[tuple[str, Any]], bool]:
        """Read a page of preferences ordered by key.

        Args:
            scope: Preference category.
            scope_id: Owner within the category.
            after: Exclusive lower bound, or None for the first page.

        Returns:
            Key-value pairs and whether another row exists.
        """
        async with self.read(consistent_read=True) as uow:
            return await uow.preferences.items_page(scope, scope_id, after)

    async def remove_preference(self, scope: str, scope_id: str, key: str) -> None:
        """Remove a preference by scope ID and key."""
        async with self.write() as uow:
            return await uow.preferences.remove(scope, scope_id, key)

    async def clear_preferences(self, scope: str, scope_id: str) -> None:
        """Clear all preferences for a specific scope ID."""
        async with self.write() as uow:
            return await uow.preferences.clear(scope, scope_id)

    async def get_command_configs(self) -> list[CommandConfig]:
        """Get all stored command configurations."""
        async with self.read() as uow:
            return await uow.commands.list_configs()

    async def get_command_config(self, handler_full_name: str) -> CommandConfig | None:
        """Fetch a single command configuration by handler."""
        async with self.read() as uow:
            return await uow.commands.get_config(handler_full_name)

    async def upsert_command_config(
        self,
        handler_full_name: str,
        plugin_name: str,
        module_path: str,
        original_command: str,
        *,
        resolved_command: str | None = None,
        enabled: bool | None = None,
        keep_original_alias: bool | None = None,
        conflict_key: str | None = None,
        resolution_strategy: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_managed: bool | None = None,
    ) -> CommandConfig:
        """Create or update a command configuration."""
        async with self.write() as uow:
            return await uow.commands.upsert_config(
                handler_full_name,
                plugin_name,
                module_path,
                original_command,
                resolved_command=resolved_command,
                enabled=enabled,
                keep_original_alias=keep_original_alias,
                conflict_key=conflict_key,
                resolution_strategy=resolution_strategy,
                note=note,
                extra_data=extra_data,
                auto_managed=auto_managed,
            )

    async def delete_command_config(self, handler_full_name: str) -> None:
        """Delete a single command configuration."""
        async with self.write() as uow:
            return await uow.commands.delete_config(handler_full_name)

    async def delete_command_configs(self, handler_full_names: list[str]) -> None:
        """Bulk delete command configurations."""
        async with self.write() as uow:
            return await uow.commands.delete_configs(handler_full_names)

    async def list_command_conflicts(
        self, status: str | None = None
    ) -> list[CommandConflict]:
        """List recorded command conflict entries."""
        async with self.read() as uow:
            return await uow.commands.list_conflicts(status)

    async def upsert_command_conflict(
        self,
        conflict_key: str,
        handler_full_name: str,
        plugin_name: str,
        *,
        status: str | None = None,
        resolution: str | None = None,
        resolved_command: str | None = None,
        note: str | None = None,
        extra_data: dict | None = None,
        auto_generated: bool | None = None,
    ) -> CommandConflict:
        """Create or update a conflict record."""
        async with self.write() as uow:
            return await uow.commands.upsert_conflict(
                conflict_key,
                handler_full_name,
                plugin_name,
                status=status,
                resolution=resolution,
                resolved_command=resolved_command,
                note=note,
                extra_data=extra_data,
                auto_generated=auto_generated,
            )

    async def delete_command_conflicts(self, ids: list[int]) -> None:
        """Delete conflict records."""
        async with self.write() as uow:
            return await uow.commands.delete_conflicts(ids)

    async def get_session_conversations(
        self,
        page: int = 1,
        page_size: int = 20,
        search_query: str | None = None,
        platform: str | None = None,
    ) -> tuple[list[SessionConversation], int]:
        """Get paginated session conversations with joined conversation and persona details."""
        async with self.read(consistent_read=True) as uow:
            return await uow.conversations.list_sessions(
                page, page_size, search_query, platform
            )

    async def create_cron_job(
        self,
        name: str,
        job_type: str,
        cron_expression: str | None,
        *,
        interval_seconds: int | None = None,
        interval_anchor_at: datetime | None = None,
        timezone: str | None = None,
        payload: dict | None = None,
        description: str | None = None,
        enabled: bool = True,
        persistent: bool = True,
        run_once: bool = False,
        status: str | None = None,
        job_id: str | None = None,
    ) -> CronJob:
        """Create and persist a cron job definition."""
        async with self.write() as uow:
            return await uow.cron_jobs.create(
                name,
                job_type,
                cron_expression,
                interval_seconds=interval_seconds,
                interval_anchor_at=interval_anchor_at,
                timezone=timezone,
                payload=payload,
                description=description,
                enabled=enabled,
                persistent=persistent,
                run_once=run_once,
                status=status,
                job_id=job_id,
            )

    async def update_cron_job(
        self,
        job_id: str,
        *,
        name: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        cron_expression: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        interval_seconds: int | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        interval_anchor_at: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        timezone: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        payload: dict | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        description: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        enabled: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        persistent: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        run_once: bool | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        status: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        next_run_time: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        last_run_at: datetime | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
        last_error: str | None | CronFieldNotSet = CRON_FIELD_NOT_SET,
    ) -> CronJob | None:
        """Update fields of a cron job by job_id."""
        async with self.write() as uow:
            return await uow.cron_jobs.update(
                job_id,
                name=name,
                cron_expression=cron_expression,
                interval_seconds=interval_seconds,
                interval_anchor_at=interval_anchor_at,
                timezone=timezone,
                payload=payload,
                description=description,
                enabled=enabled,
                persistent=persistent,
                run_once=run_once,
                status=status,
                next_run_time=next_run_time,
                last_run_at=last_run_at,
                last_error=last_error,
            )

    async def delete_cron_job(self, job_id: str) -> None:
        """Delete a cron job by its public job_id."""
        async with self.write() as uow:
            return await uow.cron_jobs.delete(job_id)

    async def get_cron_job(self, job_id: str) -> CronJob | None:
        """Fetch a cron job by job_id."""
        async with self.read() as uow:
            return await uow.cron_jobs.get(job_id)

    async def list_cron_jobs(self, job_type: str | None = None) -> list[CronJob]:
        """List cron jobs, optionally filtered by job_type."""
        async with self.read() as uow:
            return await uow.cron_jobs.list_jobs(job_type)

    async def create_platform_session(
        self,
        creator: str,
        platform_id: str = "webchat",
        session_id: str | None = None,
        display_name: str | None = None,
        is_group: int = 0,
    ) -> PlatformSession:
        """Create a new Platform session."""
        async with self.write() as uow:
            return await uow.platform_sessions.create(
                creator, platform_id, session_id, display_name, is_group
            )

    async def get_platform_session_by_id(
        self, session_id: str
    ) -> PlatformSession | None:
        """Get a Platform session by its ID."""
        async with self.read() as uow:
            return await uow.platform_sessions.get(session_id)

    async def get_platform_sessions_by_ids(
        self, session_ids: list[str]
    ) -> list[PlatformSession]:
        """Get platform sessions by IDs."""
        async with self.read() as uow:
            return await uow.platform_sessions.get_many(session_ids)

    async def get_platform_sessions_by_creator(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> list[SessionWithProject]:
        """List platform sessions for a creator and optional platform."""
        async with self.read() as uow:
            return await uow.platform_sessions.list_by_creator(
                creator, platform_id, page, page_size
            )

    async def get_platform_sessions_by_creator_paginated(
        self,
        creator: str,
        platform_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_project_sessions: bool = False,
    ) -> tuple[list[SessionWithProject], int]:
        """Get paginated platform sessions for a creator with a total count."""
        async with self.read(consistent_read=True) as uow:
            return await uow.platform_sessions.list_page(
                creator, platform_id, page, page_size, exclude_project_sessions
            )

    async def update_platform_session(
        self, session_id: str, display_name: str | None = None
    ) -> None:
        """Update a Platform session's updated_at timestamp and optionally display_name."""
        async with self.write() as uow:
            return await uow.platform_sessions.update(session_id, display_name)

    async def delete_platform_session(self, session_id: str) -> None:
        """Delete a Platform session by its ID."""
        async with self.write() as uow:
            return await uow.platform_sessions.delete(session_id)

    async def upsert_umo_alias(
        self,
        umo: str,
        creator_sender_id: str,
        auto_name: str | None,
        user_alias: str | None,
    ) -> UmoAlias:
        """Create or replace user-controlled alias metadata for a UMO."""
        async with self.write() as uow:
            return await uow.umo.upsert_alias(
                umo, creator_sender_id, auto_name, user_alias
            )

    async def upsert_umo_auto_name(
        self, umo: str, creator_sender_id: str, auto_name: str
    ) -> None:
        """Persist an automatic UMO name without changing its manual alias."""
        async with self.write() as uow:
            return await uow.umo.upsert_auto_name(umo, creator_sender_id, auto_name)

    async def get_umo_alias(self, umo: str) -> UmoAlias | None:
        """Get alias metadata for one UMO."""
        async with self.read() as uow:
            return await uow.umo.get_alias(umo)

    async def get_umo_aliases(self, umos: list[str] | None = None) -> list[UmoAlias]:
        """Get alias metadata, optionally restricted to a UMO list."""
        async with self.read() as uow:
            return await uow.umo.get_aliases(umos)

    async def upsert_umo_sender(
        self, umo: str, sender_id: str, sender_name: str
    ) -> None:
        """Insert a sender or update a changed, nonempty name."""
        async with self.write() as uow:
            return await uow.umo.upsert_sender(umo, sender_id, sender_name)

    async def get_umo_senders(
        self,
        search: str = "",
        limit: int = 50,
        sender_ids: list[str] | None = None,
        offset: int = 0,
    ) -> list[tuple[UmoSender, UmoAlias | None]]:
        """Search sender metadata joined to session aliases."""
        async with self.read() as uow:
            return await uow.umo.list_senders(search, limit, sender_ids, offset)

    async def create_chatui_project(
        self,
        creator: str,
        title: str,
        emoji: str | None = "📁",
        description: str | None = None,
        workspace_type: str = "session",
        workspace_path: str | None = None,
    ) -> ChatUIProject:
        """Create a new ChatUI project."""
        async with self.write() as uow:
            return await uow.projects.create(
                creator, title, emoji, description, workspace_type, workspace_path
            )

    async def get_chatui_project_by_id(self, project_id: str) -> ChatUIProject | None:
        """Get a ChatUI project by its ID."""
        async with self.read() as uow:
            return await uow.projects.get(project_id)

    async def get_chatui_projects_by_creator(
        self, creator: str, page: int = 1, page_size: int = 100
    ) -> list[ChatUIProject]:
        """Get all ChatUI projects for a specific creator."""
        async with self.read() as uow:
            return await uow.projects.list_by_creator(creator, page, page_size)

    async def update_chatui_project(
        self,
        project_id: str,
        title: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
        workspace_type: str | None = None,
        workspace_path: str | None = None,
    ) -> None:
        """Update a ChatUI project."""
        async with self.write() as uow:
            return await uow.projects.update(
                project_id, title, emoji, description, workspace_type, workspace_path
            )

    async def delete_chatui_project(self, project_id: str) -> None:
        """Delete a ChatUI project by its ID."""
        async with self.write() as uow:
            return await uow.projects.delete(project_id)

    async def add_session_to_project(
        self, session_id: str, project_id: str
    ) -> SessionProjectRelation:
        """Add a session to a project."""
        async with self.write() as uow:
            return await uow.projects.add_session(session_id, project_id)

    async def remove_session_from_project(self, session_id: str) -> None:
        """Remove a session from its project."""
        async with self.write() as uow:
            return await uow.projects.remove_session(session_id)

    async def get_project_sessions(
        self, project_id: str, page: int = 1, page_size: int = 100
    ) -> list[PlatformSession]:
        """Get all sessions in a project."""
        async with self.read() as uow:
            return await uow.projects.list_sessions(project_id, page, page_size)

    async def get_project_by_session(
        self, session_id: str, creator: str
    ) -> ChatUIProject | None:
        """Get the project that a session belongs to."""
        async with self.read() as uow:
            return await uow.projects.get_by_session(session_id, creator)
