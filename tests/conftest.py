"""
AstrBot 测试配置

提供共享的 pytest fixtures 和测试工具。
"""

import asyncio
import copy
import json
import os
import sys
from asyncio import Queue
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

# 使用 tests/fixtures/helpers.py 中的共享工具函数，避免重复定义

# 将项目根目录添加到 sys.path
PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 设置测试环境变量
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("ASTRBOT_TEST_MODE", "true")

# Nested conftests can import astrbot.core before pytest_configure runs.
# Its global config reads and may write cmd_config.json during import.
_test_root = TemporaryDirectory(prefix="astrbot-pytest-")
_test_env = pytest.MonkeyPatch()
_test_env.setenv("ASTRBOT_ROOT", _test_root.name)


def pytest_configure(config):
    """Register cleanup hooks for the isolated test data root."""
    config.add_cleanup(_test_root.cleanup)
    config.add_cleanup(_test_env.undo)


def pytest_sessionfinish():
    """Release pooled connections before Windows removes the isolated data root."""
    if core := sys.modules.get("astrbot.core"):
        asyncio.run(core.db_helper.engine.dispose())


# ============================================================
# 临时目录和文件 Fixtures
# ============================================================


@pytest.fixture
def temp_dir(tmp_path: Path) -> Path:
    """创建临时目录用于测试。"""
    return tmp_path


@pytest.fixture
def require_symlink(tmp_path: Path) -> Path:
    """Skip the test when symlink creation is denied by the OS.

    Windows only allows symbolic links with admin or developer-mode
    privileges, so tests that build symlink fixtures cannot run there.
    """
    probe = tmp_path / ".symlink_probe"
    try:
        probe.symlink_to(tmp_path)
    except OSError as exc:
        # 1314 (ERROR_PRIVILEGE_NOT_HELD): Windows requires admin or
        # developer mode. Anything else is a real error and must fail.
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("symlink creation is not permitted on this platform")
        raise
    probe.unlink()
    return tmp_path


@pytest.fixture
def event_queue() -> Queue:
    """Create a shared asyncio queue fixture for tests."""
    return Queue()


@pytest.fixture
def platform_settings() -> dict:
    """Create a shared empty platform settings fixture for adapter tests."""
    return {}


@pytest.fixture
def temp_data_dir(temp_dir: Path) -> Path:
    """创建模拟的 data 目录结构。"""
    data_dir = temp_dir / "data"
    data_dir.mkdir()

    # 创建必要的子目录
    (data_dir / "config").mkdir()
    (data_dir / "plugins").mkdir()
    (data_dir / "temp").mkdir()
    (data_dir / "attachments").mkdir()

    return data_dir


@pytest.fixture
def temp_config_file(temp_data_dir: Path) -> Path:
    """创建临时配置文件。"""
    config_path = temp_data_dir / "config" / "cmd_config.json"
    default_config = {
        "provider": [],
        "platform": [],
        "provider_settings": {},
        "default_personality": None,
        "timezone": "Asia/Shanghai",
    }
    config_path.write_text(json.dumps(default_config, indent=2), encoding="utf-8")
    return config_path


@pytest.fixture
def historical_turns():
    from astrbot.core.db.po import ProviderStat

    return [
        ProviderStat(
            id=1,
            umo="bot:group:1",
            provider_id="old",
            conversation_id="c1",
            token_input_other=13,
            token_input_cached=5,
            token_output=7,
            status="aborted",
            start_time=2.0,
            end_time=4.5,
            time_to_first_token=0.25,
        ),
        ProviderStat(
            id=2,
            umo="bot:group:2",
            provider_id="external",
            agent_type="external",
            token_input_other=2,
            token_input_cached=3,
            token_output=4,
        ),
    ]


@pytest.fixture
def temp_db_file(temp_data_dir: Path) -> Path:
    """创建临时数据库文件路径。"""
    return temp_data_dir / "test.db"


# ============================================================
# Mock Fixtures
# ============================================================


@pytest.fixture
def mock_provider():
    """创建模拟的 Provider。"""
    provider = MagicMock()
    provider.provider_config = {
        "id": "test-provider",
        "type": "openai_chat_completion",
        "model": "gpt-4o-mini",
    }
    provider.get_model = MagicMock(return_value="gpt-4o-mini")
    provider.text_chat = AsyncMock()
    provider.text_chat_stream = AsyncMock()
    provider.terminate = AsyncMock()
    return provider


@pytest.fixture
def mock_platform():
    """创建模拟的 Platform。"""
    platform = MagicMock()
    platform.platform_name = "test_platform"
    platform.platform_meta = MagicMock()
    platform.platform_meta.support_proactive_message = False
    platform.send_message = AsyncMock()
    platform.terminate = AsyncMock()
    return platform


@pytest.fixture
def mock_conversation():
    """创建模拟的 Conversation。"""
    from astrbot.core.db.po import ConversationV2

    return ConversationV2(
        conversation_id="test-conv-id",
        platform_id="test_platform",
        user_id="test_user",
        content=[],
        persona_id=None,
    )


