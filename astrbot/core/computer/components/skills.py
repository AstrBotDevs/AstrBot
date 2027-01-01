"""Optional capabilities for execution history and reusable skill releases."""

from dataclasses import dataclass
from typing import Any, Protocol


class ExecutionHistory(Protocol):
    """Evidence available to a caller creating a release."""

    async def get_execution_history(
        self,
        *,
        exec_type: str | None,
        success_only: bool,
        limit: int,
        offset: int,
        tags: str | None,
        has_notes: bool,
        has_description: bool,
    ) -> Any: ...
    async def annotate_execution(
        self,
        execution_id: str,
        *,
        description: str | None,
        tags: str | None,
        notes: str | None,
    ) -> Any: ...


class SkillCatalog(Protocol):
    """Operations used by skill authoring, promotion and rollback."""

    async def create_payload(
        self, *, payload: dict[str, Any] | list[Any], kind: str
    ) -> Any: ...
    async def get_payload(self, payload_ref: str) -> Any: ...
    async def create_candidate(
        self,
        *,
        skill_key: str,
        source_execution_ids: list[str],
        scenario_key: str | None,
        payload_ref: str | None,
    ) -> Any: ...
    async def get_candidate(self, candidate_id: str) -> Any: ...
    async def list_candidates(
        self, *, status: str | None, skill_key: str | None, limit: int, offset: int
    ) -> Any: ...
    async def evaluate_candidate(
        self,
        candidate_id: str,
        *,
        passed: bool,
        score: float | None,
        benchmark_id: str | None,
        report: str | None,
    ) -> Any: ...
    async def promote_candidate(self, candidate_id: str, *, stage: str) -> Any: ...
    async def list_releases(
        self,
        *,
        skill_key: str | None = None,
        active_only: bool = False,
        stage: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Any: ...
    async def rollback_release(self, release_id: str) -> Any: ...


@dataclass(frozen=True)
class SkillLifecycle:
    """Expose only the two services used by skill authoring tools."""

    skills: SkillCatalog
    history: ExecutionHistory
