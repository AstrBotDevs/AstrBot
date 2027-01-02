from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.computer.providers.shipyard_neo import ShipyardNeoBooter
from astrbot.integrations.shipyard_neo.tools import (
    PromoteSkillCandidateTool,
)


class _FakeSkills:
    def __init__(self):
        self.rollback_called_with = None

    async def promote_candidate(self, candidate_id: str, stage: str = "canary"):
        assert candidate_id == "cand-1"
        assert stage == "stable"
        return {
            "id": "sr-1",
            "skill_key": "k1",
            "candidate_id": candidate_id,
            "stage": stage,
        }

    async def rollback_release(self, release_id: str):
        self.rollback_called_with = release_id
        return {"id": "rb-1", "rollback_of": release_id}


class _FakeClient:
    def __init__(self):
        self.skills = _FakeSkills()


def test_promote_stable_sync_failure_auto_rolls_back(monkeypatch):
    async def _fake_get_booter(_ctx, _session_id):
        return Mock(spec=ShipyardNeoBooter, bay_client=_FakeClient(), sandbox=Mock())

    async def _fake_sync_release(self, client, **kwargs):
        _ = self, client, kwargs
        raise ValueError("sync failed")

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer_access.get_booter",
        _fake_get_booter,
    )
    monkeypatch.setattr(
        "astrbot.integrations.shipyard_neo.tools.SkillReleaseManager.sync_release",
        _fake_sync_release,
    )

    event = SimpleNamespace(
        role="admin",
        unified_msg_origin="session-1",
        get_sender_id=lambda: "admin-user",
    )
    astr_ctx = SimpleNamespace(
        context=SimpleNamespace(
            get_config=lambda umo: {  # noqa: ARG005
                "provider_settings": {
                    "computer_use_runtime": "sandbox",
                    "computer_use_require_admin": True,
                }
            }
        ),
        event=event,
    )
    run_ctx = ContextWrapper(context=astr_ctx)

    tool = PromoteSkillCandidateTool()
    result = asyncio.run(
        tool.call(
            run_ctx,
            candidate_id="cand-1",
            stage="stable",
            sync_to_local=True,
        )
    )

    assert isinstance(result, str)
    assert "auto rollback succeeded" in result
    assert "sync failed" in result
