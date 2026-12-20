import asyncio
import json
import locale
import time

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.star.base import Star
from astrbot.core.utils import plugin_kv_store
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.shared_preferences import SharedPreferences


@pytest_asyncio.fixture
async def preferences(tmp_path):
    database = SQLiteDatabase(str(tmp_path / "preferences.db"))
    await database.initialize()
    store = SharedPreferences(database, tmp_path / "preferences.json")
    await store.initialize()
    try:
        yield store, database
    finally:
        await store.close()
        await database.engine.dispose()


@pytest.mark.asyncio
async def test_plugin_storage_shares_legacy_data_and_keeps_its_owner(
    preferences, mock_context, monkeypatch
):
    store, _ = preferences
    monkeypatch.setattr(plugin_kv_store, "sp", store)
    plugin = Star(mock_context)
    plugin.plugin_id = "alice/weather"
    await plugin.put_kv_data("z", None)
    store.invalidate_cache()

    with pytest.raises(RuntimeError, match="plugin callback"):
        _ = mock_context.storage
    with plugin_scope(plugin.plugin_id):
        storage = mock_context.storage
        assert await storage.has("z") and await storage.get("z", 42) is None
        assert not await storage.has("missing")
        assert await storage.get("missing", 42) == 42
        await storage.set("a", {"enabled": True})
        with pytest.raises(ValueError):
            await storage.set("a", {"invalid": b"bytes"})
        assert await plugin.get_kv_data("a", None) == {"enabled": True}

    with plugin_scope("bob/weather"):
        other = mock_context.storage
        await other.set("z", "other")
        assert await storage.keys() == ["a", "z"]
        assert await storage.items() == [("a", {"enabled": True}), ("z", None)]
        assert await storage.count() == 2
        await storage.delete("a")
        assert await plugin.get_kv_data("a", None) is None
        await storage.clear()
        assert await storage.count() == 0 and not await storage.has("z")
        assert await other.items() == [("z", "other")]


@pytest.mark.asyncio
async def test_plugin_writes_share_bounded_transactions_and_preserve_order(preferences):
    store, database = preferences
    commits = 0

    @event.listens_for(database.engine.sync_engine, "commit")
    def count_commit(_connection):
        nonlocal commits
        commits += 1

    await asyncio.gather(
        *(store.put_async("plugin", "a", "count", i) for i in range(65)),
        store.put_async("plugin", "b", "count", None),
    )
    assert commits == 2
    assert (await database.get_preference("plugin", "a", "count")).value == {"val": 64}
    assert (await database.get_preference("plugin", "b", "count")).value == {
        "val": None
    }

    async with asyncio.timeout(5):
        await asyncio.gather(
            store.put_async("plugin", "a", "x", 1),
            store.put_async("plugin", "b", "x", 2),
            store.remove_async("plugin", "a", "x"),
            store.put_async("plugin", "b", "y", 3),
            store.clear_async("plugin", "b"),
            # Legacy plugin APIs can pass a numeric key.
            store.put_async("plugin", "a", 123, 4),
            store.put_async("plugin", "b", "x", 5),
        )
    assert await database.get_preference("plugin", "a", "x") is None
    assert await database.get_preference("plugin", "b", "y") is None
    assert (await database.get_preference("plugin", "a", "123")).value == {"val": 4}
    assert (await database.get_preference("plugin", "b", "x")).value == {"val": 5}


@pytest.mark.asyncio
async def test_failed_plugin_transaction_rolls_back_and_isolates_bad_write(preferences):
    store, database = preferences
    async with database.engine.begin() as conn:
        await conn.exec_driver_sql("""
            CREATE TRIGGER reject_key BEFORE INSERT ON preferences WHEN NEW.key = 'bad'
            BEGIN SELECT RAISE(ABORT, 'invalid key'); END
        """)

    # Even a previously executed chunk must roll back with the rejected row.
    with pytest.raises(IntegrityError):
        await database.upsert_plugin_preferences(
            [("a", "blob", "x" * (1024 * 1024)), ("b", "bad", 0)]
        )
    assert await database.get_preference("plugin", "a", "blob") is None

    before, failed, after = await asyncio.gather(
        store.put_async("plugin", "a", "first", 1),
        store.put_async("plugin", "b", "bad", 2),
        store.put_async("plugin", "a", "last", 3),
        return_exceptions=True,
    )
    assert before is after is None
    assert isinstance(failed, IntegrityError)
    assert await database.get_preference("plugin", "b", "bad") is None
    assert await store.get_async("plugin", "b", "bad") is None
    assert (await database.get_preference("plugin", "a", "first")).value == {"val": 1}
    assert (await database.get_preference("plugin", "a", "last")).value == {"val": 3}


