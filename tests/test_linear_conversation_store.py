"""Recovery and reclamation invariants for independent linear conversations."""

import pytest


@pytest.mark.asyncio
async def test_unfinished_executions_protect_only_their_required_baseline(database):
    store = database.conversation_store
    conv = await store.create(
        umo="owner", platform_id="p", content=[{"role": "user", "content": "seed"}]
    )
    protected = (
        (
            await store.append(conv.conversation_id, [], history=[], origin="plugin")
        ).events
    )[0]
    await store.append(
        conv.conversation_id,
        [
            {
                "event_id": "message",
                "type": "message.appended",
                "payload": {"message": {"role": "user", "content": "active input"}},
            },
            {
                "event_id": "turn",
                "type": "turn.started",
                "payload": {"base_leaf_event_id": "message"},
            },

        ],
    )
    second = (
        (
            await store.append(
                conv.conversation_id,
                [
                    {
                        "type": "context.rebased",
                        "payload": {
                            "reason": "reset",
                            "origin": "plugin",
                            "messages": [],
                        },
                    }
                ],
            )
        ).events
    )[0]
    third = (
        (
            await store.append(
                conv.conversation_id,
                [
                    {
                        "type": "context.rebased",
                        "payload": {
                            "reason": "reset",
                            "origin": "plugin",
                            "messages": [],
                        },
                    }
                ],
            )
        ).events
    )[0]
    assert await store.get_context_availability(
        conv.conversation_id, [protected.event_id, second.event_id, third.event_id]
    ) == {
        protected.event_id: "available",
        second.event_id: "pruned",
        third.event_id: "available",
    }
    await store.append(
        conv.conversation_id,
        [
            {
                "type": "turn.finished",
                "payload": {"turn_id": "turn", "status": "completed"},
            }
        ],
    )
    assert (
        await store.get_context_availability(conv.conversation_id, [protected.event_id])
    )[protected.event_id] == "pruned"
    assert (await store.read(conv.conversation_id)).messages == []


@pytest.mark.asyncio
async def test_context_read_survives_concurrent_baseline_reclamation(
    temp_db, monkeypatch
):
    """Metadata and payloads must come from one view, even if a writer prunes."""
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import Select

    from astrbot.core.db.po import ConversationV3

    await temp_db.initialize()
    store = temp_db.conversation_store
    conv = await store.create(umo="owner", platform_id="p")
    original = [{"role": "user", "content": "before"}]
    replacement = [{"role": "user", "content": "after"}]
    await store.append(conv.conversation_id, [], history=original, origin="plugin")
    execute = AsyncSession.execute
    replaced = False

    async def interleave(session, statement, *args, **kwargs):
        nonlocal replaced
        result = await execute(session, statement, *args, **kwargs)
        if (
            not replaced
            and isinstance(statement, Select)
            and any(
                column.get("entity") is ConversationV3
                for column in statement.column_descriptions
            )
        ):
            replaced = True
            await store.append(
                conv.conversation_id, [], history=replacement, origin="plugin"
            )
        return result

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "execute", interleave)
        observed = await store.read(conv.conversation_id)
    assert replaced and observed.messages == original
    assert (await store.read(conv.conversation_id)).messages == replacement


@pytest.mark.asyncio
async def test_superseded_non_plugin_rebases_are_pruned_once_unreferenced(database):
    """Legacy replace, compaction, and migration rebases must be reclaimed when superseded."""
    store = database.conversation_store
    conv = await store.create(
        umo="owner", platform_id="p", content=[{"role": "user", "content": "seed"}]
    )
    seeded = (
        await store.events(conv.conversation_id, event_type="context.rebased")
    )[0]
    assert seeded.payload["origin"] == "system"

    legacy_replace = (
        await store.append(
            conv.conversation_id,
            [],
            history=[{"role": "user", "content": "replaced"}],
            reason="legacy_replace",
            origin="unknown",
        )
    ).events[0]
    await store.append(
        conv.conversation_id,
        [
            {
                "event_id": "msg-in-compaction-window",
                "type": "message.appended",
                "payload": {"message": {"role": "assistant", "content": "reply"}},
            },
            {
                "event_id": "turn-active",
                "type": "turn.started",
                "payload": {"base_leaf_event_id": "msg-in-compaction-window"},
            },
        ],
    )
    compaction = (
        await store.append(
            conv.conversation_id,
            [],
            history=[{"role": "user", "content": "compacted"}],
            reason="compaction",
            origin="system",
        )
    ).events[0]
    latest = (
        await store.append(
            conv.conversation_id,
            [],
            history=[{"role": "user", "content": "latest"}],
            reason="legacy_replace",
            origin="unknown",
        )
    ).events[0]

    # Active turn protects legacy_replace, while unreferenced seeded and compaction are pruned.
    assert await store.get_context_availability(
        conv.conversation_id,
        [seeded.event_id, legacy_replace.event_id, compaction.event_id, latest.event_id],
    ) == {
        seeded.event_id: "pruned",
        legacy_replace.event_id: "available",
        compaction.event_id: "pruned",
        latest.event_id: "available",
    }

    await store.append(
        conv.conversation_id,
        [
            {
                "type": "turn.finished",
                "payload": {"turn_id": "turn-active", "status": "completed"},
            }
        ],
    )
    assert (
        await store.get_context_availability(
            conv.conversation_id, [legacy_replace.event_id]
        )
    )[legacy_replace.event_id] == "pruned"
    assert (await store.read(conv.conversation_id)).messages == [
        {"role": "user", "content": "latest"}
    ]


