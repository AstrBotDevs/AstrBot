import asyncio
import sqlite3

import pytest

from astrbot.core.db.vec_db.faiss_impl.document_storage import DocumentStorage
from astrbot.core.knowledge_base.retrieval.tokenizer import tokenize_text


@pytest.mark.asyncio
async def test_document_storage_fts_insert_search_and_delete(tmp_path):
    storage = DocumentStorage(str(tmp_path / "doc.db"))
    await storage.initialize()

    assert storage.fts5_available is True

    await storage.insert_documents_batch(
        doc_ids=["chunk-1", "chunk-2"],
        texts=["AstrBot 知识库召回性能优化", "FAISS 向量检索"],
        metadatas=[
            {"kb_doc_id": "doc-1", "kb_id": "kb-1", "chunk_index": 0},
            {"kb_doc_id": "doc-1", "kb_id": "kb-1", "chunk_index": 1},
        ],
    )

    results = await storage.search_sparse(["知识库"], limit=10)

    assert results is not None
    assert [result["doc_id"] for result in results] == ["chunk-1"]

    await storage.delete_document_by_doc_id("chunk-1")
    results = await storage.search_sparse(["知识库"], limit=10)

    assert results == []

    await storage.close()


@pytest.mark.asyncio
async def test_document_storage_fts_rebuilds_existing_documents(tmp_path):
    storage = DocumentStorage(str(tmp_path / "doc.db"))
    await storage.initialize()

    storage.fts5_available = False
    await storage.insert_document(
        doc_id="legacy-chunk",
        text="legacy 知识库 文本",
        metadata={"kb_doc_id": "doc-1", "kb_id": "kb-1", "chunk_index": 0},
    )

    storage.fts5_available = True
    storage._fts_index_ready = False

    results = await storage.search_sparse(["知识库"], limit=10)

    assert results is not None
    assert [result["doc_id"] for result in results] == ["legacy-chunk"]

    await storage.close()


@pytest.mark.asyncio
async def test_document_storage_fts_delete_skips_missing_fts_row(tmp_path):
    storage = DocumentStorage(str(tmp_path / "doc.db"))
    await storage.initialize()

    storage.fts5_available = False
    await storage.insert_document(
        doc_id="legacy-chunk",
        text="legacy 知识库 文本",
        metadata={"kb_doc_id": "doc-1", "kb_id": "kb-1", "chunk_index": 0},
    )

    storage.fts5_available = True
    await storage.delete_document_by_doc_id("legacy-chunk")

    assert await storage.get_document_by_doc_id("legacy-chunk") is None

    await storage.close()


@pytest.mark.asyncio
async def test_document_storage_fts_recovers_from_legacy_non_fts_table(tmp_path):
    db_path = tmp_path / "doc.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE documents_fts (rowid INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    storage = DocumentStorage(str(db_path))
    await storage.initialize()

    assert storage.fts5_available is True

    await storage.insert_document(
        doc_id="legacy-fix",
        text="legacy fts recovery text",
        metadata={"kb_doc_id": "doc-1", "kb_id": "kb-1", "chunk_index": 0},
    )
    results = await storage.search_sparse(["legacy"], limit=10)

    assert results is not None
    assert [result["doc_id"] for result in results] == ["legacy-fix"]

    await storage.close()


@pytest.mark.asyncio
async def test_document_storage_fts_rebuilds_index_of_split_words(tmp_path):
    db_path = tmp_path / "doc.db"
    # "Hoàn tiền" with separate accents, as in text copied from a PDF or macOS.
    texts = {
        "cat": "Кот спит",
        "current": "Ток",
        "refund": "Hoa\u0300n tie\u0302\u0300n",
    }
    storage = DocumentStorage(str(db_path))
    await storage.initialize()
    await storage.insert_documents_batch(
        doc_ids=list(texts),
        texts=list(texts.values()),
        metadatas=[{"chunk_index": index} for index in range(len(texts))],
    )
    await storage.close()

    # The index as it was written when such words were stored letter by letter.
    conn = sqlite3.connect(db_path)
    conn.execute("DROP TABLE documents_fts")
    conn.execute(
        "CREATE VIRTUAL TABLE documents_fts"
        " USING fts5(search_text, content='', tokenize='unicode61')"
    )
    conn.executemany(
        "INSERT INTO documents_fts(rowid, search_text) VALUES (?, ?)",
        [(index, " ".join(text)) for index, text in enumerate(texts.values(), 1)],
    )
    conn.commit()
    conn.close()

    storage = DocumentStorage(str(db_path))
    await storage.initialize()
    for query, expected in (("кот", ["cat"]), ("tiền", ["refund"])):
        results = await storage.search_sparse(tokenize_text(query, set()), limit=10)
        assert results is not None
        assert [result["doc_id"] for result in results] == expected

    await storage.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "other_word"),
    [
        ("दान", "दिन"),  # Differ in a vowel sign only.
        ("می\u200cرود", "رود"),  # A zero width non-joiner inside the word.
    ],
)
async def test_document_storage_fts_keeps_marks_and_joiners_in_words(
    tmp_path, text, other_word
):
    storage = DocumentStorage(str(tmp_path / "doc.db"))
    await storage.initialize()
    await storage.insert_document(doc_id="chunk", text=text, metadata={})

    for query, expected in ((text, ["chunk"]), (other_word, [])):
        results = await storage.search_sparse(tokenize_text(query, set()), limit=10)
        assert results is not None
        assert [result["doc_id"] for result in results] == expected

    await storage.close()


@pytest.mark.asyncio
async def test_document_storage_fts_rebuilds_once_for_simultaneous_searches(
    tmp_path, monkeypatch
):
    storage = DocumentStorage(str(tmp_path / "doc.db"))
    await storage.initialize()
    storage.fts5_available = False
    await storage.insert_document(doc_id="chunk", text="legacy", metadata={})
    storage.fts5_available = True

    rebuild = storage.rebuild_fts_index
    rebuilds = 0

    async def slow_rebuild():
        nonlocal rebuilds
        rebuilds += 1
        await asyncio.sleep(0.05)
        await rebuild()

    monkeypatch.setattr(storage, "rebuild_fts_index", slow_rebuild)
    searches = await asyncio.gather(
        *(storage.search_sparse(["legacy"], limit=10) for _ in range(4))
    )

    assert rebuilds == 1
    for results in searches:
        assert results is not None
        assert [result["doc_id"] for result in results] == ["chunk"]

    await storage.close()
