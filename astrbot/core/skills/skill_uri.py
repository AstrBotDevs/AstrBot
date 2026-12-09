"""Virtual resource URI grammar, catalog, and resolver registries for Skills."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from astrbot.core import logger
from astrbot.core.resource_settings import (
    PersonaSelection,
    ResourceRef,
    selected_members,
)

if TYPE_CHECKING:
    from .skill_manager import SkillInfo

SKILL_URI_SCHEME = "astrbot"
SKILL_URI_HOST = "skill"
SKILL_URI_PREFIX = f"{SKILL_URI_SCHEME}://{SKILL_URI_HOST}/"
MANAGED_SANDBOX_SKILLS_DIR = ".astrbot-skills"

SkillSourceType = Literal["data", "plugin", "workspace", "sandbox", "remote"]
SkillLifetime = Literal["persistent", "session", "sandbox", "remote"]

REGISTERED_SKILL_SOURCE_TYPES: tuple[SkillSourceType, ...] = (
    "data",
    "plugin",
    "workspace",
    "sandbox",
    "remote",
)
_SOURCE_TYPES_WITH_ID: frozenset[str] = frozenset(
    {"plugin", "workspace", "sandbox", "remote"}
)
_SEGMENT_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_REMOTE_PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ENCODED_FORBIDDEN_RE = re.compile(r"%(?:2[efEF]|5[cC]|00|25)")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class ParsedSkillURI:
    """Validated components of an ``astrbot://skill/...`` virtual resource URI."""

    uri: str
    root_uri: str
    source_type: SkillSourceType
    source_id: str | None
    skill_id: str
    relative_path: str
    parts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RemoteSkillDescriptor:
    """Metadata returned by a registered remote Skill resolver."""

    skill_id: str
    description: str
    entry_relative_path: str = "SKILL.md"
    readonly: bool = True


@runtime_checkable
class RemoteSkillResolver(Protocol):
    """Protocol for Core-registered remote Skill providers.

    Resolvers are registered explicitly by ``provider_id`` so Core never treats
    a URI segment as an arbitrary network address or URL.
    """

    async def list_skills(self) -> Sequence[RemoteSkillDescriptor]: ...

    async def read_file(self, skill_id: str, relative_path: str) -> bytes: ...


@dataclass(frozen=True)
class SkillCatalogEntry:
    """Immutable catalog entry binding one Skill URI to its source and resolver."""

    uri: str
    entry_uri: str
    name: str
    description: str
    source_type: SkillSourceType
    source_id: str | None
    source_label: str
    readonly: bool
    lifetime: SkillLifetime
    local_root: Path | None = None
    sandbox_root: str | None = None
    remote_resolver: RemoteSkillResolver | None = None
    resource_ref: ResourceRef | None = None
    plugin_id: str | None = None
    plugin_name: str = ""
    preset: bool = False
    active: bool = True


@dataclass(frozen=True, slots=True)
class SkillSelectionAmbiguity:
    """Diagnostic recorded when a legacy bare skill name matches multiple sources."""

    name: str
    candidate_uris: tuple[str, ...]
    selected_uri: str
    reason: str


@dataclass(frozen=True, slots=True)
class SkillSelectionResult:
    """Resolved skill catalog entries along with any legacy name ambiguities."""

    entries: tuple[SkillCatalogEntry, ...]
    ambiguities: tuple[SkillSelectionAmbiguity, ...] = ()


class AmbiguousSkillSelectionError(ValueError):
    """Raised in strict mode when a legacy bare skill name matches multiple URIs."""

    def __init__(self, name: str, candidate_uris: Sequence[str]) -> None:
        self.name = name
        self.candidate_uris = tuple(candidate_uris)
        joined = ", ".join(self.candidate_uris)
        super().__init__(
            f"Ambiguous legacy skill selection '{name}' matches multiple sources: {joined}"
        )


def is_skill_uri(value: object) -> bool:
    """Return whether ``value`` uses the ``astrbot://`` virtual resource scheme."""
    return isinstance(value, str) and value.strip().lower().startswith(
        f"{SKILL_URI_SCHEME}://"
    )


