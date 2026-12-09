"""Per-instance sandbox registry for isolated Skill catalogs and targeted uploads."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .booters.base import ComputerBooter


@dataclass(frozen=True, slots=True)
class SandboxPresetSkill:
    """Metadata for a single preset Skill native to one sandbox instance."""

    name: str
    description: str
    sandbox_path: str
    sandbox_root_dir: str

    @classmethod
    def from_scan_item(
        cls,
        *,
        name: str,
        description: str,
        sandbox_path: str,
    ) -> SandboxPresetSkill:
        """Build a normalized preset descriptor from a sandbox scan item."""
        normalized_path = sandbox_path.strip().replace("\\", "/")
        root_dir = str(PurePosixPath(normalized_path).parent)
        return cls(
            name=name,
            description=description,
            sandbox_path=normalized_path,
            sandbox_root_dir=root_dir,
        )


@dataclass
class SandboxInstance:
    """Lifecycle-bound record for one active sandbox instance."""

    sandbox_id: str
    session_id: str
    booter: ComputerBooter
    booter_type: str = ""
    preset_skills: tuple[SandboxPresetSkill, ...] = field(default_factory=tuple)
    active: bool = True


def generate_sandbox_id() -> str:
    """Generate a unique opaque sandbox ID without raw UMO or credentials."""
    return f"sbx-{uuid.uuid4().hex[:12]}"


class SandboxInstanceRegistry:
    """Tracks active sandbox instances, their ownership, and per-instance skill catalogs."""

    def __init__(self) -> None:
        self._instances: dict[str, SandboxInstance] = {}
        self._session_sandboxes: dict[str, list[str]] = {}
        self._primary_by_session: dict[str, str] = {}
        self._booter_to_id: dict[int, str] = {}
        self._destroyed_ids: set[str] = set()

    def register(
        self,
        session_id: str,
        booter: ComputerBooter,
        *,
        booter_type: str = "",
        preset_skills: Sequence[SandboxPresetSkill] = (),
        sandbox_id: str | None = None,
        set_primary: bool = True,
    ) -> SandboxInstance:
        """Register an active sandbox booter with an opaque instance ID.

        Args:
            session_id: Owning session UMO used for authorization scoping.
            booter: Active sandbox booter instance.
            booter_type: Configured sandbox backend name.
            preset_skills: Native preset skills discovered in this sandbox only.
            sandbox_id: Optional explicit ID; defaults to a fresh opaque ``sbx-...`` ID.
            set_primary: Whether to make this instance the default for ``session_id``.

        Returns:
            The registered ``SandboxInstance``.
        """
        existing_id = self._booter_to_id.get(id(booter))
        if existing_id is not None and existing_id in self._instances:
            instance = self._instances[existing_id]
            instance.preset_skills = tuple(preset_skills)
            if set_primary:
                self._primary_by_session[session_id] = existing_id
            return instance

        resolved_id = sandbox_id or generate_sandbox_id()
        if resolved_id in self._instances:
            raise ValueError(
                f"Sandbox instance ID already registered: {resolved_id!r}."
            )

        instance = SandboxInstance(
            sandbox_id=resolved_id,
            session_id=session_id,
            booter=booter,
            booter_type=booter_type,
            preset_skills=tuple(preset_skills),
            active=True,
        )
        self._instances[resolved_id] = instance
        self._booter_to_id[id(booter)] = resolved_id
        self._destroyed_ids.discard(resolved_id)

        session_list = self._session_sandboxes.setdefault(session_id, [])
        if resolved_id not in session_list:
            session_list.append(resolved_id)
        if set_primary or session_id not in self._primary_by_session:
            self._primary_by_session[session_id] = resolved_id
        return instance

    def get(self, sandbox_id: str) -> SandboxInstance | None:
        """Return an active instance by ``sandbox_id``, or None if missing/destroyed."""
        instance = self._instances.get(sandbox_id)
        if instance is None or not instance.active:
            return None
        return instance

    def is_destroyed(self, sandbox_id: str) -> bool:
        """Return whether ``sandbox_id`` belonged to a destroyed sandbox instance."""
        return sandbox_id in self._destroyed_ids

    def get_for_session(
        self, session_id: str, sandbox_id: str
    ) -> SandboxInstance | None:
        """Return an active instance only when it is owned by ``session_id``."""
        instance = self.get(sandbox_id)
        if instance is None or instance.session_id != session_id:
            return None
        return instance

    def get_primary_for_session(self, session_id: str) -> SandboxInstance | None:
        """Return the default active sandbox instance bound to ``session_id``."""
        primary_id = self._primary_by_session.get(session_id)
        if primary_id is None:
            return None
        return self.get(primary_id)

    def list_for_session(self, session_id: str) -> list[SandboxInstance]:
        """Return all active sandbox instances owned by ``session_id``."""
        ids = self._session_sandboxes.get(session_id, ())
        result: list[SandboxInstance] = []
        for sbx_id in ids:
            instance = self.get(sbx_id)
            if instance is not None:
                result.append(instance)
        return result

    def list_all_active(self) -> list[SandboxInstance]:
        """Return all active sandbox instances across sessions in stable order."""
        return [
            self._instances[sbx_id]
            for sbx_id in sorted(self._instances)
            if self._instances[sbx_id].active
        ]

    def find_by_booter(self, booter: ComputerBooter) -> SandboxInstance | None:
        """Look up an active sandbox instance by booter object identity."""
        sandbox_id = self._booter_to_id.get(id(booter))
        if sandbox_id is None:
            return None
        return self.get(sandbox_id)

    def update_presets(
        self,
        sandbox_id: str,
        preset_skills: Sequence[SandboxPresetSkill],
    ) -> None:
        """Refresh the native preset skills catalog for one active sandbox."""
        instance = self.get(sandbox_id)
        if instance is not None:
            instance.preset_skills = tuple(preset_skills)

    def unregister(self, sandbox_id: str) -> SandboxInstance | None:
        """Invalidate and remove a sandbox instance so its URIs stop resolving."""
        instance = self._instances.pop(sandbox_id, None)
        self._destroyed_ids.add(sandbox_id)
        if instance is None:
            return None
        instance.active = False
        self._booter_to_id.pop(id(instance.booter), None)

        session_list = self._session_sandboxes.get(instance.session_id)
        if session_list is not None:
            if sandbox_id in session_list:
                session_list.remove(sandbox_id)
            if not session_list:
                self._session_sandboxes.pop(instance.session_id, None)

        if self._primary_by_session.get(instance.session_id) == sandbox_id:
            remaining = self._session_sandboxes.get(instance.session_id)
            if remaining:
                self._primary_by_session[instance.session_id] = remaining[-1]
            else:
                self._primary_by_session.pop(instance.session_id, None)
        return instance

    def unregister_by_booter(self, booter: ComputerBooter) -> SandboxInstance | None:
        """Unregister whichever active sandbox instance owns ``booter``."""
        sandbox_id = self._booter_to_id.get(id(booter))
        if sandbox_id is None:
            return None
        return self.unregister(sandbox_id)

    def unregister_session(self, session_id: str) -> list[SandboxInstance]:
        """Unregister every active sandbox instance owned by ``session_id``."""
        ids = list(self._session_sandboxes.get(session_id, ()))
        removed: list[SandboxInstance] = []
        for sbx_id in ids:
            instance = self.unregister(sbx_id)
            if instance is not None:
                removed.append(instance)
        return removed

    def clear(self) -> None:
        """Reset all registry state (primarily for test isolation)."""
        self._instances.clear()
        self._session_sandboxes.clear()
        self._primary_by_session.clear()
        self._booter_to_id.clear()
        self._destroyed_ids.clear()


sandbox_registry = SandboxInstanceRegistry()
