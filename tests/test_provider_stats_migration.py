"""Upgrade and restore historical provider usage through the normal entry points."""

import json
import zipfile
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlmodel import select

import astrbot
from astrbot.core.backup import importer
from astrbot.core.backup.exporter import AstrBotExporter
from astrbot.core.backup.importer import AstrBotImporter
from astrbot.core.db.po import ChatRequestStat, ProviderStat
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.dashboard.services.stat_service import StatService


@pytest.fixture
def historical_turns():
    return [
        ProviderStat(
            id=1,
            umo="bot:group:1",
            provider_id="old",
            conversation_id="c1",
            token_input_other=13,
            token_input_cached=5,
            token_output=7,
            status="aborted",
            start_time=2.0,
            end_time=4.5,
            time_to_first_token=0.25,
        ),
        ProviderStat(
            id=2,
            umo="bot:group:2",
            provider_id="external",
            agent_type="external",
            token_input_other=2,
            token_input_cached=3,
            token_output=4,
        ),
    ]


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
                    created_at=datetime.now(UTC),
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


@pytest.mark.asyncio
@pytest.mark.parametrize("with_requests", [False, True], ids=["legacy-only", "mixed"])
async def test_restore_legacy_zip(
    temp_db, tmp_path, monkeypatch, historical_turns, with_requests
):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setattr(astrbot, "__version__", "4.32.0")
    monkeypatch.setattr(importer, "VERSION", "4.32.0")
    data = {"provider_stats": [r.model_dump(mode="json") for r in historical_turns]}
    if with_requests:
        data["chat_request_stats"] = [
            {
                "id": 1,
                "created_at": datetime.now(UTC).isoformat(),
                "provider_id": "new",
                "provider_model": "model",
                "status": "error",
                "duration": 1.0,
            }
        ]
    manifest = {
        "version": "1.1",
        "astrbot_version": "4.30.0",
        "schema_version": {"main_db": "v4"},
        "tables": {"main_db": list(data)},
    }
    archive = tmp_path / "old.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("databases/main_db.json", json.dumps(data))

    restore = AstrBotImporter(temp_db)
    assert restore.pre_check(str(archive)).can_import
    for _ in range(2):
        result = await restore.import_all(str(archive))
        assert result.success, result.errors
        stats = await StatService(temp_db, MagicMock(), {}).get_provider_token_stats(1)
        assert stats["range_total_tokens"] == 25
        assert stats["range_total_calls"] == (2 if with_requests else 1)
        assert stats["range_unknown_usage_calls"] == int(with_requests)
        assert stats["range_cache_hit_rate"] == pytest.approx(5 / 18)
        assert stats["range_success_rate"] == (0.5 if with_requests else 1.0)
    exported = await AstrBotExporter(temp_db)._export_main_database()
    assert "provider_stats" not in exported
    assert len(exported["chat_request_stats"]) == 2 + int(with_requests)
    assert sorted(
        (
            r["legacy_agent_type"],
            r["token_input_other"],
            r["token_input_cached"],
            r["token_output"],
        )
        for r in exported["chat_request_stats"]
        if r["legacy_agent_type"]
    ) == [("external", 2, 3, 4), ("internal", 13, 5, 7)]

    # A broken replacement must leave the previously imported ledger intact.
    data["provider_stats"].append(data["provider_stats"][0])
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("databases/main_db.json", json.dumps(data))
    assert not (await restore.import_all(str(archive))).success
    assert (await AstrBotExporter(temp_db)._export_main_database()) == exported


@pytest.mark.parametrize(
    ("source", "target", "tables", "allowed"),
    [
        ("4.30.0", "4.31.0", ["provider_stats"], False),
        ("4.30.0", "4.32.0-beta.1", ["provider_stats"], True),
        ("4.30.0", "4.32.0", ["chat_request_stats"], False),
        ("4.33.0", "4.32.0", ["provider_stats"], False),
        ("3.9.0", "4.32.0", ["provider_stats"], False),
    ],
)
def test_backup_version_policy(monkeypatch, source, target, tables, allowed):
    monkeypatch.setattr(importer, "VERSION", target)
    manifest = {
        "astrbot_version": source,
        "schema_version": {"main_db": "v4"},
        "tables": {"main_db": tables},
    }
    result = AstrBotImporter(MagicMock())._check_version_compatibility(manifest)
    assert result["can_import"] is allowed
