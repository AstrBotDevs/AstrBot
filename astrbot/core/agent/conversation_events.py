"""Host-side event collection and branch-bound conversation commits."""

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Callable
from copy import deepcopy

from sqlalchemy.exc import SQLAlchemyError

from astrbot.core.agent.prompt import PromptSection
from astrbot.core.agent.prompt_history import PROMPT_TYPES, PromptHistory
from astrbot.core.agent.response import AgentResponse
from astrbot.core.db.conversation import (
    CONTEXT_TYPES,
    ContextUnavailableError,
    ConversationAppendResult,
    ConversationSnapshot,
    persistent_entries,
    persistent_messages,
    reconcile_history,
)
from astrbot.core.exceptions import (
    ConversationPersistenceError as ConversationPersistenceError,
)
from astrbot.core.sentinels import NOT_GIVEN
from astrbot.core.utils.event_id import new_event_id


class ConversationEventWriter:
    """Collect runner and plugin events against one conversation revision.

    A runner may retain its own journal. Reuse event IDs when retrying a write,
    and never replay tool side effects to resolve a storage conflict.
    """

    def __init__(
        self,
        store,
        snapshot: ConversationSnapshot,
        *,
        link_display: bool = True,
        include_history: bool = True,
    ):
        """Bind committed context and the host's display projection policy.

        Args:
            store: Transactional conversation event store.
            snapshot: Detached committed context.
            link_display: Maintain display links; hosts without display rows can
                disable this. Defaults to true for existing API callers.
            include_history: Keep the working projection for a live turn. A standalone
                append does not need to restore a historical context on retry.
        """
        self.store = store
        self._link_display = link_display
        self._include_history = include_history
        self.cid = snapshot.conversation.conversation_id
        self.umo = snapshot.conversation.umo
        self.head_seq = snapshot.revision.head_seq
        self.leaf_event_id = snapshot.revision.leaf_event_id
        self._context_seq = snapshot.context_seq
        self._conversation = snapshot.conversation.model_copy()
        self.turn_id: str | None = None
        self.closed = False
        self.turn_result: AgentResponse | None = None
        self._lock = asyncio.Lock()
        self._pending: list[dict] = []
        self._entries = deepcopy(snapshot.entries) if include_history else []
        self._committed_entries = self._entries
        self.prompt = snapshot.prompt
        self._prompt_offset = len(self._entries)
        self._temporary_counts: Counter[str] = Counter()

    def get_messages(self) -> list[dict]:
        """Read a detached view of the current projection, including staged edits.

        Returns:
            Full messages whose mutation cannot alter this writer's state.
        """
        return deepcopy([entry["message"] for entry in self._entries])

    async def record_prompt(
        self, sections: tuple[PromptSection, ...], request_id: str
    ) -> None:
        """Commit a change once at the request boundary, before any model output.

        Args:
            sections: Current named instructions, excluding temporary string edits.
            request_id: Identity of the first model attempt using this change.
        """
        if self._pending:
            # Retry any unacknowledged batch with its original event IDs first.
            await self.flush()
        change = self.prompt.change(sections, self._prompt_offset)
        if change is None:
            return
        kind, payload = change
        payload.update(turn_id=self.turn_id, request_id=request_id)
        # Keep the original event ID pending if the commit acknowledgement is lost.
        self._pending.append(
            {"event_id": new_event_id(), "type": kind, "payload": payload}
        )
        await self.flush()

    async def consume(self, response: AgentResponse) -> bool:
        """Collect a runner event before allowing execution to resume.

        Args:
            response: A value yielded by the runner, with optional stable identity.

        Returns:
            Whether the response belongs to persistence rather than display.
        """
        if response.type == "context.appended":
            self.stage_messages(
                response.data["messages"], assistant=response.data.get("assistant")
            )
            await self.flush()
        elif response.type == "context.updated":
            self.stage_history(
                response.data["messages"],
                reason=response.data.get("reason", "legacy_replace"),
                origin=response.data.get("origin", "unknown"),
            )
            await self.flush()
        elif response.type == "turn.started":
            trigger = response.data.get("trigger", {})
            if self.umo is not None:
                trigger = {"umo": self.umo, **trigger}
            await self.start_turn(trigger, event_id=response.event_id)
        elif response.type == "turn.finished":
            # The host settles the turn after its history-save hook has completed.
            self.turn_result = response
        elif response.type in {"message.appended", "context.rebased"}:
            payload = dict(response.data)
            payload.setdefault("turn_id", self.turn_id)
            await self.append(response.type, payload, event_id=response.event_id)
        else:
            return False
        return True

    async def flush(self) -> None:
        """Commit staged events without rescanning the unchanged message history.

        Raises:
            ConversationPersistenceError: Storage did not acknowledge the batch.
        """
        async with self._lock:
            try:
                committed = await self.store.append(
                    self.cid,
                    list(self._pending),
                    expected_leaf=self.leaf_event_id,
                    plugin_id=self._conversation.plugin_id,
                    link_display=self._link_display,
                )
            except (SQLAlchemyError, ValueError) as exc:
                raise ConversationPersistenceError(
                    "Conversation context was not acknowledged"
                ) from exc
            await self._acknowledge(committed)

    async def append(
        self,
        event_type: str,
        payload: dict,
        *,
        event_id=None,
    ):
        """Commit one common protocol event without exposing database internals.

        Args:
            event_type: Core or namespaced plugin event type.
            payload: JSON-serializable event data.
            event_id: Stable identity reused for delivery retries.

        Returns:
            The acknowledged immutable event.
        """
        if self.closed:
            raise ValueError("The turn writer is closed")
        draft = {
            "type": event_type,
            "payload": payload,
            "event_id": event_id or new_event_id(),
        }
        async with self._lock:
            context_change = event_type in CONTEXT_TYPES
            drafts = (
                [*self._pending, draft]
                if context_change or event_type == "turn.finished"
                else [draft]
            )
            checks_context = (
                context_change
                or event_type == "turn.started"
                or (bool(self._pending) and event_type == "turn.finished")
            )
            try:
                committed = await self.store.append(
                    self.cid,
                    drafts,
                    expected_leaf=self.leaf_event_id if checks_context else NOT_GIVEN,
                    plugin_id=self._conversation.plugin_id,
                    link_display=self._link_display,
                )
            except (SQLAlchemyError, ValueError) as exc:
                raise ConversationPersistenceError(
                    "Conversation event was not acknowledged"
                ) from exc
            acknowledged = next(
                event
                for event in committed.events
                if event.event_id == draft["event_id"]
            )
            if committed.replayed and not self._include_history:
                # The original context may have been pruned since this ID was saved.
                return acknowledged
            previous_context_seq = self._context_seq
            await self._acknowledge(committed)
            if context_change and acknowledged.seq > previous_context_seq:
                # Direct appends bypass staging. Remember their raw temporary
                # bodies too, so a later history save does not record them again.
                messages = (
                    [acknowledged.payload["message"]]
                    if event_type == "message.appended"
                    else [
                        entry["message"] for entry in acknowledged.payload["messages"]
                    ]
                )
                temporary = Counter(
                    hashlib.sha256(
                        json.dumps(message, sort_keys=True).encode()
                    ).hexdigest()
                    for message in messages
                    if persistent_messages([message], detach=False) != [message]
                )
                if event_type == "message.appended":
                    self._temporary_counts.update(temporary)
                else:
                    self._temporary_counts |= temporary
            return acknowledged

    async def _acknowledge(self, result: ConversationAppendResult) -> None:
        """Apply an ACK without replaying history on ordinary append operations.

        Args:
            result: Stored events, including any legacy snapshot returned on retry.

        Raises:
            ContextUnavailableError: An unseen retried context has been reclaimed.
            ValueError: An acknowledged context cannot be projected.
        """
        context_events = sorted(
            (
                event
                for event in result.events
                if event.type in CONTEXT_TYPES and event.seq > self._context_seq
            ),
            key=lambda event: event.seq,
        )
        acknowledged_ids = {event.event_id for event in result.events}
        replacement = None
        additions = []
        if context_events:
            # A complete rebase supersedes all earlier context in the ACK, including
            # bodies that may have since been reclaimed by plugin retention.
            rebase_index = next(
                (
                    index
                    for index in range(len(context_events) - 1, -1, -1)
                    if context_events[index].type == "context.rebased"
                ),
                None,
            )
            if result.replayed and rebase_index is None:
                # An unseen historical ACK need not follow our local context: other
                # writers may have appended intervening messages. Restore this exact
                # immutable tip, never the conversation's currently selected tip.
                snapshot = await self.store.restore_context(
                    self._conversation, context_events[-1].event_id
                )
                replacement = snapshot.entries
            else:
                for event in context_events[rebase_index or 0 :]:
                    if event.payload is None:
                        raise ContextUnavailableError(
                            "Acknowledged context payload is unavailable"
                        )
                    if event.type == "context.rebased":
                        replacement = persistent_entries(event.payload["messages"])
                    elif event.payload.get("include_in_context", True):
                        effective = persistent_messages([event.payload["message"]])
                        if effective:
                            additions.append(
                                {"id": event.event_id, "message": effective[0]}
                            )

        remaining = [
            draft
            for draft in self._pending
            if draft["event_id"] not in acknowledged_ids
        ]
        # Prepare any still-staged projection before confirming the ACK. Staging
        # may have occurred while storage was awaited; only acknowledged drafts
        # are removed. This full reference copy is confined to pending work.
        staged = None
        if remaining and (context_events or len(remaining) != len(self._pending)):
            staged = list(
                self._committed_entries if replacement is None else replacement
            )
            staged.extend(additions)
            for draft in remaining:
                payload = draft["payload"]
                if draft["type"] == "context.rebased":
                    staged = persistent_entries(payload["messages"])
                elif draft["type"] == "message.appended" and payload.get(
                    "include_in_context", True
                ):
                    effective = persistent_messages([payload["message"]])
                    if effective:
                        staged.append(
                            {"id": draft["event_id"], "message": effective[0]}
                        )

        prompt = self.prompt
        offset = self._prompt_offset
        for event in result.events:
            if event.seq <= self.head_seq:
                continue
            if event.type == "context.rebased":
                # Compaction invalidates every historical message boundary.
                prompt = PromptHistory()
                offset = 0
            elif event.type in PROMPT_TYPES:
                prompt = prompt.apply(event.type, event.payload)

        # No await or projection work follows: all committed state moves together.
        self.prompt = prompt
        self._prompt_offset = offset
        if context_events:
            if replacement is not None:
                self._committed_entries = replacement
            self._committed_entries.extend(additions)
            tip = context_events[-1]
            self._context_seq = tip.seq
            self.leaf_event_id = tip.event_id
        if staged is not None:
            self._entries = staged
        elif not remaining:
            self._entries = self._committed_entries
        self._pending = remaining
        self.head_seq = (
            max(self.head_seq, *(event.seq for event in result.events))
            if result.events
            else self.head_seq
        )

    async def append_message(
        self,
        message: dict,
        *,
        event_id=None,
    ):
        """Persist a message without modifying the execution's working context.

        Args:
            message: AstrBot message dictionary.
            event_id: Stable delivery ID.

        Returns:
            Committed message event.
        """
        return await self.append(
            "message.appended",
            {
                "message": message,
                "turn_id": self.turn_id,
            },
            event_id=event_id,
        )

    async def start_turn(self, trigger: dict, *, event_id=None) -> str:
        """Start this runner's turn once.

        Args:
            trigger: Origin metadata, without request content.
            event_id: Optional host-assigned turn identity.

        Returns:
            Stable turn identity.
        """
        if self.turn_id is not None:
            return self.turn_id
        event = await self.append(
            "turn.started",
            {
                "trigger": trigger,
                "base_leaf_event_id": self.leaf_event_id,
            },
            event_id=event_id,
        )
        self.turn_id = event.event_id
        return self.turn_id

    async def finish_turn(self, status: str) -> None:
        """Record settlement without claiming recovery of external side effects.

        Args:
            status: completed, failed, or cancelled.
        """
        if self.turn_id and not self.closed:
            if status != "completed" and self._pending:
                # An interrupted write may have committed. Replay the original
                # batch on its own before introducing the new settlement ID.
                await self.flush()
            payload = dict(self.turn_result.data) if self.turn_result else {}
            payload.update(turn_id=self.turn_id, status=status)
            await self.append(
                "turn.finished",
                payload,
                event_id=self.turn_result.event_id if self.turn_result else None,
            )
            self.closed = True
            self._pending.clear()
            self._entries = self._committed_entries

    def stage_messages(
        self, messages: list[dict], *, assistant: dict | None = None
    ) -> None:
        """Stage a framework-owned append without comparing the previous history.

        Args:
            messages: Only new working messages, including temporary content.
            assistant: Stable event ID and metadata for the first assistant message.
        """
        temporary = Counter()
        entries, drafts = reconcile_history(
            [], messages, turn_id=self.turn_id, temporary_counts=temporary
        )
        if assistant is not None:
            draft = next(
                draft
                for draft in drafts
                if draft["payload"]["message"]["role"] == "assistant"
            )
            old_id = draft["event_id"]
            draft["event_id"] = assistant["event_id"]
            draft["payload"].update(assistant["metadata"])
            for entry in entries:
                if entry["id"] == old_id:
                    entry["id"] = draft["event_id"]
        if entries:
            # Detach the list once when staging begins; message bodies stay shared
            # with the immutable committed projection until a replacement occurs.
            if self._entries is self._committed_entries:
                self._entries = list(self._entries)
            self._entries.extend(entries)
        self._pending.extend(drafts)
        self._temporary_counts.update(temporary)

    def stage_history(
        self, history: list[dict], *, reason="legacy_replace", origin="unknown"
    ) -> None:
        """Stage legacy mutations until the existing history-save boundary.

        Args:
            history: Complete working history, including projection exclusions.
            reason: Reason for a replacement, such as compaction.
            origin: Trusted mutation source: user, plugin, system, or unknown.
        """
        # Hooks can edit nested content in place, so compare by value. Previously
        # staged temporary messages need full reconciliation to avoid duplicates.
        count = len(self._entries)
        if (
            count
            and len(history) >= count
            and not self._temporary_counts
            and all(
                entry["message"] == message
                for entry, message in zip(self._entries, history, strict=False)
            )
        ):
            if len(history) > count:
                self.stage_messages(history[count:])
            return
        self._entries, drafts = reconcile_history(
            self._entries,
            history,
            reason=reason,
            origin=origin,
            turn_id=self.turn_id,
            temporary_counts=self._temporary_counts,
        )
        self._pending.extend(drafts)

    async def save_history(
        self,
        history: list[dict],
        *,
        token_usage=None,
        origin="unknown",
        reason="legacy_replace",
        on_write_start: Callable[[], None] | None = None,
    ) -> None:
        """Commit staged context at the old save boundary with revision checks.

        Args:
            history: Final legacy working history.
            token_usage: Optional legacy current-context estimate.
            origin: Trusted source of changes since the latest staged snapshot.
            reason: Why the working history was replaced.
            on_write_start: Notify the caller when the write reservation is held.
        """
        async with self._lock:
            self.stage_history(history, origin=origin, reason=reason)
            if token_usage is not None:
                payload = {"changes": {}, "token_usage": token_usage}
                if (
                    not self._pending
                    or self._pending[-1]["type"] != "conversation.updated"
                    or self._pending[-1]["payload"] != payload
                ):
                    self._pending.append(
                        {
                            "event_id": new_event_id(),
                            "type": "conversation.updated",
                            "payload": payload,
                        }
                    )
            committed = await self.store.append(
                self.cid,
                list(self._pending),
                expected_leaf=self.leaf_event_id,
                plugin_id=self._conversation.plugin_id,
                link_display=self._link_display,
                on_write_start=on_write_start,
            )
            await self._acknowledge(committed)
