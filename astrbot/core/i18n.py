"""Localized Core replies, selected by the session's configuration profile."""

from collections.abc import Mapping
from typing import Any

CORE_MESSAGES = {
    "zh-CN": {
        "mcptask_started": "已提交 MCP 任务。使用 /mcptask get {handle} 查看进度，或 /mcptask cancel {handle} 请求取消。",
        "mcptask_none": "当前会话中没有你的 MCP 任务。",
        "mcptask_unavailable": "任务不存在或当前会话无权访问。",
        "mcptask_input": "请检查上面的请求，确认后使用 /mcptask update {handle} <JSON> 回复。请勿提交密码或密钥。",
        "mcptask_invalid_input": "请先查询任务，只回答当前待处理的表单请求。",
        "mcptask_updated": "已提交回复，等待服务器处理。",
        "mcptask_check_update": "尚未确认服务器是否收到回复。请先用 /mcptask get {handle} 查询，仅在仍需回复时重试。",
        "mcptask_cancelling": "已请求取消任务，最终状态由服务器确认。",
        "mcptask_no_cancel": "服务器不支持取消此任务。",
        "mcptask_error": "无法完成 MCP 任务操作，请稍后查询任务状态。",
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
        "file_extract_default_prompt": "总结一下文件里面讲了什么？",
        "kb_context_header": "以下是相关的知识库内容,请参考这些信息回答用户的问题:\n",
        "kb_context_item": "【知识 {index}】\n来源: {kb_name} / {doc_name}\n内容: {content}\n相关度: {score:.2f}\n",
        "dify_image_default_prompt": "请描述这张图片。",
        "gemini_image_fallback": "这是图片",
    },
    "en-US": {
        "mcptask_started": "MCP task submitted. Use /mcptask get {handle} to check progress or /mcptask cancel {handle} to request cancellation.",
        "mcptask_none": "You have no MCP tasks in this chat.",
        "mcptask_unavailable": "Task unavailable for this user or chat.",
        "mcptask_input": "Review the request above before replying with /mcptask update {handle} <JSON>. Do not send passwords or keys.",
        "mcptask_invalid_input": "Check the task first and answer only outstanding form requests.",
        "mcptask_updated": "Response submitted. Waiting for the server.",
        "mcptask_check_update": "Delivery is unconfirmed. Check /mcptask get {handle} and retry only if the server still requests input.",
        "mcptask_cancelling": "Cancellation requested. The server will confirm the final status.",
        "mcptask_no_cancel": "The server does not support cancellation for this task.",
        "mcptask_error": "MCP task operation failed. Check the status again later.",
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
        "file_extract_default_prompt": "Please summarize what this file is about.",
        "kb_context_header": "Here is the relevant knowledge base content. Please refer to this information when answering the user's question:\n",
        "kb_context_item": "[Knowledge {index}]\nSource: {kb_name} / {doc_name}\nContent: {content}\nRelevance: {score:.2f}\n",
        "dify_image_default_prompt": "Please describe this image.",
        "gemini_image_fallback": "Here is the image.",
    },
}


def get_config_locale(config: Mapping[str, Any]) -> str:
    """Read the bot reply language from an effective configuration.

    Args:
        config: Default or UMO-resolved configuration profile.

    Returns:
        A supported locale, defaulting to Chinese for missing or invalid values.
    """
    locale = config.get("platform_settings", {}).get("locale", "zh-CN")
    return locale if isinstance(locale, str) and locale in CORE_MESSAGES else "zh-CN"


def translate(key: str, locale: str = "zh-CN", **params: Any) -> str:
    """Format a built-in reply in the requested language.

    Args:
        key: Core message key.
        locale: Bot reply locale; unsupported locales fall back to Chinese.
        **params: Values interpolated into the translated message.

    Returns:
        The formatted reply.

    Raises:
        KeyError: The message key or a required interpolation parameter is missing.
    """
    return CORE_MESSAGES.get(locale, CORE_MESSAGES["zh-CN"])[key].format(**params)