def _validate_identifier_segment(value: str, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid skill URI: missing {label}.")
    if value in {".", ".."} or not _SEGMENT_SAFE_RE.fullmatch(value):
        raise ValueError(f"Invalid skill URI: unsafe {label} {value!r}.")
    return value


def _validate_relative_path(raw_rel: str) -> tuple[str, tuple[str, ...]]:
    if not raw_rel:
        raise ValueError("Invalid skill URI: missing relative file path.")
    if raw_rel.startswith("/") or raw_rel.endswith("/"):
        raise ValueError(f"Invalid skill URI: malformed relative path {raw_rel!r}.")
    if "\\" in raw_rel:
        raise ValueError(
            f"Invalid skill URI: backslashes are forbidden in {raw_rel!r}."
        )
    if _ENCODED_FORBIDDEN_RE.search(raw_rel):
        raise ValueError(
            f"Invalid skill URI: encoded path separator or traversal in {raw_rel!r}."
        )
    if _CONTROL_CHARS_RE.search(raw_rel):
        raise ValueError("Invalid skill URI: control characters are forbidden.")

    parts = tuple(raw_rel.split("/"))
    for segment in parts:
        if not segment or segment in {".", ".."}:
            raise ValueError(
                f"Invalid skill URI: relative path traversal or empty segment in {raw_rel!r}."
            )
    return "/".join(parts), parts


def normalize_plugin_uri_id(plugin_id: str) -> str:
    """Derive a stable, collision-free single-segment URI ID from a plugin registry ID.

    Args:
        plugin_id: Stable plugin identifier from the plugin registry.

    Returns:
        A URL-safe single path segment that never contains slashes or percent escapes.

    Raises:
        ValueError: If ``plugin_id`` is empty.
    """
    raw = str(plugin_id or "").strip()
    if not raw:
        raise ValueError("Plugin ID must be non-empty.")
    if raw not in {".", ".."} and _SEGMENT_SAFE_RE.fullmatch(raw):
        return raw
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.lower()).strip("._-")
    slug = slug[:48] or "plugin"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def build_skill_root_uri(
    source_type: SkillSourceType,
    skill_id: str,
    *,
    source_id: str | None = None,
) -> str:
    """Build the canonical root URI for a skill catalog entry.

    Args:
        source_type: Registered skill source category.
        skill_id: Single-segment skill identifier.
        source_id: Required source identifier for non-``data`` sources.

    Returns:
        Canonical ``astrbot://skill/...`` root URI without trailing slash.

    Raises:
        ValueError: If any component is missing, unknown, or unsafe.
    """
    if source_type not in REGISTERED_SKILL_SOURCE_TYPES:
        raise ValueError(f"Unsupported skill source type: {source_type!r}.")
    safe_skill_id = _validate_identifier_segment(skill_id, "skill-id")
    if source_type == "data":
        if source_id is not None:
            raise ValueError("Data skill URI must not specify a source_id.")
        return f"{SKILL_URI_PREFIX}data/{safe_skill_id}"

    if source_id is None:
        raise ValueError(f"Skill source type {source_type!r} requires a source_id.")
    if source_type == "remote":
        if not _REMOTE_PROVIDER_ID_RE.fullmatch(source_id) or source_id in {".", ".."}:
            raise ValueError(f"Invalid remote provider_id: {source_id!r}.")
        safe_source_id = source_id
    else:
        safe_source_id = _validate_identifier_segment(source_id, f"{source_type}-id")
    return f"{SKILL_URI_PREFIX}{source_type}/{safe_source_id}/{safe_skill_id}"


def build_skill_uri(
    source_type: SkillSourceType,
    skill_id: str,
    relative_path: str = "SKILL.md",
    *,
    source_id: str | None = None,
) -> str:
    """Build a canonical ``astrbot://skill/...`` file URI.

    Args:
        source_type: Registered skill source category.
        skill_id: Single-segment skill identifier.
        relative_path: Relative file path inside the skill directory.
        source_id: Required source identifier for non-``data`` sources.

    Returns:
        Canonical ``astrbot://skill/...`` file URI.
    """
    root_uri = build_skill_root_uri(source_type, skill_id, source_id=source_id)
    normalized_rel, _ = _validate_relative_path(relative_path)
    return f"{root_uri}/{normalized_rel}"


