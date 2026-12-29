"""Conversation snapshots, event batches and history reconciliation."""

import hashlib
import json
from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field

from astrbot.core.agent.prompt_history import (
    PROMPT_TYPES,
    PromptHistory,
    decode_sections,
)
from astrbot.core.db.models import (
    ConversationEvent,
    ConversationRevision,
    ConversationV3,
)
from astrbot.core.utils.event_id import new_event_id

CONTEXT_TYPES = {"message.appended", "context.rebased"}
EVENT_TYPES = (
    CONTEXT_TYPES
    | PROMPT_TYPES
    | {
        "conversation.created",
        "conversation.updated",
        "turn.started",
        "turn.finished",
    }
)
REBASE_REASONS = {"compaction", "reset", "legacy_replace", "migration", "snapshot"}


class ContextUnavailableError(ValueError):
    """The exact historical context has been reclaimed."""


class ConversationConflictError(RuntimeError):
    """The conversation changed after a caller read its revision."""


def same_conversation_owner(source: str | None, target: str | None) -> bool:
    """Check session ownership for cross-conversation ancestry.

    Args:
        source: Source UMO resolved by the host.
        target: Target UMO resolved by the host.

    Returns:
        Whether the UMOs match or identify WebChat sessions of the same creator.
    """
    if source is None or target is None:
        return False
    if source == target:
        return True
    left, right = source.split(":", 2), target.split(":", 2)
    if (
        len(left) != 3
        or len(right) != 3
        or left[0] != "webchat"
        or right[0] != "webchat"
    ):
        return False
    a, b = left[2].split("!"), right[2].split("!")
    return len(a) == len(b) == 3 and a[0] == b[0] == "webchat" and a[1] == b[1]


def persistent_messages(messages: list[dict], *, detach: bool = True) -> list[dict]:
    """Project working messages while excluding temporary content.

    Args:
        messages: Working message dictionaries with optional temporary content.
        detach: Copy the projected messages. When false, the result may share
            data with the input and is only safe for immediate read-only use.

    Returns:
        Dictionaries eligible for future model context.

    Raises:
        ValueError: A message has an unsupported role.
    """
    result = []
    for message in messages:
        if message.get("role") not in ("system", "user", "assistant", "tool"):
            raise ValueError("Unsupported message role")
        if message.get("_no_save"):
            continue
        content = message.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and "_no_save" in part for part in content
        ):
            message = {
                **message,
                "content": [
                    {k: v for k, v in part.items() if k != "_no_save"}
                    if isinstance(part, dict) and "_no_save" in part
                    else part
                    for part in content
                    if not isinstance(part, dict) or not part.get("_no_save")
                ],
            }
        if "_no_save" in message:
            message = {k: v for k, v in message.items() if k != "_no_save"}
        result.append(deepcopy(message) if detach else message)
    return result


def persistent_entries(entries: list[dict]) -> list[dict]:
    """Project raw baseline entries without changing their message identities.

    Args:
        entries: Stored messages, including runtime exclusion markers.

    Returns:
        Detached entries with temporary messages and parts filtered out.
    """
    return [
        {"id": entry["id"], "message": message}
        for entry in entries
        for message in persistent_messages([entry["message"]])
    ]