@pytest.mark.asyncio
async def test_user_snapshots_survive_pruning_and_rewind_prunes_earlier_non_user_rebases(
    database,
):
    """Explicit user snapshots survive later rebases while rewind/branch prune old non-user ones."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    store = database.conversation_store
    umo = "webchat:FriendMessage:webchat!alice!s1"
    conv = await store.create(
        umo=umo, platform_id="webchat", content=[{"role": "user", "content": "seed"}]
    )
    seeded = (await store.events(conv.conversation_id, event_type="context.rebased"))[0]
    legacy1 = (
        await store.append(
            conv.conversation_id,
            [],
            history=[{"role": "user", "content": "legacy"}],
            reason="legacy_replace",
            origin="unknown",
        )
    ).events[0]

    writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
    await writer.start_turn({"kind": "im_wake"}, event_id="t1")
    user_row = await database.insert_platform_message_history(
        "webchat", "s1", {"type": "user", "message": []}, turn_id="t1"
    )
    await writer.save_history(
        [{"role": "user", "content": "legacy"}, {"role": "assistant", "content": "answer"}]
    )
    bot_row = await database.insert_platform_message_history(
        "webchat", "s1", {"type": "bot", "message": []}, turn_id="t1"
    )
    await writer.finish_turn("completed")

    snapshot = await store.read(conv.conversation_id)
    await store.rewind_webchat(
        conv.conversation_id,
        user_row.id,
        expected_head=snapshot.revision.head_seq,
        expected_leaf=snapshot.revision.leaf_event_id,
    )
    refreshed_bot = await database.get_platform_message_history_by_id(bot_row.id)
    assert refreshed_bot is not None and refreshed_bot.context_event_id

    # Rewind immediately prunes superseded non-user rebases while preserving the user snapshot.
    availability = await store.get_context_availability(
        conv.conversation_id, [seeded.event_id, legacy1.event_id, refreshed_bot.context_event_id]
    )
    assert availability[seeded.event_id] == "pruned"
    assert availability[legacy1.event_id] == "pruned"
    assert availability[refreshed_bot.context_event_id] == "available"

    # Subsequent non-user rebases still preserve the user snapshot so thread forking works.
    await store.append(
        conv.conversation_id,
        [],
        history=[{"role": "user", "content": "newer"}],
        reason="legacy_replace",
        origin="unknown",
    )
    assert (
        await store.get_context_availability(
            conv.conversation_id, [refreshed_bot.context_event_id]
        )
    )[refreshed_bot.context_event_id] == "available"
    fork = await store.create(
        umo="webchat:FriendMessage:webchat!alice!side",
        platform_id="webchat",
        source_event_id=refreshed_bot.context_event_id,
    )
    assert (await store.read(fork.conversation_id)).messages == [
        {"role": "user", "content": "legacy"},
        {"role": "assistant", "content": "answer"},
    ]

    # select_branch() likewise prunes earlier superseded non-user rebases immediately.
    branched = await store.create(
        umo="owner", platform_id="p", content=[{"role": "user", "content": "init"}]
    )
    old_non_user = (
        await store.append(
            branched.conversation_id,
            [],
            history=[{"role": "user", "content": "v2"}],
            reason="legacy_replace",
            origin="unknown",
        )
    ).events[0]
    msg = (
        await store.append(
            branched.conversation_id,
            [
                {
                    "type": "message.appended",
                    "payload": {"message": {"role": "assistant", "content": "reply"}},
                }
            ],
        )
    ).events[0]
    branch_snap = await store.read(branched.conversation_id)
    await store.select_branch(
        branched.conversation_id,
        msg.event_id,
        expected_head=branch_snap.revision.head_seq,
        expected_leaf=branch_snap.revision.leaf_event_id,
    )
    assert (
        await store.get_context_availability(
            branched.conversation_id, [old_non_user.event_id]
        )
    )[old_non_user.event_id] == "pruned"


@pytest.mark.asyncio
async def test_migration_reclaims_already_superseded_non_user_rebases_on_upgrade(
    database,
):
    """Startup migration reclaims pre-existing superseded non-user rebases without an append."""
    from datetime import UTC, datetime

    from astrbot.core.db.migration.migra_conversation_events import (
        migrate_conversations,
    )
    from astrbot.core.db.po import ConversationEvent, ConversationV3

    store = database.conversation_store
    async with database.get_db() as session:
        conv = ConversationV3(conversation_id="upgrade-cid", umo="owner", platform_id="p")
        session.add(conv)
        await session.flush()
        now = datetime.now(UTC)
        rows = [
            ConversationEvent(
                conversation_ref=conv.id,
                seq=1,
                event_id="created",
                type="conversation.created",
                payload={"umo": "owner", "platform_id": "p"},
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=2,
                event_id="seeded-sys",
                type="context.rebased",
                payload={
                    "reason": "migration",
                    "origin": "system",
                    "messages": [{"id": "m1", "message": {"role": "user", "content": "1"}}],
                },
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=3,
                event_id="protected-unk",
                type="context.rebased",
                payload={
                    "reason": "legacy_replace",
                    "origin": "unknown",
                    "messages": [{"id": "m2", "message": {"role": "user", "content": "2"}}],
                },
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=4,
                event_id="active-turn",
                type="turn.started",
                payload={"base_leaf_event_id": "protected-unk"},
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=5,
                event_id="superseded-unk",
                type="context.rebased",
                payload={
                    "reason": "legacy_replace",
                    "origin": "unknown",
                    "messages": [{"id": "m3", "message": {"role": "user", "content": "3"}}],
                },
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=6,
                event_id="user-snap",
                type="context.rebased",
                payload={
                    "reason": "snapshot",
                    "origin": "user",
                    "messages": [{"id": "m4", "message": {"role": "user", "content": "4"}}],
                },
                created_at=now,
            ),
            ConversationEvent(
                conversation_ref=conv.id,
                seq=7,
                event_id="latest-unk",
                type="context.rebased",
                payload={
                    "reason": "legacy_replace",
                    "origin": "unknown",
                    "messages": [{"id": "m5", "message": {"role": "user", "content": "5"}}],
                },
                created_at=now,
            ),
        ]
        session.add_all(rows)
        await session.commit()

    await migrate_conversations(store)

    assert await store.get_context_availability(
        "upgrade-cid",
        ["seeded-sys", "protected-unk", "superseded-unk", "user-snap", "latest-unk"],
    ) == {
        "seeded-sys": "pruned",
        "protected-unk": "available",
        "superseded-unk": "pruned",
        "user-snap": "available",
        "latest-unk": "available",
    }
    assert (await store.read("upgrade-cid")).messages == [
        {"role": "user", "content": "5"}
    ]


@pytest.mark.asyncio
async def test_retrying_pruned_rebase_handles_reclaimed_payload_safely(
    database, monkeypatch
):
    """Idempotent replay of a pruned rebase never crashes dereferencing payload."""
    from sqlalchemy.exc import SQLAlchemyError

    from astrbot.core.agent.conversation_events import (
        ConversationEventWriter,
        ConversationPersistenceError,
    )
    from astrbot.core.db.conversation import ContextUnavailableError

    store = database.conversation_store

    # Case 1: Rebase pruned because a legacy snapshot exists at seq + 1 -> replay succeeds.
    conv_with_snap = await store.create(umo="owner", platform_id="p")
    writer_snap = ConversationEventWriter(
        store, await store.read(conv_with_snap.conversation_id)
    )
    original_append = store.append
    rebase_payload = {
        "reason": "legacy_replace",
        "origin": "unknown",
        "messages": [{"id": "m1", "message": {"role": "user", "content": "hi"}}],
    }

    async def lose_ack(*args, **kwargs):
        await original_append(*args, **kwargs)
        raise SQLAlchemyError("ACK lost")

    with monkeypatch.context() as patch:
        patch.setattr(store, "append", lose_ack)
        with pytest.raises(ConversationPersistenceError):
            await writer_snap.append("context.rebased", rebase_payload, event_id="r1")

    await original_append(
        conv_with_snap.conversation_id,
        [
            {
                "type": "context.rebased",
                "payload": {
                    "reason": "snapshot",
                    "origin": "system",
                    "source_event_id": "r1",
                    "messages": rebase_payload["messages"],
                },
            }
        ],
    )
    assert (
        await store.get_context_availability(conv_with_snap.conversation_id, ["r1"])
    )["r1"] == "pruned"
    replayed = await writer_snap.append("context.rebased", rebase_payload, event_id="r1")
    assert replayed.event_id == "r1"
    assert writer_snap.get_messages() == [{"role": "user", "content": "hi"}]

    # Case 2: Rebase pruned with no snapshot -> raises ContextUnavailableError, not TypeError.
    conv_pruned = await store.create(umo="owner", platform_id="p")
    writer_pruned = ConversationEventWriter(
        store, await store.read(conv_pruned.conversation_id)
    )
    with monkeypatch.context() as patch:
        patch.setattr(store, "append", lose_ack)
        with pytest.raises(ConversationPersistenceError):
            await writer_pruned.append("context.rebased", rebase_payload, event_id="r2")

    await original_append(
        conv_pruned.conversation_id,
        [],
        history=[{"role": "user", "content": "newer"}],
        origin="unknown",
    )
    with pytest.raises(ContextUnavailableError):
        await writer_pruned.append("context.rebased", rebase_payload, event_id="r2")