@pytest.fixture
def mock_event():
    """创建模拟的 AstrMessageEvent。"""
    event = MagicMock()
    event.unified_msg_origin = "test_umo"
    event.session_id = "test_session"
    event.message_str = "Hello, world!"
    event.message_obj = MagicMock()
    event.message_obj.message = []
    event.message_obj.sender = MagicMock()
    event.message_obj.sender.user_id = "test_user"
    event.message_obj.sender.nickname = "Test User"
    event.message_obj.group_id = None
    event.message_obj.group = None
    event.get_platform_name = MagicMock(return_value="test_platform")
    event.get_platform_id = MagicMock(return_value="test_platform")
    event.get_group_id = MagicMock(return_value=None)
    event.get_extra = MagicMock(return_value=None)
    event.set_extra = MagicMock()
    event.trace = MagicMock()
    event.platform_meta = MagicMock()
    event.platform_meta.support_proactive_message = False
    return event


# ============================================================
# 配置 Fixtures
# ============================================================


@pytest.fixture
def astrbot_config(temp_config_file: Path):
    """创建 AstrBotConfig 实例。"""
    from astrbot.core.config.astrbot_config import AstrBotConfig

    return AstrBotConfig(str(temp_config_file))


@pytest.fixture(scope="module")
def dashboard_test_config(tmp_path_factory):
    """Create a separate persisted configuration for each dashboard test module."""
    from astrbot.core.config.astrbot_config import AstrBotConfig
    from astrbot.core.config.default import DEFAULT_CONFIG

    path = tmp_path_factory.mktemp("dashboard-config") / "cmd_config.json"
    return AstrBotConfig(str(path), default_config=copy.deepcopy(DEFAULT_CONFIG))


@pytest.fixture
def main_agent_build_config():
    """创建 MainAgentBuildConfig 实例。"""
    from astrbot.core.astr_agent_runtime.main_agent import MainAgentBuildConfig

    return MainAgentBuildConfig(
        tool_call_timeout=60,
        tool_schema_mode="full",
        provider_wake_prefix="",
        streaming_response=True,
        sanitize_context_by_modalities=False,
        kb_agentic_mode=False,
        file_extract_enabled=False,
        llm_safety_mode=True,
        computer_use_runtime="local",
        add_cron_tools=True,
    )


# ============================================================
# 数据库 Fixtures
# ============================================================


@pytest_asyncio.fixture
async def temp_db(temp_db_file: Path):
    """创建临时数据库实例。"""
    from astrbot.core.db.sqlite import SQLiteDatabase

    db = SQLiteDatabase(str(temp_db_file))
    try:
        yield db
    finally:
        await db.engine.dispose()
        if temp_db_file.exists():
            try:
                temp_db_file.unlink()
            except PermissionError:
                pass


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def _initialized_sqlite_image(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """Snapshot the empty, migrated database once per test session.

    Closing the last connection checkpoints the write-ahead log into the
    main database file before we read it.
    """
    from astrbot.core.db.sqlite import SQLiteDatabase

    path = tmp_path_factory.mktemp("sqlite") / "template.db"
    db = SQLiteDatabase(str(path))
    try:
        await db.initialize()
    finally:
        await db.engine.dispose()
    return path.read_bytes()


@pytest_asyncio.fixture
async def database(temp_db, _initialized_sqlite_image: bytes):
    """Seed a fresh database or migrate an existing test database in place.

    A complete copy already contains the migrated schema, so setting inited
    prevents get_db() from repeating initialization. The engine still applies
    per-connection PRAGMAs when it opens each connection.
    """
    try:
        with Path(temp_db.db_path).open("xb") as db_file:
            db_file.write(_initialized_sqlite_image)
    except FileExistsError:
        await temp_db.initialize()
    else:
        temp_db.inited = True
    return temp_db


# ============================================================
# Context Fixtures
# ============================================================


@pytest_asyncio.fixture
async def mock_context(
    astrbot_config,
    temp_db,
    mock_provider,
    mock_platform,
):
    """创建模拟的插件上下文。"""
    from asyncio import Queue

    from astrbot.core.star.context import Context

    event_queue = Queue()

    provider_manager = MagicMock()
    provider_manager.get_using_provider = MagicMock(return_value=mock_provider)
    provider_manager.get_using_provider_async = AsyncMock(
        side_effect=lambda *args, **kwargs: provider_manager.get_using_provider(
            *args,
            **kwargs,
        )
    )
    provider_manager.get_provider_by_id = MagicMock(return_value=mock_provider)

    platform_manager = MagicMock()
    conversation_manager = MagicMock()
    message_history_manager = MagicMock()
    persona_manager = MagicMock()
    persona_manager.personas_v3 = []
    astrbot_config_mgr = MagicMock()
    knowledge_base_manager = MagicMock()
    cron_manager = MagicMock()
    subagents = None

    context = Context(
        event_queue,
        astrbot_config,
        temp_db,
        provider_manager,
        platform_manager,
        conversation_manager,
        message_history_manager,
        persona_manager,
        astrbot_config_mgr,
        knowledge_base_manager,
        cron_manager,
        subagents,
    )

    return context


# ============================================================
# Provider Request Fixtures
# ============================================================


@pytest.fixture
def provider_request():
    """创建 ProviderRequest 实例。"""
    from astrbot.core.provider.entities import ProviderRequest

    return ProviderRequest(
        prompt="Hello",
        session_id="test_session",
        image_urls=[],
        contexts=[],
        system_prompt="You are a helpful assistant.",
    )