@pytest.mark.asyncio
async def test_cancelled_writer_releases_waiters_and_resumes_at_delete(
    preferences, monkeypatch
):
    store, database = preferences
    await store.put_async("plugin", "p", "old", 1)
    started = asyncio.Event()

    async def blocked(_items):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(database, "upsert_plugin_preferences", blocked)
    async with asyncio.timeout(5):
        writes = asyncio.gather(
            store.put_async("plugin", "p", "x", 2),
            store.put_async("plugin", "p", "y", 3),
            store.remove_async("plugin", "p", "old"),
            store.put_async("plugin", "p", "new", 4),
            return_exceptions=True,
        )
        await started.wait()
        store._writer_task.cancel()
        first, second, removed, last = await writes
        await store.flush()
    assert isinstance(first, asyncio.CancelledError)
    assert isinstance(second, asyncio.CancelledError)
    assert removed is last is None
    assert await store.get_async("plugin", "p", "x") is None
    assert await store.get_async("plugin", "p", "y") is None
    assert await database.get_preference("plugin", "p", "old") is None
    assert (await database.get_preference("plugin", "p", "new")).value == {"val": 4}


def test_loop_shutdown_preserves_queued_sync_delete_and_newer_put():
    started = asyncio.Event()
    persisted = []

    class Driver:
        async def upsert_plugin_preferences(self, items):
            started.set()
            await asyncio.Event().wait()

        async def remove_preference(self, scope, owner, key):
            persisted.append(("remove", key))

        async def insert_preference_or_update(self, scope, owner, key, value):
            persisted.append(("put", key, value))

    store = SharedPreferences(Driver())

    async def interrupt_batch():
        await store.initialize()
        store.put("x", 1, "plugin", "p")
        store.put("y", 2, "plugin", "p")
        store.remove("old", "plugin", "p")
        store.put("x", 3, "plugin", "p")
        await asyncio.wait_for(started.wait(), 5)

    try:
        asyncio.run(interrupt_batch())
        # The cancelled first write must not evict the pending replacement.
        assert store.get("x", scope="plugin", scope_id="p") == 3
        assert not persisted
    finally:
        asyncio.run(store.close())
    assert persisted == [("remove", "old"), ("put", "x", {"val": 3})]


@pytest.mark.asyncio
async def test_inherited_batch_method_respects_custom_single_writes(tmp_path):
    class Driver(SQLiteDatabase):
        async def insert_preference_or_update(self, scope, scope_id, key, value):
            value["driver"] = True
            return await super().insert_preference_or_update(
                scope, scope_id, key, value
            )

    database = Driver(str(tmp_path / "custom.db"))
    store = SharedPreferences(database)
    try:
        await asyncio.gather(
            *(store.put_async("plugin", "p", key, 1) for key in ("x", "y"))
        )
        rows = await database.get_preferences("plugin", "p")
        assert len(rows) == 2 and all(row.value["driver"] for row in rows)
    finally:
        await store.close()
        await database.engine.dispose()


@pytest.mark.asyncio
async def test_sync_put_updates_cache_and_persists_without_blocking(preferences):
    store, database = preferences

    started = time.monotonic()
    store.put("theme", "dark", scope="global", scope_id="global")

    assert time.monotonic() - started < 0.1
    assert store.get("theme", scope="global", scope_id="global") == "dark"

    await store.flush()
    persisted = await database.get_preference("global", "global", "theme")
    assert persisted is not None
    assert persisted.value == {"val": "dark"}


@pytest.mark.asyncio
async def test_async_put_waits_for_persistence(preferences):
    store, database = preferences

    await store.put_async("global", "global", "theme", "dark")

    persisted = await database.get_preference("global", "global", "theme")
    assert persisted is not None
    assert persisted.value == {"val": "dark"}


