import aiohttp

from astrbot import logger

from ..entities import ProviderType
from ..provider import EmbeddingProvider
from ..register import register_provider_adapter

# Status codes with a specific meaning in the AssetFeed API.
_STATUS_LABELS = {
    401: "AssetFeed rejected the API key",
    402: "Not enough AssetFeed credits",
    429: "AssetFeed rate limit exceeded",
}
# The API accepts up to 64 inputs per request.
_MAX_INPUTS = 64


@register_provider_adapter(
    "assetfeed_embedding",
    "AssetFeed Embedding provider adapter",
    provider_type=ProviderType.EMBEDDING,
)
class AssetFeedEmbeddingProvider(EmbeddingProvider):
    """Embed texts with the AssetFeed models API.

    Single texts (``get_embedding``) are sent with ``input_type`` "query" and
    lists (``get_embeddings``) with ``input_type`` "document".
    """

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Read the AssetFeed endpoint, key, model and dimensions from the config.

        Args:
            provider_config: Provider credentials, model, dimensions and transport settings.
            provider_settings: Shared provider settings.
        """
        super().__init__(provider_config, provider_settings)
        self.provider_config = provider_config
        self.provider_settings = provider_settings
        self.api_key = provider_config.get("embedding_api_key", "")
        self.base_url = (
            (
                provider_config.get("embedding_api_base")
                or "https://api.assetfeed.com/api/v1/models"
            )
            .strip()
            .rstrip("/")
            .removesuffix("/embeddings")
        )
        self.timeout = int(provider_config.get("timeout", 60))
        self.proxy = provider_config.get("proxy", "")
        self.model = (
            provider_config.get("embedding_model") or "assetfeed/assetfeed-embed-v1"
        )
        self.client = None
        self.set_model(self.model)

    async def _embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        """Request vectors for texts, split into API-sized batches.

        Args:
            texts: Texts to embed.
            input_type: "query" or "document".

        Returns:
            Embedding vectors in the same order as the input texts.

        Raises:
            Exception: If the API answers with an error status or malformed data.
        """
        if self.client is None or self.client.closed:
            self.client = aiohttp.ClientSession(
                headers={
                    **self.request_headers,
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            )
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _MAX_INPUTS):
            payload = {
                "model": self.model,
                "input": texts[start : start + _MAX_INPUTS],
                "input_type": input_type,
                "encoding_format": "float",
            }
            dimensions = self.get_dim()
            if dimensions > 0:
                payload["dimensions"] = dimensions
            async with self.client.post(
                f"{self.base_url}/embeddings", json=payload, proxy=self.proxy or None
            ) as response:
                if response.status != 200:
                    detail = await response.text()
                    if self.api_key:
                        detail = detail.replace(self.api_key, "***")
                    detail = detail[:300]
                    label = _STATUS_LABELS.get(
                        response.status, "AssetFeed Embedding request failed"
                    )
                    logger.error(
                        f"[AssetFeed Embedding] {label} (HTTP {response.status}): {detail}"
                    )
                    raise Exception(f"{label} (HTTP {response.status}): {detail}")
                data = (await response.json()).get("data")
            if not isinstance(data, list) or len(data) != len(payload["input"]):
                raise ValueError("AssetFeed Embedding response has no matching vectors")
            if sorted(item.get("index", -1) for item in data) != list(range(len(data))):
                raise ValueError("AssetFeed Embedding response has invalid indices")
            vectors.extend(
                item["embedding"] for item in sorted(data, key=lambda i: i["index"])
            )
        return vectors

    async def get_embedding(self, text: str) -> list[float]:
        """Get one query vector.

        Args:
            text: Text to embed.

        Returns:
            The embedding vector.
        """
        return (await self._embed([text], "query"))[0]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        """Get document vectors for several texts.

        Args:
            text: Texts to embed.

        Returns:
            Embedding vectors in the same order as the input texts.
        """
        return await self._embed(text, "document") if text else []

    def get_dim(self) -> int:
        """Return the configured vector size (1024, 512 or 256), or 0 if unset."""
        if "embedding_dimensions" in self.provider_config:
            try:
                return int(self.provider_config["embedding_dimensions"])
            except (ValueError, TypeError):
                logger.warning(
                    "embedding_dimensions in embedding configs is not a valid "
                    f"integer: '{self.provider_config['embedding_dimensions']}', ignored."
                )
        return 0

    async def terminate(self) -> None:
        if self.client and not self.client.closed:
            await self.client.close()
            self.client = None