def parse_skill_uri(raw_uri: str, *, allow_root: bool = False) -> ParsedSkillURI:
    """Parse and strictly validate an ``astrbot://skill/...`` URI.

    Args:
        raw_uri: Candidate URI string supplied by a caller or tool call.
        allow_root: Whether a root skill URI without ``<relative-path>`` is accepted.

    Returns:
        Validated ``ParsedSkillURI`` components.

    Raises:
        ValueError: If the URI is malformed, uses an unregistered handler, or
            contains traversal, backslashes, or encoded path separators.
    """
    if not isinstance(raw_uri, str):
        raise ValueError("Skill URI must be a string.")
    uri = raw_uri.strip()
    if not uri:
        raise ValueError("Skill URI must not be empty.")
    if _CONTROL_CHARS_RE.search(uri):
        raise ValueError("Invalid skill URI: control characters are forbidden.")
    if "\\" in uri:
        raise ValueError("Invalid skill URI: backslashes are forbidden.")
    if "?" in uri or "#" in uri:
        raise ValueError(
            "Invalid skill URI: query strings and fragments are not supported."
        )
    if _ENCODED_FORBIDDEN_RE.search(uri):
        raise ValueError(
            "Invalid skill URI: encoded path separators or traversal tokens are forbidden."
        )
    if not uri.startswith(SKILL_URI_PREFIX):
        raise ValueError(
            f"Unsupported AstrBot resource URI {uri!r}; expected prefix {SKILL_URI_PREFIX!r}."
        )

    remainder = uri[len(SKILL_URI_PREFIX) :]
    if not remainder or remainder.startswith("/") or remainder.endswith("/"):
        raise ValueError(f"Invalid skill URI structure: {uri!r}.")

    raw_segments = remainder.split("/")
    if any(not segment for segment in raw_segments):
        raise ValueError(f"Invalid skill URI: empty path segment in {uri!r}.")

    source_type_raw = raw_segments[0]
    if source_type_raw not in REGISTERED_SKILL_SOURCE_TYPES:
        raise ValueError(f"Unregistered skill URI source handler: {source_type_raw!r}.")
    source_type: SkillSourceType = source_type_raw  # type: ignore[assignment]

    if source_type in _SOURCE_TYPES_WITH_ID:
        if len(raw_segments) < 3:
            raise ValueError(
                f"Invalid {source_type} skill URI {uri!r}: expected "
                f"{SKILL_URI_PREFIX}{source_type}/<{source_type}-id>/<skill-id>/<relative-path>."
            )
        source_id: str | None = raw_segments[1]
        if source_type == "remote":
            if not _REMOTE_PROVIDER_ID_RE.fullmatch(source_id) or source_id in {
                ".",
                "..",
            }:
                raise ValueError(f"Invalid remote skill URI provider-id {source_id!r}.")
        else:
            source_id = _validate_identifier_segment(source_id, f"{source_type}-id")
        skill_id = _validate_identifier_segment(raw_segments[2], "skill-id")
        rel_segments = raw_segments[3:]
    else:
        if len(raw_segments) < 2:
            raise ValueError(
                f"Invalid data skill URI {uri!r}: expected "
                f"{SKILL_URI_PREFIX}data/<skill-id>/<relative-path>."
            )
        source_id = None
        skill_id = _validate_identifier_segment(raw_segments[1], "skill-id")
        rel_segments = raw_segments[2:]

    root_uri = build_skill_root_uri(source_type, skill_id, source_id=source_id)
    if not rel_segments:
        if not allow_root:
            raise ValueError(
                f"Invalid skill URI {uri!r}: a relative file path inside the skill is required."
            )
        return ParsedSkillURI(
            uri=root_uri,
            root_uri=root_uri,
            source_type=source_type,
            source_id=source_id,
            skill_id=skill_id,
            relative_path="",
            parts=(),
        )

    rel_path, parts = _validate_relative_path("/".join(rel_segments))
    canonical_uri = f"{root_uri}/{rel_path}"
    return ParsedSkillURI(
        uri=canonical_uri,
        root_uri=root_uri,
        source_type=source_type,
        source_id=source_id,
        skill_id=skill_id,
        relative_path=rel_path,
        parts=parts,
    )


def build_managed_sandbox_skill_path(
    entry: SkillCatalogEntry,
    parsed: ParsedSkillURI,
) -> str:
    """Return the Core-managed relative path inside a target sandbox for a skill file.

    Args:
        entry: Authorized catalog entry for the source skill.
        parsed: Validated parsed file URI.

    Returns:
        A POSIX relative path inside the sandbox's managed skill assets directory.

    Raises:
        ValueError: If ``parsed`` does not specify a relative file path.
    """
    if not parsed.parts:
        raise ValueError("Cannot compute sandbox upload path for a skill root URI.")
    segments: list[str] = [MANAGED_SANDBOX_SKILLS_DIR, entry.source_type]
    if entry.source_id is not None:
        segments.append(_validate_identifier_segment(entry.source_id, "source-id"))
    segments.append(_validate_identifier_segment(entry.name, "skill-id"))
    segments.extend(parsed.parts)
    return PurePosixPath(*segments).as_posix()


