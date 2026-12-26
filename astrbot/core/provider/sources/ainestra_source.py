from typing import Any

from openai._exceptions import NotFoundError

from ..register import register_provider_adapter
from .openai_source import ProviderOpenAIOfficial
from .request_retry import retry_provider_request

AINESTRA_DEFAULT_API_BASE = "https://api.ainestracloud.com/v1"
_NON_CHAT_MODEL_TYPES = frozenset(
    {
        "3d",
        "audio",
        "embedding",
        "embeddings",
        "image",
        "images",
        "moderation",
        "music",
        "rerank",
        "speech",
        "stt",
        "transcription",
        "tts",
        "video",
    }
)


def _is_chat_compatible_model(model: Any) -> bool:
    """Return whether a ``/v1/models`` entry can be called via Chat Completions."""
    model_extra = getattr(model, "model_extra", None)
    extra = model_extra if isinstance(model_extra, dict) else {}

    support_apis = getattr(model, "support_apis", None)
    if support_apis is None:
        support_apis = extra.get("support_apis")
    if isinstance(support_apis, list) and "/v1/chat/completions" not in support_apis:
        return False

    model_type = getattr(model, "type", None)
    if model_type is None:
        model_type = extra.get("type")
    if (
        isinstance(model_type, str)
        and model_type.strip().lower() in _NON_CHAT_MODEL_TYPES
    ):
        return False

    return True


@register_provider_adapter(
    "ainestra_chat_completion",
    "Ainestra Cloud Chat Completion Provider Adapter",
)
class ProviderAinestra(ProviderOpenAIOfficial):
    """Ainestra Cloud provider using its OpenAI-compatible Chat Completions API."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the Ainestra Cloud client with gateway defaults.

        Args:
            provider_config: AstrBot provider source configuration.
            provider_settings: Global provider settings.
        """
        merged_config = dict(provider_config)
        merged_config["api_base"] = (
            merged_config.get("api_base") or ""
        ).strip() or AINESTRA_DEFAULT_API_BASE

        raw_keys = merged_config.get("key")
        if isinstance(raw_keys, list):
            merged_config["key"] = [
                k.strip() for k in raw_keys if isinstance(k, str) and k.strip()
            ]

        raw_headers = merged_config.get("custom_headers")
        custom_headers = dict(raw_headers) if isinstance(raw_headers, dict) else {}
        custom_headers.setdefault("X-Title", "AstrBot")
        merged_config["custom_headers"] = custom_headers

        super().__init__(merged_config, provider_settings)

    def _apply_provider_specific_request_overrides(
        self,
        extra_body: dict[str, Any],
        *,
        model: str | None = None,
    ) -> None:
        """Enable default ephemeral prompt caching for Claude models on Ainestra.

        Explicit user ``cache_control`` settings (including ``None`` to opt out)
        are always preserved.

        Args:
            extra_body: Additional provider-specific request arguments.
            model: Optional per-call model override.
        """
        super()._apply_provider_specific_request_overrides(extra_body, model=model)
        effective_model = self._resolve_replay_model(
            model=model,
            extra_body=extra_body,
        ).lower()
        if effective_model.startswith(("claude-", "anthropic/")):
            if "cache_control" in extra_body:
                if extra_body["cache_control"] is None:
                    extra_body.pop("cache_control", None)
            else:
                extra_body["cache_control"] = {"type": "ephemeral"}

    async def get_models(self) -> list[str]:
        """Fetch chat-compatible models from the Ainestra Cloud gateway.

        Returns:
            Sorted, deduplicated model IDs compatible with Chat Completions.

        Raises:
            Exception: If the Ainestra Cloud model catalog endpoint returns 404.
        """
        try:
            response = await retry_provider_request(
                "Ainestra",
                lambda: self.client.models.list(),
            )
        except NotFoundError as exc:
            raise Exception(
                f"Failed to fetch Ainestra Cloud model list: {exc}"
            ) from exc

        model_ids: set[str] = set()
        for model in response.data:
            model_id = getattr(model, "id", None)
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            if _is_chat_compatible_model(model):
                model_ids.add(model_id.strip())
        return sorted(model_ids)
