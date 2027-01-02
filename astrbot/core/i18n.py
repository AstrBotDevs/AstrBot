"""Localized Core replies, selected by the session's configuration profile."""

import os
import re
from collections.abc import Collection, Mapping
from typing import Any

_LOCALE_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")

CORE_MESSAGES = {
    "zh-CN": {
        "tool_call": "🔨 调用工具: {name}",
        "tool_call_pending": "🔨 调用工具...",
        "tool_result": "📎 返回结果: {result}",
        "llm_response_error": "LLM 响应错误: {detail}",
        "unknown_error": "未知错误",
        "reasoning": "🤔 思考: {content}\n\n────\n",
        "permission_denied": "您(ID: {sender_id})的权限不足以使用此指令。通过 /sid 获取 ID 并请管理员添加。",
        "plugin_filter_error": "插件 {plugin}: {detail}",
        "plugin_handler_error": ":(\n\n在调用插件 {plugin} 的处理函数 {handler} 时出现异常：{detail}",
        "greedy_param_not_last": "参数 '{name}' (GreedyStr) 必须是最后一个参数。",
        "missing_required_param": "必要参数缺失。该指令完整参数: {params}",
        "invalid_boolean_param": "参数 {name} 必须是布尔值（true/false, yes/no, 1/0）。",
        "invalid_param_type": "参数 {name} 类型错误。完整参数: {params}",
        "command_no_params": "无参数指令",
        "command_group_help": "参数不足。{group} 指令组下有如下指令，请参考：\n{tree}",
    },
    "en-US": {
        "tool_call": "🔨 Calling tool: {name}",
        "tool_call_pending": "🔨 Calling tool...",
        "tool_result": "📎 Result: {result}",
        "llm_response_error": "LLM response error: {detail}",
        "unknown_error": "Unknown error",
        "reasoning": "🤔 Thinking: {content}\n\n────\n",
        "permission_denied": "You (ID: {sender_id}) do not have permission to use this command. Use /sid to get your ID and ask an administrator to grant access.",
        "plugin_filter_error": "Plugin {plugin}: {detail}",
        "plugin_handler_error": ":(\n\nAn error occurred in handler {handler} of plugin {plugin}: {detail}",
        "greedy_param_not_last": "Parameter '{name}' (GreedyStr) must be the last parameter.",
        "missing_required_param": "Missing required parameter. Full command parameters: {params}",
        "invalid_boolean_param": "Parameter {name} must be a boolean (true/false, yes/no, 1/0).",
        "invalid_param_type": "Invalid type for parameter {name}. Full parameters: {params}",
        "command_no_params": "No parameters",
        "command_group_help": "Missing parameters. Available commands in group {group}:\n{tree}",
    },
}


def normalize_locale(
    locale: object,
    supported: Collection[str] = CORE_MESSAGES,
    default: str = "zh-CN",
) -> str:
    """Resolve a locale tag against a translation table.

    Normalizes POSIX/BCP-47 separators and encoding suffixes, matches exact
    tags case-insensitively, then matches the primary language subtag. Valid
    non-Chinese language tags without a dedicated translation fall back to
    ``en-US`` when available; missing, ``C``/``POSIX``, or malformed values
    return ``default``.

    Args:
        locale: Raw locale value from configuration, event, or environment.
        supported: Supported locale keys in the target translation mapping.
        default: Default locale used for missing or invalid values.

    Returns:
        A locale key present in ``supported`` (or ``default``).
    """
    if not isinstance(locale, str):
        return default
    tag = locale.strip().split("@", 1)[0].split(".", 1)[0].replace("_", "-").strip()
    if not tag or tag.lower() in {"c", "posix"} or not _LOCALE_TAG_RE.fullmatch(tag):
        return default
    by_lower = {candidate.lower(): candidate for candidate in supported}
    if exact := by_lower.get(tag.lower()):
        return exact
    primary = tag.split("-", 1)[0].lower()
    for candidate in supported:
        if candidate.split("-", 1)[0].lower() == primary:
            return candidate
    if primary != "zh" and (english := by_lower.get("en-us")):
        return english
    return default


def get_config_locale(config: Mapping[str, Any]) -> str:
    """Read the bot reply language from an effective configuration.

    Args:
        config: Default or UMO-resolved configuration profile.

    Returns:
        A supported locale, defaulting to ``zh-CN`` for missing or invalid values.
    """
    platform_settings = (
        config.get("platform_settings") if isinstance(config, Mapping) else None
    )
    raw_locale = (
        platform_settings.get("locale")
        if isinstance(platform_settings, Mapping)
        else None
    )
    if not isinstance(raw_locale, str) or not raw_locale.strip():
        raw_locale = os.environ.get("ASTRBOT_LOCALE")
    return normalize_locale(raw_locale, CORE_MESSAGES, default="zh-CN")


def translate(key: str, locale: str = "zh-CN", **params: Any) -> str:
    """Format a built-in reply in the requested language.

    Args:
        key: Core message key.
        locale: Bot reply locale; normalized against ``CORE_MESSAGES``.
        **params: Values interpolated into the translated message.

    Returns:
        The formatted reply.

    Raises:
        KeyError: The message key or a required interpolation parameter is missing.
    """
    resolved = normalize_locale(locale, CORE_MESSAGES, default="zh-CN")
    return CORE_MESSAGES[resolved][key].format(**params)
