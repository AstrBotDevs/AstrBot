import asyncio
import sqlite3
from contextlib import aclosing, closing
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai.types.chat.chat_completion import ChatCompletion
from sqlalchemy import event
from sqlmodel import select

from astrbot.core.db import chat_usage_writer
from astrbot.core.db.po import ChatRequestStat
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.pipeline.process_stage.method import star_request
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources import chat_request, request_retry
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.usage_context import chat_usage_scope
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import EventType
from astrbot.dashboard.services.stat_service import StatService


@pytest.mark.asyncio
async def test_direct_plugin_chat_counts_each_attempt_and_keeps_historical_tokens(
    temp_db,
    monkeypatch,
):
    monkeypatch.setattr(chat_request, "db_helper", temp_db)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    service = StatService(temp_db, MagicMock(), {})
    assert (await service.get_provider_token_stats(1))["range_cache_hit_rate"] is None
    with pytest.warns(DeprecationWarning, match="insert_provider_stat"):
        await temp_db.insert_provider_stat(
            umo="test:FriendMessage:old",
            provider_id="old-provider",
            stats={"token_usage": {"input_other": 9}},
        )
    config = {"provider": [], "provider_sources": [], "provider_settings": {}}
    manager = ProviderManager(
        MagicMock(confs={"default": config}, get_conf=MagicMock(return_value=config)),
        temp_db,
        SimpleNamespace(default_persona=""),
    )
    await manager.load_provider(
        {
            "id": "test-provider",
            "key": ["test-key"],
            "model": "default-model",
            "enable": True,
            "type": "openai_chat_completion",
        }
    )
    provider = await manager.get_provider_by_id("test-provider")
    assert isinstance(provider, ProviderOpenAIOfficial)
    completion = ChatCompletion.model_validate(
        {
            "id": "completion",
            "object": "chat.completion",
            "created": 0,
            "model": "other-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                },
            ],
            "usage": {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
                "prompt_tokens_details": {"cached_tokens": 3},
            },
        }
    )
    monkeypatch.setattr(
        provider.client.chat.completions,
        "create",
        AsyncMock(side_effect=[httpx.ConnectError("retry"), completion]),
    )

    async def handle(event):
        response = await provider.text_chat(
            prompt="hello", model="other-model", request_max_retries=2
        )
        assert response.completion_text == "ok"

    plugin = StarMetadata(name="test_plugin", author="author")
    monkeypatch.setitem(star_request.star_map, "test_plugin", plugin)
    handler = SimpleNamespace(
        handler=handle,
        handler_name="handle",
        handler_full_name="test_plugin.handle",
        handler_module_path="test_plugin",
        event_type=EventType.AdapterMessageEvent,
        event_filters=[],
        extras_configs={},
    )
    event = MagicMock()
    event.get_extra.side_effect = {"activated_handlers": [handler]}.get
    event.is_stopped.return_value = False
    try:
        async for _ in star_request.StarRequestSubStage().process(event):
            pass
    finally:
        await provider.terminate()

    await temp_db.chat_usage_writer.flush()
    async with temp_db.get_db() as session:
        rows = (
            (
                await session.execute(
                    select(ChatRequestStat).order_by(ChatRequestStat.id)
                )
            )
            .scalars()
            .all()
        )
    assert [(row.status, row.token_output) for row in rows] == [
        ("error", None),
        ("completed", 7),
    ]
    assert {row.plugin_id for row in rows} == {plugin.plugin_id}
    assert {row.provider_model for row in rows} == {"other-model"}
    assert rows[1].token_input_other == 8
    assert rows[1].token_input_cached == 3

    stats = await service.get_provider_token_stats(1)
    assert stats["range_total_tokens"] == 27
    assert stats["range_total_calls"] == 3
    assert stats["range_success_rate"] == pytest.approx(2 / 3)
    assert stats["range_unknown_usage_calls"] == 1
    assert stats["range_cache_hit_rate"] == pytest.approx(3 / 20)
    assert stats["range_by_plugin"] == [
        {"plugin_id": plugin.plugin_id, "tokens": 18, "calls": 2},
    ]


