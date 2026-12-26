"""Selective cleanup of data owned by one platform adapter instance."""

import asyncio

from astrbot.core.config_bindings import BINDING_KEY
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.db.repositories.preferences import PreferenceRepository
from astrbot.core.utils.trace_store import TraceConfig, get_trace_store
from astrbot.dashboard.schemas import BotCleanupTarget
from astrbot.dashboard.services.session_management_service import (
    AVAILABLE_SESSION_RULE_KEYS,
)


async def _clean_preferences(
    repository: PreferenceRepository, bot_id: str, targets: set[BotCleanupTarget]
) -> None:
    """Remove selected settings while preserving unrelated fields in shared records."""
    if "preferences" in targets:
        preserved = {BINDING_KEY}
        if "custom_rules" not in targets:
            preserved.update(AVAILABLE_SESSION_RULE_KEYS)
        await repository.remove_for_platform(bot_id, "umo", preserve_keys=preserved)
        await repository.remove_for_platform(bot_id, "lark")
        await repository.remove_for_platform(
            bot_id, "global", only_keys={"dingtalk_staffid"}
        )

        entry = await repository.get("unknown", "unknown", "session_groups")
        if entry:
            groups = {
                group_id: {
                    **group,
                    "umos": [
                        umo
                        for umo in group.get("umos", [])
                        if umo.partition(":")[0] != bot_id
                    ],
                }
                for group_id, group in entry.value["val"].items()
            }
            await repository.set(
                "unknown", "unknown", "session_groups", {"val": groups}
            )
    else:
        keys = set(AVAILABLE_SESSION_RULE_KEYS) if "custom_rules" in targets else set()
        if "conversations" in targets:
            keys.add("sel_conv_id")
        if keys:
            await repository.remove_for_platform(bot_id, "umo", only_keys=keys)

    if targets & {"custom_rules", "routing"}:
        for entry in await repository.list_for_platform(bot_id, "umo", BINDING_KEY):
            binding = dict(entry.value["val"])
            if "custom_rules" in targets:
                binding["overrides"] = {}
            if "routing" in targets:
                binding["profile_id"] = None
            if binding.get("overrides") or binding.get("profile_id") is not None:
                await repository.set(
                    "umo", entry.scope_id, BINDING_KEY, {"val": binding}
                )
            else:
                await repository.remove("umo", entry.scope_id, BINDING_KEY)


async def delete_bot_data(
    core: AstrBotCoreLifecycle, bot_id: str, targets: set[BotCleanupTarget]
) -> None:
    """Remove selected data without deleting shared resources or other adapters.

    Preferences and history share a transaction. Schedulers, routes and traces
    own separate state. The caller stops incoming and active messages first.

    Args:
        core: Running core and its data managers.
        bot_id: Exact adapter instance ID, matched case-sensitively.
        targets: Explicitly selected cleanup categories.

    Raises:
        Exception: A storage or scheduler operation fails; the caller retains
            the adapter configuration so cleanup can be retried.
    """
    if "cron_jobs" in targets:
        async with core.db.read() as uow:
            jobs = await uow.cron_jobs.list_jobs()
        for job in jobs:
            session = (job.payload or {}).get("session")
            if isinstance(session, str) and session.partition(":")[0] == bot_id:
                if core.cron_manager:
                    await core.cron_manager.delete_job(job.job_id)
                else:
                    async with core.db.write() as uow:
                        await uow.cron_jobs.delete(job.job_id)

    if "stats" in targets:
        await core.db.chat_usage_writer.flush()

    settings = targets & {"custom_rules", "preferences", "conversations", "routing"}
    if settings:
        # Drain the overlay before taking the SQLite writer. A rollback leaves
        # uncached reads pointing at the original rows.
        await core.preferences.flush()

        def affected(scope: str, owner: str, key: str) -> bool:
            if scope == "unknown" and owner == "unknown" and key == "session_groups":
                return "preferences" in targets
            return scope in {"umo", "global", "lark"} and owner.startswith(f"{bot_id}:")

        core.preferences.invalidate_cache(matches=affected)

    if settings or targets & {"message_history", "stats"}:
        async with core.db.write() as uow:
            if settings:
                await _clean_preferences(uow.preferences, bot_id, targets)
            if "conversations" in targets:
                await uow.conversations.delete_for_platform(bot_id)
            if "message_history" in targets:
                await uow.message_history.delete_for_platform(bot_id)
                await uow.umo.delete_for_platform(bot_id)
            if "stats" in targets:
                await uow.statistics.delete_usage_for_platform(bot_id)

    if targets & {"preferences", "conversations"}:
        manager = core.conversation_manager
        for umo in list(manager.session_conversations):
            if umo.partition(":")[0] == bot_id:
                manager.session_conversations.pop(umo, None)
        if "conversations" in targets and manager.on_platform_conversations_deleted:
            manager.on_platform_conversations_deleted(bot_id)

    if "routing" in targets:
        router = core.umop_config_router
        await router.update_routing_data(
            {
                pattern: config_id
                for pattern, config_id in router.umop_to_conf_id.items()
                if pattern.partition(":")[0] != bot_id
            }
        )

    if "traces" in targets:
        store = get_trace_store(TraceConfig.from_config(core.astrbot_config))
        await asyncio.to_thread(store.clear_history, platform_id=bot_id)