class WorkspaceInstanceRegistry:
    """Process-local opaque workspace ID registry for ephemeral workspace Skill URIs."""

    def __init__(self) -> None:
        self._id_to_path: dict[str, Path] = {}
        self._path_to_id: dict[Path, str] = {}
        self._destroyed: set[str] = set()

    def get_or_register(self, workspace_root: str | Path) -> str:
        """Return an opaque lifecycle-scoped ``ws-...`` ID for ``workspace_root``."""
        resolved = Path(workspace_root).resolve(strict=False)
        existing = self._path_to_id.get(resolved)
        if existing is not None:
            return existing
        workspace_id = f"ws-{uuid.uuid4().hex[:12]}"
        self._id_to_path[workspace_id] = resolved
        self._path_to_id[resolved] = workspace_id
        self._destroyed.discard(workspace_id)
        return workspace_id

    def resolve(self, workspace_id: str) -> Path | None:
        """Resolve an active workspace ID back to its host directory, or None."""
        return self._id_to_path.get(workspace_id)

    def is_destroyed(self, workspace_id: str) -> bool:
        """Return whether ``workspace_id`` was explicitly invalidated."""
        return workspace_id in self._destroyed

    def unregister(self, workspace_id: str) -> Path | None:
        """Invalidate a workspace ID so ephemeral workspace URIs stop resolving."""
        path = self._id_to_path.pop(workspace_id, None)
        if path is not None and self._path_to_id.get(path) == workspace_id:
            self._path_to_id.pop(path, None)
        self._destroyed.add(workspace_id)
        return path

    def clear(self) -> None:
        """Clear all registered workspace instances."""
        self._id_to_path.clear()
        self._path_to_id.clear()
        self._destroyed.clear()


class RemoteSkillResolverRegistry:
    """Explicit registry of trusted remote Skill resolvers keyed by ``provider_id``."""

    def __init__(self) -> None:
        self._resolvers: dict[str, RemoteSkillResolver] = {}

    def register(self, provider_id: str, resolver: RemoteSkillResolver) -> None:
        """Register a remote resolver under a validated ``provider_id``."""
        if (
            not isinstance(provider_id, str)
            or not _REMOTE_PROVIDER_ID_RE.fullmatch(provider_id)
            or provider_id in {".", ".."}
        ):
            raise ValueError(f"Invalid remote skill provider_id: {provider_id!r}.")
        self._resolvers[provider_id] = resolver

    def unregister(self, provider_id: str) -> RemoteSkillResolver | None:
        """Remove a previously registered remote Skill resolver."""
        return self._resolvers.pop(provider_id, None)

    def get(self, provider_id: str) -> RemoteSkillResolver | None:
        """Return the registered resolver for ``provider_id``, or None."""
        return self._resolvers.get(provider_id)

    def items(self) -> list[tuple[str, RemoteSkillResolver]]:
        """Return registered ``(provider_id, resolver)`` pairs in stable order."""
        return sorted(self._resolvers.items(), key=lambda pair: pair[0])

    def clear(self) -> None:
        """Remove all registered remote resolvers."""
        self._resolvers.clear()


workspace_registry = WorkspaceInstanceRegistry()
remote_skill_resolvers = RemoteSkillResolverRegistry()


class SkillCatalog:
    """Request-scoped immutable Skill catalog keyed solely by canonical Skill root URI."""

    def __init__(self, entries: Iterable[SkillCatalogEntry] = ()) -> None:
        by_uri: dict[str, SkillCatalogEntry] = {}
        for entry in entries:
            if entry.uri in by_uri:
                raise ValueError(f"Duplicate skill URI in catalog: {entry.uri!r}.")
            by_uri[entry.uri] = entry
        self._by_uri = by_uri
        self._entries = tuple(
            sorted(by_uri.values(), key=lambda item: (item.name, item.uri))
        )

    @property
    def entries(self) -> tuple[SkillCatalogEntry, ...]:
        """Return all authorized catalog entries in deterministic order."""
        return self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def __iter__(self):
        return iter(self._entries)

    def get_by_root_uri(self, root_uri: str) -> SkillCatalogEntry | None:
        """Look up an entry by its exact root URI."""
        return self._by_uri.get(root_uri)

    def resolve_entry(
        self, uri_or_parsed: str | ParsedSkillURI
    ) -> tuple[SkillCatalogEntry, ParsedSkillURI]:
        """Authorize a Skill file URI against this catalog without name fallback.

        Args:
            uri_or_parsed: Raw URI string or pre-parsed ``ParsedSkillURI``.

        Returns:
            The bound ``SkillCatalogEntry`` and validated ``ParsedSkillURI``.

        Raises:
            ValueError: If the URI syntax is invalid.
            PermissionError: If the URI root is not present in this filtered catalog.
        """
        parsed = (
            uri_or_parsed
            if isinstance(uri_or_parsed, ParsedSkillURI)
            else parse_skill_uri(uri_or_parsed)
        )
        entry = self._by_uri.get(parsed.root_uri)
        if entry is None:
            raise PermissionError(
                "Skill URI is not authorized in the current skill catalog: "
                f"{parsed.uri}"
            )
        return entry, parsed