@pytest.mark.asyncio
async def test_usage_queue_batches_writes_and_drains_on_close(temp_db, monkeypatch):
    monkeypatch.setattr(chat_usage_writer, "QUEUE_CAPACITY", 3)
    monkeypatch.setattr(chat_usage_writer, "BATCH_SIZE", 2)
    writer = chat_usage_writer.ChatUsageWriter(temp_db)
    await temp_db.initialize()
    batch_sizes = []

    @event.listens_for(temp_db.engine.sync_engine, "before_cursor_execute")
    def count_inserts(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO chat_request_stats"):
            batch_sizes.append(len(parameters) if executemany else 1)

    for output in range(4):
        writer.enqueue(
            ChatRequestStat(
                created_at=datetime.now(UTC),
                provider_id="provider",
                provider_model="model",
                status="completed",
                token_output=output,
                duration=0.1,
            )
        )
    assert batch_sizes == []

    await writer.close()

    assert batch_sizes == [2, 1]
    async with temp_db.get_db() as session:
        result = await session.execute(
            select(ChatRequestStat.token_output).order_by(ChatRequestStat.id)
        )
        assert result.scalars().all() == [0, 1, 2]


@pytest.mark.asyncio
async def test_registered_adapter_does_not_duplicate_native_attempts(
    temp_db, monkeypatch
):
    monkeypatch.setattr(chat_request, "db_helper", temp_db)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    class Adapter:
        provider_config = {"id": "provider-a", "provider_source_id": "source-a"}

        def get_model(self):
            return "model-a"

        async def text_chat(self, *, native=False):
            if native:

                async def make_request():
                    raise httpx.ConnectError("temporary")

                async with chat_request.chat_request(
                    self,
                    "Provider",
                    "model-a",
                    make_request,
                    conversation_id="native-test",
                    max_attempts=2,
                ):
                    raise AssertionError("Failed requests should not yield.")
            return LLMResponse(
                role="assistant",
                completion_text="done",
                usage=TokenUsage(input_other=2, input_cached=1, output=3),
            )

        async def text_chat_stream(self):
            yield LLMResponse(
                role="assistant",
                completion_text="part",
                usage=TokenUsage(input_other=2, input_cached=0, output=1),
                is_chunk=True,
            )
            await asyncio.Event().wait()

    adapter = Adapter()
    chat_request.instrument_chat_adapter(adapter)
    chat_request.instrument_chat_adapter(adapter)
    event = SimpleNamespace(
        unified_msg_origin="qq:GroupMessage:session-a",
        agent_session=SimpleNamespace(session_id="conversation-a"),
        trace=SimpleNamespace(trace_id="trace-a"),
    )
    token = current_message_event.set(event)
    try:
        with chat_usage_scope("tool_requery", "plugin-a"):
            await adapter.text_chat()
        with (
            chat_usage_scope("compression", "plugin-b"),
            pytest.raises(httpx.ConnectError),
        ):
            await adapter.text_chat(native=True)
        async with aclosing(adapter.text_chat_stream()) as replies:
            assert (await anext(replies)).is_chunk
    finally:
        current_message_event.reset(token)

    await temp_db.chat_usage_writer.close()
    async with temp_db.get_db() as session:
        rows = (
            (
                await session.execute(
                    select(ChatRequestStat).order_by(ChatRequestStat.id)
                )
            )
            .scalars()
            .all()
        )
    assert [(row.granularity, row.status) for row in rows] == [
        ("adapter", "completed"),
        ("transport", "error"),
        ("transport", "error"),
        ("adapter", "aborted"),
    ]
    assert [(row.plugin_id, row.request_kind) for row in rows] == [
        ("plugin-a", "tool_requery"),
        ("plugin-b", "compression"),
        ("plugin-b", "compression"),
        (None, "chat"),
    ]
    assert [row.conversation_id for row in rows] == [
        "conversation-a",
        "native-test",
        "native-test",
        "conversation-a",
    ]
    assert [row.token_output for row in rows] == [3, None, None, 1]
    assert {row.provider_source_id for row in rows} == {"source-a"}
    assert {row.trace_id for row in rows} == {"trace-a"}
    service = StatService(temp_db, MagicMock(), {})
    stats = await service.get_provider_token_stats(1)
    assert stats["range_usage_coverage"] == {
        "reported": 1,
        "partial": 1,
        "missing": 2,
        "legacy": 0,
    }
    for dimension, groups in stats["range_breakdowns"].items():
        assert sum(row["calls"] for row in groups) == 4, dimension
        assert sum(row["tokens"] for row in groups) == 9, dimension


@pytest.mark.asyncio
async def test_chat_request_migration_keeps_native_rows_at_their_original_granularity(
    tmp_path,
):
    filename = tmp_path / "prior.sqlite"
    with closing(sqlite3.connect(filename)) as con:
        con.execute("""
            CREATE TABLE chat_request_stats (
                id INTEGER PRIMARY KEY, created_at DATETIME, provider_id VARCHAR,
                provider_model VARCHAR, umo VARCHAR, conversation_id VARCHAR,
                plugin_id VARCHAR, status VARCHAR, token_input_other INTEGER,
                token_input_cached INTEGER, token_output INTEGER, duration FLOAT,
                time_to_first_token FLOAT
            )
        """)
        con.execute("""
            INSERT INTO chat_request_stats VALUES (
                1, '2026-01-01 12:00:00', 'p', 'm', 'q:FriendMessage:s',
                'conversation', 'plugin', 'completed', 2, 3, 4, 5.0, NULL
            )
        """)
        con.commit()

    db = SQLiteDatabase(str(filename))
    try:
        await db.initialize()
        await db.initialize()
        async with db.get_db() as session:
            rows = (await session.execute(select(ChatRequestStat))).scalars().all()
        assert len(rows) == 1
        assert rows[0].provider_id == "p"
        assert rows[0].token_output == 4
        assert rows[0].provider_source_id is None
        assert rows[0].request_kind is None
        assert rows[0].granularity is None
    finally:
        await db.engine.dispose()
