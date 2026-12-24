import httpx

from astrbot import logger
from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic

from ..register import register_provider_adapter


@register_provider_adapter(
    "minimax_token_plan",
    "MiniMax Token Plan Provider Adapter",
)
class ProviderMiniMaxTokenPlan(ProviderAnthropic):
    """MiniMax Token Plan provider.

    The model list is fetched dynamically from the MiniMax API's /v1/models
    endpoint, so newly released models are automatically discovered without
    a code change. The default model is MiniMax-M3, the current flagship.
    """

    def __init__(
        self,
        provider_config,
        provider_settings,
    ) -> None:
        # Keep api_base fixed; Token Plan users do not need to configure it.
        provider_config["api_base"] = "https://api.minimaxi.com/anthropic"
        # Authorization comes from _credential_headers(api_key), so no static
        # token is baked into custom_headers or reused proxy HTTP clients.

        super().__init__(
            provider_config,
            provider_settings,
        )

        configured_model = provider_config.get("model", "MiniMax-M3")
        self.set_model(configured_model)

    def _credential_headers(self, api_key: str) -> dict[str, str]:
        # Token Plan authenticates with Authorization: Bearer <key>; follow the
        # active key instead of the first configured key captured in __init__.
        return {"Authorization": f"Bearer {api_key}"}

    async def get_models(self) -> list[str]:
        """Dynamically fetch available models from the MiniMax API."""
        # MiniMax uses a plain HTTP call here, but rejected keys still rotate
        # through the same pool as chat requests.
        available_api_keys = self._remaining_api_keys()
        if not available_api_keys:
            logger.warning("No API key configured for MiniMax Token Plan.")
            return []
        while True:
            request_key = getattr(self, "chosen_api_key", "")
            try:
                async with httpx.AsyncClient(headers=self.request_headers) as client:
                    resp = await client.get(
                        "https://api.minimaxi.com/v1/models",
                        headers={"Authorization": f"Bearer {request_key}"},
                        timeout=10,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    return [m["id"] for m in data.get("data", [])]
            except Exception as e:
                if not self._rotate_api_key(e, request_key, available_api_keys):
                    logger.error(f"Failed to fetch MiniMax model list: {e}")
                    return []
