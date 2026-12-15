import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..headers import CONVERSATION_ID_HEADER
from ..register import register_provider_adapter
from .openai_source import ProviderOpenAIOfficial
from .request_retry import retry_provider_request

OPENCODE_GO_CHAT_API_BASE = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_SESSION_HEADER = "x-opencode-session"


@register_provider_adapter(
    "opencode_go_chat_completion",
    "OpenCode Go Provider Adapter",
)
class ProviderOpenCodeGo(ProviderOpenAIOfficial):
    """OpenCode Go chat provider using its OpenAI translation endpoint."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the provider with OpenCode Go's OpenAI-compatible endpoint.

        Args:
            provider_config: Provider configuration, including API keys.
            provider_settings: Shared provider settings.
        """
        merged_config = dict(provider_config)
        merged_config["api_base"] = (
            merged_config.get("api_base") or ""
        ).strip() or OPENCODE_GO_CHAT_API_BASE
        raw_keys = merged_config.get("key")
        if isinstance(raw_keys, list):
            cleaned_keys = [
                k.strip() for k in raw_keys if isinstance(k, str) and k.strip()
            ]
            if cleaned_keys:
                merged_config["key"] = cleaned_keys
        merged_config.setdefault("model", "")
        self._fallback_session_id = uuid.uuid4().hex
        super().__init__(merged_config, provider_settings)

    def _create_http_client(self, provider_config: dict) -> httpx.AsyncClient:
        """Create an OpenAI client that attaches the Go session header."""
        client = super()._create_http_client(provider_config)
        fallback_session_id = self._fallback_session_id

        async def add_session_header(request: httpx.Request) -> None:
            if OPENCODE_GO_SESSION_HEADER not in request.headers:
                conv_id = request.headers.get(CONVERSATION_ID_HEADER) or ""
                request.headers[OPENCODE_GO_SESSION_HEADER] = (
                    conv_id if conv_id.isascii() and conv_id else fallback_session_id
                )

        client.event_hooks["request"].append(add_session_header)
        return client

    def _resolve_models_url(self) -> str:
        """Derive the model catalog URL from the configured api_base."""
        parts = urlsplit(str(self.client.base_url))
        path = parts.path.rstrip("/")
        if path.endswith("/openai/v1"):
            models_path = f"{path[: -len('/openai/v1')]}/v1/models"
        else:
            models_path = f"{path}/models"
        return urlunsplit((parts.scheme, parts.netloc, models_path, "", ""))

    async def get_models(self) -> list[str]:
        """Fetch chat models from the configured OpenCode Go gateway."""
        url = self._resolve_models_url()
        http_client = self.client._client

        async def fetch() -> Any:
            headers = dict(self.custom_headers)
            key = next(
                (k for k in self.api_keys if isinstance(k, str) and k.strip()), ""
            )
            if key and not any(k.lower() == "authorization" for k in headers):
                headers["Authorization"] = f"Bearer {key}"
            response = await http_client.get(url, headers=headers, timeout=15)
            response.raise_for_status()
            return response.json()

        data = await retry_provider_request("OpenCodeGo", fetch)
        raw_models = data.get("data") if isinstance(data, dict) else None
        if not isinstance(raw_models, list):
            return []
        return sorted(
            {
                model_id.strip()
                for model in raw_models
                if isinstance(model, dict)
                and isinstance(model_id := model.get("id"), str)
                and model_id.strip()
                and model.get("type") in (None, "chat")
            }
        )
