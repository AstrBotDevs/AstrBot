import asyncio
import copy
import os
import traceback
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from deprecated import deprecated

from astrbot.core import astrbot_config, logger, sp
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.db import BaseDatabase
from astrbot.core.session_overrides import PROVIDER_PATHS, update_overrides
from astrbot.core.utils.error_redaction import safe_error

from .entities import ProviderType
from .provider import (
    DecisionProvider,
    EmbeddingProvider,
    Provider,
    Providers,
    RerankProvider,
    STTProvider,
    TTSProvider,
)
from .register import llm_tools, provider_cls_map

if TYPE_CHECKING:
    from ..persona_mgr import PersonaManager


@runtime_checkable
class HasInitialize(Protocol):
    async def initialize(self) -> None: ...


class ProviderManager:
    def __init__(
        self,
        acm: AstrBotConfigManager,
        db_helper: BaseDatabase,
        persona_mgr: "PersonaManager",
    ) -> None:
        self.reload_lock = asyncio.Lock()
        self.resource_lock = asyncio.Lock()
        self.persona_mgr = persona_mgr
        self.acm = acm
        config = acm.confs["default"]
        self.providers_config: list = config["provider"]
        self.provider_sources_config: list = config.get("provider_sources", [])
        self.provider_settings: dict = config["provider_settings"]
        agent_runner = config.get("agent", {})
        agent_runner_config = agent_runner.get("config", {})
        self.default_chat_provider_id = (
            agent_runner_config.get("model", {}).get("provider_id", "")
            if agent_runner.get("runtime") == "astrbot"
            else ""
        )
        self.provider_stt_settings: dict = config.get("provider_stt_settings", {})
        self.provider_tts_settings: dict = config.get("provider_tts_settings", {})

        # 人格相关属性，v4.0.0 版本后被废弃，推荐使用 PersonaManager
        self.default_persona_name = persona_mgr.default_persona

        self.provider_insts: list[Provider] = []
        """Loaded Provider instances."""
        self.stt_provider_insts: list[STTProvider] = []
        """Loaded speech-to-text Provider instances."""
        self.tts_provider_insts: list[TTSProvider] = []
        """Loaded text-to-speech Provider instances."""
        self.embedding_provider_insts: list[EmbeddingProvider] = []
        """Loaded Embedding Provider instances."""
        self.rerank_provider_insts: list[RerankProvider] = []
        """Loaded Rerank Provider instances."""
        self.decision_provider_insts: list[DecisionProvider] = []
        """Loaded decision Provider instances."""
        self.inst_map: dict[
            str,
            Providers,
        ] = {}
        """Provider instance map. Key: provider_id; value: Provider instance."""
        self.llm_tools = llm_tools

        self._startup_provider_types: set[str] = set()
        """Adapter types registered when the startup Provider pass finished."""

        self.curr_provider_inst: Provider | None = None
        """Default Provider instance. Deprecated; use get_using_provider()."""
        self.curr_stt_provider_inst: STTProvider | None = None
        """Default speech-to-text Provider. Deprecated; use get_using_provider()."""
        self.curr_tts_provider_inst: TTSProvider | None = None
        """Default text-to-speech Provider. Deprecated; use get_using_provider()."""
        self.curr_decision_provider_inst: DecisionProvider | None = None
        """Default decision Provider."""
        self.db_helper = db_helper
        self._provider_change_callback: (
            Callable[[str, ProviderType, str | None], None] | None
        ) = None
        self._provider_change_hooks: list[
            Callable[[str, ProviderType, str | None], None]
        ] = []
        self._mcp_init_task: asyncio.Task | None = None

    def set_provider_change_callback(
        self,
        cb: Callable[[str, ProviderType, str | None], None] | None,
    ) -> None:
        # Backward-compatible single-callback setter.
        # This callback coexists with register_provider_change_hook subscriptions.
        self._provider_change_callback = cb

    def register_provider_change_hook(
        self,
        hook: Callable[[str, ProviderType, str | None], None],
    ) -> None:
        if hook not in self._provider_change_hooks:
            self._provider_change_hooks.append(hook)

    def _notify_provider_changed(
        self,
        provider_id: str,
        provider_type: ProviderType,
        umo: str | None,
    ) -> None:
        if self._provider_change_callback is not None:
            try:
                self._provider_change_callback(provider_id, provider_type, umo)
            except Exception as e:
                logger.warning(
                    "Provider change callback failed: provider_id=%s, type=%s, err=%s",
                    provider_id,
                    provider_type,
                    safe_error("", e),
                )
        for hook in list(self._provider_change_hooks):
            if hook is self._provider_change_callback:
                continue
            try:
                hook(provider_id, provider_type, umo)
            except Exception as e:
                logger.warning(
                    "Provider change hook failed: provider_id=%s, type=%s, err=%s",
                    provider_id,
                    provider_type,
                    safe_error("", e),
                )

    @property
    def persona_configs(self) -> list:
        """动态获取最新的 persona 配置"""
        return self.persona_mgr.persona_v3_config

    @property
    def personas(self) -> list:
        """动态获取最新的 personas 列表"""
        return self.persona_mgr.personas_v3

    @property
    @deprecated(reason="Use persona_mgr.get_default_persona_v3() instead.")
    def selected_default_persona(self):
        """动态获取最新的默认选中 persona。已弃用，请使用 context.persona_mgr.get_default_persona_v3()"""
        return self.persona_mgr.selected_default_persona_v3

    async def set_provider(
        self,
        provider_id: str,
        provider_type: ProviderType,
        umo: str | None = None,
    ) -> None:
        """设置提供商。

        Args:
            provider_id (str): 提供商 ID。
            provider_type (ProviderType): 提供商类型。
            umo (str, optional): 用户会话 ID，用于提供商会话隔离。

        Version 4.0.0: 这个版本下已经默认隔离提供商

        """
        if provider_id not in self.inst_map:
            raise ValueError(
                f"Provider {provider_id} does not exist and cannot be set."
            )
        if umo:
            path = PROVIDER_PATHS.get(provider_type.value)
            if path is None:
                raise ValueError(f"Unsupported session provider type: {provider_type}")
            await update_overrides(umo, {path: provider_id})
            self._notify_provider_changed(provider_id, provider_type, umo)
            return
        # 不启用提供商会话隔离模式的情况

        prov = self.inst_map[provider_id]
        if provider_type == ProviderType.TEXT_TO_SPEECH and isinstance(
            prov,
            TTSProvider,
        ):
            self.curr_tts_provider_inst = prov
            await sp.put_async(
                key="curr_provider_tts",
                value=provider_id,
                scope="global",
                scope_id="global",
            )
            self._notify_provider_changed(provider_id, provider_type, umo)
        elif provider_type == ProviderType.SPEECH_TO_TEXT and isinstance(
            prov,
            STTProvider,
        ):
            self.curr_stt_provider_inst = prov
            await sp.put_async(
                key="curr_provider_stt",
                value=provider_id,
                scope="global",
                scope_id="global",
            )
            self._notify_provider_changed(provider_id, provider_type, umo)
        elif provider_type == ProviderType.CHAT_COMPLETION and isinstance(
            prov,
            Provider,
        ):
            self.curr_provider_inst = prov
            await sp.put_async(
                key="curr_provider",
                value=provider_id,
                scope="global",
                scope_id="global",
            )
            self._notify_provider_changed(provider_id, provider_type, umo)
        elif provider_type == ProviderType.DECISION and isinstance(
            prov,
            DecisionProvider,
        ):
            self.curr_decision_provider_inst = prov
            await sp.put_async(
                key="curr_provider_decision",
                value=provider_id,
                scope="global",
                scope_id="global",
            )
            self._notify_provider_changed(provider_id, provider_type, umo)

    async def get_provider_by_id(self, provider_id: str) -> Providers | None:
        """根据提供商 ID 获取提供商实例"""
        return self.inst_map.get(provider_id)

    def _resolve_using_provider(
        self,
        provider_type: ProviderType,
        umo: str | None,
    ) -> Providers | None:
        """Resolve the configured provider with fallbacks.

        Args:
            provider_type: Provider type to resolve.
            umo: User message origin used to load session configuration.

        Returns:
            Resolved provider instance, or None when the provider type is disabled
            or no provider is available.

        Raises:
            ValueError: If provider_type is unsupported.
        """
        provider_id = None
        config = self.acm.get_conf(umo)
        if provider_type == ProviderType.CHAT_COMPLETION:
            agent_runner = config.get("agent", {})
            provider_id = (
                agent_runner.get("config", {}).get("model", {}).get("provider_id")
                if agent_runner.get("runtime") == "astrbot"
                else None
            )
            provider = self.inst_map.get(provider_id)
            if not provider:
                provider = self.provider_insts[0] if self.provider_insts else None
        elif provider_type == ProviderType.SPEECH_TO_TEXT:
            provider_id = config["provider_stt_settings"].get("provider_id")
            if not config["provider_stt_settings"].get("enable"):
                return None
            if not provider_id:
                return None
            provider = self.inst_map.get(provider_id)
            if not provider:
                provider = (
                    self.stt_provider_insts[0] if self.stt_provider_insts else None
                )
        elif provider_type == ProviderType.TEXT_TO_SPEECH:
            provider_id = config["provider_tts_settings"].get("provider_id")
            if not config["provider_tts_settings"].get("enable"):
                return None
            if not provider_id:
                return None
            provider = self.inst_map.get(provider_id)
            if not provider:
                provider = (
                    self.tts_provider_insts[0] if self.tts_provider_insts else None
                )
        elif provider_type == ProviderType.DECISION:
            provider = self.curr_decision_provider_inst or (
                self.decision_provider_insts[0]
                if self.decision_provider_insts
                else None
            )
        else:
            raise ValueError(f"Unknown provider type: {provider_type}")

        if not provider and provider_id:
            logger.warning(
                f"Provider {provider_id} was not found. Its provider or model ID "
                "may have been changed."
            )

        return provider

    @deprecated(reason="Use get_using_provider_async() instead.")
    def get_using_provider(
        self,
        provider_type: ProviderType,
        umo: str | None = None,
    ) -> Providers | None:
        """获取正在使用的提供商实例。

        Args:
            provider_type: 提供商类型。
            umo: 用户会话 ID，用于提供商会话隔离。

        Returns:
            正在使用的提供商实例。
        """
        return self._resolve_using_provider(provider_type, umo)

    async def get_using_provider_async(
        self,
        provider_type: ProviderType,
        umo: str | None = None,
    ) -> Providers | None:
        """Asynchronously get the provider currently in use.

        Args:
            provider_type: Provider type to resolve.
            umo: User message origin used for session-specific preferences.

        Returns:
            Provider instance currently in use, or None if unavailable.
        """
        return self._resolve_using_provider(provider_type, umo)

    async def initialize(self) -> None:
        # 逐个初始化提供商
        for provider_config in self.providers_config:
            try:
                await self.load_provider(provider_config)
            except Exception as e:
                logger.error(traceback.format_exc())
                logger.error(e)

        # Snapshot the adapter types this pass already considered. The
        # post-activation pass only loads adapters registered after this point,
        # so a Provider that failed here is not retried during startup.
        self._startup_provider_types = set(provider_cls_map)

        selected_provider_id = await sp.get_async(
            key="curr_provider",
            default=self.default_chat_provider_id,
            scope="global",
            scope_id="global",
        )
        selected_stt_provider_id = await sp.get_async(
            key="curr_provider_stt",
            default=self.provider_stt_settings.get("provider_id"),
            scope="global",
            scope_id="global",
        )
        selected_tts_provider_id = await sp.get_async(
            key="curr_provider_tts",
            default=self.provider_tts_settings.get("provider_id"),
            scope="global",
            scope_id="global",
        )
        selected_decision_provider_id = await sp.get_async(
            key="curr_provider_decision",
            default=None,
            scope="global",
            scope_id="global",
        )

        temp_provider = (
            self.inst_map.get(selected_provider_id)
            if isinstance(selected_provider_id, str)
            else None
        )
        self.curr_provider_inst = (
            temp_provider if isinstance(temp_provider, Provider) else None
        )
        if not self.curr_provider_inst and self.provider_insts:
            self.curr_provider_inst = self.provider_insts[0]

        temp_stt = (
            self.inst_map.get(selected_stt_provider_id)
            if isinstance(selected_stt_provider_id, str)
            else None
        )
        self.curr_stt_provider_inst = (
            temp_stt if isinstance(temp_stt, STTProvider) else None
        )
        if not self.curr_stt_provider_inst and self.stt_provider_insts:
            self.curr_stt_provider_inst = self.stt_provider_insts[0]

        temp_tts = (
            self.inst_map.get(selected_tts_provider_id)
            if isinstance(selected_tts_provider_id, str)
            else None
        )
        self.curr_tts_provider_inst = (
            temp_tts if isinstance(temp_tts, TTSProvider) else None
        )
        if not self.curr_tts_provider_inst and self.tts_provider_insts:
            self.curr_tts_provider_inst = self.tts_provider_insts[0]

        temp_decision = (
            self.inst_map.get(selected_decision_provider_id)
            if isinstance(selected_decision_provider_id, str)
            else None
        )
        self.curr_decision_provider_inst = (
            temp_decision if isinstance(temp_decision, DecisionProvider) else None
        )
        if not self.curr_decision_provider_inst and self.decision_provider_insts:
            self.curr_decision_provider_inst = self.decision_provider_insts[0]

        async def _init_mcp_clients_bg() -> None:
            try:
                await self.llm_tools.init_mcp_clients()
            except Exception:
                logger.error("MCP init background task failed", exc_info=True)

        if self._mcp_init_task is None or self._mcp_init_task.done():
            self._mcp_init_task = asyncio.create_task(
                _init_mcp_clients_bg(),
                name="provider-manager:mcp-init",
            )

    async def initialize_pending_registered_providers(self) -> None:
        """Load configured Providers whose adapters were registered after startup.

        This pass only considers adapter types that were absent when the
        startup Provider pass finished, so a Provider that failed there is not
        retried during the same startup. Existing Provider instances are never
        reloaded or initialized twice, and a failure in one pending Provider
        does not prevent the others from loading. The pass is called once after
        plugin activation.

        Returns:
            None.
        """
        loaded_provider_ids = []
        for provider_config in self.providers_config:
            # A Provider entry may keep its adapter type and capability on the
            # referenced provider source, so inspect the merged configuration
            # that load_provider instantiates from.
            provider_config = self.get_merged_provider_config(provider_config)
            provider_id = provider_config.get("id")
            provider_type = provider_config.get("type")
            if (
                not provider_config.get("enable", False)
                or not isinstance(provider_id, str)
                or not provider_id
                or provider_id in self.inst_map
                or not isinstance(provider_type, str)
                or provider_type not in provider_cls_map
                or provider_type in self._startup_provider_types
                or provider_config.get("provider_type") == "agent_runner"
            ):
                continue

            try:
                await self.load_provider(provider_config)
            except Exception as e:
                logger.error(traceback.format_exc())
                logger.error(e)
                continue
            if provider_id in self.inst_map:
                loaded_provider_ids.append(provider_id)

        if not loaded_provider_ids:
            return

        selected_provider_id = await sp.get_async(
            key="curr_provider",
            default=self.default_chat_provider_id,
            scope="global",
            scope_id="global",
        )
        selected_stt_provider_id = await sp.get_async(
            key="curr_provider_stt",
            default=self.provider_stt_settings.get("provider_id"),
            scope="global",
            scope_id="global",
        )
        selected_tts_provider_id = await sp.get_async(
            key="curr_provider_tts",
            default=self.provider_tts_settings.get("provider_id"),
            scope="global",
            scope_id="global",
        )
        selected_decision_provider_id = await sp.get_async(
            key="curr_provider_decision",
            default=None,
            scope="global",
            scope_id="global",
        )

        selected_provider = (
            self.inst_map.get(selected_provider_id)
            if isinstance(selected_provider_id, str)
            else None
        )
        if isinstance(selected_provider, Provider):
            self.curr_provider_inst = selected_provider

        selected_stt_provider = (
            self.inst_map.get(selected_stt_provider_id)
            if isinstance(selected_stt_provider_id, str)
            else None
        )
        if isinstance(selected_stt_provider, STTProvider):
            self.curr_stt_provider_inst = selected_stt_provider

        selected_tts_provider = (
            self.inst_map.get(selected_tts_provider_id)
            if isinstance(selected_tts_provider_id, str)
            else None
        )
        if isinstance(selected_tts_provider, TTSProvider):
            self.curr_tts_provider_inst = selected_tts_provider

        selected_decision_provider = (
            self.inst_map.get(selected_decision_provider_id)
            if isinstance(selected_decision_provider_id, str)
            else None
        )
        if isinstance(selected_decision_provider, DecisionProvider):
            self.curr_decision_provider_inst = selected_decision_provider

        logger.info(
            "Initialized Providers registered during plugin activation: %s",
            loaded_provider_ids,
        )

    def dynamic_import_provider(self, type: str) -> None:
        """动态导入提供商适配器模块

        Args:
            type (str): 提供商请求类型。

        Raises:
            ImportError: 如果提供商类型未知或无法导入对应模块，则抛出异常。
        """
        match type:
            case "openai_chat_completion":
                from .sources.openai_source import (
                    ProviderOpenAIOfficial as ProviderOpenAIOfficial,
                )
            case "openai_responses":
                from .sources.openai_responses_source import (
                    ProviderOpenAIResponses as ProviderOpenAIResponses,
                )
            case "longcat_chat_completion":
                from .sources.longcat_source import ProviderLongCat as ProviderLongCat
            case "minimax_token_plan":
                from .sources.minimax_token_plan_source import (
                    ProviderMiniMaxTokenPlan as ProviderMiniMaxTokenPlan,
                )
            case "xiaomi_chat_completion":
                from .sources.xiaomi_source import ProviderXiaomi as ProviderXiaomi
            case "xiaomi_token_plan":
                from .sources.xiaomi_token_plan_source import (
                    ProviderXiaomiTokenPlan as ProviderXiaomiTokenPlan,
                )
            case "zhipu_chat_completion":
                from .sources.zhipu_source import ProviderZhipu as ProviderZhipu
            case "groq_chat_completion":
                from .sources.groq_source import ProviderGroq as ProviderGroq
            case "xai_chat_completion":
                from .sources.xai_source import ProviderXAI as ProviderXAI
            case "aihubmix_chat_completion":
                from .sources.oai_aihubmix_source import (
                    ProviderAIHubMix as ProviderAIHubMix,
                )
            case "mirarouter_chat_completion":
                from .sources.mirarouter_source import (
                    ProviderMiraRouter as ProviderMiraRouter,
                )
            case "openrouter_chat_completion":
                from .sources.openrouter_source import (
                    ProviderOpenRouter as ProviderOpenRouter,
                )
            case "ssycloud_chat_completion":
                from .sources.ssycloud_source import (
                    ProviderSSYCloud as ProviderSSYCloud,
                )
            case "anthropic_chat_completion":
                from .sources.anthropic_source import (
                    ProviderAnthropic as ProviderAnthropic,
                )
            case "kimi_code_chat_completion":
                from .sources.kimi_code_source import (
                    ProviderKimiCode as ProviderKimiCode,
                )
            case "googlegenai_chat_completion":
                from .sources.gemini_source import (
                    ProviderGoogleGenAI as ProviderGoogleGenAI,
                )
            case "sensevoice_stt_selfhost":
                from .sources.sensevoice_selfhosted_source import (
                    ProviderSenseVoiceSTTSelfHost as ProviderSenseVoiceSTTSelfHost,
                )
            case "openai_whisper_api":
                from .sources.whisper_api_source import (
                    ProviderOpenAIWhisperAPI as ProviderOpenAIWhisperAPI,
                )
            case "mimo_stt_api":
                from .sources.mimo_stt_api_source import (
                    ProviderMiMoSTTAPI as ProviderMiMoSTTAPI,
                )
            case "deepseek_stt_api":
                from .sources.deepseek_stt_api_source import (
                    ProviderDeepSeekSTTAPI as ProviderDeepSeekSTTAPI,
                )
            case "openai_whisper_selfhost":
                from .sources.whisper_selfhosted_source import (
                    ProviderOpenAIWhisperSelfHost as ProviderOpenAIWhisperSelfHost,
                )
            case "xinference_stt":
                from .sources.xinference_stt_provider import (
                    ProviderXinferenceSTT as ProviderXinferenceSTT,
                )
            case "openai_tts_api":
                from .sources.openai_tts_api_source import (
                    ProviderOpenAITTSAPI as ProviderOpenAITTSAPI,
                )
            case "stepfun_tts_api":
                from .sources.stepfun_tts_api_source import (
                    ProviderStepFunTTSAPI as ProviderStepFunTTSAPI,
                )
            case "deepseek_tts_api":
                from .sources.deepseek_tts_api_source import (
                    ProviderDeepSeekTTSAPI as ProviderDeepSeekTTSAPI,
                )
            case "mimo_tts_api":
                from .sources.mimo_tts_api_source import (
                    ProviderMiMoTTSAPI as ProviderMiMoTTSAPI,
                )
            case "genie_tts":
                from .sources.genie_tts import (
                    GenieTTSProvider as GenieTTSProvider,
                )
            case "edge_tts":
                from .sources.edge_tts_source import (
                    ProviderEdgeTTS as ProviderEdgeTTS,
                )
            case "gsv_tts_selfhost":
                from .sources.gsv_selfhosted_source import (
                    ProviderGSVTTS as ProviderGSVTTS,
                )
            case "gsvi_tts_api":
                from .sources.gsvi_tts_source import (
                    ProviderGSVITTS as ProviderGSVITTS,
                )
            case "fishaudio_tts_api":
                from .sources.fishaudio_tts_api_source import (
                    ProviderFishAudioTTSAPI as ProviderFishAudioTTSAPI,
                )
            case "dashscope_tts":
                from .sources.dashscope_tts import (
                    ProviderDashscopeTTSAPI as ProviderDashscopeTTSAPI,
                )
            case "azure_tts":
                from .sources.azure_tts_source import (
                    AzureTTSProvider as AzureTTSProvider,
                )
            case "minimax_tts_api":
                from .sources.minimax_tts_api_source import (
                    ProviderMiniMaxTTSAPI as ProviderMiniMaxTTSAPI,
                )
            case "volcengine_tts":
                from .sources.volcengine_tts import (
                    ProviderVolcengineTTS as ProviderVolcengineTTS,
                )
            case "gemini_tts":
                from .sources.gemini_tts_source import (
                    ProviderGeminiTTSAPI as ProviderGeminiTTSAPI,
                )
            case "elevenlabs_tts_api":
                from .sources.elevenlabs_tts_source import (
                    ProviderElevenLabsTTSAPI as ProviderElevenLabsTTSAPI,
                )
            case "openai_embedding":
                from .sources.openai_embedding_source import (
                    OpenAIEmbeddingProvider as OpenAIEmbeddingProvider,
                )
            case "gemini_embedding":
                from .sources.gemini_embedding_source import (
                    GeminiEmbeddingProvider as GeminiEmbeddingProvider,
                )
            case "nvidia_embedding":
                from .sources.nvidia_embedding_source import (
                    NvidiaEmbeddingProvider as NvidiaEmbeddingProvider,
                )
            case "ollama_embedding":
                from .sources.ollama_embedding_source import (
                    OllamaEmbeddingProvider as OllamaEmbeddingProvider,
                )
            case "dashscope_embedding":
                from .sources.dashscope_embedding_source import (
                    DashScopeEmbeddingProvider as DashScopeEmbeddingProvider,
                )
            case "volcengine_embedding":
                from .sources.volcengine_embedding_source import (
                    VolcengineEmbeddingProvider as VolcengineEmbeddingProvider,
                )
            case "vllm_rerank":
                from .sources.vllm_rerank_source import (
                    VLLMRerankProvider as VLLMRerankProvider,
                )
            case "xinference_rerank":
                from .sources.xinference_rerank_source import (
                    XinferenceRerankProvider as XinferenceRerankProvider,
                )
            case "bailian_rerank":
                from .sources.bailian_rerank_source import (
                    BailianRerankProvider as BailianRerankProvider,
                )
            case "nvidia_rerank":
                from .sources.nvidia_rerank_source import (
                    NvidiaRerankProvider as NvidiaRerankProvider,
                )
            case "tei_rerank":
                from .sources.tei_rerank_source import (
                    TEIRerankProvider as TEIRerankProvider,
                )
            case "system_one_decision":
                from .sources.system_one_decision_source import (
                    SystemOneDecisionProvider as SystemOneDecisionProvider,
                )
            case "openai_decision":
                from .sources.openai_decision_source import (
                    OpenAIDecisionProvider as OpenAIDecisionProvider,
                )

    def get_merged_provider_config(self, provider_config: dict) -> dict:
        """获取 provider 配置和 provider_source 配置合并后的结果

        Returns:
            dict: 合并后的 provider 配置，key 为 provider id，value 为合并后的配置字典
        """
        pc = copy.deepcopy(provider_config)
        provider_source_id = pc.get("provider_source_id", "")
        if provider_source_id:
            provider_source = None
            for ps in self.provider_sources_config:
                if ps.get("id") == provider_source_id:
                    provider_source = ps
                    break

            if provider_source:
                # 合并配置，provider 的配置优先级更高
                merged_config = {**provider_source, **pc}
                # 保持 id 为 provider 的 id，而不是 source 的 id
                merged_config["id"] = pc["id"]
                pc = merged_config
        return pc

    def get_provider_config_by_id(
        self,
        provider_id: str,
        *,
        merged: bool = False,
    ) -> dict | None:
        """Get a provider config by id.

        Args:
            provider_id: Provider id to resolve.
            merged: Whether to merge provider_source config into the provider config.
        """
        for provider_config in self.providers_config:
            if provider_config.get("id") != provider_id:
                continue
            if merged:
                return self.get_merged_provider_config(provider_config)
            return copy.deepcopy(provider_config)
        return None

    def _resolve_env_key_list(self, provider_config: dict) -> dict:
        keys = provider_config.get("key", [])
        single_key = isinstance(keys, str)
        if single_key:
            keys = [keys]
        elif not isinstance(keys, list):
            return provider_config
        resolved_keys = []
        for idx, key in enumerate(keys):
            if isinstance(key, str) and key.startswith("$"):
                env_key = key[1:]
                if env_key.startswith("{") and env_key.endswith("}"):
                    env_key = env_key[1:-1]
                if env_key:
                    env_val = os.getenv(env_key)
                    if env_val is None:
                        provider_id = provider_config.get("id")
                        logger.warning(
                            f"Provider {provider_id} configuration key[{idx}] "
                            f"references environment variable {env_key}, but it is "
                            "not set.",
                        )
                        resolved_keys.append("")
                    else:
                        resolved_keys.append(env_val)
                else:
                    resolved_keys.append(key)
            else:
                resolved_keys.append(key)
        provider_config["key"] = resolved_keys[0] if single_key else resolved_keys
        return provider_config

    async def load_provider(self, provider_config: dict) -> None:
        # 如果 provider_source_id 存在且不为空，则从 provider_sources 中找到对应的配置并合并
        provider_config = self.get_merged_provider_config(provider_config)

        if provider_config.get("provider_type", "") in {
            "chat_completion",
            "decision",
        }:
            provider_config = self._resolve_env_key_list(provider_config)

        if not provider_config["enable"]:
            logger.info(f"Provider {provider_config['id']} is disabled, skipping")
            return
        if provider_config.get("provider_type", "") == "agent_runner":
            return

        logger.info(
            "Loading model %s(%s) ...",
            provider_config["type"],
            provider_config["id"],
        )

        # 动态导入
        try:
            self.dynamic_import_provider(provider_config["type"])
        except (ImportError, ModuleNotFoundError) as e:
            logger.critical(
                f"Failed to load provider adapter {provider_config['type']}"
                f"({provider_config['id']}): {e}. A dependency may be missing.",
                exc_info=True,
            )
            return
        except Exception as e:
            logger.critical(
                f"Failed to load provider adapter {provider_config['type']}"
                f"({provider_config['id']}): {e}. Unknown cause.",
                exc_info=True,
            )
            return

        if provider_config["type"] not in provider_cls_map:
            logger.error(
                f"Provider adapter not found: {provider_config['type']}({provider_config['id']}). Skipped.",
                exc_info=True,
            )
            return

        provider_metadata = provider_cls_map[provider_config["type"]]
        try:
            # 按任务实例化提供商
            cls_type = provider_metadata.cls_type
            if not cls_type:
                logger.error(f"Could not find a class for {provider_metadata.type}")
                return

            provider_metadata.id = provider_config["id"]

            match provider_metadata.provider_type:
                case ProviderType.SPEECH_TO_TEXT:
                    # STT 任务
                    if not issubclass(cls_type, STTProvider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of STTProvider"
                        )
                    inst = cls_type(provider_config, self.provider_settings)

                    if isinstance(inst, HasInitialize):
                        await inst.initialize()

                    self.stt_provider_insts.append(inst)
                    if (
                        self.provider_stt_settings.get("provider_id")
                        == provider_config["id"]
                    ):
                        self.curr_stt_provider_inst = inst
                        logger.info(
                            f"Selected {provider_config['type']}({provider_config['id']}) as default STT provider",
                        )
                    if not self.curr_stt_provider_inst:
                        self.curr_stt_provider_inst = inst

                case ProviderType.TEXT_TO_SPEECH:
                    # TTS 任务
                    if not issubclass(cls_type, TTSProvider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of TTSProvider"
                        )
                    inst = cls_type(provider_config, self.provider_settings)

                    if isinstance(inst, HasInitialize):
                        await inst.initialize()

                    self.tts_provider_insts.append(inst)
                    if (
                        self.provider_settings.get("provider_id")
                        == provider_config["id"]
                    ):
                        self.curr_tts_provider_inst = inst
                        logger.info(
                            f"Selected {provider_config['type']}({provider_config['id']}) as default TTS provider",
                        )
                    if not self.curr_tts_provider_inst:
                        self.curr_tts_provider_inst = inst

                case ProviderType.CHAT_COMPLETION:
                    # 文本生成任务
                    if not issubclass(cls_type, Provider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of Provider"
                        )
                    inst = cls_type(
                        provider_config,
                        self.provider_settings,
                    )

                    if isinstance(inst, HasInitialize):
                        await inst.initialize()

                    self.provider_insts.append(inst)
                    if self.default_chat_provider_id == provider_config["id"]:
                        self.curr_provider_inst = inst
                        logger.info(
                            f"Selected {provider_config['type']}({provider_config['id']}) as default chat model provider",
                        )
                    if not self.curr_provider_inst:
                        self.curr_provider_inst = inst

                case ProviderType.EMBEDDING:
                    if not issubclass(cls_type, EmbeddingProvider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of EmbeddingProvider"
                        )
                    inst = cls_type(provider_config, self.provider_settings)
                    if isinstance(inst, HasInitialize):
                        await inst.initialize()
                    self.embedding_provider_insts.append(inst)
                case ProviderType.RERANK:
                    if not issubclass(cls_type, RerankProvider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of RerankProvider"
                        )
                    inst = cls_type(provider_config, self.provider_settings)
                    if isinstance(inst, HasInitialize):
                        await inst.initialize()
                    self.rerank_provider_insts.append(inst)
                case ProviderType.DECISION:
                    if not issubclass(cls_type, DecisionProvider):
                        raise TypeError(
                            f"Provider class {cls_type} is not a subclass of DecisionProvider"
                        )
                    inst = cls_type(provider_config, self.provider_settings)
                    if isinstance(inst, HasInitialize):
                        await inst.initialize()
                    self.decision_provider_insts.append(inst)
                    if not self.curr_decision_provider_inst:
                        self.curr_decision_provider_inst = inst
                case _:
                    # 未知供应商抛出异常，确保inst初始化
                    # Should be unreachable
                    raise Exception(
                        f"Unknown provider type: {provider_metadata.provider_type}"
                    )

            self.inst_map[provider_config["id"]] = inst
        except Exception as e:
            logger.error(
                f"Failed to instantiate provider adapter {provider_config['type']}"
                f"({provider_config['id']}): {e}",
            )
            raise Exception(
                f"Failed to instantiate provider adapter {provider_config['type']}"
                f"({provider_config['id']}): {e}",
            )

    async def reload(self, provider_config: dict) -> None:
        async with self.reload_lock:
            await self.terminate_provider(provider_config["id"])
            if provider_config["enable"]:
                await self.load_provider(provider_config)

            # 和配置文件保持同步
            self.providers_config = astrbot_config["provider"]
            self.provider_sources_config = astrbot_config.get("provider_sources", [])
            config_ids = [provider["id"] for provider in self.providers_config]
            logger.info(f"providers in user's config: {config_ids}")
            for key in list(self.inst_map.keys()):
                if key not in config_ids:
                    await self.terminate_provider(key)

            if len(self.provider_insts) == 0:
                self.curr_provider_inst = None
            elif self.curr_provider_inst is None and len(self.provider_insts) > 0:
                self.curr_provider_inst = self.provider_insts[0]
                logger.info(
                    f"Automatically selected {self.curr_provider_inst.meta().id} "
                    "as the current provider adapter.",
                )

            if len(self.stt_provider_insts) == 0:
                self.curr_stt_provider_inst = None
            elif (
                self.curr_stt_provider_inst is None and len(self.stt_provider_insts) > 0
            ):
                self.curr_stt_provider_inst = self.stt_provider_insts[0]
                logger.info(
                    f"Automatically selected {self.curr_stt_provider_inst.meta().id} "
                    "as the current speech-to-text provider adapter.",
                )

            if len(self.tts_provider_insts) == 0:
                self.curr_tts_provider_inst = None
            elif (
                self.curr_tts_provider_inst is None and len(self.tts_provider_insts) > 0
            ):
                self.curr_tts_provider_inst = self.tts_provider_insts[0]
                logger.info(
                    f"Automatically selected {self.curr_tts_provider_inst.meta().id} "
                    "as the current text-to-speech provider adapter.",
                )

            if len(self.decision_provider_insts) == 0:
                self.curr_decision_provider_inst = None
            elif (
                self.curr_decision_provider_inst is None
                and len(self.decision_provider_insts) > 0
            ):
                self.curr_decision_provider_inst = self.decision_provider_insts[0]
                logger.info(
                    f"Automatically selected {self.curr_decision_provider_inst.meta().id} "
                    "as the current decision provider adapter.",
                )

    def get_insts(self):
        return self.provider_insts

    @staticmethod
    def _provider_adapter_type(provider_inst: Providers) -> str | None:
        """Return the configured adapter type for a Provider instance.

        Args:
            provider_inst: Provider instance whose configuration is inspected.

        Returns:
            Configured adapter type, or ``None`` when unavailable.
        """
        provider_config = getattr(provider_inst, "provider_config", None)
        provider_type = (
            provider_config.get("type") if isinstance(provider_config, dict) else None
        )
        return provider_type if isinstance(provider_type, str) else None

    def _restore_current_provider_fallbacks(self) -> None:
        """Select available current Providers after stale instances are removed.

        Returns:
            None.
        """
        if self.curr_provider_inst not in self.provider_insts:
            self.curr_provider_inst = (
                self.provider_insts[0] if self.provider_insts else None
            )
        if self.curr_stt_provider_inst not in self.stt_provider_insts:
            self.curr_stt_provider_inst = (
                self.stt_provider_insts[0] if self.stt_provider_insts else None
            )
        if self.curr_tts_provider_inst not in self.tts_provider_insts:
            self.curr_tts_provider_inst = (
                self.tts_provider_insts[0] if self.tts_provider_insts else None
            )
        if self.curr_decision_provider_inst not in self.decision_provider_insts:
            self.curr_decision_provider_inst = (
                self.decision_provider_insts[0]
                if self.decision_provider_insts
                else None
            )

    async def terminate_unregistered_providers(self) -> list[str]:
        """Terminate instances whose adapter registration was rolled back.

        Returns:
            IDs of Provider instances removed from the runtime.
        """
        stale_provider_ids = [
            provider_id
            for provider_id, provider_inst in list(self.inst_map.items())
            if (
                (provider_type := self._provider_adapter_type(provider_inst))
                is not None
                and provider_type not in provider_cls_map
            )
        ]

        for provider_id in stale_provider_ids:
            provider_inst = self.inst_map.get(provider_id)
            try:
                await self.terminate_provider(provider_id)
            except Exception:
                logger.exception(
                    "Failed to terminate rolled-back Provider adapter %s cleanly.",
                    provider_id,
                )
            finally:
                if provider_inst is not None:
                    for provider_instances in (
                        self.provider_insts,
                        self.stt_provider_insts,
                        self.tts_provider_insts,
                        self.embedding_provider_insts,
                        self.rerank_provider_insts,
                        self.decision_provider_insts,
                    ):
                        if provider_inst in provider_instances:
                            provider_instances.remove(provider_inst)
                    if provider_inst == self.curr_provider_inst:
                        self.curr_provider_inst = None
                    if provider_inst == self.curr_stt_provider_inst:
                        self.curr_stt_provider_inst = None
                    if provider_inst == self.curr_tts_provider_inst:
                        self.curr_tts_provider_inst = None
                    if provider_inst == self.curr_decision_provider_inst:
                        self.curr_decision_provider_inst = None
                self.inst_map.pop(provider_id, None)

        self._restore_current_provider_fallbacks()
        return stale_provider_ids

    async def terminate_provider(self, provider_id: str) -> None:
        prov_inst = self.inst_map.get(provider_id)
        if prov_inst is None:
            return

        logger.info(
            f"Terminating provider adapter {provider_id} "
            f"({len(self.provider_insts)}, {len(self.stt_provider_insts)}, "
            f"{len(self.tts_provider_insts)}) ...",
        )

        if prov_inst in self.provider_insts:
            if isinstance(prov_inst, Provider):
                self.provider_insts.remove(prov_inst)
        if prov_inst in self.stt_provider_insts:
            if isinstance(prov_inst, STTProvider):
                self.stt_provider_insts.remove(prov_inst)
        if prov_inst in self.tts_provider_insts:
            if isinstance(prov_inst, TTSProvider):
                self.tts_provider_insts.remove(prov_inst)
        if prov_inst in self.decision_provider_insts:
            if isinstance(prov_inst, DecisionProvider):
                self.decision_provider_insts.remove(prov_inst)
        if prov_inst in self.embedding_provider_insts:
            if isinstance(prov_inst, EmbeddingProvider):
                self.embedding_provider_insts.remove(prov_inst)
        if prov_inst in self.rerank_provider_insts:
            if isinstance(prov_inst, RerankProvider):
                self.rerank_provider_insts.remove(prov_inst)

        if prov_inst == self.curr_provider_inst:
            self.curr_provider_inst = None
        if prov_inst == self.curr_stt_provider_inst:
            self.curr_stt_provider_inst = None
        if prov_inst == self.curr_tts_provider_inst:
            self.curr_tts_provider_inst = None
        if prov_inst == self.curr_decision_provider_inst:
            self.curr_decision_provider_inst = None

        if getattr(prov_inst, "terminate", None):
            await prov_inst.terminate()  # type: ignore

        logger.info(
            f"Provider adapter {provider_id} terminated "
            f"({len(self.provider_insts)}, {len(self.stt_provider_insts)}, "
            f"{len(self.tts_provider_insts)})",
        )
        del self.inst_map[provider_id]

    async def delete_provider(
        self, provider_id: str | None = None, provider_source_id: str | None = None
    ) -> None:
        """Delete provider and/or provider source from config and terminate the instances. Config will be saved after deletion."""
        async with self.resource_lock:
            # delete from config
            target_prov_ids = []
            if provider_id:
                target_prov_ids.append(provider_id)
            else:
                for prov in self.providers_config:
                    if prov.get("provider_source_id") == provider_source_id:
                        target_prov_ids.append(prov.get("id"))
            config = self.acm.default_conf
            for tpid in target_prov_ids:
                await self.terminate_provider(tpid)
                config["provider"] = [
                    prov for prov in config["provider"] if prov.get("id") != tpid
                ]
            config.save_config()
            # sync in-memory config for API queries (e.g., provider list)
            self.providers_config = config["provider"]
            logger.info(f"Providers {target_prov_ids} were removed from configuration.")

    async def update_provider(self, origin_provider_id: str, new_config: dict) -> None:
        """Update provider config and reload the instance. Config will be saved after update."""
        async with self.resource_lock:
            npid = new_config.get("id", None)
            if not npid:
                raise ValueError("New provider config must have an 'id' field")
            config = self.acm.default_conf
            for provider in config["provider"]:
                if (
                    provider.get("id", None) == npid
                    and provider.get("id", None) != origin_provider_id
                ):
                    raise ValueError(f"Provider ID {npid} already exists")
            # update config
            for idx, provider in enumerate(config["provider"]):
                if provider.get("id", None) == origin_provider_id:
                    config["provider"][idx] = new_config
                    break
            else:
                raise ValueError(f"Provider ID {origin_provider_id} not found")
            config.save_config()
            # reload instance
            await self.reload(new_config)

    async def create_provider(self, new_config: dict) -> None:
        """Add and load a provider, saving config only after it loads successfully."""
        async with self.resource_lock:
            npid = new_config.get("id", None)
            if not npid:
                raise ValueError("New provider config must have an 'id' field")
            config = self.acm.default_conf
            for provider in config["provider"]:
                if provider.get("id", None) == npid:
                    raise ValueError(f"Provider ID {npid} already exists")
            # add to config
            config["provider"].append(new_config)
            # load instance
            try:
                await self.load_provider(new_config)
            except Exception:
                config["provider"].remove(new_config)
                raise
            config.save_config()
            # sync in-memory config for API queries (e.g., embedding provider list)
            self.providers_config = astrbot_config["provider"]

    async def terminate(self) -> None:
        if self._mcp_init_task and not self._mcp_init_task.done():
            self._mcp_init_task.cancel()
            try:
                await self._mcp_init_task
            except asyncio.CancelledError:
                pass

        for provider_inst in [
            *self.provider_insts,
            *self.embedding_provider_insts,
            *self.rerank_provider_insts,
            *self.decision_provider_insts,
        ]:
            if hasattr(provider_inst, "terminate"):
                await provider_inst.terminate()  # type: ignore
        try:
            await self.llm_tools.disable_mcp_server()
        except Exception:
            logger.error("Error while disabling MCP servers", exc_info=True)
