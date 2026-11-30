"""Test knowledge base lookup by name and UUID (issue #9529)"""

import sys
import types
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def kb_manager_cls():
    """Import real KnowledgeBaseManager without triggering circular ProviderManager import."""
    original = sys.modules.get("astrbot.core.provider.manager")
    if original is None:
        stub = types.ModuleType("astrbot.core.provider.manager")
        stub.ProviderManager = type("ProviderManager", (), {})
        sys.modules["astrbot.core.provider.manager"] = stub
    try:
        from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager

        yield KnowledgeBaseManager
    finally:
        if original is None:
            sys.modules.pop("astrbot.core.provider.manager", None)


def _make_kb_helper(kb_id: str, kb_name: str) -> MagicMock:
    from astrbot.core.knowledge_base.models import KnowledgeBase

    helper = MagicMock()
    helper.kb = KnowledgeBase(
        kb_id=kb_id,
        kb_name=kb_name,
        description="Test KB",
        emoji="📚",
        doc_count=1,
        chunk_count=2,
    )
    return helper


class TestKBNameUUIDLookup:
    """Test real KnowledgeBaseManager.get_kb_by_name supports name and UUID lookup."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("query", "expected_id"),
        [
            ("测试", "bb47bf6f-3315-49bd-9c9a-7cc4aa9abbac"),
            (
                "bb47bf6f-3315-49bd-9c9a-7cc4aa9abbac",
                "bb47bf6f-3315-49bd-9c9a-7cc4aa9abbac",
            ),
            ("non-existent-kb", None),
        ],
    )
    async def test_get_kb_by_name_and_uuid_fallback(
        self, kb_manager_cls, query, expected_id
    ):
        kb_id = "bb47bf6f-3315-49bd-9c9a-7cc4aa9abbac"
        kb_mgr = kb_manager_cls.__new__(kb_manager_cls)
        kb_mgr.kb_insts = {kb_id: _make_kb_helper(kb_id, "测试")}

        result = await kb_mgr.get_kb_by_name(query)

        assert (result.kb.kb_id if result else None) == expected_id

    @pytest.mark.asyncio
    async def test_get_kb_by_name_prefers_name_over_uuid(self, kb_manager_cls):
        kb1_id = "test-uuid-123"
        kb2_id = "test-uuid-456"
        kb_mgr = kb_manager_cls.__new__(kb_manager_cls)
        kb_mgr.kb_insts = {
            kb1_id: _make_kb_helper(kb1_id, "KB One"),
            kb2_id: _make_kb_helper(kb2_id, kb1_id),
        }

        result = await kb_mgr.get_kb_by_name(kb1_id)

        assert result is not None
        assert result.kb.kb_id == kb2_id
        assert result.kb.kb_name == kb1_id


class TestCheckAllKB:
    """Test check_all_kb distinguishes None from empty KB"""

    def test_check_all_kb_with_valid_non_empty_kb(self):
        """Should return False when KB has documents"""
        from unittest.mock import MagicMock

        from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
            check_all_kb,
        )
        from astrbot.core.knowledge_base.models import KnowledgeBase

        mock_kb = KnowledgeBase(
            kb_id="kb-1",
            kb_name="Non-empty KB",
            description="",
            emoji="📚",
            doc_count=1,
            chunk_count=2,
        )
        mock_helper = MagicMock()
        mock_helper.kb = mock_kb

        kb_list = [mock_helper]
        result = check_all_kb(kb_list)

        assert result is False

    def test_check_all_kb_with_valid_empty_kb(self):
        """Should return True when KB is empty"""
        from unittest.mock import MagicMock

        from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
            check_all_kb,
        )
        from astrbot.core.knowledge_base.models import KnowledgeBase

        mock_kb = KnowledgeBase(
            kb_id="kb-2",
            kb_name="Empty KB",
            description="",
            emoji="📚",
            doc_count=0,
            chunk_count=0,
        )
        mock_helper = MagicMock()
        mock_helper.kb = mock_kb

        kb_list = [mock_helper]
        result = check_all_kb(kb_list)

        assert result is True

    def test_check_all_kb_with_none(self):
        """Should return True and log warning when KB is None"""
        from unittest.mock import patch

        from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
            check_all_kb,
        )

        with patch("astrbot.core.astr_agent_runtime.tools.knowledge_base_tools.logger") as mock_logger:
            kb_list = [None]
            result = check_all_kb(kb_list)

            assert result is True
            mock_logger.warning.assert_called_once()
            call_args = mock_logger.warning.call_args[0][0]
            assert "1/1" in call_args
            assert "未找到或未加载" in call_args

    def test_check_all_kb_mixed(self):
        """Should return False when at least one KB has documents"""
        from unittest.mock import MagicMock, patch

        from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
            check_all_kb,
        )
        from astrbot.core.knowledge_base.models import KnowledgeBase

        mock_kb_empty = KnowledgeBase(
            kb_id="kb-2",
            kb_name="Empty KB",
            description="",
            emoji="📚",
            doc_count=0,
            chunk_count=0,
        )
        mock_helper_empty = MagicMock()
        mock_helper_empty.kb = mock_kb_empty

        mock_kb_non_empty = KnowledgeBase(
            kb_id="kb-1",
            kb_name="Non-empty KB",
            description="",
            emoji="📚",
            doc_count=1,
            chunk_count=2,
        )
        mock_helper_non_empty = MagicMock()
        mock_helper_non_empty.kb = mock_kb_non_empty

        with patch("astrbot.core.astr_agent_runtime.tools.knowledge_base_tools.logger") as mock_logger:
            kb_list = [None, mock_helper_empty, mock_helper_non_empty]
            result = check_all_kb(kb_list)

            assert result is False
            mock_logger.warning.assert_called_once()
            call_args = mock_logger.warning.call_args[0][0]
            assert "1/3" in call_args

    def test_check_all_kb_all_none(self):
        """Should return True and log warning when all KBs are None"""
        from unittest.mock import patch

        from astrbot.core.astr_agent_runtime.tools.knowledge_base_tools import (
            check_all_kb,
        )

        with patch("astrbot.core.astr_agent_runtime.tools.knowledge_base_tools.logger") as mock_logger:
            kb_list = [None, None, None]
            result = check_all_kb(kb_list)

            assert result is True
            mock_logger.warning.assert_called_once()
            call_args = mock_logger.warning.call_args[0][0]
            assert "3/3" in call_args