def reconcile_history(
    entries: list[dict],
    history: list[dict],
    *,
    reason: str = "legacy_replace",
    origin: str = "unknown",
    turn_id: str | None = None,
    temporary_counts: Counter[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Convert a working history into context events while retaining message IDs.

    Args:
        entries: Previous context entries with stable message identities.
        history: Complete working messages, including temporary content.
        reason: Reason for replacing existing context.
        origin: Host-attributed source of the change.
        turn_id: Owning turn, if the change belongs to an execution.
        temporary_counts: Optional execution-local counts, updated to avoid
            recording the same temporary content at every staging boundary.

    Returns:
        Context entries and the events needed to reach them. Unchanged entries
        retain their identities; new message bodies are detached from history.

    Raises:
        ValueError: A message has an unsupported role.
    """
    entries = list(entries)
    drafts = []
    known_temporary = temporary_counts if temporary_counts is not None else Counter()
    projected = []
    raw_history = []
    current_temporary = Counter()
    for message in history:
        effective = persistent_messages([message], detach=False)
        raw_history.append((message, effective[0] if effective else None, False))
        projected.extend(effective)
        if effective == [message]:
            continue
        fingerprint = hashlib.sha256(
            json.dumps(message, sort_keys=True).encode()
        ).hexdigest()
        current_temporary[fingerprint] += 1
        if current_temporary[fingerprint] <= known_temporary[fingerprint]:
            continue
        if effective:
            # Temporary-only edits preserve the persistent prefix.
            continue
        raw_history[-1] = (message, None, True)
    # The projection can share data with the plugin until it is staged.
    previous_count = len(entries)
    if len(projected) >= previous_count and all(
        entry["message"] == message for entry, message in zip(entries, projected)
    ):
        position = 0
        for original, message, new_temporary in raw_history:
            if message is not None:
                position += 1
                if position <= previous_count:
                    continue
            elif not new_temporary:
                continue
            identity = new_event_id()
            drafts.append(
                {
                    "event_id": identity,
                    "type": "message.appended",
                    "payload": {
                        "turn_id": turn_id,
                        "message": deepcopy(original),
                    },
                }
            )
            if message is not None:
                entries.append({"id": identity, "message": deepcopy(message)})
    else:
        identity = new_event_id()
        preserved_prefix = 0
        if reason == "compaction":
            while (
                preserved_prefix < len(entries)
                and preserved_prefix < len(projected)
                and entries[preserved_prefix]["message"] == projected[preserved_prefix]
                and projected[preserved_prefix].get("role") == "system"
            ):
                preserved_prefix += 1
        retained_ids = defaultdict(deque)
        for entry in entries[preserved_prefix:]:
            retained_ids[json.dumps(entry["message"], sort_keys=True)].append(
                entry["id"]
            )
        if reason == "compaction":
            # Compaction keeps recent turns, so discard the oldest surplus IDs.
            kept_counts = Counter(
                json.dumps(message, sort_keys=True)
                for message in projected[preserved_prefix:]
            )
            for body, ids in retained_ids.items():
                for _ in range(len(ids) - kept_counts[body]):
                    ids.popleft()
        prefix_ids = deque(entry["id"] for entry in entries[:preserved_prefix])
        entries = []
        raw_entries = []
        for original, message, _ in raw_history:
            if message is None:
                message_id = new_event_id()
            elif prefix_ids:
                message_id = prefix_ids.popleft()
            else:
                matches = retained_ids[json.dumps(message, sort_keys=True)]
                message_id = matches.popleft() if matches else new_event_id()
            raw_entries.append({"id": message_id, "message": deepcopy(original)})
            if message is not None:
                entries.append({"id": message_id, "message": deepcopy(message)})
        # A rebase already contains the raw temporary messages; do not also
        # write them as separate message events.
        drafts = [
            {
                "event_id": identity,
                "type": "context.rebased",
                "payload": {
                    "reason": "reset" if not projected else reason,
                    "origin": origin,
                    "turn_id": turn_id,
                    "messages": raw_entries,
                },
            }
        ]
    known_temporary |= current_temporary
    return entries, drafts


@dataclass
class ConversationSnapshot:
    """A detached branch projection and its write revision."""

    conversation: ConversationV3
    revision: ConversationRevision
    entries: list[dict] = field(default_factory=list)
    replay_count: int = 0
    context_seq: int = 0
    prompt: PromptHistory = field(default_factory=PromptHistory, repr=False)

    def branch_payload(self) -> dict:
        """Copy a historical branch without carrying references to its former parent.

        Returns:
            Independent messages and any named instructions at the selected leaf.
        """
        payload = {"messages": self.entries}
        if self.prompt.sections:
            payload["prompt_sections"] = [asdict(s) for s in self.prompt.sections]
        return payload

    @property
    def messages(self) -> list[dict]:
        """Return a mutable copy without exposing stored payload objects."""
        return deepcopy([entry["message"] for entry in self.entries])


@dataclass
class ConversationAppendResult:
    """Acknowledged events and whether they came from an idempotent retry."""

    events: list[ConversationEvent]
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class EventDraft:
    """One normalized event detached from caller-owned data before persistence."""

    kind: str
    event_id: str | None
    version: int
    payload: dict
    size: int
    has_parent_event_id: bool

    @classmethod
    def from_mapping(cls, draft: dict) -> "EventDraft":
        """Decode the event envelope shared by new writes and historical retries.

        Args:
            draft: Event submitted by a writer or produced by history reconciliation.

        Returns:
            A detached event with its encoded byte count for bounded inserts.

        Raises:
            ValueError: The event type, version or payload is invalid.
            TypeError: A field cannot be serialized to JSON.
        """
        if not isinstance(draft, dict):
            raise ValueError("An event must be a JSON object")
        encoded = json.dumps(draft, allow_nan=False)
        draft = json.loads(encoded)
        kind = draft.get("type")
        event_id = draft.get("event_id")
        version = draft.get("version", 1)
        payload = draft.get("payload", {})
        if event_id is not None and not isinstance(event_id, str):
            raise ValueError("Event ID must be a string")
        if not isinstance(kind, str):
            raise ValueError(f"Unknown event type: {kind}")
        if not isinstance(version, int) or not isinstance(payload, dict):
            raise ValueError("Unsupported event version or payload")
        return cls(
            kind=kind,
            event_id=event_id,
            version=version,
            payload=payload,
            size=len(encoded),
            has_parent_event_id="parent_event_id" in draft,
        )

    def validate_for_insert(self) -> None:
        """Apply current write rules only after ruling out an exact legacy retry.

        Raises:
            ValueError: The draft cannot be inserted into the current journal.
        """
        kind, payload = self.kind, self.payload
        if kind not in EVENT_TYPES and not kind.startswith("plugin."):
            raise ValueError(f"Unknown event type: {kind}")
        if self.version != 1:
            raise ValueError("Unsupported event version or payload")
        if kind == "conversation.created":
            raise ValueError("Use create() to create a conversation")
        if self.has_parent_event_id:
            raise ValueError(
                "Use a complete rebase to continue from historical context"
            )
        if kind in PROMPT_TYPES:
            sections = decode_sections(payload)
            if kind == "system_prompt.updated":
                offset = payload.get("offset")
                if not sections or type(offset) is not int or offset <= 0:
                    raise ValueError(
                        "A prompt update requires an input boundary and sections"
                    )
        elif kind == "message.appended":
            self._validate_message(payload)
        elif kind == "context.rebased":
            self._validate_rebase(payload)
        elif kind == "conversation.updated":
            changes = payload.get("changes", {})
            if not isinstance(changes, dict) or set(changes) - {"title", "persona_id"}:
                raise ValueError("Unsupported conversation metadata change")
            for value in changes.values():
                if value is not None and not isinstance(value, str):
                    raise ValueError("Metadata must be text or null")
        elif kind == "turn.finished":
            if payload.get("status") not in {
                "completed",
                "failed",
                "cancelled",
            }:
                raise ValueError("Invalid execution status")
            if not isinstance(payload.get("turn_id"), str):
                raise ValueError("Missing matching execution start")

    @staticmethod
    def _validate_message(payload: dict) -> None:
        message = payload.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise ValueError("A message requires a role")
        if message["role"] not in ("system", "user", "assistant", "tool"):
            raise ValueError("Unsupported message role")
        if "include_in_context" in payload:
            raise ValueError("Use message._no_save instead of include_in_context")
        if "status" in payload and (
            message["role"] != "assistant"
            or payload["status"] not in {"completed", "failed", "cancelled"}
        ):
            raise ValueError("Invalid assistant response status")
        if "usage" in payload and message["role"] != "assistant":
            raise ValueError("Model usage belongs to an assistant response")
        if "usage" in payload:
            usage = payload["usage"]
            if not isinstance(usage, dict) or any(
                type(value) is not int or value < 0 for value in usage.values()
            ):
                raise ValueError("Token usage must contain nonnegative integers")
            if usage.get("cached_input_tokens", 0) > usage.get("input_tokens", 0):
                raise ValueError("Cached input tokens are a subset of input tokens")

    @staticmethod
    def _validate_rebase(payload: dict) -> None:
        if "prompt_sections" in payload:
            raise ValueError("Only a branch snapshot can inherit system instructions")
        if payload.get("origin", "unknown") not in {
            "user",
            "plugin",
            "system",
            "unknown",
        }:
            raise ValueError("Invalid rebase origin")
        if payload.get("reason") not in REBASE_REASONS or not isinstance(
            payload.get("messages"), list
        ):
            raise ValueError("A rebase requires a reason and complete messages")
        ids = set()
        for entry in payload["messages"]:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("id"), str)
                or entry["id"] in ids
            ):
                raise ValueError("Rebase message identities must be unique")
            ids.add(entry["id"])
            message = entry.get("message")
            if not isinstance(message, dict) or "role" not in message:
                raise ValueError("Invalid rebase message")
            persistent_messages([message], detach=False)


@dataclass(slots=True, init=False)
class EventBatch:
    """Prepare drafts before acquiring the writer and check idempotent retries."""

    drafts: tuple[EventDraft, ...]
    event_ids: set[str]

    def __init__(self, drafts: list[dict]) -> None:
        self.drafts = tuple(EventDraft.from_mapping(draft) for draft in drafts)
        self.event_ids = {draft.event_id for draft in self.drafts if draft.event_id}

    def match_existing(
        self,
        conversation_ref: int,
        stored: Mapping[str, ConversationEvent],
    ) -> list[ConversationEvent]:
        """Match a retry in draft order, allowing reclaimed plugin payloads.

        Args:
            conversation_ref: Internal ID of the target conversation.
            stored: Events found by the supplied public IDs.

        Returns:
            Previously committed events, or an empty list for a new batch.

        Raises:
            ConversationConflictError: An ID is reused or only part of the batch exists.
        """
        existing = []
        for draft in self.drafts:
            if draft.event_id is None:
                continue
            found = stored.get(draft.event_id)
            if found is None:
                continue
            if (
                found.conversation_ref != conversation_ref
                or found.type != draft.kind
                or (found.payload is not None and found.payload != draft.payload)
                or found.version != draft.version
            ):
                raise ConversationConflictError(
                    "Event ID already has different content"
                )
            existing.append(found)
        if existing and len(existing) != len(self.drafts):
            raise ConversationConflictError("Cannot partially replay a committed batch")
        return existing
