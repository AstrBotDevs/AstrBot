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
async def test_migration_and_append_reclaim_superseded_non_user_rebases(database):
    """Migration and append reclaim non-user rebases while protecting active turns and user snapshots."""
    from astrbot.core.db.migration.migra_conversation_events import (
        migrate_conversations,
    )
    from astrbot.core.db.po import ConversationEvent, ConversationV3

    store = database.conversation_store

    def rb(reason, origin, txt):
        return {
            "reason": reason,
            "origin": origin,
            "messages": [
                {"id": f"m-{txt}", "message": {"role": "user", "content": txt}}
            ],
        }

    async with database.get_db() as session:
        c1 = ConversationV3(conversation_id="up-1", umo="u1", platform_id="p")
        c2 = ConversationV3(conversation_id="up-2", umo="u2", platform_id="p")
        session.add_all([c1, c2])
        await session.flush()
        for owner, rows in (
            (
                c1,
                [
                    ("sys-old", "context.rebased", rb("migration", "system", "1")),
                    (
                        "unk-pin",
                        "context.rebased",
                        rb("legacy_replace", "unknown", "2"),
                    ),
                    ("t-act", "turn.started", {"base_leaf_event_id": "unk-pin"}),
                    ("unk-old", "context.rebased", rb("compaction", "system", "3")),
                    ("usr-snap", "context.rebased", rb("snapshot", "user", "4")),
                    (
                        "unk-cur",
                        "context.rebased",
                        rb("legacy_replace", "unknown", "5"),
                    ),
                ],
            ),
            (
                c2,
                [
                    ("c2-old", "context.rebased", rb("legacy_replace", "unknown", "a")),
                    ("c2-cur", "context.rebased", rb("compaction", "system", "b")),
                ],
            ),
        ):
            session.add_all(
                ConversationEvent(
                    conversation_ref=owner.id, seq=i, event_id=eid, type=kind, payload=p
                )
                for i, (eid, kind, p) in enumerate(rows, 1)
            )
        await session.commit()

    await migrate_conversations(store)
    assert await store.get_context_availability(
        "up-1", ["sys-old", "unk-pin", "unk-old", "usr-snap", "unk-cur"]
    ) == {
        "sys-old": "pruned",
        "unk-pin": "available",
        "unk-old": "pruned",
        "usr-snap": "available",
        "unk-cur": "available",
    }
    assert await store.get_context_availability("up-2", ["c2-old", "c2-cur"]) == {
        "c2-old": "pruned",
        "c2-cur": "available",
    }
    await store.append(
        "up-1",
        [
            {
                "type": "turn.finished",
                "payload": {"turn_id": "t-act", "status": "completed"},
            }
        ],
    )
    assert (await store.get_context_availability("up-1", ["unk-pin"]))[
        "unk-pin"
    ] == "pruned"


