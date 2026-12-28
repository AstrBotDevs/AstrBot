"""Persist the conversation event journal and project its effective history."""

import json
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import SQLColumnExpression, insert, literal
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import col, delete, func, select, text, update

from astrbot.core.agent.prompt import PromptSection
from astrbot.core.agent.prompt_history import PROMPT_TYPES, PromptHistory
from astrbot.core.db.conversation_context import (
    CONTEXT_TYPES,
    ContextUnavailableError,
    ConversationAppendResult,
    ConversationConflictError,
    ConversationSnapshot,
    EventBatch,
    EventDraft,
    persistent_entries,
    persistent_messages,
    reconcile_history,
    same_conversation_owner,
)
from astrbot.core.db.models import (
    ConversationEvent,
    ConversationRead,
    ConversationRevision,
    ConversationV3,
    PlatformMessageHistory,
    Preference,
)
from astrbot.core.db.webchat_projection import project_webchat_event_links
from astrbot.core.sentinels import NOT_GIVEN, NotGiven
from astrbot.core.utils.event_id import new_event_id

EVENT_INSERT_BATCH_ROWS = 100
EVENT_INSERT_BATCH_BYTES = 4 * 1024 * 1024


def main_conversation_filter(model: type[ConversationV3] = ConversationV3):
    """Exclude independent plugin agents and native subagents.

    Args:
        model: Conversation table or its alias in the outer query.

    Returns:
        A correlated SQL predicate for main conversation queries.
    """
    return col(model.plugin_id).is_(None) & ~(
        select(1)
        .where(
            Preference.scope == "subagent_session",
            Preference.scope_id == model.umo,
            col(Preference.value)["runtime"].as_string() == "astrbot",
            col(Preference.value)["conversation_id"].as_string()
            == model.conversation_id,
        )
        .correlate(model)
        .exists()
    )


def conversation_revision_columns(
    owner: SQLColumnExpression[int | None] = col(ConversationV3.id),
):
    """Build indexed revision expressions for a metadata or batch query.

    Args:
        owner: SQL expression identifying the owning conversation row.

    Returns:
        Labeled scalar expressions for the event head and latest context identity.
    """
    head = (
        select(ConversationEvent.seq)
        .where(ConversationEvent.conversation_ref == owner)
        .order_by(col(ConversationEvent.seq).desc())
        .limit(1)
        .correlate_except(ConversationEvent)
        .scalar_subquery()
    )
    leaf = (
        select(ConversationEvent.event_id)
        .where(
            ConversationEvent.conversation_ref == owner,
            text("type IN ('message.appended', 'context.rebased')"),
        )
        .order_by(col(ConversationEvent.seq).desc())
        .limit(1)
        .correlate_except(ConversationEvent)
        .scalar_subquery()
    )
    return func.coalesce(head, 0).label("head_seq"), leaf.label("leaf_event_id")


