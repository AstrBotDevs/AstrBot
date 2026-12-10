from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.dashboard.services.knowledge_base_service import KnowledgeBaseService


@pytest.mark.asyncio
async def test_retrieve_propagates_configured_dense_weight() -> None:
    """The dashboard manual test retrieval must forward the global dense weight."""
    kb_manager = SimpleNamespace(retrieve=AsyncMock(return_value={"results": []}))
    core_lifecycle = SimpleNamespace(
        astrbot_config={"kb_dense_weight": 0.4},
        kb_manager=kb_manager,
    )

    service = KnowledgeBaseService(core_lifecycle)
    await service.retrieve({"query": "元素战技", "kb_names": ["world"]})

    kb_manager.retrieve.assert_awaited_once_with(
        query="元素战技",
        kb_names=["world"],
        top_m_final=5,
        dense_weight=0.4,
    )


@pytest.mark.asyncio
async def test_retrieve_falls_back_to_default_dense_weight() -> None:
    """When the global config omits the weight, the 0.9 default is forwarded."""
    kb_manager = SimpleNamespace(retrieve=AsyncMock(return_value={"results": []}))
    core_lifecycle = SimpleNamespace(
        astrbot_config={},
        kb_manager=kb_manager,
    )

    service = KnowledgeBaseService(core_lifecycle)
    await service.retrieve({"query": "元素战技", "kb_names": ["world"]})

    kb_manager.retrieve.assert_awaited_once_with(
        query="元素战技",
        kb_names=["world"],
        top_m_final=5,
        dense_weight=0.9,
    )
