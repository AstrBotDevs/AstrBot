"""Check native session admission before the first model turn."""

from uuid import uuid4

import pytest

from astrbot.core.agent.config import StoredAgentConfig
from astrbot.core.agent.config_store import AgentConfigStore
from astrbot.core.agent.runtime import AgentSessionRef
from astrbot.core.astr_agent_runtime import AstrAgentRuntime
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.astr_agent_runtime.subagents.store import AgentScope, SubAgentStore
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config.agent import normalize_agent
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.cron import CronJobManager
from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager
from astrbot.core.persona_mgr import PersonaManager
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform_message_history_mgr import PlatformMessageHistoryManager
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.star.context import Context
from astrbot.core.umop_config_router import UmopConfigRouter
from astrbot.core.utils.shared_preferences import SharedPreferences


@pytest.mark.asyncio
async def test_spawn_uses_only_selected_agent_without_config_id(
    database, astrbot_config, event_queue
):
    configs = AgentConfigStore(database)
    selected = StoredAgentConfig(
        config_id=str(uuid4()),
        name="Researcher",
        runtime="astrbot",
        config={"model": {"provider_id": "ollama"}},
    )
    await configs.save(selected)
    astrbot_config["agent"] = normalize_agent({"runtime": "astrbot"})
    policy = astrbot_config["agent"]["config"]["subagents"]
    policy.update(enabled=True, config_ids=[selected.config_id], allow_generic=False)

    prefs = SharedPreferences(database)
    await prefs.initialize()
    profiles = AstrBotConfigManager(astrbot_config, UmopConfigRouter(prefs), prefs)
    await profiles.initialize()
    personas = PersonaManager(database, profiles)
    providers = ProviderManager(profiles, database, personas)
    provider = ProviderOpenAIOfficial(
        {
            "type": "openai_chat_completion",
            "id": "ollama",
            "api_base": "http://localhost:11434/v1",
            "key": ["ollama"],
        },
        {},
    )
    providers.provider_insts.append(provider)
    providers.curr_provider_inst = provider
    context = Context(
        event_queue,
        astrbot_config,
        database,
        providers,
        PlatformManager(astrbot_config, event_queue),
        ConversationManager(database, profiles),
        PlatformMessageHistoryManager(database),
        personas,
        profiles,
        KnowledgeBaseManager(providers),
        CronJobManager(database),
    )
    event = AgentWakeupEvent(
        context=context,
        session=MessageSession.from_str("webchat:FriendMessage:research"),
        platform_meta=PlatformMetadata("webchat", "WebChat", "webchat"),
        source="plugin",
        prompt="Find the original source.",
    )
    service = SubAgentService(
        SubAgentStore(database), {"astrbot": AstrAgentRuntime(context)}, configs
    )
    parent = AgentSessionRef("astrbot", str(uuid4()))
    scope = AgentScope(event.unified_msg_origin, parent.session_id)
    caller = SubAgentContext(
        context=context, event=event, agent_session=parent, subagent_scope=scope
    )
    try:
        receipt = await service.spawn_configured(
            caller, [{"type": "plain", "text": event.message_str}]
        )
        worker = service.store.get(receipt["agent_id"], scope)
        assert receipt["config_id"] == worker.options["config_id"] == selected.config_id
        assert receipt["name"] == selected.name
    finally:
        await service.close()
        await provider.client.close()
        await prefs.close()