def skill_info_to_catalog_entry(skill: SkillInfo) -> SkillCatalogEntry:
    """Convert a ``SkillInfo`` into a ``SkillCatalogEntry`` with canonical URI fields."""
    if skill.source_type == "plugin":
        source_type: SkillSourceType = "plugin"
        raw_plugin_id = skill.plugin_id or skill.plugin_name or skill.source_label
        source_id: str | None = skill.source_id or normalize_plugin_uri_id(
            raw_plugin_id
        )
        lifetime: SkillLifetime = "persistent"
        local_root = Path(skill.path).parent if skill.path else None
        sandbox_root = None
    elif skill.source_type == "workspace":
        source_type = "workspace"
        local_root = Path(skill.path).parent if skill.path else None
        if skill.source_id:
            source_id = skill.source_id
        elif local_root is not None:
            source_id = workspace_registry.get_or_register(local_root.parent.parent)
        else:
            source_id = "ws-ephemeral"
        lifetime = "session"
        sandbox_root = None
    elif skill.source_type in {"sandbox", "sandbox_only"}:
        source_type = "sandbox"
        source_id = skill.source_id or "sbx-default"
        lifetime = "sandbox"
        local_root = None
        sandbox_root = (
            str(PurePosixPath(skill.path.replace("\\", "/")).parent)
            if skill.path
            else None
        )
    elif skill.source_type == "remote":
        source_type = "remote"
        source_id = skill.source_id or skill.source_label
        lifetime = "remote"
        local_root = None
        sandbox_root = None
    else:
        source_type = "data"
        source_id = None
        lifetime = "persistent"
        local_root = Path(skill.path).parent if skill.path else None
        sandbox_root = None

    root_uri = skill.uri or build_skill_root_uri(
        source_type, skill.name, source_id=source_id
    )
    entry_uri = skill.entry_uri or build_skill_uri(
        source_type, skill.name, "SKILL.md", source_id=source_id
    )
    return SkillCatalogEntry(
        uri=root_uri,
        entry_uri=entry_uri,
        name=skill.name,
        description=skill.description,
        source_type=source_type,
        source_id=source_id,
        source_label=skill.source_label,
        readonly=skill.readonly
        or source_type in {"plugin", "workspace", "sandbox", "remote"},
        lifetime=lifetime,
        local_root=local_root,
        sandbox_root=sandbox_root,
        remote_resolver=(
            remote_skill_resolvers.get(source_id)
            if source_type == "remote" and source_id
            else None
        ),
        resource_ref=skill.resource_ref,
        plugin_id=skill.plugin_id,
        plugin_name=skill.plugin_name,
        preset=skill.preset,
        active=skill.active,
    )


def _legacy_name_rank(entry: SkillCatalogEntry) -> tuple[int, int, str]:
    source_order = {
        "data": 0,
        "plugin": 1,
        "remote": 2,
        "workspace": 3,
        "sandbox": 4,
    }.get(entry.source_type, 9)
    preset_order = 0 if entry.preset else 1
    return (source_order, preset_order, entry.uri)


