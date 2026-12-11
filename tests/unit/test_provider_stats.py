from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai.types.chat.chat_completion import ChatCompletion
from sqlalchemy import event, text
from sqlmodel import select

import astrbot
from astrbot.core.backup.exporter import AstrBotExporter
from astrbot.core.db import chat_usage_writer
from astrbot.core.db.po import ChatRequestStat
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.pipeline.process_stage.method import star_request
from astrbot.core.provider.sources import chat_request, request_retry
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import EventType
from astrbot.dashboard.services.stat_service import StatService


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["4.30.0", "4.32.0"])
async def test_direct_plugin_chat_counts_each_attempt_and_keeps_historical_tokens(
    temp_db,
    monkeypatch,
    version,
):
    monkeypatch.setattr(astrbot, "__version__", version)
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
    provider = ProviderOpenAIOfficial(
        {"id": "test-provider", "key": ["test-key"], "model": "default-model"},
        {},
    )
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
                    select(ChatRequestStat)
                    .where(ChatRequestStat.legacy_agent_type.is_(None))
                    .order_by(ChatRequestStat.id)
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
                created_at=datetime.now(timezone.utc),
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
async def test_upgrade_waits_for_legacy_worker_to_disconnect(temp_db, monkeypatch):
    monkeypatch.setattr(astrbot, "__version__", "4.30.0")
    await temp_db.initialize()
    upgraded = SQLiteDatabase(temp_db.db_path)

    @event.listens_for(upgraded.engine.sync_engine, "connect")
    def shorten_busy_timeout(connection, _):
        connection.execute("PRAGMA busy_timeout=20")

    try:
        monkeypatch.setattr(astrbot, "__version__", "4.32.0")
        with pytest.raises(RuntimeError, match="Stop .*SQLite"):
            await upgraded.initialize()

        # The idle worker can still commit its last turn after the refused upgrade.
        monkeypatch.setattr(astrbot, "__version__", "4.30.0")
        with pytest.warns(DeprecationWarning):
            await temp_db.insert_provider_stat(
                umo="bot:group:1",
                provider_id="old",
                stats={"token_usage": {"output": 7}},
            )
        await temp_db.engine.dispose()

        monkeypatch.setattr(astrbot, "__version__", "4.32.0")
        await upgraded.initialize()
        stats = await StatService(upgraded, MagicMock(), {}).get_provider_token_stats(1)
        assert stats["range_total_tokens"] == 7
        exported = await AstrBotExporter(upgraded)._export_main_database()
        assert "provider_stats" not in exported
        assert [row["token_output"] for row in exported["chat_request_stats"]] == [7]
        async with temp_db.engine.connect() as other_connection:
            assert (
                await other_connection.scalar(
                    text("SELECT count(*) FROM chat_request_stats")
                )
                == 1
            )
    finally:
        await upgraded.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_requests", [False, True], ids=["legacy-only", "mixed"])
async def test_direct_upgrade_and_restart(
    temp_db, monkeypatch, historical_turns, with_requests
):
    monkeypatch.setattr(astrbot, "__version__", "4.31.0")
    async with temp_db.get_db() as session, session.begin():
        session.add_all(historical_turns)
        if with_requests:
            session.add(
                ChatRequestStat(
                    id=1,
                    created_at=datetime.now(timezone.utc),
                    provider_id="new",
                    provider_model="model",
                    plugin_id="plugin",
                    status="completed",
                    token_input_other=11,
                    token_input_cached=3,
                    token_output=8,
                    duration=1,
                )
            )
    before = await StatService(temp_db, MagicMock(), {}).get_provider_token_stats(1)
    assert before["range_total_tokens"] == (47 if with_requests else 25)
    assert before["range_total_calls"] == (2 if with_requests else 1)
    # Match the released schemas, including the original request ledger.
    async with temp_db.engine.begin() as conn:
        await conn.execute(
            text(
                "ALTER TABLE chat_request_stats DROP COLUMN legacy_agent_type"
                if with_requests
                else "DROP TABLE chat_request_stats"
            )
        )
    await temp_db.engine.dispose()

    monkeypatch.setattr(astrbot, "__version__", "4.32.0")
    for _ in range(2):
        upgraded = SQLiteDatabase(temp_db.db_path)
        try:
            after = await StatService(
                upgraded, MagicMock(), {}
            ).get_provider_token_stats(1)
            for key in before:
                if key.startswith("range_"):
                    assert after[key] == before[key], key
            async with upgraded.get_db() as session:
                assert not await session.scalar(
                    text("SELECT 1 FROM sqlite_master WHERE name='provider_stats'")
                )
                turns = (
                    (
                        await session.execute(
                            select(ChatRequestStat)
                            .where(ChatRequestStat.legacy_agent_type.is_not(None))
                            .order_by(ChatRequestStat.provider_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert [
                    (
                        r.legacy_agent_type,
                        r.token_input_other,
                        r.token_input_cached,
                        r.token_output,
                    )
                    for r in turns
                ] == [("external", 2, 3, 4), ("internal", 13, 5, 7)]
                turn = turns[1]
                assert turn.conversation_id == "c1"
                assert turn.created_at == historical_turns[0].created_at.replace(
                    tzinfo=None
                )
                assert turn.provider_model == ""
                assert turn.time_to_first_token == 0.25
                assert turn.duration == 2.5
        finally:
            await upgraded.engine.dispose()


@pytest.mark.asyncio
async def test_failed_verification_rolls_back_and_can_retry(
    temp_db, monkeypatch, historical_turns
):
    monkeypatch.setattr(astrbot, "__version__", "4.30.0")
    async with temp_db.get_db() as session, session.begin():
        session.add_all(historical_turns)
        await session.execute(
            text("""
            CREATE TRIGGER change_cached_usage AFTER INSERT ON chat_request_stats BEGIN
                UPDATE chat_request_stats SET token_input_cached = token_input_cached + 1
                WHERE id = NEW.id;
            END
        """)
        )
    monkeypatch.setattr(astrbot, "__version__", "4.32.0")
    with pytest.raises(RuntimeError, match="failed verification"):
        await temp_db.initialize()
    async with temp_db.engine.begin() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM provider_stats")) == 2
        assert await conn.scalar(text("SELECT count(*) FROM chat_request_stats")) == 0
        await conn.execute(text("DROP TRIGGER change_cached_usage"))
    await temp_db.initialize()
    async with temp_db.get_db() as session:
        assert (
            await session.scalar(text("SELECT count(*) FROM chat_request_stats")) == 2
        )