@pytest.mark.asyncio
async def test_sync_get_does_not_wait_for_an_exhausted_connection_pool(preferences):
    store, database = preferences
    pool = database.engine.pool
    capacity = pool.size() + pool._max_overflow
    connections = [await database.engine.connect() for _ in range(capacity)]
    released = asyncio.Event()

    async def release_connection():
        await asyncio.sleep(0.01)
        await connections.pop().close()
        released.set()

    release_task = asyncio.create_task(release_connection())
    try:
        assert (
            store.get(
                "missing",
                "default",
                scope="global",
                scope_id="global",
            )
            == "default"
        )
        await asyncio.wait_for(released.wait(), timeout=0.5)
    finally:
        await release_task
        for connection in connections:
            await connection.close()


@pytest.mark.asyncio
async def test_sync_writes_from_worker_threads_keep_fifo_order(preferences):
    store, database = preferences

    await asyncio.to_thread(
        store.put,
        "ordered",
        "first",
        "global",
        "global",
    )
    await asyncio.to_thread(
        store.put,
        "ordered",
        "second",
        "global",
        "global",
    )
    await store.flush()

    assert store.get("ordered", scope="global", scope_id="global") == "second"
    persisted = await database.get_preference("global", "global", "ordered")
    assert persisted is not None
    assert persisted.value == {"val": "second"}


@pytest.mark.asyncio
async def test_concurrent_sync_writes_keep_submission_order(
    preferences,
    monkeypatch,
):
    store, database = preferences
    original_schedule_write = store._schedule_write

    def delay_first_write(operation):
        if operation[4] == "first":
            time.sleep(0.05)
        original_schedule_write(operation)

    monkeypatch.setattr(store, "_schedule_write", delay_first_write)

    first = asyncio.create_task(
        asyncio.to_thread(
            store.put,
            "ordered",
            "first",
            "global",
            "global",
        )
    )
    await asyncio.sleep(0.01)
    second = asyncio.create_task(
        asyncio.to_thread(
            store.put,
            "ordered",
            "second",
            "global",
            "global",
        )
    )
    await asyncio.gather(first, second)
    await store.flush()

    persisted = await database.get_preference("global", "global", "ordered")
    assert persisted is not None
    assert persisted.value == {"val": "second"}


@pytest.mark.asyncio
async def test_initialize_does_not_load_all_preferences(tmp_path, monkeypatch):
    """Startup must not materialize the whole preferences table in memory."""
    database = SQLiteDatabase(str(tmp_path / "preload.db"))
    await database.initialize()

    def fail_on_unfiltered_load(scope=None, scope_id=None, key=None):
        if scope is None and scope_id is None and key is None:
            raise AssertionError("initialize() must not load all preferences")
        return original_get_preferences(scope, scope_id, key)

    original_get_preferences = database.get_preferences
    monkeypatch.setattr(database, "get_preferences", fail_on_unfiltered_load)

    store = SharedPreferences(database, tmp_path / "preferences.json")
    try:
        await store.initialize()
        assert store._cache == {}
    finally:
        await store.close()
        await database.engine.dispose()


@pytest.mark.asyncio
async def test_sync_reads_fall_back_to_database_without_preload(tmp_path):
    """Deprecated sync get() must read historical values written before startup."""
    database = SQLiteDatabase(str(tmp_path / "fallback.db"))
    await database.initialize()
    await database.insert_preference_or_update(
        "umo",
        "session",
        "provider",
        {"val": "provider-1"},
    )
    store = SharedPreferences(database, tmp_path / "preferences.json")
    try:
        await store.initialize()
        assert store._cache == {}
        assert store.get("provider", scope="umo", scope_id="session") == "provider-1"
        # Sync fallback reads must not backfill the in-memory overlay.
        assert store._cache == {}
    finally:
        await store.close()
        await database.engine.dispose()


@pytest.mark.asyncio
async def test_sync_range_reads_historical_and_process_local_values(tmp_path):
    """Deprecated range_get() must combine persisted and pending values."""
    database = SQLiteDatabase(str(tmp_path / "range-fallback.db"))
    await database.initialize()
    await database.insert_preference_or_update(
        "plugin",
        "example",
        "historical",
        {"val": "from-database"},
    )
    store = SharedPreferences(database, tmp_path / "preferences.json")
    try:
        await store.initialize()
        store.put(
            "pending",
            "from-overlay",
            scope="plugin",
            scope_id="example",
        )

        preferences = store.range_get("plugin", "example")
        values = {item.key: item.value["val"] for item in preferences}

        assert values == {
            "historical": "from-database",
            "pending": "from-overlay",
        }
        assert "historical" not in {cache_key for _, _, cache_key in store._cache}
    finally:
        await store.close()
        await database.engine.dispose()


