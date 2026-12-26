import openai

from astrbot import logger

from ..entities import ProviderType
from ..register import register_provider_adapter
from .openai_embedding_source import OpenAIEmbeddingProvider
from .openrouter_common import (
    format_openrouter_error,
    merge_openrouter_headers,
    normalize_openrouter_api_base,
    validate_openrouter_model,
)

_AUTO_DIMENSIONS_MODEL_PREFIXES = (
    "text-embedding-3",
    "gemini-embedding",
    "qwen3-embedding",
)


@register_provider_adapter(
    "openrouter_embedding",
    "OpenRouter Embedding API",
    provider_type=ProviderType.EMBEDDING,
)
class OpenRouterEmbeddingProvider(OpenAIEmbeddingProvider):
    """Embedding provider using OpenRouter's /embeddings endpoint."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Initialize the OpenRouter embedding client.

        Args:
            provider_config: Provider credentials, model, dimensions, and transport settings.
            provider_settings: Shared provider settings.
        """
        config = provider_config.copy()
        config["embedding_api_base"] = normalize_openrouter_api_base(
            config.get("embedding_api_base"),
            "/embeddings",
        )
        config["embedding_model"] = (
            config.get("embedding_model") or "openai/text-embedding-3-small"
        ).strip()
        super().__init__(
            config, provider_settings, api_base=config["embedding_api_base"]
        )
        self.client._custom_headers = merge_openrouter_headers(
            dict(self.client._custom_headers)
        )
        self.set_model(self.model)

    def _embedding_kwargs(self) -> dict:
        """Build optional embedding request parameters for OpenRouter."""
        dimensions_mode = self.provider_config.get("embedding_dimensions_mode", "auto")
        if dimensions_mode not in {"auto", "always", "never"}:
            logger.warning(
                f"Unknown embedding_dimensions_mode in embedding configs: '{dimensions_mode}', fallback to 'auto'."
            )
            dimensions_mode = "auto"

        if dimensions_mode == "never":
            return {}

        if dimensions_mode == "always":
            send_dimensions = True
        else:
            model_name = str(self.model).lower().rsplit("/", 1)[-1]
            send_dimensions = model_name.startswith(_AUTO_DIMENSIONS_MODEL_PREFIXES)

        if send_dimensions and "embedding_dimensions" in self.provider_config:
            try:
                dim = int(self.provider_config["embedding_dimensions"])
                if dim > 0:
                    return {"dimensions": dim}
            except (ValueError, TypeError):
                logger.warning(
                    f"embedding_dimensions in embedding configs is not a valid integer: '{self.provider_config['embedding_dimensions']}', ignored."
                )
        return {}

    async def get_embedding(self, text: str) -> list[float]:
        """Get an embedding vector for a single text."""
        try:
            return await super().get_embedding(text)
        except openai.APIStatusError as exc:
            raise RuntimeError(format_openrouter_error(exc)) from exc

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        """Get embedding vectors for a batch of texts."""
        try:
            return await super().get_embeddings(text)
        except openai.APIStatusError as exc:
            raise RuntimeError(format_openrouter_error(exc)) from exc

    async def test(self) -> None:
        """Validate model compatibility, connectivity, and output vector dimension."""
        await validate_openrouter_model(
            self.client,
            "/embeddings/models",
            self.model,
            "embedding",
        )
        vec = await self.get_embedding("astrbot")
        expected_dim = self.get_dim()
        if expected_dim > 0 and len(vec) != expected_dim:
            raise ValueError(
                f"Configured embedding_dimensions ({expected_dim}) does not match "
                f"actual dimension ({len(vec)}) returned by '{self.model}'."
            )