@dataclass(slots=True)
class ConversationEventRepository:
    """Persist the event journal and its projections in the same transaction."""

    _session: AsyncSession

    async def create(
        self,
        *,
        umo: str | None = None,
        platform_id: str | None = None,
        plugin_id: str | None = None,
        content: list[dict] | None = None,
        title: str | None = None,
        persona_id: str | None = None,
        cid: str | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
        source_event_id: str | None = None,
    ) -> ConversationV3:
        """Create a conversation with an independent optional context snapshot.

        Args:
            umo: Owner session identity for a chat.
            platform_id: Platform instance for a chat.
            plugin_id: Host-resolved owner of an independent plugin Agent.
            content: Optional initial legacy messages.
            title: Optional title.
            persona_id: Optional persona.
            cid: Optional public identity.
            created_at: Optional migration timestamp.
            updated_at: Optional migration timestamp.
            source_event_id: Authorized historical position to copy.

        Returns:
            The new metadata with its generated ID.

        Raises:
            ValueError: Missing or conflicting ownership, or an inaccessible fork.
        """
        if plugin_id is None:
            if umo is None or platform_id is None:
                raise ValueError("A chat requires a UMO and platform")
        elif (
            not plugin_id
            or umo is not None
            or platform_id is not None
            or source_event_id
        ):
            raise ValueError("A plugin Agent cannot inherit a chat origin or history")
        inherited = None
        if source_event_id:
            source = (
                await self._session.execute(
                    select(ConversationEvent).where(
                        ConversationEvent.event_id == source_event_id
                    )
                )
            ).scalar_one_or_none()
            owner = (
                await self._session.scalar(
                    select(ConversationV3).where(
                        ConversationV3.id == source.conversation_ref,
                        main_conversation_filter(),
                    )
                )
                if source
                else None
            )
            if (
                source is None
                or owner is None
                or not same_conversation_owner(owner.umo, umo)
                or source.type not in CONTEXT_TYPES
            ):
                raise ValueError("The source must be an accessible context event")
            if content is not None:
                raise ValueError("Specify initial content or a source event, not both")
            inherited = await self.project(owner, source_event_id)
        conv = ConversationV3(
            conversation_id=cid or str(uuid.uuid4()),
            umo=umo,
            platform_id=platform_id,
            plugin_id=plugin_id,
            title=title,
            persona_id=persona_id,
            created_at=created_at or datetime.now(UTC),
            updated_at=updated_at or created_at or datetime.now(UTC),
        )
        self._session.add(conv)
        await self._session.flush()
        if conv.id is None:
            raise RuntimeError("Missing conversation ID after flush")
        payload = (
            {"plugin_id": plugin_id}
            if plugin_id is not None
            else {
                "umo": umo,
                "platform_id": platform_id,
                "title": title,
                "persona_id": persona_id,
            }
        )
        if source_event_id:
            payload["forked_from_event_id"] = source_event_id
        self._session.add(
            ConversationEvent(
                conversation_ref=conv.id,
                seq=1,
                type="conversation.created",
                payload=payload,
            )
        )
        if content is not None or inherited is not None:
            # Validate roles, but store the original body only once.
            persistent_messages(content or [], detach=False)
            baseline = ConversationEvent(
                conversation_ref=conv.id,
                seq=2,
                type="context.rebased",
                payload={
                    "reason": "snapshot" if inherited is not None else "migration",
                    "origin": "user" if inherited is not None else "system",
                    **(
                        {
                            **inherited.branch_payload(),
                            "source_event_id": source_event_id,
                        }
                        if inherited is not None
                        else {
                            "messages": [
                                {"id": new_event_id(), "message": m}
                                for m in deepcopy(content or [])
                            ]
                        }
                    ),
                },
            )
            self._session.add(baseline)
        conv.updated_at = updated_at or created_at or conv.updated_at
        flag_modified(conv, "updated_at")
        return conv

    async def project(
        self,
        conv: ConversationV3,
        leaf: str | None | NotGiven = NOT_GIVEN,
        *,
        revision: ConversationRevision | None = None,
    ) -> ConversationSnapshot:
        """Restore an exact position from its baseline and indexed linear tail.

        Args:
            conv: Owning conversation metadata.
            leaf: Optional historical position; None denotes the empty root.
            revision: Optional revision from the same database read transaction.

        Returns:
            Detached messages, revision, and replay event count.

        Raises:
            ContextUnavailableError: The required baseline was reclaimed.
            ValueError: A context position or baseline is missing or invalid.
        """
        conv = ConversationV3(**conv.model_dump())
        if revision is not None and (
            leaf is None
            or (
                leaf is NOT_GIVEN
                and revision.leaf_event_id is None
                and revision.head_seq <= 1
            )
        ):
            return ConversationSnapshot(
                conv, ConversationRevision(revision.head_seq, None)
            )
        head, current_leaf = conversation_revision_columns()
        if revision is not None:
            head, current_leaf = (
                literal(revision.head_seq),
                literal(revision.leaf_event_id),
            )
        target_leaf = current_leaf if leaf is NOT_GIVEN else literal(leaf)
        baseline_event = aliased(ConversationEvent)
        baseline_lookup = aliased(ConversationEvent)
        baseline_seq_query = (
            select(baseline_lookup.seq)
            .where(
                baseline_lookup.conversation_ref == ConversationEvent.conversation_ref,
                baseline_lookup.type == "context.rebased",
                baseline_lookup.seq <= ConversationEvent.seq,
            )
            .order_by(col(baseline_lookup.seq).desc())
            .limit(1)
            .correlate(ConversationEvent)
            .scalar_subquery()
        )
        position = (
            await self._session.execute(
                sa_select(
                    head.label("head_seq"),
                    col(ConversationEvent.event_id),
                    col(ConversationEvent.conversation_ref),
                    col(ConversationEvent.type),
                    col(ConversationEvent.seq),
                    baseline_event,
                )
                .select_from(ConversationV3)
                .outerjoin(
                    ConversationEvent, col(ConversationEvent.event_id) == target_leaf
                )
                .outerjoin(
                    baseline_event,
                    (
                        col(baseline_event.conversation_ref)
                        == col(ConversationEvent.conversation_ref)
                    )
                    & (col(baseline_event.seq) == baseline_seq_query),
                )
                .where(col(ConversationV3.id) == conv.id)
            )
        ).one_or_none()
        if position is None:
            raise ValueError("Conversation not found")
        snapshot = ConversationSnapshot(
            conv, ConversationRevision(position.head_seq, position.event_id)
        )
        if leaf is None:
            return snapshot
        if position.event_id is None and leaf is NOT_GIVEN:
            if position.head_seq <= 1:
                return snapshot
        elif position.conversation_ref != conv.id or position.type not in CONTEXT_TYPES:
            raise ValueError("Missing or inaccessible context leaf")
        target, baseline = position, position[-1]
        snapshot.context_seq = target.seq or 0
        baseline_seq = 0
        if baseline is not None:
            if baseline.payload is None:
                raise ContextUnavailableError("Historical context has been cleared")
            if baseline.version != 1:
                raise ValueError("Unsupported context event version")
            snapshot.entries = persistent_entries(baseline.payload["messages"])
            if "prompt_sections" in baseline.payload:
                snapshot.prompt = snapshot.prompt.apply(
                    "system_prompt.snapshot",
                    {"sections": baseline.payload["prompt_sections"]},
                )
            baseline_seq = baseline.seq
            snapshot.replay_count = 1
        # Prompt events follow input admission, before the model replies. An
        # explicit fork stops at the requested leaf, never at the current head.
        through = position.head_seq if leaf is NOT_GIVEN else target.seq
        latest_prompt = (
            select(func.max(ConversationEvent.seq))
            .where(
                ConversationEvent.conversation_ref == conv.id,
                ConversationEvent.type == "system_prompt.snapshot",
                ConversationEvent.seq <= through,
            )
            .correlate(None)
            .scalar_subquery()
        )
        query = (
            select(ConversationEvent)
            .where(
                ConversationEvent.conversation_ref == conv.id,
                ConversationEvent.seq > baseline_seq,
                ConversationEvent.seq <= through,
                (col(ConversationEvent.type) == "message.appended")
                | (
                    col(ConversationEvent.type).in_(PROMPT_TYPES)
                    & (ConversationEvent.seq >= func.coalesce(latest_prompt, 0))
                ),
            )
            .order_by(col(ConversationEvent.seq))
        )
        stream = await self._session.stream_scalars(query)
        async for event in stream:
            if event.type in PROMPT_TYPES:
                if event.version != 1 or event.payload is None:
                    raise ValueError("Invalid system prompt event")
                snapshot.prompt = snapshot.prompt.apply(event.type, event.payload)
                continue
            if (
                event.type != "message.appended"
                or event.version != 1
                or event.payload is None
            ):
                raise ValueError("Invalid linear context segment")
            effective = persistent_messages([event.payload["message"]])
            # Older journals contain a separate raw copy marked as excluded.
            # Keep ignoring it so upgrading cannot replay both stored copies.
            if event.payload.get("include_in_context", True) and effective:
                snapshot.entries.append({"id": event.event_id, "message": effective[0]})
            snapshot.replay_count += 1
        return snapshot

    async def turn_bases(self, cid: str, turn_ids: list[str]) -> dict[str, str | None]:
        """Resolve the context just before each turn in a display page.

        Args:
            cid: Authorized conversation.
            turn_ids: Turn start event identities from the display records.

        Returns:
            Base event IDs keyed by turn, including the empty root. A missing
            key means the turn has no recoverable link.
        """
        turns: dict[str, str | None] = {}
        for start in range(0, len(turn_ids), 400):
            query = (
                select(ConversationEvent.event_id, ConversationEvent.payload)
                .join(
                    ConversationV3,
                    col(ConversationEvent.conversation_ref) == col(ConversationV3.id),
                )
                .where(
                    ConversationV3.conversation_id == cid,
                    col(ConversationV3.plugin_id).is_(None),
                    ConversationEvent.type == "turn.started",
                    col(ConversationEvent.event_id).in_(turn_ids[start : start + 400]),
                )
            )
            for event_id, payload in await self._session.execute(query):
                if isinstance(payload, dict) and "base_leaf_event_id" in payload:
                    turns[event_id] = payload["base_leaf_event_id"]
        return turns

    async def get_context_availability(
        self, cid: str, event_ids: list[str | None]
    ) -> dict[str | None, str]:
        """Inspect recovery metadata in bounded batches without loading bodies.

        Args:
            cid: Authorized owning conversation.
            event_ids: Historical positions, including the valid empty root.

        Returns:
            Each position mapped to available, pruned, missing, or forbidden.
        """
        result = {
            event_id: "available" if event_id is None else "missing"
            for event_id in event_ids
        }
        conv = await self.get_metadata(cid)
        if conv is None:
            return dict.fromkeys(event_ids, "missing")
        ids = list({value for value in event_ids if value is not None})
        baseline = aliased(ConversationEvent)
        lookup = aliased(ConversationEvent)
        baseline_seq = (
            select(lookup.seq)
            .where(
                lookup.conversation_ref == ConversationEvent.conversation_ref,
                lookup.type == "context.rebased",
                lookup.seq <= ConversationEvent.seq,
            )
            .order_by(col(lookup.seq).desc())
            .limit(1)
            .correlate(ConversationEvent)
            .scalar_subquery()
        )
        for offset in range(0, len(ids), 400):
            rows = (
                await self._session.execute(
                    sa_select(
                        col(ConversationEvent.event_id),
                        col(ConversationEvent.conversation_ref),
                        col(ConversationEvent.type),
                        col(ConversationEvent.version),
                        col(baseline.version).label("baseline_version"),
                        col(baseline.payload).is_(None).label("pruned"),
                    )
                    .outerjoin(
                        baseline,
                        (
                            col(baseline.conversation_ref)
                            == col(ConversationEvent.conversation_ref)
                        )
                        & (col(baseline.seq) == baseline_seq),
                    )
                    .where(
                        col(ConversationEvent.event_id).in_(ids[offset : offset + 400])
                    )
                )
            ).all()
            for row in rows:
                if row.conversation_ref != conv.id:
                    result[row.event_id] = "forbidden"
                elif row.type not in CONTEXT_TYPES or row.version != 1:
                    result[row.event_id] = "missing"
                elif row.baseline_version is None:
                    result[row.event_id] = "available"
                elif row.baseline_version != 1:
                    result[row.event_id] = "missing"
                else:
                    result[row.event_id] = "pruned" if row.pruned else "available"
        return result

    async def restore_context(
        self, conversation: ConversationV3, leaf: str
    ) -> ConversationSnapshot:
        """Restore a confirmed historical position using an owned read session.

        Args:
            conversation: Previously loaded metadata identifying the owner.
            leaf: Exact acknowledged event identity, not the current selected tip.

        Returns:
            Detached context at the requested position.

        Raises:
            ContextUnavailableError: The historical baseline was reclaimed.
            ValueError: The requested leaf does not belong to this conversation.
        """
        return await self.project(conversation, leaf)

    async def get_metadata(
        self, cid: str, *, main_only: bool = False, plugin_id: str | None = None
    ) -> ConversationV3 | None:
        """Read identity and ownership without loading message bodies.

        Args:
            cid: Public conversation identity.
            main_only: Exclude private worker conversations even before startup
                has restored the in-memory delegation registry.
            plugin_id: Required owner for plugin history. Omit for chat history.

        Returns:
            Detached metadata, or None when the conversation is absent or excluded.
        """
        query = select(ConversationV3).where(
            ConversationV3.conversation_id == cid,
            col(ConversationV3.plugin_id) == plugin_id,
        )
        if main_only:
            query = query.where(main_conversation_filter())
        return await self._session.scalar(query)

    async def read_for_execution(
        self, cid: str
    ) -> tuple[ConversationRead, ConversationSnapshot] | None:
        """Load a request and its writer projection from the same database view.

        Args:
            cid: Public conversation identity.

        Returns:
            Plugin-compatible history and an independent writer snapshot sharing
            one committed revision, or None if the conversation is absent.
        """
        token_usage = col(ConversationEvent.payload)["token_usage"].as_integer()
        latest_usage = (
            select(token_usage)
            .where(
                ConversationEvent.conversation_ref == ConversationV3.id,
                token_usage.is_not(None),
            )
            .order_by(col(ConversationEvent.seq).desc())
            .limit(1)
            .correlate(ConversationV3)
        )
        loaded = (
            await self._session.execute(
                select(
                    ConversationV3,
                    *conversation_revision_columns(),
                    func.coalesce(
                        latest_usage.where(
                            ConversationEvent.type == "conversation.updated"
                        ).scalar_subquery(),
                        latest_usage.where(
                            ConversationEvent.type == "conversation.created"
                        ).scalar_subquery(),
                        0,
                    ),
                ).where(
                    col(ConversationV3.conversation_id) == cid,
                    col(ConversationV3.plugin_id).is_(None),
                )
            )
        ).one_or_none()
        if loaded is None:
            return None
        conv, head, leaf, usage = loaded
        revision = ConversationRevision(head, leaf)
        snapshot = await self.project(conv, revision=revision)
        record = ConversationRead(
            inner_conversation_id=conv.id,
            conversation_id=conv.conversation_id,
            platform_id=conv.platform_id,
            user_id=conv.umo,
            title=conv.title,
            persona_id=conv.persona_id,
            created_at=conv.created_at,
            updated_at=conv.updated_at,
            token_usage=usage,
            revision=revision,
            content=snapshot.messages,
        )
        return record, snapshot

    async def read(
        self, cid: str, *, include_history: bool = True, plugin_id: str | None = None
    ) -> ConversationSnapshot | None:
        """Read a conversation and its derived revision from one database view.

        Args:
            cid: Public conversation identity.
            include_history: Whether to load message bodies.
            plugin_id: Required owner for plugin history. Omit for chat history.

        Returns:
            Detached metadata and revision, with context when requested, or None.
        """
        row = (
            await self._session.execute(
                select(ConversationV3, *conversation_revision_columns()).where(
                    ConversationV3.conversation_id == cid,
                    col(ConversationV3.plugin_id) == plugin_id,
                )
            )
        ).one_or_none()
        if row is None:
            return None
        conv, head, leaf = row
        revision = ConversationRevision(head, leaf)
        if include_history:
            return await self.project(conv, revision=revision)
        return ConversationSnapshot(conv, revision)

    async def read_result(
        self, conv: ConversationV3, include_history: bool = True
    ) -> ConversationRead:
        """Read context and its revision into an explicit detached result.

        Args:
            conv: V3 metadata.
            include_history: Whether to project context.

        Returns:
            Legacy-compatible fields and the revision used to project them.
        """
        return (await self.read_results([conv], include_history))[0]

    async def read_results(
        self, conversations: Sequence[ConversationV3], include_history: bool = True
    ) -> list[ConversationRead]:
        """Read results in input order and fetch token usage for the batch.

        Args:
            conversations: Conversation metadata selected by the caller.
            include_history: Whether to project context for each conversation.

        Returns:
            Legacy-compatible fields and their observed revisions.

        Raises:
            ValueError: A plugin conversation cannot be projected as a chat.
        """
        if not conversations:
            return []

        # Use one bound parameter even when a page contains entire session groups.
        conversation_ids = func.json_each(
            json.dumps([conv.id for conv in conversations])
        ).table_valued("value")
        token_usage = col(ConversationEvent.payload)["token_usage"].as_integer()
        usage_query = (
            select(token_usage)
            .where(
                ConversationEvent.conversation_ref == conversation_ids.c.value,
                token_usage.is_not(None),
            )
            .order_by(col(ConversationEvent.seq).desc())
            .limit(1)
            .correlate(conversation_ids)
        )
        # Equality on type lets SQLite seek the metadata index without scanning
        # the context tail. The creation event precedes every update.
        updated_usage = usage_query.where(
            ConversationEvent.type == "conversation.updated"
        ).scalar_subquery()
        created_usage = usage_query.where(
            ConversationEvent.type == "conversation.created"
        ).scalar_subquery()
        usage_rows = await self._session.execute(
            select(
                conversation_ids.c.value,
                func.coalesce(updated_usage, created_usage, 0),
                *conversation_revision_columns(conversation_ids.c.value),
            )
        )
        usage_by_id = {
            owner: (usage, ConversationRevision(head, leaf))
            for owner, usage, head, leaf in usage_rows
        }
        results = []
        for conv in conversations:
            if conv.platform_id is None or conv.umo is None:
                raise ValueError("A plugin conversation has no chat origin")
            results.append(
                ConversationRead(
                    inner_conversation_id=conv.id,
                    conversation_id=conv.conversation_id,
                    platform_id=conv.platform_id,
                    user_id=conv.umo,
                    title=conv.title,
                    persona_id=conv.persona_id,
                    created_at=conv.created_at,
                    updated_at=conv.updated_at,
                    token_usage=usage_by_id[conv.id][0],
                    revision=usage_by_id[conv.id][1],
                    content=(
                        await self.project(conv, revision=usage_by_id[conv.id][1])
                    ).messages
                    if include_history
                    else None,
                )
            )
        return results

    async def _validate_turn_finish(
        self,
        conversation_ref: int,
        turn_id: str,
        batch_events: dict[str, ConversationEvent],
        batch_finishes: set[str],
    ) -> None:
        """Require a matching start and a single finish, including unflushed rows."""
        start = batch_events.get(turn_id)
        duplicate = turn_id in batch_finishes
        if start is None:
            start_event = aliased(ConversationEvent)
            already_finished = (
                select(ConversationEvent.event_id)
                .where(
                    ConversationEvent.conversation_ref == conversation_ref,
                    ConversationEvent.type == "turn.finished",
                    ConversationEvent.seq > start_event.seq,
                    func.json_extract(
                        ConversationEvent.payload,
                        literal("$.turn_id", literal_execute=True),
                    )
                    == turn_id,
                )
                .correlate(start_event)
                .exists()
            )
            persisted = (
                await self._session.execute(
                    select(
                        start_event.conversation_ref,
                        start_event.type,
                        already_finished.label("finished"),
                    ).where(start_event.event_id == turn_id)
                )
            ).one_or_none()
            if persisted is None:
                raise ValueError("Missing matching execution start")
            start_owner, start_type, finished = persisted
            duplicate = duplicate or finished
        else:
            start_owner, start_type = start.conversation_ref, start.type
        if start_owner != conversation_ref or start_type != "turn.started":
            raise ValueError("Missing matching execution start")
        if duplicate:
            raise ConversationConflictError("Execution already finished")
        batch_finishes.add(turn_id)

    async def _prune_plugin_context(self, conv: ConversationV3) -> None:
        """Reclaim superseded plugin bodies while retaining active execution baselines.

        Args:
            conv: Conversation with its updated baseline pointer.
        """
        await self._session.flush()
        # A baseline owns [seq, next rebase). Restrict reference checks to that
        # segment and use the partial indexes instead of scanning execution history.
        # Unary + removes VARCHAR affinity so JSON expression indexes can match
        # the reference value, rather than only their conversation prefix.
        obsolete_sequences = text("""
            SELECT old.seq FROM conversation_events AS old INDEXED BY ix_context_plugin_live
            WHERE old.conversation_ref=:owner AND old.type='context.rebased'
              AND json_extract(old.payload,'$.origin')='plugin' AND old.payload IS NOT NULL
              AND old.seq < (SELECT seq FROM conversation_events
                  WHERE conversation_ref=:owner AND type='context.rebased'
                  ORDER BY seq DESC LIMIT 1)
              AND NOT EXISTS (
                  SELECT 1 FROM conversation_events AS context
                  JOIN conversation_events AS started INDEXED BY ix_context_turn_started
                    ON started.conversation_ref=:owner AND started.type='turn.started'
                   AND json_extract(started.payload,'$.base_leaf_event_id')=+context.event_id
                  WHERE context.conversation_ref=:owner AND context.seq >= old.seq
                    AND context.seq < (SELECT seq FROM conversation_events
                        WHERE conversation_ref=:owner AND type='context.rebased'
                          AND seq > old.seq ORDER BY seq LIMIT 1)
                    AND NOT EXISTS (
                        SELECT 1 FROM conversation_events AS finished
                        WHERE finished.conversation_ref=:owner AND finished.type='turn.finished'
                          AND json_extract(finished.payload,'$.turn_id')=+started.event_id))
              AND NOT EXISTS (
                  SELECT 1 FROM conversation_events AS context
                  JOIN conversation_events AS started INDEXED BY ix_context_request_started
                    ON started.conversation_ref=:owner AND started.type='request.started'
                   AND json_extract(started.payload,'$.context_leaf_event_id')=+context.event_id
                  WHERE context.conversation_ref=:owner AND context.seq >= old.seq
                    AND context.seq < (SELECT seq FROM conversation_events
                        WHERE conversation_ref=:owner AND type='context.rebased'
                          AND seq > old.seq ORDER BY seq LIMIT 1)
                    AND NOT EXISTS (
                        SELECT 1 FROM conversation_events AS finished
                        WHERE finished.conversation_ref=:owner AND finished.type='request.finished'
                          AND json_extract(finished.payload,'$.request_id')=+started.event_id))
            """).bindparams(owner=conv.id)
        # Synchronize only the pruned rows. A later projection in this transaction
        # must not restore a payload still cached on a previously loaded event.
        await self._session.execute(
            update(ConversationEvent)
            .where(
                col(ConversationEvent.conversation_ref) == conv.id,
                col(ConversationEvent.seq).in_(obsolete_sequences),
            )
            .values(payload=None)
            .execution_options(synchronize_session="fetch")
        )

    async def append(
        self,
        cid: str,
        batch: EventBatch,
        *,
        plugin_id: str | None = None,
        expected_head: int | NotGiven = NOT_GIVEN,
        expected_leaf: str | None | NotGiven = NOT_GIVEN,
        history: list[dict] | None = None,
        system_sections: tuple[PromptSection, ...] | None = None,
        reason: str = "legacy_replace",
        origin: str = "unknown",
        link_display: bool = True,
    ) -> ConversationAppendResult:
        """Atomically validate and append a batch, optionally committing legacy history.

        Args:
            cid: Public conversation identity.
            batch: JSON-normalized events and their serialized sizes.
            plugin_id: Required owner for plugin history. Omit for chat history.
            expected_head: Optional optimistic concurrency revision.
            expected_leaf: Optional expected linear context position.
            history: Optional complete legacy working history to reconcile.
            system_sections: Named instructions committed with a complete history.
            reason: Reason for a non-append history change.
            origin: Host-attributed source of a legacy context replacement.
            link_display: Maintain display links in the transaction. Hosts without
                display rows can opt out; existing callers retain projection.

        Returns:
            Acknowledged events and whether the complete batch was already stored.

        Raises:
            ConversationConflictError: A stale revision or conflicting ID was supplied.
            ValueError: A payload, reference, or event type is invalid.
        """
        event_ids = batch.event_ids
        # Bind one JSON array so large batches stay within SQLite's parameter limit.
        ids = func.json_each(json.dumps(list(event_ids))).table_valued("value")
        metadata_columns = (
            *conversation_revision_columns(),
            text("""EXISTS (
                SELECT 1 FROM conversation_events INDEXED BY ix_context_plugin_live
                WHERE conversation_ref=conversations_v3.id
                  AND type='context.rebased'
                  AND json_extract(payload,'$.origin')='plugin'
                  AND payload IS NOT NULL
            ) AS has_plugin_baseline"""),
        )
        if len(event_ids) == 1:
            metadata_rows = (
                await self._session.execute(
                    sa_select(
                        ConversationV3,
                        ConversationEvent,
                        *metadata_columns,
                    )
                    .outerjoin(
                        ConversationEvent,
                        col(ConversationEvent.event_id).in_(select(ids.c.value)),
                    )
                    .where(col(ConversationV3.conversation_id) == cid)
                )
            ).all()
            if not metadata_rows:
                raise ValueError("Conversation not found")
            conv, _, head_seq, leaf_event_id, has_plugin_baseline = metadata_rows[0]
            existing_by_id = {
                event.event_id: event
                for _, event, *_ in metadata_rows
                if event is not None
            }
        else:
            metadata = (
                await self._session.execute(
                    select(ConversationV3, *metadata_columns).where(
                        ConversationV3.conversation_id == cid
                    )
                )
            ).one_or_none()
            if metadata is None:
                raise ValueError("Conversation not found")
            conv, head_seq, leaf_event_id, has_plugin_baseline = metadata
            existing_by_id = {}
            if event_ids:
                stored_events = await self._session.scalars(
                    select(ConversationEvent).where(
                        col(ConversationEvent.event_id).in_(select(ids.c.value))
                    )
                )
                existing_by_id = {event.event_id: event for event in stored_events}

        if conv.plugin_id != plugin_id:
            raise ValueError("Conversation not found")
        if conv.id is None:
            raise RuntimeError("Persisted conversation has no ID")
        existing = batch.match_existing(conv.id, existing_by_id)
        if existing:
            if history is not None:
                raise ConversationConflictError(
                    "Cannot partially replay a committed batch"
                )
            context_events = [
                event for event in existing if event.type in CONTEXT_TYPES
            ]
            if context_events:
                # Older batches could append an automatic snapshot after their drafts.
                baseline = await self._session.get(
                    ConversationEvent,
                    (conv.id, max(event.seq for event in existing) + 1),
                )
                if (
                    baseline
                    and baseline.type == "context.rebased"
                    and (baseline.payload or {}).get("reason") == "snapshot"
                    and (baseline.payload or {}).get("source_event_id")
                    == context_events[-1].event_id
                ):
                    existing.append(baseline)
            # Return independent values just like a fresh append. Mutating an
            # acknowledgement must never dirty a journal row in the caller's session.
            return ConversationAppendResult(
                [ConversationEvent(**event.model_dump()) for event in existing],
                replayed=True,
            )
        if (expected_head is not NOT_GIVEN and head_seq != expected_head) or (
            expected_leaf is not NOT_GIVEN and leaf_event_id != expected_leaf
        ):
            raise ConversationConflictError(
                "Conversation changed; reload before committing"
            )
        drafts = list(batch.drafts)
        if history is not None:
            snapshot = await self.project(
                conv,
                revision=ConversationRevision(head_seq, leaf_event_id),
            )
            _, history_drafts = reconcile_history(
                snapshot.entries, history, reason=reason, origin=origin
            )
            if system_sections is not None:
                # A delegated turn commits once. Snapshot its instructions after
                # any rebase, which supersedes the previous prompt.
                prompt = snapshot.prompt
                if history_drafts and history_drafts[0]["type"] == "context.rebased":
                    drafts.append(EventDraft.from_mapping(history_drafts.pop(0)))
                    prompt = PromptHistory()
                if change := prompt.change(system_sections, offset=0):
                    kind, payload = change
                    drafts.append(
                        EventDraft.from_mapping({"type": kind, "payload": payload})
                    )
            drafts.extend(EventDraft.from_mapping(draft) for draft in history_drafts)
        committed = []
        # Validate against earlier batch events without flushing each row.
        metadata_changes: dict[str, str | None] = {}
        rows: list[dict] = []
        batch_bytes = 0
        batch_events: dict[str, ConversationEvent] = {}
        batch_finishes: set[str] = set()
        for draft in drafts:
            draft.validate_for_insert()
            kind, payload = draft.kind, draft.payload
            if rows and (
                len(rows) >= EVENT_INSERT_BATCH_ROWS
                or batch_bytes + draft.size > EVENT_INSERT_BATCH_BYTES
            ):
                await self._session.execute(insert(ConversationEvent).values(rows))
                rows.clear()
                batch_bytes = 0
            if kind == "turn.finished":
                await self._validate_turn_finish(
                    conv.id, payload["turn_id"], batch_events, batch_finishes
                )
            if kind == "conversation.updated":
                metadata_changes.update(payload.get("changes", {}))
            head_seq += 1
            event = ConversationEvent(
                conversation_ref=conv.id,
                seq=head_seq,
                event_id=draft.event_id or new_event_id(),
                type=kind,
                payload=payload,
            )
            # Payloads are already detached above. Serializing them again via
            # Pydantic would traverse an entire rebase before the JSON bind.
            rows.append({**event.model_dump(exclude={"payload"}), "payload": payload})
            batch_bytes += draft.size
            batch_events[event.event_id] = event
            committed.append(event)
            if kind == "context.rebased" and payload.get("origin") == "plugin":
                has_plugin_baseline = True
        if rows:
            await self._session.execute(insert(ConversationEvent).values(rows))
        # Execution progress only appends events. Refresh the conversation
        # once at turn settlement, or when its metadata is explicitly edited.
        if metadata_changes or any(
            event.type == "turn.finished" for event in committed
        ):
            if "title" in metadata_changes:
                conv.title = metadata_changes["title"]
            if "persona_id" in metadata_changes:
                conv.persona_id = metadata_changes["persona_id"]
            conv.updated_at = datetime.now(UTC)
        # Display links are a derived projection, committed with the events.
        if link_display:
            await project_webchat_event_links(self._session, committed)
        if has_plugin_baseline and any(
            event.type in {"context.rebased", "turn.finished"} for event in committed
        ):
            await self._prune_plugin_context(conv)
        return ConversationAppendResult(committed)

    async def events(
        self,
        cid: str,
        *,
        plugin_id: str | None = None,
        after_seq: int = 0,
        before_seq: int | None = None,
        event_type: str | None = None,
        limit: int = 100,
        max_bytes: int = 4 * 1024 * 1024,
        descending: bool = False,
    ) -> list[ConversationEvent]:
        """Read an indexed event page without loading the conversation projection.

        Args:
            cid: Public conversation identity.
            plugin_id: Required owner for plugin history. Omit for chat history.
            after_seq: Exclusive lower cursor.
            before_seq: Optional exclusive upper cursor.
            event_type: Optional exact event type.
            limit: Maximum events, from 1 to 1000.
            max_bytes: Soft byte budget; one oversized event is returned alone.
            descending: Whether to read newest first.

        Returns:
            Detached events; continue using the last returned seq.
        """
        if not 1 <= limit <= 1000 or max_bytes <= 0:
            raise ValueError("Invalid event page budget")
        result, size = [], 0
        rows = self.iter_events(
            cid,
            plugin_id=plugin_id,
            after_seq=after_seq,
            before_seq=before_seq,
            event_type=event_type,
            descending=descending,
            limit=limit,
        )
        async with aclosing(rows):
            async for event in rows:
                weight = len(json.dumps(event.payload, ensure_ascii=False).encode())
                if result and size + weight > max_bytes:
                    break
                result.append(ConversationEvent(**deepcopy(event.model_dump())))
                size += weight
        return result

    async def iter_events(
        self,
        cid: str,
        *,
        plugin_id: str | None = None,
        main_umo: str | None = None,
        after_seq: int = 0,
        before_seq: int | None = None,
        event_type: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> AsyncGenerator[ConversationEvent, None]:
        """Stream an indexed range so callers can count only visible events.

        Args:
            cid: Public conversation ID.
            plugin_id: Owner of an independent plugin agent, if applicable.
            main_umo: Restrict the read to this session's main conversations.
            after_seq: Exclusive lower bound.
            before_seq: Exclusive upper bound.
            event_type: Exact stored event type, or all types.
            descending: Read backwards from the upper bound.
            limit: Optional maximum number of raw rows.

        Yields:
            Raw rows for internal use. Close the iterator on early exit.
        """
        query = (
            select(ConversationEvent)
            .join(
                ConversationV3,
                col(ConversationV3.id) == ConversationEvent.conversation_ref,
            )
            .where(
                ConversationV3.conversation_id == cid,
                col(ConversationV3.plugin_id) == plugin_id,
                ConversationEvent.seq > after_seq,
            )
        )
        if main_umo is not None:
            query = query.where(
                ConversationV3.umo == main_umo, main_conversation_filter()
            )
        if before_seq is not None:
            query = query.where(ConversationEvent.seq < before_seq)
        if event_type is not None:
            query = query.where(ConversationEvent.type == event_type)
        query = query.order_by(
            col(ConversationEvent.seq).desc()
            if descending
            else col(ConversationEvent.seq).asc()
        ).limit(limit)
        stream = await self._session.stream_scalars(
            query.execution_options(yield_per=1)
        )
        try:
            async for event in stream:
                yield event
        finally:
            await stream.close()

    async def read_request_context(self, cid: str, request_id: str) -> dict | None:
        """Restore the provider-facing context captured for a request attempt.

        Args:
            cid: Owning conversation identity.
            request_id: Event ID of the request start.

        Returns:
            Recorded contexts, extra user parts, and completeness, or None for
            an unknown request or a legacy record without a capture.

        Raises:
            ContextUnavailableError: The required historical context was reclaimed.
            ValueError: The stored input references an invalid message range.
        """
        row = (
            await self._session.execute(
                select(ConversationEvent, ConversationV3)
                .join(
                    ConversationV3,
                    col(ConversationV3.id) == ConversationEvent.conversation_ref,
                )
                .where(
                    ConversationV3.conversation_id == cid,
                    col(ConversationV3.plugin_id).is_(None),
                    ConversationEvent.event_id == request_id,
                    ConversationEvent.type == "request.started",
                )
            )
        ).one_or_none()
        if row is None:
            return None
        event, conversation = row
        captured = (event.payload or {}).get("input_context")
        if captured is None:
            return None
        baseline = []
        if any("base_range" in segment for segment in captured["segments"]):
            snapshot = await self.project(
                conversation, event.payload["context_leaf_event_id"]
            )
            baseline = snapshot.messages
        contexts = []
        for segment in captured["segments"]:
            if "base_range" in segment:
                start, end = segment["base_range"]
                if not 0 <= start < end <= len(baseline):
                    raise ValueError("Invalid request context range")
                contexts.extend(baseline[start:end])
            else:
                contexts.append(segment["message"])
        return {
            "contexts": contexts,
            "extra_user_content_parts": captured["extra_user_content_parts"],
            "complete": captured["complete"],
        }

    async def select_branch(
        self,
        cid: str,
        leaf: str | None,
        *,
        expected_head: int,
        expected_leaf: str | None,
    ) -> None:
        """Continue at a historical position using independent user snapshots.

        Args:
            cid: Target conversation.
            leaf: Accessible context node or None.
            expected_head: Revision read by the caller.
            expected_leaf: Previously selected tip.
        """
        conv, head_seq, leaf_event_id = (
            await self._session.execute(
                select(ConversationV3, *conversation_revision_columns()).where(
                    ConversationV3.conversation_id == cid,
                    col(ConversationV3.plugin_id).is_(None),
                )
            )
        ).one()
        if head_seq != expected_head or leaf_event_id != expected_leaf:
            raise ConversationConflictError(
                "Conversation changed before branch selection"
            )
        snapshot = await self.project(
            conv,
            leaf,
            revision=ConversationRevision(head_seq, leaf_event_id),
        )
        previous = await self.project(
            conv, revision=ConversationRevision(head_seq, leaf_event_id)
        )
        for saved, source in [(previous, leaf_event_id), (snapshot, leaf)]:
            head_seq += 1
            baseline = ConversationEvent(
                conversation_ref=conv.id,
                seq=head_seq,
                type="context.rebased",
                payload={
                    "reason": "snapshot",
                    "origin": "user",
                    "source_event_id": source,
                    **saved.branch_payload(),
                },
            )
            self._session.add(baseline)
            if saved is previous and source:
                await self._session.execute(
                    update(PlatformMessageHistory)
                    .where(PlatformMessageHistory.context_event_id == source)
                    .values(context_event_id=baseline.event_id)
                )
        conv.updated_at = datetime.now(UTC)
        self._session.add(conv)

    async def rewind_webchat(
        self,
        cid: str,
        message_id: int,
        *,
        expected_head: int,
        expected_leaf: str | None,
        content: dict | None = None,
    ) -> PlatformMessageHistory:
        """Fork an edited/retried turn and atomically update its display projection.

        Args:
            cid: Conversation already authorized by the WebChat service.
            message_id: Active user or assistant display record.
            expected_head: Metadata revision read by the service.
            expected_leaf: Selected tip read by the service.
            content: Optional edited user display content.

        Returns:
            New user display record for the replacement turn.
        """
        conv, head_seq, leaf_event_id = (
            await self._session.execute(
                select(ConversationV3, *conversation_revision_columns()).where(
                    ConversationV3.conversation_id == cid,
                    col(ConversationV3.plugin_id).is_(None),
                )
            )
        ).one()
        if head_seq != expected_head or leaf_event_id != expected_leaf:
            raise ConversationConflictError("Conversation changed before editing")
        target = await self._session.get(PlatformMessageHistory, message_id)
        if not target or not target.is_active or not target.turn_id:
            raise ValueError("Message is not an active linked turn")
        source = (
            await self._session.execute(
                select(PlatformMessageHistory)
                .where(
                    PlatformMessageHistory.turn_id == target.turn_id,
                    PlatformMessageHistory.platform_id == target.platform_id,
                    PlatformMessageHistory.user_id == target.user_id,
                    col(PlatformMessageHistory.content)["type"].as_string() == "user",
                )
                .order_by(col(PlatformMessageHistory.id))
                .limit(1)
            )
        ).scalar_one_or_none()
        turn = (
            await self._session.execute(
                select(ConversationEvent).where(
                    ConversationEvent.event_id == target.turn_id,
                    ConversationEvent.type == "turn.started",
                    ConversationEvent.conversation_ref == conv.id,
                )
            )
        ).scalar_one_or_none()
        if source is None or source.id is None or turn is None or turn.payload is None:
            raise ValueError("The original user turn is unavailable")
        source_event_id = turn.payload.get("base_leaf_event_id")
        snapshot = await self.project(
            conv,
            source_event_id,
            revision=ConversationRevision(head_seq, leaf_event_id),
        )
        previous = await self.project(
            conv, revision=ConversationRevision(head_seq, leaf_event_id)
        )
        for saved, source_id in [
            (previous, leaf_event_id),
            (snapshot, source_event_id),
        ]:
            head_seq += 1
            baseline = ConversationEvent(
                conversation_ref=conv.id,
                seq=head_seq,
                type="context.rebased",
                payload={
                    "reason": "snapshot",
                    "origin": "user",
                    "source_event_id": source_id,
                    **saved.branch_payload(),
                },
            )
            self._session.add(baseline)
            if saved is previous and source_id:
                await self._session.execute(
                    update(PlatformMessageHistory)
                    .where(PlatformMessageHistory.context_event_id == source_id)
                    .values(context_event_id=baseline.event_id)
                )
        conv.updated_at = datetime.now(UTC)
        # Old display records remain available to existing side threads.
        await self._session.execute(
            update(PlatformMessageHistory)
            .where(
                col(PlatformMessageHistory.platform_id) == source.platform_id,
                col(PlatformMessageHistory.user_id) == source.user_id,
                col(PlatformMessageHistory.id) >= source.id,
            )
            .values(is_active=False)
        )
        replacement = PlatformMessageHistory(
            platform_id=source.platform_id,
            user_id=source.user_id,
            sender_id=source.sender_id,
            sender_name=source.sender_name,
            content=deepcopy(content if content is not None else source.content),
            turn_id=new_event_id(),
        )
        self._session.add_all([conv, replacement])
        return replacement

    async def has_records(self, *, umo: str, cid: str | None = None) -> bool:
        """Check whether a deletion target still exists without loading history.

        Args:
            umo: Exact owner of the target records.
            cid: Optional single conversation ID within this origin.

        Returns:
            Whether at least one matching row remains.
        """
        if umo is None:
            raise ValueError("A UMO is required")
        query = select(ConversationV3.id).where(ConversationV3.umo == umo).limit(1)
        if cid is not None:
            query = query.where(col(ConversationV3.conversation_id) == cid)
        return await self._session.scalar(query) is not None

    async def delete(self, *, cid: str | None = None, umo: str | None = None) -> None:
        """Delete conversations; independent forks retain their own contexts.

        Args:
            cid: Optional single public identity.
            umo: Optional owner filter, or owner whose conversations are deleted together.

        Raises:
            ValueError: The conversation selection is invalid.
        """
        if cid is None and umo is None:
            raise ValueError("A conversation ID or owner is required")
        criteria: list[SQLColumnExpression[bool]] = [
            col(ConversationV3.plugin_id).is_(None)
        ]
        if cid is not None:
            criteria.append(col(ConversationV3.conversation_id) == cid)
        if umo is not None:
            criteria.append(col(ConversationV3.umo) == umo)
        owned = select(ConversationV3.id).where(*criteria)
        await self._session.execute(
            delete(ConversationEvent).where(
                col(ConversationEvent.conversation_ref).in_(owned)
            )
        )
        await self._session.execute(delete(ConversationV3).where(*criteria))