@pytest.mark.asyncio
async def test_get_async_falls_back_to_database_without_caching(preferences):
    store, database = preferences
    await database.insert_preference_or_update(
        "plugin",
        "heavy_plugin",
        "blob",
        {"val": {"payload": [1, 2, 3]}},
    )

    assert store._cache == {}
    value = await store.get_async("plugin", "heavy_plugin", "blob")
    assert value == {"payload": [1, 2, 3]}
    assert await store.get_async("plugin", "heavy_plugin", "missing", "d") == "d"
    # Reads must not grow the in-memory overlay.
    assert store._cache == {}


@pytest.mark.asyncio
async def test_sync_get_reads_persisted_value_with_exhausted_pool(preferences):
    """Sync reads must not depend on the async connection pool."""
    store, database = preferences
    await database.insert_preference_or_update(
        "global",
        "global",
        "inactivated_llm_tools",
        {"val": ["tool-a"]},
    )

    pool = database.engine.pool
    capacity = pool.size() + pool._max_overflow
    connections = [await database.engine.connect() for _ in range(capacity)]
    try:
        assert store.get(
            "inactivated_llm_tools", scope="global", scope_id="global"
        ) == ["tool-a"]
    finally:
        for connection in connections:
            await connection.close()


def test_legacy_shared_preferences_file_is_read_as_utf8(tmp_path):
    """The v3 file holds raw non-ASCII, so the charset cannot depend on the OS locale."""
    from astrbot.core.db.migration.shared_preferences_v3 import SharedPreferences

    path = tmp_path / "shared_preferences.json"
    path.write_text(
        json.dumps({"greeting": "こんにちは \u2603 snowman"}, ensure_ascii=False),
        encoding="utf-8",
    )

    store = SharedPreferences(path)

    assert store.get("greeting") == "こんにちは \u2603 snowman"


def test_legacy_put_preserves_the_file_when_a_value_is_unencodable(tmp_path):
    """``open(path, "w")`` truncates before encoding, so a failed write must not
    destroy the preferences that are already on disk."""
    from astrbot.core.db.migration.shared_preferences_v3 import SharedPreferences

    path = tmp_path / "shared_preferences.json"
    original = {"keep": "value"}
    path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

    store = SharedPreferences(path)
    store.put("extra", "☃ snowman")

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "keep": "value",
        "extra": "☃ snowman",
    }


@pytest.mark.parametrize(
    ("encoding", "greeting"), [("gbk", "旧版偏好"), ("cp1252", "café")]
)
def test_legacy_preferences_preserve_locale_encoded_values(
    tmp_path, monkeypatch, encoding, greeting
):
    """Load files written by v3 before explicit UTF-8 persistence was introduced."""
    from astrbot.core.db.migration.shared_preferences_v3 import SharedPreferences

    path = tmp_path / "shared_preferences.json"
    original = json.dumps({"greeting": greeting}, ensure_ascii=False).encode(encoding)
    path.write_bytes(original)
    monkeypatch.setattr(locale, "getencoding", lambda: encoding)

    store = SharedPreferences(path)

    assert store.get("greeting") == greeting
    assert path.read_bytes() == original
    store.put("extra", "☃")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "greeting": greeting,
        "extra": "☃",
    }


def test_legacy_preferences_preserve_undecodable_file(tmp_path, monkeypatch):
    """A failed charset fallback must leave the original file available for recovery."""
    from astrbot.core.db.migration.shared_preferences_v3 import SharedPreferences

    path = tmp_path / "shared_preferences.json"
    original = b'{"greeting": "\xff"}'
    path.write_bytes(original)
    monkeypatch.setattr(locale, "getencoding", lambda: "utf-8")

    with pytest.raises(UnicodeDecodeError):
        SharedPreferences(path)

    assert path.read_bytes() == original


def test_legacy_preferences_preserve_invalid_json_after_fallback(tmp_path, monkeypatch):
    """Do not delete a legacy file if a fallback codec does not yield valid JSON."""
    from astrbot.core.db.migration.shared_preferences_v3 import SharedPreferences

    path = tmp_path / "shared_preferences.json"
    original = b'{"greeting": "caf\xe9"'
    path.write_bytes(original)
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")

    with pytest.raises(json.JSONDecodeError):
        SharedPreferences(path)

    assert path.read_bytes() == original