@pytest.mark.asyncio
async def test_rewind_and_branch_prune_old_rebases_while_keeping_relinked_snapshots(
    database,
):
    """Rewind/branch prune superseded non-user rebases and keep both relinked user snapshots forkable."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter

    store = database.conversation_store
    conv = await store.create(
        umo="webchat:FriendMessage:webchat!alice!s1",
        platform_id="webchat",
        content=[{"role": "user", "content": "seed"}],
    )
    seeded = (await store.events(conv.conversation_id, event_type="context.rebased"))[0]
    bots, users, hist = [], [], [{"role": "user", "content": "seed"}]
    for i in (1, 2):
        w = ConversationEventWriter(store, await store.read(conv.conversation_id))
        await w.start_turn({"kind": "im_wake"}, event_id=f"t{i}")
        users.append(
            await database.insert_platform_message_history(
                "webchat", "s1", {"type": "user", "message": []}, turn_id=f"t{i}"
            )
        )
        hist = [*hist, {"role": "assistant", "content": f"a{i}"}]
        await w.save_history(hist)
        bots.append(
            await database.insert_platform_message_history(
                "webchat", "s1", {"type": "bot", "message": []}, turn_id=f"t{i}"
            )
        )
        await w.finish_turn("completed")

    snap = await store.read(conv.conversation_id)
    await store.rewind_webchat(
        conv.conversation_id,
        users[1].id,
        expected_head=snap.revision.head_seq,
        expected_leaf=snap.revision.leaf_event_id,
    )
    b1 = (
        await database.get_platform_message_history_by_id(bots[0].id)
    ).context_event_id
    b2 = (
        await database.get_platform_message_history_by_id(bots[1].id)
    ).context_event_id
    assert await store.get_context_availability(
        conv.conversation_id, [seeded.event_id, b1, b2]
    ) == {seeded.event_id: "pruned", b1: "available", b2: "available"}
    await store.append(
        conv.conversation_id,
        [],
        history=[{"role": "user", "content": "new"}],
        origin="unknown",
    )
    for src, last in ((b1, "a1"), (b2, "a2")):
        fork = await store.create(
            umo="webchat:FriendMessage:webchat!alice!side",
            platform_id="webchat",
            source_event_id=src,
        )
        assert (await store.read(fork.conversation_id)).messages[-1]["content"] == last

    # select_branch() to a historical target prunes the preceding non-user rebase immediately.
    m1 = (
        await store.append(
            conv.conversation_id,
            [
                {
                    "type": "message.appended",
                    "payload": {"message": {"role": "assistant", "content": "r1"}},
                }
            ],
        )
    ).events[0]
    await store.append(
        conv.conversation_id,
        [
            {
                "type": "message.appended",
                "payload": {"message": {"role": "user", "content": "u2"}},
            }
        ],
    )
    prev_rebase = [
        e
        for e in await store.events(conv.conversation_id, event_type="context.rebased")
        if e.payload and e.payload.get("origin") == "unknown"
    ][-1]
    bsnap = await store.read(conv.conversation_id)
    await store.select_branch(
        conv.conversation_id,
        m1.event_id,
        expected_head=bsnap.revision.head_seq,
        expected_leaf=bsnap.revision.leaf_event_id,
    )
    assert (
        await store.get_context_availability(
            conv.conversation_id, [prev_rebase.event_id]
        )
    )[prev_rebase.event_id] == "pruned"
    assert (await store.read(conv.conversation_id)).messages[-1]["content"] == "r1"


@pytest.mark.asyncio
async def test_retrying_pruned_rebase_with_snapshot_does_not_crash(
    database, monkeypatch
):
    """Idempotent replay of a pruned rebase resolved via legacy snapshot must not dereference None."""
    from sqlalchemy.exc import SQLAlchemyError

    from astrbot.core.agent.conversation_events import (
        ConversationEventWriter,
        ConversationPersistenceError,
    )

    store = database.conversation_store
    conv = await store.create(umo="owner", platform_id="p")
    writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
    orig = store.append
    payload = {
        "reason": "legacy_replace",
        "origin": "unknown",
        "messages": [{"id": "m1", "message": {"role": "user", "content": "hi"}}],
    }

    async def lose_ack(*a, **kw):
        await orig(*a, **kw)
        raise SQLAlchemyError("ACK lost")

    with monkeypatch.context() as p:
        p.setattr(store, "append", lose_ack)
        with pytest.raises(ConversationPersistenceError):
            await writer.append("context.rebased", payload, event_id="r1")
    await orig(
        conv.conversation_id,
        [
            {
                "type": "context.rebased",
                "payload": {
                    "reason": "snapshot",
                    "origin": "system",
                    "source_event_id": "r1",
                    "messages": payload["messages"],
                },
            }
        ],
    )
    assert (
        await writer.append("context.rebased", payload, event_id="r1")
    ).event_id == "r1"
    assert writer.get_messages() == [{"role": "user", "content": "hi"}]
