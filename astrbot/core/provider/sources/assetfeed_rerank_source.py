import aiohttp

from astrbot import logger

from ..entities import ProviderType, RerankResult
from ..provider import RerankProvider
from ..register import register_provider_adapter

# Status codes with a specific meaning in the AssetFeed API.
_STATUS_LABELS = {
    401: "AssetFeed rejected the API key",
    402: "Not enough AssetFeed credits",
    429: "AssetFeed rate limit exceeded",
}
_MAX_DOCUMENTS = 100


@register_provider_adapter(
    "assetfeed_rerank",
    "AssetFeed Rerank provider adapter",
    provider_type=ProviderType.RERANK,
)
class AssetFeedRerankProvider(RerankProvider):
    """Rerank documents with the AssetFeed models API (Cohere-style request)."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        """Read the AssetFeed endpoint, key and model from the config.

        Args:
            provider_config: Provider credentials, model and transport settings.
            provider_settings: Shared provider settings.
        """
        super().__init__(provider_config, provider_settings)
        self.api_key = provider_config.get("rerank_api_key", "")
        self.base_url = (
            (
                provider_config.get("rerank_api_base")
                or "https://api.assetfeed.com/api/v1/models"
            )
            .strip()
            .rstrip("/")
            .removesuffix("/rerank")
        )
        self.timeout = int(provider_config.get("timeout", 30))
        self.proxy = provider_config.get("proxy", "")
        self.model = (
            provider_config.get("rerank_model") or "assetfeed/assetfeed-rerank-v1"
        )
        self.client = None
        self.set_model(self.model)

    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int | None = None,
    ) -> list[RerankResult]:
        """Score documents against a query.

        Args:
            query: The search query.
            documents: Candidate passages; the API accepts up to 100.
            top_n: Keep only this many best results when positive.

        Returns:
            Results sorted by relevance, each with the index of its document.

        Raises:
            Exception: If the API answers with an error status.
        """
        if not documents or not query.strip():
            logger.warning(
                "[AssetFeed Rerank] Input data is invalid, query or documents are empty"
            )
            return []
        if self.client is None or self.client.closed:
            self.client = aiohttp.ClientSession(
                headers={
                    **self.request_headers,
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            )
        results: list[RerankResult] = []
        # The API takes up to 100 documents per request: score larger lists in chunks.
        for start in range(0, len(documents), _MAX_DOCUMENTS):
            chunk = documents[start : start + _MAX_DOCUMENTS]
            payload = {"model": self.model, "query": query, "documents": chunk}
            if top_n is not None and top_n > 0:
                payload["top_n"] = top_n
            async with self.client.post(
                f"{self.base_url}/rerank", json=payload, proxy=self.proxy or None
            ) as response:
                if response.status != 200:
                    detail = await response.text()
                    if self.api_key:
                        detail = detail.replace(self.api_key, "***")
                    detail = detail[:300]
                    label = _STATUS_LABELS.get(
                        response.status, "AssetFeed Rerank request failed"
                    )
                    logger.error(
                        f"[AssetFeed Rerank] {label} (HTTP {response.status}): {detail}"
                    )
                    raise Exception(f"{label} (HTTP {response.status}): {detail}")
                data = await response.json()
            for item in data.get("results", []):
                index = int(item["index"])
                if not 0 <= index < len(chunk):
                    raise ValueError(
                        f"AssetFeed Rerank response has an invalid index: {index}"
                    )
                results.append(
                    RerankResult(
                        index=start + index,
                        relevance_score=float(item["relevance_score"]),
                    )
                )
        results.sort(key=lambda result: result.relevance_score, reverse=True)
        return results[:top_n] if top_n is not None and top_n > 0 else results

    async def terminate(self) -> None:
        if self.client and not self.client.closed:
            await self.client.close()
            self.client = None