def resolve_skill_selections(
    configurable_entries: Sequence[SkillCatalogEntry],
    *,
    allowed_skills: PersonaSelection = None,
    workspace_entries: Sequence[SkillCatalogEntry] = (),
    sandbox_entries: Sequence[SkillCatalogEntry] = (),
    strict_ambiguity: bool = False,
) -> SkillSelectionResult:
    """Resolve persona skill selections with explicit handling of legacy bare names.

    Args:
        configurable_entries: Persistent data, plugin, and remote catalog entries.
        allowed_skills: Persona selection (``None`` for all, ``[]`` for none, or
            a mix of qualified ``SourceSelectionGroup`` dicts, canonical URIs,
            and legacy bare skill names).
        workspace_entries: Ephemeral workspace catalog entries for the current session.
        sandbox_entries: Active per-instance sandbox preset catalog entries.
        strict_ambiguity: When True, raise ``AmbiguousSkillSelectionError`` if a
            legacy bare name matches multiple configurable sources.

    Returns:
        Deterministic selected entries and any legacy ambiguity diagnostics.

    Raises:
        AmbiguousSkillSelectionError: In strict mode when a legacy name is ambiguous.
    """
    by_uri: dict[str, SkillCatalogEntry] = {
        entry.uri: entry for entry in configurable_entries
    }
    by_entry_uri: dict[str, SkillCatalogEntry] = {
        entry.entry_uri: entry for entry in configurable_entries
    }
    by_ref: dict[ResourceRef, SkillCatalogEntry] = {
        entry.resource_ref: entry
        for entry in configurable_entries
        if entry.resource_ref is not None
    }

    if allowed_skills is None:
        workspace_names = {entry.name for entry in workspace_entries}
        selected = [
            entry
            for entry in configurable_entries
            if not (entry.source_type == "data" and entry.name in workspace_names)
        ]
        selected.extend(workspace_entries)
        selected.extend(sandbox_entries)
        deduped = {entry.uri: entry for entry in selected}
        return SkillSelectionResult(
            entries=tuple(
                sorted(deduped.values(), key=lambda item: (item.name, item.uri))
            )
        )

    candidates_by_name: dict[str, list[SkillCatalogEntry]] = {}
    for entry in configurable_entries:
        candidates_by_name.setdefault(entry.name, []).append(entry)
    for entries_list in candidates_by_name.values():
        entries_list.sort(key=_legacy_name_rank)

    members = list(selected_members(allowed_skills, "skill", by_ref))
    explicit_entries: dict[str, SkillCatalogEntry] = {}
    explicit_names: set[str] = set()
    legacy_names: list[str] = []

    for member in members:
        if isinstance(member, ResourceRef):
            entry = by_ref.get(member)
            if entry is not None:
                explicit_entries[entry.uri] = entry
                explicit_names.add(entry.name)
            continue
        if is_skill_uri(member):
            try:
                parsed = parse_skill_uri(member, allow_root=True)
            except ValueError:
                logger.warning(
                    "Ignoring invalid skill URI in persona config: %r", member
                )
                continue
            if parsed.source_type in {"workspace", "sandbox"}:
                logger.warning(
                    "Ignoring ephemeral %s skill URI in persistent selection: %s",
                    parsed.source_type,
                    member,
                )
                continue
            entry = by_uri.get(parsed.root_uri) or by_entry_uri.get(parsed.uri)
            if entry is not None:
                explicit_entries[entry.uri] = entry
                explicit_names.add(entry.name)
            continue
        legacy_names.append(member)

    legacy_selected: dict[str, SkillCatalogEntry] = {}
    ambiguities: list[SkillSelectionAmbiguity] = []
    seen_legacy_names: set[str] = set()

    for name in legacy_names:
        if name in explicit_names or name in seen_legacy_names:
            continue
        seen_legacy_names.add(name)
        matches = candidates_by_name.get(name, [])
        if not matches:
            continue
        chosen = matches[0]
        if len(matches) > 1:
            candidate_uris = tuple(item.uri for item in matches)
            if strict_ambiguity:
                raise AmbiguousSkillSelectionError(name, candidate_uris)
            reason = (
                f"Legacy skill name '{name}' matched {len(matches)} sources "
                f"({', '.join(candidate_uris)}); selected {chosen.uri} by "
                "deterministic source precedence (data > preset plugin > plugin)."
            )
            logger.warning("[Skills] %s", reason)
            ambiguities.append(
                SkillSelectionAmbiguity(
                    name=name,
                    candidate_uris=candidate_uris,
                    selected_uri=chosen.uri,
                    reason=reason,
                )
            )
        legacy_selected[name] = chosen

    if allowed_skills:
        for entry in workspace_entries:
            if entry.name not in explicit_names:
                legacy_selected[entry.name] = entry

    combined: dict[str, SkillCatalogEntry] = {}
    for entry in (
        *legacy_selected.values(),
        *explicit_entries.values(),
        *sandbox_entries,
    ):
        combined[entry.uri] = entry

    return SkillSelectionResult(
        entries=tuple(
            sorted(combined.values(), key=lambda item: (item.name, item.uri))
        ),
        ambiguities=tuple(ambiguities),
    )
