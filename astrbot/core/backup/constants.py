"""AstrBot 备份模块共享常量

此文件定义了导出器和导入器共享的常量，确保两端配置一致。
"""

from sqlmodel import SQLModel

from astrbot.core.db.migration.migra_provider_stats import uses_legacy_provider_stats
from astrbot.core.db.po import (
    AgentConfigRecord,
    ApiKey,
    Attachment,
    ChatRequestStat,
    ChatUIProject,
    CommandConfig,
    CommandConflict,
    ConversationEvent,
    ConversationV3,
    CronJob,
    DashboardTrustedDevice,
    InteractiveViewActionRecord,
    InteractiveViewRecord,
    Persona,
    PersonaFolder,
    PlatformMessageHistory,
    PlatformSession,
    PlatformStat,
    Preference,
    ProviderStat,
    SessionProjectRelation,
    UmoAlias,
    UmoSender,
    WebChatThread,
)
from astrbot.core.knowledge_base.models import (
    KBDocument,
    KBMedia,
    KnowledgeBase,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_config_path,
    get_astrbot_plugin_data_path,
    get_astrbot_plugin_path,
    get_astrbot_skills_path,
    get_astrbot_t2i_templates_path,
    get_astrbot_temp_path,
    get_astrbot_webchat_path,
)

# ============================================================
# 共享常量 - 确保导出和导入端配置一致
# ============================================================

# 主数据库模型类映射
MAIN_DB_MODELS: dict[str, type[SQLModel]] = {
    "platform_stats": PlatformStat,
    "conversations_v3": ConversationV3,
    "conversation_events": ConversationEvent,
    "provider_stats": ProviderStat,
    "chat_request_stats": ChatRequestStat,
    "agent_configs": AgentConfigRecord,
    "cron_jobs": CronJob,
    "personas": Persona,
    "persona_folders": PersonaFolder,
    "preferences": Preference,
    "platform_message_history": PlatformMessageHistory,
    "interactive_views": InteractiveViewRecord,
    "interactive_view_actions": InteractiveViewActionRecord,
    "platform_sessions": PlatformSession,
    "webchat_threads": WebChatThread,
    "chatui_projects": ChatUIProject,
    "session_project_relations": SessionProjectRelation,
    "attachments": Attachment,
    "command_configs": CommandConfig,
    "command_conflicts": CommandConflict,
    "umo_aliases": UmoAlias,
    "umo_senders": UmoSender,
    "api_keys": ApiKey,
}


def active_main_db_models() -> dict[str, type[SQLModel]]:
    """Return the tables present on this release for export and replace restore."""
    if uses_legacy_provider_stats():
        return MAIN_DB_MODELS
    return {
        name: model
        for name, model in MAIN_DB_MODELS.items()
        if model is not ProviderStat
    }


# Device trust must be re-established after restore, never copied from a backup.
EXCLUDED_MAIN_DB_MODELS: dict[str, type[SQLModel]] = {
    "dashboard_trusted_devices": DashboardTrustedDevice,
}

# 知识库元数据模型类映射
KB_METADATA_MODELS: dict[str, type[SQLModel]] = {
    "knowledge_bases": KnowledgeBase,
    "kb_documents": KBDocument,
    "kb_media": KBMedia,
}


def get_backup_directories() -> dict[str, str]:
    """获取需要备份的目录列表

    使用 astrbot_path 模块动态获取路径，支持通过环境变量 ASTRBOT_ROOT 自定义根目录。

    Returns:
        dict: 键为备份文件中的目录名称，值为目录的绝对路径
    """
    return {
        "plugins": get_astrbot_plugin_path(),  # 插件本体
        "plugin_data": get_astrbot_plugin_data_path(),  # 插件数据
        "config": get_astrbot_config_path(),  # 配置目录
        "t2i_templates": get_astrbot_t2i_templates_path(),  # T2I 模板
        "webchat": get_astrbot_webchat_path(),  # WebChat 数据
        "temp": get_astrbot_temp_path(),  # 临时文件
        "skills": get_astrbot_skills_path(),  # Skills
    }


# 备份清单版本号
BACKUP_MANIFEST_VERSION = "1.1"
