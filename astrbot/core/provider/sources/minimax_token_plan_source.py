from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic

from ..register import register_provider_adapter

MINIMAX_TOKEN_PLAN_API_BASE = "https://api.minimax.cn/anthropic"
MINIMAX_TOKEN_PLAN_DEFAULT_MODEL = "MiniMax-M4"


@register_provider_adapter(
    "minimax_token_plan",
    "MiniMax Token Plan Provider Adapter",
)
class ProviderMiniMaxTokenPlan(ProviderAnthropic):
    """MiniMax Token Plan provider.

    Uses the Anthropic-compatible MiniMax endpoint and inherits dynamic model
    discovery from ``ProviderAnthropic.get_models()``. The default model is
    ``MiniMax-M4``.
    """

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
    ) -> None:
        """Initialize the MiniMax Token Plan provider.

        Args:
            provider_config: Provider configuration mapping.
            provider_settings: Global provider settings mapping.
        """
        merged_provider_config = dict(provider_config)
        if not str(merged_provider_config.get("api_base") or "").strip():
            merged_provider_config["api_base"] = MINIMAX_TOKEN_PLAN_API_BASE

        # MiniMax Token Plan accepts the Authorization: Bearer <token> header.
        keys = merged_provider_config.get("key")
        actual_key = (
            (keys[0] if keys else "") if isinstance(keys, list) else (keys or "")
        )
        if actual_key:
            custom_headers = dict(merged_provider_config.get("custom_headers") or {})
            custom_headers["Authorization"] = f"Bearer {actual_key}"
            merged_provider_config["custom_headers"] = custom_headers

        if not str(merged_provider_config.get("model") or "").strip():
            merged_provider_config["model"] = MINIMAX_TOKEN_PLAN_DEFAULT_MODEL

        super().__init__(
            merged_provider_config,
            provider_settings,
        )
