import asyncio
import json
import locale
import math
import time

import pytest
import pytest_asyncio

from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.star.base import Star
from astrbot.core.utils import plugin_kv_store
from astrbot.core.utils.plugin_scope import plugin_scope
from astrbot.core.utils.shared_preferences import SharedPreferences


def _assert_same_json_value(actual, expected) -> None:
    assert type(actual) is type(expected)
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key, item in expected.items():
            _assert_same_json_value(actual[key], item)
    elif isinstance(expected, list):
        assert len(actual) == len(expected)
        for actual_item, expected_item in zip(actual, expected, strict=True):
            _assert_same_json_value(actual_item, expected_item)
    else:
        assert actual == expected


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


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(math.nan, id="nan"),
        pytest.param(math.inf, id="inf"),
        pytest.param(-math.inf, id="-inf"),
        pytest.param([1.0, math.nan], id="nested-list-nan"),
        pytest.param({"limit": math.inf}, id="nested-dict-inf"),
        pytest.param(
            {"rows": [{"ratio": -math.inf}]},
            id="deeply-nested-neg-inf",
        ),
    ],
)
@pytest.mark.asyncio
async def test_plugin_storage_rejects_non_finite_numbers(
    preferences, monkeypatch, value
):
    store, _ = preferences
    monkeypatch.setattr(plugin_kv_store, "sp", store)
    storage = plugin_kv_store.PluginStorage("alice/weather")
    await storage.set("ratio", 1.5)

    with pytest.raises(ValueError, match="only finite numbers"):
        await storage.set("ratio", value)

    assert await storage.get("ratio") == 1.5
    store.invalidate_cache()
    assert await storage.get("ratio") == 1.5


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(math.nan, id="nan"),
        pytest.param({"rows": [{"ratio": math.inf}]}, id="nested-inf"),
    ],
)
@pytest.mark.asyncio
async def test_plugin_kv_mixin_rejects_non_finite_numbers(
    preferences, mock_context, monkeypatch, value
):
    store, _ = preferences
    monkeypatch.setattr(plugin_kv_store, "sp", store)
    plugin = Star(mock_context)
    plugin.plugin_id = "alice/weather"
    await plugin.put_kv_data("ratio", 1.5)

    with pytest.raises(ValueError, match="only finite numbers"):
        await plugin.put_kv_data("ratio", value)

    assert await plugin.get_kv_data("ratio", None) == 1.5
    store.invalidate_cache()
    assert await plugin.get_kv_data("ratio", None) == 1.5


@pytest.mark.asyncio
async def test_plugin_storage_rejects_integer_over_digit_limit(
    preferences, monkeypatch
):
    store, _ = preferences
    monkeypatch.setattr(plugin_kv_store, "sp", store)
    storage = plugin_kv_store.PluginStorage("alice/weather")
    await storage.set("ratio", 1.5)

    for invalid in (10**4300, {"rows": [10**4300]}):
        with pytest.raises(ValueError, match="digit limit"):
            await storage.set("ratio", invalid)
        assert await storage.get("ratio") == 1.5

    store.invalidate_cache()
    assert await storage.get("ratio") == 1.5
    boundary = 10**4299
    await storage.set("ratio", boundary)
    assert await storage.get("ratio") == boundary


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="zero"),
        pytest.param(42, id="int"),
        pytest.param(1.25, id="float"),
        pytest.param(-2.5, id="negative-float"),
        pytest.param(None, id="none"),
        pytest.param(True, id="bool"),
        pytest.param("text", id="str"),
        pytest.param([0, 1.5, None, {"enabled": False}], id="list"),
        pytest.param({"enabled": True, "flags": [False, 0, None]}, id="bools"),
        pytest.param({"limit": 1.5, "retries": 2, "tags": []}, id="dict"),
    ],
)
@pytest.mark.asyncio
async def test_plugin_storage_preserves_finite_json_values(
    preferences, monkeypatch, value
):
    store, _ = preferences
    monkeypatch.setattr(plugin_kv_store, "sp", store)
    storage = plugin_kv_store.PluginStorage("alice/weather")

    await storage.set("value", value)

    _assert_same_json_value(await storage.get("value", object()), value)
    store.invalidate_cache()
    _assert_same_json_value(await storage.get("value", object()), value)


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
