import abc
from dataclasses import dataclass


@dataclass
class Result:
    """A ranked vector hit.

    For knowledge-base retrieval, data contains the chunk ID in `doc_id`, its
    `text`, and JSON-encoded `metadata` with kb_id, kb_doc_id and chunk_index.
    """

    similarity: float
    data: dict


class BaseVecDB:
    async def initialize(self) -> None:
        """Initialize the vector database."""

    @abc.abstractmethod
    async def insert(
        self,
        content: str,
        metadata: dict | None = None,
        id: str | None = None,
    ) -> int:
        """Store a document and its embedding under the same internal ID.

        Args:
            content: Document text to store and embed.
            metadata: Optional attributes for filtering search results.
            id: External document ID. The backend generates one if omitted.

        Returns:
            The internal document ID.
        """
        ...

    @abc.abstractmethod
    async def insert_batch(
        self,
        contents: list[str],
        metadatas: list[dict] | None = None,
        ids: list[str] | None = None,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        embedding_contents: list[str] | None = None,
    ) -> list[int]:
        """Store a batch of documents and their corresponding embeddings.

        Args:
            contents: Document texts in input order.
            metadatas: Optional metadata for each document, in the same order.
            ids: External document IDs. The backend generates them if omitted.
            batch_size: Number of texts per embedding request.
            tasks_limit: Maximum number of concurrent embedding requests.
            max_retries: Maximum number of attempts per batch.
            progress_callback: Async callback receiving the completed and total
                text counts after each successful batch.
            embedding_contents: Optional enriched texts used only for embeddings.

        Returns:
            Internal document IDs in input order, or an empty list for an empty batch.
        """
        ...

    @abc.abstractmethod
    async def retrieve(
        self,
        query: str,
        top_k: int = 5,
        fetch_k: int = 20,
        rerank: bool = False,
        metadata_filters: dict | None = None,
    ) -> list[Result]:
        """Retrieve similar documents.

        Args:
            query: Text to search for.
            top_k: Maximum number of results to return.
            fetch_k: Number of candidates to fetch before filtering.
            rerank: Whether to rerank matches when a reranker is available.
            metadata_filters: Metadata constraints on matching documents.

        Returns:
            Matching documents in ranked order.
        """
        ...

    @abc.abstractmethod
    async def delete(self, doc_id: str) -> bool:
        """Delete a document by its external ID.

        Args:
            doc_id: External document ID.

        Returns:
            True if the document was deleted, or False if it did not exist.
        """
        ...

    @abc.abstractmethod
    async def close(self): ...
